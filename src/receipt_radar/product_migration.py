"""Moving v1 Grocy mappings into Products, once (see CONTEXT.md's Product
and Product Mapping terms).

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
from pathlib import Path

from .grocy_store import GrocyStore, LineItemPushState
from .models import Receipt
from .non_product_names import is_builtin_non_product
from .products import ProductStore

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
    # A run that was cut off leaves part of its Products behind without the
    # schema version; start over rather than create a second set.
    product_store.clear()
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
                name, origin="migration", grocy_product_id=entry.get("grocy_product_id"),
            )
            report.grocy_links += 1
            product_retailers = at
        report.products += 1
        for retailer in product_retailers:
            product_store.decide_mapping(retailer, name, product_ids=[product.id], decided_by="migration")

    _record_skipped_lines_as_unlinked(data_dir, receipts, kept_out, set(v1))

    product_store.set_schema_version(SCHEMA_VERSION)
    if v1_path.exists():
        v1_path.rename(v1_path.with_name("mappings.v1.json"))
    return report


def _record_skipped_lines_as_unlinked(
    data_dir: Path, receipts: list[Receipt], kept_out: set[tuple[str, str]], v1_names: set[str]
) -> None:
    """v1 recorded nothing for skipped lines. On a receipt that was already
    pushed, such a line now needs an "unlinked" entry, or linking its
    Product to Grocy later would push that old purchase. A receipt whose
    lines were all skipped has no push state at all, so every receipt v1
    had a decision for on each line counts as pushed."""
    grocy_store = GrocyStore(data_dir=data_dir)
    for r in receipts:
        state = grocy_store.get_push_state(r.receipt_id)
        if not state and not all(li.name in v1_names for li in r.line_items):
            continue
        for index, li in enumerate(r.line_items):
            if index in state or li.tax_class is None or (r.store.name, li.name) not in kept_out:
                continue
            grocy_store.set_push_state(r.receipt_id, index, LineItemPushState(status="unlinked"))
