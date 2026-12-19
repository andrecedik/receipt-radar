"""Tests for which Products an Offer covers, the Loyalty Card, and Offer
verdicts (see CONTEXT.md's Offer, Offer Coverage and Loyalty Card terms).
Synthetic receipts and offers only."""

import json
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from receipt_radar.catalog import CatalogStore
from receipt_radar.models import LineItem, Receipt, Store
from receipt_radar.offers import (
    OfferStore,
    candidates,
    confirm,
    covered_products,
    has_loyalty_card,
    offer_verdicts,
    purchases_at_store,
)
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

    proposed = candidates(_offer(), purchases_at_store(receipts, state, STORE), state)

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

    assert candidates(wine, purchases_at_store(receipts, state, STORE), state) == []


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


def test_none_of_mine_covers_nothing_and_queues_nothing(tmp_path):
    receipts, _ids = _milka_history(tmp_path)
    state = ProductStore(tmp_path).snapshot()
    offers, outbox = OfferStore(tmp_path), Outbox(tmp_path)

    confirm(offers, _offer(), [], state, outbox=outbox)

    assert covered_products(_offer(), state, offers.confirmations()) == []
    assert outbox.entries() == []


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
    [undecided] = candidates(merci, purchases_at_store(receipts, products.snapshot(), STORE), products.snapshot())
    confirm(OfferStore(tmp_path), merci, [undecided], products.snapshot(), outbox=Outbox(tmp_path))
    assert Outbox(tmp_path).entries() == []  # an undecided name isn't a Product the platform could know

    product = products.create_product("Merci Vielfalt 250 g", origin="user")
    products.decide_mapping("Kaufland", "Merci Vielfalt", decided_by="user", product_ids=[product.id])

    assert covered_products(merci, products.snapshot(), OfferStore(tmp_path).confirmations()) == [product.id]



def test_a_name_sharing_only_an_attribute_is_not_proposed(tmp_path):
    receipts = [_receipt(1, [_item("Minze XXL", "1.49"), _item("Paprika rot", "0.99"), _item("KLC.Salami", "1.79")])]
    state = ProductStore(tmp_path).snapshot()
    bought = purchases_at_store(receipts, state, STORE)

    nuts = _offer(number="1", title="K-CLASSIC", subtitle="Amerik./ägypt. Erdnüsse XXL")
    tomatoes = _offer(number="2", title="Dtsch. Cherryrispentomaten, rot", subtitle="")
    salami = _offer(number="3", title="GUTSMEISTER", subtitle="Salami")

    assert candidates(nuts, bought, state) == []
    assert candidates(tomatoes, bought, state) == []
    assert candidates(salami, bought, state) == ["implicit:Kaufland:KLC.Salami"]


# --- Offer verdicts ----------------------------------------------------------

def _decided(data_dir, name: str, product_name: str, pack_size: str | None = None) -> str:
    products = ProductStore(data_dir)
    product = products.create_product(
        product_name, origin="user",
        pack_size_value=Decimal(pack_size) if pack_size else None, pack_size_unit="g" if pack_size else None,
    )
    products.decide_mapping("Kaufland", name, decided_by="user", product_ids=[product.id])
    return product.id


def _history(name: str, *prices: str, store=STORE) -> list[Receipt]:
    return [_receipt(day + 1, [_item(name, price)], store=store) for day, price in enumerate(prices)]


def _verdicts(offer, covered, receipts, data_dir, *, card=False):
    state = ProductStore(data_dir).snapshot()
    return offer_verdicts(offer, covered, purchases_at_store(receipts, state, STORE), state, card=card)


def test_an_offer_well_below_the_usual_price_is_genuine(tmp_path):
    merci = _decided(tmp_path, "Merci Vielfalt", "Merci Vielfalt 250 g")
    receipts = _history("Merci Vielfalt", "4.49", "4.61", "4.79")
    offer = _offer(number="02502581", title="MERCI", subtitle="Vielfalt oder Selection", price="2.99")

    [v] = _verdicts(offer, [merci], receipts, tmp_path)

    assert (v.product_key, v.compared_price, v.with_card) == (merci, Decimal("2.99"), False)
    assert v.verdict.label == "genuine"
    assert v.verdict.median_price == Decimal("4.61")
    assert round(v.verdict.percent_delta) == -35


