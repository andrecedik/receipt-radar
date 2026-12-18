// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { MemoryRouter } from "react-router-dom"
import { GrocyPage } from "./GrocyPage"
import type { GrocyPendingReceipt } from "@/lib/types"

afterEach(cleanup)

function pending(overrides: Partial<GrocyPendingReceipt> = {}): GrocyPendingReceipt {
  return {
    receipt_id: "r1",
    purchased_at: "2026-08-27T10:00:00",
    store_name: "Kaufland",
    total: "2.00",
    currency: "EUR",
    failed: [{ index: 0, name: "Milch", error: "Grocy unreachable" }],
    ready_to_push: false,
    ...overrides,
  }
}

function mockFetch(routes: Record<string, unknown>) {
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string, init?: RequestInit) => {
      const key = `${init?.method ?? "GET"} ${url.split("?")[0]}`
      const body = routes[key]
      if (body === undefined) throw new Error(`Unmocked fetch: ${key}`)
      return Promise.resolve({ ok: true, json: async () => body })
    }),
  )
}

beforeEach(() => {
  vi.unstubAllGlobals()
})

describe("GrocyPage", () => {
  it("lists a failed push for a receipt", async () => {
    mockFetch({ "GET /api/grocy/pending": [pending()] })
    render(<GrocyPage />, { wrapper: MemoryRouter })

    await waitFor(() => expect(screen.getByText("Milch")).toBeTruthy())
    expect(screen.getByText(/Kaufland/)).toBeTruthy()
  })

  it("re-fetches pending items when Refresh is clicked", async () => {
    mockFetch({ "GET /api/grocy/pending": [pending()] })
    render(<GrocyPage />, { wrapper: MemoryRouter })
    await waitFor(() => expect(screen.getByText("Milch")).toBeTruthy())

    const fetchMock = fetch as ReturnType<typeof vi.fn>
    fetchMock.mockClear()
    fetchMock.mockResolvedValueOnce({ ok: true, json: async () => [] })
    fireEvent.click(screen.getByRole("button", { name: /refresh/i }))

    await waitFor(() => expect(screen.getByText(/no failed pushes/i)).toBeTruthy())
    expect(fetch).toHaveBeenCalledWith("/api/grocy/pending")
  })

  it("shows a retry button for a failed item and calls the retry endpoint", async () => {
    mockFetch({
      "GET /api/grocy/pending": [
        pending(),
      ],
      "POST /api/grocy/receipts/r1/retry": { all_pushed: true },
    })
    render(<GrocyPage />, { wrapper: MemoryRouter })

    await waitFor(() => expect(screen.getByText(/grocy unreachable/i)).toBeTruthy())
    fireEvent.click(screen.getByRole("button", { name: /retry/i }))

    await waitFor(() =>
      expect(fetch).toHaveBeenCalledWith("/api/grocy/receipts/r1/retry", expect.objectContaining({ method: "POST" })),
    )
  })

  it("pushes a ready receipt only when asked", async () => {
    mockFetch({
      "GET /api/grocy/pending": [pending({ failed: [], ready_to_push: true })],
      "POST /api/grocy/receipts/r1/retry": { all_pushed: true },
    })
    render(<GrocyPage />, { wrapper: MemoryRouter })

    const button = await screen.findByRole("button", { name: /push to grocy/i })
    expect(fetch).not.toHaveBeenCalledWith("/api/grocy/receipts/r1/retry", expect.anything())
    fireEvent.click(button)

    await waitFor(() =>
      expect(fetch).toHaveBeenCalledWith("/api/grocy/receipts/r1/retry", expect.objectContaining({ method: "POST" })),
    )
  })

  it("shows the server's error message when a retry fails", async () => {
    mockFetch({
      "GET /api/grocy/pending": [
        pending(),
      ],
    })
    render(<GrocyPage />, { wrapper: MemoryRouter })
    await waitFor(() => expect(screen.getByText(/grocy unreachable/i)).toBeTruthy())

    const fetchMock = fetch as ReturnType<typeof vi.fn>
    fetchMock.mockResolvedValueOnce({
      ok: false,
      json: async () => ({ detail: "Receipt is not fully mapped yet." }),
    })
    fireEvent.click(screen.getByRole("button", { name: /retry/i }))

    await waitFor(() => expect(screen.getByText("Receipt is not fully mapped yet.")).toBeTruthy())
  })
})
