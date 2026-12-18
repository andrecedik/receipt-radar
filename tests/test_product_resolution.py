"""Tests for the line resolver (see CONTEXT.md's Product, Product Mapping,
Non-Product Line and Price Band terms). Operates on Receipt objects and a
ProductStore in tmp_path -- never on real receipts."""

from datetime import datetime
from decimal import Decimal

from receipt_radar.models import LineItem, Receipt, Store
from receipt_radar.product_resolution import implicit_key, resolve_receipt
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