def test_a_card_holder_is_judged_on_the_card_price(tmp_path):
    wagner = _decided(tmp_path, "Wagner Big City", "Wagner Big City Pizza")
    receipts = _history("Wagner Big City", "1.79", "1.79", "1.89")
    offer = _offer(number="00809040", title="ORIGINAL WAGNER", subtitle="Die Backfrische oder Big City Pizza",
                   price="1.99", card_price="1.66")

    [regular] = _verdicts(offer, [wagner], receipts, tmp_path)
    [card] = _verdicts(offer, [wagner], receipts, tmp_path, card=True)

    assert (regular.compared_price, regular.verdict.label) == (Decimal("1.99"), "worse_than_usual")
    assert (card.compared_price, card.with_card, card.verdict.label) == (Decimal("1.66"), True, "genuine")


def test_history_from_another_store_does_not_count(tmp_path):
    merci = _decided(tmp_path, "Merci Vielfalt", "Merci Vielfalt 250 g")
    receipts = _history("Merci Vielfalt", "4.49") + _history("Merci Vielfalt", "4.61", "4.79", store="4193")
    offer = _offer(number="02502581", title="MERCI", subtitle="Vielfalt oder Selection", price="2.99")

    [v] = _verdicts(offer, [merci], receipts, tmp_path)

    assert v.verdict is None and v.purchases == 1


def _ritter_catalog(tmp_path, *, edit=lambda doc: None) -> None:
    doc = json.loads(CATALOG.read_text("utf-8"))
    doc["product_lines"].append({"id": "pl-ritter-nuss", "name": "Ritter Sport Nuss"})
    doc["products"] += [
        {"id": "p-ritter-nuss-100g", "name": "Ritter Sport Nuss 100 g", "pack_size_value": "100",
         "pack_size_unit": "g", "product_line_id": "pl-ritter-nuss"},
        {"id": "p-ritter-nuss-250g", "name": "Ritter Sport Nuss 250 g", "pack_size_value": "250",
         "pack_size_unit": "g", "product_line_id": "pl-ritter-nuss"},
    ]
    doc["mappings"].append({"name": "Ritter Sport Nuss", "version": 1, "products": [{"product_id": "p-ritter-nuss-100g"}]})
    doc["offer_coverage"].append({"offer_number": "02576472", "product_ids": ["p-ritter-nuss-250g"]})
    edit(doc)
    CatalogStore(tmp_path).save(doc)


RITTER_250 = dict(number="02576472", title="RITTER SPORT", subtitle="Schokolade", unit="je 218 - 250-g-Tafel", price="2.99")


def test_another_pack_size_of_the_same_product_line_is_compared_per_unit(tmp_path):
    _ritter_catalog(tmp_path)
    receipts = _history("Ritter Sport Nuss", "1.49", "1.49", "1.69")
    state = ProductStore(tmp_path).snapshot()
    offer = _offer(**RITTER_250)

    [v] = offer_verdicts(offer, covered_products(offer, state, {}), purchases_at_store(receipts, state, STORE), state, card=False)

    assert (v.product_key, v.per_unit, v.comparable) == ("p-ritter-nuss-100g", "100 g", True)
    assert v.compared_price == Decimal("1.196")
    assert v.verdict.label == "genuine"


def test_every_pack_size_the_offer_covers_is_judged_at_the_offer_price(tmp_path):
    def both_sizes(doc):
        doc["mappings"].append({"name": "Ritter Sport Nuss Gross", "version": 1,
                                "products": [{"product_id": "p-ritter-nuss-250g"}]})
        doc["offer_coverage"][-1]["product_ids"] = ["p-ritter-nuss-250g", "p-ritter-nuss-100g"]

    _ritter_catalog(tmp_path, edit=both_sizes)
    receipts = _history("Ritter Sport Nuss", "1.49", "1.49", "1.69") + _history("Ritter Sport Nuss Gross", "3.49", "3.49")
    state = ProductStore(tmp_path).snapshot()
    offer = _offer(**{**RITTER_250, "unit": "je 100 - 250-g-Tafel"})

    verdicts = offer_verdicts(offer, covered_products(offer, state, {}), purchases_at_store(receipts, state, STORE), state, card=False)

    assert sorted((v.product_key, v.compared_price, v.per_unit) for v in verdicts) == [
        ("p-ritter-nuss-100g", Decimal("2.99"), None), ("p-ritter-nuss-250g", Decimal("2.99"), None)]


def test_another_pack_size_without_catalog_data_is_not_comparable(tmp_path):
    ritter = _decided(tmp_path, "Ritter Sport Nuss", "Ritter Sport Nuss 100 g", pack_size="100")
    receipts = _history("Ritter Sport Nuss", "1.49", "1.49", "1.69")

    [v] = _verdicts(_offer(**RITTER_250), [ritter], receipts, tmp_path)

    assert (v.product_key, v.comparable, v.verdict) == (ritter, False, None)


