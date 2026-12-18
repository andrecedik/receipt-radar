import { LoaderCircle, RefreshCw } from "lucide-react"
import { useEffect, useRef, useState } from "react"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { fmtDate, fmtDateTime } from "@/lib/format"
import {
  type CardSetting,
  confirmOffer,
  describeVerdict,
  fetchNow,
  fetchOffersState,
  type JudgedOffer,
  type OffersState,
  type OfferSummary,
  type OfferToConfirm,
  setCardSetting,
  verdictRank,
} from "@/lib/offers"
import { verdictDotClass } from "@/lib/receipts"
import { cn } from "@/lib/utils"

function errorText(err: unknown, fallback: string): string {
  return err instanceof Error ? err.message : fallback
}

function OfferHeading({ offer }: { offer: OfferSummary }) {
  return (
    <div className="flex flex-wrap items-baseline justify-between gap-2">
      <div>
        <span className="font-medium">{offer.title || offer.subtitle}</span>
        {offer.title && <span className="text-muted-foreground"> {offer.subtitle}</span>}
        <div className="text-xs text-muted-foreground">{offer.unit}</div>
      </div>
      <div className="text-right tabular-nums">
        <span className="font-medium">{offer.price} €</span>
        {offer.card_price && <div className="text-xs text-muted-foreground">with card {offer.card_price} €</div>}
      </div>
    </div>
  )
}

function JudgedRow({ offer }: { offer: JudgedOffer }) {
  return (
    <div className="flex flex-col gap-2 border-b pb-3 last:border-b-0 last:pb-0">
      <OfferHeading offer={offer} />
      <ul className="flex flex-col gap-1 text-sm">
        {offer.verdicts.map((v) => (
          <li key={v.product_key} className="flex flex-wrap items-center gap-2">
            <span>{v.product_name}</span>
            {v.per_unit && (
              <span className="text-muted-foreground tabular-nums">
                {v.compared_price} € per {v.per_unit}
              </span>
            )}
            <Badge variant="outline">
              {v.verdict && (
                <span aria-hidden="true" className={cn("size-1.5 rounded-full", verdictDotClass(v.verdict.label))} />
              )}
              {describeVerdict(v)}
              {v.with_card && " · card price"}
            </Badge>
          </li>
        ))}
      </ul>
    </div>
  )
}

function ConfirmRow({ item, locked, onAnswer }: {
  item: OfferToConfirm
  locked: boolean
  onAnswer: (keys: string[]) => Promise<void>
}) {
  const [chosen, setChosen] = useState<Set<string>>(new Set())
  const [pending, setPending] = useState(false)
  const busy = pending || locked
  const [error, setError] = useState<string | null>(null)
  const label = `${item.offer.title} ${item.offer.subtitle}`.trim()

  const answer = (keys: string[]) => {
    setPending(true)
    setError(null)
    onAnswer(keys)
      .catch((err) => setError(errorText(err, "Could not save the answer.")))
      .finally(() => setPending(false))
  }

  const toggle = (key: string) =>
    setChosen((prev) => {
      const next = new Set(prev)
      if (next.has(key)) next.delete(key)
      else next.add(key)
      return next
    })

  return (
    <div className="flex flex-col gap-2 border-b pb-3 last:border-b-0 last:pb-0">
      <OfferHeading offer={item.offer} />
      <fieldset className="flex flex-col gap-1 text-sm" aria-label={`Products covered by "${label}"`}>
        {item.candidates.map((c) => (
          <label key={c.key} className="flex items-center gap-2">
            <input type="checkbox" checked={chosen.has(c.key)} onChange={() => toggle(c.key)} disabled={busy} />
            {c.name}
            <span className="text-muted-foreground">bought {c.purchases}×</span>
          </label>
        ))}
      </fieldset>
      <div className="flex flex-wrap gap-2">
        <Button
          size="sm"
          aria-label={`Confirm the chosen Products for "${label}"`}
          disabled={busy || chosen.size === 0}
          onClick={() => answer([...chosen])}
        >
          Confirm
        </Button>
        <Button
          size="sm"
          variant="outline"
          aria-label={`"${label}" is none of mine`}
          disabled={busy}
          onClick={() => answer([])}
        >
          None of mine
        </Button>
      </div>
      {error && <p className="text-sm text-destructive">{error}</p>}
    </div>
  )
}

const CARD_CHOICES: { value: CardSetting; label: string }[] = [
  { value: "detected", label: "From my receipts" },
  { value: "yes", label: "I have one" },
  { value: "no", label: "I don't have one" },
]

