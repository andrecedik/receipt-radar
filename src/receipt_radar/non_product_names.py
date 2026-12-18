"""Built-in Non-Product Lines per retailer (see CONTEXT.md's Non-Product
Line): deposits, bottle returns and discounts that are never a Product on
any installation, even before anyone decides them. The shared Product
Catalog will supply these per retailer; this list is the offline fallback.

Discount lines are recognized structurally anyway (no tax class, see
price_integrity.attach_item_discounts). They are listed too, because a
name list is what the catalog will ship.
"""

from __future__ import annotations

BUILTIN_NON_PRODUCT_NAMES: dict[str, frozenset[str]] = {
    "Kaufland": frozenset({
        "K Card Rabatt", "K Card XTRA Rabatt", "Mengenrabatt", "Artikelrabatt",
        "Pfandartikel", "Leergut Getränke", "Leergut Mopro",
    }),
    "REWE": frozenset({"PFAND 0,25 EURO", "LEERGUT EINWEG"}),
    "EDEKA": frozenset({"Pfand"}),
    "Lidl": frozenset({"Pfand 0,25 EM", "Lidl Plus Rabatt"}),
}


def is_builtin_non_product(retailer: str, name: str) -> bool:
    return name in BUILTIN_NON_PRODUCT_NAMES.get(retailer, frozenset())