def test_a_crate_is_not_judged_at_the_price_of_one_bottle(tmp_path):
    products = ProductStore(tmp_path)
    crate = products.create_product(
        "Coca-Cola (Kiste)", origin="user", pack_count=20, pack_size_value=Decimal("0.5"), pack_size_unit="l",
    )
    products.decide_mapping("Kaufland", "Coca-Cola", decided_by="user", product_ids=[crate.id])
    receipts = _history("Coca-Cola", "9.99", "10.99", "10.99")
    offer = _offer(number="01234567", title="COCA-COLA", subtitle="Cola", unit="je 0,5-l-Flasche", price="0.79")

    [v] = _verdicts(offer, [crate.id], receipts, tmp_path)

    assert (v.comparable, v.verdict) == (False, None)


def test_a_crate_offer_is_judged_against_crate_prices(tmp_path):
    products = ProductStore(tmp_path)
    crate = products.create_product(
        "Coca-Cola (Kiste)", origin="user", pack_count=20, pack_size_value=Decimal("0.5"), pack_size_unit="l",
    )
    products.decide_mapping("Kaufland", "Coca-Cola", decided_by="user", product_ids=[crate.id])
    receipts = _history("Coca-Cola", "9.99", "10.99", "10.99")
    offer = _offer(number="01234567", title="COCA-COLA", subtitle="Cola", unit="je Ka. 20 x 0,5-l-Fl.", price="8.99")

    [v] = _verdicts(offer, [crate.id], receipts, tmp_path)

    assert (v.comparable, v.compared_price, v.verdict.label) == (True, Decimal("8.99"), "genuine")


def test_a_single_bottle_is_not_judged_against_a_crate_offer(tmp_path):
    products = ProductStore(tmp_path)
    bottle = products.create_product(
        "Coca-Cola 0,5 l", origin="user", pack_size_value=Decimal("0.5"), pack_size_unit="l",
    )
    products.decide_mapping("Kaufland", "Coca-Cola", decided_by="user", product_ids=[bottle.id])
    receipts = _history("Coca-Cola", "1.29", "1.49", "1.49")
    offer = _offer(number="01234567", title="COCA-COLA", subtitle="Cola", unit="je Packg. 6 x 0,5-l-PET-Fl.", price="3.96")

    [v] = _verdicts(offer, [bottle.id], receipts, tmp_path)

    assert (v.comparable, v.verdict) == (False, None)


def test_a_multipack_offer_in_grams_counts_every_cup(tmp_path):
    products = ProductStore(tmp_path)
    cups = products.create_product(
        "Müller Doppel-Decker 4er", origin="user", pack_count=4, pack_size_value=Decimal("125"), pack_size_unit="g",
    )
    products.decide_mapping("Kaufland", "Müller Doppel-Decker", decided_by="user", product_ids=[cups.id])
    receipts = _history("Müller Doppel-Decker", "1.49", "1.49", "1.29")
    offer = _offer(number="01234567", title="MÜLLER", subtitle="Doppel-Decker", unit="je 4 x 125-g-Becher", price="0.99")

    [v] = _verdicts(offer, [cups.id], receipts, tmp_path)

    assert (v.comparable, v.verdict.label) == (True, "genuine")


@pytest.mark.parametrize(("pieces", "unit", "comparable"), [
    (80, "je 3 x 80-St.-Packg.", False),  # a triple pack of wipes, not the single pack
    (80, "je 80-St.-Packg.", True),
    (20, "je Packg. = 20 x 130 Blatt", True),  # 20 rolls, counted by roll
    (2600, "je Packg. = 20 x 130 Blatt", True),  # or by sheet
    (16, "je Packg. = 20 x 130 Blatt", False),
    (1, "je 2-St.-Schale", False),
    (2, "je 2-St-Packg.", True),
    (1, "je Stück", True),
    (40, "je 28 - 46-St.-Packg.", True),
    (50, "je 28 - 46-St.-Packg.", False),
    (1, "je 3-teilig", True),  # not a count of pieces: can't tell, so judged as before
])
def test_an_offer_counted_in_pieces_must_match_the_product_count(tmp_path, pieces, unit, comparable):
    products = ProductStore(tmp_path)
    product = products.create_product("Feuchttücher", origin="user", pack_count=pieces)
    products.decide_mapping("Kaufland", "Feuchttücher", decided_by="user", product_ids=[product.id])
    receipts = _history("Feuchttücher", "1.29", "1.49", "1.49")
    offer = _offer(number="01234567", title="FEUCHTTÜCHER", subtitle="", unit=unit, price="0.99")

    [v] = _verdicts(offer, [product.id], receipts, tmp_path)

    assert v.comparable is comparable
    assert (v.verdict is not None) is comparable


