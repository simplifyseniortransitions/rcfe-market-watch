"""Members' Compare markets file (pipeline/compare.py)."""
import json
from datetime import date
from pathlib import Path

from pipeline import compare
from tests.conftest import make_row, write_csv

ROOT = Path(__file__).resolve().parent.parent


def snap(paths, day, rows):
    paths.snapshots.mkdir(parents=True, exist_ok=True)
    write_csv(paths.snapshots / f"{day}.csv", rows)


def homes(n=10, changes=None):
    rows, changes = [], changes or {}
    for i in range(n):
        if changes.get(i) is None and i in changes:
            continue
        base = {"Facility City": "MANTECA" if i % 2 else "CONCORD", "County Name": "SAN JOAQUIN" if i % 2 else "CONTRA COSTA",
                "Facility Zip": "95336" if i % 2 else "94520", "Facility Capacity": "6", "Facility Address": f"{100 + i} ELM ST"}
        base.update(changes.get(i) or {})
        rows.append(make_row(i, **base))
    return rows


def area(d, key):
    return d["areas"][key]


def test_counts_bands_and_license_level_reasons(paths):
    snap(paths, "2026-11-08", homes(12, {8: {"Facility Status": "PENDING"}, 9: {"Facility Capacity": "12"},
                                          10: {"Facility City": "STOCKTON"}}))
    snap(paths, "2026-12-06", homes(12, {0: None, 2: {"Facility Status": "CLOSED"}, 4: {"Facility Capacity": "8"},
                                          10: {"Facility City": "MANTECA"}}))
    d = compare.build(paths)
    c = area(d, "mail:CONTRA COSTA|CONCORD")["bands"]["1_6"]
    # Even numbers are Concord homes, odd ones Manteca.
    assert c["4w_why"]["out_missing"] == 1 and c["4w_why"]["out_left_active"] == 1 and c["4w_why"]["out_capacity"] == 1
    assert c["4w_why"]["in_became_active"] == 1
    m = area(d, "mail:SAN JOAQUIN|MANTECA")["bands"]["1_6"]
    assert m["4w_why"].get("in_capacity") == 1                     # 9: 12 beds -> 6 beds
    assert area(d, "mail:CONTRA COSTA|CONCORD")["bands"]["7_15"]["now"] == [1, 8]
    # Every change is explained: now - before = ins - outs.
    for a in d["areas"].values():
        for row in a["bands"].values():
            if "4w" in row:
                why = row.get("4w_why", {})
                ins = sum(v for k, v in why.items() if k.startswith("in_"))
                outs = sum(v for k, v in why.items() if k.startswith("out_"))
                assert row["now"][0] - row["4w"][0] == ins - outs


def test_comparison_points_and_unavailable_horizons():
    dates = [date(2026, 10, 11), date(2026, 11, 8), date(2026, 11, 29), date(2026, 12, 6)]
    newest, pts = compare.pick_points(dates)
    assert newest == date(2026, 12, 6) and pts["4w"] == date(2026, 11, 8) and pts["13w"] is None and pts["52w"] is None
    dates = [date(2026, 9, 6), date(2026, 12, 6)]
    assert compare.pick_points(dates)[1]["13w"] == date(2026, 9, 6)


def test_unavailable_comparisons_say_why(paths):
    snap(paths, "2026-11-29", homes(4))
    snap(paths, "2026-12-06", homes(4))
    d = compare.build(paths)
    by = {c["id"]: c for c in d["comparisons"]}
    assert by["4w"]["date"] is None and "2026-11-29" in by["4w"]["unavailable_reason"]
    assert all("4w" not in row for a in d["areas"].values() for row in a["bands"].values())


def test_no_names_addresses_or_private_fields(paths):
    snap(paths, "2026-12-06", homes(6))
    d = compare.build(paths)
    text = json.dumps(d)
    for secret in ("TEST HOME", "ELM ST", "ADMIN PERSON", "555-0100", "TEST LICENSEE", '"lat"', '"lon"', '"street"', '"name": "TEST'):
        assert secret not in text, secret
    assert d["schema"] == compare.SCHEMA and "not show occupancy" in d["note"]


def test_inactive_and_unlisted_capacity_are_kept_apart(paths):
    snap(paths, "2026-12-06", homes(6, {1: {"Facility Capacity": ""}, 3: {"Facility Status": "PENDING"}}))
    d = compare.build(paths)
    m = area(d, "mail:SAN JOAQUIN|MANTECA")
    assert m["bands"]["all"]["now"] == [1, 6] and m["capacity_not_listed"] == 1


def test_write_makes_a_dated_file_and_a_pointer(paths):
    snap(paths, "2026-12-06", homes(4))
    d = compare.build(paths, processed_at="2026-12-08T00:00:00+00:00")
    key, path = compare.write(d, paths.mapbuild)
    assert key == "compare/v/2026-12-06.json" and path.exists()
    assert json.loads((paths.mapbuild / "compare" / "current.json").read_text())["key"] == key


def test_weekly_step_is_isolated():
    wf = (ROOT / ".github" / "workflows" / "weekly.yml").read_text()
    step = wf[wf.index("- name: Members' compare file"):]
    step = step[:step.index("\n      - name:", 1)]
    assert "continue-on-error: true" in step and "steps.map.outcome == 'success'" in step
    assert "pipeline.compare" in step and "compare/current.json" in step and "site/" not in step
    order = [wf.index(f"- name: {n}") for n in ("Members' map file", "Public map preview", "Members' compare file",
                                                 "Weekly Movers draft")]
    assert order == sorted(order)
