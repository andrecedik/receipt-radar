"""Which of the user's Products an Offer covers, whether the user has a
Loyalty Card, and the offers fetched last (see CONTEXT.md's Offer, Offer
Coverage and Loyalty Card terms).

Coverage comes from the Product Catalog when it lists the offer number.
Otherwise the user confirms it once, from candidates proposed by name.
Name matching alone pairs unrelated things, so a candidate is never used
until the user confirms it.

Everything is kept under ``<data_dir>/offers/``.
"""

from __future__ import annotations

import re
import threading
import unicodedata
import uuid
from datetime import date, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from .catalog import OfferCoverageSubmission
from .json_files import read_json, write_json
from .models import Receipt
from .offers_kaufland import Offer
from .product_resolution import resolve_receipt
from .products import ProductState
from .submissions import Outbox, product_ref

RETAILER = "Kaufland"
CARD_DISCOUNT_LINES = {"Kaufland": {"K Card Rabatt", "K Card XTRA Rabatt"}}

CardSetting = Literal["detected", "yes", "no"]


class FetchedOffers(BaseModel):
    store_number: str
    fetched_at: datetime
    offers: list[Offer]


class Confirmation(BaseModel):
    """The user's answer for one offer number: the Products it covers,
    possibly none. Kept with the offer's brand and description, so it stops
    applying if Kaufland reuses the number for something else."""

    number: str
    title: str
    subtitle: str
    sales_from: date
    sales_to: date
    product_keys: list[str]
    confirmed_at: datetime


_lock = threading.Lock()


class OfferStore:
    def __init__(self, data_dir: Path) -> None:
        self._dir = data_dir / "offers"
        self._latest = self._dir / "latest.json"
        self._confirmations = self._dir / "confirmations.json"
        self._settings = self._dir / "settings.json"

    def _write(self, path: Path, data) -> None:
        self._dir.mkdir(parents=True, exist_ok=True)
        write_json(path, data)

    def latest(self) -> FetchedOffers | None:
        data = read_json(self._latest, None)
        return FetchedOffers.model_validate(data) if data else None

    def save_latest(self, fetched: FetchedOffers) -> None:
        self._write(self._latest, fetched.model_dump(mode="json"))

    def confirmations(self) -> dict[str, Confirmation]:
        return {
            number: Confirmation.model_validate(c)
            for number, c in read_json(self._confirmations, {}).items()
        }

    def save_confirmation(self, confirmation: Confirmation) -> None:
        with _lock:
            stored = read_json(self._confirmations, {})
            stored[confirmation.number] = confirmation.model_dump(mode="json")
            self._write(self._confirmations, stored)

    def card_setting(self, retailer: str) -> CardSetting:
        return read_json(self._settings, {}).get("loyalty_card", {}).get(retailer, "detected")

    def set_card_setting(self, retailer: str, setting: CardSetting) -> None:
        with _lock:
            stored = read_json(self._settings, {})
            stored.setdefault("loyalty_card", {})[retailer] = setting
            self._write(self._settings, stored)


def card_detected(receipts: list[Receipt], retailer: str) -> bool:
    """Whether any receipt at the retailer carries a card discount line."""
    names = CARD_DISCOUNT_LINES.get(retailer, set())
    return any(
        item.name in names
        for r in receipts if r.store.name == retailer
        for item in r.line_items
    )


def has_loyalty_card(receipts: list[Receipt], retailer: str, offers: OfferStore) -> bool:
    setting = offers.card_setting(retailer)
    if setting == "detected":
        return card_detected(receipts, retailer)
    return setting == "yes"


def _current_key(key: str, state: ProductState) -> str:
    """A confirmed name nobody had decided yet stands for its Product once
    the name is decided as exactly one Product."""
    if not key.startswith("implicit:"):
        return state.canonical_id(key)
    _, retailer, name = key.split(":", 2)
    mapping = state.mappings.get((retailer, name))
    if mapping and len(mapping.product_ids) == 1:
        return mapping.product_ids[0]
    catalog_mapping = state.catalog_mapping(retailer, name)
    if catalog_mapping and len(catalog_mapping.product_ids) == 1:
        return state.canonical_id(catalog_mapping.product_ids[0])
    return key


def covered_products(offer: Offer, state: ProductState, confirmations: dict[str, Confirmation]) -> list[str] | None:
    """The Products (or undecided names) the offer covers, or None when
    nobody has said yet."""
    catalog = state.catalogs.get(RETAILER)
    if catalog:
        for coverage in catalog.offer_coverage:
            if coverage.offer_number == offer.number:
                return [state.canonical_id(pid) for pid in coverage.product_ids]
    confirmation = confirmations.get(offer.number)
    if confirmation and (confirmation.title, confirmation.subtitle) == (offer.title, offer.subtitle):
        return [_current_key(k, state) for k in confirmation.product_keys]
    return None


# Words on offers and receipts that say nothing about the product.
_FILLER = {"je", "oder", "und", "versch", "sorten", "packg", "fl", "pet", "dtsch", "kl", "st", "bio",
           "g", "kg", "ml", "l", "k"}


def _tokens(text: str) -> set[str]:
    text = text.lower().replace("ß", "ss")
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return {t for t in re.findall(r"[a-z]{2,}", text) if t not in _FILLER}


def bought(receipts: list[Receipt], state: ProductState, retailer: str = RETAILER) -> dict[str, set[str]]:
    """Each Product (or undecided name) the user bought at the retailer,
    with the receipt names it was bought under."""
    names: dict[str, set[str]] = {}
    for r in receipts:
        if r.store.name != retailer:
            continue
        for line in resolve_receipt(r, state):
            if line.has_product:
                names.setdefault(line.product_key, set()).add(line.name)
    return names


def candidates(offer: Offer, receipts: list[Receipt], state: ProductState) -> list[str]:
    """Products the user bought whose name shares at least half its words
    with the offer's brand and description."""
    offer_tokens = _tokens(f"{offer.title} {offer.subtitle}")
    found = []
    for key, receipt_names in bought(receipts, state).items():
        product = state.product(key)
        texts = [*receipt_names, *([product.name] if product else [])]
        for text in texts:
            tokens = _tokens(text)
            if tokens and len(tokens & offer_tokens) * 2 >= len(tokens):
                found.append(key)
                break
    return found


def confirm(
    offers: OfferStore, offer: Offer, product_keys: list[str], state: ProductState, *, outbox: Outbox | None = None,
) -> None:
    """Stores which Products the offer covers. With an outbox, also queues
    an Offer Coverage submission for the Products that aren't just an
    undecided name: offer number and Products only, never the period."""
    offers.save_confirmation(Confirmation(
        number=offer.number, title=offer.title, subtitle=offer.subtitle,
        sales_from=offer.sales_from, sales_to=offer.sales_to,
        product_keys=product_keys, confirmed_at=datetime.now(),
    ))
    known = [k for k in product_keys if state.product(k)]
    if outbox is not None and known:
        outbox.queue(OfferCoverageSubmission(
            id=str(uuid.uuid4()), retailer=RETAILER, offer_number=offer.number,
            products=[product_ref(k, state) for k in known],
        ))
