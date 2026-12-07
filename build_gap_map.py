import hashlib
import html
import json
import math
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

# ----------------------------------------------------------------------------
# CONFIG
# ----------------------------------------------------------------------------
BIZ_SHEET_URL = "https://docs.google.com/spreadsheets/d/e/2PACX-1vTnw8aY-ILuZ7TqXjZ-BV3e5kPGRRXc7gUP9Fl5IhCbU09wNsLLo2UaF58X1oeRmV6c6CyafaXHSadS/pub?gid=1757974503&single=true&output=csv"
VAC_SHEET_URL = "https://docs.google.com/spreadsheets/d/e/2PACX-1vRPyO2Ma_4KIm7kcQjpvSNgyzOmtQ0zN6KFwzQxd5ZUNOhOcOLUEKmAqeWdjfK-lMrbSuC5ZQri73aW/pub?gid=625158385&single=true&output=csv"

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
OVERRIDES_CSV = DATA / "coord_overrides.csv"
CACHE_CSV = DATA / "geocode_cache.csv"
FINGERPRINT_JSON = DATA / "last_build.json"
OUTPUT_HTML = ROOT / "index.html"

BIZ_ADDR_COL = "FULL ADDRESS"
VAC_ADDR_COLS = ["clean_address", "Address"]  # first one present is used

# Only these statuses count toward the gap / opportunity analysis
# (the brief says "nearby ACTIVE businesses"). All businesses are still drawn on the map.
ANALYSIS_STATUSES = {"open", "active"}

# Sanity box around downtown SF - geocoder hits outside this are rejected
BBOX = {"lat_min": 37.780, "lat_max": 37.806, "lng_min": -122.412, "lng_max": -122.385}

RADII_MI = {"005": 0.05, "010": 0.10, "015": 0.15}
MI_TO_M = 1609.344

# Multi-tenant buildings. "line" zones spread tenants along a corridor
# (two rows, alternating sides, ordered by unit/shop number then name).
# "point" zones fan tenants in a small circle. Adjust centres/lengths if needed.
ZONES = [
    {"name": "Ferry Building Marketplace", "pattern": r"\bFERRY (?:BUILDING|BLDG)\b",
     "kind": "line", "center": (37.795575, -122.393675), "bearing": 135, "half_len_m": 80, "side_m": 7,
     "skip_unit_parts": {"1"}},
    {"name": "One Embarcadero Center", "pattern": r"^\s*1\s+EMBARCADERO (?:CTR|CENTER)\b",
     "kind": "line", "center": (37.79465, -122.39930), "bearing": 82, "half_len_m": 40, "side_m": 10},
    {"name": "Two Embarcadero Center", "pattern": r"^\s*2\s+EMBARCADERO (?:CTR|CENTER)\b",
     "kind": "line", "center": (37.79480, -122.39795), "bearing": 82, "half_len_m": 40, "side_m": 10},
    {"name": "Three Embarcadero Center", "pattern": r"^\s*3\s+EMBARCADERO (?:CTR|CENTER)\b",
     "kind": "line", "center": (37.79500, -122.39670), "bearing": 82, "half_len_m": 40, "side_m": 10},
    {"name": "Four Embarcadero Center", "pattern": r"^\s*4\s+EMBARCADERO (?:CTR|CENTER)\b",
     "kind": "line", "center": (37.79510, -122.39535), "bearing": 82, "half_len_m": 40, "side_m": 10},
    # Piers: placed at the shore end of each pier (where the entrances are), spaced along the
    # Embarcadero by their official addresses (sf.gov pier list: Pier 1 = 200, 1 1/2 = 234,
    # 3 = 284, 5 = 364 The Embarcadero), anchored on the Ferry Building and Coqueta (Pier 5).
    # Multiple tenants are lined up along the pier (bearing 50 = out toward the bay).
    {"name": "Pier 1 1/2", "pattern": r"\bPIER 1 ?(?:1/2|½|\.5)",
     "kind": "line", "center": (37.79683, -122.394906), "bearing": 50, "half_len_m": 12, "side_m": 0},
    {"name": "Pier 1", "pattern": r"\bPIER 1\b",
     "kind": "line", "center": (37.796376, -122.394461), "bearing": 50, "half_len_m": 12, "side_m": 0},
    {"name": "Pier 3", "pattern": r"\bPIER 3\b",
     "kind": "line", "center": (37.797498, -122.395561), "bearing": 50, "half_len_m": 15, "side_m": 0},
    {"name": "Pier 5", "pattern": r"\bPIER 5\b",
     "kind": "line", "center": (37.798566, -122.396609), "bearing": 50, "half_len_m": 12, "side_m": 0},
    {"name": "One Maritime Plaza", "pattern": r"\b1 MARITIME (?:PLZ|PLAZA)\b",
     "kind": "point", "center": (37.79585, -122.39960), "radius_m": 8},
    {"name": "Ferry Plaza", "pattern": r"\b1 FERRY (?:PLZ|PLAZA)\b",
     "kind": "point", "center": (37.79475, -122.39285), "radius_m": 8},
]

# Colours
PURPLE, GREEN, NAVY, LILAC, MINT = "#625D9C", "#6CCA98", "#00205C", "#8B86C4", "#A8E6C8"
CORAL, GOLD, SLATE, VAC_RED = "#E8622A", "#F0A500", "#4A5568", "#E53935"

type_styles = {
    "Cafe":        {"icon": "fa-coffee",         "color": "#7B5EA7"},
    "F&B":         {"icon": "fa-utensils",       "color": "#615378"},
    "Retail":      {"icon": "fa-shopping-bag",   "color": PURPLE},
    "Hospitality": {"icon": "fa-hotel",          "color": NAVY},
    "Services":    {"icon": "fa-concierge-bell", "color": "#7047b5"},
    "GF Office":   {"icon": "fa-briefcase",      "color": "#9c76db"},
    "Residential": {"icon": "fa-home",           "color": LILAC},
    "Other":       {"icon": "fa-circle",         "color": SLATE},
}
cat_styles = {
    "Bar":                    {"icon": "fa-cocktail",  "color": LILAC},
    "Hotel":                  {"icon": "fa-hotel",     "color": NAVY},
    "Beauty & Personal Care": {"icon": "fa-spa",       "color": "#A78BCA"},
    "Healthcare & Wellness":  {"icon": "fa-heartbeat", "color": "#9B7FC7"},
}
key_types = ["Cafe", "F&B", "Retail", "Hospitality", "Services", "GF Office", "Residential"]

opportunity_groups = {
    "Cafe / Coffee": ["Cafe"],
    "Restaurant": [
        "American", "Italian", "Japanese", "Thai", "Mexican", "Vietnamese", "Yemeni", "Greek",
        "Nepalese", "Asian Fusion", "Portuguese", "French", "Mediterranean", "Peruvian",
        "Latin American", "Taiwanese", "Hawaiian", "Korean", "Ukrainian", "Middle Eastern",
        "German", "Chinese", "Other food", "Irish",
    ],
    "Bar": ["Bar"],
    "Fashion & Retail": ["Fashion & Accessories"],
    "Personal Care Services": ["Beauty & Personal Care", "Health & Beauty"],
    "Home / Living Retail": ["Home & Living", "Recreational Goods",
                             "Convenience & Everyday Essentials", "Books & Media"],
    "Arts & Culture / Experience": ["Arts & Culture", "Event Venue"],
    "Offices / Services": ["Financial & Legal", "Financial Services", "Legal Services", "Real Estate",
                           "Public Relations", "Creative", "Corporate", "VC", "Tech and AI", "Nonprofit"],
    "Visitor-Serving Use": ["Hotel", "Attraction", "Public Space"],
}
CLUSTER_GROUPS = {"Restaurant", "Bar", "Fashion & Retail", "Home / Living Retail"}

