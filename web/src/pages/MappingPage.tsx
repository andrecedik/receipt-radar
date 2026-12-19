import { LoaderCircle, RefreshCw } from "lucide-react"
import { useCallback, useEffect, useRef, useState } from "react"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import {
  Command,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList,
} from "@/components/ui/command"
import { Input } from "@/components/ui/input"
import { fmtDateTime } from "@/lib/format"
import { fetchGrocySettings, searchGrocyProducts } from "@/lib/grocy"
import {
  answerConflict,
  answerLine,
  boundariesFor,
  confirmSingle,
  decideName,
  fetchPendingMappings,
  fetchProducts,
  PACK_UNITS,
  previewSplit,
  priceRows,
  setGrocyLink,
  splitName,
  type AmbiguousLine,
  type CatalogConflict,
  type ConflictSide,
  type FlaggedName,
  type GrocyChoice,
  type PackUnit,
  type PendingMappings,
  type ProductChoice,
  type ProductSummary,
  type UndecidedName,
} from "@/lib/mapping"
import { fmtMoney, fmtPackSize, fmtPriceRange } from "@/lib/receipts"
import type { GrocyProduct } from "@/lib/types"

/** Shared by every row: what the page knows about Products and Grocy. */
interface PageContext {
  products: ProductSummary[]
  grocyConnected: boolean
  onDone: () => Promise<void>
}

function errorText(err: unknown, fallback: string): string {
  return err instanceof Error ? err.message : fallback
}

/** Runs one request for a row, tracking busy state and the server's error. */
function useAction(onDone: () => Promise<void>) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const run = async (action: () => Promise<unknown>) => {
    setBusy(true)
    setError(null)
    try {
      await action()
      // Stay busy until the reload has replaced this row, or a second click
      // would send the same decision again.
      await onDone()
    } catch (err) {
      setError(errorText(err, "Something went wrong."))
    } finally {
      setBusy(false)
    }
  }
  return { busy, error, run }
}

function productLabel(p: ProductSummary): string {
  const packSize = fmtPackSize(p.pack_size_value, p.pack_size_unit, p.pack_count)
  const pack = packSize ? ` ${packSize}` : ""
  const range =
    p.price_min !== null && p.price_max !== null
      ? ` (${fmtPriceRange(Number(p.price_min), Number(p.price_max))})`
      : ""
  return `${p.name}${pack}${range}`
}

function grocyLabel(choice: GrocyChoice): string {
  if (choice.kind === "existing") return `Grocy: ${choice.label}`
  if (choice.kind === "create") return "Grocy: create a new product"
  return "Not in Grocy"
}

function GrocySearch({ onPick }: { onPick: (p: GrocyProduct) => void }) {
  const [query, setQuery] = useState("")
  const [results, setResults] = useState<GrocyProduct[]>([])
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!query) return
    let cancelled = false
    const timeout = setTimeout(() => {
      searchGrocyProducts(query)
        .then((r) => {
          if (cancelled) return
          setResults(r)
          setError(null)
        })
        .catch((err) => {
          if (cancelled) return
          setResults([])
          setError(errorText(err, "Could not search Grocy products."))
        })
    }, 300)
    return () => {
      cancelled = true
      clearTimeout(timeout)
    }
  }, [query])

  return (
    <div className="flex flex-col gap-1">
      <Command shouldFilter={false} className="w-72 rounded border border-border">
        <CommandInput placeholder="Search Grocy products..." value={query} onValueChange={setQuery} />
        <CommandList>
          <CommandEmpty className="px-2 py-1.5 text-sm text-muted-foreground">
            {query ? "No matches." : "Type to search."}
          </CommandEmpty>
          <CommandGroup>
            {(query ? results : []).map((p) => (
              <CommandItem key={p.id} value={String(p.id)} onSelect={() => onPick(p)}>
                {p.name}
              </CommandItem>
            ))}
          </CommandGroup>
        </CommandList>
      </Command>
      {error && <span className="text-sm text-destructive">{error}</span>}
    </div>
  )
}

/** Where a Product lives in Grocy: an existing Grocy product, a new one, or
 * deliberately nowhere. */
