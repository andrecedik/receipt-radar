"""Tests for the Web Upload HTTP endpoint (see CONTEXT.md's Web Upload)."""

import json

import httpx
from datetime import datetime, timedelta
from decimal import Decimal

from pathlib import Path

import pytest

from fastapi.testclient import TestClient

from receipt_radar.catalog import CatalogStore, origin_hash

from receipt_radar.grocy_client import GrocyLocation, GrocyProduct, GrocyQuantityUnit
from receipt_radar.grocy_store import GrocyProductDefaults, GrocyStore
from receipt_radar.models import LineItem, Receipt, Store
from receipt_radar.platform_client import PlatformClient, sync
from receipt_radar.submissions import Outbox
from receipt_radar.product_resolution import resolve_receipt
from receipt_radar.products import ProductStore
from receipt_radar.server import create_app
from receipt_radar.store import ReceiptStore

from platform_stub import Platform

CATALOG_FIXTURE = Path(__file__).parent / "fixtures" / "catalog" / "kaufland-v1.json"


def _client(tmp_path):
    store = ReceiptStore(data_dir=tmp_path / "data")
    app = create_app(store, web_dir=tmp_path / "web")
    return TestClient(app), store


def test_health_check(tmp_path):
    client, _store = _client(tmp_path)

    res = client.get("/api/health")

    assert res.status_code == 200
    assert res.json() == {"status": "ok"}


def _install_fake_parse_file(monkeypatch, *, receipt_id="r1", total="12.34", raises=None):
    """Stand in for the real parse_file: mirrors its contract of setting
    source_file to the path it was given, without touching a real PDF."""

    def fake_parse_file(path):
        if raises is not None:
            raise raises
        return Receipt(
            receipt_id=receipt_id,
            purchased_at=datetime(2026, 8, 21, 23, 39, 39),
            store=Store(name="Kaufland"),
            line_items=[],
            total=Decimal(total),
            source_file=str(path),
        )

    monkeypatch.setattr("receipt_radar.server.parse_file", fake_parse_file)


def test_upload_adds_a_new_receipt(tmp_path, monkeypatch):
    client, store = _client(tmp_path)
    _install_fake_parse_file(monkeypatch, receipt_id="r1", total="12.34")

    res = client.post(
        "/api/upload", files={"file": ("receipt.pdf", b"fake pdf bytes", "application/pdf")}
    )

    assert res.status_code == 200
    assert res.json() == {"status": "added", "receipt_id": "r1", "total": "12.34", "currency": "EUR"}
    assert len(store.all()) == 1


def test_upload_is_idempotent(tmp_path, monkeypatch):
    client, store = _client(tmp_path)
    _install_fake_parse_file(monkeypatch, receipt_id="r1", total="12.34")
    client.post("/api/upload", files={"file": ("receipt.pdf", b"fake pdf bytes", "application/pdf")})

    res = client.post(
        "/api/upload", files={"file": ("receipt.pdf", b"fake pdf bytes 2", "application/pdf")}
    )

    assert res.status_code == 200
    assert res.json() == {"status": "duplicate", "receipt_id": "r1"}
    assert len(store.all()) == 1


def test_upload_rejects_an_unsupported_file_type(tmp_path):
    client, store = _client(tmp_path)

    res = client.post(
        "/api/upload", files={"file": ("receipt.txt", b"not a pdf", "text/plain")}
    )

    assert res.status_code == 422
    assert store.all() == []


def test_upload_accepts_a_png_screenshot(tmp_path, monkeypatch):
    client, store = _client(tmp_path)
    _install_fake_parse_file(monkeypatch, receipt_id="lidl-1", total="3.83")

    res = client.post(
        "/api/upload", files={"file": ("PNG image-ABC-1.png", b"fake png bytes", "image/png")}
    )

    assert res.status_code == 200
    assert res.json()["status"] == "added"
    assert [r.receipt_id for r in store.all()] == ["lidl-1"]


def test_upload_reports_a_parse_failure(tmp_path, monkeypatch):
    client, store = _client(tmp_path)
    _install_fake_parse_file(monkeypatch, raises=ValueError("not a Kaufland receipt"))

    res = client.post(
        "/api/upload", files={"file": ("receipt.pdf", b"fake pdf bytes", "application/pdf")}
    )

    assert res.status_code == 422
    assert res.json() == {"detail": "not a Kaufland receipt"}
    assert store.all() == []


def test_upload_refreshes_the_web_data(tmp_path, monkeypatch):
    client, _store = _client(tmp_path)
    web_dir = tmp_path / "web"
    _install_fake_parse_file(monkeypatch, receipt_id="r1", total="12.34")

    client.post("/api/upload", files={"file": ("receipt.pdf", b"fake pdf bytes", "application/pdf")})

    receipts_json = web_dir / "public" / "data" / "receipts.json"
    assert receipts_json.exists()
    data = json.loads(receipts_json.read_text("utf-8"))
    assert len(data) == 1
    assert data[0]["receipt_id"] == "r1"

    # source_file (see _install_fake_parse_file) points at the real bytes the
    # endpoint persisted under store.data_dir/uploads/ before parsing, so
    # export_web_data finds a real file to copy here -- not a fake.
    assert (web_dir / "public" / "pdfs" / "r1.pdf").exists()


