# Extraction Spec Addendum — Output Envelope & Business Contact Capture

**Applies to:** Developer Handover Specification v1.0 (2026-06-17)
**Status:** Extractor-side enhancement, ahead of the platform contract
**Audience:** Engineer building/consuming the extractor output and the platform importer

The v1.0 handover defines the per-type `data` contracts (Section 8). This addendum documents
what the **extractor emits around** those `data` objects — the record envelope — and one new
capability: **business contact capture**. None of this changes the Section 8 `data` shapes; the
`data` object remains exactly as specified and submittable as-is.

---

## 1. Output is a batch envelope

Each source post produces **one batch file**: a `meta` object plus a `records[]` array. Every
record wraps exactly one extracted listing:

```jsonc
{
  "externalId":     "fb-...-<hash>",   // stable id per source record (de-dup / re-sync, §11)
  "listingType":    "ACCOMMODATION",   // ACCOMMODATION | TRANSPORT | FOOD | PACKAGE | OFFER
  "source":         { "sourceType", "sourceUrl", "importedAt" },   // provenance (§11)
  "business":       { ... },           // NEW — public contact details (see §2 below)
  "offerAppliesTo": null,              // OFFER-only link to its target listing (see §3)
  "data":           { ... },           // the Section 8 payload — UNCHANGED
  "validation":     { "ok", "errors", "warnings" }   // Section 9 result
}
```

**Only `data` goes to the platform.** Everything else (`externalId`, `source`, `business`,
`offerAppliesTo`, `validation`) is pipeline/handover metadata the extractor retains now for use
once the import layer (§11) ships.

---

## 2. NEW: `business` contact block (all listing types)

**What changed.** Source posts frequently contain the business's public contact information
(phone, email, website, address, map link, socials). v1.0 has no home for this — the Section 8
`data` contracts contain **no contact fields** for Accommodation, Transport, or Package. The
extractor now captures it in a dedicated **`business`** object on every record.

**Where it lives and why.** In the **record envelope, not inside `data`.** Putting these fields
in `data` today would produce payloads the live API doesn't recognise (extra fields, likely
rejected or dropped). The envelope keeps `data` contract-clean while retaining the info — the same
"capture now, platform consumes later" pattern v1.0 already uses for `source` tracking (§11). It
also satisfies the §5 owner-capture requirement: `business.name` is the account-mapping key. (It
replaces the earlier thin `owner: { businessName }` block.)

**Fields** (all optional; only fields actually present in the post are emitted):

| Field | Type | Notes |
|---|---|---|
| `name` | string | Business / brand name. Always present (falls back to the source page name). |
| `phones` | string[] | One or more contact numbers, kept as written. |
| `email` | string | |
| `website` | string | |
| `address` | string | Physical address, if stated in the post. |
| `googleMapsUrl` | string | Only a real Google Maps link (`maps.app.goo.gl` / `maps.google.com`). |
| `coordinates` | `{ lat, lng }` | **Only if explicit** coords/map pin are in the post — never guessed (same rule as listing lat/long). |
| `facebook` | string | Full URL. |
| `instagram` | string | Full URL (`@handle` is normalised to a URL). |
| `other` | string[] | Any other public contact info (WhatsApp, Viber, booking-site links, ...). |

**Extraction rules enforced by the prompt:** capture only what the post contains, omit absent
fields, never invent contact details, translate labels to English, and apply the coords-only-if-
present rule to `coordinates`.

**Example** (extracted from a contact-rich post):

```json
"business": {
  "name": "Villa Serena",
  "phones": ["+94 91 223 4567", "+94 77 888 9999"],
  "email": "reservations@villaserena.lk",
  "website": "https://www.villaserena.lk",
  "address": "24 Beach Road, Unawatuna, Galle 80600",
  "googleMapsUrl": "https://maps.app.goo.gl/abc123XYZ",
  "instagram": "https://instagram.com/villaserena_lk",
  "other": ["WhatsApp: +94 77 888 9999"]
}
```

Marketing posts often carry little contact info — in that case `business` will hold just `name`.
That is expected (data-availability, not a defect), the same as a listing missing `address` or
coordinates.

**To actually use it on the platform:** (a) add these fields to the platform listing models, then
(b) map `business` into `data` (or a related contact record) at submission time. Until then it is
captured-and-retained.

---

## 3. Field naming: `offerAppliesTo`

The envelope field linking an `OFFER` record to the listing it discounts is named
**`offerAppliesTo`** (it holds the target listing's name/title/slug). It is `null` on non-Offer
records. This exists because an extracted offer has no platform `listingId` yet — the target
listing isn't created until the import layer ships (§8.5 / §10). At submission time: create the
target listing → read its platform `listingId` → fill it into the Offer whose `offerAppliesTo`
matches → create the Offer.

---

## 4. Validation (`validation` block)

Every record carries the Section 9 result: `ok` (bool), `errors[]` (must fix before submission),
`warnings[]` (submittable but incomplete — e.g. missing coordinates, or an Offer with an
unresolved target). The extractor enforces the **Pipeline** rows of Section 9 that the live API
does not (exactly-one-`isPrimary`, `offerPrice < basePrice`, slug format, package digits-only
money, offer `discount ≤ 100`, past departure dates).
