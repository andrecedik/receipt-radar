// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest"
import { MemoryRouter } from "react-router-dom"
import { MappingPage } from "./MappingPage"
import type { PendingMappings, ProductSummary } from "@/lib/mapping"

afterEach(cleanup)

// cmdk (via Radix) uses ResizeObserver and scrollIntoView, neither of which
// jsdom implements -- same stub as CommandMenu.test.tsx.
beforeAll(() => {
  // @ts-expect-error -- minimal stub, only .observe/.disconnect are called
  global.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  }
  Element.prototype.scrollIntoView = () => {}
})

beforeEach(() => {
  vi.unstubAllGlobals()
})

function product(overrides: Partial<ProductSummary>): ProductSummary {
  return {
    id: "local-1",
    name: "Product",
    pack_count: 1,
    pack_size_value: null,
    pack_size_unit: null,
    ean: null,
    grocy_product_id: null,
    not_in_grocy: false,
    origin: "user",
    price_min: null,
    price_max: null,
    purchases: 0,
    ...overrides,
  }
}

function pending(overrides: Partial<PendingMappings> = {}): PendingMappings {
  return { ambiguous: [], flagged: [], undecided: [], grocy_undecided: [], conflicts: [], count: 0, ...overrides }
}

const TOFFIFEE_CONFLICT = pending({
  conflicts: [
    {
      retailer: "Kaufland",
      name: "Toffifee",
      version: 2,
      mine: { non_product: false, products: [product({ id: "local-9", name: "Toffifee 375 g" })] },
      catalog: {
        non_product: false,
        products: [{ ...product({ id: "p-toffifee-125g", name: "Toffifee 125 g", origin: "catalog" }), band: null }],
      },
    },
  ],
  count: 1,
})

const MILCH = pending({ undecided: [{ retailer: "Kaufland", name: "Milch", purchases: 3, last_price: "1.19" }], count: 1 })

/** Routes are "METHOD /path"; a value that is a list is served one entry
 * per call (the last one repeats), so a reload can see a changed list. */
function mockFetch(routes: Record<string, unknown>, failures: Record<string, string> = {}) {
  const calls = new Map<string, number>()
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string, init?: RequestInit) => {
      const key = `${init?.method ?? "GET"} ${url.split("?")[0]}`
      if (failures[key]) return Promise.resolve({ ok: false, json: async () => ({ detail: failures[key] }) })
      let body = routes[key]
      if (body === undefined) throw new Error(`Unmocked fetch: ${key}`)
      if (Array.isArray(body) && key === "GET /api/mappings/pending") {
        const n = calls.get(key) ?? 0
        calls.set(key, n + 1)
        body = body[Math.min(n, body.length - 1)]
      }
      return Promise.resolve({ ok: true, json: async () => body })
    }),
  )
}

function grocy(connected: boolean) {
  return { connected, defaults: null, locations: [], quantity_units: [] }
}

function postedBody(url: string) {
  const call = (fetch as ReturnType<typeof vi.fn>).mock.calls.find(([u, init]) => u === url && init?.method)
  return call ? JSON.parse(call[1].body) : undefined
}