def test_static_mount_serves_index_html(tmp_path):
    web_dir = tmp_path / "web"
    (web_dir / "public").mkdir(parents=True)
    (web_dir / "public" / "index.html").write_text("<h1>receipt-radar</h1>", encoding="utf-8")
    store = ReceiptStore(data_dir=tmp_path / "data")
    client = TestClient(create_app(store, web_dir))

    res = client.get("/")

    assert res.status_code == 200
    assert "<h1>receipt-radar</h1>" in res.text


def test_static_mount_serves_nested_assets(tmp_path):
    web_dir = tmp_path / "web"
    (web_dir / "public" / "assets").mkdir(parents=True)
    (web_dir / "public" / "assets" / "app.js").write_text("console.log('hi')", encoding="utf-8")
    store = ReceiptStore(data_dir=tmp_path / "data")
    client = TestClient(create_app(store, web_dir))

    res = client.get("/assets/app.js")

    assert res.status_code == 200
    assert res.text == "console.log('hi')"


def test_static_mount_handles_missing_public_dir(tmp_path):
    web_dir = tmp_path / "web"  # web_dir/public/ deliberately never created

    client, _store = _client(tmp_path)

    res = client.get("/")

    assert res.status_code == 404


class _FakeGrocyClient:
    def __init__(self, *, connected=True, fail_product_ids=None, fail_create_names=()):
        self.connected = connected
        self._fail_create_names = set(fail_create_names)
        self.added = []
        self.created = []
        self._fail_product_ids = fail_product_ids or set()
        self._next_id = 200

    def search_products(self, query):
        return [GrocyProduct(id=1, name="Milch")] if query else []

    def list_locations(self):
        return [GrocyLocation(id=1, name="Pantry")]

    def list_quantity_units(self):
        return [GrocyQuantityUnit(id=3, name="Stück")]

    def create_product(self, name, location_id, qu_id_purchase, qu_id_stock):
        if name in self._fail_create_names:
            raise httpx.HTTPStatusError(
                "400 Bad Request", request=httpx.Request("POST", "http://grocy"),
                response=httpx.Response(400),
            )
        self.created.append(name)
        self._next_id += 1
        return self._next_id

    def add_stock(self, product_id, amount, price, purchased_date):
        if product_id in self._fail_product_ids:
            raise RuntimeError("Grocy unreachable")
        self.added.append(product_id)

    def check_connection(self):
        return self.connected


def _grocy_client_app(tmp_path, *, grocy_client=None, monkeypatch=None):
    if grocy_client is None and monkeypatch is not None:
        monkeypatch.delenv("GROCY_URL", raising=False)
        monkeypatch.delenv("GROCY_API_KEY", raising=False)
    store = ReceiptStore(data_dir=tmp_path / "data")
    grocy_store = GrocyStore(data_dir=tmp_path / "data")
    app = create_app(store, web_dir=tmp_path / "web", grocy_store=grocy_store, grocy_client=grocy_client)
    return TestClient(app), store, grocy_store


def _item(name, price="2.00") -> LineItem:
    return LineItem(name=name, quantity=Decimal(1), unit_price=Decimal(price),
                    total_price=Decimal(price), tax_class="A")


def _receipt(rid, items, day=27) -> Receipt:
    return Receipt(receipt_id=rid, purchased_at=datetime(2026, 8, day, 10, 0, 0),
                   store=Store(name="Kaufland"), line_items=items,
                   total=sum((li.total_price for li in items), Decimal(0)))


def _receipt_with_one_item(rid="r1", name="Milch", price="2.00", day=27) -> Receipt:
    return _receipt(rid, [_item(name, price)], day=day)


def _products(tmp_path) -> ProductStore:
    return ProductStore(tmp_path / "data")


def test_mapping_api_shows_weighed_prices_in_cents(tmp_path, monkeypatch):
    # 0.582 kg for 0.75 EUR is 1.2886... EUR/kg -- shown as 1.29
    client, store, _gs = _grocy_client_app(tmp_path, monkeypatch=monkeypatch)
    bananas = LineItem(name="Bananen", quantity=Decimal("0.582"), unit_price=Decimal("1.29"),
                       total_price=Decimal("0.75"), tax_class="A")
    store.save(_receipt("r1", [bananas]))

    assert client.get("/api/mappings/pending").json()["undecided"][0]["last_price"] == "1.29"
    client.post("/api/mappings", json={
        "retailer": "Kaufland", "name": "Bananen", "product": {"new_product": {"name": "Bananen"}},
    })
    [product] = client.get("/api/products").json()
    assert (product["price_min"], product["price_max"]) == ("1.29", "1.29")


def test_mapping_works_without_grocy_and_grocy_links_need_it(tmp_path, monkeypatch):
    client, store, _gs = _grocy_client_app(tmp_path, monkeypatch=monkeypatch)
    store.save(_receipt_with_one_item("r1", "Milch"))
    assert client.get("/api/mappings/pending").json()["count"] == 1

    res = client.post("/api/mappings", json={
        "retailer": "Kaufland", "name": "Milch", "product": {"new_product": {"name": "H-Milch 1 l"}},
    })

    assert res.status_code == 200
    assert client.get("/api/mappings/pending").json()["count"] == 0
    [product] = _products(tmp_path).all_products().values()
    assert product.name == "H-Milch 1 l"
    put = client.put(f"/api/products/{product.id}/grocy-link", json={"kind": "existing", "grocy_product_id": 1})
    assert put.status_code == 503
    assert client.get("/api/grocy/search", params={"q": "Milch"}).status_code == 503
    assert client.post("/api/grocy/receipts/r1/retry").status_code == 503


