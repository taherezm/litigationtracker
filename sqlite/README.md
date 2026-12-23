# Litigation tracker SQLite schema

[schema.sql](schema.sql) creates the seven tables used by the Sidebar build and
its SQLite full-text index. The scheduled pipeline still writes `data/cases.json`
and `data/updates.json`. The [Supabase mirror](../supabase/README.md) and the local builder use
the same row mapping. Both leave the source JSON intact.

## Create a local database

From the repository root, use Python with SQLite FTS5 enabled. The builder
replaces the local snapshot after a successful import.

```sh
python -m scripts.db.build_sqlite
sqlite3 -readonly build/tracker.db 'PRAGMA integrity_check; PRAGMA foreign_key_check;'
sqlite3 -readonly build/tracker.db 'SELECT count(*) FROM entries;'
```

To work with an empty database instead, apply only the schema.

```sh
sqlite3 -bail tracker.db < sqlite/schema.sql
sqlite3 tracker.db 'PRAGMA integrity_check; PRAGMA foreign_key_check;'
```

The checks should print `ok` and no foreign key violations. Run
`PRAGMA foreign_keys = ON;` on each new connection before writing.
Reapplying the schema keeps existing rows and does not migrate older layouts.

## Map the seven tables to Supabase

Keep the table and column names. Load `cases` first. Each child table links
`case_id` to `cases.id`, the stable case slug. Keep identifiers as text,
including `entry_number` and `courtlistener_docket_id`.

| Table | Primary key | Source within each object in `data/cases.json` |
| --- | --- | --- |
| `cases` | `id` | Case metadata, parties, summary, brief and counts |
| `entries` | `case_id, entry_number` | `docket_entries[]`, including routine entries |
| `rulings` | None | `key_rulings[]` |
| `claims` | None | `claim_ledger[]` with status, date and basis |
| `case_issues` | `case_id, slug` | One row per distinct issue slug in `issues[]` |
| `events` | None | `upcoming[]` |
| `motions` | None | `pending_motions[]` |

Use the primary keys above for upserts. For tables without a primary key,
replace a case's rows in a transaction when refreshing that case. This also
clears stale rows when the new list is empty. Never use `entry_number` alone
to identify an entry across cases.

| SQLite columns | PostgreSQL type |
| --- | --- |
| `cases.judges`, `cases.claims`, `cases.claim_families`, `cases.issues`, `entries.issues` | `jsonb` arrays. Decode the JSON text once. |
| `cases.date_filed`, `cases.last_activity`, `cases.next_event_date`, `cases.discovered_date`, `cases.last_updated`, `claims.as_of` and all columns named `date` | `date` from `YYYY-MM-DD`. Use `NULL` for missing dates. |
| `entries.has_document_text` | `boolean` from 0 or 1 |
| `cases.entry_count`, `cases.substantive_count`, `cases.ruling_count`, `cases.pending_motion_count` | `integer` |
| Remaining data columns | `text` |

## Reading a snapshot

- `cases.claims` holds the original claim labels. The separate `claims` table
  holds the annotated ledger. Snapshots without the optional Sidebar annotations
  can have empty `claims`, `case_issues`, `events` and `motions` tables.
- `cases.posture` comes from `procedural_posture`, `cases.summary` from
  `plain_language_summary`, and `entries.what_happened` falls back to the
  docket entry's `summary`. The separate `updates.json` feed can repeat entries
  already in the docket. Import each docket entry once from `cases.json`.
- Only SQLite uses `search_fts` and its `search_fts_*` internal tables. The
  Sidebar builder indexes each case and every non-routine entry. SQL inserts
  into the data tables alone leave the index unchanged. In PostgreSQL, generate
  search vectors from `cases` and `entries` and exclude search fields from writes.
