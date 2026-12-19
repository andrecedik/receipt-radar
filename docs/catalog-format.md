# Product Catalog format

This document specifies what receipt-radar exchanges with the platform that hosts the shared Product Catalog (see `CONTEXT.md` and ADR 0009): the catalog an installation downloads per retailer, the Mapping Submissions it sends, and the HTTP calls that carry them. The client in this repository is written against this document. The platform implements it.

The catalog data itself is not part of this repository. Only its format is public.

## Conventions

- Every document is UTF-8 JSON.
- Prices are decimal strings in euros with a dot as the separator (`"0.79"`), never JSON numbers.
- A Product id is an opaque string. Catalog Products use ids the platform assigns. An installation's own Products use `local-<uuid4>`.
- Retailer names are the names receipt-radar's parsers put on a receipt: `Kaufland`, `REWE`, `EDEKA` and `Lidl`. In a URL, the retailer is its name in lower case (`kaufland`).

## Versioning

Every document carries `format_version`, an integer major version. This document describes version `1`.

- A client refuses a document whose `format_version` it doesn't know. When it refuses a downloaded catalog, it keeps using the catalog it already has.
- Within a major version, new fields may appear at any level. A client ignores fields it doesn't know.
- Every Product id a catalog's `mappings` and `offer_coverage` name, and every `product_line_id`, is defined in the same document. A client refuses a catalog that breaks this, the same way.
- A change that an older client would misread, such as a renamed or removed field or a field whose meaning changes, needs a new major version.

## Catalog document

One document per retailer.

```json
{
  "format_version": 1,
  "catalog_version": "2027-01-04.1",
  "retailer": "Kaufland",
  "product_lines": [
    { "id": "pl-milka-haselnuss", "name": "Milka Haselnuss" }
  ],
  "products": [
    {
      "id": "p-milka-haselnuss-100g",
      "name": "Milka Haselnuss 100 g",
      "pack_count": 1,
      "pack_size_value": "100",
      "pack_size_unit": "g",
      "ean": "7622210449283",
      "product_line_id": "pl-milka-haselnuss",
      "origins": ["9f2c4e0b6d1a8f3e5c7b9a0d2e4f6a8b1c3d5e7f9a0b2c4d6e8f0a1b3c5d7e9f"]
    },
    {
      "id": "p-milka-maxx-haselnuss",
      "name": "Milka Maxx Haselnuss",
      "pack_size_value": null,
      "pack_size_unit": null,
      "ean": null,
      "product_line_id": "pl-milka-haselnuss",
      "origins": []
    }
  ],
  "mappings": [
    {
      "name": "Milka Haselnuss",
      "version": 3,
      "products": [
        { "product_id": "p-milka-haselnuss-100g", "band": { "min": "0.69", "max": "1.29" } },
        { "product_id": "p-milka-maxx-haselnuss", "band": { "min": "2.49", "max": "3.49" } }
      ]
    },
    { "name": "Pfandartikel", "version": 1, "non_product": true }
  ],
  "offer_coverage": [
    { "offer_number": "07123456", "product_ids": ["p-milka-haselnuss-100g"] }
  ]
}
```

| Field | Meaning |
|---|---|
| `catalog_version` | An opaque string that changes whenever the document changes. The client sends it back to ask whether anything changed (see HTTP). |
| `retailer` | The retailer every receipt name in this document belongs to. |
| `product_lines` | Product Lines: Products of one brand and variety in different pack sizes. |
| `products[].pack_count` | How many pieces the pack holds: `20` for a crate of 20 bottles. A whole number of 1 or more; `1` when absent. |
| `products[].pack_size_value`, `pack_size_unit` | The size of one piece (`"0.5"` and `"l"` for a crate of 20 × 0.5 l), or both `null` when unknown or when only the count matters, as for 80 wet wipes. The value is greater than 0. The unit is one of `g`, `kg`, `ml` and `l`. A client refuses a catalog with any other unit, or with only one of the two fields. |
| `products[].ean` | The EAN, or `null`. |
| `products[].product_line_id` | The Product Line, or `null`. |
| `products[].origins` | The SHA-256 (lower-case hex) of each installation-local Product id this catalog Product was accepted from. Never the local id itself. |
| `mappings[].name` | A raw receipt name, exactly as the retailer prints it. |
| `mappings[].version` | An integer that grows whenever this one mapping changes. |
| `mappings[].products` | The Products the name stands for, each with an optional Price Band. |
| `mappings[].products[].band` | The Price Band: `min` and `max`, both inclusive. May be `null` for a mapping with a single Product. |
| `mappings[].non_product` | `true` when the name is a Non-Product Line. Such a mapping has no `products`. |
| `offer_coverage` | For each offer number of this retailer, the Products the offer covers. |

### How the client reads a mapping

- A name mapped to one Product means that Product, whatever the price.
- A name mapped to several Products means the Product whose band contains the line's price after its own discounts. When the price is in no band or in several, the client asks its user.
- A mapping the user decided on their installation always wins. When it differs from the catalog's, the client tells the user once per `version` of that mapping.

