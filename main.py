#!/usr/bin/env python3
"""
Tourism Listing Extractor — source post -> platform listing drafts.

Scrapes a public source post (Facebook today), classifies it into one or more of
the five platform listing types, and writes a batch of Section-8-conforming
listing records. Every record retains source-tracking metadata (externalId,
sourceUrl, ...) so it is ready for the bulk-import layer once that ships (spec §11).

Nothing is published: these are drafts-in-waiting, validated against the Section 9
contract before output.

Usage:
    python main.py <source_post_url> [--output-dir ./output] [--max-images 5]
"""

import argparse
import asyncio
import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

from scraper import scrape_post
from extractor import extract_listings
from validator import validate


SOURCE_TYPE = "FACEBOOK"  # the only source implemented today


def _safe_filename(name: str) -> str:
    return "".join(c if c.isalnum() or c in "-_ " else "_" for c in name).strip()[:40] or "listing"


def _identity(listing: dict) -> str:
    """A human-ish identity for a listing, used in externalId and offer linking."""
    d = listing.get("data", {})
    return (
        d.get("slug") or d.get("name") or d.get("title")
        or d.get("customName") or listing.get("listingType", "listing")
    )


def _external_id(source_url: str, listing_type: str, identity: str) -> str:
    """Stable, deterministic id per source record for de-dup / re-sync (spec §11)."""
    basis = f"{SOURCE_TYPE}|{source_url}|{listing_type}|{identity}".lower()
    digest = hashlib.sha1(basis.encode("utf-8")).hexdigest()[:12]
    slug = re.sub(r"[^a-z0-9]+", "-", identity.lower()).strip("-")[:32] or "item"
    return f"fb-{slug}-{digest}"


async def run(url: str, output_dir: Path, max_images: int):
    now = datetime.now(timezone.utc)
    timestamp = now.strftime("%Y%m%d_%H%M%S")

    # ── Step 1: Scrape ────────────────────────────────────────────
    print("\n[1/3] Scraping post...")
    post = await scrape_post(url)
    if post.error:
        print(f"      Warning: {post.error}")
    if not post.post_text and not post.image_urls:
        print("      Could not extract any content. The post may be private or the URL invalid.")
        sys.exit(1)
    print(f"      Page:    {post.page_name or 'Unknown'}")
    print(f"      Text:    {len(post.post_text)} characters")
    print(f"      Images:  {len(post.image_urls)} found")

    # ── Step 2: Classify + extract ────────────────────────────────
    print("\n[2/3] Classifying and extracting listings with Gemini...")
    print(f"      Sending {min(len(post.image_urls), max_images)} image(s) for analysis...")
    extraction = await extract_listings(post.post_text, post.image_urls, max_images=max_images)
    if extraction.error:
        print(f"      Error: {extraction.error}")
        sys.exit(1)
    if not extraction.listings:
        print("      No listings could be classified from this post.")
        sys.exit(1)
    print(f"      Language detected: {extraction.detected_language or 'unknown'}")
    print(f"      Listings found:    {len(extraction.listings)}")

    # ── Step 3: Wrap, validate, save ──────────────────────────────
    print("\n[3/3] Validating and saving...")
    imported_at = now.isoformat()
    records = []
    summary = {"total": 0, "ok": 0, "with_errors": 0, "with_warnings": 0, "by_type": {}}

    # Public contact details of the source business, extracted from the post. Applies to every
    # listing in this post. Satisfies the §5 owner-capture requirement (business.name is the
    # account-mapping key) and is retained now for the import layer (§11) — it is NOT part of the
    # platform `data` contract yet, so it lives in the record envelope, not inside `data`.
    business = dict(extraction.business or {})
    business.setdefault("name", post.page_name or None)

    for listing in extraction.listings:
        ltype = listing.get("listingType", "")
        data = listing.get("data", {})
        identity = _identity(listing)
        ext_id = _external_id(url, ltype, identity)

        verdict = validate(ltype, data)
        record = {
            "externalId": ext_id,
            "listingType": ltype,
            # Source tracking — retained now, consumed by the import layer later (§11).
            "source": {
                "sourceType": SOURCE_TYPE,
                "sourceUrl": url,
                "importedAt": imported_at,
            },
            # Source business contact details (never invent IDs; account mapping done separately, §5).
            "business": dict(business),
            # Offers link to their sibling by offerAppliesTo until platform listingIds exist (§8.5/§10).
            "offerAppliesTo": listing.get("offerAppliesTo"),
            "data": data,
            "validation": verdict,
        }
        records.append(record)

        summary["total"] += 1
        summary["ok"] += int(verdict["ok"])
        summary["with_errors"] += int(bool(verdict["errors"]))
        summary["with_warnings"] += int(bool(verdict["warnings"]))
        summary["by_type"][ltype] = summary["by_type"].get(ltype, 0) + 1

        flag = "OK " if verdict["ok"] else "ERR"
        print(f"      [{flag}] {ltype:<14} {identity}")
        for e in verdict["errors"]:
            print(f"             error:   {e}")
        for w in verdict["warnings"]:
            print(f"             warning: {w}")

    batch = {
        "meta": {
            "sourceType": SOURCE_TYPE,
            "sourceUrl": url,
            "pageName": post.page_name,
            "postTimestamp": post.timestamp,
            "imageUrls": post.image_urls[:max_images],
            "detectedLanguage": extraction.detected_language,
            "importedAt": imported_at,
            "status": "DRAFT",  # all imports start as Draft; nothing publishes automatically
            "specVersion": "1.0",
            "summary": summary,
        },
        "records": records,
    }

    label = post.page_name or (_identity(extraction.listings[0]) if extraction.listings else "listing")
    base_name = f"{_safe_filename(label)}_{timestamp}"
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / f"{base_name}.json"
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(batch, f, ensure_ascii=False, indent=2)

    print(f"\n      Saved: {json_path}")
    print(f"      {summary['ok']}/{summary['total']} records valid, "
          f"{summary['with_errors']} with errors, {summary['with_warnings']} with warnings.")
    print("\nDone.\n")


def main():
    parser = argparse.ArgumentParser(
        description="Extract platform listing drafts from a public source post."
    )
    parser.add_argument("url", help="Public source post URL (Facebook)")
    parser.add_argument("--output-dir", default="./output", help="Output directory (default: ./output)")
    parser.add_argument("--max-images", type=int, default=5, help="Max images sent to Gemini (default: 5)")
    args = parser.parse_args()
    asyncio.run(run(args.url, Path(args.output_dir), args.max_images))


if __name__ == "__main__":
    main()
