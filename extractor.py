"""
AI-powered listing extractor using Google Gemini.

Classifies a tourism source post (text + photos) into one or more of the five
platform listing types and emits the exact Section 8 `data` object for each,
per the Developer Handover Spec v1.0.

Design notes:
- The model never invents image URLs. It references photos by 1-based number
  ("photo": N); `resolve_photos()` maps those to the real CDN URLs we scraped.
- latitude/longitude are emitted ONLY when explicit coordinates or a Google Maps
  link/pin are present in the post (per the agreed scoping decision).
- Money formats follow Section 6 (numbers for accom/transport/food, digit strings
  for package, percentage number for offer).
"""

import asyncio
import json
import os
from dataclasses import dataclass, field

import httpx
import google.genai as genai
import google.genai.types as gtypes


SYSTEM_PROMPT = """You are an expert tourism-listing analyst for a Sri Lanka travel platform.

Given a source post (text + any attached photos), CLASSIFY its content and produce one or more
platform listings. A single post may yield several listings (e.g. a hotel that also advertises a
tour package and an early-bird discount). Translate everything to English.

Respond with ONE valid JSON object only — no markdown, no code fences, no commentary:

{
  "detected_language": "<language of the source post>",
  "business": { <business contact object, see BUSINESS CONTACT below> },
  "listings": [ <one or more listing objects, see below> ]
}

Each listing object is: { "listingType": "<TYPE>", "offerAppliesTo": "<optional>", "data": { ... } }
where TYPE is one of ACCOMMODATION, TRANSPORT, FOOD, PACKAGE, OFFER and `data` is EXACTLY the
shape for that type below. Omit any field you have no value for (do NOT emit null unless told).

BUSINESS CONTACT (top-level "business" object — the public contact details of the source business
behind these listings; applies to ALL listing types in this post). Include ONLY fields the post
actually contains; omit the rest. Translate labels to English. Never invent contact details.
  {
    "name": "Business / brand name",
    "phones": ["+94 11 234 5678"],        // one or more contact numbers, kept as written
    "email": "info@example.com",
    "website": "https://example.com",
    "address": "Full physical address if stated in the post",
    "googleMapsUrl": "https://maps.app.goo.gl/... or https://maps.google.com/...",  // only a real map link
    "coordinates": { "lat": <number>, "lng": <number> },  // ONLY if explicit coords/map pin present; else omit
    "facebook": "https://facebook.com/...",
    "instagram": "https://instagram.com/...",
    "other": ["WhatsApp: +94 ...", "Booking.com: https://..."]   // any other public contact info
  }
If the post has no contact details at all, still emit "business" with at least the "name".

GLOBAL RULES
- Use ONLY these enum values; never invent new ones. If unsure, omit the field.
- currency must be "USD" or "LKR" only. Convert other currencies to USD, or omit the price.
- Populate the top-level "business" object with the source business's public contact info where
  available; omit any field not present in the post.
- latitude/longitude: include ONLY if the post explicitly states coordinates or contains a
  Google Maps link/pin. Otherwise omit them entirely. Never guess coordinates. (Same rule applies
  to business.coordinates.)
- For images, reference photos by number using {"photo": N, ...} where N is 1-based (Photo 1 is the
  first image shown). Do NOT output any image URL yourself.
- Do NOT output: slug/status/featured/hidden/rating for accommodation; status/featured/hidden for
  transport/food; status/isFeatured/isHiddenGem for package; title/slug/description/currency/
  featured/hidden for offer.
- Region enum: WESTERN_COAST, CULTURAL_TRIANGLE, HILL_COUNTRY, SOUTH_COAST, EAST_COAST, NORTH.

ACCOMMODATION data:
  required: name, city, address, type
  type enum: LUXURY_HOTELS, BOUTIQUE_HOTELS, HOMESTAYS, VILLAS, ECO_LODGES, BEACH_RESORTS,
             HERITAGE_HOTELS, BUDGET_STAYS, WELLNESS_RETREATS
  optional: description, region, priceRange (BUDGET|MID_RANGE|PREMIUM|LUXURY), affiliateUrl,
            latitude, longitude, includedGlobal[], notIncludedGlobal[], amenities[], rooms[], images[]
  amenities[]: plain string OR {key, label, category}
  rooms[]: {name (required), description?, quantity?, capacityAdults?(int), capacityChildren?(int),
            bedType?, basePrice?(number), offerPrice?(number), currency?, included[]?, notIncluded[]?,
            images[]?} where room images use {"photo": N} only.
  images[]: {"photo": N, alt, caption?, isPrimary(bool), sortOrder(int>=0)} — mark EXACTLY ONE
            image isPrimary true. capacityAdults must be an integer (parse "2 adults" -> 2).

TRANSPORT data:
  required: category, description
  category enum: AIRPORT_TRANSFERS, PRIVATE_DRIVERS, RAILWAYS, BUSES_COACHES, TUK_TUK_SCOOTERS,
                 DOMESTIC_FLIGHTS, BOATS_FERRIES
  optional: customName, basePrice(number), offerPrice(number), currency, pricingModel
            (FIXED|PER_DAY|PER_KM|PER_PERSON|PER_GROUP), capacityAdults(int), vehicleType,
            pickupLocation, dropoffLocation, durationMinutes(int), bookingMode
            (INQUIRY_ONLY|REQUEST|INSTANT), minNoticeHours(int), features[], images[]
  images[]: {"photo": N, alt, caption?} only (no isPrimary/sortOrder).

FOOD data:
  required: slug, title, description, category
  slug: lowercase words joined by single hyphens, pattern ^[a-z0-9]+(?:-[a-z0-9]+)*$
  category enum: TRADITIONAL_CUISINE, STREET_FOOD, SEAFOOD_COASTAL, TEA_PLANTATION, SPICES_COOKING,
                 SWEETS_DESSERTS, REGIONAL_SPECIALTIES, VEGETARIAN_AYURVEDIC, FOOD_MARKETS_TRAILS
  optional: shortDescription(<=280 chars), kind (DINING|COOKING_CLASS|FOOD_TOUR|TASTING|
            MARKET_EXPERIENCE|CULTURAL_MEAL|OTHER), city, region, address, latitude, longitude,
            durationMinutes(int), minGuests(int), maxGuests(int), pricingModel
            (QUOTE_ONLY|FIXED_PRICE|PRICE_FROM|PER_PERSON|PER_GROUP|PACKAGE), basePrice(number),
            offerPrice(number), currency, bookingMode (INQUIRY_ONLY|REQUEST_TO_BOOK|INSTANT_BOOKABLE),
            images[]
  images[]: {"photo": N, alt, caption?, isPrimary(bool)} — mark EXACTLY ONE image isPrimary true.

PACKAGE data:
  required: slug, title, subtitle, tourCode, duration, routing, summary, priceFrom, heroPhoto, mapEmbedUrl
  slug: same pattern as food.
  heroPhoto: integer photo number for the hero banner (1-based). mapEmbedUrl: a Google Maps embed URL
             if present in the post, else omit (it is required by the API, so omitting flags it for review).
  MONEY fields priceFrom/priceWas/priceSave/deposit and prices[].amount and departures[].priceFrom
             are DIGITS-ONLY STRINGS, e.g. "890" (no symbols, no decimals unless real).
  category enum: CLASSIC_TOURS, WILDLIFE_SAFARI, ADVENTURE_ACTIVE, BEACH_BLISS, CULTURE_HERITAGE,
                 HONEYMOON_ROMANCE, FAMILY_GROUPS, LUXURY_PREMIUM, WELLNESS_AYURVEDA, CUSTOM_PACKAGES
  optional: currency, priceWas, priceSave, deposit, category, highlights[](strings), included[](strings),
            excluded[](strings), finePrint[](strings), badges[]{title,text}, itinerary[], prices[]{label,
            amount,note?}, departures[]{date(YYYY-MM-DD),availability,priceFrom,discount?}, gallery[]
  itinerary[]: {dayLabel, title, description} all required; location?; meals[](strings); highlights[](strings)
  gallery[]: {"photo": N, alt, caption?} only.

OFFER data (a time-bound promotion on ANOTHER listing in this post):
  required: listingType (PACKAGE|ACCOMMODATION|TRANSPORT|FOOD), offerType (SEASONAL|FLASH|EARLY_BIRD|
            LAST_MINUTE|BUNDLE), startDate (YYYY-MM-DD), endDate (YYYY-MM-DD, on/after startDate)
  optional: discount (percentage number 0-100)
  Do NOT set listingId (the target's platform id is unknown at extraction time). Instead set the
  listing object's top-level "offerAppliesTo" to the name/title/slug of the sibling listing this offer
  applies to, so it can be linked later. Only emit an OFFER when the post clearly advertises a promo.

Emit listings in dependency order: the target listing BEFORE any OFFER that references it."""