def test_a_new_product_takes_a_count_and_the_size_of_one_piece(tmp_path, monkeypatch):
    client, store, _gs = _grocy_client_app(tmp_path, monkeypatch=monkeypatch)
    store.save(_receipt_with_one_item("r1", "Coca-Cola", "10.99"))

    res = client.post("/api/mappings", json={"retailer": "Kaufland", "name": "Coca-Cola", "product": {"new_product": {
        "name": "Coca-Cola (Kiste)", "pack_count": 20, "pack_size_value": "1", "pack_size_unit": "l",
    }}})

    assert res.status_code == 200
    [product] = client.get("/api/products").json()
    assert (product["pack_count"], product["pack_size_value"], product["pack_size_unit"]) == (20, "1", "l")


@pytest.mark.parametrize(
    "pack",
    [
        {"pack_size_value": "20", "pack_size_unit": "Stk"},
        {"pack_size_value": "1"},
        {"pack_size_unit": "l"},
        {"pack_count": 0},
        {"pack_count": 2.5},
        {"pack_size_value": "0", "pack_size_unit": "l"},
    ],
)
def test_a_pack_size_outside_the_format_is_refused(tmp_path, monkeypatch, pack):
    client, store, _gs = _grocy_client_app(tmp_path, monkeypatch=monkeypatch)
    store.save(_receipt_with_one_item("r1", "Coca-Cola", "10.99"))

    res = client.post("/api/mappings", json={
        "retailer": "Kaufland", "name": "Coca-Cola", "product": {"new_product": {"name": "Coca-Cola", **pack}},
    })

    assert res.status_code == 422
    assert _products(tmp_path).all_products() == {}


def test_an_edit_that_leaves_a_size_without_a_unit_is_refused(tmp_path, monkeypatch):
    client, _store, _gs = _grocy_client_app(tmp_path, monkeypatch=monkeypatch)
    p = _products(tmp_path).create_product("Milch", origin="user")

    res = client.put(f"/api/products/{p.id}", json={"pack_size_value": "1"})

    assert res.status_code == 422
    assert _products(tmp_path).get_product(p.id).pack_size_value is None


def test_the_pending_list_orders_sections_and_counts_them(tmp_path):
    client, store, _gs = _grocy_client_app(tmp_path, grocy_client=_FakeGrocyClient())
    ps = _products(tmp_path)
    bar = ps.create_product("Milka 100 g", origin="user", grocy_product_id=10)
    maxx = ps.create_product("Milka Maxx", origin="user", grocy_product_id=11)
    ps.decide_mapping("Kaufland", "Milka Haselnuss", product_ids=[bar.id, maxx.id], decided_by="user")
    bag = ps.create_product("Tragetasche", origin="user")  # no Grocy decision yet
    ps.decide_mapping("Kaufland", "Tragetasche", product_ids=[bag.id], decided_by="user")
    for day, price in [(1, "0.89"), (2, "0.95"), (3, "17.99")]:
        store.save(_receipt_with_one_item(f"radler{day}", "Radler", price, day=day))
    store.save(_receipt("r4", [_item("Milka Haselnuss", "1.99"), _item("Käse"), _item("Tragetasche", "0.30")], day=4))
    store.save(_receipt("r5", [_item("Brot"), _item("Käse")], day=5))

    body = client.get("/api/mappings/pending").json()

    [amb] = body["ambiguous"]
    assert (amb["receipt_id"], amb["index"], amb["price"]) == ("r4", 0, "1.99")
    assert [c["id"] for c in amb["candidates"]] == [bar.id, maxx.id]
    assert [f["name"] for f in body["flagged"]] == ["Radler"]
    # Radler is undecided too, but it is asked once, under "flagged"
    assert [(u["name"], u["purchases"]) for u in body["undecided"]] == [("Käse", 2), ("Brot", 1)]
    assert [p["id"] for p in body["grocy_undecided"]] == [bag.id]
    assert body["count"] == 5


def test_a_split_by_price_boundary_settles_a_flagged_name(tmp_path):
    client, store, _gs = _grocy_client_app(tmp_path, grocy_client=_FakeGrocyClient())
    for day, price in [(1, "0.99"), (2, "0.99"), (3, "4.79")]:
        store.save(_receipt_with_one_item(f"t{day}", "Toffifee", price, day=day))
    assert [f["name"] for f in client.get("/api/mappings/pending").json()["flagged"]] == ["Toffifee"]

    res = client.post("/api/mappings/splits", json={
        "retailer": "Kaufland", "name": "Toffifee", "boundaries": ["2.50"],
        "products": [
            {"new_product": {"name": "Toffifee 125 g"}, "grocy": {"kind": "not_in_grocy"}},
            {"new_product": {"name": "Toffifee 400 g"}, "grocy": {"kind": "existing", "grocy_product_id": 1}},
        ],
    })

    assert res.status_code == 200
    body = client.get("/api/mappings/pending").json()
    assert body["flagged"] == [] and body["ambiguous"] == [] and body["undecided"] == []
    assert set(res.json()["pushed_receipt_ids"]) == {"t1", "t2", "t3"}


def test_a_boundary_that_leaves_a_product_without_purchases_is_rejected(tmp_path):
    client, store, _gs = _grocy_client_app(tmp_path, grocy_client=_FakeGrocyClient())
    for day, price in [(1, "0.99"), (2, "0.99"), (3, "4.79")]:
        store.save(_receipt_with_one_item(f"t{day}", "Toffifee", price, day=day))

    res = client.post("/api/mappings/splits", json={
        "retailer": "Kaufland", "name": "Toffifee", "boundaries": ["0.50"],
        "products": [{"new_product": {"name": "Tiny"}}, {"new_product": {"name": "Toffifee"}}],
    })

    assert res.status_code == 422
    assert _products(tmp_path).all_products() == {}


