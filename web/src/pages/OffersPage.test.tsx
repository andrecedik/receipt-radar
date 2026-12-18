// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { OffersPage } from "./OffersPage"
import type { JudgedOffer, OffersState, OfferSummary } from "@/lib/offers"
import { describeVerdict, verdictRank } from "@/lib/offers"

afterEach(cleanup)

beforeEach(() => {
  vi.unstubAllGlobals()
})

const WAGNER: OfferSummary = {
  number: "00809040",
  title: "ORIGINAL WAGNER",
  subtitle: "Die Backfrische oder Big City Pizza",
  unit: "je 310 - 440-g-Packg.",
  price: "1.99",
  card_price: "1.66",
  sales_from: "2026-12-14",
  sales_to: "2026-12-19",
}

const MERCI: OfferSummary = { ...WAGNER, number: "02502581", title: "MERCI", subtitle: "Vielfalt", card_price: null, price: "2.99" }

function judged(offer: OfferSummary, delta: number | null, overrides: Partial<JudgedOffer["verdicts"][0]> = {}): JudgedOffer {
  return {
    ...offer,
    verdicts: [
      {
        product_key: `local-${offer.number}`,
        product_name: `${offer.title} product`,
        purchases: 3,
        compared_price: offer.card_price ?? offer.price,
        with_card: offer.card_price !== null,
        per_unit: null,
        comparable: true,
        verdict:
          delta === null
            ? null
            : { label: delta <= -5 ? "genuine" : delta < 5 ? "marginal" : "worse_than_usual", median_price: "1.79", percent_delta: delta, observation_count: 3 },
        ...overrides,
      },
    ],
  }
}

function state(overrides: Partial<OffersState> = {}): OffersState {
  return {
    store_number: "7930",
    fetched_at: "2026-12-18T09:30:00",
    loyalty_card: { setting: "detected", detected: true, active: true },
    periods: [],
    to_confirm: [],
    ...overrides,
  }
}

/** Serves each route's answers in turn (the last one repeats); a string answer is a failure. */
function mockApi(routes: Record<string, (OffersState | string)[]>) {
  const served = new Map<string, number>()
  const fetchMock = vi.fn((url: string, init?: RequestInit) => {
    const key = `${init?.method ?? "GET"} ${url}`
    const answers = routes[key]
    if (!answers) throw new Error(`Unmocked fetch: ${key}`)
    const n = served.get(key) ?? 0
    served.set(key, n + 1)
    const answer = answers[Math.min(n, answers.length - 1)]
    if (typeof answer === "string") return Promise.resolve({ ok: false, json: async () => ({ detail: answer }) })
    return Promise.resolve({ ok: true, json: async () => answer })
  })
  vi.stubGlobal("fetch", fetchMock)
  return fetchMock
}

function sentBody(fetchMock: ReturnType<typeof mockApi>, method: string, url: string): unknown {
  const call = fetchMock.mock.calls.find(([u, init]) => u === url && init?.method === method)
  return call ? JSON.parse(String(call[1]?.body)) : undefined
}

