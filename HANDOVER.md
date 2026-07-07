# Tourism Listing Extractor — Engineer Handover

**Purpose:** extract tourism listings from public source posts (Facebook today) and generate
JSON that conforms to the platform's five listing models, ready for the bulk-import layer when it
ships. Built against **Developer Handover Specification v1.0** (2026-06-17).

This document is the delivery guide: how to run it, how the code maps to the spec, what the output
looks like, and — importantly — **what is and isn't done**. For the output-contract changes the
extractor makes beyond v1.0, see [SPEC_ADDENDUM.md](SPEC_ADDENDUM.md).

---

## 1. What it does (and doesn't)

**Does:** scrape a public post → classify it into one or more of `ACCOMMODATION`, `TRANSPORT`,
`FOOD`, `PACKAGE`, `OFFER` → emit each as a Section-8-conforming `data` object → validate against
Section 9 → wrap with source-tracking + business contact metadata → write one batch JSON. Every
listing is a **Draft**; nothing is published, no owner IDs are invented.

**Does NOT:** submit anything to the platform. There is **no HTTP/submission layer**, by design —
the spec (§11) says the bulk-import endpoints don't exist yet. This is the *generate + validate*
half; the *submit* half is future work (see §7).

---

## 2. Setup

```bash
pip install -r requirements.txt      # playwright, google-genai, httpx
python -m playwright install chromium
```

Set a Gemini API key (Google AI Studio → Get API Key):

```bash
# Windows PowerShell
$env:GEMINI_API_KEY="your-key"
# Mac / Linux
export GEMINI_API_KEY=your-key
```

## 3. Run

```bash
python main.py "https://www.facebook.com/SomePage" --output-dir ./output --max-images 4
```

Output: one batch file `./output/<PageName>_<timestamp>.json`. Scrape-only smoke test (no key,
no quota): `python scraper.py "<url>"`. A full annotated example is in
[sample_output.json](sample_output.json).

---

## 4. Architecture / files

```
main.py        Orchestrates: scrape -> extract -> validate -> assemble -> write batch JSON
scraper.py     Playwright scraper: post text (auto-expands "See more"), images, page name, timestamp
extractor.py   Gemini classifier: post -> Section 8 `data` objects + `business` block
validator.py   Section 9 rules, incl. the Pipeline-only rules the live API does NOT enforce
```

Data flow: `scraper.FacebookPost` → `extractor.extract_listings()` → per listing
`validator.validate()` → `main.run()` assembles the envelope.

---

## 5. Spec → code traceability

| Spec section | Where it's implemented |
|---|---|
| §4 listing types + Region enum | `validator.py` enum sets |
| §5 ownership (capture business, never invent IDs) | `main.py` `business` block (`business.name`) |
| §6 currency / per-type money formats | `extractor.py` prompt; `validator.py` (`_pkg_money`, currency enum) |
| §7 image rules (url/alt/caption, isPrimary, hero/gallery) | `extractor.py` `resolve_photos()`; `validator.py` `_one_primary` |
| §8.1–8.5 per-type `data` contracts | `extractor.py` SYSTEM_PROMPT (authoritative field lists + enums) |
| §9 validation — **API** rows (pre-checked) | `validator.py` (enums, lat/long ranges, slug unique*, dates, lengths) |
| §9 validation — **Pipeline** rows (enforced here) | `validator.py` (one-isPrimary, offerPrice<basePrice, slug format, pkg digits-only money, offer discount 0–100, past departures) |
| §10 offers reference internal listingId | `offerAppliesTo` link + validator warning (see SPEC_ADDENDUM §3) |
| §11 source tracking retained | `main.py` `externalId` + `source` block |

\* slug **format** is enforced here; slug **uniqueness** is a cross-record/DB concern not yet
implemented (see §6 gotchas).

---

## 6. Output shape (quick reference)

Batch = `meta` + `records[]`. Each record:

```jsonc
{
  "externalId":     "fb-...-<hash>",   // stable per source record — de-dup / re-sync
  "listingType":    "ACCOMMODATION",
  "source":         { "sourceType", "sourceUrl", "importedAt" },
  "business":       { "name", "phones[]", "email", "website", "address",
                      "googleMapsUrl", "coordinates", "facebook", "instagram", "other[]" },
  "offerAppliesTo": null,              // OFFER-only: name of the listing the offer targets
  "data":           { /* Section 8 shape — the ONLY part submitted to the platform */ },
  "validation":     { "ok", "errors[]", "warnings[]" }
}
```

Full field details in [SPEC_ADDENDUM.md](SPEC_ADDENDUM.md).

---

## 7. Known gotchas & limitations (read before extending)

**Model / API**
- **Gemini model is `gemini-2.5-flash`** (`extractor.py`). The original `gemini-2.0-flash` returned
  `429 limit: 0` on the test key's project (no free-tier quota). If you swap keys/models, re-check quota.
- Expect occasional transient `503 UNAVAILABLE` (model overloaded) — retry with backoff.

**Scraping (Facebook)**
- **Bot-detection**: scraping from a datacenter/server IP is unreliable; a page may return a login
  wall (little/no text). Retry or run `headless=False` to debug.
- **Markup churn**: Facebook changes its HTML/CSS regularly; the selectors in `scraper.py` will need
  periodic maintenance. Images are matched via `scontent.*` src; text via several fallback selectors.
- **Timestamp is best-effort** and often relative (e.g. `"3d"`) — absolute post time isn't exposed
  without login.
- Hitting a **page** URL returns its newest post, which changes over time (non-deterministic output).

**Data availability (NOT bugs)**
- Required fields absent from a post → the record validates with `errors` (e.g. Accommodation
  `address is required`, Package `tourCode/duration/mapEmbedUrl required`). The model correctly does
  **not** invent them. These records need human completion before submission.
- `latitude/longitude` are only emitted when the post explicitly contains them → otherwise a warning.
- The `business` block may hold just `name` on marketing posts with no contact details.

**Not implemented**
- **No submission/HTTP layer** — output is files only (§11 endpoints don't exist yet).
- **No de-duplication store** — `externalId` is generated but nothing checks it across runs yet.
- **Slug uniqueness** is not enforced across records/DB (format is).
- **Only Facebook** as a source; only Accommodation / Package have been exercised on live posts.
- The `business` block is **ahead of the platform contract** — not consumed until the platform adds
  those fields (see SPEC_ADDENDUM §2).

---

## 8. Next steps to production

1. **Submission layer** — when the §11 bulk-import endpoints exist, add an HTTP client that POSTs
   each `record.data` as the owner account; resolve `offerAppliesTo` → real `listingId` after the
   target is created.
2. **De-dup** — persist `externalId`s and skip/update on re-runs.
3. **Owner mapping** — map `business.name` → platform Merchant/Agent account IDs.
4. **Business fields** — once the platform models gain contact fields, map `business` into `data`.
5. **Source expansion** — add non-Facebook scrapers behind the same `extractor`/`validator` pipeline.

---

## 9. Verification status at handover

Verified end-to-end against a live post (`facebook.com/JetwingHotels`) and the live Gemini model:
scrape → "See more" expansion → image capture → multi-type classification → photo-ref resolution →
Section 9 validation → envelope assembly. Business extraction verified on a contact-rich post.
The only unexercised path is actual platform submission, which does not exist yet.