def test_a_split_that_grocy_rejects_halfway_saves_no_local_product(tmp_path):
    grocy = _FakeGrocyClient(fail_create_names={"Toffifee 400 g"})
    client, store, gs = _grocy_client_app(tmp_path, grocy_client=grocy)
    gs.set_defaults(GrocyProductDefaults(location_id=1, quantity_unit_id=3))
    for day, price in [(1, "0.99"), (2, "0.99"), (3, "4.79")]:
        store.save(_receipt_with_one_item(f"t{day}", "Toffifee", price, day=day))

    res = client.post("/api/mappings/splits", json={
        "retailer": "Kaufland", "name": "Toffifee", "boundaries": ["2.50"],
        "products": [
            {"new_product": {"name": "Toffifee 125 g"}, "grocy": {"kind": "create"}},
            {"new_product": {"name": "Toffifee 400 g"}, "grocy": {"kind": "create"}},
        ],
    })

    assert res.status_code == 502
    assert "Toffifee 125 g" in res.json()["detail"]
    assert _products(tmp_path).all_products() == {}


def test_confirming_one_product_clears_the_flag(tmp_path):
    client, store, _gs = _grocy_client_app(tmp_path, grocy_client=_FakeGrocyClient())
    for day, price in [(1, "0.99"), (2, "0.99"), (3, "4.79")]:
        store.save(_receipt_with_one_item(f"t{day}", "Toffifee", price, day=day))

    res = client.post("/api/mappings/splits", json={"retailer": "Kaufland", "name": "Toffifee", "confirm_single": True})

    assert res.status_code == 200
    assert client.get("/api/mappings/pending").json()["flagged"] == []


def test_a_third_purchase_flags_a_name(tmp_path):
    client, store, _gs = _grocy_client_app(tmp_path, grocy_client=_FakeGrocyClient())
    store.save(_receipt_with_one_item("a", "Radler", "0.89", day=1))
    store.save(_receipt_with_one_item("b", "Radler", "17.99", day=2))
    assert client.get("/api/mappings/pending").json()["flagged"] == []

    store.save(_receipt_with_one_item("c", "Radler", "0.95", day=3))

    assert [f["name"] for f in client.get("/api/mappings/pending").json()["flagged"]] == ["Radler"]


def test_deciding_a_new_product_with_a_grocy_link_pushes_the_ready_receipt(tmp_path):
    fake = _FakeGrocyClient()
    client, store, gs = _grocy_client_app(tmp_path, grocy_client=fake)
    store.save(_receipt_with_one_item("r1", "Milch"))

    res = client.post("/api/mappings", json={
        "retailer": "Kaufland", "name": "Milch",
        "product": {"new_product": {"name": "H-Milch"}, "grocy": {"kind": "existing", "grocy_product_id": 1}},
    })

    assert res.status_code == 200
    assert res.json() == {"pushed_receipt_ids": ["r1"]}
    assert fake.added == [1]
    assert gs.get_push_state("r1")[0].status == "pushed"


def test_deciding_with_a_new_grocy_product_creates_it_with_the_defaults(tmp_path):
    fake = _FakeGrocyClient()
    client, store, gs = _grocy_client_app(tmp_path, grocy_client=fake)
    gs.set_defaults(GrocyProductDefaults(location_id=1, quantity_unit_id=3))
    store.save(_receipt_with_one_item("r1", "Neues Produkt"))

    res = client.post("/api/mappings", json={
        "retailer": "Kaufland", "name": "Neues Produkt",
        "product": {"new_product": {"name": "Neues Produkt"}, "grocy": {"kind": "create"}},
    })

    assert res.status_code == 200
    assert fake.created == ["Neues Produkt"]
    assert fake.added == [201]


def test_creating_a_grocy_product_without_defaults_changes_nothing(tmp_path):
    fake = _FakeGrocyClient()
    client, store, _gs = _grocy_client_app(tmp_path, grocy_client=fake)
    store.save(_receipt_with_one_item("r1", "Neues Produkt"))

    res = client.post("/api/mappings", json={
        "retailer": "Kaufland", "name": "Neues Produkt",
        "product": {"new_product": {"name": "Neues Produkt"}, "grocy": {"kind": "create"}},
    })

    assert res.status_code == 409
    assert res.json()["detail"] == "Grocy Product Defaults are not configured yet."
    assert fake.created == []
    assert _products(tmp_path).all_products() == {}


def test_a_non_product_decision_makes_the_receipt_ready(tmp_path):
    client, store, gs = _grocy_client_app(tmp_path, grocy_client=_FakeGrocyClient())
    store.save(_receipt_with_one_item("r1", "Tragetasche"))

    res = client.post("/api/mappings", json={"retailer": "Kaufland", "name": "Tragetasche", "non_product": True})

    assert res.json() == {"pushed_receipt_ids": ["r1"]}
    assert gs.get_push_state("r1") == {}


