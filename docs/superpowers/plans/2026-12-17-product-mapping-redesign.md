---
title: Product Mapping Redesign - Plan
type: feat
date: 2026-12-17
artifact_contract: ce-unified-plan/v1
product_contract_source: ce-plan-bootstrap
execution: code
---

# Product Mapping Redesign - Plan

---

## Goal Capsule

- **Objective:** Each line on a receipt counts toward the right thing. Price Integrity verdicts, price history and Grocy stock refer to one specific Product, down to its pack size, never to a receipt name that stands for several. Later, an installation reuses the mapping work other users already did and checks this week's offers against its owner's own prices before buying.
- **Means:** a local Product model under every receipt line, resolved by retailer and receipt name, with Price Bands for ambiguous names (KTD1–KTD5). After that, a client for the shared Product Catalog (KTD8–KTD10) and local Offer checks (KTD11–KTD12).
- **Authority:** `CONTEXT.md` (Product, Product Line, Product Mapping, Product Catalog, Mapping Submission, Non-Product Line, Price Band, Offer, Loyalty Card, Installation Key) and `docs/adr/0009-shared-product-catalog-as-the-one-exception-to-self-hosting.md` govern product behavior. This plan's R-IDs project them. Where the plan and those documents disagree, the documents win. Stop and ask André instead of changing them silently.
- **Execution profile:** three phases in order. Phase 1 is complete on its own and works offline. Phases 2 and 3 each need the phase before. The repo commits straight to `main`, with no feature branches or PRs unless André asks. Each unit is one commit or a small series, and `main` stays shippable after each one. Phase 2 ships with the platform switched off (KTD9), because the platform does not exist yet.
- **Stop conditions:** stop and ask if the code contradicts ADR 0009 or the glossary. Stop if migrating André's real data (`data/receipt-radar/`) would lose or change a Grocy link. Stop if a phase 2 or 3 unit needs anything from the platform beyond the format spec in U10.
- **Who finishes:** an implementing agent (`ce-work`, test-first per unit), with André reviewing each phase. Push only when André asks. GitLab is reachable only on his home network.

---

## Product Contract

### Summary

Products become receipt-radar's own identity under every receipt line. Each Product is one variety in one pack size and has an optional, local link to a Grocy product. Phase 1 builds the Product model offline and migrates the 87 existing Grocy mappings one-to-one. It flags receipt names whose prices suggest several Products, tells those Products apart by Price Band, and moves Price Integrity and Item Price History from receipt names to Products. Phase 2 adds the client side of the shared Product Catalog against a versioned format spec. Phase 3 fetches Kaufland offers locally and gives one verdict per Product before the purchase. The platform itself (phase 4) is planned separately in a private repo.

### Problem Frame

Product Mapping today ties one raw receipt name to one Grocy product (`src/receipt_radar/grocy_store.py`, `<data_dir>/grocy/mappings.json`, keyed by name alone). On 2026-12-17 the offer check against André's 79 Kaufland receipts showed that this breaks. Kaufland prints "Milka Haselnuss" for both the 100 g bar (0.79) and Milka Maxx (2.99–3.29). Of the 261 names bought at least three times, 37 have a price history that spans a factor of 2 or more ("Kromb.Nat.Radl.0,0" 0.89 vs 17.99, "Toffifee" 0.99 vs 4.79). The Price Integrity median (`src/receipt_radar/price_integrity.py`) mixes sizes, so its verdicts can be wrong, and "Toffifee" sends both sizes to a single Grocy product. Mapping also works only with Grocy configured, although verdicts need it without Grocy. Every installation would also redo the same mapping work, which is why ADR 0009 introduced the shared catalog. The offer check before a purchase needs the same Product identity, because one Kaufland offer number covers several Products.

### Requirements

**Products and mapping**

- R1. A Product is one variety in one pack size, with an optional pack size, an optional EAN and at most one Grocy link. Several Products may link to the same Grocy product.
- R2. A Product Mapping is keyed by retailer and raw receipt name. It points either to one or more Products or to a Non-Product Line.
- R3. When a name maps to several Products, the line's effective unit price picks the Product whose Price Band contains it. If the price fits none of them or several, the user is asked about that line, and the answer extends that Product's band.
- R4. Mapping works without Grocy configured. Linking a Product to Grocy (choose an existing Grocy product or create one with Grocy Product Defaults) is a separate, optional step.
- R5. A receipt name nobody has decided on acts as its own Product for verdicts and price history, until the user maps it or the catalog does.
- R6. Discounts, deposits and bottle returns are Non-Product Lines. A discount line still lowers the effective price of the item it follows.

**Migration**

- R7. On the first start after the upgrade, each existing Grocy mapping becomes one Product with the same Grocy link, and every skip becomes a Non-Product Line or a Product marked "not in Grocy". No Grocy link is lost and nothing is created in Grocy.
- R8. Names bought at least three times whose effective unit prices span a factor of 2 or more are flagged once for review. The user either splits them into several Products or confirms that one Product is right. Non-Product Lines are never flagged.

**Analytics and Grocy**

- R9. Price Integrity Check compares per Product and store. A line whose Product is still ambiguous gets no verdict.
- R10. Item Price History shows one page per Product. The receipt names the Product appeared under stay visible on that page.
- R11. Grocy Push Readiness requires every line to be decided by the user, the migration or the catalog: mapped to a Product or marked as a Non-Product Line, with no ambiguous price left. Lines covered only by R5's implicit Product, and lines still ambiguous, block it. When Grocy is configured, every Product on the receipt also needs a Grocy-link decision: linked to a Grocy product, or explicitly "not in Grocy". This applies whether the Product came from the user, the migration or the catalog. Products marked "not in Grocy" are never pushed.

**Shared Product Catalog (phase 2)**

- R12. An installation downloads the whole catalog for each retailer it has receipts from and never looks up single names. It identifies itself with an Installation Key it obtains anonymously on first start.
- R13. A mapping the user decided wins over the catalog on that installation. Names the user never decided follow the catalog. When the catalog disagrees with a user decision, the user is told once and chooses which to keep.
- R14. Deciding a name the catalog doesn't know, or a price outside its band, queues a Mapping Submission. It holds the retailer, receipt name, Product and price paid, and never the date, the store or anything about the user.

**Offers (phase 3)**

