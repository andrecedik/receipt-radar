"""Moving v1 Grocy mappings into Products, once, and the split check that
flags names whose prices suggest several Products (see CONTEXT.md's
Product, Product Mapping and Price Band terms).

v1 kept one Product Mapping per raw receipt name in
``<data_dir>/grocy/mappings.json``: a Grocy product id, or a skip. The
migration turns each mapped name into its own Product with the same Grocy
link, so no link is lost and nothing is created in Grocy. A skip becomes a
Non-Product Line when it is a known deposit or discount, otherwise a
Product explicitly kept out of Grocy -- skipping it was the user's choice.
The old file is kept as ``mappings.v1.json``.
"""

from __future__ import annotations

import fcntl
import json
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from .grocy_store import GrocyStore, LineItemPushState
from .models import Receipt
from .non_product_names import is_builtin_non_product
from .product_resolution import resolve_receipt
from .products import ProductState, ProductStore

SCHEMA_VERSION = 1


@dataclass
class MigrationReport:
    products: int = 0
    grocy_links: int = 0
    kept_out_of_grocy: int = 0
    non_product_lines: int = 0
    # v1 names no stored receipt carries any more: their Product (and
    # Grocy link) is kept, but there is no retailer to map them under.
    names_without_receipts: list[str] = field(default_factory=list)


def ensure_migrated(data_dir: Path, receipts: list[Receipt]) -> MigrationReport | None:
    """Migrates v1 mappings if that hasn't happened yet. Returns the report,
    or None when the store was already migrated. Safe to call on every
    start: an exclusive lock keeps two commands starting together from
    both migrating and writing different Product ids."""
    product_store = ProductStore(data_dir)
    if product_store.schema_version() >= SCHEMA_VERSION:
        return None
    with (product_store.products_dir / "migration.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if product_store.schema_version() >= SCHEMA_VERSION:
            return None
        return _migrate(data_dir, product_store, receipts)


def _migrate(data_dir: Path, product_store: ProductStore, receipts: list[Receipt]) -> MigrationReport:
    report = MigrationReport()
    v1_path = data_dir / "grocy" / "mappings.json"
    v1 = json.loads(v1_path.read_text("utf-8")) if v1_path.exists() else {}

    # Where each name occurs, so it can be mapped at every retailer it was
    # bought from, and whether it ever occurs as a real (taxed) item.
    retailers: dict[str, set[str]] = defaultdict(set)
    taxed: dict[tuple[str, str], bool] = defaultdict(bool)
    for r in receipts:
        for li in r.line_items:
            retailers[li.name].add(r.store.name)
            taxed[(r.store.name, li.name)] |= li.tax_class is not None

    kept_out: set[tuple[str, str]] = set()
    for name, entry in v1.items():
        skipped = entry.get("skipped", False)
        at = sorted(retailers.get(name, ()))
        if not at:
            report.names_without_receipts.append(name)

        if skipped:
            product_retailers = [
                r for r in at
                if not is_builtin_non_product(r, name) and taxed[(r, name)]
            ]
            for retailer in at:
                if retailer not in product_retailers:
                    product_store.decide_mapping(retailer, name, non_product=True, decided_by="migration")
                    report.non_product_lines += 1
            if not product_retailers and at:
                continue
            product = product_store.create_product(name, origin="migration", not_in_grocy=True)
            report.kept_out_of_grocy += 1
            kept_out.update((r, name) for r in product_retailers)
        else:
            product = product_store.create_product(
                name, origin="migration", grocy_product_id=entry["grocy_product_id"],
            )
            report.grocy_links += 1
            product_retailers = at
        report.products += 1
        for retailer in product_retailers:
            product_store.decide_mapping(retailer, name, product_ids=[product.id], decided_by="migration")

    _record_skipped_lines_as_unlinked(data_dir, receipts, kept_out)

    product_store.set_schema_version(SCHEMA_VERSION)
    if v1_path.exists():
        v1_path.rename(v1_path.with_name("mappings.v1.json"))
    return report


def _record_skipped_lines_as_unlinked(
    data_dir: Path, receipts: list[Receipt], kept_out: set[tuple[str, str]]
) -> None:
    """v1 recorded nothing for skipped lines. On a receipt that was already
    pushed, such a line now needs an "unlinked" entry, or linking its
    Product to Grocy later would push that old purchase."""
    grocy_store = GrocyStore(data_dir=data_dir)
    for r in receipts:
        state = grocy_store.get_push_state(r.receipt_id)
        if not state:
            continue
        for index, li in enumerate(r.line_items):
            if index in state or li.tax_class is None or (r.store.name, li.name) not in kept_out:
                continue
            grocy_store.set_push_state(r.receipt_id, index, LineItemPushState(status="unlinked"))


# -- split check ------------------------------------------------------------

MIN_PURCHASES = 3
SPAN_FACTOR = 2


@dataclass(frozen=True)
class Purchase:
    receipt_id: str
    index: int
    purchased_at: datetime
    price: Decimal  # effective unit price, after the line's own discounts


@dataclass(frozen=True)
class FlaggedName:
    retailer: str
    name: str
    purchases: list[Purchase]


def purchases_by_name(receipts: list[Receipt], state: ProductState) -> dict[tuple[str, str], list[Purchase]]:
    """Every purchase that isn't a Non-Product Line, per retailer + name,
    oldest first."""
    result: dict[tuple[str, str], list[Purchase]] = defaultdict(list)
    for r in sorted(receipts, key=lambda r: r.purchased_at):
        for line in resolve_receipt(r, state):
            if line.status == "non_product":
                continue
            result[(r.store.name, line.name)].append(
                Purchase(r.receipt_id, line.index, r.purchased_at, line.effective_unit_price)
            )
    return result


def flagged_names(receipts: list[Receipt], state: ProductState) -> list[FlaggedName]:
    """Names bought at least three times whose highest price is at least
    twice the lowest, and that nobody has reviewed yet -- a likely sign of
    several Products (sizes) printed under one receipt name."""
    flagged = []
    for (retailer, name), purchases in purchases_by_name(receipts, state).items():
        if (retailer, name) in state.split_reviews or len(purchases) < MIN_PURCHASES:
            continue
        prices = [p.price for p in purchases]
        if min(prices) > 0 and max(prices) >= SPAN_FACTOR * min(prices):
            flagged.append(FlaggedName(retailer, name, purchases))
    return sorted(flagged, key=lambda f: (f.retailer, f.name))