def test_assigning_an_ambiguous_line_removes_it_and_pushes_the_receipt(tmp_path):
    fake = _FakeGrocyClient()
    client, store, _gs = _grocy_client_app(tmp_path, grocy_client=fake)
    ps = _products(tmp_path)
    bar = ps.create_product("Milka 100 g", origin="user", grocy_product_id=10)
    maxx = ps.create_product("Milka Maxx", origin="user", grocy_product_id=11)
    ps.decide_mapping("Kaufland", "Milka Haselnuss", product_ids=[bar.id, maxx.id], decided_by="user")
    store.save(_receipt_with_one_item("r1", "Milka Haselnuss", "1.99"))

    res = client.post("/api/mappings/lines", json={"receipt_id": "r1", "index": 0, "product": {"product_id": maxx.id}})

    assert res.json() == {"pushed_receipt_ids": ["r1"]}
    assert fake.added == [11]
    assert client.get("/api/mappings/pending").json()["ambiguous"] == []


def test_a_second_product_can_link_to_an_already_linked_grocy_product(tmp_path):
    client, _store, _gs = _grocy_client_app(tmp_path, grocy_client=_FakeGrocyClient())
    ps = _products(tmp_path)
    ps.create_product("Toffifee 125 g", origin="user", grocy_product_id=7)
    box = ps.create_product("Toffifee 400 g", origin="user")

    res = client.put(f"/api/products/{box.id}/grocy-link", json={"kind": "existing", "grocy_product_id": 7})

    assert res.status_code == 200
    assert ps.get_product(box.id).grocy_product_id == 7


def test_a_catalog_product_gets_its_grocy_link_and_then_pushes(tmp_path):
    fake = _FakeGrocyClient()
    client, store, _gs = _grocy_client_app(tmp_path, grocy_client=fake)
    CatalogStore(tmp_path / "data").save(json.loads(CATALOG_FIXTURE.read_text("utf-8")))
    store.save(_receipt_with_one_item("r1", "Toffifee", "1.99"))
    [pending] = client.get("/api/mappings/pending").json()["grocy_undecided"]
    assert pending["id"] == "p-toffifee-125g"

    res = client.put("/api/products/p-toffifee-125g/grocy-link", json={"kind": "existing", "grocy_product_id": 5})

    assert res.json() == {"pushed_receipt_ids": ["r1"]}
    assert fake.added == [5]


def test_products_can_be_listed_and_edited(tmp_path):
    client, store, _gs = _grocy_client_app(tmp_path, grocy_client=_FakeGrocyClient())
    ps = _products(tmp_path)
    p = ps.create_product("Milch", origin="user")
    ps.decide_mapping("Kaufland", "H-MILCH 3,5%", product_ids=[p.id], decided_by="user")
    store.save(_receipt_with_one_item("r1", "H-MILCH 3,5%", "1.19"))

    res = client.put(f"/api/products/{p.id}", json={"pack_size_value": "1", "pack_size_unit": "l"})

    assert res.status_code == 200
    [listed] = client.get("/api/products").json()
    assert (listed["name"], listed["pack_size_value"], listed["pack_size_unit"]) == ("Milch", "1", "l")
    assert listed["names"] == [{"retailer": "Kaufland", "name": "H-MILCH 3,5%"}]
    assert (listed["price_min"], listed["price_max"], listed["purchases"]) == ("1.19", "1.19", 1)


def test_unknown_products_and_retailers_are_rejected(tmp_path):
    client, store, _gs = _grocy_client_app(tmp_path, grocy_client=_FakeGrocyClient())
    store.save(_receipt_with_one_item("r1", "Milch"))

    assert client.put("/api/products/local-nope", json={"name": "x"}).status_code == 404
    assert client.post("/api/mappings", json={
        "retailer": "Kaufland", "name": "Milch", "product": {"product_id": "local-nope"},
    }).status_code == 404
    assert client.post("/api/mappings", json={
        "retailer": "Netto", "name": "Milch", "non_product": True,
    }).status_code == 422


def test_grocy_search_proxies_to_the_client(tmp_path):
    client, _store, _gs = _grocy_client_app(tmp_path, grocy_client=_FakeGrocyClient())

    res = client.get("/api/grocy/search", params={"q": "Milch"})

    assert res.status_code == 200
    assert res.json() == [{"id": 1, "name": "Milch"}]


def test_grocy_pending_lists_only_failed_pushes(tmp_path):
    fake = _FakeGrocyClient(fail_product_ids={1})
    client, store, _gs = _grocy_client_app(tmp_path, grocy_client=fake)
    store.save(_receipt_with_one_item("r1", "Milch"))
    store.save(_receipt_with_one_item("r2", "Käse"))  # undecided: a Mapping page matter now
    client.post("/api/mappings", json={
        "retailer": "Kaufland", "name": "Milch",
        "product": {"new_product": {"name": "Milch"}, "grocy": {"kind": "existing", "grocy_product_id": 1}},
    })

    body = client.get("/api/grocy/pending").json()

    assert [r["receipt_id"] for r in body] == ["r1"]
    assert body[0]["failed"] == [{"index": 0, "name": "Milch", "error": "Grocy unreachable"}]
    assert body[0]["ready_to_push"] is False


def test_a_ready_receipt_that_was_never_pushed_waits_for_a_request(tmp_path):
    # e.g. a receipt the migration made ready: it is offered, not pushed
    fake = _FakeGrocyClient()
    client, store, gs = _grocy_client_app(tmp_path, grocy_client=fake)
    ps = _products(tmp_path)
    milk = ps.create_product("Milch", origin="user", grocy_product_id=1)
    ps.decide_mapping("Kaufland", "Milch", product_ids=[milk.id], decided_by="user")
    store.save(_receipt_with_one_item("r1", "Milch"))
    store.save(_receipt("r2", [_item("Milch"), _item("Butter")]))  # "Butter" undecided: not ready

    body = client.get("/api/grocy/pending").json()

    assert [(r["receipt_id"], r["ready_to_push"], r["failed"]) for r in body] == [("r1", True, [])]
    assert fake.added == []
    assert client.post("/api/grocy/receipts/r1/retry").json() == {"all_pushed": True}
    assert fake.added == [1]
    assert client.get("/api/grocy/pending").json() == []


