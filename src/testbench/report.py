"""Builds a requirement traceability report (HTML) from the SQLite result store.

  python -m testbench.report --db reports/results.db --out reports/traceability.html

For every requirement: which tests verify it, the verdict of the latest run and
the pass rate over the last runs. Requirements without any test are flagged.
Exit code 1 if a requirement failed or has no test case at all (usable as a CI gate).
Requirements whose tests were deselected in this run (e.g. -m smoke) are shown as NOT RUN.
"""

from __future__ import annotations

import argparse
import html
import sqlite3
import sys
from pathlib import Path

from .spec import load_requirements, load_specs

ROOT = Path(__file__).resolve().parents[2]

CSS = """
body{font-family:Segoe UI,Arial,sans-serif;margin:24px;color:#222}
h1{font-size:20px} table{border-collapse:collapse;width:100%;font-size:13px}
th,td{border:1px solid #ddd;padding:6px 8px;text-align:left;vertical-align:top}
td:first-child{white-space:nowrap} th{background:#f3f3f3} .passed{background:#e6f4ea} .failed{background:#fce8e6}
.uncovered{background:#fff4e5} .notrun{background:#f1f3f4;color:#666}
.meta{color:#555;font-size:13px;margin-bottom:12px}
"""


def build(db_path: Path, req_path: Path, spec_dir: Path, history: int = 10) -> tuple[str, bool]:
    reqs = load_requirements(req_path)
    specified = {r for spec in load_specs(spec_dir) for r in spec.requirements}
    con = sqlite3.connect(db_path)
    run = con.execute("SELECT id, started_utc, git_sha, bench FROM run ORDER BY id DESC LIMIT 1").fetchone()
    if run is None:
        raise SystemExit("no runs in database")
    run_id, started, sha, bench = run
    latest = con.execute(
        "SELECT test_id, requirements, outcome, message FROM result WHERE run_id=?", (run_id,)
    ).fetchall()
    recent_runs = [r[0] for r in con.execute("SELECT id FROM run ORDER BY id DESC LIMIT ?", (history,))]
    marks = ",".join("?" * len(recent_runs))
    rates = {
        t: (p, n)
        for t, p, n in con.execute(
            f"SELECT test_id, SUM(outcome='passed'), COUNT(*) FROM result WHERE run_id IN ({marks}) GROUP BY test_id",
            recent_runs,
        )
    }

    by_req: dict[str, list[tuple[str, str, str | None]]] = {r: [] for r in reqs}
    for test_id, req_csv, outcome, message in latest:
        for r in filter(None, req_csv.split(",")):
            by_req.setdefault(r, []).append((test_id, outcome, message))

    rows, gate_ok = [], True
    counts = {"passed": 0, "failed": 0, "not run": 0, "uncovered": 0}
    for req_id, info in reqs.items():
        tests = by_req.get(req_id, [])
        if req_id not in specified:
            status = "uncovered"  # no test case exists for it at all
        elif not tests:
            status = "not run"  # tests exist but were deselected in this run (e.g. -m smoke)
        elif any(o == "failed" for _, o, _ in tests):
            status = "failed"
        else:
            status = "passed"
        counts[status] += 1
        gate_ok &= status in ("passed", "not run")
        cells = "<br>".join(
            f"{html.escape(t)}: <b>{o}</b> ({rates.get(t, (0, 0))[0]}/{rates.get(t, (0, 0))[1]} recent runs)"
            + (f"<br><small>{html.escape(m[:200])}</small>" if m else "")
            for t, o, m in tests
        ) or "&mdash;"
        rows.append(
            f"<tr class='{status.replace(' ', '')}'><td>{req_id}</td><td><b>{html.escape(info['title'])}</b><br>"
            f"{html.escape(info['text'])}</td><td>{cells}</td><td>{status.upper()}</td></tr>"
        )

    page = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>ACC traceability</title>
<style>{CSS}</style></head><body>
<h1>ACC ECU &ndash; requirement traceability</h1>
<div class="meta">Run #{run_id} &middot; {started} UTC &middot; commit {sha[:10]}
&middot; bench {html.escape(bench)}<br>
Requirements: {len(reqs)} &middot; passed {counts['passed']} &middot; failed {counts['failed']}
&middot; not run {counts['not run']} &middot; not covered {counts['uncovered']}</div>
<table><tr><th>ID</th><th>Requirement</th><th>Tests (latest run, pass rate)</th><th>Verdict</th></tr>
{''.join(rows)}</table></body></html>"""
    return page, gate_ok


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--db", default=str(ROOT / "reports" / "results.db"))
    p.add_argument("--requirements", default=str(ROOT / "requirements" / "acc_requirements.yaml"))
    p.add_argument("--specs", default=str(ROOT / "tests" / "specs"))
    p.add_argument("--out", default=str(ROOT / "reports" / "traceability.html"))
    p.add_argument("--no-gate", action="store_true", help="always exit 0")
    args = p.parse_args()
    page, ok = build(Path(args.db), Path(args.requirements), Path(args.specs))
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(page, encoding="utf-8")
    print(f"traceability report written to {args.out} ({'all requirements passed' if ok else 'GATE FAILED'})")
    sys.exit(0 if ok or args.no_gate else 1)


if __name__ == "__main__":
    main()
