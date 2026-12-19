"""HTTP server exposing receipt ingestion over the network.

Backs the Web Upload ingestion path (see CONTEXT.md): unlike Folder Watch,
which only works on a Mac with iCloud Drive, this lets any browser --
Docker/NAS deployments included -- drop a receipt PDF in and have it parsed
and stored.
"""

from __future__ import annotations

import logging
import threading
import uuid
from collections import defaultdict
from contextlib import asynccontextmanager
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Callable, Literal

import httpx
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ValidationError, model_validator

from . import export as export_mod
from .grocy import create_grocy_product, push_newly_ready, push_readiness, push_receipt
from .grocy_client import GrocyClient
from .grocy_store import GrocyProductDefaults, GrocyStore
from .offers import (
    RETAILER as OFFERS_RETAILER,
    CardSetting,
    OfferStore,
    card_active,
    card_detected,
    confirm,
    ProductVerdict,
    product_label,
    purchases_at_store,
    refresh_offers,
    view_offers,
)
from .offers_kaufland import Offer, OfferPageError, fetch_offers, kaufland_store_number
from .pack_size import PackCount, PackUnit, PieceSize, check_pack_size
from .parse import is_supported, parse_file
from .platform_client import PlatformClient, sync
from .product_migration import ensure_migrated
from .split_check import flagged_names, purchases_by_name
from .product_resolution import band_index, catalog_conflicts, resolve_receipt
from .products import Product, ProductState, ProductStore
from .submissions import Outbox, queue_decision, queue_decisions
from .store import ReceiptStore

log = logging.getLogger(__name__)

SYNC_INTERVAL_SECONDS = 24 * 60 * 60


class _GrocyChoice(BaseModel):
    """A Product's Grocy link: an existing Grocy product, a new one created
    with Grocy Product Defaults, or explicitly kept out of Grocy."""
    kind: Literal["existing", "create", "not_in_grocy"]
    grocy_product_id: int | None = None
    name: str | None = None  # name of a created Grocy product; defaults to the Product's


class _NewProduct(BaseModel):
    name: str
    pack_count: PackCount = 1
    pack_size_value: PieceSize | None = None  # size of one piece
    pack_size_unit: PackUnit | None = None
    ean: str | None = None

    @model_validator(mode="after")
    def _pack_size(self) -> "_NewProduct":
        check_pack_size(self.pack_size_value, self.pack_size_unit)
        return self


class _ProductChoice(BaseModel):
    """An existing Product or a new one, with an optional Grocy link."""
    product_id: str | None = None
    new_product: _NewProduct | None = None
    grocy: _GrocyChoice | None = None


class _MappingDecision(BaseModel):
    retailer: str
    name: str
    non_product: bool = False
    product: _ProductChoice | None = None


class _LineAnswer(BaseModel):
    receipt_id: str
    index: int
    product: _ProductChoice


class _SplitDecision(BaseModel):
    retailer: str
    name: str
    confirm_single: bool = False
    products: list[_ProductChoice] = []
    boundaries: list[Decimal] = []


class _ConflictChoice(BaseModel):
    retailer: str
    name: str
    version: int
    keep: Literal["mine", "catalog"]


class _ProductEdit(BaseModel):
    name: str | None = None
    pack_count: PackCount | None = None
    pack_size_value: PieceSize | None = None
    pack_size_unit: PackUnit | None = None
    ean: str | None = None


class _GrocyLinkChange(BaseModel):
    kind: Literal["existing", "create", "not_in_grocy", "none"]
    grocy_product_id: int | None = None
    name: str | None = None


