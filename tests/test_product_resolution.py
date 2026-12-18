"""Tests for the line resolver (see CONTEXT.md's Product, Product Mapping,
Non-Product Line and Price Band terms). Operates on Receipt objects and a
ProductStore in tmp_path -- never on real receipts."""

import hashlib
import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from receipt_radar.catalog import CatalogStore
from receipt_radar.grocy import push_readiness
from receipt_radar.models import LineItem, Receipt, Store
from receipt_radar.product_resolution import catalog_conflicts, implicit_key, resolve_receipt
from receipt_radar.products import ProductStore


def _item(name, total_price="1.00", quantity="1", tax_class="A") -> LineItem:
    return LineItem(
        name=name, quantity=Decimal(quantity),
        unit_price=Decimal(total_price) / Decimal(quantity),
        total_price=Decimal(total_price), tax_class=tax_class,
    )


def _discount(name="K Card Rabatt", amount="-0.20") -> LineItem:
    return LineItem(name=name, total_price=Decimal(amount))


def _receipt(line_items, retailer="Kaufland", rid="r1") -> Receipt:
    return Receipt(
        receipt_id=rid, purchased_at=datetime(2026, 12, 1, 10, 0), store=Store(name=retailer),
        line_items=line_items, total=sum((li.total_price for li in line_items), Decimal(0)),
    )


def _milka_split(ps: ProductStore):
    bar = ps.create_product("Milka Haselnuss 100 g", origin="user")
    maxx = ps.create_product("Milka Maxx Haselnuss", origin="user")
    ps.split_name("Kaufland", "Milka Haselnuss", product_ids=[bar.id, maxx.id], boundaries=[Decimal("1.50")])
    return bar, maxx


def test_an_unmapped_name_is_an_implicit_product(tmp_path):
    [line] = resolve_receipt(_receipt([_item("Bio Bananen")]), ProductStore(tmp_path).snapshot())

    assert line.status == "implicit"
    assert line.source == "implicit"
    assert line.product_key == implicit_key("Kaufland", "Bio Bananen")


def test_a_discount_line_is_a_non_product_line_even_when_its_name_is_mapped(tmp_path):
    ps = ProductStore(tmp_path)
    p = ps.create_product("Something", origin="user")
    ps.decide_mapping("Kaufland", "K Card Rabatt", product_ids=[p.id], decided_by="user")

    lines = resolve_receipt(_receipt([_item("Milch"), _discount("K Card Rabatt")]), ps.snapshot())

    assert lines[1].status == "non_product"
    assert lines[1].product_key is None


def test_a_deposit_is_a_non_product_line_from_the_built_in_list(tmp_path):
    [line] = resolve_receipt(_receipt([_item("Pfandartikel", "0.25")]), ProductStore(tmp_path).snapshot())

    assert line.status == "non_product"
    assert line.source == "builtin"


def test_a_name_mapped_to_one_product_resolves_to_it_at_any_price(tmp_path):
    ps = ProductStore(tmp_path)
    p = ps.create_product("Toffifee 125 g", origin="migration")
    ps.decide_mapping("Kaufland", "Toffifee", product_ids=[p.id], decided_by="migration")

    lines = resolve_receipt(_receipt([_item("Toffifee", "0.99"), _item("Toffifee", "4.79")]), ps.snapshot())

    assert [(li.status, li.product_key, li.source) for li in lines] == [
        ("decided", p.id, "migration"), ("decided", p.id, "migration"),
    ]


def test_split_boundaries_pick_the_product_by_price(tmp_path):
    ps = ProductStore(tmp_path)
    bar, maxx = _milka_split(ps)
    receipt = _receipt([
        _item("Milka Haselnuss", "0.79"), _item("Milka Haselnuss", "3.29"),
        _item("Milka Haselnuss", "1.99"), _item("Milka Haselnuss", "1.09"),
    ])

    keys = [li.product_key for li in resolve_receipt(receipt, ps.snapshot())]

    assert keys == [bar.id, maxx.id, maxx.id, bar.id]


def test_several_products_without_boundaries_make_a_line_ambiguous(tmp_path):
    ps = ProductStore(tmp_path)
    bar = ps.create_product("Milka Haselnuss 100 g", origin="user")
    maxx = ps.create_product("Milka Maxx Haselnuss", origin="user")
    ps.decide_mapping("Kaufland", "Milka Haselnuss", product_ids=[bar.id, maxx.id], decided_by="user")

    [line] = resolve_receipt(_receipt([_item("Milka Haselnuss", "1.99")]), ps.snapshot())

    assert line.status == "ambiguous"
    assert line.product_key is None
    assert line.candidates == (bar.id, maxx.id)


