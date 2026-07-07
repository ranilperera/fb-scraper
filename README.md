# Tourism Listing Extractor

Scrapes a public source post (Facebook today), classifies it with Google Gemini into one or
more of the platform's **five listing types**, and writes Section-8-conforming JSON listing
drafts — validated against the Section 9 contract and tagged with source-tracking metadata so
records are ready for the bulk-import layer when it ships.

Built against **Developer Handover Specification v1.0** (2026-06-17).

## Listing types produced

A single post can yield several listings (e.g. a hotel + a tour package + an early-bird offer).
The model classifies and routes each:

| Type | Section | Notes |
|---|---|---|
| `ACCOMMODATION` | 8.1 | name/city/address/type required; lat/long only if present in the post |
| `TRANSPORT` | 8.2 | category/description required |
| `FOOD` | 8.3 | client-supplied `slug`; food tours, cooking classes, dining |
| `PACKAGE` | 8.4 | multi-day tours; money fields are digit-strings (`"890"`) |
| `OFFER` | 8.5 | a promo on another listing; links to its target via `offerAppliesTo` (see below) |

## How it works

```
scraper.py    Playwright -> post text + image URLs (no login)
extractor.py  Gemini classifies the post -> Section 8 `data` objects
validator.py  enforces the Section 9 rules (incl. the Pipeline-only rules)
main.py       wraps each listing with source tracking, validates, writes one batch JSON
```

- **Images** are never hallucinated: the model references photos by number and `extractor.py`
  maps those to the real CDN URLs scraped from the post.
- **Coordinates** are emitted only when the post explicitly contains them (coords or a Maps
  link). The Accommodation API requires lat/long, so records without them are flagged with a
  validation **warning** for manual fill before submission.
- **Offers** can't carry a platform `listingId` yet (the import layer isn't live), so each Offer
  records an `offerAppliesTo` pointing at its sibling listing in the same batch, to be resolved later.
- Everything is a **Draft**. Nothing is published, and no owner IDs are invented — the real-world
  business's public contact details are captured in a `business` block (name, phones, email,
  website, address, map link/coords, socials) for later account mapping and enrichment.

## Setup

```bash
pip install playwright google-genai httpx
python -m playwright install chromium
```

Get a free Gemini key at **aistudio.google.com** (Get API Key → Create API key), then:

```bash
# Mac / Linux
export GEMINI_API_KEY=your-key-here
# Windows PowerShell
$env:GEMINI_API_KEY="your-key-here"
```

## Usage

```bash
python main.py "https://www.facebook.com/SomeHotel/posts/1234567890"
python main.py "<url>" --output-dir ./results --max-images 3
```

### Output

One batch file per post is written to `./output/`:

```
PageName_YYYYMMDD_HHMMSS.json
```

Its shape (see `sample_output.json` for a full example):

```jsonc
{
  "meta": { "sourceType": "FACEBOOK", "sourceUrl": "...", "status": "DRAFT",
            "detectedLanguage": "English", "summary": { ... } },
  "records": [
    {
      "externalId": "fb-fortaleza-boutique-hotel-ab12cd34ef56",  // stable, for de-dup/re-sync
      "listingType": "ACCOMMODATION",
      "source":  { "sourceType": "FACEBOOK", "sourceUrl": "...", "importedAt": "..." },
      "business": { "name": "Fortaleza Boutique Hotel", "phones": ["+94 ..."], "email": "...",
                    "website": "...", "address": "...", "googleMapsUrl": "...",
                    "coordinates": {...}, "facebook": "...", "instagram": "..." },  // contact details (§5)
      "offerAppliesTo": null,            // set on OFFER records, pointing at the sibling listing
      "data":    { /* exact Section 8 shape for this listingType */ },
      "validation": { "ok": true, "errors": [], "warnings": [] }
    }
  ]
}
```

`data` matches the live API contract and can be submitted as-is once the import endpoints exist.
The wrapper fields (`externalId`, `source`, `business`, `offerAppliesTo`, `validation`) are the
source-tracking and review metadata the spec (§11) says to retain now and submit later.

## Validation

`validator.py` implements the full Section 9 contract, including the **Pipeline** rules the live
API does *not* enforce (exactly-one-`isPrimary`, `offerPrice < basePrice`, slug format, package
digits-only money, offer `discount ≤ 100`, past departure dates). Each record carries its own
`validation` block:

- `errors` — must be fixed before the record is submitted.
- `warnings` — submittable but incomplete (e.g. missing coordinates, unresolved Offer `listingId`).

## Status & limitations

- **Not yet implemented platform-side (spec §11):** bulk-import endpoints, owner-in-payload,
  source-tracking storage, and the import review workflow. This pipeline generates and retains
  everything those will need.
- **Public posts only** — login-gated posts won't scrape.
- **Facebook HTML changes** — selectors in `scraper.py` may need updating; run with
  `headless=False` to debug bot-detection.
- Only Facebook CDN images (`scontent.*`) are captured.
- Long posts are auto-expanded (the scraper clicks "See more" before reading text).
- `postTimestamp` is best-effort and may be relative (e.g. `"3d"`), since current
  Facebook markup no longer exposes an absolute post time without login.
```
