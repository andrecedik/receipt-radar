"""Tests for the Product Catalog format and the downloaded-catalog store
(see CONTEXT.md's Product Catalog and Mapping Submission terms, and
docs/catalog-format.md). Uses a synthetic fixture -- never real data."""

import copy
import json
import re
from pathlib import Path

import pytest

from receipt_radar.catalog import (
    CatalogFormatError,
    CatalogStore,
    parse_catalog,
    parse_submission_document,
)

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = Path(__file__).parent / "fixtures" / "catalog" / "kaufland-v1.json"
SPEC = ROOT / "docs" / "catalog-format.md"


def _fixture() -> dict:
    return json.loads(FIXTURE.read_text("utf-8"))


def _spec_examples() -> list[dict]:
    blocks = re.findall(r"```json\n(.*?)```", SPEC.read_text("utf-8"), flags=re.S)
    return [json.loads(b) for b in blocks]


def test_the_fixture_loads_and_unknown_fields_are_ignored():
    doc = _fixture()
    doc["shipped_by"] = "a newer platform"
    doc["products"][0]["shelf_life_days"] = 180

    catalog = parse_catalog(doc)

    assert catalog.retailer == "Kaufland"
    assert catalog.catalog_version == "2027-01-04.1"
    assert {p.id for p in catalog.products} == {
        "p-milka-haselnuss-100g", "p-milka-maxx-haselnuss", "p-toffifee-125g",
    }
    assert catalog.mapping("Milka Haselnuss").version == 3
    assert catalog.mapping("Pfandartikel").non_product


def test_an_unknown_major_version_is_refused_and_the_previous_catalog_stays(tmp_path):
    store = CatalogStore(tmp_path)
    store.save(_fixture())
    newer = _fixture()
    newer["format_version"] = 2
    newer["catalog_version"] = "2027-02-01.1"

    with pytest.raises(CatalogFormatError):
        store.save(newer)

    assert store.load_all()["Kaufland"].catalog_version == "2027-01-04.1"


@pytest.mark.parametrize("break_reference", [
    lambda doc: doc["mappings"][0]["products"].append({"product_id": "p-not-in-this-catalog"}),
    lambda doc: doc["offer_coverage"].append({"offer_number": "9", "product_ids": ["p-not-in-this-catalog"]}),
    lambda doc: doc["products"][0].update(product_line_id="l-not-in-this-catalog"),
])
def test_a_catalog_naming_a_product_it_does_not_define_is_refused(tmp_path, break_reference):
    store = CatalogStore(tmp_path)
    store.save(_fixture())
    broken = _fixture()
    broken["catalog_version"] = "2027-02-01.1"
    break_reference(broken)

    with pytest.raises(CatalogFormatError):
        store.save(broken)

    assert store.load_all()["Kaufland"].catalog_version == "2027-01-04.1"


@pytest.mark.parametrize("pack", [
    {"pack_size_value": "20", "pack_size_unit": "Stück"},
    {"pack_size_value": "100", "pack_size_unit": None},
    {"pack_count": 0},
])
def test_a_catalog_with_a_pack_size_outside_the_format_is_refused(pack):
    doc = _fixture()
    doc["products"][0].update(pack)

    with pytest.raises(CatalogFormatError):
        parse_catalog(doc)


def test_a_catalog_product_without_a_count_is_one_piece():
    doc = _fixture()
    doc["products"][0].pop("pack_count", None)

    assert parse_catalog(doc).products[0].pack_count == 1


def test_a_saved_catalog_is_kept_per_retailer(tmp_path):
    store = CatalogStore(tmp_path)
    rewe = copy.deepcopy(_fixture())
    rewe["retailer"] = "REWE"
    rewe["catalog_version"] = "r-1"

    store.save(_fixture())
    store.save(rewe)

    assert {r: c.catalog_version for r, c in CatalogStore(tmp_path).load_all().items()} == {
        "Kaufland": "2027-01-04.1", "REWE": "r-1",
    }


def test_the_fixture_holds_no_raw_local_product_id():
    assert "local-" not in FIXTURE.read_text("utf-8")


def test_the_spec_examples_match_the_client_formats():
    catalog, submissions = [d for d in _spec_examples() if "format_version" in d]

    assert "local-" not in json.dumps(catalog)
    parse_catalog(catalog)
    parsed = parse_submission_document(submissions)
    assert {s.kind for s in parsed.submissions} == {"mapping", "offer_coverage"}
