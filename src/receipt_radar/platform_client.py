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
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Literal, TypeVar

import httpx

from .catalog import FORMAT_VERSION, CatalogStore, Submission, retailer_slug
from .models import Receipt
from .json_files import read_json, write_json
from .products import ProductStore
from .submissions import Outbox, queue_decisions, withdraw_superseded

log = logging.getLogger(__name__)

T = TypeVar("T")

MAX_SUBMISSIONS_PER_REQUEST = 100  # the most docs/catalog-format.md lets one request carry


def _field(resp: httpx.Response, name: str):
    """A field of a JSON reply; ValueError when the reply isn't the
    documented shape."""
    try:
        return resp.json()[name]
    except (ValueError, KeyError, TypeError) as exc:
        raise ValueError(f"Unexpected reply from {resp.url.path}: no {name!r}.") from exc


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
        return _field(resp, "installation_key")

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
        accepted = _field(resp, "accepted")
        if not isinstance(accepted, list):
            raise ValueError(f"Unexpected reply from {resp.url.path}: 'accepted' is not a list.")
        return set(accepted)


@dataclass
class SyncReport:
    status: Literal["off", "done"]
    updated: list[str] = field(default_factory=list)  # retailers with a new catalog
    sent: int = 0
    errors: list[str] = field(default_factory=list)


def _installation_path(data_dir: Path) -> Path:
    return data_dir / "platform" / "installation.json"


def _installation_key(data_dir: Path, client: PlatformClient, *, renew: bool = False) -> str:
    """The stored Installation Key, or a new one when there is none or the
    platform no longer knows the stored one. Other stored state is kept."""
    path = _installation_path(data_dir)
    stored = read_json(path, {})
    if renew or "installation_key" not in stored:
        path.parent.mkdir(parents=True, exist_ok=True)
        stored = {**stored, "installation_key": client.request_installation_key()}
        write_json(path, stored)
    return stored["installation_key"]


class _Key:
    """The key one sync uses. A 401 (key unknown) gets a new key and one
    retry, at most once per sync; a 403 (key blocked) is an error as is."""

    def __init__(self, data_dir: Path, client: PlatformClient) -> None:
        self._data_dir = data_dir
        self._client = client
        self._renewed = False
        self.value = _installation_key(data_dir, client)

    def call(self, request: Callable[[str], T]) -> T:
        try:
            return request(self.value)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 401 or self._renewed:
                raise
        self._renewed = True
        log.info("The platform no longer knows this installation's key; getting a new one.")
        self.value = _installation_key(self._data_dir, self._client, renew=True)
        return request(self.value)


def _queue_stored_decisions_once(data_dir: Path, receipts: list[Receipt]) -> None:
    # Decisions made before the platform was configured, the migration's
    # above all, are checked once against the freshly downloaded catalogs.
    # The first installation's decisions seed an empty catalog this way.
    path = _installation_path(data_dir)
    stored = read_json(path, {})
    if stored.get("decisions_checked"):
        return
    queue_decisions(Outbox(data_dir), receipts, ProductStore(data_dir).snapshot())
    write_json(path, {**stored, "decisions_checked": True})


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
        key = _Key(data_dir, client)
    except (httpx.HTTPError, ValueError) as exc:
        _error(report, f"Could not obtain an Installation Key: {exc}")
        return report

    catalogs = CatalogStore(data_dir)
    current = catalogs.load_all()
    for retailer in sorted({r.store.name for r in receipts}):
        known = current.get(retailer)
        try:
            doc = key.call(lambda k: client.fetch_catalog(k, retailer, known.catalog_version if known else None))
            if doc is not None:
                catalogs.save(doc)
                report.updated.append(retailer)
        except (httpx.HTTPError, ValueError) as exc:
            _error(report, f"Kept the current {retailer} catalog: {exc}")

    if not report.errors:
        _queue_stored_decisions_once(data_dir, receipts)

    outbox = Outbox(data_dir)
    withdraw_superseded(outbox, receipts, ProductStore(data_dir).snapshot())
    due = outbox.due(now or datetime.now())
    if not client.send_submissions:
        return report
    # Oldest first, and a failed chunk leaves it and every later one for
    # the next sync rather than pressing on against a struggling platform.
    for start in range(0, len(due), MAX_SUBMISSIONS_PER_REQUEST):
        chunk = due[start:start + MAX_SUBMISSIONS_PER_REQUEST]
        try:
            accepted = key.call(lambda k: client.send(k, chunk))
        except (httpx.HTTPError, ValueError) as exc:
            _error(report, f"Could not send {len(due) - start} submission(s): {exc}")
            break
        outbox.remove(accepted)
        report.sent += len(accepted & {s.id for s in chunk})
    return report
