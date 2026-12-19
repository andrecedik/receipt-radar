"""Tests for the platform client and the submission outbox (see CONTEXT.md's
Product Catalog, Mapping Submission and Installation Key terms, and
docs/catalog-format.md). All platform traffic goes to an in-process stub of
the spec -- never to a real host."""

import json
import logging
import random
import time
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from receipt_radar.catalog import CatalogStore, ProductRef
from receipt_radar.models import LineItem, Receipt, Store
from receipt_radar.cli import app as cli_app
from receipt_radar.platform_client import PlatformClient, sync
from receipt_radar.submissions import Outbox, queue_decision
from receipt_radar.products import ProductStore
from receipt_radar.server import create_app
from receipt_radar.store import ReceiptStore

from platform_stub import Platform

FIXTURE = Path(__file__).parent / "fixtures" / "catalog" / "kaufland-v1.json"
T0 = datetime(2027, 1, 4, 9, 0)


def _client(platform: Platform, *, send_submissions=True) -> PlatformClient:
    return PlatformClient(
        "https://platform.example", send_submissions=send_submissions,
        transport=httpx.MockTransport(platform.handler),
    )


def _receipt(retailer, rid, name="Milka Haselnuss") -> Receipt:
    item = LineItem(name=name, quantity=Decimal(1), unit_price=Decimal("0.79"),
                    total_price=Decimal("0.79"), tax_class="A")
    return Receipt(receipt_id=rid, purchased_at=T0, store=Store(name=retailer, street="Hauptstr. 1"),
                   line_items=[item], total=Decimal("0.79"))


def _decided_non_products(data_dir, *names, price="0.20") -> Receipt:
    """Records the user's decision that each name is a Non-Product Line and
    returns a receipt with those names, so queued submissions stay current."""
    products = ProductStore(data_dir)
    for name in names:
        products.decide_mapping("Kaufland", name, decided_by="user", non_product=True)
    items = [LineItem(name=n, quantity=Decimal(1), unit_price=Decimal(price), total_price=Decimal(price), tax_class="A")
             for n in names]
    return Receipt(receipt_id="r1", purchased_at=T0, store=Store(name="Kaufland", street="Hauptstr. 1"),
                   line_items=items, total=sum((i.total_price for i in items), Decimal(0)))


def _catalog(retailer="Kaufland", version="2027-01-04.1") -> dict:
    doc = json.loads(FIXTURE.read_text("utf-8"))
    doc["retailer"] = retailer
    doc["catalog_version"] = version
    return doc


def test_without_a_platform_url_sync_makes_no_request_and_reports_platform_off(tmp_path, monkeypatch):
    monkeypatch.delenv("RECEIPT_RADAR_PLATFORM_URL", raising=False)
    client = PlatformClient.from_env()

    report = sync(tmp_path, [_receipt("Kaufland", "r1")], client)

    assert client is None
    assert report.status == "off"
    assert not (tmp_path / "platform").exists()
    assert not (tmp_path / "catalog").exists()


def test_submissions_are_opt_in(monkeypatch):
    monkeypatch.setenv("RECEIPT_RADAR_PLATFORM_URL", "https://platform.example")
    monkeypatch.delenv("RECEIPT_RADAR_SUBMISSIONS", raising=False)
    assert PlatformClient.from_env().send_submissions is False

    monkeypatch.setenv("RECEIPT_RADAR_SUBMISSIONS", "on")
    assert PlatformClient.from_env().send_submissions is True


def test_the_first_sync_obtains_a_key_and_later_syncs_reuse_it(tmp_path):
    platform = Platform()
    client = _client(platform)

    sync(tmp_path, [_receipt("Kaufland", "r1")], client, now=T0)
    sync(tmp_path, [_receipt("Kaufland", "r1")], client, now=T0)

    assert platform.paths().count("/v1/installations") == 1
    stored = json.loads((tmp_path / "platform" / "installation.json").read_text())
    later = [r for r in platform.requests if r.url.path != "/v1/installations"]
    assert {r.headers["Authorization"] for r in later} == {f"Bearer {stored['installation_key']}"}