function GrocyField({ value, onChange }: { value: GrocyChoice | null; onChange: (c: GrocyChoice | null) => void }) {
  const [searching, setSearching] = useState(false)

  if (value) {
    return (
      <div className="flex items-center gap-2 text-sm">
        <span>{grocyLabel(value)}</span>
        <Button size="sm" variant="ghost" onClick={() => onChange(null)}>
          Change
        </Button>
      </div>
    )
  }
  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <span className="text-muted-foreground">Grocy:</span>
        <Button size="sm" variant="secondary" onClick={() => setSearching(true)}>
          Pick in Grocy
        </Button>
        <Button size="sm" variant="outline" onClick={() => onChange({ kind: "create" })}>
          Create in Grocy
        </Button>
        <Button size="sm" variant="ghost" onClick={() => onChange({ kind: "not_in_grocy" })}>
          Not in Grocy
        </Button>
      </div>
      {searching && (
        <GrocySearch
          onPick={(p) => {
            setSearching(false)
            onChange({ kind: "existing", grocy_product_id: p.id, label: p.name })
          }}
        />
      )}
    </div>
  )
}

/** A new Product as the user types it: a count of pieces, and the size of
 * one piece (see CONTEXT.md's Product term). */
interface NewProductDraft {
  name: string
  packCount: string
  packValue: string
  packUnit: PackUnit | ""
  grocy: GrocyChoice | null
}

function newDraft(name: string): NewProductDraft {
  return { name, packCount: "1", packValue: "", packUnit: "", grocy: null }
}

/** "0,5" as well as "0.5". */
function sizeText(draft: NewProductDraft): string {
  return draft.packValue.trim().replace(",", ".")
}

/** What the draft still lacks, as "needs a name", or null when it can be saved. */
function draftProblem(draft: NewProductDraft, grocyConnected: boolean): string | null {
  const size = sizeText(draft)
  if (draft.name.trim() === "") return "needs a name"
  if (!/^\d+$/.test(draft.packCount.trim()) || Number(draft.packCount) < 1) return "needs a count of 1 or more"
  if (size !== "" && !(Number(size) > 0)) return "needs a size greater than 0"
  if (size !== "" && draft.packUnit === "") return "needs a unit for its size, or leave the size empty"
  if (size === "" && draft.packUnit !== "") return "needs a size for its unit, or no unit"
  if (grocyConnected && draft.grocy === null) return "needs a Grocy choice"
  return null
}

function draftChoice(draft: NewProductDraft): ProductChoice {
  const count = Number(draft.packCount)
  const size = sizeText(draft)
  return {
    new_product: {
      name: draft.name.trim(),
      ...(count > 1 ? { pack_count: count } : {}),
      ...(size && draft.packUnit ? { pack_size_value: size, pack_size_unit: draft.packUnit } : {}),
    },
    ...(draft.grocy ? { grocy: draft.grocy } : {}),
  }
}

/** Why a Save button is disabled, next to it. */
function MissingHint({ text }: { text: string | null }) {
  return text ? <span className="text-sm text-muted-foreground">{text}</span> : null
}

function NewProductFields({
  draft,
  onChange,
  grocyConnected,
  nameLabel = "Product name",
  fieldPrefix,
}: {
  draft: NewProductDraft
  onChange: (d: NewProductDraft) => void
  grocyConnected: boolean
  nameLabel?: string
  fieldPrefix?: string
}) {
  const label = (field: string) =>
    fieldPrefix ? `${fieldPrefix}: ${field}` : field.charAt(0).toUpperCase() + field.slice(1)
  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-2">
        <Input
          aria-label={nameLabel}
          placeholder={nameLabel}
          className="w-64"
          value={draft.name}
          onChange={(e) => onChange({ ...draft, name: e.target.value })}
        />
        <Input
          aria-label={label("pieces per pack")}
          title="Pieces per pack"
          inputMode="numeric"
          className="w-16"
          value={draft.packCount}
          onChange={(e) => onChange({ ...draft, packCount: e.target.value })}
        />
        <span className="text-sm text-muted-foreground">pcs &times;</span>
        <Input
          aria-label={label("size per piece")}
          placeholder="Size per piece (optional)"
          inputMode="decimal"
          className="w-48"
          value={draft.packValue}
          onChange={(e) => onChange({ ...draft, packValue: e.target.value })}
        />
        <select
          aria-label={label("unit")}
          className="h-9 rounded-md border border-input bg-transparent px-2 text-sm"
          value={draft.packUnit}
          onChange={(e) => onChange({ ...draft, packUnit: e.target.value as PackUnit | "" })}
        >
          <option value="">Unit</option>
          {PACK_UNITS.map((u) => (
            <option key={u} value={u}>
              {u}
            </option>
          ))}
        </select>
      </div>
      {grocyConnected && <GrocyField value={draft.grocy} onChange={(grocy) => onChange({ ...draft, grocy })} />}
    </div>
  )
}

