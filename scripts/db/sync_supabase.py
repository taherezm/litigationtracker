#!/usr/bin/env python3
"""Mirror data/cases.json into Supabase Postgres through its REST API.

The rows come from scripts/db/records.py, the same functions that build
build/tracker.db, so Supabase and SQLite always hold the same data.

Use SUPABASE_URL and either --github-oidc in the production workflow or
SUPABASE_SERVICE_ROLE_KEY for a trusted operator running the REST client.

How a run goes:
  1. Build every row from cases.json and check it: valid dates, JSON lists and
     flags, no entry number twice in a case, no two cases sharing a
     CourtListener docket.
  2. Read what Supabase holds and plan every change. All safety checks run
     before the first write, so a refused run changes nothing:
       * it refuses to delete more than 5% of any table
         (SUPABASE_MAX_DELETE_FRACTION); a big loss usually means a broken
         or partial cases.json.
  3. Upsert keyed rows and replace changed lists:
       * a case whose CourtListener docket is stored under another id was
         renamed: it is renamed in place, and its rows follow;
       * cases, entries and case_issues are upserted on their keys;
       * a case whose rulings, claims, events or motions changed gets all four
         replaced in one transaction (replace_case_lists), so readers never see
         half-written lists and an empty list clears;
       * rows no longer in cases.json are deleted.
  4. Read every table back and compare it with the rows, one by one.

The database mirror is secondary: by default, a refusal or an error prints a
warning and exits 0, so it never blocks publication. Use --strict to exit 1
on failure. The workflow runs in strict mode after publishing the site.

Only one case's four lists change together in a transaction. Everything else
commits request by request, so an interrupted run can leave some cases updated
and others not; the next run normally finishes the job.

    python -m scripts.db.sync_supabase              # sync
    python -m scripts.db.sync_supabase --dry-run    # build and check the rows only
    python -m scripts.db.sync_supabase --strict     # fail loudly (manual runs, tests)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path
from typing import Any, Iterable

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.db import records  # noqa: E402

CASES_PATH = ROOT / "data" / "cases.json"
PAGE = 1000          # Supabase returns at most 1,000 rows per request
BATCH = 500
CASE_BATCH = 50      # case rows carry long text; keep requests small
DEFAULT_MAX_DELETE_FRACTION = 0.05
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# Columns of each table, in schema order. tests/test_supabase_mirror.py checks
# these against build_sqlite.py, sqlite/schema.sql and supabase/schema.sql.
TABLES: dict[str, tuple[str, ...]] = {
    "cases": (
        "id", "name", "court", "court_short", "court_slug", "docket_number",
        "courtlistener_docket_id", "courtlistener_url", "date_filed", "status", "posture",
        "plaintiff", "defendant", "defendant_key", "judges", "claims", "claim_families",
        "issues", "category", "dispute", "where_it_stands", "stakes", "watch_for",
        "unknowns", "ai_system", "works_at_issue", "brief_source", "summary",
        "last_activity", "entry_count", "substantive_count", "ruling_count",
        "pending_motion_count", "next_event_date", "next_event_label",
        "discovered_date", "last_updated"),
    "entries": (
        "case_id", "entry_number", "date", "tier", "headline", "what_happened",
        "why_it_matters", "next_step", "outcome", "significance", "issues", "source",
        "raw_text", "has_document_text"),
    "rulings": ("case_id", "date", "description", "summary"),
    "claims": ("case_id", "family", "label", "status", "as_of", "basis"),
    "case_issues": ("case_id", "slug"),
    "events": ("case_id", "kind", "label", "date", "entry_number"),
    "motions": ("case_id", "entry_number", "date", "motion", "label", "text"),
}
KEYS = {"cases": ("id",), "entries": ("case_id", "entry_number"), "case_issues": ("case_id", "slug")}
LISTS = ("rulings", "claims", "events", "motions")
JSON_LISTS = {"cases": {"judges", "claims", "claim_families", "issues"}, "entries": {"issues"}}
DATES = {"cases": {"date_filed", "last_activity", "next_event_date", "discovered_date", "last_updated"},
         "entries": {"date"}, "rulings": {"date"}, "claims": {"as_of"}, "events": {"date"}, "motions": {"date"}}
BOOLEANS = {"entries": {"has_document_text"}}
INTEGERS = {"cases": {"entry_count", "substantive_count", "ruling_count", "pending_motion_count"}}


class SyncError(RuntimeError):
    """The sync would be unsafe, the rows are invalid, or the copy doesn't match."""