- R15. The installation fetches its own store's Kaufland offers directly from Kaufland and never through the platform. The store is the one the user's Kaufland receipts come from.
- R16. Each Offer covers one or more Products, taken from the catalog or confirmed once by the user. The user gets one verdict per covered Product they have bought before, against their own history at that store.
- R17. A Loyalty Card is detected per retailer from receipt discount lines and can be overridden in a setting. With a card the Offer's card price is compared, otherwise its regular price.
- R18. An Offer for another pack size of the same Product Line is compared per unit when both pack sizes are known. Product Lines come from the catalog only, so without catalog data other pack sizes are "not comparable".

### Key Decisions

- **Many Products may link to one Grocy product.** Sizes the user doesn't tell apart at home feed one Grocy stock, and receipt-radar still keeps them apart for prices. (session-settled: user-approved — chosen over one Grocy product per Product: the glossary only limits each Product to one link, and forcing separate Grocy products adds clutter for no gain) Governs R1.
- **Undecided names act as implicit one-to-one Products.** All ~170 unmapped names get verdicts right away without anyone mapping them first. (session-settled: user-approved — chosen over verdicts only for mapped names: most names are unambiguous, so waiting for a decision would empty the Analytics Surface) Governs R5, R11.
- **Only names that span a 2× price range are flagged for splitting, and Price Bands from the user's own history pick the Product.** The catalog's bands replace them in phase 2. (session-settled: user-approved — chosen over reviewing every name: 37 of 261 is a manageable one-time review) Governs R3, R8.
- **Item Price History is per Product, not per name.** (session-settled: user-approved — chosen over keeping per-name pages: a per-name chart mixes the Milka bar and Milka Maxx exactly as the old median did) Governs R10.
- **A Product's Grocy link has an explicit "not in Grocy" state, and a Grocy user's receipt waits for that choice.** Otherwise turning on the catalog would quietly stop Grocy stock for every name it resolves. (session-settled: user-approved — chosen over counting catalog-resolved lines as decided without a link choice: catalog Products never had the "keep out of Grocy" choice offered) Governs R11.
- **The mapping key is retailer plus name, not store plus name.** (session-settled: user-approved — chosen over per store: a retailer prints the same name at every store, and verdicts still compare per store) Governs R2, R9.
- **The catalog download and submission formats are a versioned JSON spec in the public repo. Client tests run against a stub.** (session-settled: user-approved — chosen over a private spec: the AGPL client has to parse the format anyway, and only the data is kept private) Governs R12, R14.

### Scope Boundaries

- No change to any Retailer Parser. Receipt lines still carry no article number or EAN for Kaufland.
- No automatic unit or size conversion for Grocy pushes. `quantity` is pushed as-is, as today.
- No suggestions for a cheaper similar product from another variety or brand (glossary, Product Line).
- Offers only for Kaufland. REWE and EDEKA block automated access (hub, 2026-12-16), and Lidl's offers exist only as a free-form PDF.
- No HA Notification Hook event for offer verdicts. The hook isn't built yet.
- No local Product Line grouping. Product Lines live in the catalog (glossary).
- Considered and not built: a redirect from old `items/:slug` links. They show "No price history", which the owner notices at once on a personal site. A scheduled daily offer fetch: the manual fetch covers weekly offers, and a schedule can be added later without touching stored data. Encryption or watermarking of the downloaded catalog (ADR 0009 rejects both). Automatic verification of submissions by agreement between installations, which needs accounts first. EAN matching through Grocy barcodes, which only helps the few products with a barcode in Grocy and can be added once Offers exist.

#### Deferred to Follow-Up Work

- Phase 4: the platform (catalog service, Installation Key issuance, submission review queue, Price Band building) in a new private repository (ADR 0004). It implements the spec from U10. Seeding the Kaufland catalog from André's migrated mappings happens there.
- Lidl offers from the flyer PDF, using word coordinates (hub, 2026-12-16).
- Linking an Installation Key to an account, which comes with a paid tier (SaaS/monetization session parked).
- A setting that pushes a receipt to Grocy automatically once every Product on it is mapped and linked, even without a decision that made it ready. Until then such receipts wait on the Grocy tab for the user to push them (decided 2026-12-18).

### Outstanding Questions

- Deferred to phase 2, not blocking phase 1: should sending Mapping Submissions be on by default or need an explicit opt-in on each installation? The glossary says an installation "may" send them. U11 builds the outbox either way. The decision only sets the default of one setting.
- Deferred to phase 3: does Kaufland reuse an offer number (`klNr`) across weeks? U14 keys confirmations by `klNr` and records the sales period. If numbers are reused for other products, confirmations need the period in their key. To check, save next week's offers and compare them.
- Deferred to phase 3, before offer-coverage submissions go out: are Kaufland offer numbers the same nationwide? If they vary by region, the offer numbers an installation submits reveal roughly where its owner shops, which ADR 0009 rules out. The `klNr` reuse check above can answer it: compare saved offers from stores 7930 and 4193.
- Not blocking: Milka Maxx's weight (only needed for a per-unit comparison in R18) and the EU database-right check by a lawyer (platform terms of use, phase 4).

---

## Planning Contract

### Key Technical Decisions