def test_grocy_pending_offers_nothing_without_grocy(tmp_path, monkeypatch):
    client, store, _gs = _grocy_client_app(tmp_path, monkeypatch=monkeypatch)
    ps = _products(tmp_path)
    milk = ps.create_product("Milch", origin="user", not_in_grocy=True)
    ps.decide_mapping("Kaufland", "Milch", product_ids=[milk.id], decided_by="user")
    store.save(_receipt_with_one_item("r1", "Milch"))

    assert client.get("/api/grocy/pending").json() == []


def test_grocy_retry_only_reattempts_failed_items(tmp_path):
    fake = _FakeGrocyClient(fail_product_ids={1})
    client, store, gs = _grocy_client_app(tmp_path, grocy_client=fake)
    store.save(_receipt_with_one_item("r1", "Milch"))
    client.post("/api/mappings", json={
        "retailer": "Kaufland", "name": "Milch",
        "product": {"new_product": {"name": "Milch"}, "grocy": {"kind": "existing", "grocy_product_id": 1}},
    })
    assert gs.get_push_state("r1")[0].status == "failed"

    fake._fail_product_ids = set()  # Grocy reachable again
    res = client.post("/api/grocy/receipts/r1/retry")

    assert res.status_code == 200
    assert res.json() == {"all_pushed": True}
    assert gs.get_push_state("r1")[0].status == "pushed"


def test_grocy_retry_409s_for_a_receipt_that_is_not_ready(tmp_path):
    # the retry must re-check Grocy Push Readiness itself, so a receipt
    # never gets a partial push through a direct retry call
    fake = _FakeGrocyClient()
    client, store, gs = _grocy_client_app(tmp_path, grocy_client=fake)
    ps = _products(tmp_path)
    milk = ps.create_product("Milch", origin="user", grocy_product_id=1)
    ps.decide_mapping("Kaufland", "Milch", product_ids=[milk.id], decided_by="user")
    store.save(_receipt("r1", [_item("Milch"), _item("Butter")]))  # "Butter" still undecided

    res = client.post("/api/grocy/receipts/r1/retry")

    assert res.status_code == 409
    assert fake.added == []
    assert gs.get_push_state("r1") == {}


def test_grocy_retry_404s_for_an_unknown_receipt(tmp_path):
    client, _store, _gs = _grocy_client_app(tmp_path, grocy_client=_FakeGrocyClient())

    assert client.post("/api/grocy/receipts/does-not-exist/retry").status_code == 404


def test_grocy_settings_get_reports_connection_and_choices(tmp_path):
    client, _store, _gs = _grocy_client_app(tmp_path, grocy_client=_FakeGrocyClient(connected=True))

    res = client.get("/api/grocy/settings")

    assert res.status_code == 200
    body = res.json()
    assert body["connected"] is True
    assert body["defaults"] is None
    assert body["locations"] == [{"id": 1, "name": "Pantry"}]
    assert body["quantity_units"] == [{"id": 3, "name": "Stück"}]


def test_grocy_settings_put_persists_defaults(tmp_path):
    client, _store, gs = _grocy_client_app(tmp_path, grocy_client=_FakeGrocyClient())

    res = client.put("/api/grocy/settings", json={"location_id": 1, "quantity_unit_id": 3})

    assert res.status_code == 200
    assert gs.get_defaults() == GrocyProductDefaults(location_id=1, quantity_unit_id=3)


def test_starting_the_server_migrates_v1_mappings(tmp_path):
    grocy_dir = tmp_path / "data" / "grocy"
    grocy_dir.mkdir(parents=True)
    (grocy_dir / "mappings.json").write_text(json.dumps({
        "Milch": {"grocy_product_id": 1, "skipped": False, "resolved_at": "2026-09-01T10:00:00"},
    }), encoding="utf-8")
    store = ReceiptStore(data_dir=tmp_path / "data")
    store.save(_receipt_with_one_item("r1", "Milch"))

    create_app(store, web_dir=tmp_path / "web")

    from receipt_radar.products import ProductStore
    [product] = ProductStore(tmp_path / "data").all_products().values()
    assert (product.name, product.grocy_product_id) == ("Milch", 1)


def test_the_web_export_says_which_product_each_line_is(tmp_path):
    from receipt_radar import export as export_mod

    ps = _products(tmp_path)
    bar = ps.create_product("Milka 100 g", origin="user", pack_size_value=Decimal("100"), pack_size_unit="g")
    maxx = ps.create_product("Milka Maxx", origin="user")
    ps.decide_mapping("Kaufland", "Milka Haselnuss", product_ids=[bar.id, maxx.id], decided_by="user")
    ps.decide_mapping("Kaufland", "Milka Ganznuss", product_ids=[bar.id], decided_by="user")
    receipt = _receipt("r1", [
        _item("Milka Ganznuss", "0.99"), _item("Milka Haselnuss", "1.99"),
        _item("Käse"), _item("Pfandartikel", "0.25"),
    ])

    export_mod.export_web_data([receipt], tmp_path / "web", ps.snapshot())

    [record] = json.loads((tmp_path / "web" / "public" / "data" / "receipts.json").read_text("utf-8"))
    lines = record["line_items"]
    assert {k: lines[0][k] for k in ("product_key", "product_name", "product_status")} == {
        "product_key": bar.id, "product_name": "Milka 100 g", "product_status": "decided",
    }
    assert (lines[0]["product_pack_size_value"], lines[0]["product_pack_size_unit"]) == ("100", "g")
    assert (lines[1]["product_key"], lines[1]["product_status"]) == (None, "ambiguous")
    assert (lines[2]["product_key"], lines[2]["product_name"], lines[2]["product_status"]) == (
        "implicit:Kaufland:Käse", "Käse", "implicit",
    )
    assert (lines[3]["product_key"], lines[3]["product_status"]) == (None, "non_product")


