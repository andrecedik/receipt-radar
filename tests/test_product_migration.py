"""Tests for the one-time move of v1 Grocy mappings into Products, and for
the split check that flags names whose prices suggest several Products
(see CONTEXT.md's Product, Product Mapping and Price Band terms). Every
test writes its own v1 mappings.json into tmp_path."""

import fcntl
import json
import threading
from datetime import datetime
from decimal import Decimal

from receipt_radar.grocy import push_newly_ready
from receipt_radar.grocy_store import GrocyStore, LineItemPushState
from receipt_radar.models import LineItem, Receipt, Store
from receipt_radar.product_migration import ensure_migrated
from receipt_radar.split_check import flagged_names
from receipt_radar.products import ProductStore


def _item(name, total_price="1.00", tax_class="A") -> LineItem:
    return LineItem(
        name=name, quantity=Decimal(1), unit_price=Decimal(total_price),
        total_price=Decimal(total_price), tax_class=tax_class,
    )


def _discount(name="K Card Rabatt", amount="-0.20") -> LineItem:
    return LineItem(name=name, total_price=Decimal(amount))


def _receipt(rid, line_items, day=1, retailer="Kaufland") -> Receipt:
    return Receipt(
        receipt_id=rid, purchased_at=datetime(2026, 11, day, 10, 0), store=Store(name=retailer),
        line_items=line_items, total=sum((li.total_price for li in line_items), Decimal(0)),
    )


class _RecordingClient:
    def __init__(self):
        self.calls = []

    def add_stock(self, **kwargs):
        self.calls.append(kwargs)


def _write_v1(tmp_path, entries: dict[str, dict]) -> None:
    grocy_dir = tmp_path / "grocy"
    grocy_dir.mkdir(parents=True, exist_ok=True)
    raw = {
        name: {"grocy_product_id": e.get("id"), "skipped": e.get("skipped", False),
               "resolved_at": "2026-09-01T10:00:00"}
        for name, e in entries.items()
    }
    (grocy_dir / "mappings.json").write_text(json.dumps(raw), encoding="utf-8")


def test_each_mapped_name_becomes_a_product_with_its_grocy_link(tmp_path):
    _write_v1(tmp_path, {"Milch": {"id": 1}, "Brot": {"id": 2}, "Käse": {"id": 3}})
    receipts = [_receipt("r1", [_item("Milch"), _item("Brot"), _item("Käse")])]

    ensure_migrated(tmp_path, receipts)

    state = ProductStore(tmp_path).snapshot()
    by_name = {p.name: p for p in state.products.values()}
    assert {n: p.grocy_product_id for n, p in by_name.items()} == {"Milch": 1, "Brot": 2, "Käse": 3}
    assert all(p.origin == "migration" for p in by_name.values())
    assert state.mappings[("Kaufland", "Milch")].product_ids == [by_name["Milch"].id]
    assert state.mappings[("Kaufland", "Milch")].decided_by == "migration"
    assert not (tmp_path / "grocy" / "mappings.json").exists()
    assert (tmp_path / "grocy" / "mappings.v1.json").exists()


def test_two_names_on_one_grocy_product_become_two_linked_products(tmp_path):
    _write_v1(tmp_path, {"H-Milch 1,5%": {"id": 5}, "H-Milch 3,5%": {"id": 5}})
    receipts = [_receipt("r1", [_item("H-Milch 1,5%"), _item("H-Milch 3,5%")])]

    ensure_migrated(tmp_path, receipts)

    products = list(ProductStore(tmp_path).all_products().values())
    assert len(products) == 2
    assert {p.grocy_product_id for p in products} == {5}


def test_a_name_seen_at_two_retailers_is_mapped_at_both(tmp_path):
    _write_v1(tmp_path, {"Milch": {"id": 1}})
    receipts = [_receipt("r1", [_item("Milch")]), _receipt("r2", [_item("Milch")], retailer="REWE")]

    ensure_migrated(tmp_path, receipts)

    state = ProductStore(tmp_path).snapshot()
    assert len(state.products) == 1
    assert state.mappings[("Kaufland", "Milch")].product_ids == state.mappings[("REWE", "Milch")].product_ids


def test_skips_become_non_product_lines_or_products_kept_out_of_grocy(tmp_path):
    _write_v1(tmp_path, {"K Card Rabatt": {"skipped": True}, "Tragetasche": {"skipped": True}})
    receipts = [_receipt("r1", [_item("Milch"), _discount("K Card Rabatt"), _item("Tragetasche", "0.30")])]

    ensure_migrated(tmp_path, receipts)

    state = ProductStore(tmp_path).snapshot()
    assert state.mappings[("Kaufland", "K Card Rabatt")].non_product is True
    [bag] = state.products.values()
    assert bag.name == "Tragetasche"
    assert bag.not_in_grocy is True
    assert state.mappings[("Kaufland", "Tragetasche")].product_ids == [bag.id]


def test_a_skipped_line_on_an_already_pushed_receipt_is_recorded_as_unlinked(tmp_path):
    # v1 never recorded skipped lines, so without this entry a later Grocy
    # link for the bag would push a months-old purchase on a retry
    _write_v1(tmp_path, {"Milch": {"id": 1}, "Tragetasche": {"skipped": True}})
    gs = GrocyStore(data_dir=tmp_path)
    gs.set_push_state("r1", 0, LineItemPushState(status="pushed"))
    receipts = [
        _receipt("r1", [_item("Milch"), _item("Tragetasche", "0.30")]),
        _receipt("r2", [_item("Tragetasche", "0.30")]),  # pushed, but v1 recorded nothing
        _receipt("r3", [_item("Tragetasche", "0.30"), _item("Brot")]),  # never ready in v1
    ]

    ensure_migrated(tmp_path, receipts)

    assert gs.get_push_state("r1")[1].status == "unlinked"
    assert gs.get_push_state("r1")[0].status == "pushed"
    assert gs.get_push_state("r2")[0].status == "unlinked"
    assert gs.get_push_state("r3") == {}


