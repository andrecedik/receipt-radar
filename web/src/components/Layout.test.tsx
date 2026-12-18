// @vitest-environment jsdom
import { act, cleanup, render, screen, waitFor } from "@testing-library/react"
import { afterEach, describe, expect, it, vi } from "vitest"
import { MemoryRouter } from "react-router-dom"
import { Layout } from "./Layout"
import { MAPPINGS_CHANGED } from "@/lib/mapping"

vi.mock("@/components/CommandMenu", () => ({ CommandMenu: () => null }))
vi.mock("@/components/ThemeToggle", () => ({ ThemeToggle: () => null }))

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

function serveCounts(...counts: number[]) {
  const fetchMock = vi.fn()
  for (const count of counts) {
    fetchMock.mockResolvedValueOnce({
      ok: true,
      json: async () => ({ ambiguous: [], flagged: [], undecided: [], grocy_undecided: [], count }),
    })
  }
  vi.stubGlobal("fetch", fetchMock)
}

describe("Layout", () => {
  it("shows how many mapping decisions are waiting, and refreshes after one", async () => {
    serveCounts(3, 2)
    render(<Layout />, { wrapper: MemoryRouter })

    await waitFor(() => expect(screen.getByLabelText("3 to decide")).toBeTruthy())
    act(() => {
      window.dispatchEvent(new Event(MAPPINGS_CHANGED))
    })
    await waitFor(() => expect(screen.getByLabelText("2 to decide")).toBeTruthy())
  })

  it("shows no count without a server", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")))
    render(<Layout />, { wrapper: MemoryRouter })

    await waitFor(() => expect(fetch).toHaveBeenCalled())
    expect(screen.getByRole("link", { name: "Mapping" })).toBeTruthy()
    expect(screen.queryByLabelText(/to decide/)).toBeNull()
  })
})