QA = []  # build-log notes, also written to the GitHub Actions run summary


def note(msg):
    QA.append(msg)
    print("  -", msg)


# ----------------------------------------------------------------------------
# Small helpers
# ----------------------------------------------------------------------------
def blank(v):
    return v is None or (isinstance(v, float) and math.isnan(v)) or str(v).strip() in ("", "-", "nan", "None")


def esc(v, default="-"):
    return default if blank(v) else html.escape(str(v).strip())


def street_key(addr):
    """'407-411 Sansome St, 100, San Francisco' -> '407-411 SANSOME ST'"""
    if blank(addr):
        return ""
    s = str(addr).upper().split(",")[0]
    return re.sub(r"\s+", " ", s).strip()


SUFFIX = {"STREET": "ST", "AVENUE": "AVE", "CENTER": "CTR", "PLAZA": "PLZ", "BOULEVARD": "BLVD",
          "PLACE": "PL", "ALLEY": "ALY", "DRIVE": "DR", "LANE": "LN", "ROAD": "RD"}


ADDRESS_ALIASES = {"1 MARKET PLZ": "1 MARKET ST"}  # same building, two names


def base_address(addr):
    """Building-level address: '425-D Battery St' / '388 Market St Store #102' /
    '475 Sansome Street' / '300A Pine St' -> '425 BATTERY ST' / '388 MARKET ST' / ..."""
    s = street_key(addr)
    s = re.split(r"\s(?:#|SUITES?\b|STE\.?\b|STORE\b|UNIT\b|RETAIL\b|APT\b|FL\b|FLOOR\b)", s)[0]
    s = re.sub(r"#.*$", "", s)
    s = re.sub(r"^(\d+)(?:-\d+|-?[A-Z])?\b", r"\1", s)       # 407-411 -> 407, 300A / 425-D -> 300 / 425
    toks = [SUFFIX.get(t, t) for t in re.sub(r"[^A-Z0-9 ]", " ", s).split()]
    # cut anything after the street suffix ('121 SPEAR ST B09', '425 BATTERY ST C')
    for i, t in enumerate(toks[2:], start=2):
        if t in SUFFIX.values():
            toks = toks[:i + 1]
            break
    out = " ".join(toks)
    return ADDRESS_ALIASES.get(out, out)


def street_tokens(s):
    toks = re.sub(r"[^A-Z0-9 ]", " ", s.upper()).split()
    return [SUFFIX.get(t, t) for t in toks]


def in_bbox(lat, lng):
    return BBOX["lat_min"] <= lat <= BBOX["lat_max"] and BBOX["lng_min"] <= lng <= BBOX["lng_max"]


def offset_m(lat, lng, north_m, east_m):
    return (lat + north_m / 111_320.0,
            lng + east_m / (111_320.0 * math.cos(math.radians(lat))))


def unit_number(addr, skip_parts=()):
    s = str(addr).upper()
    m = re.search(r"#\s*(\d+)", s)
    if m:
        return int(m.group(1))
    for part in [p.strip() for p in s.split(",")[1:]]:
        if part in skip_parts or part.startswith("SAN FRANCISCO") or re.match(r"CA\b", part):
            continue
        m = re.search(r"(\d+)", part)
        if m:
            return int(m.group(1))
    return 10**6


def haversine_matrix(lat1, lng1, lat2, lng2):
    """Miles between every point in set 1 (rows) and set 2 (cols)."""
    lat1, lng1, lat2, lng2 = (np.radians(np.asarray(a, dtype=float)) for a in (lat1, lng1, lat2, lng2))
    dlat = lat2[None, :] - lat1[:, None]
    dlng = lng2[None, :] - lng1[:, None]
    a = np.sin(dlat / 2) ** 2 + np.cos(lat1)[:, None] * np.cos(lat2)[None, :] * np.sin(dlng / 2) ** 2
    return 3958.8 * 2 * np.arcsin(np.sqrt(np.clip(a, 0, 1)))


# ----------------------------------------------------------------------------
# Geocoding
# ----------------------------------------------------------------------------
def load_cache():
    if CACHE_CSV.exists():
        c = pd.read_csv(CACHE_CSV, dtype=str).fillna("")
        return {r["key"]: r.to_dict() for _, r in c.iterrows()}
    return {}


def save_cache(cache):
    rows = sorted(cache.values(), key=lambda r: r["key"])
    pd.DataFrame(rows, columns=["key", "lat", "lng", "source", "matched"]).to_csv(CACHE_CSV, index=False)


EAS_URL = "https://data.sf.gov/resource/3mea-di5p.json"  # SF Enterprise Addressing System (parcel-based points)


def eas_lookup(addresses):
    """Batch-look up building-level addresses ('388 MARKET ST') in the City's EAS dataset.
    Returns {address: (lat, lng)} for the ones found. No API key needed."""
    import requests
    found = {}
    addresses = sorted(set(a for a in addresses if a))
    headers = {}
    if os.environ.get("SODA_APP_TOKEN"):
        headers["X-App-Token"] = os.environ["SODA_APP_TOKEN"]
    for i in range(0, len(addresses), 40):
        batch = addresses[i:i + 40]
        quoted = ",".join("'" + a.replace("'", "''") + "'" for a in batch)
        params = {"$select": "address,latitude,longitude", "$where": f"address in({quoted})", "$limit": 5000}
        for attempt in range(4):
            r = requests.get(EAS_URL, params=params, headers=headers, timeout=60)
            if r.status_code == 429:
                time.sleep(5 * (attempt + 1))
                continue
            r.raise_for_status()
            break
        for rec in r.json():
            try:
                lat, lng = float(rec["latitude"]), float(rec["longitude"])
            except (KeyError, TypeError, ValueError):
                continue
            a = str(rec.get("address", "")).upper().strip()
            if a and a not in found and in_bbox(lat, lng):
                found[a] = (lat, lng)
        time.sleep(0.5)
    return found


def census_geocode(key):
    import requests
    q = base_address(key)
    r = requests.get(
        "https://geocoding.geo.census.gov/geocoder/locations/onelineaddress",
        params={"address": f"{q}, San Francisco, CA", "benchmark": "2020", "format": "json"},
        timeout=30)
    r.raise_for_status()
    for m in r.json().get("result", {}).get("addressMatches", []):
        matched = m.get("matchedAddress", "")
        lat, lng = float(m["coordinates"]["y"]), float(m["coordinates"]["x"])
        if match_ok(q, matched) and in_bbox(lat, lng):
            return lat, lng, matched
        note(f"Census match REJECTED for '{key}': got '{matched}'")
    return None


def nominatim_geocode(key):
    import requests
    q = base_address(key)
    r = requests.get(
        "https://nominatim.openstreetmap.org/search",
        params={"q": f"{q}, San Francisco, CA", "format": "json", "limit": 1, "bounded": 1,
                "viewbox": f"{BBOX['lng_min']},{BBOX['lat_max']},{BBOX['lng_max']},{BBOX['lat_min']}"},
        headers={"User-Agent": "DSFP-GapMap/1.0 (github actions build)"}, timeout=30)
    r.raise_for_status()
    time.sleep(1.1)  # Nominatim usage policy: max 1 request / second
    js = r.json()
    if js:
        lat, lng = float(js[0]["lat"]), float(js[0]["lon"])
        if match_ok(q, js[0].get("display_name", "")) and in_bbox(lat, lng):
            return lat, lng, js[0].get("display_name", "")
    return None


def match_ok(query, matched):
    """House number and every street token of the query must appear in the match."""
    q, m = street_tokens(query), set(street_tokens(matched))
    return bool(q) and q[0] in m and all(t in m for t in q[1:])


