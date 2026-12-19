"""A Product's pack size (see CONTEXT.md's Product term): how many pieces a
pack holds and how big one piece is. A crate is 20 x 1 l, a 4-pack of
Toffifee 4 x 125 g, a bar of chocolate 1 x 100 g and a pack of wet wipes
80 pieces with no size per piece."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Literal

from pydantic import Field

PackUnit = Literal["g", "kg", "ml", "l"]
PACK_UNITS: tuple[str, ...] = ("g", "kg", "ml", "l")
PackCount = Annotated[int, Field(ge=1)]
PieceSize = Annotated[Decimal, Field(gt=0)]

_BASE_UNIT = {"g": ("g", 1), "kg": ("g", 1000), "ml": ("ml", 1), "l": ("ml", 1000)}


def check_pack_size(value: Decimal | None, unit: str | None) -> None:
    if (value is None) != (unit is None):
        raise ValueError("A size per piece needs both a value and a unit.")


def in_base_unit(value: Decimal, unit: str) -> tuple[Decimal, str] | None:
    """A size in g or ml."""
    base = _BASE_UNIT.get(unit.lower())
    return (value * base[1], base[0]) if base else None


def total_size(count: int, value: Decimal | None, unit: str | None) -> tuple[Decimal, str] | None:
    """What the whole pack holds, in g or ml: 20 l for a crate of 20 x 1 l."""
    if value is None or unit is None:
        return None
    size = in_base_unit(value, unit)
    return (size[0] * count, size[1]) if size else None


def describe(count: int, value: Decimal | None, unit: str | None) -> str | None:
    """'20 x 1 l', '100 g' or '80 pieces'; None when nothing is known."""
    size = f"{value.normalize():f} {unit}" if value is not None and unit else None
    if count == 1:
        return size
    return f"{count} × {size}" if size else f"{count} pieces"


def upgrade_legacy_pack(data: Any) -> Any:
    """Reads a pack size stored before pack counts existed. Then the unit was
    free text: a whole number with a unit that isn't a weight or volume
    ("Stück", "Stk") or with no unit was a piece count, and anything else
    that isn't a weight or volume can't be read and is dropped."""
    if not isinstance(data, dict) or "pack_count" in data:
        return data
    value, unit = data.get("pack_size_value"), data.get("pack_size_unit")
    if value is None and unit is None:
        return data
    data = dict(data)
    normalized = (unit or "").strip().lower()
    if value is not None and normalized in PACK_UNITS:
        data["pack_size_unit"] = normalized
        return data
    data["pack_size_value"] = data["pack_size_unit"] = None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return data
    if number >= 1 and number == number.to_integral_value():
        data["pack_count"] = int(number)
    return data