def _cents(price: Decimal) -> str:
    """A price as the API shows it. A weighed line's price per kg is total
    over weight and runs to many digits; comparisons keep them, display
    doesn't."""
    return str(price.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _price_stats(receipts, state: ProductState) -> dict[str, tuple[Decimal, Decimal, int]]:
    """Product key -> (lowest price, highest price, purchase count), over
    every line resolved to that Product."""
    prices: dict[str, list[Decimal]] = defaultdict(list)
    for r in receipts:
        for line in resolve_receipt(r, state):
            if line.has_product:
                prices[line.product_key].append(line.effective_unit_price)
    return {key: (min(p), max(p), len(p)) for key, p in prices.items()}


def _product_summary(product: Product, stats, names=None) -> dict:
    low, high, count = stats.get(product.id, (None, None, 0))
    summary = {
        **product.model_dump(mode="json"),
        "price_min": _cents(low) if low is not None else None,
        "price_max": _cents(high) if high is not None else None,
        "purchases": count,
    }
    if names is not None:
        summary["names"] = names
    return summary


class _OfferConfirmation(BaseModel):
    number: str
    product_keys: list[str]  # empty: the offer covers none of the user's Products


class _LoyaltyCardSetting(BaseModel):
    setting: CardSetting


def _verdict_json(v: ProductVerdict) -> dict:
    return {
        "product_key": v.product_key, "product_name": v.product_name, "purchases": v.purchases,
        "compared_price": _cents(v.compared_price), "with_card": v.with_card,
        "per_unit": v.per_unit, "comparable": v.comparable,
        "verdict": None if v.verdict is None else {
            "label": v.verdict.label, "median_price": _cents(v.verdict.median_price),
            "percent_delta": float(round(v.verdict.percent_delta, 1)),
            "observation_count": v.verdict.observation_count,
        },
    }


def _offer_summary(offer: Offer) -> dict:
    return {
        "number": offer.number, "title": offer.title, "subtitle": offer.subtitle, "unit": offer.unit,
        "price": _cents(offer.price), "card_price": _cents(offer.card_price) if offer.card_price else None,
        "sales_from": offer.sales_from.isoformat(), "sales_to": offer.sales_to.isoformat(),
    }


def create_app(
    store: ReceiptStore,
    web_dir: Path,
    grocy_store: GrocyStore | None = None,
    grocy_client: GrocyClient | None = None,
    platform_client: PlatformClient | None = None,
    offer_fetcher: Callable[[str], list[Offer]] = fetch_offers,
) -> FastAPI:
    uploads_dir = store.data_dir / "uploads"
    grocy_store = grocy_store or GrocyStore(data_dir=store.data_dir)
    if grocy_client is None:
        grocy_client = GrocyClient.from_env()
    if platform_client is None:
        platform_client = PlatformClient.from_env()
    ensure_migrated(store.data_dir, store.all())
    product_store = ProductStore(store.data_dir)

    def _export() -> None:
        export_mod.export_web_data(store.all(), web_dir, product_store.snapshot())

    def _sync_daily(stop: threading.Event) -> None:
        while True:
            try:
                if sync(store.data_dir, store.all(), platform_client).updated:
                    _export()
            except Exception:
                log.exception("Product Catalog sync failed")
            if stop.wait(SYNC_INTERVAL_SECONDS):
                return

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        stop = threading.Event()
        if platform_client is not None:
            threading.Thread(target=_sync_daily, args=(stop,), daemon=True).start()
        yield
        stop.set()

    app = FastAPI(lifespan=lifespan)

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/api/upload")
    async def upload(file: UploadFile = File(...)) -> dict[str, str]:
        if not is_supported(file.filename or ""):
            raise HTTPException(422, detail="Only PDF, PNG and JPEG files are supported.")

        # Persisted under a unique name (not the original filename) so two
        # uploads that happen to share a name never collide; parse_file reads
        # from this final path, so `Receipt.source_file` points here for
        # good, matching what export_web_data expects downstream.
        uploads_dir.mkdir(parents=True, exist_ok=True)
        dest = uploads_dir / f"{uuid.uuid4().hex[:8]}-{Path(file.filename).name}"
        dest.write_bytes(await file.read())

        try:
            receipt = parse_file(dest)
        except Exception as exc:
            raise HTTPException(422, detail=str(exc)) from exc

        if not store.save(receipt):
            return {"status": "duplicate", "receipt_id": receipt.receipt_id}

        _export()

        return {
            "status": "added",
            "receipt_id": receipt.receipt_id,
            "total": str(receipt.total),
            "currency": receipt.currency,
        }

    def _require_grocy() -> None:
        if grocy_client is None:
            raise HTTPException(503, detail="Grocy not configured (set GROCY_URL and GROCY_API_KEY).")

    # Every decision is checked in full before anything is written, so a
    # rejected request leaves no half-made Product behind. New Grocy
    # products are created next, all of them before any local write, then
    # the decision and its links are saved, and only then are the receipts
    # it made ready pushed.

    def _check_grocy_choice(choice: _GrocyChoice | None) -> None:
        if choice is None or choice.kind == "not_in_grocy":
            return
        _require_grocy()
        if choice.kind == "existing" and choice.grocy_product_id is None:
            raise HTTPException(422, detail="Choose a Grocy product.")
        if choice.kind == "create" and grocy_store.get_defaults() is None:
            raise HTTPException(409, detail="Grocy Product Defaults are not configured yet.")

    def _check_product_choice(choice: _ProductChoice, state: ProductState) -> None:
        if (choice.product_id is None) == (choice.new_product is None):
            raise HTTPException(422, detail="Choose an existing Product or describe a new one.")
        if choice.product_id is not None and state.product(choice.product_id) is None:
            raise HTTPException(404, detail="Product not found.")
        _check_grocy_choice(choice.grocy)

    def _grocy_id_for(choice: _GrocyChoice, product_name: str) -> int | None:
        if choice.kind == "existing":
            return choice.grocy_product_id
        if choice.kind == "create":
            return create_grocy_product(choice.name or product_name, grocy_store, grocy_client)
        return None

    def _save_grocy_link(product_id: str, grocy_id: int | None) -> None:
        if grocy_id is None:
            product_store.mark_not_in_grocy(product_id)
        else:
            product_store.link_grocy(product_id, grocy_id)

    def _grocy_ids_for(choices: list[_ProductChoice], state: ProductState) -> list[int | None]:
        # Grocy has no transaction: a product created before a later failure
        # stays there, so the error names it for the user to pick on a retry.
        ids: list[int | None] = []
        created: list[str] = []
        for choice in choices:
            name = choice.new_product.name if choice.new_product else state.product(choice.product_id).name
            try:
                grocy_id = _grocy_id_for(choice.grocy, name) if choice.grocy is not None else None
            except httpx.HTTPError as exc:
                made = f" Already created in Grocy: {', '.join(created)}." if created else ""
                raise HTTPException(502, detail=f"Grocy rejected the request ({exc}).{made}") from exc
            if choice.grocy is not None and choice.grocy.kind == "create":
                created.append(f"{choice.grocy.name or name} (id {grocy_id})")
            ids.append(grocy_id)
        return ids

    def _apply_product_choices(choices: list[_ProductChoice], state: ProductState) -> list[str]:
        grocy_ids = _grocy_ids_for(choices, state)
        return [_save_product_choice(c, state, g) for c, g in zip(choices, grocy_ids)]

    def _apply_product_choice(choice: _ProductChoice, state: ProductState) -> str:
        return _apply_product_choices([choice], state)[0]

    def _save_product_choice(choice: _ProductChoice, state: ProductState, grocy_id: int | None) -> str:
        if choice.new_product is not None:
            new = choice.new_product
            product = product_store.create_product(
                new.name, origin="user", pack_count=new.pack_count, pack_size_value=new.pack_size_value,
                pack_size_unit=new.pack_size_unit, ean=new.ean,
            )
        else:
            product = state.product(choice.product_id)
        if choice.grocy is not None:
            _save_grocy_link(product.id, grocy_id)
        return product.id

    def _queue_submissions(names: set[tuple[str, str]]) -> None:
        if platform_client is not None:
            queue_decisions(Outbox(store.data_dir), store.all(), product_store.snapshot(), names)

    def _after_change(**touched) -> dict:
        pushed: list[str] = []
        if grocy_client is not None:
            pushed = push_newly_ready(
                store.all(), product_store.snapshot(), grocy_store, grocy_client, **touched,
            )
        _export()
        return {"pushed_receipt_ids": pushed}

    def _require_retailer(retailer: str) -> None:
        if not any(r.store.name == retailer for r in store.all()):
            raise HTTPException(422, detail=f"No receipts from {retailer}.")

    @app.get("/api/mappings/pending")
    def mappings_pending() -> dict:
        receipts = store.all()
        state = product_store.snapshot()
        stats = _price_stats(receipts, state)
        flagged = flagged_names(receipts, state)
        flagged_keys = {(f.retailer, f.name) for f in flagged}

        ambiguous = []
        undecided: dict[tuple[str, str], dict] = {}
        grocy_undecided: dict[str, Product] = {}
        for r in receipts:
            pushed = bool(grocy_store.get_push_state(r.receipt_id))
            for line in resolve_receipt(r, state):
                key = (r.store.name, line.name)
                if line.status == "ambiguous":
                    ambiguous.append({
                        "receipt_id": r.receipt_id, "index": line.index, "retailer": r.store.name,
                        "name": line.name, "price": _cents(line.effective_unit_price),
                        "purchased_at": r.purchased_at.isoformat(),
                        "candidates": [
                            _product_summary(state.product(pid), stats)
                            for pid in line.candidates if state.product(pid)
                        ],
                    })
                elif line.status == "implicit" and not pushed and key not in flagged_keys:
                    entry = undecided.setdefault(key, {
                        "retailer": r.store.name, "name": line.name, "purchases": 0,
                    })
                    entry["purchases"] += 1
                    entry["last_price"] = _cents(line.effective_unit_price)
                elif line.status == "decided" and grocy_client is not None and not pushed:
                    product = state.product(line.product_key)
                    if product is not None and not product.grocy_link_decided:
                        grocy_undecided[product.id] = product

        undecided_list = sorted(undecided.values(), key=lambda u: (-u["purchases"], u["name"]))
        conflicts = [
            {
                "retailer": c.retailer, "name": c.name, "version": c.version,
                "mine": {
                    "non_product": c.mine.non_product,
                    "products": [
                        _product_summary(state.product(pid), stats)
                        for pid in c.mine.product_ids if state.product(pid)
                    ],
                },
                "catalog": {
                    "non_product": c.catalog.non_product,
                    "products": [
                        {
                            **_product_summary(state.product(state.canonical_id(mp.product_id)), stats),
                            "band": mp.band.model_dump(mode="json") if mp.band else None,
                        }
                        for mp in c.catalog.products if state.product(state.canonical_id(mp.product_id))
                    ],
                },
            }
            for c in catalog_conflicts(state)
        ]
        return {
            "ambiguous": ambiguous,
            "flagged": [
                {
                    "retailer": f.retailer, "name": f.name,
                    "product_ids": (
                        state.mappings[(f.retailer, f.name)].product_ids
                        if (f.retailer, f.name) in state.mappings else []
                    ),
                    "purchases": [
                        {"receipt_id": p.receipt_id, "index": p.index,
                         "purchased_at": p.purchased_at.isoformat(), "price": _cents(p.price)}
                        for p in f.purchases
                    ],
                }
                for f in flagged
            ],
            "undecided": undecided_list,
            "grocy_undecided": [_product_summary(p, stats) for p in grocy_undecided.values()],
            "conflicts": conflicts,
            "count": (
                len(ambiguous) + len(flagged) + len(undecided_list) + len(grocy_undecided) + len(conflicts)
            ),
        }

    @app.post("/api/mappings")
    def decide_mapping(body: _MappingDecision) -> dict:
        _require_retailer(body.retailer)
        state = product_store.snapshot()
        if body.non_product == (body.product is not None):
            raise HTTPException(422, detail="Choose a Product or mark the name as a Non-Product Line.")
        if body.product is not None:
            _check_product_choice(body.product, state)
        try:
            if body.non_product:
                product_store.decide_mapping(body.retailer, body.name, non_product=True, decided_by="user")
            else:
                product_id = _apply_product_choice(body.product, state)
                product_store.decide_mapping(
                    body.retailer, body.name, product_ids=[product_id], decided_by="user",
                )
        except ValueError as exc:
            raise HTTPException(409, detail=str(exc)) from exc
        _queue_submissions({(body.retailer, body.name)})
        return _after_change(names={(body.retailer, body.name)})

    @app.post("/api/mappings/lines")
    def answer_line(body: _LineAnswer) -> dict:
        if not store.has(body.receipt_id):
            raise HTTPException(404, detail="Receipt not found.")
        receipt = store.load(body.receipt_id)
        if not 0 <= body.index < len(receipt.line_items) or receipt.line_items[body.index].tax_class is None:
            raise HTTPException(422, detail="No product line at that position.")
        state = product_store.snapshot()
        _check_product_choice(body.product, state)
        try:
            product_id = _apply_product_choice(body.product, state)
        except ValueError as exc:
            raise HTTPException(409, detail=str(exc)) from exc
        name = receipt.line_items[body.index].name
        product_store.assign_line(body.receipt_id, body.index, name=name, product_id=product_id)
        if platform_client is not None:
            state = product_store.snapshot()
            line = resolve_receipt(receipt, state)[body.index]
            queue_decision(
                Outbox(store.data_dir), (receipt.store.name, name, product_id), line.effective_unit_price, state,
            )
        return _after_change(receipt_ids={body.receipt_id})

    @app.post("/api/mappings/splits")
    def split_name(body: _SplitDecision) -> dict:
        _require_retailer(body.retailer)
        if body.confirm_single:
            product_store.confirm_single(body.retailer, body.name)
            return _after_change(names={(body.retailer, body.name)})

        if len(body.products) < 2 or len(body.boundaries) != len(body.products) - 1:
            raise HTTPException(422, detail="A split needs two or more Products and one boundary between each pair.")
        if any(a >= b for a, b in zip(body.boundaries, body.boundaries[1:])):
            raise HTTPException(422, detail="Boundaries must go from low to high.")
        state = product_store.snapshot()
        for choice in body.products:
            _check_product_choice(choice, state)
        purchases = purchases_by_name(store.all(), product_store.snapshot()).get((body.retailer, body.name), [])
        counts = [0] * len(body.products)
        for p in purchases:
            counts[band_index(body.boundaries, p.price)] += 1
        if 0 in counts:
            raise HTTPException(422, detail="Each Product needs at least one past purchase between its boundaries.")

        try:
            product_ids = _apply_product_choices(body.products, state)
        except ValueError as exc:
            raise HTTPException(409, detail=str(exc)) from exc
        product_store.split_name(body.retailer, body.name, product_ids=product_ids, boundaries=body.boundaries)
        _queue_submissions({(body.retailer, body.name)})
        return _after_change(names={(body.retailer, body.name)})

    @app.post("/api/mappings/conflicts")
    def answer_conflict(body: _ConflictChoice) -> dict:
        state = product_store.snapshot()
        conflict = next(
            (c for c in catalog_conflicts(state) if (c.retailer, c.name, c.version) == (body.retailer, body.name, body.version)),
            None,
        )
        if conflict is None:
            raise HTTPException(404, detail="No such conflict with the catalog.")
        if body.keep == "mine":
            product_store.keep_mine(body.retailer, body.name, body.version)
        else:
            product_store.remove_mapping(body.retailer, body.name)
        return _after_change(names={(body.retailer, body.name)})

    @app.get("/api/products")
    def list_products() -> list[dict]:
        state = product_store.snapshot()
        stats = _price_stats(store.all(), state)
        names: dict[str, list[dict]] = defaultdict(list)
        for m in state.mappings.values():
            for pid in m.product_ids:
                names[pid].append({"retailer": m.retailer, "name": m.name})
        return [
            _product_summary(p, stats, names=names[p.id])
            for p in sorted(state.products.values(), key=lambda p: p.name.lower())
        ]

    def _require_product(product_id: str) -> Product:
        product = product_store.get_product(product_id)
        if product is None:
            raise HTTPException(404, detail="Product not found.")
        return product

    @app.put("/api/products/{product_id}")
    def edit_product(product_id: str, body: _ProductEdit) -> dict:
        _require_product(product_id)
        try:
            product = product_store.update_product(product_id, **body.model_dump(exclude_unset=True))
        except ValidationError as exc:
            raise HTTPException(422, detail=exc.errors()[0]["msg"]) from exc
        _export()
        return product.model_dump(mode="json")

    @app.put("/api/products/{product_id}/grocy-link")
    def change_grocy_link(product_id: str, body: _GrocyLinkChange) -> dict:
        _require_grocy()
        product = product_store.snapshot().product(product_id)
        if product is None:
            raise HTTPException(404, detail="Product not found.")
        if body.kind == "none":
            product_store.clear_grocy_link(product_id)
        else:
            choice = _GrocyChoice(kind=body.kind, grocy_product_id=body.grocy_product_id, name=body.name)
            _check_grocy_choice(choice)
            try:
                grocy_id = _grocy_id_for(choice, product.name)
            except ValueError as exc:
                raise HTTPException(409, detail=str(exc)) from exc
            except httpx.HTTPError as exc:
                raise HTTPException(502, detail=f"Grocy rejected the request ({exc}).") from exc
            _save_grocy_link(product_id, grocy_id)
        return _after_change(product_ids={product_id})


    offer_store = OfferStore(store.data_dir)

    def _offers_payload() -> dict:
        receipts = store.all()
        setting = offer_store.card_setting(OFFERS_RETAILER)
        detected = card_detected(receipts, OFFERS_RETAILER)
        card = {"setting": setting, "detected": detected, "active": card_active(setting, detected)}
        fetched = offer_store.latest()
        if fetched is None:
            return {
                "store_number": kaufland_store_number(receipts), "fetched_at": None,
                "loyalty_card": card, "periods": [], "to_confirm": [],
            }
        state = product_store.snapshot()
        view = view_offers(fetched, receipts, state, offer_store, card=card["active"])
        periods: dict[tuple, list[dict]] = defaultdict(list)
        for offer, verdicts in view.judged:
            periods[(offer.sales_from, offer.sales_to)].append(
                {**_offer_summary(offer), "verdicts": [_verdict_json(v) for v in verdicts]}
            )
        return {
            "store_number": fetched.store_number,
            "fetched_at": fetched.fetched_at.isoformat(),
            "loyalty_card": card,
            "periods": [
                {"sales_from": start.isoformat(), "sales_to": end.isoformat(), "offers": offers}
                for (start, end), offers in sorted(periods.items())
            ],
            "to_confirm": [
                {
                    "offer": _offer_summary(offer),
                    "candidates": [
                        {"key": key, "name": product_label(key, view.bought[key], state),
                         "purchases": len(view.bought[key].prices)}
                        for key in keys
                    ],
                }
                for offer, keys in view.to_confirm
            ],
        }

    @app.get("/api/offers")
    def get_offers() -> dict:
        return _offers_payload()

    @app.post("/api/offers/fetch")
    def fetch_store_offers() -> dict:
        store_number = kaufland_store_number(store.all())
        if store_number is None:
            raise HTTPException(409, detail="No Kaufland receipts yet, so there is no store to fetch offers for.")
        try:
            refresh_offers(store_number, offer_fetcher, offer_store)
        except OfferPageError as exc:
            raise HTTPException(502, detail=str(exc)) from exc
        return _offers_payload()

    @app.post("/api/offers/confirmations")
    def confirm_offer(body: _OfferConfirmation) -> dict:
        fetched = offer_store.latest()
        offer = next((o for o in fetched.offers if o.number == body.number), None) if fetched else None
        if offer is None:
            raise HTTPException(404, detail="No such offer among the offers fetched last.")
        state = product_store.snapshot()
        bought = purchases_at_store(store.all(), state, fetched.store_number)
        unknown = [k for k in body.product_keys if k not in bought]
        if unknown:
            raise HTTPException(422, detail="Only Products you bought at this store can be confirmed.")
        confirm(offer_store, offer, body.product_keys, state, outbox=Outbox(store.data_dir))
        return _offers_payload()

    @app.put("/api/offers/loyalty-card")
    def set_loyalty_card(body: _LoyaltyCardSetting) -> dict:
        offer_store.set_card_setting(OFFERS_RETAILER, body.setting)
        return _offers_payload()

    @app.get("/api/grocy/pending")
    def grocy_pending() -> list[dict]:
        """Receipts with failed Grocy Push Attempts, and push-ready receipts
        nothing has pushed yet (such as those the migration made ready),
        which wait for the user to ask. Undecided names are the Mapping
        page's business."""
        result = []
        state = product_store.snapshot()
        for r in store.all():
            push_state = grocy_store.get_push_state(r.receipt_id)
            failed = [
                {"index": i, "name": r.line_items[i].name, "error": s.error}
                for i, s in push_state.items()
                if s.status == "failed"
            ]
            ready_to_push = False
            if grocy_client is not None and not push_state:
                lines = resolve_receipt(r, state)
                ready_to_push = push_readiness(lines, state) and any(
                    line.status == "decided" and state.product(line.product_key).grocy_product_id is not None
                    for line in lines
                )
            if failed or ready_to_push:
                result.append({
                    "receipt_id": r.receipt_id,
                    "purchased_at": r.purchased_at.isoformat(),
                    "store_name": r.store.name,
                    "total": str(r.total),
                    "currency": r.currency,
                    "failed": failed,
                    "ready_to_push": ready_to_push,
                })
        return result

    @app.get("/api/grocy/search")
    def grocy_search(q: str) -> list[dict]:
        _require_grocy()
        return [p.model_dump() for p in grocy_client.search_products(q)]

    @app.post("/api/grocy/receipts/{receipt_id}/retry")
    def grocy_retry(receipt_id: str) -> dict:
        _require_grocy()
        if not store.has(receipt_id):
            raise HTTPException(404, detail="Receipt not found.")
        receipt = store.load(receipt_id)
        state = product_store.snapshot()
        if not push_readiness(resolve_receipt(receipt, state), state):
            raise HTTPException(409, detail="Receipt is not fully mapped yet.")
        all_ok = push_receipt(receipt, state, grocy_store, grocy_client)
        return {"all_pushed": all_ok}

    @app.get("/api/grocy/settings")
    def grocy_get_settings() -> dict:
        defaults = grocy_store.get_defaults()
        connected = grocy_client is not None and grocy_client.check_connection()
        locations = grocy_client.list_locations() if grocy_client else []
        quantity_units = grocy_client.list_quantity_units() if grocy_client else []
        return {
            "connected": connected,
            "defaults": defaults.model_dump() if defaults else None,
            "locations": [loc.model_dump() for loc in locations],
            "quantity_units": [q.model_dump() for q in quantity_units],
        }

    @app.put("/api/grocy/settings")
    def grocy_put_settings(body: GrocyProductDefaults) -> dict:
        grocy_store.set_defaults(body)
        return {"status": "ok"}

    public_dir = web_dir / "public"
    public_dir.mkdir(parents=True, exist_ok=True)
    app.mount("/", StaticFiles(directory=public_dir, html=True), name="static")

    return app
