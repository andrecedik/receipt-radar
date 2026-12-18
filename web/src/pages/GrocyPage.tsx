import { RefreshCw } from "lucide-react"
import { useEffect, useState } from "react"
import { Link } from "react-router-dom"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { fmtDate } from "@/lib/format"
import { fetchPending, retryReceiptPush } from "@/lib/grocy"
import type { GrocyPendingReceipt } from "@/lib/types"

export function GrocyPage() {
  const [pending, setPending] = useState<GrocyPendingReceipt[]>([])
  const [retryErrors, setRetryErrors] = useState<Record<string, string>>({})

  async function reload() {
    setPending(await fetchPending())
  }

  useEffect(() => {
    reload()
  }, [])

  async function retry(receiptId: string) {
    try {
      setRetryErrors((prev) => ({ ...prev, [receiptId]: "" }))
      await retryReceiptPush(receiptId)
      reload()
    } catch (err) {
      setRetryErrors((prev) => ({
        ...prev,
        [receiptId]: err instanceof Error ? err.message : "Retry failed.",
      }))
    }
  }

  return (
    <div className="flex flex-col gap-4">
      <div className="flex items-center justify-between">
        <Button size="sm" variant="outline" onClick={reload}>
          <RefreshCw />
          Refresh
        </Button>
        <Link to="/grocy/settings" className="text-sm text-muted-foreground hover:text-foreground">
          Grocy settings
        </Link>
      </div>
      {pending.length === 0 && (
        <p className="text-sm text-muted-foreground">No failed pushes and no receipts waiting to be pushed.</p>
      )}
      <p className="text-sm text-muted-foreground">
        Receipt names still waiting for a Product or a Grocy link are on the{" "}
        <Link to="/mapping" className="text-primary hover:underline">
          Mapping
        </Link>{" "}
        page.
      </p>
      {pending.map((r) => (
        <Card key={r.receipt_id}>
          <CardHeader>
            <CardTitle>
              {r.store_name} &middot; {fmtDate(r.purchased_at)} &middot; {r.total} {r.currency}
            </CardTitle>
          </CardHeader>
          <CardContent className="flex flex-col gap-3">
            {r.ready_to_push && (
              <div className="flex items-center gap-2">
                <span className="text-sm text-muted-foreground">Fully mapped, not sent to Grocy yet.</span>
                <Button size="sm" variant="secondary" onClick={() => retry(r.receipt_id)}>
                  Push to Grocy
                </Button>
              </div>
            )}
            {r.failed.map((item) => (
              <div key={item.index} className="flex items-center gap-2">
                <span>{item.name}</span>
                <Badge variant="destructive">{item.error}</Badge>
                <Button size="sm" variant="secondary" onClick={() => retry(r.receipt_id)}>
                  Retry
                </Button>
              </div>
            ))}
            {retryErrors[r.receipt_id] && (
              <span className="text-sm text-destructive">{retryErrors[r.receipt_id]}</span>
            )}
          </CardContent>
        </Card>
      ))}
    </div>
  )
}