function ProductSearch({ products, onPick }: { products: ProductSummary[]; onPick: (p: ProductSummary) => void }) {
  return (
    <Command className="w-80 rounded border border-border">
      <CommandInput placeholder="Search your Products..." />
      <CommandList>
        <CommandEmpty className="px-2 py-1.5 text-sm text-muted-foreground">No Product matches.</CommandEmpty>
        <CommandGroup>
          {products.map((p) => (
            <CommandItem key={p.id} value={`${p.name} ${p.id}`} onSelect={() => onPick(p)}>
              {productLabel(p)}
            </CommandItem>
          ))}
        </CommandGroup>
      </CommandList>
    </Command>
  )
}

/** "Existing Product" or "New Product" for one name or line, then Save. */
function ProductChooser({
  receiptName,
  ctx,
  candidates,
  busy,
  onSubmit,
  extraActions,
}: {
  receiptName: string
  ctx: PageContext
  candidates?: ProductSummary[]
  busy: boolean
  onSubmit: (choice: ProductChoice) => void
  extraActions?: React.ReactNode
}) {
  const [mode, setMode] = useState<"none" | "existing" | "new">("none")
  const [draft, setDraft] = useState(() => newDraft(receiptName))
  const problem = draftProblem(draft, ctx.grocyConnected)
  // Closing either form drops what was typed, as Cancel does in the split.
  const close = () => {
    setMode("none")
    setDraft(newDraft(receiptName))
  }
  const cancel = (
    <Button size="sm" variant="ghost" disabled={busy} onClick={close}>
      Cancel
    </Button>
  )

  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-2">
        {candidates?.map((c) => (
          <Button key={c.id} size="sm" variant="secondary" disabled={busy} onClick={() => onSubmit({ product_id: c.id })}>
            {productLabel(c)}
          </Button>
        ))}
        <Button
          size="sm"
          variant={mode === "existing" ? "default" : "outline"}
          aria-label={`Existing Product for "${receiptName}"`}
          onClick={() => (mode === "existing" ? close() : setMode("existing"))}
        >
          Existing Product
        </Button>
        <Button
          size="sm"
          variant={mode === "new" ? "default" : "outline"}
          aria-label={`New Product for "${receiptName}"`}
          onClick={() => (mode === "new" ? close() : setMode("new"))}
        >
          New Product
        </Button>
        {extraActions}
      </div>
      {mode === "existing" && (
        <div className="flex flex-col items-start gap-2">
          <ProductSearch products={ctx.products} onPick={(p) => !busy && onSubmit({ product_id: p.id })} />
          {cancel}
        </div>
      )}
      {mode === "new" && (
        <div className="flex flex-col gap-2">
          <NewProductFields draft={draft} onChange={setDraft} grocyConnected={ctx.grocyConnected} />
          <div className="flex flex-wrap items-center gap-2">
            <Button
              size="sm"
              aria-label={`Save "${receiptName}"`}
              disabled={busy || problem !== null}
              onClick={() => onSubmit(draftChoice(draft))}
            >
              {busy && <LoaderCircle className="animate-spin" />}
              Save
            </Button>
            {cancel}
            <MissingHint text={problem && `The Product ${problem}.`} />
          </div>
        </div>
      )}
    </div>
  )
}

function RowError({ error }: { error: string | null }) {
  return error ? <span className="text-sm text-destructive">{error}</span> : null
}

function AmbiguousRow({ line, ctx }: { line: AmbiguousLine; ctx: PageContext }) {
  const { busy, error, run } = useAction(ctx.onDone)
  return (
    <div className="flex flex-col gap-2 border-b border-border pb-3 last:border-0 last:pb-0">
      <div>
        <span className="font-medium">{line.name}</span>
        <span className="ml-2 text-sm text-muted-foreground">
          {line.price} EUR &middot; {line.retailer} &middot; {fmtDateTime(line.purchased_at)}
        </span>
      </div>
      <ProductChooser
        receiptName={line.name}
        ctx={ctx}
        candidates={line.candidates}
        busy={busy}
        onSubmit={(choice) => run(() => answerLine(line.receipt_id, line.index, choice))}
      />
      <RowError error={error} />
    </div>
  )
}

