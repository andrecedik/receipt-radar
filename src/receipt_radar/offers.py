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
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from .catalog import CatalogProduct, OfferCoverageSubmission
from .json_files import read_json, write_json
from .models import Receipt
from .offers_kaufland import Offer, OfferPageError
from .pack_size import describe, in_base_unit, total_size
from .price_integrity import Verdict, judge
from .product_resolution import resolve_receipt
from .products import Product, ProductState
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


def card_active(setting: CardSetting, detected: bool) -> bool:
    """Whether to judge on card prices: the setting, unless it leaves it to
    the receipts."""
    return detected if setting == "detected" else setting == "yes"


def has_loyalty_card(receipts: list[Receipt], retailer: str, offers: OfferStore) -> bool:
    return card_active(offers.card_setting(retailer), card_detected(receipts, retailer))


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


# Words on offers and receipts that say nothing about which product it is:
# packaging, origin, size and marketing words, and Kaufland's house-brand
# prefixes on receipts (KLC., KBio., KVeg., KFav.).
_FILLER = {
    "oder", "und", "mit", "versch", "sorten", "packg", "pet", "dtsch", "bio", "xxl", "mini", "minis",
    "premium", "pro", "classic", "original", "klc", "kbio", "kveg", "kfav",
}


@lru_cache(maxsize=4096)
def _words(text: str) -> tuple[str, ...]:
    """The words of a name that can tell products apart, in order: three
    letters or more, without umlauts or accents, and without filler."""
    text = text.lower().replace("ß", "ss")
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return tuple(w for w in re.findall(r"[a-z]{3,}", text) if w not in _FILLER)


@dataclass
class StorePurchases:
    """What the user paid for one Product (or undecided name) at one store,
    and the receipt names it was bought under."""

    names: set[str] = field(default_factory=set)
    prices: list[Decimal] = field(default_factory=list)


def purchases_at_store(receipts: list[Receipt], state: ProductState, store_number: str) -> dict[str, StorePurchases]:
    bought: dict[str, StorePurchases] = {}
    at_store = [r for r in receipts if r.receipt_id.startswith(f"kaufland-{store_number}-")]
    for r in sorted(at_store, key=lambda r: r.purchased_at):
        for line in resolve_receipt(r, state):
            if line.has_product:
                entry = bought.setdefault(line.product_key, StorePurchases())
                entry.names.add(line.name)
                entry.prices.append(line.effective_unit_price)
    return bought


def _fits(name: str, offer_words: set[str]) -> bool:
    """A receipt or Product name fits an offer when the offer names its
    first word, usually the product or brand, and at least half its words.
    "Paprika rot" doesn't fit an offer for red tomatoes."""
    words = _words(name)
    return bool(words) and words[0] in offer_words and len(set(words) & offer_words) * 2 >= len(set(words))


def candidates(offer: Offer, bought: dict[str, StorePurchases], state: ProductState) -> list[str]:
    """Products the user bought at the store whose name fits the offer's
    brand and description, most bought first."""
    offer_words = set(_words(f"{offer.title} {offer.subtitle}"))
    found = []
    for key, purchases in bought.items():
        product = state.product(key)
        names = [*purchases.names, *([product.name] if product else [])]
        if any(_fits(name, offer_words) for name in names):
            found.append(key)
    return sorted(found, key=lambda key: -len(bought[key].prices))


class ProductVerdict(BaseModel):
    """An offer judged for one Product the user buys at that store."""

    offer_number: str
    product_key: str
    product_name: str
    purchases: int
    compared_price: Decimal  # per ``per_unit`` of this Product when set
    with_card: bool
    per_unit: str | None = None  # e.g. "100 g": another pack size of the same Product Line
    comparable: bool = True
    verdict: Verdict | None = None  # None: not comparable, or fewer than two purchases


_SIZE = re.compile(
    r"(?:(\d+)\s*[x×]\s*)?(\d+(?:,\d+)?)(?:\s*-\s*(\d+(?:,\d+)?))?\s*-?(kg|g|ml|l)\b", re.IGNORECASE,
)


def _offer_size(unit_text: str) -> tuple[Decimal, Decimal, str] | None:
    """The size range of the whole pack an offer names, in g or ml: 218 to
    250 g for "je 218 - 250-g-Tafel", 10,000 ml for a crate written
    "je Ka. 20 x 0,5-l-Fl.". "je 8 St. = 400-g-Packg." already names the
    whole pack."""
    match = _SIZE.search(unit_text)
    if not match:
        return None
    pieces = int(match.group(1) or 1)
    low = Decimal(match.group(2).replace(",", "."))
    high = Decimal((match.group(3) or match.group(2)).replace(",", "."))
    (low, base), (high, _) = in_base_unit(low, match.group(4)), in_base_unit(high, match.group(4))
    return low * pieces, high * pieces, base


_COUNT = re.compile(r"(?:(\d+)\s*[x×]\s*)?(\d+)(?:\s*-\s*(\d+))?[\s-]*(?:Stück|St\b|Blatt)", re.IGNORECASE)


