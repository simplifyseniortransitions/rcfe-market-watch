"""Members' "Compare markets" file (private; never written to site/).

For every city (official Census place, or "<mailing city> (unincorporated)"), county (where the home is
located, as on the members' map), ZIP code and CDSS mailing city, this file holds the number of active RCFEs
and their licensed capacity by size band, now and in the saved snapshots about 4, 13 and 52 weeks earlier, plus
the license-by-license reasons behind each change. The community site's Compare markets page reads it and
calculates nothing but ranks and sums.

It carries no facility names, addresses or coordinates: only area totals and counts of reasons.

    python -m pipeline.compare        build mapbuild/compare/v/<as-of>.json and mapbuild/compare/current.json

Active = Facility Status Licensed or On Probation (as the Top California RCFE Markets rankings). Size bands
follow the license's Facility Capacity; a blank or invalid capacity is in no band and is counted separately.
"""
import argparse
import json
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from pathlib import Path

from pipeline import cities, config, geocode
from pipeline.address import from_row
from pipeline.counties import county_name
from pipeline.normalize import clean_text
from pipeline.snapshot import list_snapshots
from pipeline.validate import read_csv

SCHEMA = "market-compare/1"
ACTIVE = ("LICENSED", "ON PROBATION")
BANDS = [(k, label, lo, hi) for k, label, lo, hi in cities.BANDS]
ALL = "all"   # every band together (capacity listed)
# Comparison points: (key, label, target days before the newest file). The closest saved file within TOLERANCE
# days of the target is used; otherwise the comparison is not available.
HORIZONS = [("4w", "about 4 weeks", 28), ("13w", "about 13 weeks", 91), ("52w", "about 52 weeks", 364)]
TOLERANCE = 7
AREA_TYPES = {"city": "City (official city limits)", "county": "County (where homes are located)",
              "zip": "ZIP code", "mail": "CDSS mailing city"}
NOTE = ("Counts show licensed supply only: active RCFE licenses (Licensed or On Probation) in the California "
        "Department of Social Services licensing file. They do not show occupancy, vacancies, demand, private-pay "
        "rates or market saturation.")
REASONS = {
    "in_new_license": "New license number in the CDSS file",
    "in_became_active": "Status changed to Licensed or On Probation (for example, from Pending)",
    "in_capacity": "Licensed capacity changed into this size group",
    "in_moved": "Location changed into this area",
    "out_missing": "License number no longer in the CDSS file",
    "out_left_active": "Status changed away from Licensed / On Probation (for example, to Closed)",
    "out_capacity": "Licensed capacity changed out of this size group",
    "out_moved": "Location changed out of this area",
}


def band_of(capacity):
    if capacity is None or capacity < 1:
        return None
    return next((k for k, _, lo, hi in BANDS if capacity >= lo and (hi is None or capacity <= hi)), None)


def _capacity(value):
    v = (value or "").strip()
    return int(v) if v.isdigit() else None


def locate(rows, cache, overrides, known=None):
    """Records with the members' map location rules. `known` maps (facility number, address key) to a location
    already worked out for the newest file, so an unchanged address is placed the same way every week."""
    known = known or {}
    out = []
    for r in rows:
        number = (r.get("Facility Number") or "").strip()
        if not number:
            continue
        a = from_row(r)
        rec = {"id": number, "status": clean_text(r.get("Facility Status")).upper(),
               "capacity": _capacity(r.get("Facility Capacity")), "county_cdss": clean_text(r.get("County Name")).upper(),
               "city": a.city, "zip": a.zip5, "address_key": a.key}
        hit = known.get((number, a.key))
        if hit:
            rec.update(hit)
            out.append(rec)
            continue
        lat = None
        county = block = ""
        if number in overrides:
            lat = float(overrides[number]["lat"])
        else:
            entry = cache.get(a.key) if a.key and a.zip5 else None
            if entry and entry.get("lat") and entry.get("lon"):
                lat = float(entry["lat"])
                county = county_name(entry.get("county_fips"))
                block = entry.get("block_geoid") or ""
        rec.update(lat=lat, county=county or rec["county_cdss"], block=block)
        out.append(rec)
    todo = [r for r in out if "market_city_id" not in r]
    cities.assign(todo)
    return out