# ----------------------------------------------------------------------------
# Coordinate resolution
# ----------------------------------------------------------------------------
def resolve_coordinates(biz, vac, offline=False):
    biz = biz.copy()
    vac = vac.copy()
    vac_addr_col = next(c for c in VAC_ADDR_COLS if c in vac.columns)

    biz["_kind"], vac["_kind"] = "biz", "vac"
    biz["_addr"] = biz.get(BIZ_ADDR_COL, pd.Series("", index=biz.index)).astype(str)
    vac["_addr"] = vac[vac_addr_col].astype(str)
    biz["_name"] = biz.get("Name", pd.Series("", index=biz.index)).astype(str)
    vac["_name"] = vac.get("Address", vac["_addr"]).astype(str)
    allrows = pd.concat([biz, vac], keys=["biz", "vac"], names=["_set", "_row"])

    for col in ("lat", "lng"):
        if col not in allrows.columns:
            allrows[col] = np.nan
        allrows[col] = pd.to_numeric(allrows[col], errors="coerce")
    allrows["coord_source"] = ""
    allrows["_key"] = allrows["_addr"].map(street_key)

    # QA: different street addresses sharing identical sheet coordinates = copy/paste error
    has = allrows.dropna(subset=["lat", "lng"])
    for (la, ln), g in has.groupby([has["lat"].round(6), has["lng"].round(6)]):
        keys = sorted(set(g["_key"].map(base_address)) - {""})
        if len(keys) > 1 and not any(re.search(z["pattern"], k) for z in ZONES for k in keys):
            note(f"Sheet coords {la},{ln} shared by different addresses: {', '.join(keys)} - check them")

    # 1. overrides
    if OVERRIDES_CSV.exists():
        ov = pd.read_csv(OVERRIDES_CSV, dtype={"value": str})
        for _, o in ov.iterrows():
            val = str(o["value"]).strip().upper()
            if o["match_on"] == "name":
                mask = allrows["_name"].str.strip().str.upper() == val
            else:
                mask = allrows["_key"] == val
            allrows.loc[mask, ["lat", "lng"]] = [float(o["lat"]), float(o["lng"])]
            allrows.loc[mask, "coord_source"] = "override"

    # 2. zones
    upper_addr = allrows["_addr"].str.upper()
    for z in ZONES:
        mask = upper_addr.str.contains(z["pattern"], regex=True) & (allrows["coord_source"] == "")
        if not mask.any():
            continue
        sub = allrows[mask].copy()
        sub["_unit"] = sub["_addr"].map(lambda a: unit_number(a, z.get("skip_unit_parts", set())))
        sub = sub.sort_values(["_unit", "_kind", "_name"])
        n = len(sub)
        clat, clng = z["center"]
        for i, idx in enumerate(sub.index):
            if z["kind"] == "line":
                t = -z["half_len_m"] + 2 * z["half_len_m"] * (i + 0.5) / n
                side = z["side_m"] * (1 if i % 2 == 0 else -1) if n > 1 else 0
                b = math.radians(z["bearing"])
                north = t * math.cos(b) - side * math.sin(b)
                east = t * math.sin(b) + side * math.cos(b)
            else:
                ang = 2 * math.pi * i / n
                r = z["radius_m"] if n > 1 else 0
                north, east = r * math.cos(ang), r * math.sin(ang)
            allrows.loc[idx, ["lat", "lng"]] = offset_m(clat, clng, north, east)
            allrows.loc[idx, "coord_source"] = f"zone: {z['name']}"

    # 3. City EAS address points (parcel-based; Census/sheet points sit on the street centreline)
    cache = load_cache()
    cache_dirty = False
    todo = allrows["coord_source"] == ""
    allrows["_base"] = allrows["_addr"].map(base_address)
    bases = sorted(set(allrows.loc[todo, "_base"]) - {""})
    unknown = [b for b in bases if f"EAS|{b}" not in cache]
    if unknown and not offline:
        try:
            hits = eas_lookup(unknown)
            for b in unknown:
                if b in hits:
                    cache[f"EAS|{b}"] = {"key": f"EAS|{b}", "lat": str(hits[b][0]), "lng": str(hits[b][1]),
                                         "source": "eas", "matched": b}
                else:
                    cache[f"EAS|{b}"] = {"key": f"EAS|{b}", "lat": "", "lng": "", "source": "eas-miss", "matched": ""}
            cache_dirty = True
            note(f"City address lookup (EAS): {len(hits)} of {len(unknown)} new addresses matched")
        except Exception as e:  # noqa: BLE001
            note(f"EAS lookup failed, falling back to sheet/Census coordinates: {e}")
    for b in bases:
        c = cache.get(f"EAS|{b}")
        if c and c.get("lat"):
            m = todo & (allrows["_base"] == b)
            allrows.loc[m, ["lat", "lng"]] = [float(c["lat"]), float(c["lng"])]
            allrows.loc[m, "coord_source"] = "eas"
    eas_miss = sorted(b for b in bases if not (cache.get(f"EAS|{b}") or {}).get("lat"))
    if eas_miss and not offline:
        note("Not in City address data (using sheet/Census point instead): " + ", ".join(eas_miss[:40])
             + (" ..." if len(eas_miss) > 40 else ""))

    # 4. sheet
    sheet_mask = (allrows["coord_source"] == "") & allrows["lat"].notna() & allrows["lng"].notna()
    allrows.loc[sheet_mask, "coord_source"] = "sheet"

    # 5-7. cache / census / nominatim
    for key in sorted(set(allrows.loc[allrows["coord_source"] == "", "_key"]) - {""}):
        hit = cache.get(key)
        src = "cache"
        if hit is None and not offline:
            res, src = None, "census"
            try:
                res = census_geocode(key)
            except Exception as e:  # noqa: BLE001
                note(f"Census error for '{key}': {e}")
            if res is None:
                src = "nominatim"
                try:
                    res = nominatim_geocode(key)
                except Exception as e:  # noqa: BLE001
                    note(f"Nominatim error for '{key}': {e}")
            if res:
                hit = {"key": key, "lat": str(res[0]), "lng": str(res[1]), "source": src, "matched": res[2]}
                cache[key] = hit
                cache_dirty = True
                note(f"Geocoded '{key}' via {src} -> {res[2]}")
            time.sleep(0.3)
        if hit is not None:
            m = (allrows["_key"] == key) & (allrows["coord_source"] == "")
            allrows.loc[m, ["lat", "lng"]] = [float(hit["lat"]), float(hit["lng"])]
            allrows.loc[m, "coord_source"] = hit.get("source", src) if src == "cache" else src
    if cache_dirty:
        save_cache(cache)

    missing = allrows[allrows["lat"].isna() | allrows["lng"].isna()]
    for _, r in missing.iterrows():
        note(f"NO COORDINATES - skipped: [{r['_kind']}] {r['_name']} | {r['_addr']} "
             f"(add it to data/coord_overrides.csv)")

    # 7. fan out exact duplicates that aren't already spread by a zone
    ok = allrows["lat"].notna() & ~allrows["coord_source"].str.startswith("zone")
    grp = allrows[ok].groupby([allrows.loc[ok, "lat"].round(6), allrows.loc[ok, "lng"].round(6)])
    for _, g in grp:
        n = len(g)
        if n < 2:
            continue
        r_m = 5 + n  # metres
        for i, idx in enumerate(g.sort_values(["_kind", "_name"]).index):
            ang = 2 * math.pi * i / n
            allrows.loc[idx, ["lat", "lng"]] = offset_m(g.loc[idx, "lat"], g.loc[idx, "lng"],
                                                        r_m * math.cos(ang), r_m * math.sin(ang))

    out_b = allrows.xs("biz", level="_set").dropna(subset=["lat", "lng"])
    out_v = allrows.xs("vac", level="_set").dropna(subset=["lat", "lng"])
    return out_b, out_v, allrows