### Origins and aliases

When an installation's submission is accepted, the platform adds the SHA-256 of the submitted local Product id to the catalog Product's `origins`. An installation that finds the hash of one of its own local ids there treats its local Product and the catalog Product as the same Product. It rewrites nothing it stored. A hash that appears in the `origins` of more than one catalog Product is ignored.

The raw local id never appears in a catalog. Every installation downloads the whole catalog, so a raw id would let anyone submit against another installation's Products.

## Submission document

A client sends its queued Mapping Submissions in one document.

```json
{
  "format_version": 1,
  "submissions": [
    {
      "id": "6f1d2c3b-4a5e-4f60-8b7a-9c0d1e2f3a4b",
      "kind": "mapping",
      "retailer": "Kaufland",
      "name": "Milka Haselnuss",
      "product": {
        "local_id": "local-0b8e7f6a-5d4c-4b3a-9e2f-1a0b9c8d7e6f",
        "name": "Milka Haselnuss 100 g",
        "pack_count": 1,
        "pack_size_value": "100",
        "pack_size_unit": "g",
        "ean": null
      },
      "price": "0.79"
    },
    {
      "id": "0a9b8c7d-6e5f-4a3b-8c2d-1e0f9a8b7c6d",
      "kind": "mapping",
      "retailer": "Kaufland",
      "name": "Toffifee",
      "product": { "catalog_id": "p-toffifee-125g" },
      "price": "1.99"
    },
    {
      "id": "1b2c3d4e-5f6a-4b7c-8d9e-0f1a2b3c4d5e",
      "kind": "mapping",
      "retailer": "Kaufland",
      "name": "Leergut Mopro",
      "non_product": true,
      "price": "-0.15"
    },
    {
      "id": "2c3d4e5f-6a7b-4c8d-9e0f-1a2b3c4d5e6f",
      "kind": "offer_coverage",
      "retailer": "Kaufland",
      "offer_number": "07123456",
      "products": [{ "catalog_id": "p-milka-haselnuss-100g" }]
    }
  ]
}
```

There are two kinds of submission.

- **`mapping`**: a receipt name, at one retailer, maps to a Product or is a Non-Product Line. It carries the retailer, the receipt name, the Product (or `"non_product": true`) and the price paid after the line's own discounts. A client sends one when the catalog doesn't know the name, or when the price is outside the band of the Product the user chose.
- **`offer_coverage`**: an offer number covers these Products. It carries the retailer, the offer number and the Products.

A Product is referenced in one of two ways:

- `{ "catalog_id": "…" }` for a Product the catalog already has.
- `{ "local_id": "local-…", "name": …, "pack_count": …, "pack_size_value": …, "pack_size_unit": …, "ean": … }` for a Product only the installation knows, with its pack size as in the catalog document. The platform stores only the SHA-256 of `local_id` (see Origins and aliases).

`id` is a random UUID the client creates for each submission, so the platform can acknowledge submissions one by one.

A submission never carries a date, a store, a receipt id, a quantity or anything about the user. The client also waits a random 1 to 14 days before sending each one, so the names from one receipt don't arrive together. A submission whose decision the user changes or withdraws before then is dropped, not sent.

## HTTP

The client is configured with the platform's base URL. All paths below are relative to it. Every request except the first one carries the Installation Key as `Authorization: Bearer <key>`.

### Obtain an Installation Key

`POST /v1/installations` with an empty body.

```json
{ "installation_key": "ik_4f8a2c9e1b7d3f6a0c5e8b2d9f1a4c7e" }
```

The client asks once and keeps the key. It asks again only when the platform no longer knows the key (see Errors).

### Download a catalog

`GET /v1/catalogs/{retailer}` with the header `If-None-Match: "<catalog_version>"` when the client already has a catalog for that retailer.

- `200` with a catalog document.
- `304` when the catalog hasn't changed since that `catalog_version`.
- `404` when the platform has no catalog for that retailer yet.

The client downloads the catalog of each retailer it has receipts from, and nothing else. It never asks about single receipt names.

### Send submissions

`POST /v1/submissions` with a submission document of at most 100 submissions. A client with more due sends them in several requests, oldest first, and stops at the first request that fails; the rest wait for its next sync.

```json
{ "accepted": ["6f1d2c3b-4a5e-4f60-8b7a-9c0d1e2f3a4b"] }
```

`accepted` lists the ids of the submissions the platform stored. The client removes those from its outbox and sends the rest again later.

### Errors

- `401` when the Installation Key is unknown. The client gets a new key, repeats the request once with it, and keeps the new key. It does this at most once per sync, so a platform that rejects every key can't keep it asking.
- `403` when the platform has blocked the Installation Key. The client does not get a new key; the request counts as failed.
- `429` when the client asked too often. The client keeps what it has and tries again at its next sync.
- Any other error: the client keeps what it has and tries again at its next sync.