def area_keys(r):
    keys = []
    if r.get("market_city_id"):
        keys.append(f"city:{r['market_city_id']}")
    if r.get("county"):
        keys.append(f"county:{r['county']}")
    if r.get("zip"):
        keys.append(f"zip:{r['zip']}")
    mail = cities.mailing_city(r["city"]) if r.get("city") else ""
    if mail:
        keys.append(f"mail:{r['county_cdss']}|{mail}")
    return keys


def qualifying(records):
    """(area key, band) -> set of license numbers, for active records with a listed capacity."""
    out = defaultdict(set)
    for r in records:
        if r["status"] not in ACTIVE:
            continue
        b = band_of(r["capacity"])
        if b is None:
            continue
        for k in area_keys(r):
            out[(k, b)].add(r["id"])
            out[(k, ALL)].add(r["id"])
    return out


def totals(records):
    """(area key, band) -> [homes, licensed capacity]; plus area key -> active homes with no listed capacity."""
    t = defaultdict(lambda: [0, 0])
    unlisted = Counter()
    for r in records:
        if r["status"] not in ACTIVE:
            continue
        b = band_of(r["capacity"])
        for k in area_keys(r):
            if b is None:
                unlisted[k] += 1
                continue
            for bb in (b, ALL):
                t[(k, bb)][0] += 1
                t[(k, bb)][1] += r["capacity"]
    return t, unlisted


def qualifying_for(r):
    """The (area, band) pairs one record counts in: none unless it is active with a listed capacity."""
    b = band_of(r["capacity"]) if r and r["status"] in ACTIVE else None
    if b is None:
        return set()
    return {(k, bb) for k in area_keys(r) for bb in (b, ALL)}


def _why(r, area, entering):
    """Why one license number entered (or left) one area and size group, given its record on the other side."""
    if r is None:
        return "in_new_license" if entering else "out_missing"
    if r["status"] not in ACTIVE:
        return "in_became_active" if entering else "out_left_active"
    if band_of(r["capacity"]) is None or area in area_keys(r):
        return "in_capacity" if entering else "out_capacity"
    return "in_moved" if entering else "out_moved"


def reasons(prev, cur):
    """(area key, band) -> Counter of reasons, comparing two located snapshots license by license."""
    p = {r["id"]: r for r in prev}
    c = {r["id"]: r for r in cur}
    out = defaultdict(Counter)
    for i in set(p) | set(c):
        before, after = qualifying_for(p.get(i)), qualifying_for(c.get(i))
        for area, band in after - before:
            out[(area, band)][_why(p.get(i), area, True)] += 1
        for area, band in before - after:
            out[(area, band)][_why(c.get(i), area, False)] += 1
    return out


def pick_points(dates):
    """The newest snapshot date and, for each horizon, the closest saved date within the tolerance (or None)."""
    newest = dates[-1]
    points = {}
    for key, _, days in HORIZONS:
        target = newest.toordinal() - days
        near = [d for d in dates[:-1] if abs(d.toordinal() - target) <= TOLERANCE]
        points[key] = min(near, key=lambda d: (abs(d.toordinal() - target), -d.toordinal())) if near else None
    return newest, points


def _name(area_key, records_by_key):
    kind, ident = area_key.split(":", 1)
    if kind == "county":
        return cities.title(ident) + " County"
    if kind == "zip":
        return f"ZIP {ident}"
    if kind == "mail":
        return cities.title(ident.split("|", 1)[1]) + " (mailing city)"
    r = records_by_key.get(area_key)
    return r["market_city"] if r else ident