def test_only_the_catalogs_of_retailers_with_receipts_are_downloaded(tmp_path):
    platform = Platform({"kaufland": _catalog(), "rewe": _catalog("REWE", "r-1"), "lidl": _catalog("Lidl")})
    receipts = [_receipt("Kaufland", "r1"), _receipt("REWE", "r2", "BIO BANANEN"), _receipt("Kaufland", "r3")]

    report = sync(tmp_path, receipts, _client(platform), now=T0)

    catalog_requests = [r for r in platform.requests if r.url.path.startswith("/v1/catalogs/")]
    assert sorted(r.url.path for r in catalog_requests) == ["/v1/catalogs/kaufland", "/v1/catalogs/rewe"]
    assert set(CatalogStore(tmp_path).load_all()) == {"Kaufland", "REWE"}
    assert sorted(report.updated) == ["Kaufland", "REWE"]
    for r in platform.requests:
        assert b"Milka" not in r.content and "Milka" not in str(r.url)
        assert b"BANANEN" not in r.content and "BANANEN" not in str(r.url)


def test_an_unchanged_catalog_is_not_downloaded_again(tmp_path):
    platform = Platform({"kaufland": _catalog()})
    client = _client(platform)
    sync(tmp_path, [_receipt("Kaufland", "r1")], client, now=T0)

    report = sync(tmp_path, [_receipt("Kaufland", "r1")], client, now=T0)

    assert platform.requests[-1].headers["If-None-Match"] == '"2027-01-04.1"'
    assert report.updated == []


def test_a_submission_carries_retailer_name_product_and_price_and_nothing_else(tmp_path):
    platform = Platform()
    products = ProductStore(tmp_path)
    mine = products.create_product("Milka Haselnuss 100 g", origin="user")
    products.decide_mapping("Kaufland", "Milka Haselnuss", decided_by="user", product_ids=[mine.id])
    receipt = _receipt("Kaufland", "kaufland-7930-r1")
    client = _client(platform)

    sync(tmp_path, [receipt], client, now=T0)
    sync(tmp_path, [receipt], client, now=T0 + timedelta(days=15))

    [sent] = platform.received
    assert set(sent) <= {"id", "kind", "retailer", "name", "product", "non_product", "price"}
    assert (sent["retailer"], sent["name"], sent["price"]) == ("Kaufland", "Milka Haselnuss", "0.79")
    assert sent["product"] == {"local_id": mine.id, "name": "Milka Haselnuss 100 g", "pack_count": 1}
    without_id = json.dumps({k: v for k, v in sent.items() if k != "id"})
    for leaked in (receipt.receipt_id, receipt.store.street, receipt.purchased_at.date().isoformat()):
        assert leaked not in without_id


def test_nothing_is_sent_until_the_owner_opts_in(tmp_path):
    platform = Platform()
    receipt = _decided_non_products(tmp_path, "Tragetasche")
    Outbox(tmp_path).queue_mapping("Kaufland", "Tragetasche", Decimal("0.20"), non_product=True, now=T0)

    sync(tmp_path, [receipt], _client(platform, send_submissions=False), now=T0 + timedelta(days=15))

    assert "/v1/submissions" not in platform.paths()
    assert len(Outbox(tmp_path).entries()) == 1


def test_a_failed_send_keeps_every_entry(tmp_path):
    platform = Platform()
    platform.status["/v1/submissions"] = 503
    receipt = _decided_non_products(tmp_path, "Tragetasche")
    Outbox(tmp_path).queue_mapping("Kaufland", "Tragetasche", Decimal("0.20"), non_product=True, now=T0)

    report = sync(tmp_path, [receipt], _client(platform), now=T0 + timedelta(days=15))

    assert len(Outbox(tmp_path).entries()) == 1
    assert report.sent == 0
    assert report.errors


def test_a_partly_acknowledged_send_removes_only_the_acknowledged_entries(tmp_path):
    platform = Platform()
    outbox = Outbox(tmp_path)
    names = ("Tragetasche", "Pfandartikel", "Leergut Mopro")
    receipt = _decided_non_products(tmp_path, *names)
    for name in names:
        outbox.queue_mapping("Kaufland", name, Decimal("0.20"), non_product=True, now=T0)
    first, *rest = outbox.entries()
    platform.accept_only = {first.submission.id}

    report = sync(tmp_path, [receipt], _client(platform), now=T0 + timedelta(days=15))

    assert report.sent == 1
    assert [e.submission.id for e in Outbox(tmp_path).entries()] == [e.submission.id for e in rest]


