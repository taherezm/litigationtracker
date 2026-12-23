"""Tests for the Supabase mirror (scripts/db/sync_supabase.py and supabase/schema.sql).

What each group shows:
  SameDataAsSqlite   Supabase gets exactly the rows build_sqlite.py puts in tracker.db,
                     checked on the real data/cases.json.
  SameColumns        The schema definitions list the same tables and columns.
  CheckingRows       Bad data is caught before anything is sent.
  Syncing            Copies, updates and deletions come out exactly right, and a
                     rerun with nothing new changes nothing.
  Safety             A refused run changes nothing; a failure inside one case's
                     list replacement leaves that case as it was.
  RestRequests       The HTTP requests sent to Supabase are the right ones.
  CommandLine        Never blocks publication unless --strict.
  RealPostgres       (needs SUPABASE_TEST_DATABASE_URL) the schema on a real Postgres,
                     its security, and two full syncs of the real cases.json.
"""

from __future__ import annotations

import contextlib
import copy
import io
import json
import os
import re
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from scripts.db import build_sqlite, sync_supabase as sync  # noqa: E402
from supabase_stores import DSN, MemoryStore, PostgresStore, database_for_tests, errors  # noqa: E402

REAL_CASES = json.loads((ROOT / "data" / "cases.json").read_text(encoding="utf-8"))


def make_cases(n: int = 3) -> list[dict]:
    """Small cases.json-shaped records, including the Sidebar analysis fields."""
    cases = []
    for i in range(n):
        cases.append({
            "id": f"case-{i}", "name": f"Author {i} v. ModelCo {i}", "court": "District Court, N.D. California",
            "docket_number": f"3:25-cv-{i:05d}", "courtlistener_docket_id": str(1000 + i),
            "courtlistener_url": f"https://www.courtlistener.com/docket/{1000 + i}/",
            "date_filed": f"2025-01-{i % 28 + 1:02d}", "status": "active", "procedural_posture": "Motion practice",
            "parties": {"plaintiff": f"Author {i}", "defendant": f"ModelCo {i}"}, "judges": ["Alsup"],
            "claims": ["copyright infringement"], "issues": [], "plain_language_summary": f"Author {i} sues.",
            "discovered_date": "2025-01-10", "last_updated": "2026-12-01",
            "key_rulings": [{"date": "2026-11-12", "description": "Order", "summary": "Denied in part."}],
            "claim_ledger": [{"family": "copyright", "label": "Direct infringement", "status": "pending",
                              "as_of": "2026-11-12", "basis": "#1"}],
            "upcoming": [{"kind": "hearing", "label": "Hearing", "date": "2027-01-15", "entry_number": "3"}],
            "pending_motions": [{"entry_number": "3", "date": "2026-11-13", "motion": "dismiss",
                                 "label": "Motion to dismiss", "text": "Defendant moves to dismiss."}],
            "docket_entries": [{"entry_number": str(e), "date": f"2026-11-{10 + e:02d}",
                                "raw_text": "ORDER granting stipulation" if e % 2 else "MOTION to Dismiss",
                                "summary": f"Filing {e}.", "significance": "minor_update"}
                               for e in range(1, 5)],
        })
    return cases


def rename(cases: list[dict], old: str, new: str) -> list[dict]:
    cases = copy.deepcopy(cases)
    for c in cases:
        if c["id"] == old:
            c["id"] = new
    return cases


