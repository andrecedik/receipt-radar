"""Mapping Submissions waiting to be sent (see CONTEXT.md's Mapping
Submission term), and which of the user's decisions become one: a decision
on a name the Product Catalog doesn't know, or at a price outside the
catalog's band for the chosen Product. A decision the catalog already
agrees with is never sent, so an installation sends only what the catalog
lacks, never its whole mapping list.

The outbox is ``<data_dir>/platform/outbox.json``; platform_client.py sends
what is due.
"""

from __future__ import annotations

import random
import threading
import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from pydantic import BaseModel

from .catalog import MappingSubmission, ProductRef, Submission
from .models import Receipt
from .product_resolution import resolve_receipt
from .json_files import read_json, write_json
from .products import ProductState

# Each submission waits a random 1 to 14 days, so the new names from one
# receipt don't reach the platform together within a day of the purchase,
# which would let it piece the receipt and its date back together.
MIN_HOLD = timedelta(days=1)
MAX_HOLD = timedelta(days=14)


class OutboxEntry(BaseModel):
    submission: Submission
    not_before: datetime


def _same_proposal(a: Submission, b: Submission) -> bool:
    return a.model_dump(exclude={"id", "price"}) == b.model_dump(exclude={"id", "price"})


# The server's daily sync and a request that queues a decision can touch
# the outbox at the same time.
_outbox_lock = threading.Lock()


class Outbox:
    def __init__(self, data_dir: Path) -> None:
        self._path = data_dir / "platform" / "outbox.json"

    def entries(self) -> list[OutboxEntry]:
        return [OutboxEntry.model_validate(e) for e in read_json(self._path, [])]

    def _save(self, entries: list[OutboxEntry]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        write_json(self._path, [e.model_dump(mode="json", exclude_none=True) for e in entries])

    def queue(self, submission: Submission, now: datetime | None = None) -> None:
        """Queues a submission unless the same proposal is already waiting."""
        hold = MIN_HOLD + (MAX_HOLD - MIN_HOLD) * random.random()
        entry = OutboxEntry(submission=submission, not_before=(now or datetime.now()) + hold)
        with _outbox_lock:
            entries = self.entries()
            if not any(_same_proposal(e.submission, submission) for e in entries):
                self._save([*entries, entry])

    def queue_mapping(
        self,
        retailer: str,
        name: str,
        price: Decimal,
        *,
        product: ProductRef | None = None,
        non_product: bool = False,
        now: datetime | None = None,
    ) -> None:
        self.queue(MappingSubmission(
            id=str(uuid.uuid4()), retailer=retailer, name=name, product=product,
            non_product=non_product, price=price,
        ), now)

    def due(self, now: datetime) -> list[Submission]:
        return [e.submission for e in self.entries() if e.not_before <= now]

    def remove(self, ids: set[str]) -> None:
        with _outbox_lock:
            self._save([e for e in self.entries() if e.submission.id not in ids])


def product_ref(product_id: str, state: ProductState) -> ProductRef:
    """How a submission names a Product: by catalog id when the catalog
    has it, including a local Product the catalog took over."""
    product = state.product(product_id)
    if product.origin == "catalog":
        return ProductRef(catalog_id=product_id)
    catalog_id = next((c for c, local in state.aliases.items() if local == product_id), None)
    if catalog_id is not None:
        return ProductRef(catalog_id=catalog_id)
    return ProductRef(
        local_id=product.id, name=product.name, pack_count=product.pack_count,
        pack_size_value=product.pack_size_value,
        pack_size_unit=product.pack_size_unit, ean=product.ean,
    )


def catalog_lacks(retailer: str, name: str, price: Decimal, product_id: str | None, state: ProductState) -> bool:
    """Whether the catalog doesn't know this decision yet. ``product_id``
    None means the name was decided to be a Non-Product Line."""
    theirs = state.catalog_mapping(retailer, name)
    if theirs is None:
        return True
    if product_id is None:
        return not theirs.non_product
    for mapped in theirs.products:
        if state.canonical_id(mapped.product_id) == product_id:
            return mapped.band is not None and not mapped.band.contains(price)
    return True


DecisionKey = tuple[str, str, str | None]  # retailer, name, Product id (None: Non-Product Line)


def queue_decision(outbox: Outbox, key: DecisionKey, price: Decimal, state: ProductState) -> None:
    retailer, name, product_id = key
    if product_id is not None and state.product(product_id) is None:
        return  # a catalog Product the latest download no longer has
    if catalog_lacks(retailer, name, price, product_id, state):
        outbox.queue_mapping(
            retailer, name, price,
            product=product_ref(product_id, state) if product_id else None,
            non_product=product_id is None,
        )


def latest_decided_prices(
    receipts: list[Receipt], state: ProductState, names: set[tuple[str, str]] | None = None,
) -> dict[DecisionKey, Decimal]:
    """The latest price paid under each decision the user or the migration
    made, per name and Product, optionally only for some names."""
    latest: dict[DecisionKey, Decimal] = {}
    for r in sorted(receipts, key=lambda r: r.purchased_at):
        for line in resolve_receipt(r, state):
            if line.source not in ("user", "migration") or line.status not in ("decided", "non_product"):
                continue
            if names is not None and (r.store.name, line.name) not in names:
                continue
            product_id = line.product_key if line.status == "decided" else None
            latest[(r.store.name, line.name, product_id)] = line.effective_unit_price
    return latest


def queue_decisions(
    outbox: Outbox, receipts: list[Receipt], state: ProductState, names: set[tuple[str, str]] | None = None,
) -> None:
    for key, price in latest_decided_prices(receipts, state, names).items():
        queue_decision(outbox, key, price, state)


def _proposal_key(retailer: str, name: str, ref: ProductRef | None) -> tuple:
    return (retailer, name, ref and (ref.catalog_id, ref.local_id))


def withdraw_superseded(outbox: Outbox, receipts: list[Receipt], state: ProductState) -> None:
    """Drops queued Mapping Submissions the user has since changed or
    withdrawn, so the platform only ever sees current decisions."""
    current = {
        _proposal_key(retailer, name, product_ref(product_id, state) if product_id else None)
        for retailer, name, product_id in latest_decided_prices(receipts, state)
        if product_id is None or state.product(product_id)
    }
    stale = {
        s.id for s in (e.submission for e in outbox.entries())
        if isinstance(s, MappingSubmission) and _proposal_key(s.retailer, s.name, s.product) not in current
    }
    if stale:
        outbox.remove(stale)
