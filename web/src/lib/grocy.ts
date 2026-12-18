import type { GrocyPendingReceipt, GrocyProduct, GrocyProductDefaults, GrocySettings } from "@/lib/types"

/** Receipts with failed Grocy pushes, and ready receipts never pushed.
 * Undecided names live on the Mapping page. */
export async function fetchPending(): Promise<GrocyPendingReceipt[]> {
  const res = await fetch("/api/grocy/pending")
  if (!res.ok) throw new Error("Could not load failed Grocy pushes.")
  return res.json()
}

export async function searchGrocyProducts(query: string): Promise<GrocyProduct[]> {
  const res = await fetch(`/api/grocy/search?q=${encodeURIComponent(query)}`)
  if (!res.ok) throw new Error("Could not search Grocy products.")
  return res.json()
}

export async function retryReceiptPush(receiptId: string): Promise<{ all_pushed: boolean }> {
  const res = await fetch(`/api/grocy/receipts/${receiptId}/retry`, { method: "POST" })
  const data = await res.json().catch(() => null)
  if (!res.ok) throw new Error(data?.detail ?? "Retry failed.")
  return data
}

export async function fetchGrocySettings(): Promise<GrocySettings> {
  const res = await fetch("/api/grocy/settings")
  if (!res.ok) throw new Error("Could not load Grocy settings.")
  return res.json()
}

export async function saveGrocyDefaults(defaults: GrocyProductDefaults): Promise<void> {
  const res = await fetch("/api/grocy/settings", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(defaults),
  })
  if (!res.ok) throw new Error("Could not save Grocy settings.")
}