@dataclass
class ExtractionResult:
    detected_language: str = ""
    business: dict = field(default_factory=dict)   # public contact details of the source business
    listings: list = field(default_factory=list)   # [{listingType, offerAppliesTo?, data}]
    error: str = ""


async def _download_image(client: httpx.AsyncClient, url: str) -> tuple[bytes, str] | None:
    try:
        r = await client.get(url, timeout=15, follow_redirects=True)
        r.raise_for_status()
        content_type = r.headers.get("content-type", "image/jpeg").split(";")[0].strip()
        if content_type not in {"image/jpeg", "image/png", "image/webp", "image/gif"}:
            content_type = "image/jpeg"
        return r.content, content_type
    except Exception:
        return None


def resolve_photos(listing: dict, image_urls: list[str]) -> None:
    """
    Replace {"photo": N} references with real CDN URLs in-place, and convert
    package heroPhoto -> heroImage. Photo numbers are 1-based. Out-of-range or
    missing references are dropped so we never emit a dangling/invalid image.
    """
    def url_for(n):
        if isinstance(n, int) and 1 <= n <= len(image_urls):
            return image_urls[n - 1]
        return None

    data = listing.get("data", {})
    ltype = listing.get("listingType")

    def fix_image_list(images, *, url_key="url", keep):
        out = []
        for im in images or []:
            if not isinstance(im, dict):
                continue
            u = url_for(im.get("photo"))
            if not u:
                continue
            rebuilt = {url_key: u}
            for k in keep:
                if k in im:
                    rebuilt[k] = im[k]
            out.append(rebuilt)
        return out

    if ltype == "ACCOMMODATION":
        data["images"] = fix_image_list(
            data.get("images"), keep=("alt", "caption", "isPrimary", "sortOrder"))
        for room in data.get("rooms") or []:
            room["images"] = fix_image_list(room.get("images"), keep=())  # rooms: [{url}] only
    elif ltype in ("TRANSPORT", "FOOD"):
        keep = ("alt", "caption", "isPrimary") if ltype == "FOOD" else ("alt", "caption")
        data["images"] = fix_image_list(data.get("images"), keep=keep)
    elif ltype == "PACKAGE":
        hero = url_for(data.pop("heroPhoto", None))
        if hero:
            data["heroImage"] = hero
        data["gallery"] = fix_image_list(
            data.get("gallery"), url_key="src", keep=("alt", "caption"))

    # drop empty image arrays to keep payloads clean
    for k in ("images", "gallery"):
        if k in data and not data[k]:
            del data[k]