# --- Mapping Submissions and catalog conflicts ------------------------------

def _catalog_doc(version_bump: dict | None = None) -> dict:
    doc = json.loads(CATALOG_FIXTURE.read_text("utf-8"))
    for mapping in doc["mappings"]:
        if version_bump and mapping["name"] in version_bump:
            mapping["version"] = version_bump[mapping["name"]]
    return doc


def _platform_app(tmp_path, monkeypatch, platform=None, *, with_catalog=True):
    monkeypatch.delenv("GROCY_URL", raising=False)
    monkeypatch.delenv("GROCY_API_KEY", raising=False)
    platform = platform or Platform()
    if with_catalog:
        CatalogStore(tmp_path / "data").save(_catalog_doc())
    client = PlatformClient(
        "https://platform.example", send_submissions=True, transport=httpx.MockTransport(platform.handler),
    )
    store = ReceiptStore(data_dir=tmp_path / "data")
    app = create_app(store, web_dir=tmp_path / "web", platform_client=client)
    return TestClient(app), store, client


def _queued(tmp_path) -> list[dict]:
    return [e.submission.model_dump(mode="json", exclude_none=True) for e in Outbox(tmp_path / "data").entries()]


def test_deciding_a_name_the_catalog_lacks_queues_one_submission(tmp_path, monkeypatch):
    client, store, _pc = _platform_app(tmp_path, monkeypatch)
    store.save(_receipt("r1", [_item("Bio Bananen", "1.29"), _item("Toffifee", "1.99")]))

    client.post("/api/mappings", json={
        "retailer": "Kaufland", "name": "Bio Bananen", "product": {"new_product": {"name": "Bio Bananen 1 kg"}},
    })
    res = client.post("/api/mappings", json={
        "retailer": "Kaufland", "name": "Toffifee", "product": {"product_id": "p-toffifee-125g"},
    })

    assert res.status_code == 200
    [queued] = _queued(tmp_path)
    assert (queued["name"], queued["price"], queued["product"]["name"]) == ("Bio Bananen", "1.29", "Bio Bananen 1 kg")
    assert queued["product"]["local_id"].startswith("local-")


def test_without_a_platform_decisions_queue_nothing(tmp_path, monkeypatch):
    monkeypatch.delenv("RECEIPT_RADAR_PLATFORM_URL", raising=False)
    client, store, _gs = _grocy_client_app(tmp_path, monkeypatch=monkeypatch)
    store.save(_receipt_with_one_item("r1", "Bio Bananen", "1.29"))

    client.post("/api/mappings", json={"retailer": "Kaufland", "name": "Bio Bananen", "non_product": True})

    assert _queued(tmp_path) == []


def test_an_answer_outside_the_catalog_band_queues_a_submission(tmp_path, monkeypatch):
    client, store, _pc = _platform_app(tmp_path, monkeypatch)
    store.save(_receipt_with_one_item("r1", "Milka Haselnuss", "1.99"))
    [line] = client.get("/api/mappings/pending").json()["ambiguous"]
    assert [c["id"] for c in line["candidates"]] == ["p-milka-haselnuss-100g", "p-milka-maxx-haselnuss"]

    client.post("/api/mappings/lines", json={
        "receipt_id": "r1", "index": 0, "product": {"product_id": "p-milka-haselnuss-100g"},
    })

    [queued] = _queued(tmp_path)
    assert (queued["name"], queued["price"], queued["product"]) == (
        "Milka Haselnuss", "1.99", {"catalog_id": "p-milka-haselnuss-100g"},
    )


def _decide_toffifee_my_way(client, store):
    store.save(_receipt_with_one_item("r1", "Toffifee", "4.79"))
    client.post("/api/mappings", json={
        "retailer": "Kaufland", "name": "Toffifee", "product": {"new_product": {"name": "Toffifee 375 g"}},
    })


def test_a_catalog_conflict_is_listed_with_both_mappings(tmp_path, monkeypatch):
    client, store, _pc = _platform_app(tmp_path, monkeypatch)
    _decide_toffifee_my_way(client, store)

    pending = client.get("/api/mappings/pending").json()

    [conflict] = pending["conflicts"]
    assert (conflict["name"], conflict["version"]) == ("Toffifee", 1)
    assert [p["name"] for p in conflict["mine"]["products"]] == ["Toffifee 375 g"]
    assert [p["name"] for p in conflict["catalog"]["products"]] == ["Toffifee 125 g"]
    assert pending["count"] == 1


def test_taking_the_catalogs_mapping_removes_the_user_decision_and_the_conflict(tmp_path, monkeypatch):
    client, store, _pc = _platform_app(tmp_path, monkeypatch)
    _decide_toffifee_my_way(client, store)

    res = client.post("/api/mappings/conflicts", json={
        "retailer": "Kaufland", "name": "Toffifee", "version": 1, "keep": "catalog",
    })

    assert res.status_code == 200
    assert ("Kaufland", "Toffifee") not in _products(tmp_path).all_mappings()
    assert client.get("/api/mappings/pending").json()["conflicts"] == []


