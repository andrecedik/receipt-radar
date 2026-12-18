"""Per-line prices on a receipt: which discount lines belong to which item,
and what the item cost per unit once they're applied. Shared by Price
Integrity and the line resolver (see CONTEXT.md's Price Integrity Check
and Price Band terms)."""

from __future__ import annotations

from decimal import Decimal

from .models import LineItem


def attach_item_discounts(line_items: list[LineItem]) -> list[tuple[int, LineItem, Decimal]]:
    """Pairs each product line (with its index in ``line_items``) with its
    attached per-item discount total (``Decimal(0)`` if none).

    Discount lines are recognised by ``tax_class`` being unset -- discount
    lines never carry a tax class (see parse_pdf.py's ``_DISCOUNT``
    pattern), unlike every product/refund line. Consecutive discount lines
    immediately following one product are all summed into that product's
    attachment -- not observed on real receipts (every sample has exactly
    one discount per item), but not ruled out either, so a second one isn't
    silently dropped.
    """
    pairs: list[tuple[int, LineItem, Decimal]] = []
    i = 0
    while i < len(line_items):
        item = line_items[i]
        if item.tax_class is None:
            # A discount line with nothing preceding it to attach to --
            # skip, it contributes no purchase to attach the discount to.
            i += 1
            continue
        item_index = i
        i += 1
        discount_total = Decimal(0)
        while i < len(line_items) and line_items[i].tax_class is None:
            discount_total += line_items[i].total_price
            i += 1
        pairs.append((item_index, item, discount_total))
    return pairs


def effective_unit_price(item: LineItem, discount_total: Decimal) -> Decimal:
    """Effective price per unit (or per kg for weight-priced lines) once
    the attached discount is accounted for. ``total_price`` is already the
    real cost and ``quantity`` is already a count or a weight-in-kg
    depending on the line shape, so this one formula covers both cases."""
    return (item.total_price + discount_total) / item.quantity
