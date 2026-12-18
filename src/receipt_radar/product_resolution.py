"""What each line of a receipt is: a Product, a Non-Product Line, or a line
whose price fits more than one Product (see CONTEXT.md's Product, Product
Mapping, Non-Product Line and Price Band terms).

Price Integrity, the web export, Grocy Push Readiness and the Mapping page
all ask this one function, so they can never disagree about a line.

For one line, in order:

1. A discount line (no tax class) is a Non-Product Line, whatever its name.
2. The user's answer for that very line, if its receipt name still matches.
3. The Product Mapping for retailer + name, decided by the user or by the
   migration: a Non-Product Line, one Product, or several Products told
   apart by the split's price boundaries -- the line's price after its own
   discounts picks one.
4. The Product Catalog's mapping for retailer + name, whose Price Bands
   tell several Products apart the same way.
5. The built-in Non-Product list.
6. Otherwise the name is its own implicit Product until someone decides it.

A catalog Product that came from one of this installation's own Products
resolves to that local Product, so both share one price history.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from .models import Receipt
from .non_product_names import is_builtin_non_product
from .line_prices import attach_item_discounts, effective_unit_price
from .catalog import CatalogMapping
from .products import Mapping, ProductState

Status = Literal["decided", "implicit", "ambiguous", "non_product"]
Source = Literal["user", "migration", "catalog", "builtin", "implicit", "discount"]


@dataclass(frozen=True)
class LineResolution:
    index: int
    name: str
    status: Status
    source: Source
    product_key: str | None = None  # a Product id, or an implicit key
    candidates: tuple[str, ...] = ()  # Product ids, for an ambiguous line
    effective_unit_price: Decimal | None = None  # None for discount lines

    @property
    def has_product(self) -> bool:
        """Whether the line counts as a purchase of one known Product, in
        price history and Price Integrity."""
        return self.status in ("decided", "implicit")


def implicit_key(retailer: str, name: str) -> str:
    """The key of the Product a name stands for while nobody has decided
    it. Derived, never stored, so deciding the name later needs no
    migration: its history simply resolves to the decided Product."""
    return f"implicit:{retailer}:{name}"


def band_index(boundaries: list[Decimal], price: Decimal) -> int:
    """Which Price Band a price falls in, given ascending boundaries: a price
    equal to a boundary belongs to the band above it."""
    return bisect_right(boundaries, price)


def _pick_by_boundaries(
    product_ids: list[str], boundaries: list[Decimal], price: Decimal
) -> str | None:
    if len(boundaries) != len(product_ids) - 1:
        return None
    return product_ids[band_index(boundaries, price)]


def _resolve_mapped(
    index: int, name: str, mapping: Mapping, price: Decimal, state: ProductState, retailer: str
) -> LineResolution:
    if mapping.non_product:
        return LineResolution(index, name, "non_product", mapping.decided_by, effective_unit_price=price)
    if len(mapping.product_ids) == 1:
        return LineResolution(
            index, name, "decided", mapping.decided_by, mapping.product_ids[0],
            effective_unit_price=price,
        )
    review = state.split_reviews.get((retailer, name))
    boundaries = review.boundaries if review and review.status == "split" else []
    picked = _pick_by_boundaries(mapping.product_ids, boundaries, price)
    if picked is not None:
        return LineResolution(index, name, "decided", mapping.decided_by, picked, effective_unit_price=price)
    return LineResolution(
        index, name, "ambiguous", mapping.decided_by, candidates=tuple(mapping.product_ids),
        effective_unit_price=price,
    )


def _resolve_catalog(index: int, name: str, mapping: CatalogMapping, price: Decimal, state: ProductState) -> LineResolution:
    if mapping.non_product:
        return LineResolution(index, name, "non_product", "catalog", effective_unit_price=price)
    ids = [state.canonical_id(pid) for pid in mapping.product_ids]
    if len(ids) == 1:
        return LineResolution(index, name, "decided", "catalog", ids[0], effective_unit_price=price)
    fitting = [pid for pid, mp in zip(ids, mapping.products) if mp.band is not None and mp.band.contains(price)]
    if len(fitting) == 1:
        return LineResolution(index, name, "decided", "catalog", fitting[0], effective_unit_price=price)
    return LineResolution(index, name, "ambiguous", "catalog", candidates=tuple(ids), effective_unit_price=price)


def resolve_receipt(receipt: Receipt, state: ProductState) -> list[LineResolution]:
    """One LineResolution per line item, in line order."""
    retailer = receipt.store.name
    prices = {
        index: effective_unit_price(item, discount)
        for index, item, discount in attach_item_discounts(receipt.line_items)
    }
    result: list[LineResolution] = []
    for index, item in enumerate(receipt.line_items):
        name = item.name
        if item.tax_class is None:
            result.append(LineResolution(index, name, "non_product", "discount"))
            continue
        price = prices[index]

        assignment = state.assignments.get((receipt.receipt_id, index))
        if assignment is not None and assignment.name == name and state.product(assignment.product_id):
            result.append(LineResolution(
                index, name, "decided", "user", assignment.product_id, effective_unit_price=price,
            ))
            continue

        mapping = state.mappings.get((retailer, name))
        catalog_mapping = state.catalog_mapping(retailer, name)
        if mapping is not None:
            result.append(_resolve_mapped(index, name, mapping, price, state, retailer))
        elif catalog_mapping is not None:
            result.append(_resolve_catalog(index, name, catalog_mapping, price, state))
        elif is_builtin_non_product(retailer, name):
            result.append(LineResolution(index, name, "non_product", "builtin", effective_unit_price=price))
        else:
            result.append(LineResolution(
                index, name, "implicit", "implicit", implicit_key(retailer, name),
                effective_unit_price=price,
            ))
    return result


@dataclass(frozen=True)
class CatalogConflict:
    """A name the user (or the migration) decided one way and the Product
    Catalog maps another. The user's decision applies until they choose."""

    retailer: str
    name: str
    version: int  # the catalog mapping's version
    mine: Mapping
    catalog: CatalogMapping


def _agrees(mine: Mapping, theirs: CatalogMapping, state: ProductState) -> bool:
    if mine.non_product or theirs.non_product:
        return mine.non_product == theirs.non_product
    return set(mine.product_ids) == {state.canonical_id(pid) for pid in theirs.product_ids}


def catalog_conflicts(state: ProductState) -> list[CatalogConflict]:
    """Every decided name whose catalog mapping says something else, unless
    the user already chose to keep theirs against that catalog version."""
    conflicts = []
    for (retailer, name), mine in state.mappings.items():
        theirs = state.catalog_mapping(retailer, name)
        if theirs is None or (retailer, name, theirs.version) in state.kept_conflicts:
            continue
        if not _agrees(mine, theirs, state):
            conflicts.append(CatalogConflict(retailer, name, theirs.version, mine, theirs))
    return conflicts
