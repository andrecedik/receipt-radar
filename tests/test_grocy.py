"""Tests for Grocy push orchestration (see CONTEXT.md's Grocy Push
Readiness and Grocy Push Attempt terms). Uses a hand-written fake
GrocyClient -- never the real one, never a live Grocy instance."""

from datetime import datetime
from decimal import Decimal

import pytest

from receipt_radar.grocy import (
    create_grocy_product,
    push_newly_ready,
    push_readiness,
    push_receipt,
)
from receipt_radar.grocy_store import GrocyProductDefaults, GrocyStore
from receipt_radar.models import LineItem, Receipt, Store
from receipt_radar.product_resolution import resolve_receipt
from receipt_radar.products import ProductStore


class _FakeGrocyClient:
    """Records every add_stock call; can be told to fail on specific
    product ids to simulate a partial-failure push."""

    def __init__(self, fail_product_ids: set[int] | None = None):
        self.added: list[tuple[int, Decimal, Decimal, str]] = []
        self.created: list[dict] = []
        self._fail_product_ids = fail_product_ids or set()
        self._next_created_id = 100

    def add_stock(self, product_id, amount, price, purchased_date):
        if product_id in self._fail_product_ids:
            raise RuntimeError(f"Grocy rejected product {product_id}")
        self.added.append((product_id, amount, price, purchased_date))

    def create_product(self, name, location_id, qu_id_purchase, qu_id_stock):
        self.created.append({
            "name": name, "location_id": location_id,
            "qu_id_purchase": qu_id_purchase, "qu_id_stock": qu_id_stock,
        })
        self._next_created_id += 1
        return self._next_created_id


def _line(name, total_price="2.00", quantity="1") -> LineItem:
    return LineItem(
        name=name, quantity=Decimal(quantity), unit_price=Decimal(total_price) / Decimal(quantity),
        total_price=Decimal(total_price), tax_class="A",
    )


def _receipt(rid, line_items) -> Receipt:
    total = sum((li.total_price for li in line_items), Decimal(0))
    return Receipt(
        receipt_id=rid, purchased_at=datetime(2026, 8, 27, 10, 0, 0),
        store=Store(name="Kaufland"), line_items=line_items, total=total,
    )


def _map(ps: ProductStore, name: str, *, grocy_id: int | None = None, not_in_grocy=False):
    product = ps.create_product(name, origin="user", grocy_product_id=grocy_id, not_in_grocy=not_in_grocy)
    ps.decide_mapping("Kaufland", name, product_ids=[product.id], decided_by="user")
    return product


def _ready(receipt, ps):
    state = ps.snapshot()
    return push_readiness(resolve_receipt(receipt, state), state)


def test_a_fully_decided_receipt_is_ready_and_pushes_only_linked_lines(tmp_path):
    ps, gs = ProductStore(tmp_path), GrocyStore(data_dir=tmp_path)
    _map(ps, "Milch", grocy_id=1)
    _map(ps, "Tragetasche", not_in_grocy=True)
    receipt = _receipt("r1", [_line("Milch"), _line("Tragetasche", "0.30"), _line("Pfandartikel", "0.25")])
    client = _FakeGrocyClient()

    assert _ready(receipt, ps) is True
    ok = push_receipt(receipt, ps.snapshot(), gs, client)

    assert ok is True
    assert client.added == [(1, Decimal("1"), Decimal("2.00"), "2026-08-27")]
    state = gs.get_push_state("r1")
    assert state[0].status == "pushed"
    assert state[1].status == "unlinked"
    assert 2 not in state


def test_the_receipts_quantity_is_pushed_as_the_amount(tmp_path):
    ps, gs = ProductStore(tmp_path), GrocyStore(data_dir=tmp_path)
    _map(ps, "Milch", grocy_id=1)
    client = _FakeGrocyClient()

    push_receipt(_receipt("r1", [_line("Milch", total_price="3.00", quantity="2")]), ps.snapshot(), gs, client)

    # amount is the raw receipt quantity (2); price is per-unit (3.00 / 2 =
    # 1.50) -- these must never be swapped (see CONTEXT.md: no unit
    # conversion, quantity pushed as-is).
    assert client.added == [(1, Decimal("2"), Decimal("1.50"), "2026-08-27")]


def test_a_pack_of_several_pieces_pushes_the_pieces(tmp_path):
    ps, gs = ProductStore(tmp_path), GrocyStore(data_dir=tmp_path)
    crate = ps.create_product(
        "Coca-Cola (Kiste)", origin="user", pack_count=20, pack_size_value=Decimal("1"), pack_size_unit="l",
        grocy_product_id=1,
    )
    ps.decide_mapping("Kaufland", "Coca-Cola", product_ids=[crate.id], decided_by="user")
    client = _FakeGrocyClient()

    push_receipt(_receipt("r1", [_line("Coca-Cola", total_price="21.98", quantity="2")]), ps.snapshot(), gs, client)

    # two crates of 20 are 40 bottles at 21.98 / 40 each
    assert client.added == [(1, Decimal("40"), Decimal("0.5495"), "2026-08-27")]


def test_a_receipt_with_an_undecided_name_is_not_ready_and_pushes_nothing(tmp_path):
    ps, gs = ProductStore(tmp_path), GrocyStore(data_dir=tmp_path)
    _map(ps, "Milch", grocy_id=1)
    receipt = _receipt("r1", [_line("Milch"), _line("Käse")])
    client = _FakeGrocyClient()

    assert _ready(receipt, ps) is False
    assert push_newly_ready([receipt], ps.snapshot(), gs, client, names={("Kaufland", "Milch")}) == []
    assert client.added == []