# ---------------------------------------------------------------------------
# 1. Rows from cases.json
# ---------------------------------------------------------------------------

def _value(table: str, column: str, value: Any) -> Any:
    """One value as its Postgres column expects it. Raises ValueError."""
    if column in DATES.get(table, ()):
        if value in (None, ""):
            return None
        if not (isinstance(value, str) and DATE_RE.match(value)):
            raise ValueError(f"expected a YYYY-MM-DD date, got {value!r:.60}")
        date.fromisoformat(value)                 # rejects 2026-02-30
        return value
    if column in JSON_LISTS.get(table, ()):
        if value is None:
            return []
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise ValueError(f"expected a list of text, got {value!r:.60}")
        if any("\x00" in v for v in value):
            raise ValueError("text contains a null character, which Postgres can't store")
        return value
    if column in BOOLEANS.get(table, ()):
        if isinstance(value, bool) or value in (0, 1, None):
            return bool(value)
        raise ValueError(f"expected true/false, got {value!r:.60}")
    if column in INTEGERS.get(table, ()):
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"expected a whole number, got {value!r:.60}")
        return value
    if value is None:
        return None
    value = value if isinstance(value, str) else str(value)
    if "\x00" in value:
        raise ValueError("text contains a null character, which Postgres can't store")
    if (table, column) == ("cases", "courtlistener_docket_id") and not value:
        return None                   # unique in Postgres: many cases may lack one, but not share ""
    return value


