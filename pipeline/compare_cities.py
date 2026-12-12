"""Compare Cities: public city totals for the Market Watch "Compare Cities" page (site/data/compare-cities.json).

    python -m pipeline.compare_cities          build site/data/compare-cities.json from the saved snapshots

Cities are keyed by CDSS county label + CDSS mailing city (spelling-corrected), so two places with the same
name in different counties never merge. CDSS cities are mailing-address cities, not city limits.

For each city, size band (1-6, 7-15, 16-49, 50+, all) and facility scope (regular RCFEs, or all including CCRCs):
  active      Licensed or On Probation homes now, and their licensed capacity
  pending     pending applications now (counted separately; not in active)
  active_30   active homes in the saved snapshot closest to 30 days earlier (within 7 days), else not available
  active_90   the same for 90 days; never estimated from license issue dates
  licensing   license records dated in the trailing 12 months (License First Date), split by address history:
              apparent new site / prior license at the same address / unclear

Address matching runs here, on the private snapshots, which hold street addresses. Only counts are written:
no address, facility name, number or other withheld field reaches the public file. A new license number is
never called an opening, a purchase or an ownership change.
"""
import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from pipeline import cities, config, geocode
from pipeline.address import from_row
from pipeline.normalize import clean_text
from pipeline.snapshot import list_snapshots
from pipeline.validate import parse_date, read_csv

SCHEMA = "compare-cities/1"
ACTIVE = ("LICENSED", "ON PROBATION")
REGULAR = ("RESIDENTIAL CARE ELDERLY", "")   # blank type = pending applications CDSS hasn't typed yet
BANDS = [("1_6", "1–6", 1, 6), ("7_15", "7–15", 7, 15), ("16_49", "16–49", 16, 49), ("50_plus", "50+", 50, None)]
SCOPES = {"regular": "Regular RCFEs (no CCRCs)", "all": "All RCFEs, including CCRCs"}
POINTS = [("30", 30), ("90", 90)]
TOLERANCE = 7
FOCUS_COUNTIES = ["SAN JOAQUIN", "CONTRA COSTA", "ALAMEDA", "SOLANO", "SACRAMENTO", "SANTA CLARA", "SAN MATEO",
                  "SAN FRANCISCO", "MARIN", "NAPA", "SONOMA", "SANTA CRUZ"]
DEFAULTS = [("SAN JOAQUIN", "MANTECA"), ("CONTRA COSTA", "CONCORD")]
LICENSE_CLASSES = ["new_site", "prior_address", "unclear"]
# The order of the numbers stored for each (scope, band) of a city.
FIELDS = ["active", "capacity", "pending", "active_30", "active_90", "licensed_12m", "new_site", "prior_address", "unclear"]
NOTE = ("License counts show licensed supply only. They do not measure occupancy, vacancies, demand, private-pay "
        "rates or market saturation.")


def _date(v):
    try:
        return parse_date(v)
    except ValueError:
        return None


def _cap(v):
    v = (v or "").strip()
    return int(v) if v.isdigit() else None


def band_of(cap):
    if cap is None or cap < 1:
        return None
    return next(k for k, _, lo, hi in BANDS if cap >= lo and (hi is None or cap <= hi))


def record(r):
    a = from_row(r)
    return {"n": (r.get("Facility Number") or "").strip(), "status": clean_text(r.get("Facility Status")).upper(),
            "type": clean_text(r.get("Facility Type")).upper(), "cap": _cap(r.get("Facility Capacity")),
            "county": clean_text(r.get("County Name")).upper(), "city": cities.mailing_city(a.city) if a.city else "",
            "key": a.key, "street": a.street, "zip": a.zip5,
            "lfd": _date(r.get("License First Date")), "closed": _date(r.get("Closed Date"))}


def scopes_of(r):
    return ["regular", "all"] if r["type"] in REGULAR else ["all"]


def loose_key(r):
    """House number + first street-name word + ZIP: catches the same address written another way."""
    m = re.match(r"(\d+)\s+(?:[NSEW]\s+)?(\w+)", r["street"] or "")
    return f"{m.group(1)}|{m.group(2)}|{r['zip']}" if m and r["zip"] else ""


def classify(r, by_key, by_loose):
    """Address history of one license dated in the window. Uses every license record in every saved snapshot."""
    if not r["key"] or not r["zip"]:
        return "unclear"
    prior = [o for o in by_key.get(r["key"], []) if o["n"] != r["n"] and
             (o["lfd"] is None or o["lfd"] < r["lfd"] or (o["closed"] and o["closed"] <= r["lfd"]))]
    if prior:
        return "prior_address"
    others = [o for o in by_key.get(r["key"], []) + by_loose.get(loose_key(r), []) if o["n"] != r["n"]]
    return "unclear" if others else "new_site"


def pick(dates, newest, days):
    target = newest.toordinal() - days
    near = [d for d in dates if d < newest and abs(d.toordinal() - target) <= TOLERANCE]
    return min(near, key=lambda d: (abs(d.toordinal() - target), -d.toordinal())) if near else None


