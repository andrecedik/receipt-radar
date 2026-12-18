"""A Kaufland store's current offers, read straight from Kaufland's public
offers page (see CONTEXT.md's Offer term). Never fetched through the
platform: the request goes from this installation to Kaufland.

The page embeds every offer of this week and next week as JSON in a
``window.SSR[...]`` script block whose component is ``OfferTemplate``. The
store is chosen by the cookie ``x-aem-variant=DE<store>``.
"""

from __future__ import annotations

import json
import re
from datetime import date
from decimal import Decimal, InvalidOperation

import httpx
from pydantic import BaseModel

from .models import Receipt

OFFERS_URL = "https://filiale.kaufland.de/angebote/uebersicht.html"

_SSR_BLOCK = re.compile(r"window\.SSR\['[^']+'\] = ")


class OfferPageError(Exception):
    """The offers page could not be fetched or read."""


class Offer(BaseModel):
    number: str  # Kaufland's offer number ("klNr")
    title: str  # the brand, e.g. "MILKA"; empty for some fresh goods
    subtitle: str
    unit: str  # e.g. "je 85 - 100-g-Tafel"
    description: str = ""
    price: Decimal
    card_price: Decimal | None = None  # with a Kaufland Card
    sales_from: date
    sales_to: date


def _price(text: str | None) -> Decimal | None:
    try:
        return Decimal(text.rstrip("*")) if text else None
    except InvalidOperation:
        return None


def _offer(raw: dict) -> Offer | None:
    price = _price(raw.get("formattedPrice"))
    if price is None:
        return None
    return Offer(
        number=raw["klNr"],
        title=(raw.get("title") or "").strip(),
        subtitle=(raw.get("subtitle") or "").strip(),
        unit=(raw.get("unit") or "").strip(),
        description=(raw.get("detailDescription") or "").strip(),
        price=price,
        card_price=_price(raw.get("loyaltyFormattedPrice")),
        sales_from=date.fromisoformat(raw["salesFrom"]),
        sales_to=date.fromisoformat(raw["salesTo"]),
    )


def extract_offers(html: str) -> list[Offer]:
    """Every offer on the page, once each: the page repeats an offer in
    each section it belongs to."""
    decoder = json.JSONDecoder()
    offers: dict[str, Offer] = {}
    for match in _SSR_BLOCK.finditer(html):
        try:
            data, _ = decoder.raw_decode(html, match.end())
        except ValueError:
            continue
        if not isinstance(data, dict) or data.get("component") != "OfferTemplate":
            continue
        try:
            raws = [raw for cycle in data["props"]["offerData"]["cycles"]
                    for category in cycle["categories"] for raw in category["offers"]]
        except (KeyError, TypeError):
            continue
        for raw in raws:
            try:
                offer = _offer(raw)
            except (AttributeError, KeyError, TypeError, ValueError):
                continue  # one malformed offer costs only that offer
            if offer is not None:
                offers.setdefault(offer.number, offer)
    if not offers:
        raise OfferPageError("The Kaufland page had no offers; its layout may have changed.")
    return list(offers.values())


def fetch_offers(store_number: str, *, transport: httpx.BaseTransport | None = None) -> list[Offer]:
    headers = {"User-Agent": "Mozilla/5.0", "Cookie": f"x-aem-variant=DE{store_number}"}
    try:
        with httpx.Client(transport=transport, timeout=60, follow_redirects=True) as client:
            resp = client.get(OFFERS_URL, headers=headers)
            resp.raise_for_status()
    except httpx.HTTPError as exc:
        raise OfferPageError(f"Could not load Kaufland's offers: {exc}") from exc
    return extract_offers(resp.text)


def kaufland_store_number(receipts: list[Receipt]) -> str | None:
    """The store of the newest Kaufland receipt (receipt ids start with
    ``kaufland-<store>-``), or None without Kaufland receipts."""
    kaufland = [r for r in receipts if r.receipt_id.startswith("kaufland-")]
    if not kaufland:
        return None
    newest = max(kaufland, key=lambda r: r.purchased_at)
    store = newest.receipt_id.split("-")[1]
    return store if store.isdigit() else None
