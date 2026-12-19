import { afterEach, describe, expect, it } from "vitest"
import { fmtPackSize, itemPriceHistory, receipts } from "@/lib/receipts"
import type { LineItem, Receipt } from "@/lib/types"

function line(name: string, price: string, product: Partial<LineItem> = {}): LineItem {
  return {
    name,
    quantity: "1",
    unit_price: price,
    total_price: price,
    tax_class: "A",
    article_number: null,
    size_value: null,
    size_unit: null,
    ...product,
  }
}

function decided(key: string, productName: string): Partial<LineItem> {
  return { product_key: key, product_name: productName, product_status: "decided" }
}

function receipt(id: string, day: string, lineItems: LineItem[]): Receipt {
  return {
    receipt_id: id,
    purchased_at: `2026-11-${day}T10:00:00`,
    store: { name: "Kaufland", street: null, city: null, postal_code: null },
    line_items: lineItems,
    total: "0",
    currency: "EUR",
    source: "pdf",
    source_file: null,
    pdf_available: false,
    threshold_coupon_discount: null,
  }
}

afterEach(() => {
  receipts.length = 0
})

describe("itemPriceHistory per Product", () => {
  it("puts two receipt names of one Product into one history", () => {
    receipts.push(
      receipt("a", "01", [line("H-MILCH 3,5%", "1.19", decided("local-milk", "H-Milch 1 l"))]),
      receipt("b", "02", [line("H-Milch 3,5% 1l", "1.09", decided("local-milk", "H-Milch 1 l"))]),
    )

    const history = itemPriceHistory()

    expect(Array.from(history.keys())).toEqual(["local-milk"])
    const milk = history.get("local-milk")!
    expect(milk.name).toBe("H-Milch 1 l")
    expect(milk.receiptNames).toEqual(["H-MILCH 3,5%", "H-Milch 3,5% 1l"])
    expect(milk.observations.map((o) => o.receipt.receipt_id)).toEqual(["a", "b"])
    expect([milk.priceMin, milk.priceMax]).toEqual([1.09, 1.19])
  })

  it("gives each Product of a split name its own history", () => {
    receipts.push(
      receipt("a", "01", [line("Milka Haselnuss", "0.79", decided("local-bar", "Milka 100 g"))]),
      receipt("b", "02", [line("Milka Haselnuss", "3.29", decided("local-maxx", "Milka Maxx"))]),
    )

    const history = itemPriceHistory()

    expect(history.get("local-bar")!.observations).toHaveLength(1)
    expect(history.get("local-maxx")!.observations).toHaveLength(1)
  })

  it("leaves Non-Product and ambiguous lines out of every history", () => {
    receipts.push(
      receipt("a", "01", [
        line("Pfandartikel", "0.25", { product_key: null, product_status: "non_product" }),
        line("Milka Haselnuss", "1.99", { product_key: null, product_status: "ambiguous" }),
      ]),
    )

    expect(itemPriceHistory().size).toBe(0)
  })
})

describe("fmtPackSize", () => {
  it.each([
    ["100", "g", 1, "100 g"],
    ["1.000", "l", 20, "20 × 1 l"],
    [null, null, 80, "80 pieces"],
    [null, null, 1, null],
  ])("reads %s %s in packs of %s as %s", (value, unit, count, expected) => {
    expect(fmtPackSize(value, unit, count)).toBe(expected)
  })
})
