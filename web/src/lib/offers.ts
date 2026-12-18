// Client for the Offers API (server.py's /api/offers routes). See
// CONTEXT.md's Offer, Offer Coverage and Loyalty Card terms.

export interface OfferSummary {
  number: string
  title: string
  subtitle: string
  unit: string
  price: string
  card_price: string | null
  sales_from: string
  sales_to: string
}

export interface OfferVerdict {
  product_key: string
  product_name: string
  purchases: number
  compared_price: string
  with_card: boolean
  per_unit: string | null
  comparable: boolean
  verdict: {
    label: "genuine" | "marginal" | "worse_than_usual"
    median_price: string
    percent_delta: number
    observation_count: number
  } | null
}

export interface JudgedOffer extends OfferSummary {
  verdicts: OfferVerdict[]
}

export interface OfferToConfirm {
  offer: OfferSummary
  candidates: { key: string; name: string; purchases: number }[]
}

export type CardSetting = "detected" | "yes" | "no"

export interface OffersState {
  store_number: string | null
  fetched_at: string | null
  loyalty_card: { setting: CardSetting; detected: boolean; active: boolean }
  periods: { sales_from: string; sales_to: string; offers: JudgedOffer[] }[]
  to_confirm: OfferToConfirm[]
}

async function call(method: string, url: string, body: unknown, fallback: string): Promise<OffersState> {
  const res = await fetch(url, {
    method,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  const data = await res.json().catch(() => null)
  if (!res.ok) throw new Error(data?.detail ?? fallback)
  return data as OffersState
}

export function fetchOffersState(): Promise<OffersState> {
  return call("GET", "/api/offers", undefined, "Could not load the offers.")
}

export function fetchNow(): Promise<OffersState> {
  return call("POST", "/api/offers/fetch", undefined, "Could not fetch Kaufland's offers.")
}

/** The Products the offer covers; an empty list means none of mine. */
export function confirmOffer(number: string, productKeys: string[]): Promise<OffersState> {
  return call("POST", "/api/offers/confirmations", { number, product_keys: productKeys }, "Could not save the answer.")
}

export function setCardSetting(setting: CardSetting): Promise<OffersState> {
  return call("PUT", "/api/offers/loyalty-card", { setting }, "Could not save the card setting.")
}

/** The best verdict first, then offers without any verdict last. */
export function verdictRank(offer: JudgedOffer): number {
  const deltas = offer.verdicts.flatMap((v) => (v.verdict ? [v.verdict.percent_delta] : []))
  return deltas.length ? Math.min(...deltas) : Number.POSITIVE_INFINITY
}

export function describeVerdict(v: OfferVerdict): string {
  if (!v.comparable) return "Other pack size, not comparable"
  if (!v.verdict) return `Bought ${v.purchases}× here, too few to judge`
  const pct = Math.round(Math.abs(v.verdict.percent_delta))
  const usual = `usually ${v.verdict.median_price} €`
  if (v.verdict.label === "genuine") return `${pct}% below usual (${usual})`
  if (v.verdict.label === "worse_than_usual") return `${pct}% above usual (${usual})`
  if (pct === 0) return `About the usual price (${usual})`
  if (v.verdict.percent_delta < 0) return `Only ${pct}% off (${usual})`
  return `${pct}% above usual (${usual})`
}
