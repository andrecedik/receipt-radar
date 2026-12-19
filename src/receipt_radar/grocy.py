"""Grocy Stock Push orchestration -- combines the line resolver, the
Products' Grocy links, grocy_store.py's push state and grocy_client.py's
API calls (see CONTEXT.md's Grocy Stock Push, Grocy Push Readiness and
Grocy Push Attempt terms).
"""

from __future__ import annotations

from datetime import datetime

from .grocy_store import GrocyStore, LineItemPushState
from .models import Receipt
from .product_resolution import LineResolution, resolve_receipt
from .products import ProductState

# Push-state outcomes that end a line's push for good. "unlinked" marks a
# line whose Product had no Grocy link when its receipt was pushed: a link
# added later must not send that old purchase to Grocy.
_DONE = {"pushed", "unlinked"}


def push_readiness(lines: list[LineResolution], state: ProductState) -> bool:
    """Grocy Push Readiness: every line is a decided Product or a
    Non-Product Line, and every Product on the receipt is either linked to
    Grocy or explicitly kept out of it."""
    for line in lines:
        if line.status in ("implicit", "ambiguous"):
            return False
        if line.status == "decided":
            product = state.product(line.product_key)
            if product is None or not product.grocy_link_decided:
                return False
    return True


def push_receipt(receipt: Receipt, state: ProductState, grocy_store: GrocyStore, grocy_client) -> bool:
    """Attempts every Product line that isn't done yet -- safe to call
    repeatedly (a retry) without double-pushing stock. Non-Product Lines
    are never pushed and never recorded. Returns True iff no line failed."""
    push_state = grocy_store.get_push_state(receipt.receipt_id)
    all_ok = True
    for line in resolve_receipt(receipt, state):
        if line.status != "decided":
            continue
        existing = push_state.get(line.index)
        if existing is not None and existing.status in _DONE:
            continue
        product = state.product(line.product_key)
        if product is None:
            continue
        if product.grocy_product_id is None:
            grocy_store.set_push_state(receipt.receipt_id, line.index, LineItemPushState(status="unlinked"))
            continue
        item = receipt.line_items[line.index]
        pieces = item.quantity * product.pack_count  # Grocy counts the bottles, not the crates
        try:
            grocy_client.add_stock(
                product_id=product.grocy_product_id,
                amount=pieces,
                price=item.total_price / pieces,
                purchased_date=receipt.purchased_at.date().isoformat(),
            )
            grocy_store.set_push_state(
                receipt.receipt_id, line.index,
                LineItemPushState(status="pushed", pushed_at=datetime.now()),
            )
        except Exception as exc:
            grocy_store.set_push_state(
                receipt.receipt_id, line.index,
                LineItemPushState(status="failed", error=str(exc)),
            )
            all_ok = False
    return all_ok


def push_newly_ready(
    receipts: list[Receipt],
    state: ProductState,
    grocy_store: GrocyStore,
    grocy_client,
    *,
    names: set[tuple[str, str]] = frozenset(),
    product_ids: set[str] = frozenset(),
    receipt_ids: set[str] = frozenset(),
) -> list[str]:
    """Called after a mapping, line answer or Grocy-link change: pushes
    every receipt that change touches -- one carrying a changed (retailer,
    name), a line of a changed Product, or a changed receipt -- once it is
    ready. A decision is global, so several receipts can become ready at
    once. Returns the ids of receipts a push was attempted for (see
    GrocyStore.get_push_state for per-line outcomes)."""
    pushed = []
    for r in receipts:
        lines = resolve_receipt(r, state)
        touched = (
            r.receipt_id in receipt_ids
            or any((r.store.name, line.name) in names for line in lines)
            or any(line.product_key in product_ids for line in lines)
        )
        if touched and push_readiness(lines, state):
            push_receipt(r, state, grocy_store, grocy_client)
            pushed.append(r.receipt_id)
    return pushed


def create_grocy_product(name: str, grocy_store: GrocyStore, grocy_client) -> int:
    """Creates a product in Grocy with the Grocy Product Defaults and
    returns its id."""
    defaults = grocy_store.get_defaults()
    if defaults is None:
        raise ValueError("Grocy Product Defaults are not configured yet.")
    return grocy_client.create_product(
        name=name,
        location_id=defaults.location_id,
        qu_id_purchase=defaults.quantity_unit_id,
        qu_id_stock=defaults.quantity_unit_id,
    )
