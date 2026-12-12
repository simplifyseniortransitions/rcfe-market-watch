"""Compare Cities (pipeline/compare_cities.py): public city totals, built from private snapshots."""
import json
from pathlib import Path

from pipeline import compare_cities as cc
from tests.conftest import make_row, write_csv

ROOT = Path(__file__).resolve().parent.parent


def snap(paths, day, rows):
    paths.snapshots.mkdir(parents=True, exist_ok=True)
    write_csv(paths.snapshots / f"{day}.csv", rows)


def home(i, **kw):
    base = {"Facility City": "MANTECA", "County Name": "SAN JOAQUIN", "Facility Zip": "95336", "Facility Capacity": "6",
            "Facility Address": f"{100 + i} OAK STREET", "License First Date": "3/4/2015"}
    base.update(kw)
    return make_row(i, **base)


def vals(d, key, scope="regular", size="1_6"):
    return dict(zip(d["fields"], d["cities"][key]["values"][f"{scope}|{size}"]))


def test_city_keys_keep_same_named_cities_apart_and_pending_separate(paths):
    rows = [home(1), home(2), home(3, **{"County Name": "LOS ANGELES"}), home(4, **{"Facility Status": "PENDING"}),
            home(5, **{"Facility Capacity": "12"}), home(6, **{"Facility Type": "RCFE-CONTINUING CARE RETIREMENT COMMUNITY"})]
    snap(paths, "2026-12-06", rows)
    d = cc.build(paths)
    m = vals(d, "SAN JOAQUIN|MANTECA")
    assert (m["active"], m["capacity"], m["pending"]) == (2, 12, 1)
    assert vals(d, "LOS ANGELES|MANTECA")["active"] == 1            # same name, other county: never merged
    assert vals(d, "SAN JOAQUIN|MANTECA", size="7_15")["active"] == 1
    assert vals(d, "SAN JOAQUIN|MANTECA", scope="all")["active"] == 3   # the CCRC only in "all"


def test_net_change_only_with_a_comparable_snapshot(paths):
    snap(paths, "2026-11-08", [home(1)])
    snap(paths, "2026-12-06", [home(1), home(2)])
    d = cc.build(paths)
    by = {c["id"]: c for c in d["comparisons"]}
    assert by["30"]["date"] == "2026-11-08" and by["30"]["days"] == 28
    assert by["90"]["date"] is None and "Not available" in by["90"]["reason"]
    m = vals(d, "SAN JOAQUIN|MANTECA")
    assert m["active_30"] == 1 and m["active_90"] is None


def test_no_baseline_means_not_available_even_with_old_license_dates(paths):
    snap(paths, "2026-12-06", [home(1, **{"License First Date": "1/2/2001"})])
    d = cc.build(paths)
    m = vals(d, "SAN JOAQUIN|MANTECA")
    assert m["active_30"] is None and m["active_90"] is None


def test_trailing_12_month_licensing_by_address_history(paths):
    rows = [
        home(1, **{"License First Date": "2/1/2026"}),                                              # new site
        home(2, **{"License First Date": "3/1/2026", "Facility Address": "500 PINE AVENUE"}),       # prior license there
        home(3, **{"License First Date": "4/1/2016", "Facility Address": "500 PINE AVE", "Facility Status": "CLOSED"}),
        home(4, **{"License First Date": "5/1/2026", "Facility Zip": ""}),                         # unclear: no ZIP
        home(5, **{"License First Date": "6/1/2026", "Facility Address": "700 ELM ROAD"}),          # unclear: similar address
        home(6, **{"License First Date": "1/1/2010", "Facility Address": "700 ELM ST"}),
        home(7, **{"License First Date": "12/6/2025"}),                                             # one day before the window
    ]
    snap(paths, "2026-12-06", rows)
    d = cc.build(paths)
    assert d["licensing_window"] == {"start": "2025-12-07", "end": "2026-12-06"}
    m = vals(d, "SAN JOAQUIN|MANTECA")
    assert (m["licensed_12m"], m["new_site"], m["prior_address"], m["unclear"]) == (4, 1, 1, 2)


