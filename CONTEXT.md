# Receipt Radar — Price Intelligence

A personal tool that parses your own grocery digital receipts into structured spend and price-history data, with an eventual (deferred) ambition to compare prices across retailers and locations using crowd-contributed data.

## Language

**Price Integrity Check**:
Comparing a Product's current effective price (after any attached discount) against the median of the user's own prior purchases of that Product at the same store, to flag whether an advertised sale is a genuine reduction. Compares per Product, not per receipt name, because one receipt name can stand for several pack sizes (Kaufland prints "Milka Haselnuss" for both the 100 g bar and Milka Maxx), and mixing them makes the median meaningless. Uses only the user's own historical data — no other users' data required. Not shrinkflation detection.
_Avoid_: Price trends, bargain detection, shrinkflation detection

**Item Price History**:
The per-Product view (reached via the global ⌘K quick-jump search, which finds a Product under any receipt name it was printed as) showing every price the user has paid for one Product across every parsed receipt and every receipt name it appeared under, as a sparkline and a date-ordered table. Lines that are not yet known to be one Product (a price that fits none or several of a name's Products) and Non-Product Lines stay out of every history. Read-only surfacing of data the user already has — distinct from **Price Integrity Check**, which computes a verdict (genuine sale or not) rather than just listing past prices.
_Avoid_: Search (the mechanism, not the payoff), price tracking

**Total Spend Aggregation**:
A user's own spend rolled up across every retailer they shop at and have parsed receipts for. Still single-user scope — only the user's own receipts, never another user's.
_Avoid_: Spend analytics

**Cross-Retailer Price Comparison**:
Comparing prices for the same product across different stores, locations, or chains, using receipt data contributed by many users. Has a cold-start problem — the data has no value until many users across many locations contribute — so it's deferred until the single-user features (Price Integrity Check, Total Spend Aggregation) are validated as something people want.
_Avoid_: Price comparison, SaaS (when used to mean this specific feature)

**Self-Hosted Distribution**:
The MVP delivery model — users install and run the tool against their own receipts; receipts, prices and purchase history never leave the installation. Chosen over a hosted multi-tenant service to avoid data-processor/GDPR obligations and retailer-ToS exposure before Cross-Retailer Price Comparison's business case is proven. The one exception is the Product Catalog: an installation downloads it and may send Mapping Submissions to it, which carry mapping facts only.
_Avoid_: SaaS

**Monetization Path**:
How the project eventually charges — deferred decision among a paid feature-gated tier, voluntary user sponsorship, or licensing aggregated data to companies. The data-licensing option is not independently available: it requires Cross-Retailer Price Comparison's crowd data to exist first, unlike the other two paths. Gating the *existing* local features (Price Integrity Check, Total Spend Aggregation) behind payment is a weak version of this path, since a free self-hosted alternative already gives that away — Sale Timing Prediction is the current best candidate for a feature-gated tier that offers genuinely new value instead.
_Avoid_: Pricing model, business model

**Stock Depletion Prediction** (future, not in MVP):
Predicting when a user is about to run low on a tracked item, based on their own Grocy Stock Push history. Single-user scope like Price Integrity Check — no crowd data required, so unlike Sale Timing Prediction it doesn't depend on Cross-Retailer Price Comparison existing first.
_Avoid_: predictive analytics, forecasting

**Sale Timing Prediction** (future, not in MVP):
Predicting when a retailer is likely to next discount a given product, based on historical sale-cycle patterns. Needs more data density than Cross-Retailer Price Comparison (pattern detection over time, not just a current-price snapshot), so it's strictly downstream of Feature 2, not a shortcut around its cold-start problem.
_Avoid_: sale forecasting, price prediction

**Open-Core Split**:
The public repo (self-hosted client: parsing, Analytics Surface, Grocy Stock Push, HA Notification Hook) is published under AGPL. Any future crowd-data backend (powering Cross-Retailer Price Comparison, Sale Timing Prediction) is built as a separate, never-published repository once monetization starts. See `docs/adr/0004-open-core-split.md`.
_Avoid_: Open source (ambiguous about scope), SaaS repo (implies it already exists)

**Initial Target Audience**:
The self-hosted/home-automation community (r/selfhosted, r/homeassistant, r/grocy) chosen for validating Price Integrity Check and Total Spend Aggregation, instead of general Kaufland shoppers. See `docs/adr/0002-initial-audience-is-selfhosted-ha-niche.md`.
_Avoid_: Users, customers (when the self-hosted/HA-specific audience is meant)

**Retailer Parser**:
One retailer chain's receipt layout, expressed as the ability to recognise that chain's receipts and read them into line items that reconcile against the printed total. One per chain — supporting a new retailer means adding one, not changing the existing ones.
_Avoid_: Parser (unqualified, when a specific retailer's module is meant), retailer support

**OCR Reading**:
One independent Tesseract pass over a receipt screenshot (a language pack x a page-segmentation mode). A single reading is never trusted: it can be wrong in a way that still reconciles, so a receipt is stored only when at least two readings reconcile and every reconciling one agrees on all amounts. See `docs/adr/0008-lidl-via-ocr-of-app-screenshots.md`.
_Avoid_: OCR result, scan

**Receipt Source**:
Where a receipt reaches the tool from. A Retailer Parser over a PDF the user exported themselves is always a retailer's base source; a vendor API (Lidl Plus, Kaufland's receipt endpoints) is an accelerator added on top of one, never instead of it — an API can be withdrawn or have its auth broken from outside, an already-exported receipt cannot. See `docs/adr/0006-retailer-breadth-is-the-conversion-lever.md`.
_Avoid_: Integration, ingestion path (when the durability ordering is the point)

**Folder Watch**:
The Mac-native ingestion path — `receipt-radar watch` polls a local iCloud Drive folder for new receipt PDFs. Depends on macOS/iCloud filesystem integration; not available in the Docker/NAS context.
_Avoid_: Watcher, ingestion (when a specific mechanism is meant)

**Web Upload**:
The Docker/NAS-native ingestion path — selecting one or more receipt PDFs into the web UI's file picker. Chosen as the primary ingestion mechanism for the Initial Target Audience because it works identically regardless of host OS/NAS platform, unlike Folder Watch. Accepts PDFs and, for retailers whose app only exports a screenshot (Lidl), PNG/JPEG, which go through OCR (see **OCR Reading**).
_Avoid_: Upload feature

**Analytics Surface**:
The web UI is the exclusive place price-history, spend trend charts, and Price Integrity Check verdicts are viewable. Kept exclusive so a future Monetization Path (paid tier) isn't trivially bypassed by reading the same data for free elsewhere.
_Avoid_: Dashboard, UI (when the exclusivity is the point)

**HA Notification Hook**:
The Home Assistant integration surface — publishes computed events (e.g. "genuine discount detected on tracked item") for HA users to build notifications/automations on. Deliberately does not expose the underlying price-history data itself, keeping that on the Analytics Surface only.
_Avoid_: HA integration, HA sensors (when raw-data-export is implied)

**Grocy Stock Push**:
A one-way write of parsed receipt line items into Grocy's stock/inventory via Grocy's API. Grocy counts pieces: a line of two crates of 20 bottles adds 40 to its Grocy product, at the line's price divided by 40. In MVP scope, Kaufland-only initially — unlike Cross-Retailer Price Comparison, it needs no new parsers or crowd data, just an API call using data already parsed today.
_Avoid_: Grocy integration, Grocy sync (implies two-way)

**Product**:
One specific thing a person can buy, down to its pack size, which it carries as a count of pieces and the size of one piece (1 × 100 g, 80 wipes, a crate of 20 × 0.5 l): the 100 g "Milka Haselnuss" bar and the bigger "Milka Maxx Haselnuss" are two Products, even though Kaufland prints both as "Milka Haselnuss". receipt-radar's own identity for it, independent of how any retailer prints it or how Grocy names it; a Product may carry an optional link to one Grocy product. The Grocy link is the user's own and stays on their installation; the Product itself can come from the Product Catalog. Where known, a Product carries its EAN, which identifies exactly one variety in one pack size.
_Avoid_: Item, article, SKU (the retailer's identifier, not ours), Grocy product (when our own Product is meant)

**Product Line**:
A group of Products that are the same brand and variety in different pack sizes, whatever the manufacturer calls each size: the 100 g Milka Haselnuss bar and Milka Maxx Haselnuss belong to one Product Line. Lets an Offer for one size be compared per unit (per 100 g, per piece) with what the user paid for another size. Kept in the Product Catalog; a new size is linked to its Product Line once, through a Mapping Submission.
Never spans varieties or brands: a shopping list has to say which variety to buy. Suggesting a cheaper similar product from another variety or brand is a different, unbuilt idea.
_Avoid_: Product family, category, brand

**Product Mapping**:
A persisted resolution of a raw receipt line-item name (e.g. "H-MILCH 3,5%") at one retailer to a Product, or its marking as a Non-Product Line, decided once and reused on future receipts rather than re-matched live every time. A Product the user doesn't want in Grocy (a plastic bag, a one-off bakery item) is still mapped; it simply has no Grocy link, so Grocy Stock Push leaves it out while its price is still tracked. Grocy Stock Push reaches Grocy through the mapped Product's Grocy link. A name may map to several Products, told apart by Price Band: the price paid picks the Product, and the user is asked only when the price fits several Products or none. A mapping the user decided applies at once and wins over the Product Catalog on that installation; when the catalog disagrees, the user is told once and chooses which to keep. Names the user never decided follow the catalog automatically.
_Avoid_: Product matching (implies a live re-match rather than a cached one), item mapping

**Product Catalog**:
The shared, project-operated collection of Products and the receipt names that map to them, per retailer. Shared because a mapping describes how a retailer prints its receipts, not what a user bought: "Milka Haselnuss" on a Kaufland receipt means the same for every Kaufland customer. Used by every installation, self-hosted or not, so no user has to redo the mapping work others already did. Unlike Cross-Retailer Price Comparison, it has no cold-start problem: it is useful from the first contributor. Not open source: it belongs to the platform, not the public client. An installation receives it whole, per retailer it shops at, and never looks up single receipt names, so the platform learns nothing about what anyone bought.
_Avoid_: Product database, master data, crowd data (that is the price data, which is not shared)

**Mapping Submission**:
A Product Mapping a user proposes for the Product Catalog because the catalog didn't know that receipt name yet, or not at that price; or the Products an Offer covers, confirmed by the user for an offer the catalog didn't know yet. It carries the retailer, the receipt name, the Product and the price paid, never the date, the store or anything about the user. It waits on a to-be-verified list until it's reviewed; only then does it enter the catalog for everyone. Reviewed by hand by the project for now; once there are enough contributors, agreement between enough independent installations can verify a submission automatically.
_Avoid_: Contribution (too broad), suggestion

**Offer**:
A retailer's advertised price for a product at one store for a sales period, as published in its weekly offers, possibly with a separate loyalty-card price. Fetched by each installation directly from the retailer for the user's own store, never through the platform, so the platform learns nothing about where a user shops. One Offer can cover several Products: Kaufland's "MILKA Schokolade, je 85–100-g-Tafel" covers every variety under one offer number. The Product Catalog keeps which Products each offer number covers, and the user gets one verdict per Product they actually buy, against their own price history, before buying.
_Avoid_: Deal (that's the verdict, not the advertised price), flyer, promotion

**Non-Product Line**:
A receipt line that is not something bought: a discount ("K Card Rabatt", "Mengenrabatt"), a deposit or a bottle return ("Pfandartikel", "Leergut Getränke"). Marked once in the Product Catalog for everyone, through the same Mapping Submission and review as any mapping. A discount line still lowers the effective price of the item it belongs to; it just isn't a purchase of its own.
_Avoid_: Skip, skipped item (a skip used to mean both this and a Product kept out of Grocy, which is now a Product without a Grocy link)

**Price Band**:
The usual price range of one Product under one receipt name at one retailer, kept in the Product Catalog and built from the prices in Mapping Submissions. Until the catalog supplies one, the bands of a name come from the user's own split of that name: where the user divided its past prices, one Product ends and the next begins. Exists to tell apart the Products a single receipt name can stand for; not a price history and not tied to any store or date.
_Avoid_: Price range (too generic), reference price

**Loyalty Card**:
A retailer's customer card (Kaufland Card, Lidl Plus) that unlocks separate Offer prices. Detected from the user's receipts (card discount lines such as "K Card Rabatt") and overridable per retailer in a setting, which is the only way in for retailers whose receipts don't show the card. With a card, an Offer's card price is compared; without, the regular price. Price history already includes card discounts, since a card discount line lowers the effective price of its item.
_Avoid_: Loyalty program, membership, coupon

**Installation Key**:
The identity an installation uses toward the platform to download the Product Catalog and send Mapping Submissions. Obtained anonymously by the installation itself on first start, with no account and nothing for the user to configure. Linking it to a user account is a later step, tied to a paid tier.
_Avoid_: API key (implies the user creates and manages it), license key

**Grocy Product Defaults**:
One global set of Grocy field values (default location, default purchase/stock quantity unit) applied automatically to every Grocy product created when a Product is linked to Grocy through the "create new" path. No per-item prompting — the tradeoff is a generic default on every auto-created product until the user tidies up an individual product's location/unit in Grocy's own UI afterward.
_Avoid_: Product template, default product

**Grocy Push Readiness**:
A receipt's all-or-nothing eligibility for Grocy Stock Push: every one of its line items must have a resolved Product Mapping (to a Product or as a Non-Product Line) before any of the receipt pushes. Chosen over pushing mapped items individually so a receipt's Grocy status stays a simple boolean rather than a partial/mixed state. A mapping decision that makes a receipt ready fires the push automatically — no separate manual confirm step. A receipt that is ready without such a decision (an older receipt after an upgrade, say) is pushed only when the user asks, so old purchases never reach Grocy stock unasked.
_Avoid_: Sync status, push status (too generic — this is specifically the all-line-items gate)

**Grocy Push Attempt**:
Per-line-item record of whether that item's stock write to Grocy succeeded, is unattempted, or failed — tracked independently of Grocy Push Readiness, which only gates on mapping resolution, not on push outcome. A receipt-level retry (surfaced after any failure) re-attempts only items without a succeeded Push Attempt, so stock already written to Grocy is never double-counted.
_Avoid_: Push status (ambiguous between per-receipt readiness and this per-item outcome)
