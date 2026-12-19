"""Tests for a Product's pack size: pieces per pack times the size of one
piece (see CONTEXT.md's Product term)."""

from decimal import Decimal

import pytest

from receipt_radar.pack_size import describe, total_size, upgrade_legacy_pack


@pytest.mark.parametrize(
    "count, value, unit, expected",
    [
        (20, Decimal("1"), "l", "20 × 1 l"),
        (1, Decimal("100"), "g", "100 g"),
        (1, Decimal("0.500"), "l", "0.5 l"),
        (80, None, None, "80 pieces"),
        (1, None, None, None),
    ],
)
def test_a_pack_size_reads_as_count_times_size_per_piece(count, value, unit, expected):
    assert describe(count, value, unit) == expected


def test_the_whole_pack_is_measured_in_g_or_ml():
    assert total_size(20, Decimal("0.5"), "l") == (Decimal("10000"), "ml")
    assert total_size(4, Decimal("125"), "g") == (Decimal("500"), "g")
    assert total_size(80, None, None) is None


@pytest.mark.parametrize(
    "stored, upgraded",
    [
        ({"pack_size_value": "20", "pack_size_unit": "Stück"}, (20, None, None)),
        ({"pack_size_value": "20", "pack_size_unit": "Stk"}, (20, None, None)),
        ({"pack_size_value": "6", "pack_size_unit": None}, (6, None, None)),
        ({"pack_size_value": "100", "pack_size_unit": " G"}, (None, "100", "g")),
        ({"pack_size_value": "0.5", "pack_size_unit": "Flaschen"}, (None, None, None)),
        ({"pack_size_value": None, "pack_size_unit": "g"}, (None, None, None)),
    ],
)
def test_a_pack_size_stored_before_pack_counts_is_read_as_well_as_it_can_be(stored, upgraded):
    data = upgrade_legacy_pack({"id": "local-1", **stored})

    assert (data.get("pack_count"), data["pack_size_value"], data["pack_size_unit"]) == upgraded


def test_a_pack_size_with_a_count_is_read_as_is():
    stored = {"pack_count": 20, "pack_size_value": "1", "pack_size_unit": "l"}

    assert upgrade_legacy_pack(stored) == stored
