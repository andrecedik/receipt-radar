// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { boundariesFor, decideName, previewSplit, priceRows, splitName } from "@/lib/mapping"

beforeEach(() => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true, json: async () => ({ pushed_receipt_ids: [] }) }))
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe("split helpers", () => {
  const rows = priceRows(["0.99", "4.79", "0.99", "1.11", "4.69"])

  it("lists each distinct price once, cheapest first, with its count", () => {
    expect(rows).toEqual([
      { price: 0.99, count: 2 },
      { price: 1.11, count: 1 },
      { price: 4.69, count: 1 },
      { price: 4.79, count: 1 },
    ])
  })

  it("puts the boundary halfway between the prices around the divider", () => {
    expect(boundariesFor(rows, [1])).toEqual(["2.90"])
  })

  it("keeps the boundary strictly between prices one cent apart", () => {
    const close = priceRows(["0.49", "0.50"])
    expect(boundariesFor(close, [0])).toEqual(["0.495"])
  })

  it("previews purchase count and price range per resulting Product", () => {
    expect(previewSplit(rows, [1])).toEqual([
      { count: 3, min: 0.99, max: 1.11 },
      { count: 2, min: 4.69, max: 4.79 },
    ])
    expect(previewSplit(rows, [])).toEqual([{ count: 5, min: 0.99, max: 4.79 }])
  })
})

describe("request bodies", () => {
  it("sends a decision with its Grocy link, without the display label", async () => {
    await decideName("Kaufland", "Milch", {
      product: { new_product: { name: "H-Milch" }, grocy: { kind: "existing", grocy_product_id: 3, label: "Milch" } },
    })

    expect(fetch).toHaveBeenCalledWith(
      "/api/mappings",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({
          retailer: "Kaufland",
          name: "Milch",
          product: { new_product: { name: "H-Milch" }, grocy: { kind: "existing", grocy_product_id: 3 } },
        }),
      }),
    )
  })

  it("sends a split with its boundaries", async () => {
    await splitName("Kaufland", "Toffifee", [{ new_product: { name: "a" } }, { new_product: { name: "b" } }], ["2.89"])

    const [, init] = (fetch as ReturnType<typeof vi.fn>).mock.calls[0]
    expect(JSON.parse(init.body)).toEqual({
      retailer: "Kaufland",
      name: "Toffifee",
      products: [{ new_product: { name: "a" } }, { new_product: { name: "b" } }],
      boundaries: ["2.89"],
    })
  })

  it("throws the server's detail on an error", async () => {
    ;(fetch as ReturnType<typeof vi.fn>).mockResolvedValue({ ok: false, json: async () => ({ detail: "No receipts from Netto." }) })

    await expect(decideName("Netto", "Milch", { non_product: true })).rejects.toThrow("No receipts from Netto.")
  })
})
