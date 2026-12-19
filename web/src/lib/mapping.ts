// Client for the Product Mapping API (server.py's /api/mappings and
// /api/products routes). See CONTEXT.md's Product, Product Mapping,
// Non-Product Line and Price Band terms.

export interface ProductSummary {
  id: string
  name: string
  pack_count: number
  pack_size_value: string | null
  pack_size_unit: PackUnit | null
  ean: string | null
  grocy_product_id: number | null
  not_in_grocy: boolean
  origin: string
  price_min: string | null
  price_max: string | null
  purchases: number
  names?: { retailer: string; name: string }[]
}

export interface AmbiguousLine {
  receipt_id: string
  index: number
  retailer: string
  name: string
  price: string
  purchased_at: string
  candidates: ProductSummary[]
}

export interface FlaggedName {
  retailer: string
  name: string
  product_ids: string[]
  purchases: { receipt_id: string; index: number; purchased_at: string; price: string }[]
}

export interface UndecidedName {
  retailer: string
  name: string
  purchases: number
  last_price: string
}

/** One side of a catalog conflict: what a receipt name maps to. */
export interface ConflictSide<P extends ProductSummary = ProductSummary> {
  non_product: boolean
  products: P[]
}

/** A name the user decided one way and the Product Catalog maps another. */
export interface CatalogConflict {
  retailer: string
  name: string
  version: number
  mine: ConflictSide
  catalog: ConflictSide<ProductSummary & { band: { min: string; max: string } | null }>
}

export interface PendingMappings {
  ambiguous: AmbiguousLine[]
  flagged: FlaggedName[]
  undecided: UndecidedName[]
  grocy_undecided: ProductSummary[]
  conflicts: CatalogConflict[]
  count: number
}

/** A Product's Grocy link, chosen together with a decision. */
export type GrocyChoice =
  | { kind: "existing"; grocy_product_id: number; label: string }
  | { kind: "create"; name?: string }
  | { kind: "not_in_grocy" }

/** The units a piece's size can have (see docs/catalog-format.md). */
export const PACK_UNITS = ["g", "kg", "ml", "l"] as const
export type PackUnit = (typeof PACK_UNITS)[number]

export interface NewProduct {
  name: string
  pack_count?: number
  pack_size_value?: string
  pack_size_unit?: PackUnit
}

export interface ProductChoice {
  product_id?: string
  new_product?: NewProduct
  grocy?: GrocyChoice
}

export interface DecisionResult {
  pushed_receipt_ids: string[]
}

/** Fired after any mapping change, so the nav's pending count refreshes. */
export const MAPPINGS_CHANGED = "receipt-radar:mappings-changed"

async function send<T>(method: string, url: string, body: unknown, fallback: string): Promise<T> {
  const res = await fetch(url, {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  })
  const data = await res.json().catch(() => null)
  if (!res.ok) throw new Error(data?.detail ?? fallback)
  window.dispatchEvent(new Event(MAPPINGS_CHANGED))
  return data as T
}

function wireGrocy(choice: GrocyChoice | undefined) {
  if (!choice) return undefined
  if (choice.kind === "existing") return { kind: "existing", grocy_product_id: choice.grocy_product_id }
  return choice
}

function wireProduct(choice: ProductChoice) {
  return { ...choice, grocy: wireGrocy(choice.grocy) }
}

export async function fetchPendingMappings(): Promise<PendingMappings> {
  const res = await fetch("/api/mappings/pending")
  if (!res.ok) throw new Error("Could not load pending mappings.")
  return res.json()
}

export async function fetchProducts(): Promise<ProductSummary[]> {
  const res = await fetch("/api/products")
  if (!res.ok) throw new Error("Could not load Products.")
  return res.json()
}

export function decideName(
  retailer: string,
  name: string,
  decision: { product: ProductChoice } | { non_product: true },
): Promise<DecisionResult> {
  const body =
    "product" in decision
      ? { retailer, name, product: wireProduct(decision.product) }
      : { retailer, name, non_product: true }
  return send("POST", "/api/mappings", body, "Could not save the decision.")
}

export function answerLine(receiptId: string, index: number, product: ProductChoice): Promise<DecisionResult> {
  return send(
    "POST",
    "/api/mappings/lines",
    { receipt_id: receiptId, index, product: wireProduct(product) },
    "Could not save the answer.",
  )
}

export function splitName(
  retailer: string,
  name: string,
  products: ProductChoice[],
  boundaries: string[],
): Promise<DecisionResult> {
  return send(
    "POST",
    "/api/mappings/splits",
    { retailer, name, products: products.map(wireProduct), boundaries },
    "Could not split the name.",
  )
}

export function confirmSingle(retailer: string, name: string): Promise<DecisionResult> {
  return send("POST", "/api/mappings/splits", { retailer, name, confirm_single: true }, "Could not save the review.")
}

export function answerConflict(conflict: CatalogConflict, keep: "mine" | "catalog"): Promise<DecisionResult> {
  return send(
    "POST",
    "/api/mappings/conflicts",
    { retailer: conflict.retailer, name: conflict.name, version: conflict.version, keep },
    "Could not save the choice.",
  )
}

export function setGrocyLink(productId: string, choice: GrocyChoice): Promise<DecisionResult> {
  return send(
    "PUT",
    `/api/products/${encodeURIComponent(productId)}/grocy-link`,
    wireGrocy(choice),
    "Could not save the Grocy link.",
  )
}

export interface SplitSegment {
  count: number
  min: number
  max: number
}

/** The distinct past prices of a name, cheapest first, with how often each
 * was paid -- the rows a split divider sits between. */
export function priceRows(prices: string[]): { price: number; count: number }[] {
  const counts = new Map<number, number>()
  for (const p of prices) counts.set(Number(p), (counts.get(Number(p)) ?? 0) + 1)
  return Array.from(counts.entries())
    .map(([price, count]) => ({ price, count }))
    .sort((a, b) => a.price - b.price)
}

/** A divider after row i puts the boundary halfway between that row's price
 * and the next one, so a small price change later still lands on the same
 * side. Prices one cent apart get a half-cent boundary: rounded to cents it
 * would equal the lower price, which the server files above the boundary. */
export function boundariesFor(rows: { price: number }[], dividers: number[]): string[] {
  return [...dividers]
    .sort((a, b) => a - b)
    .map((i) => {
      const mid = (rows[i].price + rows[i + 1].price) / 2
      const halfCent = mid.toFixed(3)
      return halfCent.endsWith("0") ? mid.toFixed(2) : halfCent
    })
}

/** What each resulting Product would cover: purchase count and price range. */
export function previewSplit(rows: { price: number; count: number }[], dividers: number[]): SplitSegment[] {
  const cuts = [...dividers].sort((a, b) => a - b)
  const segments: SplitSegment[] = []
  let start = 0
  for (const end of [...cuts.map((d) => d + 1), rows.length]) {
    const slice = rows.slice(start, end)
    segments.push({
      count: slice.reduce((n, r) => n + r.count, 0),
      min: slice[0].price,
      max: slice[slice.length - 1].price,
    })
    start = end
  }
  return segments
}
