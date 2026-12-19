"""Exercise the standalone tracker schema without touching the published data."""

import sqlite3
import unittest
from pathlib import Path


SCHEMA = (Path(__file__).resolve().parents[1] / "sqlite" / "schema.sql").read_text(encoding="utf-8")


class TrackerSchemaTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript(SCHEMA)
        self.db.execute("INSERT INTO cases (id, name) VALUES ('a', 'Example A'), ('b', 'Example B')")

    def test_entry_numbers_and_issue_slugs_are_unique_within_each_case(self):
        for table, column, value in (("entries", "entry_number", "007"), ("case_issues", "slug", "fair-use")):
            with self.subTest(table=table):
                insert = f"INSERT INTO {table} (case_id, {column}) VALUES (?, ?)"
                self.db.executemany(insert, [("a", value), ("b", value)])
                with self.assertRaises(sqlite3.IntegrityError):
                    self.db.execute(insert, ("a", value))
                rows = self.db.execute(f"SELECT {column} FROM {table} WHERE case_id = 'a'")
                self.assertEqual(rows.fetchone(), (value,))

    def test_children_reference_cases(self):
        for table in ("entries", "rulings", "claims", "case_issues", "events", "motions"):
            with self.subTest(table=table):
                keys = self.db.execute(f"PRAGMA foreign_key_list({table})")
                self.assertEqual([row[2:5] for row in keys], [("cases", "case_id", "id")])
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO entries (case_id, entry_number) VALUES ('missing', '1')")

    def test_reapplying_schema_preserves_rows_and_search(self):
        self.db.executescript("""
            INSERT INTO rulings (case_id, description) VALUES ('a', 'Order');
            INSERT INTO claims (case_id, family, status) VALUES ('a', 'copyright', 'pending');
            INSERT INTO events (case_id, kind, date) VALUES ('a', 'hearing', '2026-12-01');
            INSERT INTO motions (case_id, entry_number, motion) VALUES ('a', '8', 'dismiss');
            INSERT INTO entries (case_id, entry_number, headline) VALUES ('a', '8', 'Motion to dismiss');
            INSERT INTO search_fts (title, case_id, kind, ref)
                SELECT headline, case_id, 'entry', entry_number FROM entries;
        """)
        self.db.executescript(SCHEMA)
        for table in ("rulings", "claims", "events", "motions"):
            self.assertEqual(self.db.execute(f"SELECT case_id FROM {table}").fetchall(), [("a",)])
        hits = self.db.execute("SELECT case_id, ref FROM search_fts WHERE search_fts MATCH 'motions'")
        self.assertEqual(hits.fetchall(), [("a", "8")])
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(self.db.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
