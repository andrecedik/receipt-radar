"""Local, offline state for Products and Product Mapping (see CONTEXT.md's
Product, Product Mapping, Non-Product Line and Price Band terms).

One JSON file per concern under ``<data_dir>/products/``, in the same style
as grocy_store.py: small enough to read whole, and readable and diffable
like the rest of the data dir. Nothing here talks to the network or to
Grocy -- a Product's Grocy link is only an id we remember.

What a receipt line *is* gets decided in product_resolution.py, which
reads a :class:`ProductState` snapshot of this store.
"""

from __future__ import annotations

import json
import os
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from .store import default_data_dir

DecidedBy = Literal["user", "migration"]


class Product(BaseModel):
    """One variety in one pack size. Its Grocy link has three states:
    undecided (neither field set), linked (``grocy_product_id``) or
    explicitly kept out of Grocy (``not_in_grocy``)."""

    id: str
    name: str
    pack_size_value: Decimal | None = None
    pack_size_unit: str | None = None  # "g", "kg", "ml", "l" or "Stück"
    ean: str | None = None
    grocy_product_id: int | None = None
    not_in_grocy: bool = False
    origin: DecidedBy

    @property
    def grocy_link_decided(self) -> bool:
        return self.grocy_product_id is not None or self.not_in_grocy


class Mapping(BaseModel):
    """A Product Mapping: a retailer's raw receipt name points to one or
    more Products, or marks a Non-Product Line. With several Products the
    order is cheapest first, matching the split's price boundaries."""

    retailer: str
    name: str
    product_ids: list[str] = []
    non_product: bool = False
    decided_by: DecidedBy
    decided_at: datetime


class LineAssignment(BaseModel):
    """The user's answer for one line whose price fit no single Product.
    ``name`` is the line's receipt name at the time, so the answer is
    ignored if a re-parse later puts another line at that index."""

    receipt_id: str
    index: int
    name: str
    product_id: str
    assigned_at: datetime


class SplitReview(BaseModel):
    """The outcome of reviewing a name whose prices span a wide range:
    split into several Products at price boundaries, or confirmed as one."""

    retailer: str
    name: str
    status: Literal["split", "confirmed"]
    boundaries: list[Decimal] = []
    reviewed_at: datetime


NameKey = tuple[str, str]  # (retailer, receipt name)
LineKey = tuple[str, int]  # (receipt id, line index)


@dataclass(frozen=True)
class ProductState:
    """A read-only snapshot of the store, so one request resolves every
    receipt against the same data without re-reading files per line."""

    products: dict[str, Product] = field(default_factory=dict)
    mappings: dict[NameKey, Mapping] = field(default_factory=dict)
    assignments: dict[LineKey, LineAssignment] = field(default_factory=dict)
    split_reviews: dict[NameKey, SplitReview] = field(default_factory=dict)


def _write_json(path: Path, data) -> None:
    # Write to a sibling file and rename, so a crash never leaves half a
    # JSON file behind for the next start to choke on.
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _read_json(path: Path, default):
    if not path.exists():
        return default
    return json.loads(path.read_text("utf-8"))