def test_entries_queued_together_go_out_on_their_own_random_days(tmp_path):
    random.seed(20270104)
    platform = Platform()
    outbox = Outbox(tmp_path)
    names = ("Tragetasche", "Pfandartikel", "Leergut Mopro", "Toffifee", "Milka Haselnuss")
    receipt = _decided_non_products(tmp_path, *names, price="1.00")
    for name in names:
        outbox.queue_mapping("Kaufland", name, Decimal("1.00"), non_product=True, now=T0)
    client = _client(platform)

    sent_per_day = [
        sync(tmp_path, [receipt], client, now=T0 + timedelta(days=day)).sent
        for day in range(16)
    ]

    assert sent_per_day[0] == 0
    assert sum(sent_per_day) == 5
    assert sum(1 for n in sent_per_day if n) > 1
    assert Outbox(tmp_path).entries() == []


def test_a_rate_limited_download_keeps_the_current_catalog_and_is_logged(tmp_path, caplog):
    CatalogStore(tmp_path).save(_catalog())
    platform = Platform({"kaufland": _catalog(version="2027-01-11.1")})
    platform.status["/v1/catalogs/kaufland"] = 429

    with caplog.at_level(logging.WARNING, logger="receipt_radar.platform_client"):
        report = sync(tmp_path, [_receipt("Kaufland", "r1")], _client(platform), now=T0)

    assert CatalogStore(tmp_path).load_all()["Kaufland"].catalog_version == "2027-01-04.1"
    assert report.updated == []
    assert "429" in caplog.text


def test_a_catalog_in_an_unknown_format_keeps_the_current_one(tmp_path):
    CatalogStore(tmp_path).save(_catalog())
    newer = _catalog(version="2028-01-01.1")
    newer["format_version"] = 2
    platform = Platform({"kaufland": newer})

    report = sync(tmp_path, [_receipt("Kaufland", "r1")], _client(platform), now=T0)

    assert CatalogStore(tmp_path).load_all()["Kaufland"].catalog_version == "2027-01-04.1"
    assert report.errors


def test_the_server_syncs_the_catalog_when_it_starts(tmp_path):
    platform = Platform({"kaufland": _catalog()})
    store = ReceiptStore(data_dir=tmp_path / "data")
    store.save(_receipt("Kaufland", "r1"))
    app = create_app(store, web_dir=tmp_path / "web", grocy_client=None, platform_client=_client(platform))

    with TestClient(app):
        deadline = time.monotonic() + 5
        while "Kaufland" not in CatalogStore(tmp_path / "data").load_all() and time.monotonic() < deadline:
            time.sleep(0.02)

    assert "Kaufland" in CatalogStore(tmp_path / "data").load_all()


def test_the_server_starts_no_sync_without_a_platform(tmp_path, monkeypatch):
    monkeypatch.delenv("RECEIPT_RADAR_PLATFORM_URL", raising=False)
    store = ReceiptStore(data_dir=tmp_path / "data")

    with TestClient(create_app(store, web_dir=tmp_path / "web")) as client:
        assert client.get("/api/health").status_code == 200

    assert not (tmp_path / "data" / "platform").exists()


def test_the_catalog_sync_command_reports_platform_off(tmp_path, monkeypatch):
    monkeypatch.delenv("RECEIPT_RADAR_PLATFORM_URL", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))

    result = CliRunner().invoke(cli_app, ["catalog", "sync"])

    assert result.exit_code == 0, result.output
    assert "platform off" in result.output


def _migrate(tmp_path, name, *, non_product=False):
    ps = ProductStore(tmp_path)
    if non_product:
        ps.decide_mapping("Kaufland", name, non_product=True, decided_by="migration")
    else:
        p = ps.create_product(name, origin="migration", grocy_product_id=1)
        ps.decide_mapping("Kaufland", name, product_ids=[p.id], decided_by="migration")