def build(paths: config.Paths, generated_at=None):
    snaps = list_snapshots(paths.snapshots)
    if not snaps:
        raise ValueError("no snapshot found")
    files = dict(snaps)
    dates = [d for d, _ in snaps]
    newest = dates[-1]
    loaded = {d: [record(r) for r in read_csv(files[d])[1]] for d in dates}
    cur = [r for r in loaded[newest] if r["n"]]

    # Every license record seen in any saved snapshot (the newest version of each), for address history.
    known = {}
    for d in dates:
        for r in loaded[d]:
            if r["n"]:
                known[r["n"]] = r
    by_key, by_loose = defaultdict(list), defaultdict(list)
    for r in known.values():
        if r["key"]:
            by_key[r["key"]].append(r)
        lk = loose_key(r)
        if lk:
            by_loose[lk].append(r)

    window_end = newest
    window_start = (newest.replace(year=newest.year - 1) + timedelta(days=1))
    points = {k: pick(dates, newest, days) for k, days in POINTS}

    agg = defaultdict(lambda: [0] * len(FIELDS))
    def add(r, field, value=1):
        # A home with no usable mailing city is kept under "County|" (shown as "City unknown"), and one with no
        # usable capacity only under "all sizes", so city rows always add up to the county total.
        b = band_of(r["cap"])
        for s in scopes_of(r):
            for bb in ((b, "all") if b else ("all",)):
                agg[(r["county"], r["city"], s, bb)][FIELDS.index(field)] += value

    for r in cur:
        if r["status"] in ACTIVE:
            add(r, "active")
            add(r, "capacity", r["cap"] or 0)
        elif r["status"] == "PENDING":
            add(r, "pending")
    for k, d in points.items():
        if d:
            for r in loaded[d]:
                if r["n"] and r["status"] in ACTIVE:
                    add(r, f"active_{k}")
    # Licenses dated in the window, as the newest snapshot lists them (any current status).
    for r in cur:
        if r["lfd"] and window_start <= r["lfd"] <= window_end:
            add(r, "licensed_12m")
            add(r, classify(r, by_key, by_loose))

    out = {}
    for (county, city, scope, band), v in agg.items():
        key = f"{county}|{city}"
        c = out.setdefault(key, {"county": county, "city": cities.title(city) if city else "City unknown", "values": {}})
        if not city:
            c["unknown"] = True
        for k, _ in POINTS:
            if not points[k]:
                v[FIELDS.index(f"active_{k}")] = None
        c["values"][f"{scope}|{band}"] = v

    # Verified zero-count cities in the focus counties: incorporated cities (Census) with no CDSS mailing-city
    # entry and no active home located inside their limits (from the private geocode cache; counts only).
    cache = geocode.load_cache(paths.geocache)
    located = Counter()
    unlocated = Counter()   # active homes per county with no saved location (e.g. new this week)
    for r in cur:
        if r["status"] not in ACTIVE:
            continue
        if r["key"] in cache and cache[r["key"]].get("block_geoid"):
            located[cities.place_of_block(cache[r["key"]]["block_geoid"])] += 1
        else:
            unlocated[r["county"]] += 1
    zeros = []
    for fp, (name, kind) in sorted(cities.places().items(), key=lambda kv: kv[1][0]):
        if kind != "city":
            continue
        counties = place_counties(fp)
        for county in counties & set(FOCUS_COUNTIES):
            # Only "verified" when every active home in the county has a location; otherwise skip that county.
            if unlocated[county] == 0 and f"{county}|{name.upper()}" not in out and located[fp] == 0:
                zeros.append({"county": county, "city": name, "note": "No active RCFE of any size lists this city, and none "
                              "is located within its limits."})

    oldest_closed = min((r["closed"] for r in known.values() if r["closed"]), default=None)
    return {
        "schema": SCHEMA, "as_of": newest.isoformat(), "snapshot_id": newest.isoformat(),
        "generated_at": generated_at or datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "source": config.SOURCE, "note": NOTE, "fields": FIELDS,
        "bands": [{"id": b, "label": label} for b, label, *_ in BANDS] + [{"id": "all", "label": "All sizes"}],
        "scopes": SCOPES, "defaults": [f"{c}|{t}" for c, t in DEFAULTS], "focus_counties": FOCUS_COUNTIES,
        "comparisons": [{"id": k, "target_days": days, "date": points[k].isoformat() if points[k] else None,
                         "days": (newest - points[k]).days if points[k] else None,
                         "reason": None if points[k] else
                         f"Not available: no saved CDSS file within {TOLERANCE} days of {days} days earlier "
                         f"(saved weekly files start {dates[0].isoformat()})."} for k, days in POINTS],
        "licensing_window": {"start": window_start.isoformat(), "end": window_end.isoformat()},
        "coverage": {"snapshots": [d.isoformat() for d in dates], "license_records_checked": len(known),
                     "oldest_closed_date_in_files": oldest_closed.isoformat() if oldest_closed else None},
        "cities": dict(sorted(out.items())),
        "zero_cities": zeros,
        # Counties where zero-count cities can't be confirmed, with how many active homes have no saved location.
        "zero_cities_skipped": {c: unlocated[c] for c in FOCUS_COUNTIES if unlocated[c]},
    }


def place_counties(fp):
    """Counties a Census place lies in, from pipeline/data/ca_places.csv."""
    import csv
    with open(cities.DATA / "ca_places.csv", newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r["placefp"] == fp:
                return {c.strip().upper().removesuffix(" COUNTY") for c in re.split(r"[;,|]", r.get("counties", "")) if c.strip()}
    return set()


def write(data, data_dir: Path):
    path = data_dir / "compare-cities.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, separators=(",", ":"), ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)
    return path


def main(argv=None, paths=config.DEFAULT_PATHS):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=paths.data)
    args = ap.parse_args(argv)
    data = build(paths)
    path = write(data, args.out)
    print(json.dumps({"file": str(path), "cities": len(data["cities"]), "zero_cities": len(data["zero_cities"]),
                      "bytes": path.stat().st_size}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
