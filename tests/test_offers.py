"""Tests for which Products an Offer covers, the Loyalty Card, and Offer
verdicts (see CONTEXT.md's Offer, Offer Coverage and Loyalty Card terms).
Synthetic receipts and offers only."""

import json
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from receipt_radar.catalog import CatalogStore
from receipt_radar.models import LineItem, Receipt, Store
from receipt_radar.offers import OfferStore, candidates, confirm, covered_products, has_loyalty_card
from receipt_radar.offers_kaufland import Offer
from receipt_radar.products import ProductStore
from receipt_radar.submissions import Outbox

CATALOG = Path(__file__).parent / "fixtures" / "catalog" / "kaufland-v1.json"
STORE = "7930"


def _item(name: str, price: str, tax_class="A") -> LineItem:
    return LineItem(name=name, unit_price=Decimal(price), total_price=Decimal(price), tax_class=tax_class)


def _receipt(day: int, items: list[LineItem], store=STORE, month=11) -> Receipt:
    return Receipt(
        receipt_id=f"kaufland-{store}-1-2026{month:02}{day:02}-{day}", purchased_at=datetime(2026, month, day, 10),
        store=Store(name="Kaufland", street="Teststraße 1"), line_items=items,
        total=sum((i.total_price for i in items), Decimal(0)),
    )


def _offer(number="20787694", title="MILKA", subtitle="Schokolade", unit="je 85 - 100-g-Tafel",
           price="0.79", card_price=None) -> Offer:
    return Offer(number=number, title=title, subtitle=subtitle, unit=unit, price=Decimal(price),
                 card_price=Decimal(card_price) if card_price else None,
                 sales_from=date(2026, 12, 14), sales_to=date(2026, 12, 19))


def _milka_history(data_dir) -> tuple[list[Receipt], list[str]]:
    products = ProductStore(data_dir)
    ids = []
    for name in ("Milka Haselnuss", "Milka Alpenmilch", "Milka Noisette"):
        product = products.create_product(f"{name} 100 g", origin="user")
        products.decide_mapping("Kaufland", name, decided_by="user", product_ids=[product.id])
        ids.append(product.id)
    receipts = [_receipt(1, [_item("Milka Haselnuss", "1.29"), _item("Milka Alpenmilch", "1.29"),
                             _item("Milka Noisette", "1.29"), _item("Franzbroetchen", "0.89")])]
    return receipts, ids


def test_the_catalogs_coverage_is_used_without_asking(tmp_path):
    CatalogStore(tmp_path).save(json.loads(CATALOG.read_text("utf-8")))
    state = ProductStore(tmp_path).snapshot()

    covered = covered_products(_offer(number="07123456"), state, OfferStore(tmp_path).confirmations())

    assert covered == ["p-milka-haselnuss-100g"]


def test_a_multi_variety_offer_proposes_the_users_matching_products(tmp_path):
    receipts, ids = _milka_history(tmp_path)
    state = ProductStore(tmp_path).snapshot()

    proposed = candidates(_offer(), receipts, state)

    assert sorted(proposed) == sorted(ids)


def test_confirming_several_products_stores_them_all(tmp_path):
    receipts, ids = _milka_history(tmp_path)
    state = ProductStore(tmp_path).snapshot()
    offers = OfferStore(tmp_path)

    confirm(offers, _offer(), ids, state)

    assert sorted(covered_products(_offer(), state, offers.confirmations())) == sorted(ids)


def test_an_offer_with_no_plausible_candidate_asks_nothing(tmp_path):
    receipts, _ids = _milka_history(tmp_path)
    state = ProductStore(tmp_path).snapshot()
    wine = _offer(number="01111111", title="CHÂTEAU", subtitle="Franz. Rotwein", unit="je 0,75-l-Fl.", price="4.99")

    assert candidates(wine, receipts, state) == []


def test_a_confirmation_no_longer_applies_when_the_number_returns_for_another_product(tmp_path):
    receipts, ids = _milka_history(tmp_path)
    state = ProductStore(tmp_path).snapshot()
    offers = OfferStore(tmp_path)
    confirm(offers, _offer(), ids, state)

    reused = _offer(title="KNOPPERS", subtitle="Waffelschnitte")

    assert covered_products(reused, state, offers.confirmations()) is None


def test_a_confirmation_queues_coverage_with_number_and_products_only(tmp_path):
    receipts, ids = _milka_history(tmp_path)
    state = ProductStore(tmp_path).snapshot()
    outbox = Outbox(tmp_path)

    confirm(OfferStore(tmp_path), _offer(), ids[:2], state, outbox=outbox)

    [entry] = outbox.entries()
    sent = entry.submission.model_dump(mode="json", exclude_none=True)
    assert set(sent) == {"id", "kind", "retailer", "offer_number", "products"}
    assert (sent["kind"], sent["retailer"], sent["offer_number"]) == ("offer_coverage", "Kaufland", "20787694")
    assert [p["local_id"] for p in sent["products"]] == ids[:2]
    assert "2026" not in json.dumps({k: v for k, v in sent.items() if k != "id"})


def test_a_card_discount_line_means_a_card_holder_unless_the_setting_says_no(tmp_path):
    with_card = [_receipt(1, [_item("Milka Haselnuss", "1.29"), _item("K Card Rabatt", "-0.30", tax_class=None)])]
    without = [_receipt(1, [_item("Milka Haselnuss", "1.29")])]
    offers = OfferStore(tmp_path)

    assert has_loyalty_card(with_card, "Kaufland", offers) is True
    assert has_loyalty_card(without, "Kaufland", offers) is False

    offers.set_card_setting("Kaufland", "no")
    assert has_loyalty_card(with_card, "Kaufland", offers) is False
    offers.set_card_setting("Kaufland", "yes")
    assert has_loyalty_card(without, "Kaufland", offers) is True


def test_a_confirmed_undecided_name_follows_its_later_decision(tmp_path):
    receipts = [_receipt(1, [_item("Merci Vielfalt", "4.59")])]
    products = ProductStore(tmp_path)
    merci = _offer(number="02502581", title="MERCI", subtitle="Vielfalt oder Selection", price="2.99")
    [undecided] = candidates(merci, receipts, products.snapshot())
    confirm(OfferStore(tmp_path), merci, [undecided], products.snapshot(), outbox=Outbox(tmp_path))
    assert Outbox(tmp_path).entries() == []  # an undecided name isn't a Product the platform could know

    product = products.create_product("Merci Vielfalt 250 g", origin="user")
    products.decide_mapping("Kaufland", "Merci Vielfalt", decided_by="user", product_ids=[product.id])

    assert covered_products(merci, products.snapshot(), OfferStore(tmp_path).confirmations()) == [product.id]