- KTD1. **Local state moves into a new products store, separate from Grocy state.** Products, mappings, per-line assignments, Price Band observations, Non-Product Lines and split reviews live in `<data_dir>/products/` as JSON files with a `schema_version`, following the one-file-per-concern JSON style of `GrocyStore`. `GrocyStore` keeps only push state and Grocy Product Defaults. A local SQLite database was considered and rejected: the data is small (hundreds of names), and JSON keeps the whole store readable and diffable like the rest of the data dir.
- KTD2. **One pure resolver decides what every line is.** It takes a receipt, the products store and (from phase 2) the catalog, and returns one outcome per line: a decided Product, an implicit Product (R5), an ambiguous line with candidate Products, or a Non-Product Line. It also returns where the decision came from: user, migration, catalog or implicit. Price Integrity, the export, Grocy Push Readiness and the pending list all call it, so they can't disagree. A discount line (no `tax_class`) is always a Non-Product Line, whatever its name, because `attach_item_discounts` already identifies it structurally.
- KTD3. **Retailer is `Store.name`.** The parsers already set it to "Kaufland", "REWE", "EDEKA" or "Lidl". Store-level scoping for verdicts keeps using `store.street or store.name`, as today.
- KTD4. **Product ids are opaque strings.** Local Products get `local-<uuid4>`, and catalog Products use the catalog's ids. An implicit Product has no stored record. Its key is derived from retailer and name, so it never needs migrating when the user later decides the name. Deciding a name moves its history under the decided Product, because the resolver is re-run on every read and nothing is copied.
- KTD5. **A split stores its price boundaries, and local Price Bands come from them.** Splitting a name into several Products is the only way to map one name to more than one Product locally. The user sets one price boundary between each pair of neighboring Products, stored with the split review. Each Product's local band under that name is the range between its boundaries, open at the outer ends. A price rise of a few cents or a deeper discount stays on the same side and doesn't create a new ambiguous line. A line can be ambiguous only under catalog bands (phase 2, KTD10) that leave a gap or overlap. Per-line answers are stored as assignments keyed by receipt id and line index, and they also store the line's receipt name. An assignment whose name no longer matches the line at that index is ignored, because a re-parse with `ingest --overwrite` can shift lines. An answer to an ambiguous line under a catalog band also queues a Mapping Submission (R14), which is how that band grows (R3).
- KTD6. **Migration runs automatically, exactly once, and keeps the old file.** On startup (server, `web-data` and any CLI command that reads mappings), `<data_dir>/grocy/mappings.json` is converted and then renamed to `mappings.v1.json`. The migration holds an exclusive lock file in `<data_dir>/products/`, so two commands starting together can't both migrate and write different `local-` ids. The products store's `schema_version` marks the migration as done, so a rerun does nothing. Each mapped name becomes its own Product (name = raw name, decided by the migration), even when two names point to the same Grocy product, as many-to-one allows (R1). A skip becomes a Non-Product Line when the name is in the built-in Non-Product list (KTD7). Otherwise it becomes a Product marked "not in Grocy", because skipping it was the user's choice to keep it out of Grocy.
- KTD7. **A built-in Non-Product list stands in for the catalog until phase 2.** It is a small per-retailer list in the client: the seven known Kaufland skips ("K Card Rabatt", "K Card XTRA Rabatt", "Mengenrabatt", "Artikelrabatt", "Pfandartikel", "Leergut Getränke", "Leergut Mopro"), plus REWE/EDEKA/Lidl equivalents found in the test fixtures. The resolver treats these names as Non-Product Lines on any installation, even before a user decision. From phase 2 the catalog's Non-Product Lines take over, and the list stays as the offline fallback.
- KTD8. **The catalog format is a versioned JSON document per retailer, specified in `docs/catalog-format.md`.** It contains a `format_version` (integer major), a `catalog_version` and per-retailer Products (id, name, pack size, EAN, Product Line id), Product Lines, mappings (receipt name → Products with Price Bands), Non-Product Lines and offer coverage (offer number → Product ids). The submission format is specified alongside it, in two shapes. A mapping submission holds retailer, receipt name, Product and price paid. An offer-coverage submission holds retailer, offer number and covered Product ids, never the sales period, store or date. The client refuses an unknown major version and ignores unknown fields. Each Mapping Submission carries the submitting installation's local Product id. Accepted catalog Products list only the SHA-256 of each local id they came from, never the raw id. The client aliases its `local-` Product to the catalog Product when one of its own ids hashes to a listed value, without rewriting history. Since every installation downloads the whole catalog, raw ids would let anyone submit against another installation's Products. The client ignores an origin hash listed on more than one catalog Product.
- KTD9. **The platform is off unless configured.** The client reads the platform's base URL from `RECEIPT_RADAR_PLATFORM_URL`. When it is unset, no Installation Key is requested, nothing is downloaded or sent, and the app behaves exactly as after phase 1. This mirrors how Grocy is optional (`GrocyClient.from_env`). Tests use an `httpx.MockTransport` stub of the spec and never contact a real host.
- KTD10. **Precedence: user and migration decisions, then catalog, then the built-in list, then implicit.** Migration decisions are the user's own decisions from the old Grocy picker, so they rank with user decisions and keep their "migration" source label. Disagreements between either and the catalog become conflict items. Each item is shown once, keyed by name and the catalog entry's version, and the user's choice is stored. A later catalog change to the same entry produces a new conflict.
- KTD11. **Offers are fetched by a Kaufland module in the client, ported from the prototype `kaufland_offers.py`.** It does a plain GET of `filiale.kaufland.de/angebote/uebersicht.html` with the cookie `x-aem-variant=DE<store>` and parses the `window.SSR` `OfferTemplate` JSON, which holds this week's and next week's offers. The store number comes from the newest Kaufland receipt id (`kaufland-<store>-…`). Fetching is manual only, from a button and a CLI command.
- KTD12. **Offer coverage without the platform is confirmed by the user.** Candidate Products are proposed by token overlap between the offer's title and subtitle and the user's Product names and receipt names. The prototype's `match_offers.py` showed that name matching alone produces false pairs ("Franzbrötchen" with French wine), so a candidate is never used until the user confirms it. A confirmation is stored by `klNr` and queued as a submission (R14).

### High-Level Technical Design

Where a line's meaning comes from, and who reads it:

```mermaid
flowchart TB
  subgraph Sources[Decision sources, highest first]
    U[User and migration decisions<br/>products store]
    C[Product Catalog<br/>per retailer, phase 2]
    B[Built-in Non-Product list]
  end
  R[Line resolver<br/>pure, per receipt]
  U --> R
  C --> R
  B --> R
  R --> PI[Price Integrity<br/>per Product and store]
  R --> EX[Web export<br/>product id on each line]
  R --> GR[Grocy Push Readiness<br/>and push]
  R --> PE[Pending decisions<br/>Mapping page]
  R --> OV[Offer verdicts<br/>phase 3]
  EX --> IH[Item Price History<br/>per Product]
```

How the resolver settles one line:

```mermaid
flowchart TB
  A[Line] --> D{Discount line<br/>no tax class?}
  D -->|yes| N[Non-Product Line]
  D -->|no| E{Per-line assignment<br/>with matching name?}
  E -->|yes| P[That Product]
  E -->|no| K{Mapping for<br/>retailer + name?}
  K -->|Non-Product| N
  K -->|none| I[Implicit Product<br/>retailer + name]
  K -->|one Product| P
  K -->|several| BND{Effective unit price inside exactly one band?<br/>split boundaries, or catalog bands}
  BND -->|yes| P
  BND -->|no| AMB[Ambiguous:<br/>ask the user]
```