function UndecidedRow({ item, ctx }: { item: UndecidedName; ctx: PageContext }) {
  const { busy, error, run } = useAction(ctx.onDone)
  return (
    <div className="flex flex-col gap-2 border-b border-border pb-3 last:border-0 last:pb-0">
      <div>
        <span className="font-medium">{item.name}</span>
        <span className="ml-2 text-sm text-muted-foreground">
          {item.purchases} purchase{item.purchases === 1 ? "" : "s"}, last {item.last_price} EUR &middot; {item.retailer}
        </span>
      </div>
      <ProductChooser
        receiptName={item.name}
        ctx={ctx}
        busy={busy}
        onSubmit={(choice) => run(() => decideName(item.retailer, item.name, { product: choice }))}
        extraActions={
          <Button
            size="sm"
            variant="ghost"
            aria-label={`"${item.name}" is not a product`}
            disabled={busy}
            onClick={() => run(() => decideName(item.retailer, item.name, { non_product: true }))}
          >
            Not a product
          </Button>
        }
      />
      <RowError error={error} />
    </div>
  )
}

/** One resulting Product of a split: an existing Product of the name, or a
 * new one. */
type SlotChoice = { existing: string } | { draft: NewProductDraft }

function FlaggedRow({ item, ctx }: { item: FlaggedName; ctx: PageContext }) {
  const { busy, error, run } = useAction(ctx.onDone)
  const rows = priceRows(item.purchases.map((p) => p.price))
  const [splitting, setSplitting] = useState(false)
  const [dividers, setDividers] = useState<number[]>([])
  const [slots, setSlots] = useState<SlotChoice[]>([])
  const segments = previewSplit(rows, dividers)
  const existing = ctx.products.filter((p) => item.product_ids.includes(p.id))

  // One slot per segment; the first keeps the name's existing Product (and
  // its Grocy link) until the user chooses otherwise.
  const slotAt = (i: number): SlotChoice =>
    slots[i] ?? (i < existing.length ? { existing: existing[i].id } : { draft: newDraft("") })
  const setSlot = (i: number, slot: SlotChoice) =>
    setSlots((prev) => {
      const next = segments.map((_, j) => prev[j] ?? slotAt(j))
      next[i] = slot
      return next
    })

  const toggle = (i: number) => setDividers((d) => (d.includes(i) ? d.filter((x) => x !== i) : [...d, i]))
  const cancel = () => {
    setSplitting(false)
    setDividers([])
    setSlots([])
  }
  const missing = (() => {
    if (dividers.length === 0) return "Place at least one divider."
    for (const [i] of segments.entries()) {
      const slot = slotAt(i)
      const problem = "draft" in slot ? draftProblem(slot.draft, ctx.grocyConnected) : null
      if (problem) return `Product ${i + 1} ${problem}.`
    }
    return null
  })()
  const save = () =>
    run(() =>
      splitName(
        item.retailer,
        item.name,
        segments.map((_, i) => {
          const slot = slotAt(i)
          return "existing" in slot ? { product_id: slot.existing } : draftChoice(slot.draft)
        }),
        boundariesFor(rows, dividers),
      ),
    )

  return (
    <div className="flex flex-col gap-3 border-b border-border pb-3 last:border-0 last:pb-0">
      <div>
        <span className="font-medium">{item.name}</span>
        <span className="ml-2 text-sm text-muted-foreground">
          {item.purchases.length} purchases &middot; {item.retailer}
        </span>
      </div>
      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:gap-8">
        <div className="flex w-64 shrink-0 flex-col">
          {rows.map((row, i) => (
            <div key={row.price}>
              <div className="flex justify-between py-0.5 text-sm tabular-nums">
                <span>{fmtMoney(row.price)}</span>
                <span className="text-muted-foreground">&times;{row.count}</span>
              </div>
              {splitting && i < rows.length - 1 && (
                <button
                  type="button"
                  aria-label={`Divide between ${row.price.toFixed(2)} and ${rows[i + 1].price.toFixed(2)}`}
                  aria-pressed={dividers.includes(i)}
                  onClick={() => toggle(i)}
                  className="group flex h-4 w-full items-center"
                >
                  <span
                    className={
                      dividers.includes(i)
                        ? "h-1 w-full rounded bg-primary"
                        : "h-1 w-full rounded bg-border group-hover:bg-muted-foreground/40"
                    }
                  />
                </button>
              )}
            </div>
          ))}
        </div>
        {splitting && (
          <p className="max-w-sm text-sm text-muted-foreground sm:border-l sm:border-border sm:pl-4">
            Click the line between two prices where one Product ends and the next begins, such as a single box and a
            4‑pack. Each part becomes its own Product.
          </p>
        )}
      </div>
      {splitting &&
        dividers.length > 0 &&
        segments.map((seg, i) => {
          const slot = slotAt(i)
          return (
            <div key={i} className="flex flex-col gap-2 rounded border border-border p-2">
              <span className="text-sm text-muted-foreground">
                Product {i + 1}: {seg.count} purchase{seg.count === 1 ? "" : "s"}, {fmtPriceRange(seg.min, seg.max)}
              </span>
              {existing.length > 0 && (
                <select
                  aria-label={`Product ${i + 1}`}
                  className="w-64 rounded border border-input bg-transparent px-2 py-1 text-sm"
                  value={"existing" in slot ? slot.existing : ""}
                  onChange={(e) =>
                    setSlot(i, e.target.value ? { existing: e.target.value } : { draft: newDraft("") })
                  }
                >
                  {existing.map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.name}
                    </option>
                  ))}
                  <option value="">New Product</option>
                </select>
              )}
              {"draft" in slot && (
                <NewProductFields
                  draft={slot.draft}
                  onChange={(d) => setSlot(i, { draft: d })}
                  grocyConnected={ctx.grocyConnected}
                  nameLabel={`Name of Product ${i + 1}`}
                  fieldPrefix={`Product ${i + 1}`}
                />
              )}
            </div>
          )
        })}
      <div className="flex flex-wrap items-center gap-2">
        {splitting ? (
          <>
            <Button
              size="sm"
              aria-label={`Save the split of "${item.name}"`}
              disabled={busy || missing !== null}
              onClick={save}
            >
              {busy && <LoaderCircle className="animate-spin" />}
              Save
            </Button>
            <Button size="sm" variant="ghost" disabled={busy} onClick={cancel}>
              Cancel
            </Button>
            <MissingHint text={missing} />
          </>
        ) : (
          <>
            <Button size="sm" aria-label={`Split "${item.name}"`} onClick={() => setSplitting(true)}>
              Split
            </Button>
            <Button
              size="sm"
              variant="ghost"
              aria-label={`Keep "${item.name}" as one Product`}
              disabled={busy}
              onClick={() => run(() => confirmSingle(item.retailer, item.name))}
            >
              Keep as one Product
            </Button>
          </>
        )}
      </div>
      <RowError error={error} />
    </div>
  )
}

