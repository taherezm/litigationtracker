-- Litigation tracker | SQLite with FTS5
-- From the repository root: sqlite3 -bail tracker.db < sqlite/schema.sql
-- Table definitions follow the Sidebar builder. See README.md in this
-- directory for the JSON sources and Supabase column types.

-- Enable this on each connection that writes to the database.
PRAGMA foreign_keys = ON;
BEGIN;

CREATE TABLE IF NOT EXISTS cases (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    court TEXT,
    court_short TEXT,
    court_slug TEXT,
    docket_number TEXT,
    courtlistener_docket_id TEXT,
    courtlistener_url TEXT,
    date_filed TEXT,
    status TEXT,
    posture TEXT,
    plaintiff TEXT,
    defendant TEXT,
    defendant_key TEXT,
    judges TEXT,
    claims TEXT,
    claim_families TEXT,
    issues TEXT,
    category TEXT,
    dispute TEXT,
    where_it_stands TEXT,
    stakes TEXT,
    watch_for TEXT,
    unknowns TEXT,
    ai_system TEXT,
    works_at_issue TEXT,
    brief_source TEXT,
    summary TEXT,
    last_activity TEXT,
    entry_count INTEGER,
    substantive_count INTEGER,
    ruling_count INTEGER,
    pending_motion_count INTEGER,
    next_event_date TEXT,
    next_event_label TEXT,
    discovered_date TEXT,
    last_updated TEXT
);

CREATE TABLE IF NOT EXISTS entries (
    case_id TEXT NOT NULL REFERENCES cases(id),
    entry_number TEXT NOT NULL,
    date TEXT,
    tier TEXT,
    headline TEXT,
    what_happened TEXT,
    why_it_matters TEXT,
    next_step TEXT,
    outcome TEXT,
    significance TEXT,
    issues TEXT,
    source TEXT,
    raw_text TEXT,
    has_document_text INTEGER,
    PRIMARY KEY (case_id, entry_number)
);

CREATE TABLE IF NOT EXISTS rulings (
    case_id TEXT REFERENCES cases(id),
    date TEXT,
    description TEXT,
    summary TEXT
);

CREATE TABLE IF NOT EXISTS claims (
    case_id TEXT REFERENCES cases(id),
    family TEXT,
    label TEXT,
    status TEXT,
    as_of TEXT,
    basis TEXT
);

CREATE TABLE IF NOT EXISTS case_issues (
    case_id TEXT REFERENCES cases(id),
    slug TEXT,
    PRIMARY KEY (case_id, slug)
);

CREATE TABLE IF NOT EXISTS events (
    case_id TEXT REFERENCES cases(id),
    kind TEXT,
    label TEXT,
    date TEXT,
    entry_number TEXT
);

CREATE TABLE IF NOT EXISTS motions (
    case_id TEXT REFERENCES cases(id),
    entry_number TEXT,
    date TEXT,
    motion TEXT,
    label TEXT,
    text TEXT
);

CREATE INDEX IF NOT EXISTS entries_date ON entries(date);
CREATE INDEX IF NOT EXISTS entries_case ON entries(case_id, date);
CREATE INDEX IF NOT EXISTS events_date ON events(date);

-- The builder inserts one row per case and one per non-routine entry.
-- Keep the column order for bm25 weights (10, 4, 2, 1). Only SQLite uses FTS5.
CREATE VIRTUAL TABLE IF NOT EXISTS search_fts USING fts5(
    title, parties, analysis, body,
    case_id UNINDEXED, kind UNINDEXED, ref UNINDEXED,
    tokenize = 'porter unicode61'
);

COMMIT;