Precedence between sources applies at the "Mapping for retailer + name?" step (KTD10). A missing mapping falls back to the built-in list, then to an implicit Product.

### Implementation Constraints

- Money stays `Decimal` on the Python side, as in earlier plans. Effective unit price is the existing `_effective_unit_price` / `attach_item_discounts` logic. Don't duplicate it.
- No test reads `data/receipt-radar/` or other gitignored data. Migration tests build their own v1 `mappings.json` in `tmp_path`. A one-off dry run against André's real data is part of U3's verification, outside the test suite.
- Frontend commands need Node from `nvm use system` (`package.json` engines), per the Grocy Stock Push plan.
- `CONTEXT.md` stays a glossary: term changes only, no implementation details.

---

## Implementation Units

| U-ID | Title | Key files | Depends on |
|---|---|---|---|
| U1 | Products store | `src/receipt_radar/products.py` | — |
| U2 | Line resolver | `src/receipt_radar/product_resolution.py` | U1 |
| U3 | Migration from v1 mappings | `src/receipt_radar/product_migration.py` | U1, U2 |
| U4 | Price Integrity per Product | `src/receipt_radar/price_integrity.py` | U2 |
| U5 | Grocy push through Products | `grocy.py`, `grocy_store.py` | U2, U3 |
| U6 | Mapping and product API | `src/receipt_radar/server.py` | U2, U3, U5 |
| U7 | Export and Item Price History per Product | `export.py`, `ItemPage.tsx`, `receipts.ts` | U2, U4 |
| U8 | Mapping page | `web/src/pages/MappingPage.tsx` | U6 |
| U9 | Docs for phase 1 | `CONTEXT.md`, `README.md` | U1–U8 |
| U10 | Catalog format spec and local catalog store | `docs/catalog-format.md`, `catalog.py` | U2 |
| U11 | Platform client and outbox | `platform_client.py` | U10 |
| U12 | Submissions and catalog conflicts | `server.py`, `MappingPage.tsx` | U8, U11 |
| U13 | Kaufland offer fetcher | `src/receipt_radar/offers_kaufland.py` | — |
| U14 | Offer coverage and Loyalty Card | `src/receipt_radar/offers.py` | U2, U10, U13 |
| U15 | Offer verdicts and Offers page | `offers.py`, `OffersPage.tsx` | U4, U14 |

### Phase 1: Products offline

### U1. Products store

**Goal:** persist Products, mappings, per-line assignments, Non-Product decisions and split reviews locally (KTD1).

**Requirements:** R1, R2, R6, R8

**Dependencies:** none

**Files:**
- Create: `src/receipt_radar/products.py`
- Test: `tests/test_products.py`

