import { useEffect, useState } from "react"
import { NavLink, Outlet } from "react-router-dom"
import { CommandMenu } from "@/components/CommandMenu"
import { ThemeToggle } from "@/components/ThemeToggle"
import { fmtDateTimeObj } from "@/lib/format"
import { fetchPendingMappings, MAPPINGS_CHANGED } from "@/lib/mapping"
import { cn } from "@/lib/utils"

const TABS = [
  { to: "/", label: "Receipts", end: true },
  { to: "/upload", label: "Upload", end: false },
  { to: "/mapping", label: "Mapping", end: false },
  { to: "/offers", label: "Offers", end: false },
  { to: "/grocy", label: "Grocy", end: false },
  { to: "/stats", label: "Statistics", end: false },
]

/** How many mapping decisions are waiting, refreshed after each one. Null
 * while unknown, or when no server answers (the static site). */
function usePendingMappingCount(): number | null {
  const [count, setCount] = useState<number | null>(null)
  useEffect(() => {
    let cancelled = false
    let latest = 0
    const load = () => {
      const request = ++latest
      const current = () => !cancelled && request === latest
      return fetchPendingMappings()
        .then((p) => current() && setCount(p.count))
        .catch(() => current() && setCount(null))
    }
    void load()
    window.addEventListener(MAPPINGS_CHANGED, load)
    return () => {
      cancelled = true
      window.removeEventListener(MAPPINGS_CHANGED, load)
    }
  }, [])
  return count
}

export function Layout() {
  const pendingCount = usePendingMappingCount()
  return (
    <div className="min-h-screen bg-background text-foreground">
      <main className="mx-auto max-w-4xl px-6 py-8 pb-16">
        <nav className="mb-7 flex items-center gap-7 border-b border-border">
          {TABS.map((tab) => (
            <NavLink
              key={tab.to}
              to={tab.to}
              end={tab.end}
              className={({ isActive }) =>
                cn(
                  "-mb-px border-b-2 border-transparent pb-3 text-[0.95rem] font-semibold text-muted-foreground no-underline hover:text-foreground",
                  isActive && "border-primary text-foreground",
                )
              }
            >
              {tab.label}
              {tab.to === "/mapping" && pendingCount !== null && pendingCount > 0 && (
                <span
                  aria-label={`${pendingCount} to decide`}
                  className="ml-1.5 rounded-full bg-primary px-1.5 py-0.5 text-xs text-primary-foreground tabular-nums"
                >
                  {pendingCount}
                </span>
              )}
            </NavLink>
          ))}
          <span className="flex-1" />
          <div className="mb-3 flex items-center gap-2">
            <CommandMenu />
            <ThemeToggle />
          </div>
        </nav>
        <Outlet />
        <p className="mt-12 text-sm text-muted-foreground">
          Generated on &middot; {fmtDateTimeObj(new Date())}
        </p>
      </main>
    </div>
  )
}