def test_linking_a_kept_out_product_later_pushes_no_old_purchase(tmp_path):
    _write_v1(tmp_path, {"Tragetasche": {"skipped": True}})
    receipts = [_receipt("r1", [_item("Tragetasche", "0.30")])]
    ensure_migrated(tmp_path, receipts)
    ps = ProductStore(tmp_path)
    bag = next(iter(ps.all_products().values()))
    ps.link_grocy(bag.id, 99)
    client = _RecordingClient()

    push_newly_ready(receipts, ps.snapshot(), GrocyStore(data_dir=tmp_path), client, product_ids={bag.id})

    assert client.calls == []


def test_running_the_migration_twice_changes_nothing(tmp_path):
    _write_v1(tmp_path, {"Milch": {"id": 1}})
    receipts = [_receipt("r1", [_item("Milch")])]
    ensure_migrated(tmp_path, receipts)
    before = ProductStore(tmp_path).snapshot()

    _write_v1(tmp_path, {"Brot": {"id": 2}})  # a stray v1 file must not be read again
    ensure_migrated(tmp_path, receipts)

    assert ProductStore(tmp_path).snapshot() == before


def test_a_migration_cut_off_halfway_starts_over_on_the_next_start(tmp_path):
    _write_v1(tmp_path, {"Milch": {"id": 1}})
    receipts = [_receipt("r1", [_item("Milch")])]
    ProductStore(tmp_path).create_product("Milch", origin="migration", grocy_product_id=1)

    ensure_migrated(tmp_path, receipts)

    assert [p.name for p in ProductStore(tmp_path).all_products().values()] == ["Milch"]


def test_a_v1_entry_without_a_grocy_id_becomes_a_product_awaiting_a_link(tmp_path):
    grocy_dir = tmp_path / "grocy"
    grocy_dir.mkdir()
    (grocy_dir / "mappings.json").write_text(json.dumps({"Milch": {"skipped": False}}), encoding="utf-8")

    ensure_migrated(tmp_path, [_receipt("r1", [_item("Milch")])])

    (product,) = ProductStore(tmp_path).all_products().values()
    assert not product.grocy_link_decided


def test_a_second_process_waits_for_the_lock_and_finds_the_migration_done(tmp_path):
    _write_v1(tmp_path, {"Milch": {"id": 1}})
    receipts = [_receipt("r1", [_item("Milch")])]
    ProductStore(tmp_path)  # creates products/
    lock = (tmp_path / "products" / "migration.lock").open("w")
    fcntl.flock(lock, fcntl.LOCK_EX)

    waiter = threading.Thread(target=ensure_migrated, args=(tmp_path, receipts))
    waiter.start()
    waiter.join(timeout=0.3)
    assert waiter.is_alive()  # blocked on the lock, has not migrated

    # the lock holder finishes its own migration, then releases the lock
    ProductStore(tmp_path).set_schema_version(1)
    fcntl.flock(lock, fcntl.LOCK_UN)
    lock.close()
    waiter.join(timeout=5)

    assert not waiter.is_alive()
    assert ProductStore(tmp_path).all_products() == {}  # the waiter did not migrate a second time


def test_no_v1_file_gives_an_empty_migrated_store(tmp_path):
    ensure_migrated(tmp_path, [_receipt("r1", [_item("Milch")])])

    ps = ProductStore(tmp_path)
    assert ps.schema_version() == 1
    assert ps.all_products() == {}


def test_the_split_check_flags_a_name_with_a_wide_price_range(tmp_path):
    receipts = [
        _receipt("r1", [_item("Kromb.Nat.Radl.0,0", "0.89")], day=1),
        _receipt("r2", [_item("Kromb.Nat.Radl.0,0", "0.95")], day=2),
        _receipt("r3", [_item("Kromb.Nat.Radl.0,0", "17.99")], day=3),
    ]

    [flagged] = flagged_names(receipts, ProductStore(tmp_path).snapshot())

    assert (flagged.retailer, flagged.name) == ("Kaufland", "Kromb.Nat.Radl.0,0")
    assert sorted(p.price for p in flagged.purchases) == [Decimal("0.89"), Decimal("0.95"), Decimal("17.99")]


def test_the_split_check_needs_three_purchases(tmp_path):
    receipts = [
        _receipt("r1", [_item("Toffifee", "0.89")], day=1),
        _receipt("r2", [_item("Toffifee", "17.99")], day=2),
    ]
    assert flagged_names(receipts, ProductStore(tmp_path).snapshot()) == []

    receipts.append(_receipt("r3", [_item("Toffifee", "0.99")], day=3))
    assert [f.name for f in flagged_names(receipts, ProductStore(tmp_path).snapshot())] == ["Toffifee"]


def test_the_split_check_skips_deposits_and_reviewed_names(tmp_path):
    ps = ProductStore(tmp_path)
    ps.confirm_single("Kaufland", "Toffifee")
    receipts = [
        _receipt(f"r{d}", [_item("Pfandartikel", p), _item("Toffifee", p)], day=d)
        for d, p in [(1, "0.08"), (2, "0.25"), (3, "0.25")]
    ]

    assert flagged_names(receipts, ps.snapshot()) == []
