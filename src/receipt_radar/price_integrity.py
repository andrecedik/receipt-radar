"""Price Integrity Check: is a discounted purchase actually a genuine
reduction, based on the user's own purchase history at that store.

See CONTEXT.md's Price Integrity Check term and
docs/superpowers/specs/2026-08-25-price-integrity-check-design.md.

Genuine price-drop detection only -- not shrinkflation detection.

History is kept per Product (see product_resolution.py), not per receipt
name: Kaufland prints "Milka Haselnuss" for both the 100 g bar and Milka
Maxx, so a median over the name would mix the two sizes. A line whose
price fits more than one Product gets no verdict and adds no history.
"""

from __future__ import annotations

import statistics
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel

from .line_prices import effective_unit_price
from .models import Receipt
from .product_resolution import resolve_receipt
from .products import ProductState


class Verdict(BaseModel):
    median_price: Decimal
    current_price: Decimal
    percent_delta: Decimal  # negative = cheaper than usual
    label: str  # "genuine" | "marginal" | "worse_than_usual"
    observation_count: int


def judge(prior: list[Decimal], current_price: Decimal) -> Verdict | None:
    """How a price compares with the median of the prior prices paid for
    the same Product at the same store; None with fewer than two."""
    if len(prior) < 2:
        return None
    median_price = statistics.median(prior)
    if median_price == 0:
        return None  # degenerate -- can't compute a meaningful delta
    percent_delta = (current_price - median_price) / median_price * 100
    if percent_delta <= -5:
        label = "genuine"
    elif percent_delta < 5:
        label = "marginal"
    else:
        label = "worse_than_usual"
    return Verdict(
        median_price=median_price, current_price=current_price,
        percent_delta=percent_delta, label=label, observation_count=len(prior),
    )


def compute_verdicts(
    receipts: list[Receipt], state: ProductState | None = None
) -> dict[str, dict[int, Verdict]]:
    """receipt_id -> {line_item index -> Verdict}, for every qualifying line
    item (had an attached discount, >=2 prior observations of the same
    Product at the same store) across all receipts. Without ``state`` every
    name is its own Product.

    Store scoping uses the most specific identifier available
    (``Store.street``, falling back to ``Store.name``), matching
    CONTEXT.md's "at the same store" wording -- distinct from the
    frontend's ``itemPriceHistory()``, which aggregates across all stores
    for a different purpose (a general price-history chart).
    """
    state = state or ProductState()
    sorted_receipts = sorted(receipts, key=lambda r: r.purchased_at)
    # Only lines resolved to one Product count; discount lines, deposits and
    # lines whose price fits several Products are left out.
    counted: dict[str, list[tuple[int, str, Decimal]]] = {}
    observations: dict[tuple[str, str], list[tuple[datetime, Decimal]]] = {}

    for r in sorted_receipts:
        store_key = r.store.street or r.store.name
        lines = [
            (line.index, line.product_key, line.effective_unit_price)
            for line in resolve_receipt(r, state)
            if line.has_product
        ]
        counted[r.receipt_id] = lines
        for _index, product_key, price in lines:
            observations.setdefault((product_key, store_key), []).append((r.purchased_at, price))

    verdicts: dict[str, dict[int, Verdict]] = {}
    for r in sorted_receipts:
        store_key = r.store.street or r.store.name
        for index, product_key, current_price in counted[r.receipt_id]:
            if current_price == effective_unit_price(r.line_items[index], Decimal(0)):
                continue  # no discount on this purchase -- nothing to verify
            prior = [p for (t, p) in observations[(product_key, store_key)] if t < r.purchased_at]
            verdict = judge(prior, current_price)
            if verdict is not None:
                verdicts.setdefault(r.receipt_id, {})[index] = verdict
    return verdicts
