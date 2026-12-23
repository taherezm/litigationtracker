#!/usr/bin/env python3
"""Build build/tracker.db (SQLite + FTS5) from data/cases.json.

    python -m scripts.db.build_sqlite            # build
    sqlite3 build/tracker.db "SELECT count(*) FROM cases"
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.db import records  # noqa: E402

DEFAULT_DB = ROOT / "build" / "tracker.db"
CASES_PATH = ROOT / "data" / "cases.json"

SCHEMA = (ROOT / "sqlite" / "schema.sql").read_text(encoding="utf-8")


def _insert(conn: sqlite3.Connection, table: str, row: dict[str, Any]) -> None:
    values = {k: (json.dumps(v) if isinstance(v, (list, dict)) else v) for k, v in row.items()}
    columns = ",".join(values)
    conn.execute(f"INSERT INTO {table} ({columns}) VALUES ({','.join('?' for _ in values)})", list(values.values()))


def build(cases: list[dict[str, Any]], path: Path = DEFAULT_DB) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        target = Path(tmp) / "tracker.db"
        with closing(sqlite3.connect(target)) as conn:
            populate(conn, cases)
        target.replace(path)
    return path


def populate(conn: sqlite3.Connection, cases: list[dict[str, Any]]) -> None:
    if not isinstance(cases, list) or not cases:
        raise ValueError("Expected a nonempty case list")
    conn.executescript(SCHEMA)
    for case in cases:
        if not isinstance(case, dict) or not case.get("id"):
            raise ValueError("Every case must have an id")
        row = records.case_row(case)
        _insert(conn, "cases", row)
        parties = " ".join(filter(None, [row["plaintiff"], row["defendant"], " ".join(row["judges"]), row["ai_system"] or ""]))
        brief_text = " ".join(filter(None, [row["dispute"], row["where_it_stands"], row["stakes"], row["works_at_issue"], row["summary"]]))
        conn.execute(
            "INSERT INTO search_fts (title, parties, analysis, body, case_id, kind, ref) VALUES (?,?,?,?,?,?,?)",
            [row["name"], parties, brief_text, " ".join(row["claims"]) + " " + " ".join(row["issues"]), row["id"], "case", None],
        )
        for entry in records.entry_rows(case):
            _insert(conn, "entries", entry)
            if entry["tier"] == "routine":
                continue
            conn.execute(
                "INSERT INTO search_fts (title, parties, analysis, body, case_id, kind, ref) VALUES (?,?,?,?,?,?,?)",
                [entry["headline"] or "", "", " ".join(filter(None, [entry["what_happened"], entry["why_it_matters"]])),
                 entry["raw_text"], row["id"], "entry", entry["entry_number"]],
            )
        for ruling in records.ruling_rows(case):
            _insert(conn, "rulings", ruling)
        for claim in records.claim_rows(case):
            _insert(conn, "claims", claim)
        for slug in row["issues"]:
            conn.execute("INSERT OR IGNORE INTO case_issues VALUES (?, ?)", [row["id"], slug])
        for event in records.event_rows(case):
            _insert(conn, "events", event)
        for motion in records.motion_rows(case):
            _insert(conn, "motions", motion)
    conn.execute("INSERT INTO search_fts(search_fts) VALUES ('optimize')")
    conn.commit()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    args = parser.parse_args()
    if args.db.suffix.lower() not in {".db", ".sqlite", ".sqlite3"}:
        parser.error("Choose a .db, .sqlite or .sqlite3 file for the derived database")
    cases = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    path = build(cases, args.db)
    print(f"Built {path} from {len(cases)} dockets.")


if __name__ == "__main__":
    main()