**Approach:**
- Models: Product (id, name, optional pack size value and unit, optional EAN, Grocy link with three states: undecided, linked to a Grocy product id, or "not in Grocy" (R11), origin), a mapping per retailer and name (Product ids or Non-Product, decided by, decided at), per-line assignments (receipt id + line index → Product id, plus the line's receipt name, KTD5), split reviews (retailer + name → flagged, split with its price boundaries, or confirmed as one).
- One JSON file per concern under `<data_dir>/products/`, plus `schema_version`. Store methods create Products, set or clear a Grocy link, decide a mapping, assign a line, record a split review.
- Product ids per KTD4.

**Patterns to follow:** `GrocyStore` in `src/receipt_radar/grocy_store.py` (pydantic models, `model_dump(mode="json")`, directory created in `__init__`).

**Test scenarios:**
- Creating a Product and reading it back keeps every field, `Decimal` pack size included.
- Two Products linked to the same Grocy product id are both stored and both returned (R1, many-to-one).
- Deciding the same retailer and name twice keeps only the latest decision.
- The same name at two retailers is two separate mappings (R2).
- A per-line assignment survives a reload and is found by receipt id and index, with its stored receipt name.
- A split review stores its price boundaries in order and returns them unchanged.
- An empty data dir returns no Products and no mappings, and reports schema version 0.

**Verification:** store round-trips all models, and an empty directory behaves as a fresh install.

### U2. Line resolver

**Goal:** one pure function that tells every consumer what each line of a receipt is (KTD2, KTD3, KTD5, KTD7).

**Requirements:** R2, R3, R5, R6

**Dependencies:** U1

**Files:**
- Create: `src/receipt_radar/product_resolution.py`, `src/receipt_radar/non_product_names.py` (built-in list, KTD7)
- Test: `tests/test_product_resolution.py`

**Approach:**
- Follow the second diagram in High-Level Technical Design. The resolver reuses `attach_item_discounts` from `price_integrity.py` to pair items with discounts and compute effective unit prices.
- The source order in KTD10 is fixed now. The catalog source is an optional argument, `None` until U10.
- Local Price Bands come from split boundaries per KTD5. No pass over other receipts is needed.

**Execution note:** implement test-first, because this is the one place every later unit relies on.

**Test scenarios:**
- A name with no mapping resolves to an implicit Product keyed by retailer and name, with source "implicit" (R5).
- A discount line (no `tax_class`) resolves to a Non-Product Line even when its name has a Product mapping.
- "Pfandartikel" on a Kaufland receipt resolves to a Non-Product Line from the built-in list with no user decision.
- A name mapped to one Product resolves to it whatever the price.
- "Milka Haselnuss" split into the 100 g bar and Milka Maxx with a boundary at 1.50 resolves 0.79 to the bar and 3.29 and 1.99 to Maxx. A later price of 1.09 still resolves to the bar (R3).
- A mapping with two Products and no boundaries (the shape catalog bands produce, with a gap at 1.99) makes a 1.99 line ambiguous and lists both Products.
- A per-line assignment wins over the boundaries.
- A per-line assignment whose stored receipt name differs from the line now at that index is ignored, and the line falls back to its mapping.
- A discounted purchase uses the effective price after its discount line when picking the band.
- The same name on a REWE receipt doesn't use the Kaufland mapping (R2).

**Verification:** every outcome type and source in the diagram is covered by a test.

### U3. Migration from v1 mappings

**Goal:** convert André's existing Grocy mappings into Products once, without losing a Grocy link, and flag names for splitting (KTD6).

**Requirements:** R7, R8

**Dependencies:** U1, U2

**Files:**
- Create: `src/receipt_radar/product_migration.py`
- Modify: `src/receipt_radar/server.py` (`create_app` runs the migration), `src/receipt_radar/cli.py` (commands that read mappings run it)
- Test: `tests/test_product_migration.py`

**Approach:**
1. If `schema_version` already says migrated, return.
2. Read `<data_dir>/grocy/mappings.json` (format: name → `grocy_product_id`, `skipped`, `resolved_at`). Each mapped name becomes one Product (name = raw name) with that Grocy link and a mapping decided by the migration. The retailer comes from the receipts the name appears on, so a name seen at two retailers gets a mapping at each one, pointing to the same Product.
3. Skips follow KTD6. A receipt that already has a push-state file gets an "unlinked" entry (U5) for every line whose skipped name became a Product marked "not in Grocy". Without it, linking that Product later would push the old purchase, because v1 never recorded skipped lines.
4. Write the store, set `schema_version`, rename the old file to `mappings.v1.json`. All of this runs under the lock from KTD6.

The R8 split check is not part of the migration. It lives in this module as a function that U6's pending list runs on every read: any non-Non-Product name with at least three non-discount purchases, a max effective unit price at least twice the min, and no stored split review is flagged. Names that cross the threshold after the upgrade are caught that way too.

**Test scenarios:**
- Three mapped names → three Products with matching Grocy ids, and the v1 file renamed (R7).
- Two names mapped to the same Grocy product id → two Products, both linked to it.
- The skip "K Card Rabatt" → Non-Product Line. A skip "Tragetasche" (not in the built-in list) → Product marked "not in Grocy".
- The split check flags a name bought at 0.89, 0.95 and 17.99. One bought at 0.89 and 17.99 only (two purchases) is not flagged until a third purchase arrives. "Pfandartikel" and names with a stored split review are never flagged (R8).
- A receipt pushed under v1 with a skipped "Tragetasche" line, migrated and then linked to Grocy, pushes nothing for that line.
- Running the migration twice changes nothing the second time, and a second process waiting on the lock finds the migration done.
- A data dir with no v1 file migrates to an empty, migrated store.

**Verification:** tests pass, and a dry run on a copy of `data/receipt-radar/` (run by hand, not in the suite) reports 87 Products with 87 Grocy links, 7 Non-Product Lines, and a flagged set close to the 37 names from the 2026-12-17 analysis. Any difference from 37 is explained before going on.

### U4. Price Integrity per Product

**Goal:** verdicts compare a Product against its own history at the same store (R9).

**Requirements:** R9

**Dependencies:** U2

**Files:**
- Modify: `src/receipt_radar/price_integrity.py`
- Test: `tests/test_price_integrity.py`

**Approach:**
- `compute_verdicts` takes the resolver (or a resolution per receipt) and keys observations by (Product key, store key) instead of (name, store key). Thresholds (−5 % / +5 %) and the ≥2 prior observations rule don't change.
- Ambiguous lines contribute no observation and get no verdict.
- Rewrite the module docstring's claim that a size change always changes the name. It is wrong for Kaufland ("Milka Haselnuss"). Products now handle it.

**Test scenarios:**
- Existing tests still pass when every name is its own implicit Product (no behavior change for unambiguous names).
- "Milka Haselnuss" with bar purchases at 0.99, 0.99, 0.99 and Maxx purchases at 3.29, 3.29: a discounted bar at 0.79 gets "genuine" against a 0.99 median, not against a median that mixes in 3.29.
- Two names mapped to one Product share one history, so a third purchase under either name has two prior observations.
- An ambiguous line gets no verdict and doesn't count as a prior observation for later lines.

**Verification:** verdicts for the Milka case match the per-Product median, and all existing scenarios still pass.

### U5. Grocy push through Products

**Goal:** Grocy Push Readiness and the push itself go through the resolver and the Product's Grocy link (R11). `GrocyStore` no longer owns mappings.

**Requirements:** R4, R11

**Dependencies:** U2, U3

**Files:**
- Modify: `src/receipt_radar/grocy.py`, `src/receipt_radar/grocy_store.py`
- Test: `tests/test_grocy.py`, `tests/test_grocy_store.py`

**Approach:**
- `push_readiness` is true only when no line is implicit or ambiguous and every Product on the receipt has a Grocy-link decision (R11).
- A decision and the Grocy links it sets are saved before any push (U6), so the receipt that triggered a decision pushes to the new link.
- `push_receipt` pushes lines whose Product has a Grocy link. Non-Product Lines are skipped and not recorded, as skips are today. A line whose Product has no link at push time gets a push-state entry "unlinked", which retries treat like "pushed". Otherwise a link added later would push stale stock, which `push_receipt`'s "everything not yet pushed" rule would allow today.
- The two resolve-and-push functions become "after a decision, push every receipt that just became ready": one entry point called after any mapping, assignment or Grocy-link change.
- Creating a Grocy product with defaults stays, now attached to a Product.
- Remove `ProductMapping` and the mapping methods from `GrocyStore`. Push state and defaults stay.

**Patterns to follow:** existing fake Grocy client in `tests/test_grocy.py`.

**Test scenarios:**
- A receipt whose lines are all decided (one Product with a link, one marked "not in Grocy", one Non-Product Line) is ready. Only the linked line is pushed.
- A receipt with one implicit line is not ready and pushes nothing.
- A receipt whose lines are all decided but one of whose Products has an undecided Grocy link is not ready. Marking that Product "not in Grocy" makes it ready, and the line is recorded as "unlinked".
- A receipt with an ambiguous "Milka Haselnuss" line becomes ready once that line is assigned, and the push goes to the assigned Product's Grocy product.
- Two Products linked to one Grocy product push two stock entries to the same Grocy id.
- A receipt pushed while one of its Products had no Grocy link records that line as not pushed because unlinked. Adding the link later doesn't push that old line on a retry, so Grocy never receives months-old stock.
- Deciding a new name together with a Grocy link pushes the triggering receipt's line to that Grocy id and records no "unlinked" entry.
- Retry still re-attempts only failed lines.

**Verification:** Grocy tests pass with the new readiness rule, and no test reads `GrocyStore` mappings any more.

### U6. Mapping and product API

**Goal:** the server exposes mapping decisions independently of Grocy, plus Grocy linking as a separate step (R4).

**Requirements:** R3, R4, R8, R11

**Dependencies:** U2, U3, U5

**Files:**
- Modify: `src/receipt_radar/server.py`
- Test: `tests/test_server.py`

**Approach:**
- `GET /api/mappings/pending`: ambiguous lines (with candidate Products, price and date), names flagged by U3's split check (with the name's price list), and names to decide (implicit names on receipts not yet pushed), in that order. Names to decide are sorted by purchase count, highest first. The response includes the total count for the nav tab.
- `POST /api/mappings`: decide retailer + name → an existing Product, a new Product or a Non-Product Line.
- `POST /api/mappings/lines`: assign one line to an existing or new Product.
- `POST /api/mappings/splits`: split a name into Products with price boundaries, or confirm one Product. A boundary that leaves a Product with no past purchase is rejected with 422.
- The pending list also includes Products on unpushed receipts whose Grocy link is undecided, when Grocy is configured.
- `POST /api/mappings` and `POST /api/mappings/splits` take a Grocy-link decision per Product: an existing Grocy id, create new with defaults, or "not in Grocy". The decision and its links are saved before the push runs.
- `GET /api/products`, `PUT /api/products/{id}` (name, pack size, EAN), `PUT /api/products/{id}/grocy-link` (existing Grocy id, create new with defaults, or remove).
- Every decision endpoint runs the push from U5 when Grocy is configured, and the web export so receipts.json reflects it. Only the Grocy-link endpoints return 503 without Grocy.
- Remove `/api/grocy/mappings` and `/api/grocy/pending`'s unresolved list. `/api/grocy/pending` keeps failed pushes for the retry view.