def test_a_kept_decision_stays_quiet_until_the_catalog_entry_changes(tmp_path, monkeypatch):
    client, store, _pc = _platform_app(tmp_path, monkeypatch)
    _decide_toffifee_my_way(client, store)

    client.post("/api/mappings/conflicts", json={"retailer": "Kaufland", "name": "Toffifee", "version": 1, "keep": "mine"})
    CatalogStore(tmp_path / "data").save(_catalog_doc())
    assert client.get("/api/mappings/pending").json()["conflicts"] == []

    CatalogStore(tmp_path / "data").save(_catalog_doc({"Toffifee": 2}))
    assert [c["version"] for c in client.get("/api/mappings/pending").json()["conflicts"]] == [2]
    assert ("Kaufland", "Toffifee") in _products(tmp_path).all_mappings()


def test_a_conflict_still_shows_when_the_catalog_dropped_the_product_the_user_chose(tmp_path, monkeypatch):
    client, store, _pc = _platform_app(tmp_path, monkeypatch)
    store.save(_receipt_with_one_item("r1", "Toffifee", "1.99"))
    client.post("/api/mappings", json={
        "retailer": "Kaufland", "name": "Toffifee", "product": {"product_id": "p-toffifee-125g"},
    })
    merged = _catalog_doc({"Toffifee": 2})
    [old] = [p for p in merged["products"] if p["id"] == "p-toffifee-125g"]
    old["id"] = "p-toffifee-125g-v2"
    for mapping in merged["mappings"]:
        for mapped in mapping.get("products", []):
            if mapped["product_id"] == "p-toffifee-125g":
                mapped["product_id"] = "p-toffifee-125g-v2"
    CatalogStore(tmp_path / "data").save(merged)

    res = client.get("/api/mappings/pending")

    assert res.status_code == 200
    [conflict] = res.json()["conflicts"]
    assert conflict["mine"]["products"] == []
    assert [p["id"] for p in conflict["catalog"]["products"]] == ["p-toffifee-125g-v2"]
    assert client.post("/api/mappings/conflicts", json={
        "retailer": "Kaufland", "name": "Toffifee", "version": 2, "keep": "catalog",
    }).status_code == 200


def test_a_changed_decision_sends_only_the_new_one(tmp_path, monkeypatch):
    platform = Platform()
    client, store, platform_client = _platform_app(tmp_path, monkeypatch, platform, with_catalog=False)
    store.save(_receipt("r1", [_item("Bio Bananen", "1.29")]))
    client.post("/api/mappings", json={
        "retailer": "Kaufland", "name": "Bio Bananen", "product": {"new_product": {"name": "Bio Bananen 1 kg"}},
    })
    client.post("/api/mappings", json={"retailer": "Kaufland", "name": "Bio Bananen", "non_product": True})

    sync(tmp_path / "data", store.all(), platform_client, now=datetime.now() + timedelta(days=15))

    [sent] = platform.received
    assert (sent["name"], sent["non_product"]) == ("Bio Bananen", True)
    assert _queued(tmp_path) == []


def test_taking_the_catalogs_mapping_withdraws_the_queued_submission(tmp_path, monkeypatch):
    platform = Platform({"kaufland": _catalog_doc()})
    client, store, platform_client = _platform_app(tmp_path, monkeypatch, platform)
    _decide_toffifee_my_way(client, store)
    assert len(_queued(tmp_path)) == 1

    client.post("/api/mappings/conflicts", json={
        "retailer": "Kaufland", "name": "Toffifee", "version": 1, "keep": "catalog",
    })
    sync(tmp_path / "data", store.all(), platform_client, now=datetime.now() + timedelta(days=15))

    assert platform.received == []
    assert _queued(tmp_path) == []


def test_a_decision_travels_to_the_platform_and_comes_back_as_an_alias(tmp_path, monkeypatch):
    platform = Platform()
    client, store, platform_client = _platform_app(tmp_path, monkeypatch, platform, with_catalog=False)
    store.save(_receipt("r1", [_item("Bio Bananen", "1.29")]))
    client.post("/api/mappings", json={
        "retailer": "Kaufland", "name": "Bio Bananen", "product": {"new_product": {"name": "Bio Bananen 1 kg"}},
    })
    later = datetime.now() + timedelta(days=15)

    sync(tmp_path / "data", store.all(), platform_client, now=later)
    [sent] = platform.received
    doc = _catalog_doc()
    doc["catalog_version"] = "2027-01-11.1"
    doc["products"].append({"id": "p-bio-bananen", "name": "Bio Bananen", "origins": [origin_hash(sent["product"]["local_id"])]})
    doc["mappings"].append({"name": "Bio Bananen", "version": 1, "products": [{"product_id": "p-bio-bananen"}]})
    doc["mappings"].append({"name": "Bananen Bio", "version": 1, "products": [{"product_id": "p-bio-bananen"}]})
    platform.catalogs["kaufland"] = doc
    sync(tmp_path / "data", store.all(), platform_client, now=later)
    store.save(_receipt("r2", [_item("Bananen Bio", "1.35")], day=28))

    state = _products(tmp_path).snapshot()
    [line] = resolve_receipt(store.load("r2"), state)
    assert line.product_key == sent["product"]["local_id"]
    assert client.get("/api/mappings/pending").json()["conflicts"] == []
    assert _queued(tmp_path) == []