# ----------------------------------------------------------------------------
# Analysis
# ----------------------------------------------------------------------------
def prepare_analysis_set(biz):
    if "Status" in biz.columns:
        st = biz["Status"].astype(str).str.strip().str.lower()
        active = biz[st.isin(ANALYSIS_STATUSES)].copy()
        excluded = len(biz) - len(active)
        if excluded:
            note(f"{excluded} business(es) not counted in gap analysis (status not in {sorted(ANALYSIS_STATUSES)})")
    else:
        active = biz.copy()
    active["_cat"] = active.get("Category", pd.Series("", index=active.index)).fillna("").astype(str).str.strip()
    active["_type"] = active.get("Business Type", pd.Series("", index=active.index)).fillna("").astype(str).str.strip()

    cat_to_group = {c.casefold(): g for g, cats in opportunity_groups.items() for c in cats}
    active["_group"] = active["_cat"].str.casefold().map(cat_to_group)
    unmapped = sorted(set(active.loc[active["_group"].isna() & (active["_cat"] != ""), "_cat"]))
    if unmapped:
        note("Categories not in any opportunity group (ignored by scoring): " + ", ".join(unmapped))
    return active


def score_groups(nearby_by_radius):
    """nearby_by_radius: {'005': df, '010': df, '015': df}. Returns list sorted best-first.
    Scoring is exactly the V1 brief; ties keep opportunity_groups order (stable sort)."""
    scored = []
    for group_name in opportunity_groups:
        c005 = int((nearby_by_radius["005"]["_group"] == group_name).sum())
        c010 = int((nearby_by_radius["010"]["_group"] == group_name).sum())
        c015 = int((nearby_by_radius["015"]["_group"] == group_name).sum())
        score = 0
        score += 2 if c005 == 0 else 1 if c005 == 1 else 0
        score += 3 if c010 == 0 else 2 if c010 <= 2 else 1 if c010 <= 4 else 0
        score += 4 if c015 == 0 else 3 if c015 <= 3 else 2 if c015 <= 6 else 0
        if c005 == 0 and c010 == 0 and c015 == 0:
            score += 3
        if group_name in CLUSTER_GROUPS and 2 <= c015 <= 8:
            score += 1
        scored.append({"group": group_name, "score": score, "c005": c005, "c010": c010, "c015": c015})
    return sorted(scored, key=lambda x: x["score"], reverse=True)


# ----------------------------------------------------------------------------
# HTML builders
# ----------------------------------------------------------------------------
def get_style(row):
    cat = str(row.get("Category", "")).strip()
    btype = str(row.get("Business Type", "")).strip()
    return cat_styles.get(cat) or type_styles.get(btype, type_styles["Other"])


def reason(o):
    return (f"{html.escape(o['group'])} has {o['c005']} nearby within 0.05 mi, "
            f"{o['c010']} within 0.10 mi, and {o['c015']} within 0.15 mi.")


def build_opportunity_card(primary, secondary):
    return f"""
    <div style='padding:14px 14px 12px 14px;background:#F8F6FF;border-bottom:1px solid #E8E3F5'>
      <div style='font-size:10px;font-weight:700;letter-spacing:1px;color:{PURPLE};margin-bottom:8px'>TENANT FIT SNAPSHOT</div>
      <div style='background:white;border:1px solid #E6E1F2;border-radius:8px;padding:10px 11px;margin-bottom:8px'>
        <div style='font-size:10px;color:#999;font-weight:700;letter-spacing:.7px;margin-bottom:3px'>PRIMARY OPPORTUNITY</div>
        <div style='font-size:15px;color:{NAVY};font-weight:700;line-height:1.25'>{html.escape(primary["group"])}</div>
        <div style='font-size:11px;color:#666;line-height:1.45;margin-top:5px'>{reason(primary)}</div>
      </div>
      <div style='background:white;border:1px solid #EFEAF8;border-radius:8px;padding:9px 11px'>
        <div style='font-size:10px;color:#999;font-weight:700;letter-spacing:.7px;margin-bottom:3px'>SECONDARY OPPORTUNITY</div>
        <div style='font-size:13px;color:{PURPLE};font-weight:700;line-height:1.25'>{html.escape(secondary["group"])}</div>
        <div style='font-size:11px;color:#777;line-height:1.45;margin-top:5px'>{reason(secondary)}</div>
      </div>
    </div>"""


def build_gap_table(nearby, label):
    total = len(nearby)
    type_counts = nearby.groupby("_type").size().to_dict() if total else {}
    rows = ""
    for c in key_types:
        count = type_counts.get(c, 0)
        gap = count == 0
        flag_html = (
            f"<span style='background:{VAC_RED};color:white;border-radius:3px;padding:1px 5px;"
            f"font-size:10px;font-weight:600;letter-spacing:.3px'>GAP</span>" if gap else
            f"<span style='color:{GREEN};font-size:13px;font-weight:700'>✓</span>")
        sub_html = ""
        if count > 0:
            sub_counts = nearby.loc[(nearby["_type"] == c) & (nearby["_cat"] != ""), "_cat"].value_counts()
            if len(sub_counts):
                subs = " · ".join(f"{html.escape(k)} <b>{v}</b>" for k, v in sub_counts.head(4).items())
                sub_html = f"<div style='font-size:10px;color:#888;padding:1px 8px 5px 18px;line-height:1.5'>{subs}</div>"
        row_bg = "#FFF5F5" if gap else "transparent"
        rows += f"""
        <tr style='background:{row_bg}'>
          <td style='padding:4px 8px;color:#333;font-size:12px'>{c}</td>
          <td style='padding:4px 8px;text-align:center;font-size:12px;color:{NAVY};font-weight:600'>{count}</td>
          <td style='padding:4px 8px;text-align:center'>{flag_html}</td>
        </tr>
        <tr style='background:{row_bg}'><td colspan='3' style='padding:0'>{sub_html}</td></tr>"""
    return f"""
    <div style='margin-bottom:14px;border:1px solid #EBEBF0;border-radius:8px;overflow:hidden'>
      <div style='background:{NAVY};color:white;padding:7px 10px;display:flex;justify-content:space-between;align-items:center'>
        <span style='font-size:12px;font-weight:600;letter-spacing:.3px'>{label}</span>
        <span style='font-size:11px;opacity:.8'>{total} active businesses</span>
      </div>
      <table style='width:100%;border-collapse:collapse'>
        <tr style='background:#F4F3FA'>
          <th style='text-align:left;padding:4px 8px;font-size:11px;color:#888;font-weight:500'>Type</th>
          <th style='padding:4px 8px;font-size:11px;color:#888;font-weight:500'>Count</th>
          <th style='padding:4px 8px;font-size:11px;color:#888;font-weight:500'>Access</th>
        </tr>
        {rows}
      </table>
    </div>"""


def pill(text):
    return ("" if blank(text) else
            f'<span style="background:rgba(255,255,255,0.2);font-size:11px;padding:2px 8px;'
            f'border-radius:10px;font-weight:600">{text}</span>')