def test_a_crate_of_the_same_product_line_is_compared_per_crate(tmp_path):
    def cola(doc):
        doc["product_lines"].append({"id": "pl-cola", "name": "Coca-Cola"})
        doc["products"] += [
            {"id": "p-cola-1l", "name": "Coca-Cola 1 l", "pack_size_value": "1", "pack_size_unit": "l",
             "product_line_id": "pl-cola"},
            {"id": "p-cola-kiste", "name": "Coca-Cola (Kiste)", "pack_count": 20, "pack_size_value": "0.5",
             "pack_size_unit": "l", "product_line_id": "pl-cola"},
        ]
        doc["mappings"].append({"name": "Coca-Cola", "version": 1, "products": [{"product_id": "p-cola-kiste"}]})
        doc["offer_coverage"].append({"offer_number": "01234567", "product_ids": ["p-cola-1l"]})

    _ritter_catalog(tmp_path, edit=cola)
    receipts = _history("Coca-Cola", "9.99", "10.99", "10.99")
    state = ProductStore(tmp_path).snapshot()
    offer = _offer(number="01234567", title="COCA-COLA", subtitle="Cola", unit="je 1-l-Flasche", price="0.99")

    verdicts = offer_verdicts(offer, covered_products(offer, state, {}), purchases_at_store(receipts, state, STORE), state, card=False)

    [v] = [v for v in verdicts if v.product_key == "p-cola-kiste"]
    assert (v.per_unit, v.compared_price) == ("20 × 0.5 l", Decimal("9.90"))
    assert v.verdict.label == "genuine"


def test_a_multi_variety_offer_gets_one_verdict_per_covered_product(tmp_path):
    receipts, ids = _milka_history(tmp_path)
    receipts += [_receipt(d, [_item(n, "1.29") for n in ("Milka Haselnuss", "Milka Alpenmilch", "Milka Noisette")])
                 for d in (2, 3)]

    verdicts = _verdicts(_offer(), ids, receipts, tmp_path)

    assert sorted(v.product_key for v in verdicts) == sorted(ids)
    assert {v.verdict.label for v in verdicts} == {"genuine"}


# --- Offers API --------------------------------------------------------------

from fastapi.testclient import TestClient  # noqa: E402
from typer.testing import CliRunner  # noqa: E402

from receipt_radar.cli import app as cli_app  # noqa: E402
from receipt_radar.offers_kaufland import OfferPageError  # noqa: E402
from receipt_radar.server import create_app  # noqa: E402
from receipt_radar.store import ReceiptStore  # noqa: E402

WAGNER = dict(number="00809040", title="ORIGINAL WAGNER", subtitle="Die Backfrische oder Big City Pizza",
              unit="je 310 - 440-g-Packg.", price="1.99", card_price="1.66")


class FakeKaufland:
    def __init__(self, offers):
        self.offers = offers
        self.fail = False
        self.stores = []

    def __call__(self, store_number):
        self.stores.append(store_number)
        if self.fail:
            raise OfferPageError("Could not load Kaufland's offers: 503")
        return self.offers


def _offers_app(tmp_path, monkeypatch, receipts, offers):
    for var in ("GROCY_URL", "GROCY_API_KEY", "RECEIPT_RADAR_PLATFORM_URL"):
        monkeypatch.delenv(var, raising=False)
    data = tmp_path / "data"
    store = ReceiptStore(data_dir=data)
    for r in receipts:
        store.save(r)
    kaufland = FakeKaufland(offers)
    return TestClient(create_app(store, web_dir=tmp_path / "web", offer_fetcher=kaufland)), kaufland, data


def _wagner_receipts():
    wagner = [_receipt(d, [_item("Wagner Big City", p)]) for d, p in ((1, "1.79"), (2, "1.79"), (3, "1.89"))]
    card = _receipt(4, [_item("Milch", "1.09"), _item("K Card Rabatt", "-0.10", tax_class=None)])
    return [*wagner, card]