async def extract_listings(
    post_text: str,
    image_urls: list[str],
    max_images: int = 5,
) -> ExtractionResult:
    result = ExtractionResult()

    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        result.error = "GEMINI_API_KEY environment variable not set."
        return result

    client_ai = genai.Client(api_key=api_key)
    used_images = image_urls[:max_images]
    parts: list = []

    if used_images:
        async with httpx.AsyncClient() as http:
            downloads = await asyncio.gather(
                *[_download_image(http, url) for url in used_images]
            )
        for i, download in enumerate(downloads):
            if download:
                raw_bytes, media_type = download
                parts.append(gtypes.Part.from_bytes(data=raw_bytes, mime_type=media_type))
                parts.append(gtypes.Part.from_text(text=f"[Photo {i + 1} above]"))

    parts.append(
        gtypes.Part.from_text(
            text=f"Source post text:\n\n{post_text}"
            if post_text
            else "No post text — analyse images only."
        )
    )

    try:
        response = await asyncio.to_thread(
            client_ai.models.generate_content,
            model="gemini-2.5-flash",
            contents=parts,
            config=gtypes.GenerateContentConfig(
                system_instruction=SYSTEM_PROMPT,
                temperature=0.1,
                response_mime_type="application/json",
            ),
        )

        raw = (response.text or "").strip()
        raw = raw.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
        if not raw:
            result.error = "Model returned no text (possibly safety-blocked)."
            return result

        parsed = json.loads(raw)
        result.detected_language = parsed.get("detected_language", "")
        result.business = parsed.get("business") or {}
        listings = parsed.get("listings") or []

        for listing in listings:
            if not isinstance(listing, dict) or "data" not in listing:
                continue
            resolve_photos(listing, used_images)
            result.listings.append(listing)

    except json.JSONDecodeError as e:
        result.error = f"JSON parse error: {e}"
    except Exception as e:
        result.error = str(e)

    return result