def test_a_line_assignment_wins_over_the_boundaries(tmp_path):
    ps = ProductStore(tmp_path)
    bar, maxx = _milka_split(ps)
    ps.assign_line("r1", 0, name="Milka Haselnuss", product_id=maxx.id)

    [line] = resolve_receipt(_receipt([_item("Milka Haselnuss", "0.79")]), ps.snapshot())

    assert (line.status, line.product_key, line.source) == ("decided", maxx.id, "user")


def test_a_line_assignment_for_another_name_is_ignored(tmp_path):
    # a re-parse with `ingest --overwrite` can shift lines, so an answer
    # stored for index 0 must not stick to whatever line is there now
    ps = ProductStore(tmp_path)
    bar, maxx = _milka_split(ps)
    ps.assign_line("r1", 0, name="Toffifee", product_id=maxx.id)

    [line] = resolve_receipt(_receipt([_item("Milka Haselnuss", "0.79")]), ps.snapshot())

    assert line.product_key == bar.id


def test_the_band_is_picked_by_the_price_after_the_items_discount(tmp_path):
    ps = ProductStore(tmp_path)
    bar, maxx = _milka_split(ps)
    # printed 1.79 (Maxx side of 1.50), effective 1.29 after its discount
    receipt = _receipt([_item("Milka Haselnuss", "1.79"), _discount(amount="-0.50")])

    lines = resolve_receipt(receipt, ps.snapshot())

    assert lines[0].product_key == bar.id
    assert lines[0].effective_unit_price == Decimal("1.29")


def test_a_mapping_at_one_retailer_does_not_apply_at_another(tmp_path):
    ps = ProductStore(tmp_path)
    p = ps.create_product("Milch", origin="user")
    ps.decide_mapping("Kaufland", "Milch", product_ids=[p.id], decided_by="user")

    [line] = resolve_receipt(_receipt([_item("Milch")], retailer="REWE"), ps.snapshot())

    assert line.status == "implicit"
    assert line.product_key == implicit_key("REWE", "Milch")


def test_a_user_non_product_decision_resolves_as_a_non_product_line(tmp_path):
    ps = ProductStore(tmp_path)
    ps.decide_mapping("Kaufland", "Tragetasche", non_product=True, decided_by="user")

    [line] = resolve_receipt(_receipt([_item("Tragetasche", "0.30")]), ps.snapshot())

    assert (line.status, line.source) == ("non_product", "user")


# --- The shared Product Catalog -------------------------------------------

_CATALOG_FIXTURE = Path(__file__).parent / "fixtures" / "catalog" / "kaufland-v1.json"


def _catalog() -> dict:
    return json.loads(_CATALOG_FIXTURE.read_text("utf-8"))


def _with_catalog(tmp_path, doc=None) -> ProductStore:
    CatalogStore(tmp_path).save(doc or _catalog())
    return ProductStore(tmp_path)


def _origin(local_id: str) -> str:
    return hashlib.sha256(local_id.encode()).hexdigest()


def test_an_undecided_name_resolves_through_the_catalog_band(tmp_path):
    ps = _with_catalog(tmp_path)
    receipt = _receipt([
        _item("Milka Haselnuss", "0.79"), _item("Milka Haselnuss", "3.29"), _item("Milka Haselnuss", "1.99"),
    ])

    bar, maxx, between = resolve_receipt(receipt, ps.snapshot())

    assert (bar.status, bar.source, bar.product_key) == ("decided", "catalog", "p-milka-haselnuss-100g")
    assert (maxx.status, maxx.product_key) == ("decided", "p-milka-maxx-haselnuss")
    assert between.status == "ambiguous"
    assert between.candidates == ("p-milka-haselnuss-100g", "p-milka-maxx-haselnuss")


def test_a_catalog_non_product_line_resolves_as_one(tmp_path):
    ps = _with_catalog(tmp_path)

    [line] = resolve_receipt(_receipt([_item("Tragetasche", "0.20")]), ps.snapshot())

    assert (line.status, line.source) == ("non_product", "catalog")