def test_fetching_shows_verdicts_for_the_store_of_the_newest_receipt(tmp_path, monkeypatch):
    receipts = _wagner_receipts()
    client, kaufland, data = _offers_app(tmp_path, monkeypatch, receipts, [_offer(**WAGNER)])
    assert client.get("/api/offers").json()["fetched_at"] is None

    res = client.post("/api/offers/fetch")

    assert res.status_code == 200 and kaufland.stores == ["7930"]
    body = res.json()
    [waiting] = body["to_confirm"]
    [candidate] = waiting["candidates"]
    assert (waiting["offer"]["number"], candidate["name"], candidate["purchases"]) == ("00809040", "Wagner Big City", 3)

    body = client.post("/api/offers/confirmations", json={"number": "00809040", "product_keys": [candidate["key"]]}).json()

    assert body["to_confirm"] == []
    [period] = body["periods"]
    assert (period["sales_from"], period["sales_to"]) == ("2026-12-14", "2026-12-19")
    [offer] = period["offers"]
    [verdict] = offer["verdicts"]
    assert (verdict["compared_price"], verdict["with_card"], verdict["verdict"]["label"]) == ("1.66", True, "genuine")
    assert body["loyalty_card"] == {"setting": "detected", "detected": True, "active": True}


def test_switching_the_card_off_judges_the_regular_price(tmp_path, monkeypatch):
    client, _kaufland, _data = _offers_app(tmp_path, monkeypatch, _wagner_receipts(), [_offer(**WAGNER)])
    client.post("/api/offers/fetch")
    [candidate] = client.get("/api/offers").json()["to_confirm"][0]["candidates"]
    client.post("/api/offers/confirmations", json={"number": "00809040", "product_keys": [candidate["key"]]})

    body = client.put("/api/offers/loyalty-card", json={"setting": "no"}).json()

    [verdict] = body["periods"][0]["offers"][0]["verdicts"]
    assert (verdict["compared_price"], verdict["with_card"], verdict["verdict"]["label"]) == ("1.99", False, "worse_than_usual")
    assert body["loyalty_card"] == {"setting": "no", "detected": True, "active": False}


def test_a_failed_fetch_reports_the_error_and_keeps_the_last_offers(tmp_path, monkeypatch):
    client, kaufland, _data = _offers_app(tmp_path, monkeypatch, _wagner_receipts(), [_offer(**WAGNER)])
    client.post("/api/offers/fetch")
    kaufland.fail = True

    res = client.post("/api/offers/fetch")

    assert res.status_code == 502 and "503" in res.json()["detail"]
    assert client.get("/api/offers").json()["to_confirm"][0]["offer"]["number"] == "00809040"


def test_without_kaufland_receipts_there_is_no_store_to_fetch(tmp_path, monkeypatch):
    client, kaufland, _data = _offers_app(tmp_path, monkeypatch, [], [_offer(**WAGNER)])

    res = client.post("/api/offers/fetch")

    assert res.status_code == 409 and kaufland.stores == []
    assert client.get("/api/offers").json()["store_number"] is None


def test_confirming_an_unknown_offer_or_product_is_refused(tmp_path, monkeypatch):
    client, _kaufland, _data = _offers_app(tmp_path, monkeypatch, _wagner_receipts(), [_offer(**WAGNER)])
    client.post("/api/offers/fetch")

    assert client.post("/api/offers/confirmations", json={"number": "999", "product_keys": []}).status_code == 404
    assert client.post("/api/offers/confirmations", json={
        "number": "00809040", "product_keys": ["local-not-bought-here"],
    }).status_code == 422


def test_the_cli_fetches_the_offers(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    store = ReceiptStore()
    for r in _wagner_receipts():
        store.save(r)
    kaufland = FakeKaufland([_offer(**WAGNER)])
    monkeypatch.setattr("receipt_radar.cli.fetch_offers", kaufland)

    result = CliRunner().invoke(cli_app, ["offers", "fetch"])

    assert result.exit_code == 0, result.output
    assert "Fetched 1 offers for store 7930." in result.output
    assert OfferStore(store.data_dir).latest().store_number == "7930"


def test_a_confirmation_from_the_page_waits_in_the_outbox_like_any_decision(tmp_path, monkeypatch):
    client, _kaufland, data = _offers_app(tmp_path, monkeypatch, _wagner_receipts(), [_offer(**WAGNER)])
    client.post("/api/offers/fetch")
    product = ProductStore(data).create_product("Wagner Big City Pizza", origin="user")
    ProductStore(data).decide_mapping("Kaufland", "Wagner Big City", decided_by="user", product_ids=[product.id])

    client.post("/api/offers/confirmations", json={"number": "00809040", "product_keys": [product.id]})

    [entry] = [e for e in Outbox(data).entries() if e.submission.kind == "offer_coverage"]
    assert entry.submission.offer_number == "00809040"
    assert [p.local_id for p in entry.submission.products] == [product.id]
