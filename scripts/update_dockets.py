#!/usr/bin/env python3
"""Pull new docket entries for active AI/IP cases."""

from __future__ import annotations

import html
import json
import os
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

try:
    from scripts.cl_client import CourtListenerClient, RateLimitExceeded
except ImportError:  # pragma: no cover - direct script execution
    from cl_client import CourtListenerClient, RateLimitExceeded  # type: ignore


BASE_DIR = Path(__file__).resolve().parents[1]
DATA_DIR = BASE_DIR / "data"
CASES_PATH = DATA_DIR / "cases.json"
UPDATES_PATH = DATA_DIR / "updates.json"
LAST_RUN_PATH = DATA_DIR / "last_run.json"
COURTLISTENER_BASE = "https://www.courtlistener.com"
DOCKET_ENTRIES_URL = f"{COURTLISTENER_BASE}/api/rest/v4/docket-entries/"
COURTLISTENER_SEARCH_URL = f"{COURTLISTENER_BASE}/api/rest/v4/search/"
DEFAULT_MAX_SUMMARIES_PER_RUN = 100
DOCKET_REFETCH_OVERLAP_DAYS = 2
CHANGE_DETECTION_CHUNK_SIZE = 20

def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except json.JSONDecodeError:
        return default


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    tmp.replace(path)


def clean_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        value = " ".join(clean_text(item) for item in value)
    elif isinstance(value, dict):
        value = " ".join(clean_text(item) for item in value.values())
    text = html.unescape(str(value))
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def max_summaries_per_run() -> int:
    value = (os.environ.get("MAX_SUMMARIES_PER_RUN") or "").strip()
    if not value:
        return DEFAULT_MAX_SUMMARIES_PER_RUN
    try:
        parsed = int(value)
    except ValueError:
        print(
            f"Warning: invalid MAX_SUMMARIES_PER_RUN={value!r}; "
            f"using {DEFAULT_MAX_SUMMARIES_PER_RUN}."
        )
        return DEFAULT_MAX_SUMMARIES_PER_RUN
    if parsed < 1:
        print(
            f"Warning: MAX_SUMMARIES_PER_RUN must be positive; "
            f"using {DEFAULT_MAX_SUMMARIES_PER_RUN}."
        )
        return DEFAULT_MAX_SUMMARIES_PER_RUN
    return parsed