function GrocyLinkRow({ product, ctx }: { product: ProductSummary; ctx: PageContext }) {
  const { busy, error, run } = useAction(ctx.onDone)
  const [choice, setChoice] = useState<GrocyChoice | null>(null)
  return (
    <div className="flex flex-col gap-2 border-b border-border pb-3 last:border-0 last:pb-0">
      <span className="font-medium">{productLabel(product)}</span>
      <GrocyField value={choice} onChange={setChoice} />
      <div>
        <Button
          size="sm"
          aria-label={`Save Grocy link for "${product.name}"`}
          disabled={busy || choice === null}
          onClick={() => choice && run(() => setGrocyLink(product.id, choice))}
        >
          Save
        </Button>
      </div>
      <RowError error={error} />
    </div>
  )
}

function sideLabel(side: ConflictSide): string {
  return side.non_product ? "Not a product" : side.products.map(productLabel).join(" / ")
}

function ConflictRow({ conflict, ctx }: { conflict: CatalogConflict; ctx: PageContext }) {
  const { busy, error, run } = useAction(ctx.onDone)
  return (
    <div className="flex flex-col gap-2 border-b border-border pb-3 last:border-0 last:pb-0">
      <div>
        <span className="font-medium">{conflict.name}</span>
        <span className="ml-2 text-sm text-muted-foreground">{conflict.retailer}</span>
      </div>
      <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-sm">
        <dt className="text-muted-foreground">Yours</dt>
        <dd>{sideLabel(conflict.mine)}</dd>
        <dt className="text-muted-foreground">Catalog</dt>
        <dd>{sideLabel(conflict.catalog)}</dd>
      </dl>
      <div className="flex flex-wrap gap-2">
        <Button
          size="sm"
          variant="outline"
          aria-label={`Keep mine for "${conflict.name}"`}
          disabled={busy}
          onClick={() => run(() => answerConflict(conflict, "mine"))}
        >
          Keep mine
        </Button>
        <Button
          size="sm"
          aria-label={`Take the catalog's for "${conflict.name}"`}
          disabled={busy}
          onClick={() => run(() => answerConflict(conflict, "catalog"))}
        >
          Take the catalog&apos;s
        </Button>
      </div>
      <RowError error={error} />
    </div>
  )
}