**Test scenarios:**
- With Grocy unconfigured, deciding a mapping succeeds and the pending list shrinks (R4). Linking a Product to Grocy returns 503.
- Splitting "Toffifee" into two Products with a boundary at 2.50 leaves no ambiguous lines and removes it from the flagged list.
- A boundary below every past price is rejected with 422.
- After a third purchase of a name bought at 0.89 and 17.99 is ingested, the name appears as flagged in the pending list.
- With Grocy configured, deciding a new Product with a Grocy link in one request pushes the receipt that became ready to that Grocy id.
- Assigning an ambiguous line removes it from pending and returns the receipts pushed as a result.
- A Grocy link to an existing Grocy id is accepted for a second Product already linked to that id.
- An unknown Product id returns 404, and a decision that names a retailer with no receipts returns 422.

**Verification:** endpoint tests cover each route. With Grocy unset, the server starts and serves every non-Grocy route.

### U7. Export and Item Price History per Product

**Goal:** the static site sees which Product each line is and shows one Item Price History per Product (R10).

**Requirements:** R9, R10

**Dependencies:** U2, U4

**Files:**
- Modify: `src/receipt_radar/export.py`, `src/receipt_radar/cli.py` (`web-data` passes the products store)
- Modify: `web/src/lib/types.ts`, `web/src/lib/receipts.ts`, `web/src/pages/ItemPage.tsx`, `web/src/components/CommandMenu.tsx`, `web/src/App.tsx`
- Test: `tests/test_server.py` (export through upload), `web/src/lib/receipts.test.ts`, `web/src/components/CommandMenu.test.tsx`

**Approach:**
- Each exported line gets `product_key`, `product_name` and `product_status` (decided, implicit, ambiguous, non_product), next to `price_verdict`.
- `itemPriceHistory` groups by `product_key` instead of name.
- Route `items/:key` shows one Product, its pack size, and the receipt names it appeared under. Ambiguous lines are left out of every chart.
- ⌘K finds Products by Product name and by any of their receipt names. Each result shows the pack size, when known, and the usual price range, so the two Milka Haselnuss Products can be told apart. Old `items/:slug` links show "No price history".

**Test scenarios:**
- Two receipt names mapped to one Product produce one history with observations from both.
- One name split into two Products produces two histories.
- Non-Product lines appear in no history.
- Searching "Haselnuss" in ⌘K lists both Milka Products, each with its own price range.

**Verification:** the site builds, and the item page for a split name shows two separate charts in a manual check with `playwright-cli`.

### U8. Mapping page

**Goal:** one place to decide names, answer ambiguous prices, review flagged splits and link Products to Grocy (R3, R4, R8).

**Requirements:** R3, R4, R8, R11

**Dependencies:** U6

**Files:**
- Create: `web/src/pages/MappingPage.tsx`, `web/src/lib/mapping.ts`
- Modify: `web/src/pages/GrocyPage.tsx` (keeps failed-push retry only), `web/src/lib/grocy.ts`, `web/src/components/Layout.tsx`, `web/src/App.tsx`
- Test: `web/src/pages/MappingPage.test.tsx`, `web/src/lib/mapping.test.ts`, `web/src/pages/GrocyPage.test.tsx`

**Approach:**
- Sections in the order the pending API returns them: lines with an ambiguous price, names flagged for a split check, names to decide, then (with Grocy connected) Products waiting for a Grocy choice.
- A decision picks an existing Product, creates one (name and optional pack size) or marks a Non-Product Line. When Grocy is connected, the same row has a Grocy field (pick a Grocy product, create one, or "not in Grocy"), which must be filled before saving. It is sent in the same request as the decision (U6). It reuses the existing `Command` search-as-you-type picker against `/api/grocy/search`, and its "create new" path. A Grocy product already linked to another Product stays selectable, because many-to-one is allowed.
- An ambiguous row offers its candidate Products, plus "another Product" and "new Product" for a price that fits none.
- The split check shows the name's past prices sorted, and the user places a divider between two rows for each extra Product. A live preview shows each resulting Product's purchase count and price range. Each Product needs a name, the pack size is optional, and the confirm button stays disabled while any Product would have no purchases.
- New nav tab "Mapping", showing the pending count from the API. The Grocy tab stays for push failures and settings.

**Patterns to follow:** `GrocyPage.tsx` and its test's fetch-mocking style.