function CardSettingRow({ state, locked, onChange }: {
  state: OffersState
  locked: boolean
  onChange: (s: CardSetting) => Promise<void>
}) {
  const { setting, detected, active } = state.loyalty_card
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<string | null>(null)
  return (
    <div className="flex flex-col gap-2 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <span>Kaufland Card:</span>
        {CARD_CHOICES.map((c) => (
          <Button
            key={c.value}
            size="sm"
            variant={setting === c.value ? "default" : "outline"}
            aria-pressed={setting === c.value}
            disabled={pending || locked}
            onClick={() => {
              setPending(true)
              setError(null)
              onChange(c.value)
                .catch((err) => setError(errorText(err, "Could not save the card setting.")))
                .finally(() => setPending(false))
            }}
          >
            {c.label}
          </Button>
        ))}
      </div>
      <p className="text-muted-foreground">
        {active ? "Offers are judged on their card price where they have one." : "Offers are judged on their regular price."}
        {setting === "detected" && (detected ? " Your receipts show card discounts." : " Your receipts show no card discounts.")}
      </p>
      {error && <p className="text-destructive">{error}</p>}
    </div>
  )
}

export function OffersPage() {
  const [state, setState] = useState<OffersState | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [fetching, setFetching] = useState(false)
  const [fetchError, setFetchError] = useState<string | null>(null)

  const latestRequest = useRef(0)
  const applyIfLatest = (request: Promise<OffersState>): Promise<void> => {
    const id = ++latestRequest.current
    return request.then((s) => {
      if (id === latestRequest.current) setState(s)
    })
  }

  useEffect(() => {
    applyIfLatest(fetchOffersState()).catch((err) => setLoadError(errorText(err, "Could not load the offers.")))
  }, [])

  const runFetch = () => {
    setFetching(true)
    setFetchError(null)
    applyIfLatest(fetchNow())
      .catch((err) => setFetchError(errorText(err, "Could not fetch Kaufland's offers.")))
      .finally(() => setFetching(false))
  }

  if (loadError) return <p className="text-sm text-destructive">{loadError}</p>
  if (!state) return null

  return (
    <div className="flex flex-col gap-4">
      <Card>
        <CardContent className="flex flex-col gap-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-sm text-muted-foreground">
              {state.store_number === null
                ? "Upload a Kaufland receipt first: the offers are fetched for the store on your newest one."
                : state.fetched_at
                  ? `Offers of store ${state.store_number}, fetched ${fmtDateTime(state.fetched_at)}.`
                  : `No offers fetched yet for store ${state.store_number}.`}
            </p>
            <Button size="sm" variant="outline" onClick={runFetch} disabled={fetching || state.store_number === null}>
              {fetching ? <LoaderCircle className="animate-spin" /> : <RefreshCw />}
              {fetching ? "Fetching…" : "Fetch now"}
            </Button>
          </div>
          {fetchError && (
            <div className="flex flex-wrap items-center gap-2 text-sm text-destructive">
              <span>{fetchError}</span>
              {state.fetched_at && <span className="text-muted-foreground">Showing the offers fetched last.</span>}
              <Button size="sm" variant="outline" onClick={runFetch} disabled={fetching}>
                Retry
              </Button>
            </div>
          )}
          <CardSettingRow state={state} locked={fetching} onChange={(s) => applyIfLatest(setCardSetting(s))} />
        </CardContent>
      </Card>

      {state.periods.map((period) => (
        <Card key={`${period.sales_from}:${period.sales_to}`}>
          <CardHeader>
            <CardTitle>
              {fmtDate(period.sales_from)} – {fmtDate(period.sales_to)}
            </CardTitle>
          </CardHeader>
          <CardContent className="flex flex-col gap-3">
            {[...period.offers]
              .sort((a, b) => verdictRank(a) - verdictRank(b))
              .map((offer) => (
                <JudgedRow key={offer.number} offer={offer} />
              ))}
          </CardContent>
        </Card>
      ))}

      {state.to_confirm.length > 0 && (
        <Card>
          <CardHeader>
            <CardTitle>Is this one of yours?</CardTitle>
            <p className="text-sm text-muted-foreground">
              Offers whose name matches something you bought. Confirm once which Products an offer covers.
            </p>
          </CardHeader>
          <CardContent className="flex flex-col gap-3">
            {state.to_confirm.map((item) => (
              <ConfirmRow
                key={item.offer.number}
                item={item}
                locked={fetching}
                onAnswer={(keys) => applyIfLatest(confirmOffer(item.offer.number, keys))}
              />
            ))}
          </CardContent>
        </Card>
      )}

      {state.fetched_at && state.periods.length === 0 && state.to_confirm.length === 0 && (
        <p className="text-sm text-muted-foreground">None of these offers is for something you buy at this store.</p>
      )}
    </div>
  )
}
