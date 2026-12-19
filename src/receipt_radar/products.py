"""Local, offline state for Products and Product Mapping (see CONTEXT.md's
Product, Product Mapping, Non-Product Line and Price Band terms).

One JSON file per concern under ``<data_dir>/products/``, in the same style
as grocy_store.py: small enough to read whole, and readable and diffable
like the rest of the data dir. Nothing here talks to the network or to
Grocy -- a Product's Grocy link is only an id we remember.

What a receipt line *is* gets decided in product_resolution.py, which
reads a :class:`ProductState` snapshot of this store and of the downloaded
Product Catalogs (catalog.py).
"""

from __future__ import annotations

import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, model_validator

from .catalog import Catalog, CatalogMapping, CatalogStore, origin_hash
from .json_files import read_json, write_json
from .pack_size import PackCount, PackUnit, PieceSize, check_pack_size, upgrade_legacy_pack
from .store import default_data_dir

DecidedBy = Literal["user", "migration"]


class Product(BaseModel):
    """One variety in one pack size (see pack_size.py). Its Grocy link has
    three states: undecided (neither field set), linked
    (``grocy_product_id``) or explicitly kept out of Grocy
    (``not_in_grocy``). A Product from the Product Catalog carries this
    installation's own Grocy link."""

    id: str
    name: str
    pack_count: PackCount = 1
    pack_size_value: PieceSize | None = None  # size of one piece
    pack_size_unit: PackUnit | None = None
    ean: str | None = None
    grocy_product_id: int | None = None
    not_in_grocy: bool = False
    origin: DecidedBy | Literal["catalog"]

    @model_validator(mode="before")
    @classmethod
    def _legacy_pack(cls, data):
        return upgrade_legacy_pack(data)

    @model_validator(mode="after")
    def _pack_size(self) -> "Product":
        check_pack_size(self.pack_size_value, self.pack_size_unit)
        return self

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
    catalogs: dict[str, Catalog] = field(default_factory=dict)  # by retailer
    # Catalog Products as this installation sees them, with its Grocy links;
    # those that are one of its own local Products are left out.
    catalog_products: dict[str, Product] = field(default_factory=dict)
    aliases: dict[str, str] = field(default_factory=dict)  # catalog id -> local id
    catalog_mappings: dict[NameKey, CatalogMapping] = field(default_factory=dict)
    # Catalog conflicts the user answered "keep mine", by catalog mapping version.
    kept_conflicts: frozenset[tuple[str, str, int]] = frozenset()

    def product(self, product_id: str) -> Product | None:
        return self.products.get(product_id) or self.catalog_products.get(product_id)

    def catalog_mapping(self, retailer: str, name: str) -> CatalogMapping | None:
        return self.catalog_mappings.get((retailer, name))

    def canonical_id(self, product_id: str) -> str:
        """A catalog Product that came from one of this installation's own
        Products is that local Product."""
        return self.aliases.get(product_id, product_id)


def _aliases(catalogs: dict[str, Catalog], local_ids) -> dict[str, str]:
    by_hash = {origin_hash(pid): pid for pid in local_ids}
    listed = Counter(h for c in catalogs.values() for p in c.products for h in set(p.origins))
    aliases = {}
    for catalog in catalogs.values():
        for product in catalog.products:
            for h in product.origins:
                if listed[h] == 1 and h in by_hash:
                    aliases[product.id] = by_hash[h]
                    break
    return aliases


