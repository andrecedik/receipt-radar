"""Tests for the local products store (see CONTEXT.md's Product, Product
Mapping, Non-Product Line and Price Band terms). Pure filesystem
persistence -- no network, no Grocy."""

from decimal import Decimal

from receipt_radar.products import ProductStore


def test_a_created_product_round_trips_every_field(tmp_path):
    ps = ProductStore(data_dir=tmp_path)
    created = ps.create_product(
        "Milka Haselnuss 100 g", pack_size_value=Decimal("0.1"), pack_size_unit="kg",
        ean="4025700001023", origin="user",
    )

    reloaded = ProductStore(data_dir=tmp_path).get_product(created.id)

    assert reloaded == created
    assert reloaded.pack_size_value == Decimal("0.1")
    assert reloaded.id.startswith("local-")
    assert reloaded.grocy_link_decided is False


def test_two_products_can_link_to_the_same_grocy_product(tmp_path):
    ps = ProductStore(data_dir=tmp_path)
    bar = ps.create_product("Toffifee 125 g", origin="user")
    box = ps.create_product("Toffifee 400 g", origin="user")

    ps.link_grocy(bar.id, 7)
    ps.link_grocy(box.id, 7)

    products = ProductStore(data_dir=tmp_path).all_products()
    assert products[bar.id].grocy_product_id == 7
    assert products[box.id].grocy_product_id == 7


def test_the_grocy_link_has_three_states(tmp_path):
    ps = ProductStore(data_dir=tmp_path)
    p = ps.create_product("Tragetasche", origin="user")
    assert ps.get_product(p.id).grocy_link_decided is False

    ps.mark_not_in_grocy(p.id)
    marked = ps.get_product(p.id)
    assert marked.not_in_grocy is True
    assert marked.grocy_link_decided is True

    ps.link_grocy(p.id, 3)
    linked = ps.get_product(p.id)
    assert (linked.grocy_product_id, linked.not_in_grocy) == (3, False)

    ps.clear_grocy_link(p.id)
    assert ps.get_product(p.id).grocy_link_decided is False


def test_deciding_the_same_name_twice_keeps_only_the_latest_decision(tmp_path):
    ps = ProductStore(data_dir=tmp_path)
    first = ps.create_product("Milch A", origin="user")
    second = ps.create_product("Milch B", origin="user")

    ps.decide_mapping("Kaufland", "H-MILCH 3,5%", product_ids=[first.id], decided_by="user")
    ps.decide_mapping("Kaufland", "H-MILCH 3,5%", product_ids=[second.id], decided_by="user")

    mappings = ProductStore(data_dir=tmp_path).all_mappings()
    assert len(mappings) == 1
    assert mappings[("Kaufland", "H-MILCH 3,5%")].product_ids == [second.id]


def test_the_same_name_at_two_retailers_is_two_mappings(tmp_path):
    ps = ProductStore(data_dir=tmp_path)
    p = ps.create_product("Milch", origin="user")

    ps.decide_mapping("Kaufland", "Milch", product_ids=[p.id], decided_by="user")
    ps.decide_mapping("REWE", "Milch", non_product=True, decided_by="user")

    mappings = ps.all_mappings()
    assert mappings[("Kaufland", "Milch")].product_ids == [p.id]
    assert mappings[("REWE", "Milch")].non_product is True


def test_a_line_assignment_survives_a_reload(tmp_path):
    ps = ProductStore(data_dir=tmp_path)
    p = ps.create_product("Milka Maxx", origin="user")

    ps.assign_line("kaufland-7930-1", 4, name="Milka Haselnuss", product_id=p.id)

    assignment = ProductStore(data_dir=tmp_path).all_assignments()[("kaufland-7930-1", 4)]
    assert assignment.product_id == p.id
    assert assignment.name == "Milka Haselnuss"


def test_a_split_review_keeps_its_boundaries_in_order(tmp_path):
    ps = ProductStore(data_dir=tmp_path)
    bar = ps.create_product("Milka 100 g", origin="user")
    maxx = ps.create_product("Milka Maxx", origin="user")
    big = ps.create_product("Milka 300 g", origin="user")

    ps.split_name(
        "Kaufland", "Milka Haselnuss", product_ids=[bar.id, maxx.id, big.id],
        boundaries=[Decimal("1.50"), Decimal("4.00")],
    )

    reloaded = ProductStore(data_dir=tmp_path)
    review = reloaded.all_split_reviews()[("Kaufland", "Milka Haselnuss")]
    assert review.status == "split"
    assert review.boundaries == [Decimal("1.50"), Decimal("4.00")]
    assert reloaded.all_mappings()[("Kaufland", "Milka Haselnuss")].product_ids == [bar.id, maxx.id, big.id]


def test_confirming_a_name_as_one_product_records_the_review(tmp_path):
    ps = ProductStore(data_dir=tmp_path)

    ps.confirm_single("Kaufland", "Toffifee")

    review = ps.all_split_reviews()[("Kaufland", "Toffifee")]
    assert review.status == "confirmed"
    assert review.boundaries == []


def test_an_empty_data_dir_is_a_fresh_install(tmp_path):
    ps = ProductStore(data_dir=tmp_path)

    assert ps.all_products() == {}
    assert ps.all_mappings() == {}
    assert ps.all_assignments() == {}
    assert ps.schema_version() == 0


def test_a_crate_keeps_its_count_and_the_size_of_one_bottle(tmp_path):
    ps = ProductStore(data_dir=tmp_path)
    crate = ps.create_product(
        "Coca-Cola (Kiste)", origin="user", pack_count=20, pack_size_value=Decimal("1"), pack_size_unit="l",
    )

    reloaded = ProductStore(data_dir=tmp_path).get_product(crate.id)

    assert (reloaded.pack_count, reloaded.pack_size_value, reloaded.pack_size_unit) == (20, Decimal("1"), "l")


def test_a_piece_count_stored_as_a_unit_becomes_the_pack_count(tmp_path):
    (tmp_path / "products").mkdir()
    (tmp_path / "products" / "products.json").write_text(
        '[{"id": "local-1", "name": "Feuchttücher", "pack_size_value": "80", "pack_size_unit": "Stk",'
        ' "origin": "user"}]',
        encoding="utf-8",
    )

    product = ProductStore(data_dir=tmp_path).get_product("local-1")

    assert (product.pack_count, product.pack_size_value, product.pack_size_unit) == (80, None, None)