def test_the_first_sync_queues_only_the_migrated_decisions_the_catalog_lacks(tmp_path):
    _migrate(tmp_path, "Pfandartikel", non_product=True)
    _migrate(tmp_path, "Bio Bananen")
    receipts = [_receipt("Kaufland", "r1", "Pfandartikel"), _receipt("Kaufland", "r2", "Bio Bananen")]
    client = _client(Platform({"kaufland": _catalog()}), send_submissions=False)

    sync(tmp_path, receipts, client, now=T0)
    sync(tmp_path, receipts, client, now=T0)

    [entry] = Outbox(tmp_path).entries()
    assert (entry.submission.name, entry.submission.price) == ("Bio Bananen", Decimal("0.79"))


def test_the_decision_check_waits_for_a_sync_whose_downloads_all_succeeded(tmp_path):
    _migrate(tmp_path, "Toffifee")
    receipts = [_receipt("Kaufland", "r1", "Toffifee")]
    platform = Platform({"kaufland": _catalog()})
    platform.status["/v1/catalogs/kaufland"] = 429

    sync(tmp_path, receipts, _client(platform, send_submissions=False), now=T0)
    assert Outbox(tmp_path).entries() == []

    del platform.status["/v1/catalogs/kaufland"]
    sync(tmp_path, receipts, _client(platform, send_submissions=False), now=T0)
    assert [e.submission.name for e in Outbox(tmp_path).entries()] == ["Toffifee"]


def test_a_decision_on_a_product_that_left_the_catalog_is_not_queued(tmp_path):
    CatalogStore(tmp_path).save(_catalog())
    state = ProductStore(tmp_path).snapshot()

    queue_decision(Outbox(tmp_path), ("Kaufland", "Toffifee", "p-gone-from-the-catalog"), Decimal("1.99"), state)

    assert Outbox(tmp_path).entries() == []


def test_a_malformed_key_reply_is_reported_and_the_next_sync_tries_again(tmp_path):
    platform = Platform({"kaufland": _catalog()})
    platform.status["/v1/installations"] = 200  # an empty body, not the documented JSON
    client = _client(platform)

    report = sync(tmp_path, [_receipt("Kaufland", "r1")], client, now=T0)

    assert report.errors and report.updated == []
    assert not (tmp_path / "platform" / "installation.json").exists()
    assert not any(p.startswith("/v1/catalogs/") for p in platform.paths())

    del platform.status["/v1/installations"]
    assert sync(tmp_path, [_receipt("Kaufland", "r1")], client, now=T0).updated == ["Kaufland"]


def test_a_malformed_send_reply_keeps_the_submissions_and_the_downloaded_catalog(tmp_path):
    platform = Platform({"kaufland": _catalog()})
    platform.status["/v1/submissions"] = 200
    receipt = _decided_non_products(tmp_path, "Tragetasche")
    Outbox(tmp_path).queue_mapping("Kaufland", "Tragetasche", Decimal("0.20"), non_product=True, now=T0)

    report = sync(tmp_path, [receipt], _client(platform), now=T0 + timedelta(days=15))

    assert report.updated == ["Kaufland"]
    assert report.errors and report.sent == 0
    assert len(Outbox(tmp_path).entries()) == 1


def test_a_failed_key_request_downloads_nothing_and_the_next_sync_tries_again(tmp_path):
    platform = Platform({"kaufland": _catalog()})
    platform.status["/v1/installations"] = 503
    client = _client(platform)

    report = sync(tmp_path, [_receipt("Kaufland", "r1")], client, now=T0)

    assert report.errors
    assert not (tmp_path / "platform" / "installation.json").exists()
    assert platform.paths() == ["/v1/installations"]

    del platform.status["/v1/installations"]
    assert sync(tmp_path, [_receipt("Kaufland", "r1")], client, now=T0).updated == ["Kaufland"]


def test_the_same_proposal_is_queued_once_whatever_the_price(tmp_path):
    outbox = Outbox(tmp_path)
    outbox.queue_mapping("Kaufland", "Toffifee", Decimal("1.99"), product=ProductRef(catalog_id="p-toffifee-125g"), now=T0)
    outbox.queue_mapping("Kaufland", "Toffifee", Decimal("2.49"), product=ProductRef(catalog_id="p-toffifee-125g"), now=T0)
    assert len(outbox.entries()) == 1

    outbox.queue_mapping("Kaufland", "Toffifee", Decimal("1.99"), non_product=True, now=T0)
    assert len(outbox.entries()) == 2


def _stored_installation(data_dir) -> dict:
    return json.loads((data_dir / "platform" / "installation.json").read_text())


