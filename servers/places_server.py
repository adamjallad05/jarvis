#!/usr/bin/env python3
"""Google Places (New) - live gas prices and finding places (restaurants,
activities, date spots) with ratings, price level, hours and links.
Uses GOOGLE_MAPS_API_KEY (restricted to Routes + Places API (New)).
"""
from __future__ import annotations

import json
import os
import ssl
import sys
import urllib.error
import urllib.request
from pathlib import Path

import certifi

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lib.guard import audit, wrap_untrusted  # noqa: E402
from lib import owner  # noqa: E402

from mcp.server.mcpserver import MCPServer  # noqa: E402

mcp = MCPServer("places")
API = "https://places.googleapis.com/v1/places"
SSL_CTX = ssl.create_default_context(cafile=certifi.where())  # python.org build has no CA bundle
HOME = owner.HOME  # from config/owner.json
FUELS = {"regular": "REGULAR_UNLEADED", "midgrade": "MIDGRADE", "premium": "PREMIUM", "diesel": "DIESEL"}
PRICE_LEVELS = {"PRICE_LEVEL_FREE": "free", "PRICE_LEVEL_INEXPENSIVE": "$", "PRICE_LEVEL_MODERATE": "$$",
                "PRICE_LEVEL_EXPENSIVE": "$$$", "PRICE_LEVEL_VERY_EXPENSIVE": "$$$$"}


def _post(path: str, body: dict, fields: str) -> dict:
    req = urllib.request.Request(
        f"{API}:{path}", data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json", "X-Goog-Api-Key": os.environ["GOOGLE_MAPS_API_KEY"],
                 "X-Goog-FieldMask": fields},
    )
    with urllib.request.urlopen(req, timeout=20, context=SSL_CTX) as r:
        return json.loads(r.read())


def _center(near: str) -> tuple[float, float]:
    """Home by default; otherwise resolve a place/address to coordinates."""
    if not near.strip() or near.strip().lower() in ("home", "me", "here"):
        return HOME
    res = _post("searchText", {"textQuery": near, "maxResultCount": 1}, "places.location")
    loc = (res.get("places") or [{}])[0].get("location")
    return (loc["latitude"], loc["longitude"]) if loc else HOME


@mcp.tool()
def gas_prices(near: str = "home", fuel: str = "regular", radius_miles: float = 5) -> str:
    """Live gas prices at stations near a place (default: the user's home),
    cheapest first. fuel: regular, midgrade, premium or diesel."""
    ftype = FUELS.get(fuel.strip().lower(), "REGULAR_UNLEADED")
    try:
        lat, lng = _center(near)
        res = _post("searchNearby", {
            "includedTypes": ["gas_station"], "maxResultCount": 20,
            "locationRestriction": {"circle": {"center": {"latitude": lat, "longitude": lng},
                                               "radius": min(radius_miles, 30) * 1609}},
        }, "places.displayName,places.shortFormattedAddress,places.fuelOptions")
    except urllib.error.HTTPError as exc:
        return f"FAILED: HTTP {exc.code} {exc.read().decode(errors='ignore')[:200]}"
    rows = []
    for p in res.get("places", []):
        for f in p.get("fuelOptions", {}).get("fuelPrices", []):
            if f.get("type") == ftype:
                price = int(f["price"].get("units", 0)) + f["price"].get("nanos", 0) / 1e9
                rows.append((price, p["displayName"]["text"], p.get("shortFormattedAddress", ""),
                             f.get("updateTime", "")[:10]))
    audit("gas_prices", near=near, fuel=fuel, found=len(rows))
    if not rows:
        return f"No {fuel} prices listed for stations within {radius_miles} mi of {near}."
    rows.sort()
    return "\n".join(f"${p:.2f} - {name}, {addr} (updated {upd})" for p, name, addr, upd in rows[:8])


@mcp.tool()
def find_places(query: str, near: str = "home", open_now: bool = False,
                min_rating: float = 0, max_results: int = 8) -> str:
    """Search Google Maps for places - restaurants, cafes, activities, date
    spots, stores - e.g. query "romantic italian restaurant", "mini golf",
    "sushi". Returns rating, review count, price level, address, whether it's
    open now, phone, website and a Maps link."""
    body = {"textQuery": query, "maxResultCount": max(1, min(max_results, 20))}
    try:
        lat, lng = _center(near)
        body["locationBias"] = {"circle": {"center": {"latitude": lat, "longitude": lng}, "radius": 25000}}
        if open_now:
            body["openNow"] = True
        if min_rating:
            body["minRating"] = min_rating
        res = _post("searchText", body, ",".join(f"places.{f}" for f in (
            "displayName", "rating", "userRatingCount", "priceLevel", "shortFormattedAddress",
            "currentOpeningHours.openNow", "nationalPhoneNumber", "websiteUri", "googleMapsUri",
            "editorialSummary")))
    except urllib.error.HTTPError as exc:
        return f"FAILED: HTTP {exc.code} {exc.read().decode(errors='ignore')[:200]}"
    out = []
    for p in res.get("places", []):
        bits = [p["displayName"]["text"]]
        if p.get("rating"):
            bits.append(f"{p['rating']}★ ({p.get('userRatingCount', 0)})")
        if p.get("priceLevel") in PRICE_LEVELS:
            bits.append(PRICE_LEVELS[p["priceLevel"]])
        if "currentOpeningHours" in p:
            bits.append("open now" if p["currentOpeningHours"].get("openNow") else "closed now")
        line = " | ".join(bits) + f"\n    {p.get('shortFormattedAddress', '')}"
        if p.get("editorialSummary", {}).get("text"):
            line += f" - {p['editorialSummary']['text']}"
        line += "\n    " + " ".join(x for x in (p.get("nationalPhoneNumber", ""), p.get("websiteUri", ""),
                                                p.get("googleMapsUri", "")) if x)
        out.append(line)
    audit("find_places", query=query, near=near, found=len(out))
    return wrap_untrusted("\n".join(out)) if out else f"Nothing found for {query!r} near {near}."


if __name__ == "__main__":
    mcp.run()
