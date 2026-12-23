"""Stand-ins for the Supabase client used by tests/test_supabase_mirror.py.

Both have the same five methods as scripts.db.sync_supabase.Supabase:
select, upsert, update, delete, replace_lists.

* MemoryStore keeps the tables in memory and behaves like the Postgres schema
  (keys, cascades, an all-or-nothing replace_case_lists).
* PostgresStore runs the same calls as SQL on a real Postgres, returning rows
  the way Supabase's API does (JSON: dates as "YYYY-MM-DD" strings, jsonb as lists).
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path

DSN = os.environ.get("SUPABASE_TEST_DATABASE_URL", "")
if DSN:
    import psycopg
    from psycopg import errors
else:
    errors = None

ROOT = Path(__file__).resolve().parents[1]


def database_for_tests(test_class):
    """Test in an empty local database. All DDL, roles and data roll back together."""
    from psycopg.conninfo import conninfo_to_dict
    params = conninfo_to_dict(DSN)
    host = params.get("host", "")
    local = host in ("localhost", "127.0.0.1", "::1") or Path(host).is_absolute()
    if (not local or params.get("dbname") != "mirror_test" or params.get("hostaddr") or params.get("service")
            or "," in host or os.environ.get("PGHOSTADDR") or os.environ.get("PGSERVICE")):
        raise RuntimeError("Use an isolated local Postgres cluster with an empty mirror_test database.")
    conn = psycopg.connect(DSN)
    test_class.addClassCleanup(conn.close)
    test_class.addClassCleanup(conn.rollback)
    if (conn.execute("select current_database()").fetchone()[0] != "mirror_test"
            or conn.execute("select 1 from pg_class where relnamespace = 'public'::regnamespace").fetchone()
            or conn.execute("select 1 from pg_proc where pronamespace = 'public'::regnamespace").fetchone()):
        raise RuntimeError("Expected an empty mirror_test database.")
    # Require a fresh cluster. Never alter an existing role or drop a schema.
    conn.execute("create role anon nologin; create role authenticated nologin; create role service_role nologin bypassrls")
    conn.execute("alter default privileges in schema public grant all on tables to anon, authenticated")
    conn.execute("alter default privileges in schema public grant all on sequences to anon, authenticated")
    conn.execute("alter default privileges revoke execute on functions from public")
    conn.execute("alter default privileges grant execute on functions to anon, authenticated")
    schema = (ROOT / "supabase" / "schema.sql").read_text(encoding="utf-8")
    conn.execute(schema)
    conn.execute(schema)
    return conn


TABLES = ("cases", "entries", "rulings", "claims", "case_issues", "events", "motions")
LISTS = ("rulings", "claims", "events", "motions")


class MemoryStore:
    def __init__(self):
        self.tables = {t: [] for t in TABLES}
        self.writes = 0
        self.next_row_id = 1
        self.fail_lists_for: set[str] = set()
        self.calls: list[str] = []

    def snapshot(self) -> str:
        return json.dumps(self.tables, sort_keys=True)

    def select(self, table, columns, order):
        rows = self.tables[table]
        for column in reversed(list(order)):
            rows = sorted(rows, key=lambda r: (r.get(column) is None, r.get(column)))
        return [{c: copy.deepcopy(r.get(c)) for c in columns} for r in rows]

    def upsert(self, table, rows, conflict, batch=500):
        self.writes += 1
        self.calls.append(f"upsert {table}")
        keys = tuple(conflict)
        ids = {c["id"] for c in self.tables["cases"]}
        for new in copy.deepcopy(rows):
            if table != "cases" and new["case_id"] not in ids:
                raise RuntimeError("foreign key violation")
            found = next((r for r in self.tables[table] if all(r[k] == new[k] for k in keys)), None)
            if found:
                found.update(new)
            else:
                self.tables[table].append(new)

    def update(self, table, values, match):
        self.writes += 1
        self.calls.append(f"update {table}")
        for row in self.tables[table]:
            if all(row.get(k) == v for k, v in match.items()):
                old = row.get("id")
                row.update(values)
                if table == "cases" and "id" in values:               # on update cascade
                    for child in TABLES[1:]:
                        for r in self.tables[child]:
                            if r["case_id"] == old:
                                r["case_id"] = row["id"]

    def delete(self, table, match, column, values):
        self.writes += 1
        self.calls.append(f"delete {table}")
        hit = lambda r: all(r.get(k) == v for k, v in match.items()) and r.get(column) in set(values)
        gone = [r for r in self.tables[table] if hit(r)]
        self.tables[table] = [r for r in self.tables[table] if not hit(r)]
        if table == "cases":                                          # on delete cascade
            ids = {r["id"] for r in gone}
            for child in TABLES[1:]:
                self.tables[child] = [r for r in self.tables[child] if r["case_id"] not in ids]

    def replace_lists(self, case_id, lists):
        if case_id in self.fail_lists_for:                            # the transaction rolls back
            raise RuntimeError("simulated failure inside replace_case_lists")
        self.writes += 1
        self.calls.append(f"replace_lists {case_id}")
        for table in LISTS:
            self.tables[table] = [r for r in self.tables[table] if r["case_id"] != case_id]
            for item in lists[table]:
                self.tables[table].append({"row_id": self.next_row_id, "case_id": case_id, **item})
                self.next_row_id += 1


class PostgresStore:
    def __init__(self, conn):
        from psycopg import sql
        from psycopg.types.json import Jsonb
        self.conn, self.sql, self.Jsonb = conn, sql, Jsonb

    def _ident(self, names):
        return self.sql.SQL(", ").join(self.sql.Identifier(n) for n in names)

    def select(self, table, columns, order):
        q = self.sql.SQL("select to_jsonb(t) from (select {} from {} order by {}) t").format(
            self._ident(columns), self.sql.Identifier(table), self._ident(order))
        return [r[0] for r in self.conn.execute(q).fetchall()]

    def upsert(self, table, rows, conflict, batch=500):
        if not rows:
            return
        cols = list(rows[0])
        others = [c for c in cols if c not in conflict]
        action = (self.sql.SQL("do update set ") + self.sql.SQL(", ").join(
            self.sql.SQL("{0} = excluded.{0}").format(self.sql.Identifier(c)) for c in others)) \
            if others else self.sql.SQL("do nothing")
        q = self.sql.SQL("insert into {t} ({c}) select {c} from jsonb_populate_recordset(null::{t}, %s) "
                         "on conflict ({k}) {a}").format(
            t=self.sql.Identifier(table), c=self._ident(cols), k=self._ident(conflict), a=action)
        with self.conn.transaction():
            self.conn.execute(q, [self.Jsonb(rows)])

    def update(self, table, values, match):
        sets = self.sql.SQL(", ").join(self.sql.SQL("{} = %s").format(self.sql.Identifier(c)) for c in values)
        where = self.sql.SQL(" and ").join(self.sql.SQL("{} = %s").format(self.sql.Identifier(c)) for c in match)
        with self.conn.transaction():
            self.conn.execute(self.sql.SQL("update {} set {} where {}").format(self.sql.Identifier(table), sets, where),
                              list(values.values()) + list(match.values()))

    def delete(self, table, match, column, values):
        parts = [self.sql.SQL("{} = %s").format(self.sql.Identifier(c)) for c in match]
        parts.append(self.sql.SQL("{} = any(%s)").format(self.sql.Identifier(column)))
        with self.conn.transaction():
            self.conn.execute(self.sql.SQL("delete from {} where {}").format(
                self.sql.Identifier(table), self.sql.SQL(" and ").join(parts)), list(match.values()) + [list(values)])

    def replace_lists(self, case_id, lists):
        with self.conn.transaction():
            self.conn.execute("select replace_case_lists(%s, %s, %s, %s, %s)",
                              [case_id] + [self.Jsonb(lists[t]) for t in LISTS])