def build(paths: config.Paths, processed_at=None):
    snaps = list_snapshots(paths.snapshots)
    if not snaps:
        raise ValueError("no snapshot found")
    dates = [d for d, _ in snaps]
    files = dict(snaps)
    newest, points = pick_points(dates)
    cache = geocode.load_cache(paths.geocache)
    overrides = {o["facility_number"].strip(): o for o in geocode.load_overrides(paths.geocache)
                 if o.get("facility_number") and o.get("lat") and o.get("lon")}

    cur = locate(read_csv(files[newest])[1], cache, overrides)
    known = {(r["id"], r["address_key"]): {k: r[k] for k in ("lat", "county", "block", "market_city_id",
                                                            "market_city", "market_city_kind")}
             for r in cur if r["address_key"]}
    located = {newest: cur}
    for d in {d for d in points.values() if d}:
        located[d] = locate(read_csv(files[d])[1], cache, overrides, known)

    cur_totals, unlisted = totals(cur)
    # Active homes the map couldn't place: they count in the city of their mailing address (the map's rule).
    not_placed = Counter()
    for r in cur:
        if r["status"] in ACTIVE and r.get("lat") is None and band_of(r["capacity"]) is not None:
            for k in area_keys(r):
                if k.startswith("city:") or k.startswith("county:"):
                    not_placed[k] += 1
    past = {k: totals(located[d])[0] if d else None for k, d in points.items()}
    why = {k: reasons(located[d], cur) if d else None for k, d in points.items()}

    # Area metadata: a city's county is where most of its active homes are located (as on the members' map).
    meta = {}
    county_votes = defaultdict(Counter)
    city_rec = {}
    for r in cur + [r for d in points.values() if d for r in located[d]]:
        if r["status"] not in ACTIVE:
            continue
        for k in area_keys(r):
            county_votes[k][r["county"]] += 1
            if k.startswith("city:") and k not in city_rec:
                city_rec[k] = r
    keys = set(k for k, _ in cur_totals) | {k for t in past.values() if t for k, _ in t} | set(unlisted)
    bands = [b for b, *_ in BANDS] + [ALL]
    areas = {}
    for k in sorted(keys):
        kind, ident = k.split(":", 1)
        votes = county_votes.get(k)
        county = (sorted(votes.items(), key=lambda kv: (-kv[1], kv[0]))[0][0] if votes else
                  (ident if kind == "county" else ident.split("|", 1)[0] if kind == "mail" else ""))
        entry = {"type": kind, "name": _name(k, city_rec), "county": county}
        if kind == "city" and k in city_rec:
            entry["kind"] = city_rec[k]["market_city_kind"]
        now = {}
        for b in bands:
            row = {"now": cur_totals.get((k, b), [0, 0])}
            for h, _, _ in HORIZONS:
                if past[h] is None:
                    continue
                row[h] = past[h].get((k, b), [0, 0])
                r = why[h].get((k, b))
                if r:
                    row[f"{h}_why"] = dict(sorted(r.items()))
            if any(v != [0, 0] for kk, v in row.items() if not kk.endswith("_why")) or \
                    any(kk.endswith("_why") for kk in row):
                now[b] = row
        if not now and not unlisted.get(k):
            continue
        entry["bands"] = now
        if unlisted.get(k):
            entry["capacity_not_listed"] = unlisted[k]
        if not_placed.get(k):
            entry["located_by_mailing_address"] = not_placed[k]
        areas[k] = entry

    placed = sum(1 for r in cur if r["status"] in ACTIVE and r.get("lat") is not None)
    active = sum(1 for r in cur if r["status"] in ACTIVE)
    return {
        "schema": SCHEMA,
        "as_of": newest.isoformat(),
        "processed_at": processed_at or datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "source": config.SOURCE,
        "note": NOTE,
        "active_statuses": list(ACTIVE),
        "bands": [{"id": b, "label": label} for b, label, *_ in BANDS] + [{"id": ALL, "label": "All sizes"}],
        "area_types": AREA_TYPES,
        "comparisons": [{"id": h, "label": label, "target_days": days,
                         "date": points[h].isoformat() if points[h] else None,
                         "days": (newest - points[h]).days if points[h] else None,
                         "unavailable_reason": None if points[h] else
                         f"No saved CDSS file within {TOLERANCE} days of {days} days earlier "
                         f"(saved files start {dates[0].isoformat()})."}
                        for h, label, days in HORIZONS],
        "reasons": REASONS,
        "coverage": {"active": active, "placed_on_map": placed, "not_placed": active - placed},
        "areas": areas,
    }


def write(data, out_dir: Path):
    """Write the weekly version and the pointer. Returns (key, path)."""
    key = f"compare/v/{data['as_of']}.json"
    version = out_dir / key
    version.parent.mkdir(parents=True, exist_ok=True)
    tmp = version.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
    tmp.replace(version)
    pointer = {"key": key, "as_of": data["as_of"], "processed_at": data["processed_at"]}
    (out_dir / "compare" / "current.json").write_text(json.dumps(pointer, indent=2) + "\n", encoding="utf-8")
    return key, version


def main(argv=None, paths=config.DEFAULT_PATHS):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.parse_args(argv)
    data = build(paths)
    key, path = write(data, paths.mapbuild)
    print(json.dumps({"compare_file": key, "areas": len(data["areas"]), "bytes": path.stat().st_size,
                      "comparisons": {c["id"]: c["date"] for c in data["comparisons"]}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