# ---------------------------------------------------------------------------
class SameDataAsSqlite(unittest.TestCase):
    """The merged design: one records.py feeds both databases."""

    def assert_same_as_sqlite(self, cases):
        rows = sync.build_rows(cases)
        with tempfile.TemporaryDirectory() as tmp:
            conn = sqlite3.connect(build_sqlite.build(cases, Path(tmp) / "tracker.db"))
            for table, columns in sync.TABLES.items():
                lite = []
                for raw in conn.execute(f"SELECT {', '.join(columns)} FROM {table}"):
                    row = dict(zip(columns, raw))
                    for c in sync.JSON_LISTS.get(table, ()):
                        row[c] = json.loads(row[c]) if row[c] is not None else []
                    for c in sync.BOOLEANS.get(table, ()):
                        row[c] = bool(row[c])
                    for c in sync.DATES.get(table, ()):
                        row[c] = row[c] or None
                    if table == "cases":           # unique in Postgres, so a missing one is NULL, not ""
                        row["courtlistener_docket_id"] = row["courtlistener_docket_id"] or None
                    lite.append(json.dumps([row[c] for c in columns]))
                mine = [json.dumps([r[c] for c in columns]) for r in rows[table]]
                with self.subTest(table=table):
                    self.assertEqual(sorted(mine), sorted(lite))
            conn.close()

    def test_failures_preserve_the_previous_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = build_sqlite.build(make_cases(1), Path(tmp) / "tracker.db")
            before = path.read_bytes()
            with self.assertRaises(ValueError):
                build_sqlite.build([{}], path)
            self.assertEqual(path.read_bytes(), before)

    def test_real_cases_json(self):
        self.assert_same_as_sqlite(REAL_CASES)

    def test_with_every_analysis_table_filled(self):
        self.assert_same_as_sqlite(make_cases())

    def test_real_data_is_valid(self):
        rows = sync.build_rows(REAL_CASES)
        self.assertEqual(len(rows["cases"]), len([c for c in REAL_CASES if isinstance(c, dict) and c.get("id")]))


