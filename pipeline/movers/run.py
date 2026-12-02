"""Weekly job entry point for California RCFE Weekly Movers.

    python -m pipeline.movers.run draft [--store DIR] [--as-of YYYY-MM-DD]
    python -m pipeline.movers.run publish-if-clean [--store DIR] [--public DIR]
    python -m pipeline.movers.run notice [--store DIR]     the one line for the weekly notice

`draft` only ever creates a Draft or Held report. `publish-if-clean` runs only while the repository variable
MOVERS_AUTO_PUBLISH is "on" (Dale's standing approval, 2026-12-01): it publishes this week's report by itself
only when it is a clean Draft (no report-level problem), with every held record left out. Anything else waits
for review, and on any failure last week's published report stays as it is.

Both run after Market Watch, the members' map and the map preview are published. `draft` writes only inside the
store folder (the private data repository); `publish-if-clean` also writes the Weekly Movers public files
(site/data/weekly-movers/) through the same checked publication as the review screen. Any error is caught and
recorded: neither ever changes the rest of site/, the map files or Market Watch.
"""
import argparse
import json
import sys
import traceback
from datetime import date
from pathlib import Path

from pipeline import config as pipeline_config
from pipeline.movers import config as C
from pipeline.movers import publish as P
from pipeline.movers.report import build
from pipeline.movers.store import Store

LINES = {
    "draft": "Weekly Movers: draft created",
    "held": "Weekly Movers: held for review",
    "exists": "Weekly Movers: draft created",
    "failed": "Weekly Movers: did not generate",
    "published": "Weekly Movers: published automatically (clean week; records held for review were left out)",
    "publish_failed": ("Weekly Movers: draft created, but automatic publishing failed. Last week's report is "
                       "still showing; it can be published from the review screen."),
}


def make_draft(store: Store, paths=pipeline_config.DEFAULT_PATHS, as_of=None, now=None):
    """Create this week's draft. Returns the run record; never raises."""
    try:
        qa = json.loads(paths.qa_report.read_text(encoding="utf-8")) if paths.qa_report.exists() else {}
        report = build(paths.snapshots, qa, as_of=as_of, now=now)
        existing = store.reports_for(report["current"]["source_date"])
        if existing:
            # A retry, or a week already drafted: never replace a report.
            return store.record_run("exists", f"A report already exists for {report['current']['source_date']}.",
                                    now, existing[0]["report_id"])
        store.create_draft(report, now=now)
        detail = "; ".join(report["held_reasons"]) or "Ready for review."
        return store.record_run(report["state"], detail, now, report["report_id"])
    except Exception as e:  # noqa: BLE001 — isolation: report it, never break the weekly job
        detail = f"{type(e).__name__}: {e}"
        print(traceback.format_exc(), file=sys.stderr)
        try:
            return store.record_run("failed", detail, now)
        except Exception:  # noqa: BLE001
            return {"outcome": "failed", "detail": detail}


def publish_if_clean(store: Store, public_dir=P.DEFAULT_PUBLIC_DIR, now=None):
    """Publish this week's draft without a person, under Dale's standing approval, only if it is clean.
    Returns the run record; never raises. A held week, a retry or a failed draft is left alone."""
    try:
        last_path = store.root / "last-run.json"
        last = json.loads(last_path.read_text(encoding="utf-8")) if last_path.exists() else {}
        rid = last.get("report_id")
        if last.get("outcome") != C.DRAFT or not rid:
            return {"outcome": "skipped", "detail": f"Not a new clean draft ({last.get('outcome') or 'no run'})."}
        if P.is_sample(store):
            return {"outcome": "skipped", "detail": "Sample store."}
        report = store.load(rid)
        if report["state"] != C.DRAFT or report.get("held_reasons"):
            return {"outcome": "skipped", "detail": "Held for review."}
        for f in report["findings"]:
            if f.get("held"):
                store.set_decision(rid, f["id"], "exclude", C.AUTO_ACTOR, now)
        store.approve(rid, C.AUTO_ACTOR, False, "Published automatically: clean week, held records left out.",
                      now, standing_approval=C.STANDING_APPROVAL)
        P.publish(store, rid, public_dir, C.AUTO_ACTOR, now)
        held = sum(1 for f in report["findings"] if f.get("held"))
        return store.record_run("published", f"Published automatically; {held} held record(s) left out.", now, rid)
    except Exception as e:  # noqa: BLE001 — isolation: report it; the previous published report stays
        detail = f"{type(e).__name__}: {e}"
        print(traceback.format_exc(), file=sys.stderr)
        try:
            return store.record_run("publish_failed", detail, now, locals().get("rid"))
        except Exception:  # noqa: BLE001
            return {"outcome": "publish_failed", "detail": detail}


def notice_line(store: Store, step_outcome=""):
    """The line for the weekly notice. Technical details stay in the private run record."""
    if step_outcome == "failure":
        return LINES["failed"]
    path = store.root / "last-run.json"
    if not path.exists():
        return LINES["failed"] if step_outcome == "success" else ""
    return LINES.get(json.loads(path.read_text(encoding="utf-8")).get("outcome"), LINES["failed"])


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["draft", "publish-if-clean", "notice"])
    ap.add_argument("--store", type=Path, default=C.DEFAULT_STORE)
    ap.add_argument("--public", type=Path, default=P.DEFAULT_PUBLIC_DIR)
    ap.add_argument("--as-of", type=date.fromisoformat)
    args = ap.parse_args(argv)
    store = Store(args.store)
    if args.command == "draft":
        run = make_draft(store, as_of=args.as_of)
        print(f"{LINES.get(run['outcome'], LINES['failed'])} ({run.get('report_id') or 'no report'}): {run['detail']}")
        return 0 if run["outcome"] != "failed" else 1
    if args.command == "publish-if-clean":
        run = publish_if_clean(store, args.public)
        print(f"Weekly Movers automatic publishing: {run['outcome']} ({run.get('report_id') or '-'}): {run['detail']}")
        return 0 if run["outcome"] != "publish_failed" else 1
    print(notice_line(store))
    return 0


if __name__ == "__main__":
    sys.exit(main())