class ProductStore:
    def __init__(self, data_dir: Path | None = None) -> None:
        self.data_dir = data_dir or default_data_dir()
        self.products_dir = self.data_dir / "products"
        self.products_dir.mkdir(parents=True, exist_ok=True)
        self._products_path = self.products_dir / "products.json"
        self._mappings_path = self.products_dir / "mappings.json"
        self._assignments_path = self.products_dir / "assignments.json"
        self._split_reviews_path = self.products_dir / "split_reviews.json"
        self._catalog_links_path = self.products_dir / "catalog_links.json"
        self._kept_conflicts_path = self.products_dir / "kept_conflicts.json"
        self._meta_path = self.products_dir / "meta.json"


    def schema_version(self) -> int:
        return read_json(self._meta_path, {}).get("schema_version", 0)

    def set_schema_version(self, version: int) -> None:
        write_json(self._meta_path, {"schema_version": version})

    def clear(self) -> None:
        """Removes every Product and Product Mapping."""
        self._products_path.unlink(missing_ok=True)
        self._mappings_path.unlink(missing_ok=True)


    def all_products(self) -> dict[str, Product]:
        raw = read_json(self._products_path, [])
        return {p["id"]: Product.model_validate(p) for p in raw}

    def get_product(self, product_id: str) -> Product | None:
        return self.all_products().get(product_id)

    def all_mappings(self) -> dict[NameKey, Mapping]:
        raw = read_json(self._mappings_path, [])
        return {(m["retailer"], m["name"]): Mapping.model_validate(m) for m in raw}

    def all_assignments(self) -> dict[LineKey, LineAssignment]:
        raw = read_json(self._assignments_path, [])
        return {(a["receipt_id"], a["index"]): LineAssignment.model_validate(a) for a in raw}

    def all_split_reviews(self) -> dict[NameKey, SplitReview]:
        raw = read_json(self._split_reviews_path, [])
        return {(s["retailer"], s["name"]): SplitReview.model_validate(s) for s in raw}

    def _catalog_links(self) -> dict[str, dict]:
        return {link["product_id"]: link for link in read_json(self._catalog_links_path, [])}

    def snapshot(self) -> ProductState:
        products = self.all_products()
        catalogs = CatalogStore(self.data_dir).load_all()
        aliases = _aliases(catalogs, products)
        links = self._catalog_links()
        catalog_products = {}
        for catalog in catalogs.values():
            for cp in catalog.products:
                if cp.id in aliases:
                    continue
                link = links.get(cp.id, {})
                catalog_products[cp.id] = Product(
                    id=cp.id, name=cp.name, pack_count=cp.pack_count, pack_size_value=cp.pack_size_value,
                    pack_size_unit=cp.pack_size_unit, ean=cp.ean, origin="catalog",
                    grocy_product_id=link.get("grocy_product_id"),
                    not_in_grocy=link.get("not_in_grocy", False),
                )
        return ProductState(
            products=products,
            mappings=self.all_mappings(),
            assignments=self.all_assignments(),
            split_reviews=self.all_split_reviews(),
            catalogs=catalogs,
            catalog_products=catalog_products,
            aliases=aliases,
            catalog_mappings={
                (retailer, m.name): m for retailer, catalog in catalogs.items() for m in catalog.mappings
            },
            kept_conflicts=frozenset(
                (k["retailer"], k["name"], k["version"]) for k in read_json(self._kept_conflicts_path, [])
            ),
        )


    def _save_products(self, products: dict[str, Product]) -> None:
        write_json(self._products_path, [p.model_dump(mode="json") for p in products.values()])

    def _save_mappings(self, mappings: dict[NameKey, Mapping]) -> None:
        write_json(self._mappings_path, [m.model_dump(mode="json") for m in mappings.values()])

    def create_product(
        self,
        name: str,
        *,
        origin: DecidedBy,
        pack_count: int = 1,
        pack_size_value: Decimal | None = None,
        pack_size_unit: str | None = None,
        ean: str | None = None,
        grocy_product_id: int | None = None,
        not_in_grocy: bool = False,
    ) -> Product:
        product = Product(
            id=f"local-{uuid.uuid4()}", name=name, pack_count=pack_count, pack_size_value=pack_size_value,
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

    def _set_grocy_link(self, product_id: str, grocy_product_id: int | None, not_in_grocy: bool) -> None:
        if product_id in self.all_products():
            self.update_product(product_id, grocy_product_id=grocy_product_id, not_in_grocy=not_in_grocy)
            return
        links = self._catalog_links()
        links[product_id] = {
            "product_id": product_id, "grocy_product_id": grocy_product_id, "not_in_grocy": not_in_grocy,
        }
        write_json(self._catalog_links_path, list(links.values()))

    def link_grocy(self, product_id: str, grocy_product_id: int) -> None:
        self._set_grocy_link(product_id, grocy_product_id, False)

    def mark_not_in_grocy(self, product_id: str) -> None:
        self._set_grocy_link(product_id, None, True)

    def clear_grocy_link(self, product_id: str) -> None:
        self._set_grocy_link(product_id, None, False)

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

    def remove_mapping(self, retailer: str, name: str) -> None:
        """Forgets the decision on a name, so the catalog decides it."""
        mappings = self.all_mappings()
        mappings.pop((retailer, name), None)
        self._save_mappings(mappings)
        reviews = self.all_split_reviews()
        if reviews.pop((retailer, name), None) is not None:
            write_json(self._split_reviews_path, [r.model_dump(mode="json") for r in reviews.values()])

    def keep_mine(self, retailer: str, name: str, version: int) -> None:
        """Records that the user keeps their decision against this version of
        the catalog's mapping. A later version is a new conflict."""
        kept = [k for k in read_json(self._kept_conflicts_path, []) if (k["retailer"], k["name"]) != (retailer, name)]
        kept.append({"retailer": retailer, "name": name, "version": version})
        write_json(self._kept_conflicts_path, kept)

    def assign_line(self, receipt_id: str, index: int, *, name: str, product_id: str) -> LineAssignment:
        assignment = LineAssignment(
            receipt_id=receipt_id, index=index, name=name, product_id=product_id,
            assigned_at=datetime.now(),
        )
        assignments = self.all_assignments()
        assignments[(receipt_id, index)] = assignment
        write_json(self._assignments_path, [a.model_dump(mode="json") for a in assignments.values()])
        return assignment

    def _save_split_review(self, review: SplitReview) -> None:
        reviews = self.all_split_reviews()
        reviews[(review.retailer, review.name)] = review
        write_json(self._split_reviews_path, [r.model_dump(mode="json") for r in reviews.values()])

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
