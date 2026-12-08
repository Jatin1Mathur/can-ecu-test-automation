"""Stores every test run and verdict in SQLite, tagged with the Git commit.

One file (reports/results.db) keeps the full history, so trends and flaky tests
can be queried across runs, e.g.:

  SELECT test_id, SUM(outcome='failed') FROM result GROUP BY test_id;
"""

from __future__ import annotations

import os
import platform
import sqlite3
import subprocess
from datetime import UTC, datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS run (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_utc TEXT NOT NULL,
    git_sha     TEXT NOT NULL,
    branch      TEXT,
    host        TEXT,
    os          TEXT,
    bench       TEXT,          -- e.g. "sil:virtual" or "hil:slcan/COM5"
    ci_build    TEXT
);
CREATE TABLE IF NOT EXISTS result (
    run_id       INTEGER NOT NULL REFERENCES run(id),
    test_id      TEXT NOT NULL,
    title        TEXT,
    requirements TEXT,         -- comma separated requirement IDs
    outcome      TEXT NOT NULL, -- passed / failed / skipped
    duration_s   REAL,
    message      TEXT,
    trace_file   TEXT
);
CREATE INDEX IF NOT EXISTS idx_result_test ON result(test_id);
"""


def _git(*args: str) -> str | None:
    try:
        out = subprocess.run(["git", *args], capture_output=True, text=True, timeout=5, check=True)
        return out.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def git_sha() -> str:
    # CI systems provide the commit directly; locally ask git.
    return os.environ.get("GIT_COMMIT") or os.environ.get("GITHUB_SHA") or _git("rev-parse", "HEAD") or "unknown"


def git_branch() -> str | None:
    return (
        os.environ.get("BRANCH_NAME")
        or os.environ.get("GITHUB_REF_NAME")
        or _git("rev-parse", "--abbrev-ref", "HEAD")
    )


class ResultStore:
    def __init__(self, path: Path | str):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path = str(path)
        self.con = sqlite3.connect(self.path)
        self.con.executescript(SCHEMA)
        self.run_id: int | None = None

    def start_run(self, bench: str) -> int:
        cur = self.con.execute(
            "INSERT INTO run (started_utc, git_sha, branch, host, os, bench, ci_build) VALUES (?,?,?,?,?,?,?)",
            (
                datetime.now(UTC).isoformat(timespec="seconds"),
                git_sha(),
                git_branch(),
                platform.node(),
                f"{platform.system()} {platform.release()}",
                bench,
                os.environ.get("BUILD_URL") or os.environ.get("GITHUB_RUN_ID"),
            ),
        )
        self.con.commit()
        self.run_id = cur.lastrowid
        return self.run_id

    def add(self, test_id, title, requirements, outcome, duration_s, message=None, trace_file=None) -> None:
        self.con.execute(
            "INSERT INTO result VALUES (?,?,?,?,?,?,?,?)",
            (self.run_id, test_id, title, ",".join(requirements), outcome, duration_s, message, trace_file),
        )
        self.con.commit()

    def close(self) -> None:
        self.con.close()