def first_value(data: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        value = data.get(key)
        if value not in (None, "", []):
            return value
    return ""


def normalize_entry_number(entry: dict[str, Any]) -> str:
    value = first_value(entry, ("entry_number", "entryNumber", "number", "id"))
    return clean_text(value)


def entry_date(entry: dict[str, Any]) -> str:
    return clean_text(first_value(entry, ("date_filed", "dateFiled", "date_entered", "dateEntered", "date")))


def entry_text(entry: dict[str, Any]) -> str:
    raw = clean_text(first_value(entry, ("description", "entry_text", "entryText", "text", "short_description")))
    # Mailing receipts repeat earlier events and can include home addresses.
    if re.match(r"^\**document mailed\b.*\bplaced in U\.S\. mail\b", raw, re.I):
        return ""
    return raw


def fetch_new_entries(
    client: CourtListenerClient,
    docket_id: str,
    since_date: str,
    existing_numbers: set[str],
    budget: int,
) -> tuple[list[dict[str, Any]], bool, bool]:
    """Fetch publishable docket entries newer than since_date that are not yet tracked.

    Returns (new_entries, fully_fetched, rate_limited). Pagination stops once
    `budget` new entries are collected so one backlogged docket cannot consume
    the whole run's API quota; the case checkpoint must not advance unless
    fully_fetched is True.
    """
    params: dict[str, Any] | None = {
        "docket": docket_id,
        "order_by": "-entry_number",
        "page_size": 50,
    }
    if since_date:
        params["date_filed__gte"] = since_date
    new_entries: list[dict[str, Any]] = []
    seen_numbers: set[str] = set()
    next_url = DOCKET_ENTRIES_URL
    seen_urls: set[str] = set()
    while next_url:
        if next_url in seen_urls:
            raise ValueError("CourtListener returned a repeated page")
        seen_urls.add(next_url)
        try:
            data = client.get_json(next_url, params=params)
        except RateLimitExceeded as exc:
            print(f"Warning: stopped docket update after CourtListener rate limit: {docket_id} ({exc})")
            return new_entries, False, True
        results = data.get("results")
        if not isinstance(results, list):
            raise ValueError("CourtListener docket response is missing results")
        if results:
            for item in results:
                if not isinstance(item, dict):
                    continue
                number = normalize_entry_number(item)
                if not number or number in existing_numbers or number in seen_numbers:
                    continue
                if not entry_text(item):
                    continue
                if len(new_entries) >= budget:
                    return new_entries, False, False
                seen_numbers.add(number)
                new_entries.append(item)
        next_value = clean_text(data.get("next"))
        if next_value.startswith("/"):
            next_url = f"{COURTLISTENER_BASE}{next_value}"
        else:
            next_url = next_value
        params = None
    return new_entries, True, False


def recent_docket_ids(client: CourtListenerClient, cases: list[dict[str, Any]], today: date) -> set[str]:
    """Use indexed RECAP activity only for priority. Never advance a checkpoint here."""
    ids = [str(case["courtlistener_docket_id"]) for case in cases]
    result = set()
    floor = (today - timedelta(days=1)).isoformat()
    # Type r groups documents by docket. Take only one page per group to
    # leave room in the shared budget for direct reads and new-case discovery.
    for start in range(0, len(ids), CHANGE_DETECTION_CHUNK_SIZE):
        chunk = ids[start:start + CHANGE_DETECTION_CHUNK_SIZE]
        params = {"type": "r", "page_size": 20,
                  "q": f"docket_id:({' OR '.join(chunk)}) AND entry_date_filed:[{floor} TO *]"}
        try:
            data = client.get_json(COURTLISTENER_SEARCH_URL, params=params)
        except RateLimitExceeded:
            raise
        except Exception as exc:
            print(f"Warning: recent activity lookup unavailable ({type(exc).__name__}). Using direct polling.")
            break
        rows = data.get("results") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            print("Warning: unexpected activity lookup response. Using direct polling.")
            break
        for row in rows:
            if isinstance(row, dict):
                docket_id = clean_text(first_value(row, ("docket_id", "docketId", "docket")))
                if docket_id in chunk:
                    result.add(docket_id)
    return result


def daily_batch(cases, recent, limit, since):
    """Reserve half the batch for the oldest checkpoints, even on a busy day."""
    oldest = sorted(cases, key=lambda case: case_since_date(case, since))
    if not limit or len(oldest) <= limit:
        return oldest
    priority = [c for c in oldest if c.get("docket_backlog") or str(c["courtlistener_docket_id"]) in recent]
    first = priority[:limit // 2]
    selected = {str(c["courtlistener_docket_id"]) for c in first}
    rest = [c for c in oldest if str(c["courtlistener_docket_id"]) not in selected]
    return (first + rest)[:limit]


def last_run_date(last_run: dict[str, Any]) -> str:
    value = clean_text(last_run.get("docket_last_run_date")) or clean_text(last_run.get("last_run_date"))
    if value:
        return value
    return (utc_now().date() - timedelta(days=5)).isoformat()


def parse_iso_date(value: Any) -> date | None:
    try:
        return datetime.strptime(clean_text(value), "%Y-%m-%d").date()
    except ValueError:
        return None


def case_since_date(case: dict[str, Any], global_since: str) -> str:
    checked = parse_iso_date(case.get("docket_last_checked"))
    if checked:
        return (checked - timedelta(days=DOCKET_REFETCH_OVERLAP_DAYS)).isoformat()
    if case.get("docket_backlog"):
        # A partial first read has no safe lower bound. Transferred entries
        # can predate the receiving court's filing date.
        return ""
    entries = [entry for entry in case.get("docket_entries", []) if isinstance(entry, dict)]
    if entries:
        return global_since
    return clean_text(case.get("date_filed")) or global_since


def seed_missing_case_checkpoints(cases: list[dict[str, Any]], since: str) -> None:
    for case in cases:
        if (not case.get("docket_backlog") and not parse_iso_date(case.get("docket_last_checked"))
                and case.get("docket_entries")):
            case["docket_last_checked"] = since


def main() -> None:
    load_dotenv()
    cases = load_json(CASES_PATH, [])
    updates = load_json(UPDATES_PATH, [])
    last_run = load_json(LAST_RUN_PATH, {})

    if not isinstance(cases, list):
        cases = []
    if not isinstance(updates, list):
        updates = []
    if not isinstance(last_run, dict):
        last_run = {}

    pollable_cases = [
        case
        for case in cases
        if (case.get("status") != "resolved" or case.get("docket_backlog"))
        and clean_text(case.get("courtlistener_docket_id"))
    ]
    last_run["docket_rotation_remaining"] = 0
    last_run["dockets_checked"] = 0
    if not pollable_cases:
        last_run["entries_updated"] = 0
        last_run["docket_update_complete"] = True
        last_run["docket_entry_cap_reached"] = False
        last_run["summaries_deferred"] = 0
        last_run["max_summaries_per_run"] = max_summaries_per_run()
        write_json(LAST_RUN_PATH, last_run)
        print("Updated 0 entries across 0 cases.")
        return

    api_key = (os.environ.get("COURTLISTENER_API_KEY") or "").strip()
    if not api_key:
        raise SystemExit("Missing required environment variable: COURTLISTENER_API_KEY")

    client = CourtListenerClient(api_key)
    since = last_run_date(last_run)
    seed_missing_case_checkpoints(pollable_cases, since)
    summary_cap = max_summaries_per_run()
    new_updates: list[dict[str, Any]] = []
    changed_case_count = 0
    docket_update_complete = True
    courtlistener_rate_limited = False
    docket_entry_cap_reached = False
    now = utc_now().replace(microsecond=0).isoformat().replace("+00:00", "Z")
    today = utc_now().date().isoformat()

    # A rolling daily quota is shared with discovery. Even if RECAP has no
    # indexed documents for a case, it stays in the oldest-first rotation.
    limit = max(0, int(os.environ.get("MAX_DIRECT_DOCKETS") or 0))
    total = len(pollable_cases)
    recent = set()
    if limit and total > limit:
        try:
            recent = recent_docket_ids(client, pollable_cases, utc_now().date())
        except RateLimitExceeded:
            courtlistener_rate_limited = True
            docket_update_complete = False
            pollable_cases = []
    pollable_cases = daily_batch(pollable_cases, recent, limit, since)
    remaining = total - len(pollable_cases)
    if remaining:
        docket_update_complete = False
        last_run["docket_rotation_remaining"] = remaining
        print(f"Indexed activity on {len(recent)} dockets. Checking {len(pollable_cases)} of {total} directly.")

    for case in pollable_cases:
        budget = summary_cap - len(new_updates)
        if budget <= 0:
            docket_update_complete = False
            docket_entry_cap_reached = True
            break
        docket_id = clean_text(case.get("courtlistener_docket_id"))
        existing_numbers = {
            clean_text(entry.get("entry_number"))
            for entry in case.get("docket_entries", [])
            if isinstance(entry, dict) and clean_text(entry.get("entry_number"))
        }
        fetched_entries, fully_fetched, rate_limited = fetch_new_entries(
            client, docket_id, case_since_date(case, since), existing_numbers, budget
        )
        case_new_entries = 0
        for raw_entry in fetched_entries:
            number = normalize_entry_number(raw_entry)
            raw_text = entry_text(raw_entry)
            new_entry = {
                "entry_number": number,
                "date": entry_date(raw_entry),
                "raw_text": raw_text,
                "summary": None,
                "significance": None,
            }
            if raw_entry.get("id"):
                new_entry["courtlistener_entry_id"] = str(raw_entry["id"])
            if not first_value(raw_entry, ("entry_number", "entryNumber", "number")):
                new_entry["unnumbered"] = True
            case.setdefault("docket_entries", []).append(new_entry)
            case_new_entries += 1
            new_updates.append(
                {
                    "case_id": case.get("id"),
                    "case_name": case.get("name"),
                    "entry_date": new_entry["date"],
                    "summary": None,
                    "significance": None,
                    "entry_number": number,
                    "logged_at": now,
                }
            )
        if case_new_entries:
            changed_case_count += 1
        # Do not let a closure on the newest page strand older pages behind a cap.
        if fully_fetched:
            case.pop("docket_backlog", None)
        else:
            case["docket_backlog"] = True
        if rate_limited:
            docket_update_complete = False
            courtlistener_rate_limited = True
            break
        if fully_fetched:
            case["docket_last_checked"] = today
            last_run["dockets_checked"] += 1
        else:
            docket_update_complete = False
            docket_entry_cap_reached = True
            break

    updates = new_updates + updates
    write_json(CASES_PATH, cases)
    write_json(UPDATES_PATH, updates)

    last_run["entries_updated"] = len(new_updates)
    last_run["docket_update_complete"] = docket_update_complete
    last_run["courtlistener_rate_limited"] = bool(last_run.get("courtlistener_rate_limited")) or courtlistener_rate_limited
    last_run["docket_entry_cap_reached"] = docket_entry_cap_reached
    last_run["summaries_deferred"] = 0
    last_run["max_summaries_per_run"] = summary_cap
    write_json(LAST_RUN_PATH, last_run)

    if docket_entry_cap_reached:
        print(
            f"Warning: summary cap reached at {summary_cap}; "
            "remaining dockets resume from their saved checkpoints on the next pass."
        )
    print(f"Completed {last_run['dockets_checked']} direct docket checks.")
    print(f"Updated {len(new_updates)} entries across {changed_case_count} cases.")


if __name__ == "__main__":
    main()