def test_public_file_has_counts_only(paths):
    snap(paths, "2026-12-06", [home(1, **{"License First Date": "2/1/2026"})])
    d = cc.build(paths)
    text = json.dumps(d)
    for secret in ("OAK ST", "TEST HOME", "ADMIN PERSON", "555-0100", "TEST LICENSEE", "300000001", '"street"', '"zip"'):
        assert secret not in text, secret
    assert "do not measure occupancy" in d["note"]


def test_page_reads_only_the_aggregate_file_and_explains_coverage():
    js = (ROOT / "site" / "assets" / "compare.js").read_text()
    assert 'getJSON("compare-cities.json")' in js and "innerHTML" not in js
    for phrase in ("mailing city is not the same as city limits", "License issue dates are never used", "Pending applications are shown separately",
                   "is not confirmed as a new opening, a purchase or an ownership change", "Street addresses, administrator names and phone numbers are never published"):
        assert phrase in js, phrase


def test_weekly_job_builds_it_before_the_tests_and_softly():
    # Dale approved wiring it into the weekly job on 2026-12-11.
    y = (ROOT / ".github" / "workflows" / "weekly.yml").read_text()
    step = y[y.index("- name: Compare Cities data"):y.index("- name: Run the automated tests on the new data")]
    assert "python -m pipeline.compare_cities" in step and "continue-on-error: true" in step
    assert "private-data/geocache" in step


def test_zero_cities_only_when_every_active_home_in_the_county_has_a_location(paths):
    snap(paths, "2026-12-06", [home(1)])   # no saved location for this home
    d = cc.build(paths)
    assert d["zero_cities"] == [] or all(z["county"] != "SAN JOAQUIN" for z in d["zero_cities"])
    assert d["zero_cities_skipped"] == {"SAN JOAQUIN": 1}


def test_homes_without_a_usable_city_reconcile_in_a_city_unknown_row(paths):
    rows = [home(1), home(2, **{"Facility City": ""}), home(3, **{"Facility City": "", "Facility Status": "PENDING"}),
            home(4, **{"Facility Capacity": ""})]
    snap(paths, "2026-12-06", rows)
    d = cc.build(paths)
    u = d["cities"]["SAN JOAQUIN|"]
    assert u["unknown"] is True and u["city"] == "City unknown"
    assert vals(d, "SAN JOAQUIN|")["active"] == 1 and vals(d, "SAN JOAQUIN|")["pending"] == 1
    # No usable capacity: counted under all sizes only.
    assert vals(d, "SAN JOAQUIN|MANTECA")["active"] == 1 and vals(d, "SAN JOAQUIN|MANTECA", size="all")["active"] == 2
    total = sum(vals(d, k, size="all")["active"] for k, c in d["cities"].items() if c["county"] == "SAN JOAQUIN")
    assert total == 3   # every active home in the county, city or not


def test_county_rows_expand_with_sortable_city_tables_and_compare_buttons():
    js = (ROOT / "site" / "assets" / "compare.js").read_text()
    for phrase in ('"aria-expanded"', '"aria-sort"', "Compare", "City unknown", "County total", "verified zero"):
        assert phrase in js, phrase


def test_county_list_covers_bay_area_and_valley():
    from pipeline.compare_cities import FOCUS_COUNTIES
    assert FOCUS_COUNTIES[:3] == ["SAN JOAQUIN", "CONTRA COSTA", "ALAMEDA"]
    assert set(FOCUS_COUNTIES) == {"SAN JOAQUIN", "CONTRA COSTA", "ALAMEDA", "SOLANO", "SACRAMENTO", "SANTA CLARA",
                                   "SAN MATEO", "SAN FRANCISCO", "MARIN", "NAPA", "SONOMA", "SANTA CRUZ"}