**Test scenarios:**
- Deciding a name without Grocy configured works, and no Grocy step is shown.
- With Grocy connected, deciding a name with an existing Grocy product posts the decision and the link in one request.
- An ambiguous line shows both candidate Products with their usual price ranges, and choosing one removes the row. Choosing "new Product" creates it and assigns the line.
- The split check for "Toffifee" with a divider between 0.99 and 4.79 previews two Products and posts them with that boundary. A divider above the highest price keeps the button disabled.
- The nav tab shows the pending count, and it drops after a decision.
- An API error shows its `detail` text and leaves the row in place.

**Verification:** component tests pass, and a manual `playwright-cli` pass over the migrated real data shows the flagged names and a working split.

### U9. Docs for phase 1

**Goal:** the glossary and README describe how mapping works now.

**Requirements:** R10

**Dependencies:** U1–U8

**Files:**
- Modify: `CONTEXT.md` (Item Price History, Price Band), `README.md` (Grocy section: mapping without Grocy, many-to-one, migration note)

**Approach:** term wording only in `CONTEXT.md`, no implementation details. Item Price History becomes per Product. Price Band says that until the catalog supplies one, the band comes from the user's own split of that name (a user-approved decision).

**Test expectation:** none -- documentation only.

**Verification:** no glossary term contradicts R1–R11.

### Phase 2: Shared Product Catalog, client side

### U10. Catalog format spec and local catalog store

**Goal:** fix the catalog and submission formats as a public spec (KTD8), store downloaded catalogs per retailer, and let the resolver use them (KTD10).

**Requirements:** R12, R13

**Dependencies:** U2

**Files:**
- Create: `docs/catalog-format.md`, `src/receipt_radar/catalog.py`, `tests/fixtures/catalog/kaufland-v1.json`
- Modify: `src/receipt_radar/product_resolution.py`
- Test: `tests/test_catalog.py`, `tests/test_product_resolution.py`

**Approach:**
- The spec defines both JSON documents, `format_version` rules (refuse unknown major, ignore unknown fields) and the alias field from KTD8.
- `catalog.py` validates and stores one file per retailer under `<data_dir>/catalog/`.
- The resolver applies precedence per KTD10 and reports conflicts. The catalog's Non-Product Lines replace the built-in list where present.

**Test scenarios:**
- A valid fixture loads, and an unknown extra field is ignored.
- A document with `format_version` 2 is refused and the previous catalog stays in use.
- A name the user never decided resolves through the catalog with the catalog's band.
- A user decision that differs from the catalog wins and yields one conflict item.
- A migrated mapping that differs from the catalog yields one conflict item, and the line keeps the migrated Product and its Grocy link.
- With Grocy configured, a receipt whose name the catalog newly resolves is not ready until that catalog Product gets a Grocy-link decision (R11).
- A catalog Product listing the SHA-256 of a local id makes the resolver treat that `local-` Product as the catalog Product. The same hash listed on two catalog Products is ignored.
- The fixture contains no raw local id, and both submission shapes in the spec match `docs/catalog-format.md`.

**Verification:** the resolver tests from U2 still pass with no catalog loaded.

### U11. Platform client and outbox

**Goal:** obtain the Installation Key, download catalogs per retailer and send queued submissions, all switched off unless configured (KTD9).

**Requirements:** R12, R14

**Dependencies:** U10

**Files:**
- Create: `src/receipt_radar/platform_client.py`
- Modify: `src/receipt_radar/server.py` (sync on startup and daily), `src/receipt_radar/cli.py` (`catalog sync` command)
- Test: `tests/test_platform_client.py`

**Approach:**
- The key is requested on first sync and stored in `<data_dir>/platform/installation.json`.
- The download covers only retailers present in the user's receipts and sends the last `catalog_version` so the server can answer "unchanged".
- The outbox is a JSON file of pending submissions. A send removes only the entries the server acknowledged.
- Each entry gets its own random hold of 1 to 14 days before it may be sent. Otherwise one receipt's new names would arrive together within a day of the purchase, and the platform could rebuild part of the receipt and its date (R14).
- The sending default (opt-in or on) is an Outstanding Question, so it is one setting.

**Patterns to follow:** `GrocyClient` (`from_env`, `httpx`), tests with `httpx.MockTransport`.

**Test scenarios:**
- Without `RECEIPT_RADAR_PLATFORM_URL`, sync makes no request and reports "platform off".
- First sync requests a key, stores it and reuses it on the second sync.
- Receipts from Kaufland and REWE only → exactly two catalog downloads. No request ever contains a receipt name.
- A submission request body contains retailer, name, Product and price, and no date, store or receipt id (R14).
- A failed send keeps the entries, and a partly acknowledged send removes only the acknowledged ones.
- Entries queued together are not sent until their own holds expire. With a fixed random seed, entries queued at the same moment go out in different syncs.
- A 429 from the stub leaves the current catalog in place and is logged.

**Verification:** all platform traffic in tests goes through the stub, and the app runs unchanged with the variable unset.

### U12. Submissions and catalog conflicts

**Goal:** user decisions feed the outbox, and catalog conflicts are shown once on the Mapping page (R13, R14).

**Requirements:** R13, R14

**Dependencies:** U8, U11

**Files:**
- Modify: `src/receipt_radar/server.py`, `src/receipt_radar/products.py`, `web/src/pages/MappingPage.tsx`, `web/src/lib/mapping.ts`
- Test: `tests/test_server.py`, `web/src/pages/MappingPage.test.tsx`

**Approach:**
- A decision queues a submission when the catalog doesn't know the name, or when the price is outside the catalog band for the chosen Product.
- The migration's decisions are checked once, on the first sync after the platform is configured. That check runs after that sync's catalog download, and only decisions that meet the same condition are queued. The empty first catalog lets André's mappings seed it (ADR 0009). Later users send only what the catalog lacks, never their whole mapping list.
- A conflict section on the Mapping page shows both mappings side by side, offers "keep mine" or "take the catalog's", and stores the answer per KTD10. Conflicts count toward the Mapping tab's pending count.

**Test scenarios:**
- Deciding a name the catalog lacks queues one submission. Deciding a name the catalog already maps identically queues none.
- On the first sync, a migrated name the stub catalog already maps identically queues nothing. A migrated name it lacks queues one submission.
- Choosing "take the catalog's" removes the user decision and the conflict.
- A dismissed conflict doesn't come back after the next sync unless the catalog entry's version changed.

**Verification:** an end-to-end server test against the stub: decide → sync → submission sent → catalog update aliases the local Product.