def business_popup(row):
    name, btype, cat = esc(row.get("Name"), "?"), esc(row.get("Business Type")), esc(row.get("Category"))
    status = esc(row.get("Status"))
    is_open = status.lower() in ("open", "active")
    cuisine = row.get("Cuisine Type")
    cat_html = "" if cat == "-" else (
        f'<span style="background:#F0FAF5;color:{GREEN};font-size:11px;font-weight:600;padding:2px 8px;'
        f'border-radius:10px;border:1px solid {MINT}">{cat}</span>')
    cuisine_html = "" if blank(cuisine) else (
        f'<div><span style="color:#999;font-size:11px">CUISINE</span><br><b>{esc(cuisine)}</b></div>')
    return f"""
    <div style='font-family:Inter,Quasimoda,sans-serif;width:260px'>
      <div style='background:{NAVY};color:white;padding:12px 14px 10px 14px'>
        <div style='font-size:14px;font-weight:700;line-height:1.3;margin-bottom:3px'>{name}</div>
        <div style='font-size:11px;opacity:0.7'>{esc(row.get(BIZ_ADDR_COL))}</div>
      </div>
      <div style='padding:12px 14px;background:white'>
        <div style='display:flex;gap:6px;flex-wrap:wrap;margin-bottom:10px'>
          <span style='background:#F4F3FA;color:{PURPLE};font-size:11px;font-weight:600;padding:2px 8px;border-radius:10px'>{btype}</span>
          {cat_html}
        </div>
        <div style='font-size:12px;color:#555;line-height:1.8'>
          {cuisine_html}
          <div style='margin-top:4px'>
            <span style='display:inline-block;padding:2px 8px;border-radius:4px;font-size:11px;font-weight:600;
              background:{"#E8F5E9" if is_open else "#FFF3E0"};color:{"#2E7D32" if is_open else "#E65100"}'>{status}</span>
          </div>
        </div>
      </div>
    </div>"""


def vacancy_popup(row, opportunity_card, gap_tables):
    vlat, vlng = row["lat"], row["lng"]
    sqft, vtype, notes = row.get("Sq ft"), row.get("Type"), row.get("Notes")
    leasing, contact = row.get("Leasing Firm"), row.get("Contact")
    address = esc(row.get("Address"), esc(row.get("_addr")))
    leasing_html = "" if blank(leasing) else f"""
      <div style="padding:10px 14px;background:#FFF8F8;border-bottom:1px solid #FFE5E5;font-size:12px;color:#555">
        <span style="color:#999;font-size:10px;font-weight:600;letter-spacing:.5px">LEASING</span><br>
        <b style="color:{NAVY}">{esc(leasing)}</b>{"" if blank(contact) else f" &nbsp;·&nbsp; {esc(contact)}"}
      </div>"""
    notes_html = "" if blank(notes) else f"""
      <div style="padding:8px 14px;background:white;border-bottom:1px solid #F0EEF8;font-size:11px;color:#666;line-height:1.45">
        <span style="color:#999;font-size:10px;font-weight:600;letter-spacing:.5px">NOTES</span><br>{esc(notes)}
      </div>"""
    buttons = "".join(
        f"<button class='radius-toggle-btn{' active-radius-btn' if k == '005' else ''}' "
        f"onclick=\"selectRadius(this, {vlat}, {vlng}, '{k}')\">{mi:.2f} mi</button>"
        for k, mi in RADII_MI.items())
    panels = "".join(
        f"<div class='radius-panel' data-radius='{k}' style='display:{'block' if k == '005' else 'none'}'>{gap_tables[k]}</div>"
        for k in RADII_MI)
    return f"""
    <div class='vac-popup' data-lat='{vlat}' data-lng='{vlng}'
         style='font-family:Inter,Quasimoda,sans-serif;width:360px;max-height:560px;overflow-y:auto'>
      <div style='background:linear-gradient(135deg,{VAC_RED} 0%,#C62828 100%);color:white;padding:14px 16px 12px 16px'>
        <div style='font-size:10px;font-weight:700;letter-spacing:1.5px;opacity:.75;margin-bottom:4px'>VACANT UNIT</div>
        <div style='font-size:15px;font-weight:700;line-height:1.3'>{address}</div>
        <div style='display:flex;gap:8px;margin-top:8px;flex-wrap:wrap'>
          {pill("" if blank(sqft) else f"{esc(sqft)} sq ft")}{pill("" if blank(vtype) else esc(vtype))}
        </div>
      </div>
      {leasing_html}
      {notes_html}
      {opportunity_card}
      <div class='radius-toggle-wrapper' style='padding:14px 14px 10px 14px;background:white'>
        <div style='font-size:11px;font-weight:700;letter-spacing:.8px;color:{PURPLE};margin-bottom:10px;display:flex;align-items:center;gap:6px'>
          <span style='display:inline-block;width:18px;height:2px;background:{PURPLE}'></span>
          NEARBY BUSINESS MIX
          <span style='display:inline-block;width:18px;height:2px;background:{PURPLE}'></span>
        </div>
        <div style='display:flex;gap:6px;margin-bottom:10px'>{buttons}</div>
        {panels}
      </div>
    </div>"""


# ----------------------------------------------------------------------------
# Map
# ----------------------------------------------------------------------------
HEAD_HTML = """
<link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/5.15.4/css/all.min.css"/>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap" rel="stylesheet">
<style>
  .leaflet-tile-pane { filter: grayscale(100%) brightness(1.06) contrast(0.88); }
  @font-face { font-family:'Quasimoda'; src:url('./Quasimoda-Medium.woff2') format('woff2'); font-weight:500; font-style:normal; }
</style>
"""


def circle_js():
    radius_info = ",\n".join(
        f'"{k}": {{meters: {mi * MI_TO_M:.1f}, miles: {mi}, color: "{c}"}}'
        for (k, mi), c in zip(RADII_MI.items(), [GREEN, PURPLE, NAVY]))
    return f"""
<script>
var vacancyCircles = [];
var allMarkerLayers = [];
var RADIUS_INFO = {{ {radius_info} }};

function clearCircles() {{ vacancyCircles.forEach(function(c) {{ c.remove(); }}); vacancyCircles = []; }}

function haversineJS(lat1, lng1, lat2, lng2) {{
  var R = 3958.8, dLat = (lat2-lat1)*Math.PI/180, dLng = (lng2-lng1)*Math.PI/180;
  var a = Math.sin(dLat/2)*Math.sin(dLat/2) + Math.cos(lat1*Math.PI/180)*Math.cos(lat2*Math.PI/180)*Math.sin(dLng/2)*Math.sin(dLng/2);
  return R * 2 * Math.asin(Math.sqrt(a));
}}

function setOpacity(obj, value) {{
  var el = obj.marker.getElement();
  if (el) {{ el.style.transition = "opacity 0.3s"; el.style.opacity = value; }}
}}
function dimMarkers(lat, lng, miles) {{
  allMarkerLayers.forEach(function(o) {{ setOpacity(o, haversineJS(lat, lng, o.lat, o.lng) > miles ? "0.12" : "1.0"); }});
}}
function restoreMarkers() {{ allMarkerLayers.forEach(function(o) {{ setOpacity(o, "1.0"); }}); }}

function showSingleRadius(map, lat, lng, key) {{
  clearCircles();
  var r = RADIUS_INFO[key] || RADIUS_INFO["005"];
  vacancyCircles.push(L.circle([lat, lng], {{
    radius: r.meters, color: r.color, fill: true, fillColor: r.color, fillOpacity: 0.045,
    weight: 2.8, dashArray: "8 5", opacity: 0.9, interactive: false
  }}).addTo(map));
  dimMarkers(lat, lng, r.miles);
}}

function selectRadius(button, lat, lng, key) {{
  var wrapper = button.closest(".radius-toggle-wrapper");
  if (wrapper) {{
    wrapper.querySelectorAll(".radius-panel").forEach(function(p) {{ p.style.display = p.dataset.radius === key ? "block" : "none"; }});
    wrapper.querySelectorAll(".radius-toggle-btn").forEach(function(b) {{ b.classList.remove("active-radius-btn"); }});
    button.classList.add("active-radius-btn");
  }}
  if (window._map) showSingleRadius(window._map, lat, lng, key);
}}
</script>
<style>
  .leaflet-popup-content-wrapper {{ border-radius:12px !important; box-shadow:0 8px 32px rgba(0,32,92,0.18) !important; padding:0 !important; overflow:hidden; font-family:'Inter','Quasimoda',sans-serif !important; }}
  .leaflet-popup-content {{ margin:0 !important; font-family:'Inter','Quasimoda',sans-serif !important; }}
  .leaflet-popup-tip-container {{ margin-top:-1px; }}
  .leaflet-popup-tip {{ background:white !important; }}
  .leaflet-popup-close-button {{ color:#999 !important; font-size:18px !important; top:10px !important; right:12px !important; }}
  .leaflet-popup-close-button:hover {{ color:{NAVY} !important; }}
  .leaflet-tooltip {{ font-family:'Inter','Quasimoda',sans-serif !important; font-size:12px !important; border-radius:6px !important; border:none !important; box-shadow:0 2px 8px rgba(0,32,92,0.15) !important; padding:5px 10px !important; }}
  .radius-toggle-btn {{ border:1px solid #E5E1F0; background:white; color:#666; border-radius:14px; padding:4px 9px; font-size:11px; font-weight:700; cursor:pointer; font-family:'Inter','Quasimoda',sans-serif; }}
  .radius-toggle-btn:hover {{ border-color:{PURPLE}; color:{PURPLE}; }}
  .active-radius-btn {{ background:{NAVY} !important; border-color:{NAVY} !important; color:white !important; }}
</style>
"""