def build_rows(cases: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Every table's rows, built by records.py exactly as build_sqlite.py builds them,
    then checked. Raises SyncError listing every problem found."""
    if not isinstance(cases, list) or not cases:
        raise SyncError("cases.json must be a non-empty list of cases; refusing to sync "
                        f"{type(cases).__name__ if not isinstance(cases, list) else 'an empty list'}.")
    raw: dict[str, list[dict]] = {t: [] for t in TABLES}
    problems: list[str] = []
    for n, case in enumerate(cases, 1):
        if not isinstance(case, dict) or not isinstance(case.get("id"), str) or not case["id"].strip():
            problems.append(f"case #{n} in cases.json is not a case with an id")
            continue
        try:                                      # records.py may trip on a malformed nested field
            for field in ("judges", "claims", "issues"):     # checked raw: records.py would coerce them
                value = case.get(field)
                if value is not None and (not isinstance(value, list) or not all(isinstance(v, str) for v in value)):
                    raise ValueError(f"{field} must be a list of text")
            case_row = records.case_row(case)
            if not case_row["id"]:
                raise ValueError("its id is empty once cleaned")
            built = {
                "cases": [case_row],
                "entries": list(records.entry_rows(case)),
                "rulings": list(records.ruling_rows(case)),
                "claims": list(records.claim_rows(case)),
                "events": list(records.event_rows(case)),
                "motions": list(records.motion_rows(case)),
            }
            issues = built["cases"][0]["issues"]
            built["case_issues"] = [{"case_id": built["cases"][0]["id"], "slug": slug}
                                    for slug in dict.fromkeys(issues)]   # INSERT OR IGNORE in build_sqlite
        except Exception as exc:
            problems.append(f"cases {case.get('id')}: can't read it ({type(exc).__name__}: {exc!s:.80})")
            continue
        for table, items in built.items():
            raw[table].extend(items)

    rows: dict[str, list[dict]] = {}
    for table, columns in TABLES.items():
        rows[table] = []
        for i, item in enumerate(raw[table]):
            out, valid = {}, True
            for column in columns:
                try:
                    out[column] = _value(table, column, item.get(column))
                except ValueError as exc:
                    valid = False
                    label = item.get("id") or f"{item.get('case_id')} #{item.get('entry_number', i + 1)}"
                    problems.append(f"{table} {str(label)[:60]}, {column}: {exc}")
            if valid:                             # an invalid row is reported, not checked further
                rows[table].append(out)

    seen_entries: set[tuple] = set()
    for e in rows["entries"]:
        key = (e["case_id"], e["entry_number"])
        if not e["entry_number"]:
            problems.append(f"entries {e['case_id']}: an entry has no entry_number")
        elif key in seen_entries:
            problems.append(f"entries {e['case_id']} #{e['entry_number']} appears twice")
        seen_entries.add(key)
    seen_cl: dict[str, str] = {}
    for c in rows["cases"]:
        cl = c["courtlistener_docket_id"]
        if cl and cl in seen_cl:
            problems.append(f"cases {seen_cl[cl]} and {c['id']} share CourtListener docket {cl}")
        elif cl:
            seen_cl[cl] = c["id"]
    if len({c["id"] for c in rows["cases"]}) != len(rows["cases"]):
        problems.append("two cases share an id")
    if problems:
        shown = "\n  ".join(problems[:12])
        more = f"\n  ...and {len(problems) - 12} more" if len(problems) > 12 else ""
        raise SyncError(f"cases.json has {len(problems)} problem(s) Supabase can't store:\n  {shown}{more}")
    return rows


# ---------------------------------------------------------------------------
# Supabase REST client (PostgREST)
# ---------------------------------------------------------------------------

def _quote(value: str) -> str:
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


def workflow_token(url: str) -> str:
    """Request a short-lived token bound to this project's mirror function."""
    import requests
    endpoint = os.getenv("ACTIONS_ID_TOKEN_REQUEST_URL", "")
    bearer = os.getenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "")
    if not re.fullmatch(r"https://[a-z0-9]+[.]supabase[.]co", url):
        raise SyncError("Expected a hosted Supabase project URL for GitHub OIDC")
    if not endpoint.startswith("https://") or not bearer:
        raise SyncError("GitHub Actions id-token permission is required")
    try:
        response = requests.get(endpoint, headers={"Authorization": f"Bearer {bearer}"},
                                params={"audience": url + "/functions/v1/mirror-sync"},
                                allow_redirects=False, timeout=15)
        if response.status_code == 200:
            token = response.json().get("value")
            if isinstance(token, str) and re.fullmatch(r"[A-Za-z0-9_.-]+", token):
                print(f"::add-mask::{token}")
                return token
    except (requests.RequestException, ValueError, AttributeError):
        pass  # Do not expose the identity endpoint or its response in logs.
    raise SyncError("GitHub Actions could not issue a mirror identity token")


