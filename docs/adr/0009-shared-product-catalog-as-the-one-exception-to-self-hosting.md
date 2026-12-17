# Shared Product Catalog as the one exception to self-hosting

**Status:** accepted (amends ADR 0001)

One Kaufland receipt name can stand for several Products (the 100 g Milka Haselnuss bar and Milka Maxx Haselnuss are both printed as "Milka Haselnuss"), so mapping receipt names to Products by hand is real work, and in a purely self-hosted setup every installation would redo the same work. We decided to keep one shared **Product Catalog** on a project-operated platform. It holds Products, Product Lines, Price Bands, Non-Product Lines and the Products each Offer number covers. Every installation uses it, self-hosted ones included, and users grow it through reviewed **Mapping Submissions**. Receipts, prices paid, dates, stores and purchase history still never leave the installation.

This doesn't reopen what ADR 0001 rejected. A mapping describes how a retailer prints its receipts, not what a user bought, so the catalog makes the project a processor of nobody's grocery data. Unlike Cross-Retailer Price Comparison, it also has no cold-start problem: it is useful from the first contributor.

## Considered Options

- **Mappings per installation only**: no platform, but every user repeats the same setup, which makes the self-hosted version much less interesting.
- **Catalog only for a future hosted app**: protects the catalog best, but leaves self-hosted users, who are the people most likely to fill the catalog, without it.
- **Per-name lookups against the platform**: would keep the catalog off users' machines, but a batch of names from one installation is that person's receipt, which is the data-processor role ADR 0001 avoids.
- **Shared catalog, downloaded whole per retailer** *(chosen)*.

## Consequences

- The catalog, its service and the submission review queue live in the private platform repository (ADR 0004), not in the AGPL client. The catalog data is not open source.
- An installation downloads the whole catalog for each retailer it shops at and never looks up single names. It identifies itself with an anonymous **Installation Key** obtained on first start; linking it to an account comes later with a paid tier.
- Offers are fetched by each installation directly from the retailer for its own store. The platform never fetches or serves offers, so it learns nothing about where a user shops and does not scrape retailers centrally.
- The downloaded catalog can be copied. No encryption at rest and no per-installation watermark: the key has to sit on the same machine, and comparing two downloads exposes any watermark. Protection rests on terms of use, the EU database right (to be checked by a lawyer), rate limits on the Installation Key, and freshness.
- Submissions are reviewed by hand for now; automatic verification by agreement between installations comes once there are enough contributors (and accounts, since anonymous keys are easy to multiply).
- A user's own mapping decisions apply at once and win over the catalog on their installation; disagreements are shown once.
- Migration: each existing Grocy mapping becomes one Product with that Grocy link. Receipt names whose price history spans a factor of 2 or more are flagged once for splitting into several Products. The results seed the Kaufland catalog as the first submissions.