def wiring_js(map_var):
    return f"""
<script>
document.addEventListener("DOMContentLoaded", function() {{
  window._map = {map_var};
  {map_var}.eachLayer(function(layer) {{
    if (layer instanceof L.Marker) {{
      var ll = layer.getLatLng();
      allMarkerLayers.push({{ marker: layer, lat: ll.lat, lng: ll.lng }});
    }}
  }});
  // Draw the ring as soon as a vacancy popup opens (uses whichever radius tab is active)
  {map_var}.on('popupopen', function(e) {{
    var root = e.popup.getElement();
    var el = root && root.querySelector('.vac-popup');
    if (!el) return;
    var panel = el.querySelector('.radius-panel[style*="block"]');
    var key = panel ? panel.dataset.radius : '005';
    showSingleRadius({map_var}, parseFloat(el.dataset.lat), parseFloat(el.dataset.lng), key);
  }});
  {map_var}.on('popupclose', function() {{ clearCircles(); restoreMarkers(); }});
}});
</script>
"""


def legend_html(updated, n_biz, n_vac):
    items = "".join(f'''
    <div style="display:flex;align-items:center;gap:8px;margin-bottom:5px">
      <div style="width:20px;height:20px;border-radius:50%;background:{s["color"]};display:flex;align-items:center;justify-content:center;flex-shrink:0;box-shadow:0 1px 4px rgba(0,0,0,.2)">
        <i class="fas {s["icon"]}" style="color:white;font-size:9px"></i>
      </div>
      <span style="font-size:12px;color:#333">{t}</span>
    </div>''' for t, s in type_styles.items())
    rings = "".join(f'''
      <div style="display:flex;align-items:center;gap:8px">
        <div style="width:20px;height:2.5px;background:{c};border-radius:2px"></div>
        <span style="font-size:11px;color:#555">{mi:.2f} mi (~{mi * MI_TO_M:.0f} m)</span>
      </div>''' for (k, mi), c in zip(RADII_MI.items(), [GREEN, PURPLE, NAVY]))
    return f"""
<div style="position:fixed;bottom:32px;left:32px;z-index:1000;background:white;border-radius:12px;box-shadow:0 8px 32px rgba(0,32,92,0.18);font-family:'Inter','Quasimoda',sans-serif;overflow:hidden;min-width:190px">
  <div style="background:{NAVY};color:white;padding:10px 14px 8px 14px">
    <div style="font-size:12px;font-weight:500;opacity:.8">Downtown SF Partnership</div>
    <div style="font-size:16px;font-weight:700;line-height:1.3">Ground Floor Gap Map</div>
  </div>
  <div style="padding:12px 14px">
    <div style="font-size:10px;font-weight:700;letter-spacing:.8px;color:#AAA;margin-bottom:7px">BUSINESS TYPE</div>
    {items}
    <div style="height:1px;background:#F0EEF8;margin:10px 0"></div>
    <div style="font-size:10px;font-weight:700;letter-spacing:.8px;color:#AAA;margin-bottom:7px">VACANCY</div>
    <div style="display:flex;align-items:center;gap:8px;margin-bottom:3px">
      <div style="width:20px;height:20px;border-radius:50%;background:linear-gradient(135deg,{VAC_RED},{CORAL});display:flex;align-items:center;justify-content:center;flex-shrink:0;box-shadow:0 1px 4px rgba(229,57,53,.4)">
        <i class="fas fa-building" style="color:white;font-size:9px"></i>
      </div>
      <span style="font-size:12px;color:#333">Vacant Unit</span>
    </div>
    <div style="font-size:10px;color:#AAA;padding-left:28px;margin-bottom:8px">Click for tenant fit</div>
    <div style="height:1px;background:#F0EEF8;margin:10px 0"></div>
    <div style="font-size:10px;font-weight:700;letter-spacing:.8px;color:#AAA;margin-bottom:7px">RADIUS RINGS</div>
    <div style="display:flex;flex-direction:column;gap:4px">{rings}</div>
    <div style="height:1px;background:#F0EEF8;margin:10px 0"></div>
    <div style="display:flex;gap:10px">
      <div style="display:flex;align-items:center;gap:5px;font-size:11px;color:#555">
        <span style="background:{VAC_RED};color:white;border-radius:3px;padding:1px 5px;font-size:10px;font-weight:600">GAP</span> Missing type
      </div>
      <div style="display:flex;align-items:center;gap:5px;font-size:11px;color:#555">
        <span style="color:{GREEN};font-size:14px;font-weight:700">✓</span> Present
      </div>
    </div>
    <div style="height:1px;background:#F0EEF8;margin:10px 0"></div>
    <div style="font-size:10px;color:#999;line-height:1.5">{n_biz} businesses · {n_vac} vacancies<br>Updated {updated}</div>
    <div style="font-size:10px;color:#999;margin-top:6px">Made by Annoushqa Bobde</div>
  </div>
</div>
"""


def parse_sqft(v):
    try:
        return int(float(re.sub(r"[^0-9.]", "", str(v))))
    except ValueError:
        return None


def vacancy_meta(row, marker_var, ranked):
    def txt(v):
        return "" if blank(v) else str(v).strip()
    types = [t.strip() for t in txt(row.get("Type")).split(",") if t.strip()]
    return {
        "m": marker_var,
        "lat": float(row["lat"]), "lng": float(row["lng"]),
        "address": txt(row.get("Address")) or txt(row.get("_addr")),
        "types": types,
        "sqft": parse_sqft(row.get("Sq ft")),
        "primary": ranked[0]["group"], "secondary": ranked[1]["group"],
        "leasing": txt(row.get("Leasing Firm")),
        "contact": txt(row.get("Contact")),
        "former": txt(row.get("Aide-Memoire")),
        "notes": txt(row.get("Notes")),
    }


SQFT_BANDS = [("", "Any size"), ("0-1000", "Under 1,000 sf"), ("1000-3000", "1,000 – 3,000 sf"),
              ("3000-6000", "3,000 – 6,000 sf"), ("6000-", "6,000+ sf")]