def test_an_unknown_key_is_replaced_and_the_sync_carries_on(tmp_path):
    platform = Platform({"kaufland": _catalog()})
    client = _client(platform)
    sync(tmp_path, [_receipt("Kaufland", "r0", name="Nichts")], client, now=T0)
    old = _stored_installation(tmp_path)
    platform.unknown_keys.add(old["installation_key"])
    platform.catalogs["kaufland"] = _catalog(version="2027-01-11.1")

    report = sync(tmp_path, [_receipt("Kaufland", "r1")], client, now=T0)

    assert report.errors == [] and report.updated == ["Kaufland"]
    stored = _stored_installation(tmp_path)
    assert stored["installation_key"] != old["installation_key"]
    assert stored["decisions_checked"] is True
    assert platform.paths().count("/v1/installations") == 2


def test_submissions_rejected_for_an_unknown_key_go_out_under_the_new_one(tmp_path):
    platform = Platform()
    client = _client(platform)
    receipt = _decided_non_products(tmp_path, "Tragetasche")
    sync(tmp_path, [receipt], _client(platform, send_submissions=False), now=T0)
    assert len(Outbox(tmp_path).entries()) == 1
    platform.unknown_keys.add(_stored_installation(tmp_path)["installation_key"])

    report = sync(tmp_path, [receipt], client, now=T0 + timedelta(days=15))

    assert report.sent == 1 and report.errors == []
    assert Outbox(tmp_path).entries() == []


def test_a_blocked_key_is_not_replaced(tmp_path):
    platform = Platform({"kaufland": _catalog()})
    client = _client(platform)
    sync(tmp_path, [_receipt("Kaufland", "r0", name="Nichts")], client, now=T0)
    key = _stored_installation(tmp_path)["installation_key"]
    platform.blocked_keys.add(key)
    platform.catalogs["kaufland"] = _catalog(version="2027-01-11.1")

    report = sync(tmp_path, [_receipt("Kaufland", "r1")], client, now=T0)

    assert report.errors and "403" in report.errors[0]
    assert _stored_installation(tmp_path)["installation_key"] == key
    assert platform.paths().count("/v1/installations") == 1


def test_a_platform_that_rejects_every_key_gets_one_new_key_per_sync(tmp_path):
    platform = Platform({"kaufland": _catalog(), "rewe": _catalog("REWE", "r-1")})
    client = _client(platform)
    sync(tmp_path, [_receipt("Kaufland", "r0", name="Nichts")], client, now=T0)
    platform.forget_every_key = True
    receipts = [_receipt("Kaufland", "r1"), _receipt("REWE", "r2")]

    report = sync(tmp_path, receipts, client, now=T0)

    assert len(report.errors) == 2
    assert platform.paths().count("/v1/installations") == 2


def _queue_decided(tmp_path, count: int) -> Receipt:
    names = [f"Pfand {i:03}" for i in range(count)]
    receipt = _decided_non_products(tmp_path, *names)
    for name in names:
        Outbox(tmp_path).queue_mapping("Kaufland", name, Decimal("0.20"), non_product=True, now=T0)
    return receipt


def test_a_large_backlog_goes_out_in_chunks_of_at_most_100(tmp_path):
    platform = Platform()
    receipt = _queue_decided(tmp_path, 250)

    report = sync(tmp_path, [receipt], _client(platform), now=T0 + timedelta(days=15))

    sizes = [len(json.loads(r.content)["submissions"]) for r in platform.requests if r.url.path == "/v1/submissions"]
    assert sizes == [100, 100, 50]
    assert [s["name"] for s in platform.received] == [f"Pfand {i:03}" for i in range(250)]
    assert report.sent == 250
    assert Outbox(tmp_path).entries() == []


def test_a_failed_chunk_keeps_it_and_the_later_chunks_for_the_next_sync(tmp_path):
    platform = Platform()
    platform.fail_submission_requests_from = 2
    receipt = _queue_decided(tmp_path, 250)

    report = sync(tmp_path, [receipt], _client(platform), now=T0 + timedelta(days=15))

    assert platform.submission_requests == 2
    assert report.sent == 100 and report.errors
    assert [e.submission.name for e in Outbox(tmp_path).entries()] == [f"Pfand {i:03}" for i in range(100, 250)]
