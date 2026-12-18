"""Tests for fetching and reading a Kaufland store's offers (see CONTEXT.md's
Offer term). Uses a trimmed copy of the public offers page -- never the live
site."""

import json
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from receipt_radar.models import LineItem, Receipt, Store
from receipt_radar.offers_kaufland import (
    OfferPageError,
    extract_offers,
    fetch_offers,
    kaufland_store_number,
)

FIXTURE = Path(__file__).parent / "fixtures" / "offers" / "kaufland-overview-trimmed.html"


def _offers():
    return {o.number: o for o in extract_offers(FIXTURE.read_text("utf-8"))}


def test_the_page_yields_its_offers_with_prices_card_prices_and_periods():
    offers = _offers()

    assert set(offers) == {"00809040", "01091537", "20787694", "02576472", "02502581", "20980664"}
    wagner = offers["00809040"]
    assert (wagner.title, wagner.subtitle) == ("ORIGINAL WAGNER", "Die Backfrische oder Big City Pizza")
    assert wagner.unit == "je 310 - 440-g-Packg."
    assert (wagner.price, wagner.card_price) == (Decimal("1.99"), Decimal("1.66"))
    assert offers["20787694"].card_price is None
    assert (offers["02576472"].sales_from, offers["02576472"].sales_to) == (date(2026, 12, 14), date(2026, 12, 19))
    assert offers["02502581"].sales_from == date(2026, 12, 17)
    assert offers["20980664"].sales_from == date(2026, 12, 21)


def test_an_offer_repeated_across_sections_appears_once():
    numbers = [o.number for o in extract_offers(FIXTURE.read_text("utf-8"))]

    assert numbers.count("00809040") == 1


def test_an_offer_without_a_title_keeps_its_subtitle():
    goose = _offers()["01091537"]

    assert (goose.title, goose.subtitle, goose.price) == ("", "Ungar./poln. Gänsebrust", Decimal("16.99"))


def test_a_page_without_offer_data_is_a_clear_error():
    with pytest.raises(OfferPageError, match="no offers"):
        extract_offers("<html><body><script>window.SSR = {}; window.SSR['x'] = {\"component\": \"Breadcrumb\"}</script></body></html>")


def _page(props: dict) -> str:
    block = json.dumps({"component": "OfferTemplate", "props": props})
    return f"<html><body><script>window.SSR['offers'] = {block}</script></body></html>"


def test_offer_data_in_another_shape_is_a_clear_error():
    with pytest.raises(OfferPageError, match="no offers"):
        extract_offers(_page({"offers": []}))


def test_a_malformed_offer_is_skipped_and_the_rest_are_kept():
    good = {"klNr": "00809040", "formattedPrice": "1.99", "salesFrom": "2026-12-14", "salesTo": "2026-12-19"}
    broken = [{"formattedPrice": "0.99", "salesFrom": "2026-12-14", "salesTo": "2026-12-19"},
              {**good, "klNr": "1", "salesFrom": "next week"}, "not an offer"]
    page = _page({"offerData": {"cycles": [{"categories": [{"offers": [*broken, good]}]}]}})

    assert [o.number for o in extract_offers(page)] == ["00809040"]


def test_the_store_is_chosen_by_cookie():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, text=FIXTURE.read_text("utf-8"))

    offers = fetch_offers("7930", transport=httpx.MockTransport(handler))

    assert len(offers) == 6
    [request] = seen
    assert str(request.url) == "https://filiale.kaufland.de/angebote/uebersicht.html"
    assert "x-aem-variant=DE7930" in request.headers["Cookie"]


def test_a_failed_download_is_a_clear_error():
    transport = httpx.MockTransport(lambda request: httpx.Response(503))

    with pytest.raises(OfferPageError, match="503"):
        fetch_offers("7930", transport=transport)


def _receipt(receipt_id: str, day: int, retailer="Kaufland") -> Receipt:
    item = LineItem(name="Milka", total_price=Decimal("0.79"), tax_class="A")
    return Receipt(receipt_id=receipt_id, purchased_at=datetime(2026, 12, day, 10), store=Store(name=retailer),
                   line_items=[item], total=Decimal("0.79"))


def test_the_store_is_the_one_on_the_newest_kaufland_receipt():
    receipts = [
        _receipt("kaufland-7930-3-20261201-11", 1),
        _receipt("kaufland-4193-1-20261210-5", 10),
        _receipt("kaufland-7930-2-20261205-9", 5),
        _receipt("rewe-1234-20261215-1", 15, retailer="REWE"),
    ]

    assert kaufland_store_number(receipts) == "4193"
    assert kaufland_store_number(receipts[3:]) is None