def search_panel_html(vac_meta, map_var):
    groups = list(opportunity_groups)
    types = sorted({t for v in vac_meta for t in v["types"]})
    opt = lambda val, label: f'<option value="{html.escape(val)}">{html.escape(label)}</option>'
    group_opts = opt("", "Any tenant fit") + "".join(opt(g, g) for g in groups)
    type_opts = opt("", "Any space type") + "".join(opt(t, t) for t in types)
    size_opts = "".join(opt(v, l) for v, l in SQFT_BANDS)
    data = json.dumps(vac_meta).replace("</", "<\\/")
    css = f"""
<style>
  #gm-panel {{ position:fixed; top:14px; left:50%; transform:translateX(-50%); z-index:1001; width:min(720px, calc(100vw - 120px));
    background:white; border-radius:12px; box-shadow:0 8px 32px rgba(0,32,92,0.18); font-family:'Inter','Quasimoda',sans-serif; padding:10px 12px; }}
  #gm-search-wrap {{ position:relative; }}
  #gm-search {{ width:100%; box-sizing:border-box; border:1px solid #E5E1F0; border-radius:8px; padding:9px 12px 9px 34px; font-size:13px; font-family:inherit; outline:none; }}
  #gm-search:focus {{ border-color:{PURPLE}; }}
  #gm-search-wrap .fa-search {{ position:absolute; left:12px; top:50%; transform:translateY(-50%); color:#AAA; font-size:13px; }}
  #gm-results {{ position:absolute; top:calc(100% + 4px); left:0; right:0; background:white; border-radius:8px; box-shadow:0 8px 24px rgba(0,32,92,0.18);
    max-height:320px; overflow-y:auto; display:none; z-index:1002; }}
  .gm-result {{ padding:8px 12px; cursor:pointer; border-bottom:1px solid #F4F3FA; }}
  .gm-result:hover, .gm-result.gm-active {{ background:#F8F6FF; }}
  .gm-result .gm-addr {{ font-size:13px; font-weight:600; color:{NAVY}; }}
  .gm-result .gm-sub {{ font-size:11px; color:#888; margin-top:2px; }}
  #gm-filters {{ display:flex; gap:8px; margin-top:8px; flex-wrap:wrap; align-items:center; }}
  #gm-filters select {{ border:1px solid #E5E1F0; border-radius:14px; padding:5px 10px; font-size:12px; font-family:inherit; color:#444; background:white; cursor:pointer; }}
  #gm-filters select.gm-on {{ border-color:{NAVY}; background:{NAVY}; color:white; }}
  #gm-filters label {{ font-size:12px; color:#555; display:flex; align-items:center; gap:4px; cursor:pointer; }}
  #gm-count {{ font-size:11px; color:#888; margin-left:auto; }}
  #gm-reset {{ font-size:11px; color:{PURPLE}; background:none; border:none; cursor:pointer; font-weight:700; font-family:inherit; }}
  @media (max-width: 700px) {{ #gm-panel {{ width:calc(100vw - 24px); top:8px; }} }}
</style>"""
    body = f"""
<div id="gm-panel">
  <div id="gm-search-wrap">
    <i class="fas fa-search"></i>
    <input id="gm-search" type="text" autocomplete="off"
           placeholder="Search vacancies by address, leasing firm, broker or former tenant…">
    <div id="gm-results"></div>
  </div>
  <div id="gm-filters">
    <select id="gm-fit">{group_opts}</select>
    <label title="Only match the Primary Opportunity"><input type="checkbox" id="gm-primary"> Primary only</label>
    <select id="gm-type">{type_opts}</select>
    <select id="gm-size">{size_opts}</select>
    <span id="gm-count"></span>
    <button id="gm-reset" type="button">Reset</button>
  </div>
</div>"""
    js = """
<script>
(function() {
  var VAC = __DATA__;
  var MAPVAR = "__MAP__";
  function norm(s) { return (s || "").toLowerCase(); }
  function el(id) { return document.getElementById(id); }

  function passesFilters(v) {
    var fit = el("gm-fit").value, prim = el("gm-primary").checked;
    var type = el("gm-type").value, size = el("gm-size").value;
    if (fit && !(v.primary === fit || (!prim && v.secondary === fit))) return false;
    if (type && v.types.indexOf(type) === -1) return false;
    if (size) {
      if (v.sqft === null) return false;
      var p = size.split("-"), lo = p[0] ? +p[0] : 0, hi = p[1] ? +p[1] : Infinity;
      if (v.sqft < lo || v.sqft >= hi) return false;
    }
    return true;
  }

  function applyFilters() {
    var map = window[MAPVAR], shown = 0;
    VAC.forEach(function(v) {
      var mk = window[v.m]; if (!mk) return;
      v.visible = passesFilters(v);
      if (v.visible) { shown++; if (!map.hasLayer(mk)) mk.addTo(map); }
      else if (map.hasLayer(mk)) { mk.closePopup(); map.removeLayer(mk); }
    });
    el("gm-count").textContent = "Showing " + shown + " of " + VAC.length + " vacancies";
    ["gm-fit", "gm-type", "gm-size"].forEach(function(id) { el(id).classList.toggle("gm-on", !!el(id).value); });
    renderResults();
  }

  function haystack(v) {
    return norm([v.address, v.leasing, v.contact, v.former, v.notes, v.types.join(" "), v.primary].join(" | "));
  }

  var active = -1, current = [];
  function renderResults() {
    var q = norm(el("gm-search").value).trim(), box = el("gm-results");
    if (!q) { box.style.display = "none"; current = []; return; }
    var terms = q.split(/\\s+/);
    current = VAC.filter(function(v) {
      if (!v.visible) return false;
      var h = haystack(v);
      return terms.every(function(t) { return h.indexOf(t) !== -1; });
    }).slice(0, 30);
    active = current.length ? 0 : -1;
    if (!current.length) {
      box.innerHTML = '<div class="gm-result"><div class="gm-sub">No vacancies match' +
                      (el("gm-fit").value || el("gm-type").value || el("gm-size").value ? ' with the current filters' : '') + '</div></div>';
    } else {
      box.innerHTML = current.map(function(v, i) {
        var sub = [v.sqft ? v.sqft.toLocaleString() + " sf" : "", v.types.join(", "), "Fit: " + v.primary, v.leasing]
                  .filter(Boolean).join(" · ");
        return '<div class="gm-result' + (i === active ? ' gm-active' : '') + '" data-i="' + i + '">' +
               '<div class="gm-addr">' + esc(v.address) + '</div><div class="gm-sub">' + esc(sub) + '</div></div>';
      }).join("");
    }
    box.style.display = "block";
  }
  function esc(s) { var d = document.createElement("div"); d.textContent = s; return d.innerHTML; }

  function go(v) {
    var map = window[MAPVAR], mk = window[v.m]; if (!mk) return;
    el("gm-results").style.display = "none";
    el("gm-search").value = v.address;
    map.setView([v.lat, v.lng], 18);
    setTimeout(function() { mk.openPopup(); }, 350);
  }

  document.addEventListener("DOMContentLoaded", function() {
    var box = el("gm-results"), input = el("gm-search");
    // keep map from zooming/panning when using the panel
    if (window.L) { L.DomEvent.disableClickPropagation(el("gm-panel")); L.DomEvent.disableScrollPropagation(el("gm-panel")); }
    input.addEventListener("input", renderResults);
    input.addEventListener("focus", renderResults);
    input.addEventListener("keydown", function(e) {
      if (!current.length) return;
      if (e.key === "ArrowDown") { active = Math.min(active + 1, current.length - 1); e.preventDefault(); }
      else if (e.key === "ArrowUp") { active = Math.max(active - 1, 0); e.preventDefault(); }
      else if (e.key === "Enter") { if (active >= 0) go(current[active]); return; }
      else if (e.key === "Escape") { box.style.display = "none"; return; }
      else return;
      box.querySelectorAll(".gm-result").forEach(function(n, i) { n.classList.toggle("gm-active", i === active); });
    });
    box.addEventListener("click", function(e) {
      var n = e.target.closest(".gm-result"); if (n && n.dataset.i !== undefined) go(current[+n.dataset.i]);
    });
    document.addEventListener("click", function(e) { if (!el("gm-search-wrap").contains(e.target)) box.style.display = "none"; });
    ["gm-fit", "gm-primary", "gm-type", "gm-size"].forEach(function(id) { el(id).addEventListener("change", applyFilters); });
    el("gm-reset").addEventListener("click", function() {
      el("gm-fit").value = ""; el("gm-type").value = ""; el("gm-size").value = "";
      el("gm-primary").checked = false; input.value = ""; applyFilters();
    });
    applyFilters();
  });
})();
</script>""".replace("__DATA__", data).replace("__MAP__", map_var)
    return css + body + js


