"""The split check: names whose past prices suggest several Products under
one receipt name (see CONTEXT.md's Product and Price Band terms)."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from .models import Receipt
from .product_resolution import resolve_receipt
from .products import ProductState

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