describe("MappingPage", () => {
  it("decides a name without Grocy and shows no Grocy step", async () => {
    mockFetch({
      "GET /api/mappings/pending": [MILCH, pending()],
      "GET /api/grocy/settings": grocy(false),
      "GET /api/products": [],
      "POST /api/mappings": { pushed_receipt_ids: [] },
    })
    render(<MappingPage />, { wrapper: MemoryRouter })
    await waitFor(() => expect(screen.getByText("Milch")).toBeTruthy())

    fireEvent.click(screen.getByRole("button", { name: 'New Product for "Milch"' }))
    expect(screen.queryByRole("button", { name: /not in grocy/i })).toBeNull()
    fireEvent.change(screen.getByLabelText("Product name"), { target: { value: "H-Milch 1 l" } })
    fireEvent.click(screen.getByRole("button", { name: 'Save "Milch"' }))

    await waitFor(() => expect(screen.queryByText("Milch")).toBeNull())
    expect(postedBody("/api/mappings")).toEqual({
      retailer: "Kaufland",
      name: "Milch",
      product: { new_product: { name: "H-Milch 1 l" } },
    })
  })

  it("keeps a decided row busy until the reload replaces it", async () => {
    let reloads = 0
    let finishReload: () => void = () => {}
    vi.stubGlobal(
      "fetch",
      vi.fn((url: string, init?: RequestInit) => {
        const key = `${init?.method ?? "GET"} ${url.split("?")[0]}`
        const ok = (body: unknown) => Promise.resolve({ ok: true, json: async () => body })
        if (key === "GET /api/grocy/settings") return ok(grocy(false))
        if (key === "GET /api/products") return ok([])
        if (key === "POST /api/mappings") return ok({ pushed_receipt_ids: [] })
        if (key === "GET /api/mappings/pending") {
          reloads += 1
          if (reloads === 1) return ok(MILCH)
          return new Promise((resolve) => {
            finishReload = () => resolve({ ok: true, json: async () => pending() })
          })
        }
        throw new Error(`Unmocked fetch: ${key}`)
      }),
    )
    render(<MappingPage />, { wrapper: MemoryRouter })
    await waitFor(() => expect(screen.getByText("Milch")).toBeTruthy())

    fireEvent.click(screen.getByRole("button", { name: '"Milch" is not a product' }))
    await waitFor(() => expect(reloads).toBe(2))
    await new Promise((r) => setTimeout(r, 0))
    const button = screen.getByRole("button", { name: '"Milch" is not a product' }) as HTMLButtonElement
    expect(button.disabled).toBe(true)

    finishReload()
    await waitFor(() => expect(screen.queryByText("Milch")).toBeNull())
  })

  it("shows the newest list when an older reload answers last", async () => {
    let reloads = 0
    const answers: ((body: PendingMappings) => void)[] = []
    vi.stubGlobal(
      "fetch",
      vi.fn((url: string, init?: RequestInit) => {
        const key = `${init?.method ?? "GET"} ${url.split("?")[0]}`
        const ok = (body: unknown) => Promise.resolve({ ok: true, json: async () => body })
        if (key === "GET /api/grocy/settings") return ok(grocy(false))
        if (key === "GET /api/products") return ok([])
        if (key === "GET /api/mappings/pending") {
          reloads += 1
          if (reloads === 1) return ok(MILCH)
          return new Promise((resolve) => answers.push((body) => resolve({ ok: true, json: async () => body })))
        }
        throw new Error(`Unmocked fetch: ${key}`)
      }),
    )
    render(<MappingPage />, { wrapper: MemoryRouter })
    await waitFor(() => expect(screen.getByText("Milch")).toBeTruthy())

    fireEvent.click(screen.getByRole("button", { name: "Refresh" }))
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }))
    await waitFor(() => expect(answers).toHaveLength(2))
    answers[1](pending())
    await waitFor(() => expect(screen.queryByText("Milch")).toBeNull())
    answers[0](MILCH)
    await new Promise((r) => setTimeout(r, 0))
    expect(screen.queryByText("Milch")).toBeNull()
  })

  it("marks a name as not a product", async () => {
    mockFetch({
      "GET /api/mappings/pending": [MILCH, pending()],
      "GET /api/grocy/settings": grocy(false),
      "GET /api/products": [],
      "POST /api/mappings": { pushed_receipt_ids: [] },
    })
    render(<MappingPage />, { wrapper: MemoryRouter })
    await waitFor(() => expect(screen.getByText("Milch")).toBeTruthy())

    fireEvent.click(screen.getByRole("button", { name: '"Milch" is not a product' }))

    await waitFor(() => expect(postedBody("/api/mappings")).toEqual({ retailer: "Kaufland", name: "Milch", non_product: true }))
  })

  it("with Grocy connected, sends the decision and its Grocy link in one request", async () => {
    mockFetch({
      "GET /api/mappings/pending": [MILCH, pending()],
      "GET /api/grocy/settings": grocy(true),
      "GET /api/products": [],
      "GET /api/grocy/search": [{ id: 1, name: "H-Milch" }],
      "POST /api/mappings": { pushed_receipt_ids: ["r1"] },
    })
    render(<MappingPage />, { wrapper: MemoryRouter })
    await waitFor(() => expect(screen.getByText("Milch")).toBeTruthy())

    fireEvent.click(screen.getByRole("button", { name: 'New Product for "Milch"' }))
    const save = screen.getByRole("button", { name: 'Save "Milch"' }) as HTMLButtonElement
    expect(save.disabled).toBe(true) // a Grocy choice is required first
    fireEvent.click(screen.getByRole("button", { name: "Pick in Grocy" }))
    fireEvent.change(screen.getByPlaceholderText(/search grocy products/i), { target: { value: "Milch" } })
    await waitFor(() => expect(screen.getByText("H-Milch")).toBeTruthy())
    fireEvent.click(screen.getByText("H-Milch"))
    fireEvent.click(save)

    await waitFor(() =>
      expect(postedBody("/api/mappings")).toEqual({
        retailer: "Kaufland",
        name: "Milch",
        product: { new_product: { name: "Milch" }, grocy: { kind: "existing", grocy_product_id: 1 } },
      }),
    )
  })

  it("answers an ambiguous line with one of its candidates", async () => {
    const bar = product({ id: "local-bar", name: "Milka 100 g", price_min: "0.69", price_max: "0.99", purchases: 4 })
    const maxx = product({ id: "local-maxx", name: "Milka Maxx", price_min: "2.77", price_max: "3.29", purchases: 3 })
    mockFetch({
      "GET /api/mappings/pending": [
        pending({
          ambiguous: [{
            receipt_id: "r1", index: 2, retailer: "Kaufland", name: "Milka Haselnuss", price: "1.99",
            purchased_at: "2026-11-02T10:00:00", candidates: [bar, maxx],
          }],
          count: 1,
        }),
        pending(),
      ],
      "GET /api/grocy/settings": grocy(false),
      "GET /api/products": [bar, maxx],
      "POST /api/mappings/lines": { pushed_receipt_ids: [] },
    })
    render(<MappingPage />, { wrapper: MemoryRouter })

    await waitFor(() => expect(screen.getByRole("button", { name: "Milka 100 g (0.69–0.99 EUR)" })).toBeTruthy())
    expect(screen.getByRole("button", { name: "Milka Maxx (2.77–3.29 EUR)" })).toBeTruthy()
    fireEvent.click(screen.getByRole("button", { name: "Milka Maxx (2.77–3.29 EUR)" }))

    await waitFor(() => expect(screen.queryByText("Milka Haselnuss")).toBeNull())
    expect(postedBody("/api/mappings/lines")).toEqual({ receipt_id: "r1", index: 2, product: { product_id: "local-maxx" } })
  })

  it("answers an ambiguous line with a new Product", async () => {
    mockFetch({
      "GET /api/mappings/pending": [
        pending({
          ambiguous: [{
            receipt_id: "r1", index: 0, retailer: "Kaufland", name: "Milka Haselnuss", price: "1.99",
            purchased_at: "2026-11-02T10:00:00", candidates: [],
          }],
          count: 1,
        }),
        pending(),
      ],
      "GET /api/grocy/settings": grocy(false),
      "GET /api/products": [],
      "POST /api/mappings/lines": { pushed_receipt_ids: [] },
    })
    render(<MappingPage />, { wrapper: MemoryRouter })
    await waitFor(() => expect(screen.getByText("Milka Haselnuss")).toBeTruthy())

    fireEvent.click(screen.getByRole("button", { name: 'New Product for "Milka Haselnuss"' }))
    fireEvent.change(screen.getByLabelText("Product name"), { target: { value: "Milka 200 g" } })
    fireEvent.click(screen.getByRole("button", { name: 'Save "Milka Haselnuss"' }))

    await waitFor(() =>
      expect(postedBody("/api/mappings/lines")).toEqual({
        receipt_id: "r1", index: 0, product: { new_product: { name: "Milka 200 g" } },
      }),
    )
  })

  const toffifee = (prices: string[]) =>
    pending({
      flagged: [{
        retailer: "Kaufland", name: "Toffifee", product_ids: [],
        purchases: prices.map((price, i) => ({
          receipt_id: `t${i}`, index: 0, purchased_at: "2026-11-01T10:00:00", price,
        })),
      }],
      count: 1,
    })

  it("splits a flagged name at a divider and previews each Product", async () => {
    mockFetch({
      "GET /api/mappings/pending": [toffifee(["0.99", "0.99", "4.79"]), pending()],
      "GET /api/grocy/settings": grocy(false),
      "GET /api/products": [],
      "POST /api/mappings/splits": { pushed_receipt_ids: [] },
    })
    render(<MappingPage />, { wrapper: MemoryRouter })
    await waitFor(() => expect(screen.getByText("Toffifee")).toBeTruthy())

    expect(screen.queryByRole("button", { name: "Divide between 0.99 and 4.79" })).toBeNull()
    fireEvent.click(screen.getByRole("button", { name: 'Split "Toffifee"' }))
    const save = screen.getByRole("button", { name: 'Save the split of "Toffifee"' }) as HTMLButtonElement
    expect(save.disabled).toBe(true)
    expect(screen.getByText("Place at least one divider.")).toBeTruthy()

    fireEvent.click(screen.getByRole("button", { name: "Divide between 0.99 and 4.79" }))
    expect(screen.getByText("Product 1: 2 purchases, 0.99 EUR")).toBeTruthy()
    expect(screen.getByText("Product 2: 1 purchase, 4.79 EUR")).toBeTruthy()
    expect(screen.getByText("Product 1 needs a name.")).toBeTruthy()
    fireEvent.change(screen.getByLabelText("Name of Product 1"), { target: { value: "Toffifee 125 g" } })
    fireEvent.change(screen.getByLabelText("Name of Product 2"), { target: { value: "Toffifee 4er" } })
    fireEvent.change(screen.getByLabelText("Product 2: pieces per pack"), { target: { value: "4" } })
    fireEvent.change(screen.getByLabelText("Product 2: size per piece"), { target: { value: "125" } })
    expect(screen.getByText("Product 2 needs a unit for its size, or leave the size empty.")).toBeTruthy()
    fireEvent.change(screen.getByLabelText("Product 2: unit"), { target: { value: "g" } })
    expect(save.disabled).toBe(false)
    fireEvent.click(save)

    await waitFor(() =>
      expect(postedBody("/api/mappings/splits")).toEqual({
        retailer: "Kaufland",
        name: "Toffifee",
        products: [
          { new_product: { name: "Toffifee 125 g" } },
          { new_product: { name: "Toffifee 4er", pack_count: 4, pack_size_value: "125", pack_size_unit: "g" } },
        ],
        boundaries: ["2.89"],
      }),
    )
  })

  it("cancelling a split goes back to the plain price list", async () => {
    mockFetch({
      "GET /api/mappings/pending": [toffifee(["0.99", "4.79"])],
      "GET /api/grocy/settings": grocy(false),
      "GET /api/products": [],
    })
    render(<MappingPage />, { wrapper: MemoryRouter })
    await waitFor(() => expect(screen.getByText("Toffifee")).toBeTruthy())

    fireEvent.click(screen.getByRole("button", { name: 'Split "Toffifee"' }))
    fireEvent.click(screen.getByRole("button", { name: "Divide between 0.99 and 4.79" }))
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }))

    expect(screen.queryByRole("button", { name: "Divide between 0.99 and 4.79" })).toBeNull()
    expect(screen.queryByLabelText("Name of Product 1")).toBeNull()
    fireEvent.click(screen.getByRole("button", { name: 'Split "Toffifee"' }))
    expect(screen.getByRole("button", { name: "Divide between 0.99 and 4.79" }).getAttribute("aria-pressed")).toBe("false")
  })

  it("saves a split Product with a count and no size", async () => {
    mockFetch({
      "GET /api/mappings/pending": [toffifee(["0.99", "4.69"]), pending()],
      "GET /api/grocy/settings": grocy(false),
      "GET /api/products": [],
      "POST /api/mappings/splits": { pushed_receipt_ids: [] },
    })
    render(<MappingPage />, { wrapper: MemoryRouter })
    await waitFor(() => expect(screen.getByText("Toffifee")).toBeTruthy())

    fireEvent.click(screen.getByRole("button", { name: 'Split "Toffifee"' }))
    fireEvent.click(screen.getByRole("button", { name: "Divide between 0.99 and 4.69" }))
    expect(screen.getByLabelText("Product 1: size per piece").getAttribute("placeholder")).toBe(
      "Size per piece (optional)",
    )
    fireEvent.change(screen.getByLabelText("Name of Product 1"), { target: { value: "Toffifee" } })
    fireEvent.change(screen.getByLabelText("Name of Product 2"), { target: { value: "Toffifee (4+1)" } })
    fireEvent.change(screen.getByLabelText("Product 2: pieces per pack"), { target: { value: "5" } })
    fireEvent.change(screen.getByLabelText("Product 1: size per piece"), { target: { value: "1" } })
    expect(screen.getByText("Product 1 needs a unit for its size, or leave the size empty.")).toBeTruthy()
    fireEvent.change(screen.getByLabelText("Product 1: size per piece"), { target: { value: "" } })
    fireEvent.click(screen.getByRole("button", { name: 'Save the split of "Toffifee"' }))

    await waitFor(() =>
      expect(postedBody("/api/mappings/splits")).toMatchObject({
        products: [
          { new_product: { name: "Toffifee" } },
          { new_product: { name: "Toffifee (4+1)", pack_count: 5 } },
        ],
      }),
    )
  })

  it("cancelling a Product form closes it and drops what was typed", async () => {
    mockFetch({
      "GET /api/mappings/pending": [MILCH, pending()],
      "GET /api/grocy/settings": grocy(false),
      "GET /api/products": [],
    })
    render(<MappingPage />, { wrapper: MemoryRouter })
    await waitFor(() => expect(screen.getByText("Milch")).toBeTruthy())

    fireEvent.click(screen.getByRole("button", { name: 'New Product for "Milch"' }))
    fireEvent.change(screen.getByLabelText("Product name"), { target: { value: "Butter" } })
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }))
    expect(screen.queryByRole("button", { name: 'Save "Milch"' })).toBeNull()

    fireEvent.click(screen.getByRole("button", { name: 'New Product for "Milch"' }))
    expect((screen.getByLabelText("Product name") as HTMLInputElement).value).toBe("Milch")

    fireEvent.click(screen.getByRole("button", { name: 'Existing Product for "Milch"' }))
    expect(screen.getByPlaceholderText("Search your Products...")).toBeTruthy()
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }))
    expect(screen.queryByPlaceholderText("Search your Products...")).toBeNull()
  })

  it("takes a size per piece with a comma", async () => {
    mockFetch({
      "GET /api/mappings/pending": [MILCH, pending()],
      "GET /api/grocy/settings": grocy(false),
      "GET /api/products": [],
      "POST /api/mappings": { pushed_receipt_ids: [] },
    })
    render(<MappingPage />, { wrapper: MemoryRouter })
    await waitFor(() => expect(screen.getByText("Milch")).toBeTruthy())

    fireEvent.click(screen.getByRole("button", { name: 'New Product for "Milch"' }))
    fireEvent.change(screen.getByLabelText("Size per piece"), { target: { value: "0,5" } })
    expect(screen.getByText("The Product needs a unit for its size, or leave the size empty.")).toBeTruthy()
    fireEvent.change(screen.getByLabelText("Unit"), { target: { value: "l" } })
    fireEvent.click(screen.getByRole("button", { name: 'Save "Milch"' }))

    await waitFor(() =>
      expect(postedBody("/api/mappings")).toMatchObject({
        product: { new_product: { name: "Milch", pack_size_value: "0.5", pack_size_unit: "l" } },
      }),
    )
  })

  it("shows the server's error and keeps the row", async () => {
    mockFetch(
      {
        "GET /api/mappings/pending": [MILCH],
        "GET /api/grocy/settings": grocy(false),
        "GET /api/products": [],
      },
      { "POST /api/mappings": "No receipts from Kaufland." },
    )
    render(<MappingPage />, { wrapper: MemoryRouter })
    await waitFor(() => expect(screen.getByText("Milch")).toBeTruthy())

    fireEvent.click(screen.getByRole("button", { name: '"Milch" is not a product' }))

    await waitFor(() => expect(screen.getByText("No receipts from Kaufland.")).toBeTruthy())
    expect(screen.getByText("Milch")).toBeTruthy()
  })

  it.each([
    ["Keep mine", "mine"],
    ["Take the catalog's", "catalog"],
  ])("answers a catalog conflict with %s", async (label, keep) => {
    mockFetch({
      "GET /api/mappings/pending": [TOFFIFEE_CONFLICT, pending()],
      "GET /api/grocy/settings": grocy(false),
      "GET /api/products": [],
      "POST /api/mappings/conflicts": { pushed_receipt_ids: [] },
    })
    render(<MappingPage />, { wrapper: MemoryRouter })
    await waitFor(() => expect(screen.getByText("Toffifee 375 g")).toBeTruthy())
    expect(screen.getByText("Toffifee 125 g")).toBeTruthy()

    fireEvent.click(screen.getByRole("button", { name: `${label} for "Toffifee"` }))

    await waitFor(() => expect(screen.queryByText("Toffifee 375 g")).toBeNull())
    expect(postedBody("/api/mappings/conflicts")).toEqual({ retailer: "Kaufland", name: "Toffifee", version: 2, keep })
  })
})