def build_map(biz, vac, analysis):
    import folium

    m = folium.Map(location=[37.7920, -122.4000], zoom_start=16, tiles=None, max_zoom=20)
    # OpenStreetMap tiles: no API key, sharp down to zoom 19.
    # The CSS in HEAD_HTML greys out the tile layer only, so markers keep their colours.
    folium.TileLayer(
        tiles="https://tile.openstreetmap.org/{z}/{x}/{y}.png",
        attr='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
        name="Base", overlay=False, control=False,
        max_zoom=20, max_native_zoom=19,
    ).add_to(m)
    m.get_root().header.add_child(folium.Element(HEAD_HTML))
    m.get_root().html.add_child(folium.Element(circle_js()))

    def fa_icon(fa_class, bg, size=20):
        return folium.DivIcon(
            html=f"""<div style="background:{bg};width:{size}px;height:{size}px;border-radius:50%;
                border:2px solid rgba(255,255,255,0.9);box-shadow:0 2px 6px rgba(0,32,92,0.25);
                display:flex;align-items:center;justify-content:center">
              <i class="fas {fa_class}" style="color:white;font-size:{int(size * 0.52)}px"></i></div>""",
            icon_size=(size, size), icon_anchor=(size // 2, size // 2), popup_anchor=(0, -(size // 2)))

    for _, row in biz.iterrows():
        style = get_style(row)
        folium.Marker(
            location=[row["lat"], row["lng"]],
            popup=folium.Popup(business_popup(row), max_width=280),
            tooltip=f'<b style="color:{NAVY}">{esc(row.get("Name"), "?")}</b> &nbsp;'
                    f'<span style="color:#888;font-size:11px">{esc(row.get("Business Type"))}</span>',
            icon=fa_icon(style["icon"], style["color"]),
        ).add_to(m)

    # distances: every vacancy x every ACTIVE business, computed once
    dist = haversine_matrix(vac["lat"], vac["lng"], analysis["lat"], analysis["lng"]) \
        if len(analysis) else np.zeros((len(vac), 0))

    vac_icon_html = f"""
      <div style="width:30px;height:30px;position:relative;display:flex;align-items:center;justify-content:center">
        <div style="width:24px;height:24px;background:linear-gradient(135deg,{VAC_RED},{CORAL});
             border-radius:50% 50% 50% 0;transform:rotate(-45deg);border:2.5px solid white;
             box-shadow:0 3px 10px rgba(229,57,53,0.45)"></div>
        <div style="position:absolute;width:18px;height:18px;display:flex;align-items:center;justify-content:center;transform:translate(-2px,-2px)">
          <i class="fas fa-building" style="color:white;font-size:8px"></i>
        </div>
      </div>"""

    vac_meta = []
    for i, (_, row) in enumerate(vac.iterrows()):
        nearby = {k: analysis[dist[i] <= mi] for k, mi in RADII_MI.items()}
        ranked = score_groups(nearby)
        gap_tables = {k: build_gap_table(nearby[k], f"Within {mi:.2f} mi") for k, mi in RADII_MI.items()}
        popup = vacancy_popup(row, build_opportunity_card(ranked[0], ranked[1]), gap_tables)
        marker = folium.Marker(
            location=[row["lat"], row["lng"]],
            popup=folium.Popup(popup, max_width=380),
            tooltip=f'<span style="color:{VAC_RED};font-weight:700">⬟ VACANT</span> &nbsp;'
                    f'<span style="color:#333">{esc(row.get("Address"), esc(row.get("_addr")))}</span> '
                    f'<span style="color:#888;font-size:11px">- click for tenant fit</span>',
            icon=folium.DivIcon(html=vac_icon_html, icon_size=(30, 30), icon_anchor=(12, 24), popup_anchor=(0, -26)),
            z_index_offset=1000,
        ).add_to(m)
        vac_meta.append(vacancy_meta(row, marker.get_name(), ranked))

    m.get_root().html.add_child(folium.Element(wiring_js(m.get_name())))
    m.get_root().html.add_child(folium.Element(search_panel_html(vac_meta, m.get_name())))
    updated = datetime.now(ZoneInfo("America/Los_Angeles")).strftime("%b %d, %Y %I:%M %p PT")
    m.get_root().html.add_child(folium.Element(legend_html(updated, len(biz), len(vac))))
    m.get_root().header.add_child(folium.Element("<title>DSFP Ground Floor Gap Map</title>"))
    m.save(str(OUTPUT_HTML))


# ----------------------------------------------------------------------------
# Main
# ----------------------------------------------------------------------------
def fingerprint(*parts):
    h = hashlib.sha256()
    for p in parts:
        h.update(p if isinstance(p, bytes) else str(p).encode())
    return h.hexdigest()


def write_summary(header):
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a") as f:
            f.write(f"### {header}\n\n" + ("\n".join(f"- {q}" for q in QA) or "- No issues") + "\n")


def main():
    force = "--force" in sys.argv
    offline = "--offline" in sys.argv
    print("Reading sheets...")
    cb = f"&_cb={int(time.time())}"
    biz_raw = pd.read_csv(BIZ_SHEET_URL + cb)
    vac_raw = pd.read_csv(VAC_SHEET_URL + cb)
    biz_raw.columns = biz_raw.columns.str.strip()
    vac_raw.columns = vac_raw.columns.str.strip()
    print(f"  {len(biz_raw)} business rows, {len(vac_raw)} vacancy rows")

    fp = fingerprint(biz_raw.to_csv(index=False), vac_raw.to_csv(index=False),
                     OVERRIDES_CSV.read_bytes() if OVERRIDES_CSV.exists() else b"",
                     Path(__file__).read_bytes())
    if not force and OUTPUT_HTML.exists() and FINGERPRINT_JSON.exists():
        if json.loads(FINGERPRINT_JSON.read_text()).get("fingerprint") == fp:
            print("Sheets unchanged since last build - nothing to do.")
            write_summary("No changes since last build")
            return

    print("Resolving coordinates...")
    biz, vac, allrows = resolve_coordinates(biz_raw, vac_raw, offline=offline)
    print("Preparing analysis...")
    analysis = prepare_analysis_set(biz)
    print("Building map...")
    build_map(biz, vac, analysis)
    FINGERPRINT_JSON.write_text(json.dumps({"fingerprint": fp, "built": datetime.now(timezone.utc).isoformat()}, indent=2))
    print(f"Done: {len(biz)} businesses, {len(vac)} vacancies -> {OUTPUT_HTML.name}")
    write_summary(f"Map rebuilt: {len(biz)} businesses, {len(vac)} vacancies")


if __name__ == "__main__":
    main()