class ProductStore:
    def __init__(self, data_dir: Path | None = None) -> None:
        self.data_dir = data_dir or default_data_dir()
        self.products_dir = self.data_dir / "products"
        self.products_dir.mkdir(parents=True, exist_ok=True)
        self._products_path = self.products_dir / "products.json"
        self._mappings_path = self.products_dir / "mappings.json"
        self._assignments_path = self.products_dir / "assignments.json"
        self._split_reviews_path = self.products_dir / "split_reviews.json"
        self._meta_path = self.products_dir / "meta.json"

    # -- schema ---------------------------------------------------------------

    def schema_version(self) -> int:
        return _read_json(self._meta_path, {}).get("schema_version", 0)

    def set_schema_version(self, version: int) -> None:
        _write_json(self._meta_path, {"schema_version": version})

    # -- reads ------------------------------------------------------------------

    def all_products(self) -> dict[str, Product]:
        raw = _read_json(self._products_path, [])
        return {p["id"]: Product.model_validate(p) for p in raw}

    def get_product(self, product_id: str) -> Product | None:
        return self.all_products().get(product_id)

    def all_mappings(self) -> dict[NameKey, Mapping]:
        raw = _read_json(self._mappings_path, [])
        return {(m["retailer"], m["name"]): Mapping.model_validate(m) for m in raw}

    def all_assignments(self) -> dict[LineKey, LineAssignment]:
        raw = _read_json(self._assignments_path, [])
        return {(a["receipt_id"], a["index"]): LineAssignment.model_validate(a) for a in raw}

    def all_split_reviews(self) -> dict[NameKey, SplitReview]:
        raw = _read_json(self._split_reviews_path, [])
        return {(s["retailer"], s["name"]): SplitReview.model_validate(s) for s in raw}

    def snapshot(self) -> ProductState:
        return ProductState(
            products=self.all_products(),
            mappings=self.all_mappings(),
            assignments=self.all_assignments(),
            split_reviews=self.all_split_reviews(),
        )

    # -- writes -----------------------------------------------------------------

    def _save_products(self, products: dict[str, Product]) -> None:
        _write_json(self._products_path, [p.model_dump(mode="json") for p in products.values()])

    def _save_mappings(self, mappings: dict[NameKey, Mapping]) -> None:
        _write_json(self._mappings_path, [m.model_dump(mode="json") for m in mappings.values()])

    def create_product(
        self,
        name: str,
        *,
        origin: DecidedBy,
        pack_size_value: Decimal | None = None,
        pack_size_unit: str | None = None,
        ean: str | None = None,
        grocy_product_id: int | None = None,
        not_in_grocy: bool = False,
    ) -> Product:
        product = Product(
            id=f"local-{uuid.uuid4()}", name=name, pack_size_value=pack_size_value,
            pack_size_unit=pack_size_unit, ean=ean, grocy_product_id=grocy_product_id,
            not_in_grocy=not_in_grocy, origin=origin,
        )
        products = self.all_products()
        products[product.id] = product
        self._save_products(products)
        return product

    def update_product(self, product_id: str, **fields) -> Product:
        products = self.all_products()
        updated = products[product_id].model_copy(update=fields)
        products[product_id] = Product.model_validate(updated.model_dump())
        self._save_products(products)
        return products[product_id]

    def link_grocy(self, product_id: str, grocy_product_id: int) -> Product:
        return self.update_product(product_id, grocy_product_id=grocy_product_id, not_in_grocy=False)

    def mark_not_in_grocy(self, product_id: str) -> Product:
        return self.update_product(product_id, grocy_product_id=None, not_in_grocy=True)

    def clear_grocy_link(self, product_id: str) -> Product:
        return self.update_product(product_id, grocy_product_id=None, not_in_grocy=False)

    def decide_mapping(
        self,
        retailer: str,
        name: str,
        *,
        decided_by: DecidedBy,
        product_ids: list[str] | None = None,
        non_product: bool = False,
    ) -> Mapping:
        mapping = Mapping(
            retailer=retailer, name=name, product_ids=product_ids or [],
            non_product=non_product, decided_by=decided_by, decided_at=datetime.now(),
        )
        mappings = self.all_mappings()
        mappings[(retailer, name)] = mapping
        self._save_mappings(mappings)
        return mapping

    def assign_line(self, receipt_id: str, index: int, *, name: str, product_id: str) -> LineAssignment:
        assignment = LineAssignment(
            receipt_id=receipt_id, index=index, name=name, product_id=product_id,
            assigned_at=datetime.now(),
        )
        assignments = self.all_assignments()
        assignments[(receipt_id, index)] = assignment
        _write_json(self._assignments_path, [a.model_dump(mode="json") for a in assignments.values()])
        return assignment

    def _save_split_review(self, review: SplitReview) -> None:
        reviews = self.all_split_reviews()
        reviews[(review.retailer, review.name)] = review
        _write_json(self._split_reviews_path, [r.model_dump(mode="json") for r in reviews.values()])

    def split_name(
        self, retailer: str, name: str, *, product_ids: list[str], boundaries: list[Decimal]
    ) -> None:
        """Maps ``name`` to several Products, cheapest first, with one price
        boundary between each pair of neighbors."""
        if len(boundaries) != len(product_ids) - 1:
            raise ValueError("A split needs exactly one boundary between each pair of Products.")
        if any(a >= b for a, b in zip(boundaries, boundaries[1:])):
            raise ValueError("Split boundaries must be in ascending order.")
        self.decide_mapping(retailer, name, product_ids=product_ids, decided_by="user")
        self._save_split_review(SplitReview(
            retailer=retailer, name=name, status="split", boundaries=boundaries,
            reviewed_at=datetime.now(),
        ))

    def confirm_single(self, retailer: str, name: str) -> None:
        """Records that a name flagged for its price range is one Product."""
        self._save_split_review(SplitReview(
            retailer=retailer, name=name, status="confirmed", reviewed_at=datetime.now(),
        ))