class Supabase:
    def __init__(self, url: str, key: str, session=None, *, github_oidc: bool = False) -> None:
        import requests
        from urllib.parse import urlparse
        parsed = urlparse(url)
        local = parsed.hostname in ("localhost", "127.0.0.1", "::1")
        if (not parsed.hostname or parsed.username is not None or parsed.query or parsed.fragment
                or parsed.path.strip("/") or not (parsed.scheme == "https" or (local and parsed.scheme == "http"))):
            raise SyncError("SUPABASE_URL must start with https://")
        if not key or any(ch.isspace() or ord(ch) < 32 for ch in key):
            raise SyncError("SUPABASE_SERVICE_ROLE_KEY is malformed (empty, or contains spaces or line breaks)")
        self.session = session or requests.Session()
        if github_oidc:
            self.base = url.rstrip("/") + "/functions/v1/mirror-sync"
            self.session.headers.update({"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
            return
        self.base = url.rstrip("/") + "/rest/v1"
        self.session.headers.update({"apikey": key, "Content-Type": "application/json"})
        # Only legacy JWT keys may be used as bearer tokens.
        if not key.startswith(("sb_publishable_", "sb_secret_")):
            self.session.headers["Authorization"] = f"Bearer {key}"

    def _check(self, response):
        if 300 <= response.status_code < 400:    # never follow a redirect: it would carry the key elsewhere
            raise RuntimeError(f"Supabase answered with a redirect (HTTP {response.status_code}); not following it")
        response.raise_for_status()
        return response

    def select(self, table: str, columns: Iterable[str], order: Iterable[str]) -> list[dict]:
        rows, offset = [], 0
        while True:
            page = self._check(self.session.get(allow_redirects=False, url=
                f"{self.base}/{table}", timeout=60,
                params={"select": ",".join(columns), "order": ",".join(f"{c}.asc" for c in order),
                        "offset": offset, "limit": PAGE})).json()
            if not isinstance(page, list):
                raise SyncError("Expected a JSON array from Supabase")
            if not page:                          # a short page isn't the end: the server's cap may be lower
                return rows
            rows.extend(page)
            offset += len(page)

    def upsert(self, table: str, rows: list[dict], conflict: Iterable[str], batch: int = BATCH) -> None:
        for start in range(0, len(rows), batch):
            self._check(self.session.post(allow_redirects=False, url=
                f"{self.base}/{table}", params={"on_conflict": ",".join(conflict)}, timeout=60,
                headers={"Prefer": "resolution=merge-duplicates,return=minimal"},
                data=json.dumps(rows[start:start + batch])))

    def update(self, table: str, values: dict, match: dict) -> None:
        self._check(self.session.patch(allow_redirects=False, url=
            f"{self.base}/{table}", params={k: f"eq.{v}" for k, v in match.items()}, timeout=60,
            headers={"Prefer": "return=minimal"}, data=json.dumps(values)))

    def delete(self, table: str, match: dict[str, Any], column: str, values: list[str]) -> None:
        """Delete rows matching every `match` column exactly, with `column` in `values`."""
        for start in range(0, len(values), 100):
            params = {k: f"eq.{v}" for k, v in match.items()}
            params[column] = "in.(" + ",".join(_quote(v) for v in values[start:start + 100]) + ")"
            self._check(self.session.delete(allow_redirects=False, url=f"{self.base}/{table}", params=params, timeout=60))

    def replace_lists(self, case_id: str, lists: dict[str, list[dict]]) -> None:
        self._check(self.session.post(allow_redirects=False, url=
            f"{self.base}/rpc/replace_case_lists", timeout=60,
            data=json.dumps({"p_case_id": case_id, **{f"p_{t}": lists[t] for t in LISTS}})))


# ---------------------------------------------------------------------------
# 2-4. Plan, write, verify
# ---------------------------------------------------------------------------

def max_delete_fraction() -> float:
    raw = os.environ.get("SUPABASE_MAX_DELETE_FRACTION", "").strip()
    try:
        value = float(raw) if raw else DEFAULT_MAX_DELETE_FRACTION
    except ValueError:
        raise SyncError(f"SUPABASE_MAX_DELETE_FRACTION must be a number, got {raw!r}")
    return min(max(value, 0.0), 1.0)


def _order(table: str) -> tuple[str, ...]:
    return ("row_id",) if table in LISTS else KEYS[table]


def read_current(db) -> dict[str, list[dict]]:
    current = {"cases": db.select("cases", ("id", "courtlistener_docket_id"), ("id",))}
    for table in TABLES:
        if table != "cases":
            current[table] = db.select(table, TABLES[table], _order(table))
    return current


def _signature(table: str, rows: list[dict]) -> Counter:
    columns = [c for c in TABLES[table] if c != "case_id"]
    return Counter(json.dumps([r.get(c) for c in columns]) for r in rows)


def _check_limit(table: str, to_delete: int, existing: int, fraction: float) -> None:
    # A couple always allowed, so small tables aren't stuck; a fraction of 0 allows none.
    limit = 0 if fraction <= 0 else max(2, int(existing * fraction))
    if to_delete > limit:
        raise SyncError(f"Refusing to delete {to_delete} of {existing} rows from {table} (limit {limit}). "
                        f"If cases.json is right, raise SUPABASE_MAX_DELETE_FRACTION for one run.")


def plan(rows: dict[str, list[dict]], current: dict[str, list[dict]], fraction: float) -> dict:
    """Every change the write step will make, checked before any write."""
    new_ids = {c["id"] for c in rows["cases"]}
    db_ids = {c["id"] for c in current["cases"]}
    by_cl = {c["courtlistener_docket_id"]: c["id"] for c in current["cases"] if c.get("courtlistener_docket_id")}
    renames = [(by_cl[c["courtlistener_docket_id"]], c["id"]) for c in rows["cases"]
               if by_cl.get(c["courtlistener_docket_id"]) not in (None, c["id"])
               and by_cl[c["courtlistener_docket_id"]] not in new_ids and c["id"] not in db_ids]
    moved = dict(renames)
    db = {t: [dict(r, case_id=moved.get(r["case_id"], r["case_id"])) for r in current[t]]
          for t in TABLES if t != "cases"}
    db_case_ids = [moved.get(c["id"], c["id"]) for c in current["cases"]]

    stale = {"cases": sorted(set(db_case_ids) - new_ids)}
    for table in ("entries", "case_issues"):
        keep = {tuple(r[k] for k in KEYS[table]) for r in rows[table]}
        stale[table] = sorted({tuple(r[k] for k in KEYS[table]) for r in db[table]} - keep)

    _check_limit("cases", len(stale["cases"]), len(db_case_ids), fraction)
    for table in ("entries", "case_issues"):
        _check_limit(table, len(stale[table]), len(db[table]), fraction)
    new_by_case = {t: defaultdict(list) for t in LISTS}
    db_by_case = {t: defaultdict(list) for t in LISTS}
    for table in LISTS:
        for r in rows[table]:
            new_by_case[table][r["case_id"]].append(r)
        for r in db[table]:
            db_by_case[table][r["case_id"]].append(r)
        # Count what each case loses (a deleted case loses everything), so rows gained
        # by one case can't hide rows lost by another.
        lost = sum(max(0, len(old) - len(new_by_case[table].get(cid, []))) for cid, old in db_by_case[table].items())
        _check_limit(table, lost, len(db[table]), fraction)
    replace = [cid for cid in sorted(new_ids)
               if any(_signature(t, new_by_case[t][cid]) != _signature(t, db_by_case[t][cid]) for t in LISTS)]
    stale["entries"] = [k for k in stale["entries"] if k[0] in new_ids]        # a deleted case takes its own
    stale["case_issues"] = [k for k in stale["case_issues"] if k[0] in new_ids]
    return {"renames": renames, "stale": stale, "replace": replace, "lists": new_by_case}


def write(db, rows: dict[str, list[dict]], steps: dict) -> None:
    for old, new in steps["renames"]:
        db.update("cases", {"id": new}, {"id": old})           # entries and lists follow (on update cascade)
        print(f"  renamed {old} -> {new} (same CourtListener docket)")
    db.upsert("cases", rows["cases"], KEYS["cases"], CASE_BATCH)
    db.upsert("entries", rows["entries"], KEYS["entries"])
    if rows["case_issues"]:
        db.upsert("case_issues", rows["case_issues"], KEYS["case_issues"])
    for case_id in steps["replace"]:
        db.replace_lists(case_id, {t: [{c: r[c] for c in TABLES[t] if c != "case_id"}
                                       for r in steps["lists"][t][case_id]] for t in LISTS})
    for table in ("case_issues", "entries"):
        groups = defaultdict(list)
        for case_id, second in steps["stale"][table]:
            groups[case_id].append(second)
        for case_id, values in groups.items():
            db.delete(table, {"case_id": case_id}, KEYS[table][1], values)
    if steps["stale"]["cases"]:
        db.delete("cases", {}, "id", steps["stale"]["cases"])
    print(f"  upserted {len(rows['cases'])} cases, {len(rows['entries'])} entries, "
          f"{len(rows['case_issues'])} case issues; lists replaced for {len(steps['replace'])} case(s)")
    gone = {t: len(v) for t, v in steps["stale"].items() if v}
    if gone:
        print("  deleted rows no longer in cases.json: " + ", ".join(f"{t} {n}" for t, n in gone.items()))


def verify(db, rows: dict[str, list[dict]]) -> bool:
    ok = True
    for table, columns in TABLES.items():
        stored = db.select(table, columns, _order(table))
        want = Counter(json.dumps([r.get(c) for c in columns]) for r in rows[table])
        got = Counter(json.dumps([r.get(c) for c in columns]) for r in stored)
        same = want == got
        ok &= same
        extra = "" if same else (f"  ({sum((want - got).values())} missing or different, "
                                 f"{sum((got - want).values())} extra)")
        print(f"  {table:<12} {len(stored):>6} in Supabase, {len(rows[table]):>6} in cases.json  "
              f"[{'OK' if same else 'MISMATCH'}]{extra}")
    return ok


def sync(rows: dict[str, list[dict]], db, fraction: float = DEFAULT_MAX_DELETE_FRACTION) -> bool:
    print("Comparing with Supabase...")
    steps = plan(rows, read_current(db), fraction)            # raises before any write
    print("Writing...")
    write(db, rows, steps)
    print("Verifying...")
    return verify(db, rows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--github-oidc", action="store_true", help="authenticate as the main GitHub Actions workflow")
    parser.add_argument("--cases", type=Path, default=CASES_PATH)
    parser.add_argument("--dry-run", action="store_true", help="build and check the rows; don't contact Supabase")
    parser.add_argument("--strict", action="store_true", help="exit 1 on any refusal, error or mismatch")
    args = parser.parse_args(argv)

    try:
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env")
    except ImportError:
        pass
    url = (os.environ.get("SUPABASE_URL") or "").strip()
    key = (os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or "").strip()
    fail = 1 if args.strict else 0

    try:
        cases = json.loads(args.cases.read_text(encoding="utf-8"))
        rows = build_rows(cases)
    except (OSError, ValueError, SyncError) as exc:     # ValueError: bad JSON or bad UTF-8
        print(f"Warning: Supabase sync stopped before contacting Supabase: {exc}")
        return fail
    print("Rows from cases.json: " + ", ".join(f"{t} {len(r)}" for t, r in rows.items()))
    if args.dry_run:
        print("Dry run: rows are valid; nothing was sent to Supabase.")
        return 0
    if args.github_oidc:
        url = url.rstrip("/")
        try:
            key = workflow_token(url)
        except SyncError as exc:
            print(f"Warning: {exc}")
            return fail
    if not url or not key:
        print("Supabase sync skipped: SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY not set.")
        return fail

    def redact(text: str) -> str:
        return text.replace(key, "[key]") if key else text

    try:
        ok = sync(rows, Supabase(url, key, github_oidc=args.github_oidc), max_delete_fraction())
    except SyncError as exc:
        print(redact(f"Warning: Supabase sync stopped: {exc}"))
        return fail
    except Exception as exc:   # network or HTTP errors; the mirror never blocks publication
        body = redact(getattr(getattr(exc, "response", None), "text", "") or "")[:300]   # redact, then shorten
        print(f"Warning: Supabase sync failed: {redact(str(exc))[:300]} {body}")
        return fail
    print("Supabase sync complete." if ok else "Warning: Supabase sync finished, but verification found differences.")
    return 0 if ok else fail


if __name__ == "__main__":
    sys.exit(main())
