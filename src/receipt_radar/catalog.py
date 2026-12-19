"""The shared Product Catalog as an installation receives it, and the
Mapping Submissions it sends back (see CONTEXT.md's Product Catalog and
Mapping Submission terms). docs/catalog-format.md is the specification;
the models here are its client side.

Downloaded catalogs are kept one file per retailer under
``<data_dir>/catalog/``. Nothing here talks to the network.
"""

from __future__ import annotations

import hashlib
import re
from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ValidationError, model_validator

from .json_files import write_json
from .pack_size import PackCount, PackUnit, PieceSize, check_pack_size, upgrade_legacy_pack
from .store import default_data_dir

FORMAT_VERSION = 1


class CatalogFormatError(ValueError):
    """A document this client cannot read: an unknown format version, or
    not the shape docs/catalog-format.md describes."""


class Band(BaseModel):
    min: Decimal
    max: Decimal

    def contains(self, price: Decimal) -> bool:
        return self.min <= price <= self.max


class ProductLine(BaseModel):
    id: str
    name: str


class CatalogProduct(BaseModel):
    id: str
    name: str
    pack_count: PackCount = 1
    pack_size_value: PieceSize | None = None  # size of one piece
    pack_size_unit: PackUnit | None = None
    ean: str | None = None
    product_line_id: str | None = None
    origins: list[str] = []  # SHA-256 of the local Product ids it came from

    @model_validator(mode="after")
    def _pack_size(self) -> "CatalogProduct":
        check_pack_size(self.pack_size_value, self.pack_size_unit)
        return self


class MappedProduct(BaseModel):
    product_id: str
    band: Band | None = None


class CatalogMapping(BaseModel):
    name: str
    version: int
    products: list[MappedProduct] = []
    non_product: bool = False

    @property
    def product_ids(self) -> list[str]:
        return [p.product_id for p in self.products]


class OfferCoverage(BaseModel):
    offer_number: str
    product_ids: list[str]


class Catalog(BaseModel):
    format_version: int
    catalog_version: str
    retailer: str
    product_lines: list[ProductLine] = []
    products: list[CatalogProduct] = []
    mappings: list[CatalogMapping] = []
    offer_coverage: list[OfferCoverage] = []

    @model_validator(mode="after")
    def _references_resolve(self) -> "Catalog":
        product_ids = {p.id for p in self.products}
        line_ids = {line.id for line in self.product_lines}
        named = [pid for m in self.mappings for pid in m.product_ids]
        named += [pid for c in self.offer_coverage for pid in c.product_ids]
        unknown = sorted(set(named) - product_ids)
        unknown += sorted({p.product_line_id for p in self.products if p.product_line_id} - line_ids)
        if unknown:
            raise ValueError(f"The catalog names ids it does not define: {', '.join(unknown)}.")
        return self

    def mapping(self, name: str) -> CatalogMapping | None:
        return next((m for m in self.mappings if m.name == name), None)


class ProductRef(BaseModel):
    """A Product in a submission: one the catalog has (``catalog_id``), or
    one only this installation knows (``local_id`` and its description)."""

    catalog_id: str | None = None
    local_id: str | None = None
    name: str | None = None
    pack_count: PackCount | None = None  # absent means 1
    pack_size_value: PieceSize | None = None
    pack_size_unit: PackUnit | None = None
    ean: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _legacy_pack(cls, data):
        return upgrade_legacy_pack(data)  # a submission queued before pack counts existed

    @model_validator(mode="after")
    def _one_kind(self) -> "ProductRef":
        if (self.catalog_id is None) == (self.local_id is None):
            raise ValueError("A Product reference needs either catalog_id or local_id.")
        if self.local_id is not None and not self.name:
            raise ValueError("A local Product reference needs a name.")
        check_pack_size(self.pack_size_value, self.pack_size_unit)
        return self


class MappingSubmission(BaseModel):
    id: str
    kind: Literal["mapping"] = "mapping"
    retailer: str
    name: str
    product: ProductRef | None = None
    non_product: bool = False
    price: Decimal

    @model_validator(mode="after")
    def _product_or_non_product(self) -> "MappingSubmission":
        if self.non_product == (self.product is not None):
            raise ValueError("A mapping submission names a Product or marks a Non-Product Line.")
        return self


class OfferCoverageSubmission(BaseModel):
    id: str
    kind: Literal["offer_coverage"] = "offer_coverage"
    retailer: str
    offer_number: str
    products: list[ProductRef]


Submission = MappingSubmission | OfferCoverageSubmission


class SubmissionDocument(BaseModel):
    format_version: int = FORMAT_VERSION
    submissions: list[Submission]


def _check_version(doc: dict) -> None:
    if doc.get("format_version") != FORMAT_VERSION:
        raise CatalogFormatError(f"Unknown format_version {doc.get('format_version')!r}.")


def parse_catalog(doc: dict) -> Catalog:
    _check_version(doc)
    try:
        return Catalog.model_validate(doc)
    except ValidationError as exc:
        raise CatalogFormatError(str(exc)) from exc


def parse_submission_document(doc: dict) -> SubmissionDocument:
    _check_version(doc)
    try:
        return SubmissionDocument.model_validate(doc)
    except ValidationError as exc:
        raise CatalogFormatError(str(exc)) from exc


def origin_hash(local_id: str) -> str:
    """How a catalog Product names the local Product it came from, without
    revealing that id to everyone who downloads the catalog."""
    return hashlib.sha256(local_id.encode("utf-8")).hexdigest()


def retailer_slug(retailer: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", retailer.lower()).strip("-")


class CatalogStore:
    def __init__(self, data_dir: Path | None = None) -> None:
        self.data_dir = data_dir or default_data_dir()
        self.catalog_dir = self.data_dir / "catalog"

    def save(self, doc: dict) -> Catalog:
        """Validates a downloaded catalog and replaces that retailer's
        catalog with it. A document that fails validation changes nothing."""
        catalog = parse_catalog(doc)
        self.catalog_dir.mkdir(parents=True, exist_ok=True)
        write_json(self.catalog_dir / f"{retailer_slug(catalog.retailer)}.json", catalog.model_dump(mode="json"))
        return catalog

    def load_all(self) -> dict[str, Catalog]:
        """Retailer -> its catalog, for every catalog downloaded so far."""
        if not self.catalog_dir.exists():
            return {}
        catalogs = {}
        for path in sorted(self.catalog_dir.glob("*.json")):
            catalog = Catalog.model_validate_json(path.read_text("utf-8"))
            catalogs[catalog.retailer] = catalog
        return catalogs