# ---------------------------------------------------------------------------
def _sqlite_columns(script: str) -> dict[str, list[str]]:
    conn = sqlite3.connect(":memory:")
    conn.executescript(script)
    out = {t: [r[1] for r in conn.execute(f"PRAGMA table_info({t})")]
           for (t,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'search_fts%'")}
    conn.close()
    return out


def _postgres_columns() -> dict[str, list[str]]:
    sql = re.sub(r"--[^\n]*", "", (ROOT / "supabase" / "schema.sql").read_text(encoding="utf-8"))
    out = {}
    for name, body in re.findall(r"create table if not exists (\w+) \((.*?)\);\n", sql, re.S):
        body = re.sub(r"search tsvector generated always as.*?\) stored", "", body, flags=re.S)
        body = re.sub(r"\([^()]*\)", "", re.sub(r"\([^()]*\)", "", body))   # drop (...) twice for nesting
        cols = []
        for part in body.split(","):
            words = part.split()
            if words and words[0] not in ("primary", "unique", "constraint", "search", "row_id"):
                cols.append(words[0])
        out[name] = cols
    return out


class SameColumns(unittest.TestCase):
    def test_everything_lists_the_same_columns(self):
        sources = {
            "sqlite/schema.sql": _sqlite_columns((ROOT / "sqlite" / "schema.sql").read_text(encoding="utf-8")),
            "supabase/schema.sql": _postgres_columns(),
        }
        for source, tables in sources.items():
            with self.subTest(source=source):
                self.assertEqual({t: tables.get(t) for t in sync.TABLES}, {t: list(c) for t, c in sync.TABLES.items()})
                self.assertEqual(set(tables), set(sync.TABLES))

    def test_records_produce_every_column(self):
        case = make_cases(1)[0]
        from scripts.db import records
        self.assertEqual(set(records.case_row(case)), set(sync.TABLES["cases"]))
        self.assertEqual(set(next(records.entry_rows(case))), set(sync.TABLES["entries"]))


# ---------------------------------------------------------------------------
class CheckingRows(unittest.TestCase):
    def assert_problem(self, cases, *needles):
        with self.assertRaises(sync.SyncError) as caught:
            sync.build_rows(cases)
        for needle in needles:
            self.assertIn(needle, str(caught.exception))

    def test_bad_dates(self):
        cases = make_cases()
        cases[0]["date_filed"] = "March 3, 2025"
        cases[1]["upcoming"][0]["date"] = "2027-02-30"
        # Each bad date is reported where it lands, including the columns built from it
        # (last_activity from date_filed, next_event_date from the first upcoming event).
        self.assert_problem(cases, "cases case-0, date_filed", "cases case-0, last_activity",
                            "cases case-1, next_event_date", "events case-1")

    def test_entry_number_twice_in_one_case(self):
        cases = make_cases()
        cases[0]["docket_entries"].append(dict(cases[0]["docket_entries"][0]))
        self.assert_problem(cases, "appears twice")

    def test_two_cases_with_one_courtlistener_docket(self):
        cases = make_cases()
        cases[2]["courtlistener_docket_id"] = cases[0]["courtlistener_docket_id"]
        self.assert_problem(cases, "share CourtListener docket")

    def test_null_characters(self):
        cases = make_cases()
        cases[0]["name"] = "Bad\x00Name"
        cases[1]["judges"] = ["Ok", "Bad\x00"]
        self.assert_problem(cases, "cases case-0, name: text contains a null character", "cases case-1, judges")

    def test_lists_must_hold_text(self):
        with self.assertRaisesRegex(ValueError, "expected a list of text"):
            sync._value("cases", "claims", [{"not": "text"}])
        self.assertEqual(sync._value("cases", "claims", ["a", "b"]), ["a", "b"])

    def test_cases_json_must_be_a_non_empty_list_of_cases(self):
        for bad in ([], {"cases": make_cases()}, "cases"):
            with self.subTest(bad=bad):
                self.assert_problem(bad, "non-empty list of cases")
        self.assert_problem(make_cases() + [{"name": "no id"}, "text"], "case #4", "case #5")

    def test_lists_are_checked_before_records_py_converts_them(self):
        cases = make_cases()
        cases[0]["judges"] = "Smith"                # would become ["S", "m", "i", "t", "h"]
        cases[1]["claims"] = [{"name": "copyright"}]
        cases[2]["issues"] = [123]
        self.assert_problem(cases, "case-0: can't read it (ValueError: judges", "case-1: can't read it (ValueError: claims",
                            "case-2: can't read it (ValueError: issues")

    def test_ids_must_be_real_text(self):
        for bad in ("   ", 42, "<b></b>"):
            cases = make_cases()
            cases[0]["id"] = bad
            with self.subTest(id=bad):
                self.assert_problem(cases, "case")

    def test_invalid_keys_are_reported_not_crashed(self):
        for field, where in (("id", None), ("courtlistener_docket_id", None), ("entry_number", 0)):
            cases = make_cases()
            if where is None:
                cases[0][field] = "x\x00y"
            else:
                cases[0]["docket_entries"][where][field] = "1\x00"
            with self.subTest(field=field):
                self.assert_problem(cases, "null character")

    def test_a_malformed_case_is_reported_not_crashed(self):
        cases = make_cases()
        del cases[1]["upcoming"][0]["label"]               # records.case_row reads upcoming[0]["label"]
        self.assert_problem(cases, "cases case-1: can't read it (KeyError")

    def test_cases_without_a_courtlistener_docket_store_null(self):
        cases = make_cases()
        cases[0]["courtlistener_docket_id"] = ""
        cases[1]["courtlistener_docket_id"] = None
        rows = sync.build_rows(cases)
        self.assertEqual([c["courtlistener_docket_id"] for c in rows["cases"]][:2], [None, None])

    def test_types(self):
        rows = sync.build_rows(make_cases())
        self.assertEqual(rows["cases"][0]["judges"], ["Alsup"])
        self.assertIs(rows["entries"][0]["has_document_text"], False)
        self.assertEqual(rows["cases"][0]["entry_count"], 4)
        self.assertEqual(rows["events"][0]["date"], "2027-01-15")


# ---------------------------------------------------------------------------
class SyncTest(unittest.TestCase):
    def setUp(self):
        self.cases = make_cases()
        self.db = MemoryStore()

    def run_sync(self, cases=None, fraction=0.05):
        with contextlib.redirect_stdout(io.StringIO()):
            return sync.sync(sync.build_rows(cases if cases is not None else self.cases), self.db, fraction)


class Syncing(SyncTest):
    def test_first_sync_copies_every_table(self):
        self.assertTrue(self.run_sync())
        rows = sync.build_rows(self.cases)
        for table in sync.TABLES:
            self.assertEqual(len(self.db.tables[table]), len(rows[table]), table)

    def test_rerun_changes_nothing(self):
        self.run_sync()
        before = self.db.snapshot()
        self.db.calls.clear()
        self.assertTrue(self.run_sync())
        self.assertEqual(self.db.snapshot(), before)
        self.assertFalse([c for c in self.db.calls if c.startswith(("delete", "replace_lists", "update"))])

    def test_edits_are_copied(self):
        self.run_sync()
        cases = copy.deepcopy(self.cases)
        cases[0]["procedural_posture"] = "Dismissed"
        cases[0]["docket_entries"].append({"entry_number": "9", "date": "2026-12-01", "raw_text": "ORDER", "summary": "New."})
        cases[1]["claim_ledger"][0]["status"] = "dismissed"
        self.assertTrue(self.run_sync(cases))
        self.assertEqual(next(c for c in self.db.tables["cases"] if c["id"] == "case-0")["posture"], "Dismissed")
        self.assertEqual([c["status"] for c in self.db.tables["claims"] if c["case_id"] == "case-1"], ["dismissed"])

    def test_only_changed_cases_get_their_lists_replaced(self):
        self.run_sync()
        cases = copy.deepcopy(self.cases)
        cases[1]["pending_motions"] = []
        self.db.calls.clear()
        self.assertTrue(self.run_sync(cases, fraction=0.5))
        self.assertEqual([c for c in self.db.calls if c.startswith("replace")], ["replace_lists case-1"])
        self.assertFalse([m for m in self.db.tables["motions"] if m["case_id"] == "case-1"])

    def test_removed_entries_and_cases_are_deleted(self):
        self.run_sync()
        cases = copy.deepcopy(self.cases[:2])
        cases[0]["docket_entries"] = cases[0]["docket_entries"][:3]
        self.assertTrue(self.run_sync(cases, fraction=0.5))
        for table, rows in self.db.tables.items():
            self.assertFalse([r for r in rows if r.get("case_id", r.get("id")) == "case-2"], table)
        self.assertNotIn(("case-0", "4"), {(e["case_id"], e["entry_number"]) for e in self.db.tables["entries"]})

    def test_rename_moves_rows_instead_of_rebuilding(self):
        self.run_sync()
        self.db.calls.clear()
        self.assertTrue(self.run_sync(rename(self.cases, "case-1", "case-1-new"), fraction=0.0))
        self.assertIn("update cases", self.db.calls)
        self.assertFalse([c for c in self.db.calls if c.startswith(("replace", "delete"))])
        self.assertEqual(sum(1 for e in self.db.tables["entries"] if e["case_id"] == "case-1-new"), 4)

    def test_paging(self):
        with mock.patch.object(sync, "PAGE", 2):
            self.assertTrue(self.run_sync())

    def test_cases_without_courtlistener_dockets_sync(self):
        cases = make_cases()
        cases[0]["courtlistener_docket_id"] = cases[1]["courtlistener_docket_id"] = ""
        self.assertTrue(self.run_sync(cases))
        self.assertTrue(self.run_sync(cases))


class Safety(SyncTest):
    def assert_refused(self, cases, fraction=0.05):
        before, writes = self.db.snapshot(), self.db.writes
        with self.assertRaises(sync.SyncError):
            self.run_sync(cases, fraction)
        self.assertEqual(self.db.writes, writes, "a refused run must not write anything")
        self.assertEqual(self.db.snapshot(), before)

    def test_mass_deletion_of_cases(self):
        self.cases = make_cases(40)
        self.run_sync()
        self.assert_refused(self.cases[:3])

    def test_empty_cases_json(self):
        self.cases = make_cases(40)
        self.run_sync()
        self.assert_refused([])

    def test_mass_deletion_of_entries(self):
        self.run_sync()
        cases = copy.deepcopy(self.cases)
        for c in cases:
            c["docket_entries"] = c["docket_entries"][:1]
        self.assert_refused(cases)

    def test_emptied_list_table(self):
        self.cases = make_cases(40)
        self.run_sync()
        cases = copy.deepcopy(self.cases)
        for c in cases:
            c["claim_ledger"] = []
        self.assert_refused(cases)

    def test_lost_rows_in_one_case_are_not_hidden_by_new_rows_in_another(self):
        self.cases = make_cases(40)                         # one ruling each: limit is 2 of 40
        self.run_sync()
        cases = copy.deepcopy(self.cases)
        for c in cases[:5]:
            c["key_rulings"] = []
        cases[5]["key_rulings"] = [dict(cases[5]["key_rulings"][0], summary=f"New {i}") for i in range(6)]
        self.assertEqual(sum(len(c["key_rulings"]) for c in cases), 40)   # the total doesn't drop
        self.assert_refused(cases)

    def test_a_fraction_of_zero_allows_no_deletion(self):
        self.run_sync()
        cases = copy.deepcopy(self.cases)
        cases[0]["docket_entries"] = cases[0]["docket_entries"][:3]      # just one entry gone
        self.assert_refused(cases, fraction=0.0)

    def test_an_empty_cases_json_never_empties_a_small_mirror(self):
        self.run_sync()                                     # 3 cases: the "couple allowed" would cover 2
        self.assert_refused([])

    def test_refused_run_does_not_rename_either(self):
        self.cases = make_cases(40)
        self.run_sync()
        self.assert_refused(rename(self.cases, "case-0", "case-0-new")[:3])
        self.assertIn("case-0", {c["id"] for c in self.db.tables["cases"]})

    def test_failed_list_replacement_leaves_the_case_as_it_was(self):
        self.run_sync()
        cases = copy.deepcopy(self.cases)
        cases[0]["key_rulings"][0]["summary"] = "Granted."
        before = [r for r in self.db.tables["rulings"] if r["case_id"] == "case-0"]
        self.db.fail_lists_for = {"case-0"}
        with self.assertRaises(RuntimeError):
            self.run_sync(cases)
        self.assertEqual([r for r in self.db.tables["rulings"] if r["case_id"] == "case-0"], before)

    def test_verify_reports_a_difference(self):
        self.run_sync()
        self.db.tables["entries"][0]["headline"] = "changed behind the sync's back"
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertFalse(sync.verify(self.db, sync.build_rows(self.cases)))
        self.assertIn("MISMATCH", out.getvalue())


# ---------------------------------------------------------------------------
class _Response:
    def __init__(self, data=None, status=200):
        self.data, self.status_code, self.text = data, status, ""

    def json(self):
        return self.data

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(f"{self.status_code} error", response=self)


class _Session:
    def __init__(self, pages=()):
        self.headers, self.sent, self.pages = {}, [], list(pages)

    def _record(self, method, url, **kw):
        self.sent.append((method, url, kw))
        return _Response(self.pages.pop(0) if method == "GET" and self.pages else [])

    def get(self, url, **kw): return self._record("GET", url, **kw)
    def post(self, url, **kw): return self._record("POST", url, **kw)
    def patch(self, url, **kw): return self._record("PATCH", url, **kw)
    def delete(self, url, **kw): return self._record("DELETE", url, **kw)


class RestRequests(unittest.TestCase):
    def client(self, pages=()):
        session = _Session(pages)
        return sync.Supabase("https://x.supabase.co/", "secret", session), session

    def test_github_identity_is_only_used_at_the_mirror_function(self):
        session = _Session()
        db = sync.Supabase("https://x.supabase.co", "test.jwt.value", session, github_oidc=True)
        db.select("cases", ("id",), ("id",))
        self.assertEqual(session.sent[0][1], "https://x.supabase.co/functions/v1/mirror-sync/cases")
        self.assertNotIn("apikey", session.headers)
        self.assertEqual(session.headers["Authorization"], "Bearer test.jwt.value")
        self.assertIs(session.sent[0][2]["allow_redirects"], False)

    def test_oidc_uses_a_project_specific_audience_and_rejects_redirects(self):
        env = {"ACTIONS_ID_TOKEN_REQUEST_URL": "https://actions.example/id",
               "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "test"}
        with mock.patch.dict(os.environ, env), mock.patch("requests.get") as get:
            get.return_value = _Response({"value": "test.jwt.value"})
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(sync.workflow_token("https://x.supabase.co"), "test.jwt.value")
            self.assertEqual(get.call_args.kwargs["params"]["audience"],
                             "https://x.supabase.co/functions/v1/mirror-sync")
            self.assertFalse(get.call_args.kwargs["allow_redirects"])
            get.return_value = _Response({"value": "test.jwt.value"}, 302)
            with self.assertRaises(sync.SyncError):
                sync.workflow_token("https://x.supabase.co")
            with self.assertRaises(sync.SyncError):
                sync.workflow_token("https://x.supabase.co.other.example")

    def test_key_goes_in_headers(self):
        _, session = self.client()
        self.assertEqual(session.headers["apikey"], "secret")
        self.assertEqual(session.headers["Authorization"], "Bearer secret")

    def test_modern_keys_are_not_bearer_tokens(self):
        for key in ("sb_publishable_example", "sb_secret_example"):
            session = _Session()
            sync.Supabase("https://x.supabase.co", key, session)
            self.assertEqual(session.headers["apikey"], key)
            self.assertNotIn("Authorization", session.headers)

    def test_select_pages_in_a_stable_order(self):
        with mock.patch.object(sync, "PAGE", 2):
            db, session = self.client(pages=[[{"id": "a"}, {"id": "b"}], [{"id": "c"}]])
            self.assertEqual(len(db.select("entries", ("case_id", "entry_number"), ("case_id", "entry_number"))), 3)
        self.assertEqual([s[2]["params"]["offset"] for s in session.sent], [0, 2, 3])
        self.assertEqual(session.sent[0][2]["params"]["order"], "case_id.asc,entry_number.asc")
        self.assertEqual(session.sent[0][1], "https://x.supabase.co/rest/v1/entries")

    def test_a_short_page_is_not_the_end(self):
        # The project's row cap may be lower than PAGE: keep reading until a page comes back empty.
        db, session = self.client(pages=[[{"id": "a"}, {"id": "b"}], [{"id": "c"}]])
        self.assertEqual([r["id"] for r in db.select("cases", ("id",), ("id",))], ["a", "b", "c"])
        self.assertEqual([s[2]["params"]["offset"] for s in session.sent], [0, 2, 3])

    def test_redirects_are_never_followed(self):
        db, session = self.client()
        session.get = lambda url, **kw: (session.sent.append(("GET", url, kw)), _Response(status=302))[1]
        with self.assertRaises(RuntimeError):
            db.select("cases", ("id",), ("id",))
        self.assertIs(session.sent[-1][2]["allow_redirects"], False)

    def test_bad_url_or_key_is_refused_without_echoing_the_key(self):
        with self.assertRaises(sync.SyncError):
            sync.Supabase("http://x.supabase.co", "secret", _Session())
        with self.assertRaises(sync.SyncError) as caught:
            sync.Supabase("https://x.supabase.co", "sec\nret", _Session())
        self.assertNotIn("sec", str(caught.exception).replace("SUPABASE_SERVICE_ROLE_KEY", ""))

    def test_upsert_merges_on_the_key_in_batches(self):
        db, session = self.client()
        db.upsert("entries", [{"case_id": "a", "entry_number": str(i)} for i in range(5)], ("case_id", "entry_number"), batch=2)
        self.assertEqual(len(session.sent), 3)
        method, url, kw = session.sent[0]
        self.assertEqual((method, kw["params"]["on_conflict"]), ("POST", "case_id,entry_number"))
        self.assertIn("merge-duplicates", kw["headers"]["Prefer"])

    def test_delete_quotes_values(self):
        db, session = self.client()
        db.delete("entries", {"case_id": "a,b"}, "entry_number", ['1', 'x"y'])
        params = session.sent[0][2]["params"]
        self.assertEqual(params["case_id"], "eq.a,b")
        self.assertEqual(params["entry_number"], 'in.("1","x\\"y")')

    def test_replace_lists_calls_the_function(self):
        db, session = self.client()
        db.replace_lists("a", {t: [] for t in sync.LISTS})
        method, url, kw = session.sent[0]
        self.assertTrue(url.endswith("/rest/v1/rpc/replace_case_lists"))
        self.assertEqual(json.loads(kw["data"])["p_case_id"], "a")

    def test_http_errors_raise(self):
        db, session = self.client()
        session.post = lambda url, **kw: _Response(status=401)
        import requests
        with self.assertRaises(requests.HTTPError):
            db.upsert("cases", [{"id": "a"}], ("id",))


# ---------------------------------------------------------------------------
class CommandLine(unittest.TestCase):
    def run_main(self, *args, env=None, cases=None):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cases.json"
            path.write_text(json.dumps(cases if cases is not None else make_cases()))
            env = {"SUPABASE_URL": "", "SUPABASE_SERVICE_ROLE_KEY": "", **(env or {})}
            out = io.StringIO()
            with mock.patch.dict(os.environ, env), mock.patch("dotenv.load_dotenv", lambda *a, **k: None), \
                    contextlib.redirect_stdout(out):
                code = sync.main(["--cases", str(path), *args])
        return code, out.getvalue()

    def test_not_configured_is_skipped(self):
        code, out = self.run_main()
        self.assertEqual(code, 0)
        self.assertIn("skipped", out)

    def test_strict_fails_without_secrets(self):
        self.assertEqual(self.run_main("--strict")[0], 1)

    def test_bad_input_files_warn_in_both_modes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cases.json"
            path.write_bytes(b'[{"id": "\xff\xfe"}]')             # not UTF-8
            for args, code in (((), 0), (("--strict",), 1)):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(sync.main(["--cases", str(path), *args]), code)
                self.assertIn("stopped before contacting Supabase", out.getvalue())
        cases = make_cases()
        cases[0]["id"] = "x\x00y"
        self.assertEqual(self.run_main(cases=cases)[0], 0)
        self.assertEqual(self.run_main("--strict", cases=cases)[0], 1)

    def test_a_long_error_body_never_shows_part_of_the_key(self):
        env = {"SUPABASE_URL": "https://x.supabase.co", "SUPABASE_SERVICE_ROLE_KEY": "topsecretkey"}
        import requests
        response = _Response(status=500)
        response.text = "x" * 295 + "topsecretkey"           # cutting first would leave "topse"
        error = requests.HTTPError("500 error", response=response)
        with mock.patch.object(sync, "sync", side_effect=error):
            code, out = self.run_main(env=env)
        self.assertNotIn("topse", out)

    def test_errors_never_print_the_key(self):
        env = {"SUPABASE_URL": "https://x.supabase.co", "SUPABASE_SERVICE_ROLE_KEY": "topsecretkey"}
        with mock.patch.object(sync, "sync", side_effect=RuntimeError("bad header topsecretkey")):
            code, out = self.run_main(env=env)
        self.assertNotIn("topsecretkey", out)
        self.assertIn("[key]", out)

    def test_dry_run(self):
        code, out = self.run_main("--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("nothing was sent", out)

    def test_bad_data_warns_but_never_blocks_publication(self):
        cases = make_cases()
        cases[0]["date_filed"] = "soon"
        self.assertEqual(self.run_main(cases=cases)[0], 0)
        self.assertEqual(self.run_main("--strict", cases=cases)[0], 1)

    def test_refusal_and_http_errors_warn(self):
        env = {"SUPABASE_URL": "https://x.supabase.co", "SUPABASE_SERVICE_ROLE_KEY": "k"}
        with mock.patch.object(sync, "sync", side_effect=sync.SyncError("too many deletions")):
            code, out = self.run_main(env=env)
            self.assertEqual(code, 0)
            self.assertIn("too many deletions", out)
            self.assertEqual(self.run_main("--strict", env=env)[0], 1)
        with mock.patch.object(sync, "sync", side_effect=RuntimeError("connection refused")):
            self.assertEqual(self.run_main(env=env)[0], 0)


# ---------------------------------------------------------------------------
@unittest.skipUnless(DSN, "needs SUPABASE_TEST_DATABASE_URL for a local mirror_test database")
class RealPostgres(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.conn = database_for_tests(cls)

    def setUp(self):
        self.enterContext(self.conn.transaction(force_rollback=True))

    def one(self, query, params=()):
        return self.conn.execute(query, params).fetchone()

    def fails(self, query, error):
        with self.assertRaises(error):
            with self.conn.transaction():
                self.conn.execute(query)

    def sync_cases(self, cases, fraction=0.05):
        self.conn.execute("set role service_role")              # sync as Supabase's API role does
        try:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                ok = sync.sync(sync.build_rows(cases), PostgresStore(self.conn), fraction)
        finally:
            self.conn.execute("reset role")
        return ok, out.getvalue()

    def test_real_cases_json_syncs_and_rerun_changes_nothing(self):
        ok, out = self.sync_cases(REAL_CASES)
        self.assertTrue(ok, out)
        rows = sync.build_rows(REAL_CASES)
        for table in sync.TABLES:
            self.assertEqual(self.one(f"select count(*) from {table}")[0], len(rows[table]), table)
        before = self.one("select coalesce(max(row_id), 0) from rulings")
        ok, out = self.sync_cases(REAL_CASES)
        self.assertTrue(ok, out)
        self.assertIn("lists replaced for 0 case(s)", out)
        self.assertEqual(self.one("select coalesce(max(row_id), 0) from rulings"), before)

    def test_every_table_filled_rename_and_removal(self):
        cases = make_cases(4)
        self.assertTrue(self.sync_cases(cases)[0])
        changed = rename(cases, "case-0", "case-0-new")[:3]
        changed[1]["pending_motions"] = []
        ok, out = self.sync_cases(changed, fraction=0.5)
        self.assertTrue(ok, out)
        self.assertEqual(self.one("select count(*) from entries where case_id = 'case-0-new'")[0], 4)
        self.assertEqual(self.one("select count(*) from motions where case_id = 'case-1'")[0], 0)
        self.assertEqual(self.one("select count(*) from entries where case_id = 'case-3'")[0], 0)

    def test_public_can_read_but_never_write(self):
        self.sync_cases(make_cases(1))
        for role in ("anon", "authenticated"):
            with self.conn.transaction():
                self.conn.execute(f"set local role {role}")
                self.assertEqual(self.one("select count(*) from cases")[0], 1)
                self.assertGreater(self.one("select count(*) from activity_feed")[0], 0)
            for statement in ("insert into cases (id, name) values ('x', 'X')",
                              "update cases set name = 'X'", "delete from entries", "truncate motions",
                              "select replace_case_lists('case-0', '[]', '[]', '[]', '[]')"):
                with self.subTest(role=role, statement=statement):
                    with self.assertRaises(errors.InsufficientPrivilege):
                        with self.conn.transaction():
                            self.conn.execute(f"set local role {role}; {statement}")
            # RLS also hides writes that a policy would need: none exist.
            for privilege in ("truncate", "trigger", "references"):     # no privilege beyond reading
                with self.subTest(role=role, privilege=privilege):
                    self.assertFalse(self.one("select has_table_privilege(%s, 'public.motions', %s)",
                                              (role, privilege))[0])
            for check, args in (("has_function_privilege(%s, 'public.jsonb_array_text(jsonb)', 'execute')", ()),
                                ("has_sequence_privilege(%s, 'public.rulings_row_id_seq', 'update')", ()),
                                ("has_table_privilege(%s, 'public.activity_feed', 'trigger')", ())):
                with self.subTest(role=role, check=check):
                    self.assertFalse(self.one(f"select {check}", (role,))[0])
        self.assertTrue(self.one("select has_function_privilege('service_role', 'public.jsonb_array_text(jsonb)', 'execute')")[0])

    def test_search_words_keep_their_order(self):
        self.assertEqual(self.one("""select public.jsonb_array_text('["Z","A","Z","B"]')""")[0], "Z A Z B")
        self.assertIn("order by ord", self.one("select pg_get_functiondef('public.jsonb_array_text(jsonb)'::regprocedure)")[0])

    def test_cases_without_courtlistener_dockets(self):
        cases = make_cases()
        cases[0]["courtlistener_docket_id"] = cases[1]["courtlistener_docket_id"] = ""
        ok, out = self.sync_cases(cases)
        self.assertTrue(ok, out)
        self.assertEqual(self.one("select count(*) from cases where courtlistener_docket_id is null")[0], 2)

    def test_activity_feed_puts_undated_filings_last(self):
        cases = make_cases(1)
        cases[0]["docket_entries"].append({"entry_number": "9", "date": None, "raw_text": "MOTION to Dismiss"})
        self.assertTrue(self.sync_cases(cases)[0])
        dates = [r[0] for r in self.conn.execute("select date from activity_feed")]
        self.assertIsNone(dates[-1])
        self.assertTrue(all(d is not None for d in dates[:-1]))

    def test_list_replacement_is_all_or_nothing(self):
        self.sync_cases(make_cases(1))
        self.fails("select replace_case_lists('case-0', '[{\"description\": \"New\"}]', '[]', '[]', "
                   "'[{\"date\": \"not a date\"}]')", errors.InvalidDatetimeFormat)
        self.assertEqual(self.one("select description from rulings where case_id = 'case-0'")[0], "Order")

    def test_search(self):
        self.sync_cases(REAL_CASES)
        rows = self.conn.execute("select name from cases where search @@ websearch_to_tsquery('english', 'Anthropic') "
                                 "order by ts_rank(search, websearch_to_tsquery('english', 'Anthropic')) desc").fetchall()
        self.assertTrue(rows and "Anthropic" in rows[0][0])
        self.assertGreater(self.one("select count(*) from entries where search @@ websearch_to_tsquery('english', 'motion to dismiss')")[0], 0)


if __name__ == "__main__":
    unittest.main()