function Section({ title, hint, children }: { title: string; hint: string; children: React.ReactNode }) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>{title}</CardTitle>
        <p className="text-sm text-muted-foreground">{hint}</p>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">{children}</CardContent>
    </Card>
  )
}

export function MappingPage() {
  const [pending, setPending] = useState<PendingMappings | null>(null)
  const [products, setProducts] = useState<ProductSummary[]>([])
  const [grocyConnected, setGrocyConnected] = useState(false)
  const [loadError, setLoadError] = useState<string | null>(null)

  // Only the newest reload may update the page: an older one answering
  // last would bring back rows that were already decided.
  const latestReload = useRef(0)
  const reload = useCallback((): Promise<void> => {
    const request = ++latestReload.current
    return Promise.all([fetchPendingMappings(), fetchProducts()])
      .then(([p, list]) => {
        if (request !== latestReload.current) return
        setPending(p)
        setProducts(list)
        setLoadError(null)
      })
      .catch((err) => {
        if (request === latestReload.current) setLoadError(errorText(err, "Could not load pending mappings."))
      })
  }, [])

  useEffect(() => {
    void reload()
    fetchGrocySettings()
      .then((s) => setGrocyConnected(s.connected))
      .catch(() => setGrocyConnected(false))
  }, [reload])

  const ctx: PageContext = { products, grocyConnected, onDone: reload }

  return (
    <div className="flex flex-col gap-4">
      <div className="flex items-center justify-between">
        <Button size="sm" variant="outline" onClick={() => void reload()}>
          <RefreshCw />
          Refresh
        </Button>
      </div>
      {loadError && <p className="text-sm text-destructive">{loadError}</p>}
      {pending && pending.count === 0 && <p className="text-sm text-muted-foreground">Nothing to decide.</p>}
      {pending && pending.conflicts.length > 0 && (
        <Section
          title="The catalog disagrees"
          hint="You decided these names differently from the shared Product Catalog. Yours applies until you choose."
        >
          {pending.conflicts.map((c) => (
            <ConflictRow key={`${c.retailer}:${c.name}`} conflict={c} ctx={ctx} />
          ))}
        </Section>
      )}
      {pending && pending.ambiguous.length > 0 && (
        <Section title="Which Product was this?" hint="Lines whose price fits none of the name's Products.">
          {pending.ambiguous.map((line) => (
            <AmbiguousRow key={`${line.receipt_id}:${line.index}`} line={line} ctx={ctx} />
          ))}
        </Section>
      )}
      {pending && pending.flagged.length > 0 && (
        <Section
          title="One name, several Products?"
          hint="These names were paid at very different prices. Divide the prices where one Product ends and the next begins."
        >
          {pending.flagged.map((item) => (
            <FlaggedRow key={`${item.retailer}:${item.name}`} item={item} ctx={ctx} />
          ))}
        </Section>
      )}
      {pending && pending.undecided.length > 0 && (
        <Section title="New names" hint="Receipt names that are not mapped to a Product yet, most bought first.">
          {pending.undecided.map((item) => (
            <UndecidedRow key={`${item.retailer}:${item.name}`} item={item} ctx={ctx} />
          ))}
        </Section>
      )}
      {pending && pending.grocy_undecided.length > 0 && (
        <Section title="Grocy links" hint="Products on receipts waiting for Grocy that are not linked yet.">
          {pending.grocy_undecided.map((p) => (
            <GrocyLinkRow key={p.id} product={p} ctx={ctx} />
          ))}
        </Section>
      )}
    </div>
  )
}
