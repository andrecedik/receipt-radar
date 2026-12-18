"""Tests for local Grocy integration state (see CONTEXT.md's Grocy Push
Attempt and Grocy Product Defaults terms).
Pure filesystem persistence -- no network, no real Grocy instance."""

from datetime import datetime

from receipt_radar.grocy_store import GrocyProductDefaults, GrocyStore, LineItemPushState


def test_push_state_roundtrip(tmp_path):
    gs = GrocyStore(data_dir=tmp_path)
    gs.set_push_state("r1", 0, LineItemPushState(status="pushed", pushed_at=datetime(2026, 8, 27)))
    gs.set_push_state("r1", 1, LineItemPushState(status="failed", error="connection refused"))

    state = gs.get_push_state("r1")

    assert state[0].status == "pushed"
    assert state[1].status == "failed"
    assert state[1].error == "connection refused"


def test_push_state_is_per_receipt(tmp_path):
    gs = GrocyStore(data_dir=tmp_path)
    gs.set_push_state("r1", 0, LineItemPushState(status="pushed"))

    assert gs.get_push_state("r2") == {}


def test_defaults_roundtrip(tmp_path):
    gs = GrocyStore(data_dir=tmp_path)
    assert gs.get_defaults() is None

    gs.set_defaults(GrocyProductDefaults(location_id=3, quantity_unit_id=7))

    assert gs.get_defaults() == GrocyProductDefaults(location_id=3, quantity_unit_id=7)
