// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react"
import { MemoryRouter } from "react-router-dom"
import { afterEach, beforeAll, describe, expect, it } from "vitest"
import { receipts } from "@/lib/receipts"
import type { LineItem, Receipt } from "@/lib/types"
import { CommandMenu } from "./CommandMenu"

afterEach(() => {
  cleanup()
  receipts.length = 0
})

beforeAll(() => {
  // @ts-expect-error -- minimal stub, only .observe/.disconnect are called
  global.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  }
  Element.prototype.scrollIntoView = () => {}
})

function milka(price: string, key: string, productName: string): LineItem {
  return {
    name: "Milka Haselnuss",
    quantity: "1",
    unit_price: price,
    total_price: price,
    tax_class: "A",
    article_number: null,
    size_value: null,
    size_unit: null,
    product_key: key,
    product_name: productName,
    product_status: "decided",
  }
}

function receipt(id: string, lineItems: LineItem[]): Receipt {
  return {
    receipt_id: id,
    purchased_at: "2026-11-01T10:00:00",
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

describe("CommandMenu items", () => {
  it("finds both Milka Products by their receipt name, each with its own price range", () => {
    receipts.push(
      receipt("a", [milka("0.79", "local-bar", "Milka 100 g"), milka("3.29", "local-maxx", "Milka Maxx")]),
      receipt("b", [milka("0.99", "local-bar", "Milka 100 g"), milka("2.99", "local-maxx", "Milka Maxx")]),
    )
    render(<CommandMenu />, { wrapper: MemoryRouter })
    fireEvent.keyDown(document, { key: "k", metaKey: true })

    fireEvent.change(screen.getByPlaceholderText("Search receipts, items, pages..."), {
      target: { value: "Haselnuss" },
    })

    const bar = screen.getByText("Milka 100 g").closest("[cmdk-item]")!
    const maxx = screen.getByText("Milka Maxx").closest("[cmdk-item]")!
    expect(bar.textContent).toContain("0.79–0.99 EUR")
    expect(maxx.textContent).toContain("2.99–3.29 EUR")
  })
})
