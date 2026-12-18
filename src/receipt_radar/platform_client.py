"""The installation's side of the platform that hosts the shared Product
Catalog (see CONTEXT.md's Product Catalog, Mapping Submission and
Installation Key terms, and docs/catalog-format.md for the protocol).

Off unless ``RECEIPT_RADAR_PLATFORM_URL`` is set: then no key is requested
and nothing is downloaded or sent, just as Grocy stays out of the way
without its settings. Sending Mapping Submissions is a second, separate
opt-in (``RECEIPT_RADAR_SUBMISSIONS=on``). Until then they wait in the
outbox under ``<data_dir>/platform/``.
"""

from __future__ import annotations

import logging
import os
import random
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
from pydantic import BaseModel

from .catalog import (
    FORMAT_VERSION,
    CatalogStore,
    MappingSubmission,
    ProductRef,
    Submission,
    retailer_slug,
)
from .models import Receipt
from .products import _read_json, _write_json

log = logging.getLogger(__name__)

# Each submission waits a random 1 to 14 days, so the new names from one
# receipt don't reach the platform together within a day of the purchase,
# which would let it piece the receipt and its date back together.
MIN_HOLD = timedelta(days=1)
MAX_HOLD = timedelta(days=14)


class PlatformClient:
    def __init__(
        self, base_url: str, *, send_submissions: bool = False, transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.send_submissions = send_submissions
        self._client = httpx.Client(base_url=base_url.rstrip("/") + "/v1/", transport=transport, timeout=30)

    @classmethod
    def from_env(cls) -> "PlatformClient | None":
        base_url = os.environ.get("RECEIPT_RADAR_PLATFORM_URL")
        if not base_url:
            return None
        return cls(base_url, send_submissions=os.environ.get("RECEIPT_RADAR_SUBMISSIONS") == "on")

    def request_installation_key(self) -> str:
        resp = self._client.post("installations")
        resp.raise_for_status()
        return resp.json()["installation_key"]

    def fetch_catalog(self, key: str, retailer: str, known_version: str | None) -> dict | None:
        """The retailer's catalog, or None when it hasn't changed since
        ``known_version`` or the platform has none for that retailer."""
        headers = {"Authorization": f"Bearer {key}"}
        if known_version is not None:
            headers["If-None-Match"] = f'"{known_version}"'
        resp = self._client.get(f"catalogs/{retailer_slug(retailer)}", headers=headers)
        if resp.status_code in (304, 404):
            return None
        resp.raise_for_status()
        return resp.json()

    def send(self, key: str, submissions: list[Submission]) -> set[str]:
        """Sends submissions and returns the ids the platform accepted."""
        body = {
            "format_version": FORMAT_VERSION,
            "submissions": [s.model_dump(mode="json", exclude_none=True) for s in submissions],
        }
        resp = self._client.post("submissions", json=body, headers={"Authorization": f"Bearer {key}"})
        resp.raise_for_status()
        return set(resp.json()["accepted"])


class OutboxEntry(BaseModel):
    submission: Submission
    not_before: datetime


# The server's daily sync and a request that queues a decision can touch
# the outbox at the same time.
_outbox_lock = threading.Lock()


class Outbox:
    def __init__(self, data_dir: Path) -> None:
        self._path = data_dir / "platform" / "outbox.json"

    def entries(self) -> list[OutboxEntry]:
        return [OutboxEntry.model_validate(e) for e in _read_json(self._path, [])]

    def _save(self, entries: list[OutboxEntry]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        _write_json(self._path, [e.model_dump(mode="json", exclude_none=True) for e in entries])

    def queue(self, submission: Submission, now: datetime | None = None) -> None:
        hold = MIN_HOLD + (MAX_HOLD - MIN_HOLD) * random.random()
        entry = OutboxEntry(submission=submission, not_before=(now or datetime.now()) + hold)
        with _outbox_lock:
            self._save([*self.entries(), entry])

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


@dataclass
class SyncReport:
    status: str  # "off" or "done"
    updated: list[str] = field(default_factory=list)  # retailers with a new catalog
    sent: int = 0
    errors: list[str] = field(default_factory=list)


def _installation_key(data_dir: Path, client: PlatformClient) -> str:
    path = data_dir / "platform" / "installation.json"
    stored = _read_json(path, {})
    if "installation_key" not in stored:
        path.parent.mkdir(parents=True, exist_ok=True)
        stored = {"installation_key": client.request_installation_key()}
        _write_json(path, stored)
    return stored["installation_key"]


def _error(report: SyncReport, message: str) -> None:
    log.warning(message)
    report.errors.append(message)


def sync(data_dir: Path, receipts: list[Receipt], client: PlatformClient | None, now: datetime | None = None) -> SyncReport:
    """Downloads the catalog of every retailer the user has receipts from,
    then sends the submissions whose hold is over. A failure keeps what is
    already here and is retried at the next sync."""
    if client is None:
        return SyncReport(status="off")
    report = SyncReport(status="done")
    try:
        key = _installation_key(data_dir, client)
    except httpx.HTTPError as exc:
        _error(report, f"Could not obtain an Installation Key: {exc}")
        return report

    catalogs = CatalogStore(data_dir)
    current = catalogs.load_all()
    for retailer in sorted({r.store.name for r in receipts}):
        known = current.get(retailer)
        try:
            doc = client.fetch_catalog(key, retailer, known.catalog_version if known else None)
            if doc is not None:
                catalogs.save(doc)
                report.updated.append(retailer)
        except (httpx.HTTPError, ValueError) as exc:  # ValueError covers an unreadable document
            _error(report, f"Kept the current {retailer} catalog: {exc}")

    outbox = Outbox(data_dir)
    due = outbox.due(now or datetime.now())
    if client.send_submissions and due:
        try:
            accepted = client.send(key, due)
        except httpx.HTTPError as exc:
            _error(report, f"Could not send {len(due)} submission(s): {exc}")
        else:
            outbox.remove(accepted)
            report.sent = len(accepted & {s.id for s in due})
    return report