def test_no_catalog_conflicts_without_a_catalog(tmp_path):
    ps = ProductStore(tmp_path)
    p = ps.create_product("Toffifee groß", origin="user")
    ps.decide_mapping("Kaufland", "Toffifee", product_ids=[p.id], decided_by="user")

    assert catalog_conflicts(ps.snapshot()) == []


def test_a_user_decision_that_differs_from_the_catalog_wins_and_yields_one_conflict(tmp_path):
    ps = _with_catalog(tmp_path)
    mine = ps.create_product("Toffifee 375 g", origin="user")
    ps.decide_mapping("Kaufland", "Toffifee", product_ids=[mine.id], decided_by="user")
    state = ps.snapshot()

    [line] = resolve_receipt(_receipt([_item("Toffifee", "4.79")]), state)
    conflicts = catalog_conflicts(state)

    assert (line.product_key, line.source) == (mine.id, "user")
    assert [(c.retailer, c.name, c.version, c.mine.product_ids) for c in conflicts] == [
        ("Kaufland", "Toffifee", 1, [mine.id]),
    ]
    assert conflicts[0].catalog.products[0].product_id == "p-toffifee-125g"


def test_a_user_decision_the_catalog_shares_yields_no_conflict(tmp_path):
    ps = _with_catalog(tmp_path)
    ps.decide_mapping("Kaufland", "Pfandartikel", non_product=True, decided_by="user")

    assert catalog_conflicts(ps.snapshot()) == []


def test_a_migrated_mapping_that_differs_from_the_catalog_keeps_its_product_and_grocy_link(tmp_path):
    ps = _with_catalog(tmp_path)
    migrated = ps.create_product("Milka Haselnuss", origin="migration", grocy_product_id=42)
    ps.decide_mapping("Kaufland", "Milka Haselnuss", product_ids=[migrated.id], decided_by="migration")
    state = ps.snapshot()

    [line] = resolve_receipt(_receipt([_item("Milka Haselnuss", "0.79")]), state)

    assert (line.product_key, line.source) == (migrated.id, "migration")
    assert state.product(line.product_key).grocy_product_id == 42
    assert [(c.name, c.mine.decided_by) for c in catalog_conflicts(state)] == [("Milka Haselnuss", "migration")]


def test_a_catalog_product_needs_a_grocy_link_decision_before_the_receipt_is_ready(tmp_path):
    ps = _with_catalog(tmp_path)
    receipt = _receipt([_item("Toffifee", "1.99"), _item("Pfandartikel", "0.25")])

    assert not push_readiness(resolve_receipt(receipt, ps.snapshot()), ps.snapshot())

    ps.link_grocy("p-toffifee-125g", 7)
    state = ps.snapshot()

    assert push_readiness(resolve_receipt(receipt, state), state)
    assert state.product("p-toffifee-125g").grocy_product_id == 7
    assert state.product("p-toffifee-125g").name == "Toffifee 125 g"


def test_a_listed_origin_makes_the_local_product_the_catalog_product(tmp_path):
    ps = ProductStore(tmp_path)
    mine = ps.create_product("Toffifee", origin="migration", grocy_product_id=42)
    ps.decide_mapping("Kaufland", "Toffifee", product_ids=[mine.id], decided_by="migration")
    doc = _catalog()
    doc["products"][2]["origins"] = [_origin(mine.id)]
    doc["mappings"].append({
        "name": "Toffifee 125g", "version": 1, "products": [{"product_id": "p-toffifee-125g", "band": None}],
    })
    ps = _with_catalog(tmp_path, doc)
    state = ps.snapshot()

    [line] = resolve_receipt(_receipt([_item("Toffifee 125g", "1.99")]), state)

    assert line.product_key == mine.id
    assert catalog_conflicts(state) == []


def test_an_origin_listed_on_two_catalog_products_is_ignored(tmp_path):
    ps = ProductStore(tmp_path)
    mine = ps.create_product("Toffifee", origin="user")
    ps.decide_mapping("Kaufland", "Toffifee", product_ids=[mine.id], decided_by="user")
    doc = _catalog()
    doc["products"][1]["origins"] = [_origin(mine.id)]
    doc["products"][2]["origins"] = [_origin(mine.id)]
    ps = _with_catalog(tmp_path, doc)
    state = ps.snapshot()

    [line] = resolve_receipt(_receipt([_item("Milka Haselnuss", "3.00")]), state)

    assert line.product_key == "p-milka-maxx-haselnuss"
    assert [c.name for c in catalog_conflicts(state)] == ["Toffifee"]