def test_a_product_without_a_grocy_decision_holds_the_receipt_back(tmp_path):
    ps, gs = ProductStore(tmp_path), GrocyStore(data_dir=tmp_path)
    bag = _map(ps, "Tragetasche")
    receipt = _receipt("r1", [_line("Tragetasche", "0.30")])
    assert _ready(receipt, ps) is False

    ps.mark_not_in_grocy(bag.id)
    pushed = push_newly_ready([receipt], ps.snapshot(), gs, _FakeGrocyClient(), product_ids={bag.id})

    assert pushed == ["r1"]
    assert gs.get_push_state("r1")[0].status == "unlinked"


def test_an_assigned_ambiguous_line_pushes_to_the_assigned_products_grocy_product(tmp_path):
    ps, gs = ProductStore(tmp_path), GrocyStore(data_dir=tmp_path)
    bar = ps.create_product("Milka 100 g", origin="user", grocy_product_id=10)
    maxx = ps.create_product("Milka Maxx", origin="user", grocy_product_id=11)
    ps.decide_mapping("Kaufland", "Milka Haselnuss", product_ids=[bar.id, maxx.id], decided_by="user")
    receipt = _receipt("r1", [_line("Milka Haselnuss", "1.99")])
    client = _FakeGrocyClient()
    assert _ready(receipt, ps) is False

    ps.assign_line("r1", 0, name="Milka Haselnuss", product_id=maxx.id)
    pushed = push_newly_ready([receipt], ps.snapshot(), gs, client, receipt_ids={"r1"})

    assert pushed == ["r1"]
    assert [a[0] for a in client.added] == [11]


def test_two_products_on_one_grocy_product_push_two_entries_to_it(tmp_path):
    ps, gs = ProductStore(tmp_path), GrocyStore(data_dir=tmp_path)
    _map(ps, "Toffifee 125g", grocy_id=7)
    _map(ps, "Toffifee 400g", grocy_id=7)
    client = _FakeGrocyClient()

    push_receipt(_receipt("r1", [_line("Toffifee 125g", "1.49"), _line("Toffifee 400g", "4.79")]),
                 ps.snapshot(), gs, client)

    assert [a[0] for a in client.added] == [7, 7]


def test_a_link_added_after_the_push_never_pushes_the_old_line(tmp_path):
    ps, gs = ProductStore(tmp_path), GrocyStore(data_dir=tmp_path)
    _map(ps, "Milch", grocy_id=1)
    bag = _map(ps, "Tragetasche", not_in_grocy=True)
    receipt = _receipt("r1", [_line("Milch"), _line("Tragetasche", "0.30")])
    push_receipt(receipt, ps.snapshot(), gs, _FakeGrocyClient())

    ps.link_grocy(bag.id, 9)
    later = _FakeGrocyClient()
    push_newly_ready([receipt], ps.snapshot(), gs, later, product_ids={bag.id})

    assert later.added == []
    assert gs.get_push_state("r1")[1].status == "unlinked"


def test_deciding_a_name_with_its_grocy_link_pushes_to_that_link(tmp_path):
    ps, gs = ProductStore(tmp_path), GrocyStore(data_dir=tmp_path)
    receipt = _receipt("r1", [_line("Neues Produkt")])
    client = _FakeGrocyClient()

    _map(ps, "Neues Produkt", grocy_id=42)  # decision and link saved before the push
    pushed = push_newly_ready([receipt], ps.snapshot(), gs, client, names={("Kaufland", "Neues Produkt")})

    assert pushed == ["r1"]
    assert [a[0] for a in client.added] == [42]
    assert gs.get_push_state("r1")[0].status == "pushed"


def test_only_receipts_touched_by_the_decision_are_pushed(tmp_path):
    ps, gs = ProductStore(tmp_path), GrocyStore(data_dir=tmp_path)
    _map(ps, "Brot", grocy_id=2)
    milk = _map(ps, "Milch", grocy_id=1)
    r1 = _receipt("r1", [_line("Milch"), _line("Brot")])
    r2 = _receipt("r2", [_line("Brot")])

    pushed = push_newly_ready([r1, r2], ps.snapshot(), gs, _FakeGrocyClient(), product_ids={milk.id})

    assert pushed == ["r1"]


def test_a_retry_only_reattempts_failed_lines(tmp_path):
    ps, gs = ProductStore(tmp_path), GrocyStore(data_dir=tmp_path)
    _map(ps, "Milch", grocy_id=1)
    _map(ps, "Brot", grocy_id=2)
    receipt = _receipt("r1", [_line("Milch"), _line("Brot")])

    first = push_receipt(receipt, ps.snapshot(), gs, _FakeGrocyClient(fail_product_ids={2}))
    assert first is False
    assert gs.get_push_state("r1")[1].status == "failed"

    retry_client = _FakeGrocyClient()
    second = push_receipt(receipt, ps.snapshot(), gs, retry_client)

    assert second is True
    assert retry_client.added == [(2, Decimal("1"), Decimal("2.00"), "2026-08-27")]


def test_creating_a_grocy_product_uses_the_defaults(tmp_path):
    gs = GrocyStore(data_dir=tmp_path)
    gs.set_defaults(GrocyProductDefaults(location_id=1, quantity_unit_id=3))
    client = _FakeGrocyClient()

    grocy_id = create_grocy_product("Neues Produkt", gs, client)

    assert grocy_id == 101
    assert client.created == [{
        "name": "Neues Produkt", "location_id": 1, "qu_id_purchase": 3, "qu_id_stock": 3,
    }]


def test_creating_a_grocy_product_without_defaults_fails(tmp_path):
    with pytest.raises(ValueError, match="Grocy Product Defaults are not configured yet."):
        create_grocy_product("Neues Produkt", GrocyStore(data_dir=tmp_path), _FakeGrocyClient())