describe("OffersPage", () => {
  it("shows judged offers by sales period, best first", async () => {
    mockApi({
      "GET /api/offers": [
        state({ periods: [{ sales_from: "2026-12-14", sales_to: "2026-12-19", offers: [judged(WAGNER, 12), judged(MERCI, -35)] }] }),
      ],
    })
    render(<OffersPage />)

    await screen.findByText("14 Dec 2026 – 19 Dec 2026")
    const names = screen.getAllByText(/ product$/).map((el) => el.textContent)
    expect(names).toEqual(["MERCI product", "ORIGINAL WAGNER product"])
    expect(screen.getByText(/35% below usual \(usually 1.79 €\)/)).toBeTruthy()
    expect(screen.getByText(/12% above usual/).textContent).toContain("card price")
  })

  it("asks which Products an offer covers and sends the chosen ones", async () => {
    const after = state({ periods: [{ sales_from: "2026-12-14", sales_to: "2026-12-19", offers: [judged(WAGNER, -8)] }] })
    const fetchMock = mockApi({
      "GET /api/offers": [
        state({
          to_confirm: [
            {
              offer: WAGNER,
              candidates: [
                { key: "local-1", name: "Wagner Big City", purchases: 3 },
                { key: "implicit:Kaufland:Wagner Backfr.", name: "Wagner Backfr.", purchases: 1 },
              ],
            },
          ],
        }),
      ],
      "POST /api/offers/confirmations": [after],
    })
    render(<OffersPage />)

    const confirm = await screen.findByRole("button", { name: 'Confirm the chosen Products for "ORIGINAL WAGNER Die Backfrische oder Big City Pizza"' })
    expect((confirm as HTMLButtonElement).disabled).toBe(true)
    fireEvent.click(screen.getByLabelText(/Wagner Big City/))
    fireEvent.click(confirm)

    await screen.findByText(/8% below usual/)
    expect(sentBody(fetchMock, "POST", "/api/offers/confirmations")).toEqual({ number: "00809040", product_keys: ["local-1"] })
    expect(screen.queryByText("Is this one of yours?")).toBeNull()
  })

  it("answers none of mine with an empty list", async () => {
    const fetchMock = mockApi({
      "GET /api/offers": [state({ to_confirm: [{ offer: MERCI, candidates: [{ key: "local-2", name: "Merci", purchases: 2 }] }] })],
      "POST /api/offers/confirmations": [state()],
    })
    render(<OffersPage />)

    fireEvent.click(await screen.findByRole("button", { name: '"MERCI Vielfalt" is none of mine' }))

    await waitFor(() => expect(sentBody(fetchMock, "POST", "/api/offers/confirmations")).toEqual({ number: "02502581", product_keys: [] }))
  })

  it("keeps the last offers and offers a retry when fetching fails", async () => {
    const fresh = state({ fetched_at: "2026-12-18T10:00:00" })
    mockApi({
      "GET /api/offers": [state({ periods: [{ sales_from: "2026-12-14", sales_to: "2026-12-19", offers: [judged(MERCI, -35)] }] })],
      "POST /api/offers/fetch": ["Could not load Kaufland's offers: 503", fresh],
    })
    render(<OffersPage />)

    fireEvent.click(await screen.findByRole("button", { name: "Fetch now" }))

    await screen.findByText("Could not load Kaufland's offers: 503")
    expect(screen.getByText("Showing the offers fetched last.")).toBeTruthy()
    expect(screen.getByText("MERCI product")).toBeTruthy()

    fireEvent.click(screen.getByRole("button", { name: "Retry" }))
    await screen.findByText(/fetched 18 Dec 2026, 10:00/)
    expect(screen.queryByText("Could not load Kaufland's offers: 503")).toBeNull()
  })

  it("explains that a receipt is needed before there is a store", async () => {
    mockApi({ "GET /api/offers": [state({ store_number: null, fetched_at: null })] })
    render(<OffersPage />)

    await screen.findByText(/Upload a Kaufland receipt first/)
    expect((screen.getByRole("button", { name: "Fetch now" }) as HTMLButtonElement).disabled).toBe(true)
  })

  it("keeps confirmations and the card setting locked until a fetch is back", async () => {
    let answerFetch: (s: OffersState) => void = () => {}
    const toConfirm = [{ offer: MERCI, candidates: [{ key: "local-2", name: "Merci", purchases: 2 }] }]
    vi.stubGlobal(
      "fetch",
      vi.fn((url: string, init?: RequestInit) => {
        if (init?.method === "POST" && url === "/api/offers/fetch")
          return new Promise((resolve) => {
            answerFetch = (s) => resolve({ ok: true, json: async () => s })
          })
        return Promise.resolve({ ok: true, json: async () => state({ to_confirm: toConfirm }) })
      }),
    )
    render(<OffersPage />)

    const noneOfMine = (await screen.findByRole("button", { name: '"MERCI Vielfalt" is none of mine' })) as HTMLButtonElement
    fireEvent.click(screen.getByRole("button", { name: "Fetch now" }))
    expect(noneOfMine.disabled).toBe(true)
    expect((screen.getByRole("button", { name: "I don't have one" }) as HTMLButtonElement).disabled).toBe(true)

    answerFetch(state({ fetched_at: "2026-12-18T10:00:00", to_confirm: toConfirm }))
    await screen.findByText(/fetched 18 Dec 2026, 10:00/)
    expect(noneOfMine.disabled).toBe(false)
  })

  it("saves the card setting", async () => {
    const fetchMock = mockApi({
      "GET /api/offers": [state()],
      "PUT /api/offers/loyalty-card": [state({ loyalty_card: { setting: "no", detected: true, active: false } })],
    })
    render(<OffersPage />)

    fireEvent.click(await screen.findByRole("button", { name: "I don't have one" }))

    await screen.findByText("Offers are judged on their regular price.")
    expect(sentBody(fetchMock, "PUT", "/api/offers/loyalty-card")).toEqual({ setting: "no" })
    expect(screen.getByRole("button", { name: "I don't have one" }).getAttribute("aria-pressed")).toBe("true")
  })
})

describe("offer verdict text", () => {
  it("says why there is no verdict", () => {
    const [few] = judged(MERCI, null, { purchases: 1 }).verdicts
    const [other] = judged(MERCI, null, { comparable: false }).verdicts
    expect(describeVerdict(few)).toBe("Bought 1× here, too few to judge")
    expect(describeVerdict(other)).toBe("Other pack size, not comparable")
  })

  it("does not call a price at or above the usual one a discount", () => {
    expect(describeVerdict(judged(MERCI, -3).verdicts[0])).toBe("Only 3% off (usually 1.79 €)")
    expect(describeVerdict(judged(MERCI, 3).verdicts[0])).toBe("3% above usual (usually 1.79 €)")
    expect(describeVerdict(judged(MERCI, 0.2).verdicts[0])).toBe("About the usual price (usually 1.79 €)")
  })

  it("ranks offers without a verdict last", () => {
    expect(verdictRank(judged(MERCI, null))).toBeGreaterThan(verdictRank(judged(MERCI, 20)))
  })
})
