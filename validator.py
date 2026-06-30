"""
Validation for the five platform listing types.

Implements the Section 9 contract from the Developer Handover Spec (v1.0).
Rules marked "Pipeline" in the spec are NOT enforced by the live API and must be
enforced here. The "API" rules are also pre-checked so non-conforming records are
flagged in our pipeline instead of failing later at submission time.

Each validate_* function returns (errors, warnings):
  - errors   -> record must not be submitted as-is
  - warnings -> record is submittable but incomplete / needs review
"""

import re
from datetime import date

# ── Enums (Section 8 / Section 4) ──────────────────────────────────────────────
REGION = {
    "WESTERN_COAST", "CULTURAL_TRIANGLE", "HILL_COUNTRY",
    "SOUTH_COAST", "EAST_COAST", "NORTH",
}
CURRENCY = {"USD", "LKR"}

ACCOMMODATION_TYPE = {
    "LUXURY_HOTELS", "BOUTIQUE_HOTELS", "HOMESTAYS", "VILLAS", "ECO_LODGES",
    "BEACH_RESORTS", "HERITAGE_HOTELS", "BUDGET_STAYS", "WELLNESS_RETREATS",
}
PRICE_RANGE = {"BUDGET", "MID_RANGE", "PREMIUM", "LUXURY"}

TRANSPORT_CATEGORY = {
    "AIRPORT_TRANSFERS", "PRIVATE_DRIVERS", "RAILWAYS", "BUSES_COACHES",
    "TUK_TUK_SCOOTERS", "DOMESTIC_FLIGHTS", "BOATS_FERRIES",
}
TRANSPORT_PRICING = {"FIXED", "PER_DAY", "PER_KM", "PER_PERSON", "PER_GROUP"}
TRANSPORT_BOOKING = {"INQUIRY_ONLY", "REQUEST", "INSTANT"}

FOOD_CATEGORY = {
    "TRADITIONAL_CUISINE", "STREET_FOOD", "SEAFOOD_COASTAL", "TEA_PLANTATION",
    "SPICES_COOKING", "SWEETS_DESSERTS", "REGIONAL_SPECIALTIES",
    "VEGETARIAN_AYURVEDIC", "FOOD_MARKETS_TRAILS",
}
FOOD_KIND = {
    "DINING", "COOKING_CLASS", "FOOD_TOUR", "TASTING",
    "MARKET_EXPERIENCE", "CULTURAL_MEAL", "OTHER",
}
FOOD_PRICING = {
    "QUOTE_ONLY", "FIXED_PRICE", "PRICE_FROM", "PER_PERSON", "PER_GROUP", "PACKAGE",
}
FOOD_BOOKING = {"INQUIRY_ONLY", "REQUEST_TO_BOOK", "INSTANT_BOOKABLE"}

PACKAGE_CATEGORY = {
    "CLASSIC_TOURS", "WILDLIFE_SAFARI", "ADVENTURE_ACTIVE", "BEACH_BLISS",
    "CULTURE_HERITAGE", "HONEYMOON_ROMANCE", "FAMILY_GROUPS", "LUXURY_PREMIUM",
    "WELLNESS_AYURVEDA", "CUSTOM_PACKAGES",
}

OFFER_LISTING_TYPE = {"PACKAGE", "ACCOMMODATION", "TRANSPORT", "FOOD"}
OFFER_TYPE = {"SEASONAL", "FLASH", "EARLY_BIRD", "LAST_MINUTE", "BUNDLE"}

LISTING_TYPES = {"ACCOMMODATION", "TRANSPORT", "FOOD", "PACKAGE", "OFFER"}

SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
PKG_MONEY_RE = re.compile(r"^\d+(\.\d+)?$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


# ── Helpers ────────────────────────────────────────────────────────────────────
def _enum(errors, data, field, allowed, *, required=False):
    val = data.get(field)
    if val is None or val == "":
        if required:
            errors.append(f"{field} is required")
        return
    if val not in allowed:
        errors.append(f"{field}={val!r} is not a valid enum value")


def _required(errors, data, field):
    val = data.get(field)
    if val is None or (isinstance(val, str) and val.strip() == ""):
        errors.append(f"{field} is required")


def _parse_date(value):
    if not isinstance(value, str) or not DATE_RE.match(value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _one_primary(errors, images, where):
    if not images:
        return
    primaries = sum(1 for im in images if isinstance(im, dict) and im.get("isPrimary"))
    if primaries != 1:
        errors.append(f"{where}: exactly one image must have isPrimary=true (found {primaries})")


def _offer_lt_base(warnings, obj, where):
    base, offer = obj.get("basePrice"), obj.get("offerPrice")
    if isinstance(base, (int, float)) and isinstance(offer, (int, float)) and offer >= base:
        warnings.append(f"{where}: offerPrice ({offer}) is not lower than basePrice ({base})")


# ── Per-type validators ────────────────────────────────────────────────────────
def validate_accommodation(d):
    errors, warnings = [], []
    for f in ("name", "city", "address"):
        _required(errors, d, f)
    _enum(errors, d, "type", ACCOMMODATION_TYPE, required=True)
    _enum(errors, d, "priceRange", PRICE_RANGE)
    _enum(errors, d, "region", REGION)
    _enum(errors, d, "currency", CURRENCY)

    lat, lng = d.get("latitude"), d.get("longitude")
    if lat is None or lng is None:
        warnings.append("latitude/longitude missing - API requires both; submit after they are filled")
    else:
        if not isinstance(lat, (int, float)) or not (-90 <= lat <= 90):
            errors.append("latitude must be a number in [-90, 90]")
        if not isinstance(lng, (int, float)) or not (-180 <= lng <= 180):
            errors.append("longitude must be a number in [-180, 180]")

    _one_primary(errors, d.get("images") or [], "images")
    for i, room in enumerate(d.get("rooms") or []):
        if not room.get("name"):
            errors.append(f"rooms[{i}].name is required")
        _enum(errors, room, "currency", CURRENCY)
        _offer_lt_base(warnings, room, f"rooms[{i}]")
    return errors, warnings


def validate_transport(d):
    errors, warnings = [], []
    _enum(errors, d, "category", TRANSPORT_CATEGORY, required=True)
    _required(errors, d, "description")
    _enum(errors, d, "pricingModel", TRANSPORT_PRICING)
    _enum(errors, d, "bookingMode", TRANSPORT_BOOKING)
    _enum(errors, d, "currency", CURRENCY)
    _offer_lt_base(warnings, d, "transport")
    return errors, warnings


def validate_food(d):
    errors, warnings = [], []
    for f in ("slug", "title", "description"):
        _required(errors, d, f)
    _enum(errors, d, "category", FOOD_CATEGORY, required=True)
    _enum(errors, d, "kind", FOOD_KIND)
    _enum(errors, d, "pricingModel", FOOD_PRICING)
    _enum(errors, d, "bookingMode", FOOD_BOOKING)
    _enum(errors, d, "region", REGION)
    _enum(errors, d, "currency", CURRENCY)

    slug = d.get("slug")
    if slug and not SLUG_RE.match(slug):
        errors.append(f"slug {slug!r} does not match ^[a-z0-9]+(?:-[a-z0-9]+)*$")

    sd = d.get("shortDescription")
    if isinstance(sd, str) and len(sd) > 280:
        errors.append(f"shortDescription is {len(sd)} chars (max 280)")

    lat, lng = d.get("latitude"), d.get("longitude")
    if isinstance(lat, (int, float)) and not (-90 <= lat <= 90):
        errors.append("latitude must be in [-90, 90]")
    if isinstance(lng, (int, float)) and not (-180 <= lng <= 180):
        errors.append("longitude must be in [-180, 180]")

    _one_primary(errors, d.get("images") or [], "images")
    _offer_lt_base(warnings, d, "food")
    return errors, warnings


def _pkg_money(errors, d, field, label=None):
    val = d.get(field)
    if val is None or val == "":
        return
    if not isinstance(val, str) or not PKG_MONEY_RE.match(val):
        errors.append(f"{label or field}={val!r} must be a digits-only string (e.g. \"890\")")


def validate_package(d):
    errors, warnings = [], []
    for f in ("slug", "title", "subtitle", "tourCode", "duration",
              "routing", "summary", "priceFrom", "heroImage", "mapEmbedUrl"):
        _required(errors, d, f)
    _enum(errors, d, "category", PACKAGE_CATEGORY)
    _enum(errors, d, "currency", CURRENCY)

    slug = d.get("slug")
    if slug and not SLUG_RE.match(slug):
        errors.append(f"slug {slug!r} does not match ^[a-z0-9]+(?:-[a-z0-9]+)*$")

    for f in ("priceFrom", "priceWas", "priceSave", "deposit"):
        _pkg_money(errors, d, f)
    for i, p in enumerate(d.get("prices") or []):
        if not p.get("label"):
            errors.append(f"prices[{i}].label is required")
        _pkg_money(errors, p, "amount", label=f"prices[{i}].amount")

    for i, it in enumerate(d.get("itinerary") or []):
        for f in ("dayLabel", "title", "description"):
            if not it.get(f):
                errors.append(f"itinerary[{i}].{f} is required")

    today = date.today()
    for i, dep in enumerate(d.get("departures") or []):
        dt = _parse_date(dep.get("date"))
        if dt is None:
            errors.append(f"departures[{i}].date must be YYYY-MM-DD")
        elif dt < today:
            warnings.append(f"departures[{i}].date {dep.get('date')} is in the past")
        amt = dep.get("priceFrom")
        if amt is not None and (not isinstance(amt, str) or not PKG_MONEY_RE.match(amt)):
            errors.append(f"departures[{i}].priceFrom must be a digits-only string")
    return errors, warnings


def validate_offer(d):
    errors, warnings = [], []
    _enum(errors, d, "listingType", OFFER_LISTING_TYPE, required=True)
    _enum(errors, d, "offerType", OFFER_TYPE, required=True)
    for f in ("startDate", "endDate"):
        _required(errors, d, f)

    # listingId references an existing platform listing. The submission layer is not
    # yet live, so imports won't have a real id — we link via offerAppliesTo instead and
    # warn rather than error.
    if not d.get("listingId"):
        warnings.append("listingId unset - resolve to the target's platform id before submitting (see offerAppliesTo)")

    start, end = _parse_date(d.get("startDate")), _parse_date(d.get("endDate"))
    if d.get("startDate") and start is None:
        errors.append("startDate must be YYYY-MM-DD")
    if d.get("endDate") and end is None:
        errors.append("endDate must be YYYY-MM-DD")
    if start and end and end < start:
        errors.append("endDate must be on or after startDate")

    disc = d.get("discount")
    if disc is not None:
        if not isinstance(disc, (int, float)) or not (0 <= disc <= 100):
            errors.append("discount must be a percentage number in [0, 100]")
    return errors, warnings


_VALIDATORS = {
    "ACCOMMODATION": validate_accommodation,
    "TRANSPORT": validate_transport,
    "FOOD": validate_food,
    "PACKAGE": validate_package,
    "OFFER": validate_offer,
}


def validate(listing_type, data):
    """Return {"ok": bool, "errors": [...], "warnings": [...]} for one listing."""
    if listing_type not in _VALIDATORS:
        return {"ok": False, "errors": [f"unknown listingType {listing_type!r}"], "warnings": []}
    errors, warnings = _VALIDATORS[listing_type](data or {})
    return {"ok": not errors, "errors": errors, "warnings": warnings}