### Phase 3: Offers

### U13. Kaufland offer fetcher

**Goal:** fetch and parse one store's Kaufland offers locally (R15, KTD11).

**Requirements:** R15

**Dependencies:** none

**Files:**
- Create: `src/receipt_radar/offers_kaufland.py`, `tests/fixtures/offers/kaufland-overview-trimmed.html`
- Test: `tests/test_offers_kaufland.py`

**Approach:**
- Port `extract_offers` from the prototype at `me-brain/projects/receipt-radar/offer-check/kaufland_offers.py`. It dedupes by `klNr` and keeps title, subtitle, unit, price, loyalty price, sales period and EAN where present.
- The store number comes from the newest Kaufland receipt id.
- The HTTP client is `httpx`. Tests use a trimmed saved page, never the live site.

**Test scenarios:**
- The fixture yields the expected offers with `Decimal` prices, a card price where the tile has one, and this-week and next-week periods.
- A tile repeated across category sections appears once.
- A page without `OfferTemplate` data yields an empty list and a clear error, not a crash.
- Receipts from stores 7930 and 4193 pick the store of the newest receipt.

**Verification:** fixture tests pass, and one manual live fetch for 7930 returns several hundred offers.

### U14. Offer coverage and Loyalty Card

**Goal:** know which Products each offer covers and whether the user has a card (R16, R17, KTD12).

**Requirements:** R16, R17

**Dependencies:** U2, U10, U13

**Files:**
- Create: `src/receipt_radar/offers.py`
- Modify: `src/receipt_radar/products.py` (offer confirmations, Loyalty Card setting), `src/receipt_radar/server.py`
- Test: `tests/test_offers.py`, `tests/test_server.py`

**Approach:**
- Coverage comes from the catalog's offer entries when present. Otherwise it comes from the user's confirmations. Locally they are stored by `klNr` with the sales period. They are queued in the offer-coverage shape from KTD8, which leaves out the sales period.
- Candidates for confirmation follow KTD12.
- A Loyalty Card is detected when any receipt at the retailer has a card discount line ("K Card Rabatt", "K Card XTRA Rabatt"). A per-retailer setting overrides it.

**Test scenarios:**
- The catalog's coverage for a `klNr` is used without asking.
- An offer "MILKA Schokolade, je 85–100-g-Tafel" proposes the user's Milka Products as candidates, and confirming three of them stores all three.
- The queued offer-coverage submission for that confirmation holds only retailer, offer number and Product ids: no sales period, store number or date.
- An offer with no plausible candidate is left out of the confirmation list, not paired with something unrelated.
- A user with "K Card Rabatt" lines is detected as a card holder. Setting "no card" overrides it.

**Verification:** coverage and card status are available to U15 for every fetched offer.

### U15. Offer verdicts and Offers page

**Goal:** one verdict per covered Product the user buys, before buying (R16–R18).

**Requirements:** R16, R17, R18

**Dependencies:** U4, U14

**Files:**
- Modify: `src/receipt_radar/offers.py`, `src/receipt_radar/price_integrity.py` (shared median and labeling), `src/receipt_radar/server.py`
- Create: `web/src/pages/OffersPage.tsx`, `web/src/lib/offers.ts`
- Test: `tests/test_offers.py`, `web/src/pages/OffersPage.test.tsx`

**Approach:**
- The compared price is the card price for card holders, the regular price otherwise. It is checked against the median of the user's prior effective unit prices for that Product at that store, with the same thresholds and labels as Price Integrity, which are factored out of `compute_verdicts` instead of duplicated.
- Another pack size is compared per unit only when the catalog puts both Products in one Product Line and both pack sizes are known (R18). Otherwise it is listed as "not comparable".
- The Offers page lists verdicts grouped by sales period, then offers waiting for confirmation, with a "fetch now" button. At the top it shows the Loyalty Card setting (detected, yes, no), which is the only place to override the detection (R17). It has its own states for a fetch in progress, a failed fetch with retry, and no store known yet because there are no Kaufland receipts.

**Test scenarios:**
- Merci at 2.99 against a 4.61 median → "genuine" (−35 %), matching the 2026-12-17 check.
- Wagner pizza: worse than usual at the regular price, genuine at the card price for a card holder (R17).
- A Product with fewer than two prior purchases gets no verdict.
- With the catalog fixture putting Ritter Sport 250 g and 100 g in one Product Line, the 250 g offer is compared per 100 g against the 100 g history. Without catalog data it is "not comparable" (R18).
- Switching the Loyalty Card setting to "no" changes the Wagner verdict back to the regular price.
- A failed fetch shows the error and a retry button, and keeps the last fetched offers.
- The page shows a verdict per covered Product, not one per offer, for the multi-variety Milka offer.

**Verification:** a manual run against store 7930 reproduces the direction of the 2026-12-17 findings for the comparable offers.

---

## Verification Contract

| Gate | Command | When |
|---|---|---|
| Python tests | `uv run pytest` | every unit |
| Web tests | `npm test` in `web/` (Node via `nvm use system`) | U7, U8, U12, U15 |
| Web build and lint | `npm run build` and `npm run lint` in `web/` | U7, U8, U12, U15 |
| Migration dry run | run the migration against a copy of `data/receipt-radar/` and compare counts with U3's Verification | U3, before phase 1 is declared done |
| UI check | `playwright-cli` against `receipt-radar serve` on the migrated copy | U7, U8, U12, U15 |

---

## Definition of Done

- Every unit's Verification holds, and all gates above pass.
- Phase 1: André's real data migrates with 87 Grocy links intact. Splitting "Milka Haselnuss" gives two Products with separate verdicts and separate price histories. Mapping works with Grocy unset.
- Phase 2: with `RECEIPT_RADAR_PLATFORM_URL` unset the app behaves as after phase 1. Against the stub, a decision travels from Mapping page to outbox to catalog alias.
- Phase 3: the Offers page shows per-Product verdicts for store 7930, with card prices for a card holder.
- `CONTEXT.md` and `README.md` match the shipped behavior. No glossary entry carries implementation detail.
- No dead code from abandoned approaches, no leftover `ProductMapping` references in `GrocyStore`, and no test that reads gitignored data.
- After each phase, a dated Status line on the me-brain hub `projects/receipt-radar.md`, logged through `scripts/log_add.py`.