def _offer_counts(unit_text: str) -> list[tuple[int, int]] | None:
    """The piece counts an offer without a weight or volume can stand for,
    as ranges: 2 for "je 2-St.-Packg.", 28 to 46 for "je 28 - 46-St.-Packg.",
    1 for "je Stück". "je Packg. = 20 x 130 Blatt" is 20 rolls or 2,600
    sheets, depending on what the user counted. None: no count."""
    if re.fullmatch(r"je\s+Stück", unit_text.strip(), re.IGNORECASE):
        return [(1, 1)]
    match = _COUNT.search(unit_text)
    if not match:
        return None
    low, high = int(match.group(2)), int(match.group(3) or match.group(2))
    if match.group(1) is None:
        return [(low, high)]
    packs = int(match.group(1))
    return [(packs, packs), (packs * low, packs * high)]


def _pack_size(product: Product | CatalogProduct) -> tuple[Decimal, str] | None:
    """What the whole pack holds, in g or ml."""
    return total_size(product.pack_count, product.pack_size_value, product.pack_size_unit)


def _catalog_product(key: str, state: ProductState) -> CatalogProduct | None:
    catalog = state.catalogs.get(RETAILER)
    if catalog is None:
        return None
    for product in catalog.products:
        if product.id == key or state.aliases.get(product.id) == key:
            return product
    return None


def product_label(key: str, purchases: StorePurchases, state: ProductState) -> str:
    """The Product's name, or for a name nobody decided yet, that name."""
    product = state.product(key)
    return product.name if product else sorted(purchases.names)[0]


def offer_verdicts(
    offer: Offer, covered: list[str], bought: dict[str, StorePurchases], state: ProductState, *, card: bool,
) -> list[ProductVerdict]:
    """One verdict per covered Product the user bought at the store, plus,
    from the catalog's Product Lines only, per unit for the user's other
    pack sizes of a covered Product."""
    with_card = card and offer.card_price is not None
    price = offer.card_price if with_card else offer.price
    offer_size = _offer_size(offer.unit)
    results: list[ProductVerdict] = []

    def add(key: str, compared: Decimal, *, per_unit: str | None = None, comparable: bool = True) -> None:
        purchases = bought[key]
        results.append(ProductVerdict(
            offer_number=offer.number, product_key=key, product_name=product_label(key, purchases, state),
            purchases=len(purchases.prices), compared_price=compared, with_card=with_card,
            per_unit=per_unit, comparable=comparable,
            verdict=judge(purchases.prices, compared) if comparable else None,
        ))

    judged = set()
    for key in covered:
        if key in bought and key not in judged:
            judged.add(key)
            product = state.product(key)
            size = _pack_size(product) if product else None
            if offer_size is None:
                # Without a weight or volume, a count of pieces has to match.
                counts = _offer_counts(offer.unit)
                fits = counts is None or product is None or any(lo <= product.pack_count <= hi for lo, hi in counts)
            else:
                fits = size is None or size[1] != offer_size[2] or offer_size[0] <= size[0] <= offer_size[1]
            add(key, price, comparable=fits)

    for key in covered:
        offered = _catalog_product(key, state)
        if offered is None or offered.product_line_id is None:
            continue
        offered_size = _pack_size(offered)
        for other in bought:
            if other in judged:
                continue
            mine = _catalog_product(other, state)
            if mine is None or mine.product_line_id != offered.product_line_id:
                continue
            judged.add(other)
            my_size = _pack_size(mine)
            if offered_size is None or my_size is None or offered_size[1] != my_size[1]:
                add(other, price, comparable=False)
            else:
                add(other, price / offered_size[0] * my_size[0],
                    per_unit=describe(mine.pack_count, mine.pack_size_value, mine.pack_size_unit))
    return results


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


@dataclass
class OffersView:
    """Everything the Offers page shows for the offers fetched last."""

    judged: list[tuple[Offer, list[ProductVerdict]]]
    to_confirm: list[tuple[Offer, list[str]]]
    bought: dict[str, StorePurchases]


def _most_bought_first(to_confirm: list[tuple[Offer, list[str]]], bought: dict[str, StorePurchases]) -> None:
    to_confirm.sort(key=lambda item: -max(len(bought[key].prices) for key in item[1]))


def view_offers(
    fetched: FetchedOffers, receipts: list[Receipt], state: ProductState, offers: OfferStore, *, card: bool,
) -> OffersView:
    bought = purchases_at_store(receipts, state, fetched.store_number)
    confirmations = offers.confirmations()
    view = OffersView(judged=[], to_confirm=[], bought=bought)
    for offer in fetched.offers:
        covered = covered_products(offer, state, confirmations)
        if covered is None:
            proposed = candidates(offer, bought, state)
            if proposed:
                view.to_confirm.append((offer, proposed))
            continue
        verdicts = offer_verdicts(offer, covered, bought, state, card=card)
        if verdicts:
            view.judged.append((offer, verdicts))
    _most_bought_first(view.to_confirm, bought)
    return view


def refresh_offers(store_number: str, fetch: Callable[[str], list[Offer]], offers: OfferStore) -> FetchedOffers:
    """Fetches the store's offers and keeps them as the offers fetched last.
    Raises OfferPageError, keeping the previous offers, when the fetch fails."""
    fetched = FetchedOffers(store_number=store_number, fetched_at=datetime.now(), offers=fetch(store_number))
    offers.save_latest(fetched)
    return fetched
