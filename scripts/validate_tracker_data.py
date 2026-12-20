#!/usr/bin/env python3
"""Validate generated tracker data before publication."""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

try:
    from scripts import briefs, case_transfers
    from scripts.case_intelligence import summary_boilerplate_fingerprint, validate_case_summary
except ModuleNotFoundError:  # pragma: no cover - supports direct script execution.
    import briefs
    import case_transfers
    from case_intelligence import summary_boilerplate_fingerprint, validate_case_summary  # type: ignore


BASE_DIR = Path(__file__).resolve().parents[1]
DATA_DIR = BASE_DIR / "data"
CASES_PATH = DATA_DIR / "cases.json"
UPDATES_PATH = DATA_DIR / "updates.json"
LAST_RUN_PATH = DATA_DIR / "last_run.json"
EMPTY_ENTRY_SUMMARY_MARKERS = (
    "no docket entry text",
    "no entry text",
    "cannot summarize",
    "unable to summarize",
    "courtlistener recorded docket activity",
)
ALLOWED_CASE_STATUSES = {"active", "stayed", "resolved"}
DEFAULT_MAX_DISCOVERY_STALENESS_DAYS = 2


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


def normalize_sentence(sentence: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", sentence.lower()).strip()


def repeated_summary_text(value: Any) -> bool:
    text = clean_text(value)
    sentences = [sentence.strip() for sentence in re.findall(r"[^.!?]+(?:[.!?]+|$)", text) if clean_text(sentence)]
    if len(sentences) < 2:
        return False

    normalized = [normalize_sentence(sentence) for sentence in sentences]
    for left, right in zip(normalized, normalized[1:]):
        if left and left == right:
            return True

    for block_size in range(1, (len(normalized) // 2) + 1):
        if len(normalized) % block_size != 0:
            continue
        block = normalized[:block_size]
        if block and normalized == block * (len(normalized) // block_size):
            return True
    return False


def empty_entry_placeholder_summary(value: Any) -> bool:
    text = clean_text(value).lower()
    return bool(text) and any(marker in text for marker in EMPTY_ENTRY_SUMMARY_MARKERS)


def load_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def validate_cases(cases: Any) -> list[str]:
    errors: list[str] = []
    if not isinstance(cases, list):
        return ["cases.json must contain a list."]

    transfers = case_transfers.verified_transfers(cases)
    seen_ids: set[str] = set()
    seen_dockets: set[tuple[str, str]] = set()
    summary_fingerprints: dict[str, list[str]] = {}
    for index, case in enumerate(cases):
        if not isinstance(case, dict):
            errors.append(f"cases[{index}] must be an object.")
            continue

        label = clean_text(case.get("name")) or f"cases[{index}]"
        if case.get("case_transfer") != transfers.get(str(case.get("courtlistener_docket_id"))):
            errors.append(f"{label}: stale or unsupported case_transfer.")
        if "tags" in case:
            errors.append(f"{label}: tags field must not be published.")

        case_id = clean_text(case.get("id"))
        if not case_id:
            errors.append(f"{label}: missing id.")
        elif case_id in seen_ids:
            errors.append(f"{label}: duplicate case id {case_id}.")
        seen_ids.add(case_id)

        status = clean_text(case.get("status")) or "active"
        if status not in ALLOWED_CASE_STATUSES:
            errors.append(
                f"{label}: unsupported status {status!r}; expected one of {sorted(ALLOWED_CASE_STATUSES)}."
            )

        court = clean_text(case.get("court"))
        docket_number = clean_text(case.get("docket_number"))
        docket_key = (court, docket_number)
        if docket_number and docket_key in seen_dockets:
            errors.append(f"{label}: duplicate docket number {docket_number} in {court or 'unknown court'}.")
        seen_dockets.add(docket_key)

        errors.extend(f"{label}: {message}" for message in briefs.errors(case))
        errors.extend(validate_case_summary(case))
        summary_text = clean_text(case.get("plain_language_summary")).lower()
        fingerprint = summary_boilerplate_fingerprint(case)
        if fingerprint and "available parsed materials do not yet identify" not in summary_text:
            summary_fingerprints.setdefault(fingerprint, []).append(label)

        for entry in case.get("docket_entries", []):
            if not isinstance(entry, dict):
                continue
            entry_number = clean_text(entry.get("entry_number")) or "unknown"
            if not clean_text(entry.get("raw_text")):
                errors.append(f"{label} entry {entry_number}: empty raw_text entries must not be published.")
            if not clean_text(entry.get("summary")):
                errors.append(f"{label} entry {entry_number}: missing public summary.")
            if repeated_summary_text(entry.get("summary")):
                errors.append(f"{label} entry {entry_number}: summary repeats the same sentence block.")
            if empty_entry_placeholder_summary(entry.get("summary")):
                errors.append(f"{label} entry {entry_number}: summary exposes missing docket text.")

        for ruling in case.get("key_rulings", []):
            if isinstance(ruling, dict) and repeated_summary_text(ruling.get("summary")):
                ruling_date = clean_text(ruling.get("date")) or "unknown date"
                errors.append(f"{label} ruling {ruling_date}: summary repeats the same sentence block.")

    for fingerprint, labels in summary_fingerprints.items():
        if len(labels) >= 4 and len(fingerprint) > 80:
            sample = ", ".join(labels[:4])
            errors.append(f"case summaries are effectively identical across {len(labels)} cases: {sample}.")

    return errors


def validate_updates(updates: Any) -> list[str]:
    errors: list[str] = []
    if not isinstance(updates, list):
        return ["updates.json must contain a list."]

    for index, update in enumerate(updates):
        if not isinstance(update, dict):
            errors.append(f"updates[{index}] must be an object.")
            continue
        if not clean_text(update.get("summary")):
            case_name = clean_text(update.get("case_name")) or f"updates[{index}]"
            entry_number = clean_text(update.get("entry_number")) or "unknown"
            errors.append(f"{case_name} update {entry_number}: missing public summary.")
        if repeated_summary_text(update.get("summary")):
            case_name = clean_text(update.get("case_name")) or f"updates[{index}]"
            entry_number = clean_text(update.get("entry_number")) or "unknown"
            errors.append(f"{case_name} update {entry_number}: summary repeats the same sentence block.")
        if empty_entry_placeholder_summary(update.get("summary")):
            case_name = clean_text(update.get("case_name")) or f"updates[{index}]"
            entry_number = clean_text(update.get("entry_number")) or "unknown"
            errors.append(f"{case_name} update {entry_number}: summary exposes missing docket text.")
    return errors


def emit_warning(message: str) -> None:
    if os.environ.get("GITHUB_ACTIONS"):
        print(f"::warning::{message}", file=sys.stderr)
    else:
        print(f"Warning: {message}", file=sys.stderr)


def parse_iso_date(value: Any) -> date | None:
    text = clean_text(value)
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def max_discovery_staleness_days() -> int:
    raw = clean_text(os.environ.get("MAX_DISCOVERY_STALENESS_DAYS"))
    try:
        return max(0, int(raw))
    except ValueError:
        return DEFAULT_MAX_DISCOVERY_STALENESS_DAYS


def discovery_progress(last_run: dict[str, Any]) -> str:
    completed = clean_text(last_run.get("discovery_queries_completed")) or "0"
    total = clean_text(last_run.get("discovery_queries_total")) or "unknown"
    phase = clean_text(last_run.get("discovery_phase")) or "unknown"
    return f"phase {phase}, queries {completed}/{total}"


def validate_pipeline_state(
    last_run: Any,
    *,
    enforce_freshness: bool = False,
    today: date | None = None,
    max_staleness_days: int | None = None,
) -> list[str]:
    errors: list[str] = []
    if not isinstance(last_run, dict):
        return ["last_run.json must contain an object."]
    if last_run.get("courtlistener_rate_limited"):
        message = "CourtListener rate-limited this run; valid fetched data will publish and the missed window will be retried."
        emit_warning(message)
    if last_run.get("discovery_candidate_cap_reached"):
        message = (
            "Discovery candidate cap reached; processed candidates will publish, "
            "while the checkpoint stays fixed and the saved cursor retries the interrupted query or RSS page."
        )
        emit_warning(message)
    if last_run.get("docket_entry_cap_reached"):
        deferred = clean_text(last_run.get("summaries_deferred")) or "some"
        cap = clean_text(last_run.get("max_summaries_per_run")) or "configured"
        if deferred == "0":
            message = (
                f"Summary cap reached at the {cap}-summary run budget; the run stopped before all active dockets "
                "were checked and will continue from the prior checkpoint."
            )
        else:
            message = (
                f"Summary cap reached; {deferred} docket entries were deferred after the "
                f"{cap}-summary run budget and will be retried."
            )
        emit_warning(message)

    current_date = today or datetime.now(timezone.utc).date()
    grace_days = (
        max_discovery_staleness_days() if max_staleness_days is None else max(0, max_staleness_days)
    )
    checkpoint = parse_iso_date(last_run.get("discovery_last_run_date"))
    coverage_freshness_failed = False
    if checkpoint is None and last_run.get("discovery_complete") is not False:
        message = "Discovery has no valid completed discovery_last_run_date checkpoint."
        emit_warning(message)
        coverage_freshness_failed = True
        if enforce_freshness:
            errors.append(message)
    elif checkpoint is not None:
        if checkpoint > current_date:
            message = (
                f"The completed discovery checkpoint is future-dated "
                f"({checkpoint.isoformat()}); current UTC date is {current_date.isoformat()}."
            )
            emit_warning(message)
            coverage_freshness_failed = True
            if enforce_freshness:
                errors.append(message)
        else:
            checkpoint_age = (current_date - checkpoint).days
        if checkpoint <= current_date and checkpoint_age > grace_days:
            message = (
                f"The completed discovery checkpoint is {checkpoint_age} day(s) old "
                f"({checkpoint.isoformat()}); the allowed coverage age is {grace_days} day(s)."
            )
            emit_warning(message)
            coverage_freshness_failed = True
            if enforce_freshness:
                errors.append(message)

    if last_run.get("discovery_complete") is False:
        incomplete_since = parse_iso_date(last_run.get("discovery_incomplete_since"))
        if incomplete_since is None:
            incomplete_since = checkpoint
        if incomplete_since is None:
            message = (
                "Discovery is incomplete without a valid discovery_incomplete_since or "
                f"discovery_last_run_date checkpoint ({discovery_progress(last_run)})."
            )
            emit_warning(message)
            if enforce_freshness and not coverage_freshness_failed:
                errors.append(message)
        elif incomplete_since > current_date:
            message = (
                f"Discovery has a future-dated discovery_incomplete_since value "
                f"({incomplete_since.isoformat()}); current UTC date is {current_date.isoformat()}."
            )
            emit_warning(message)
            if enforce_freshness and not coverage_freshness_failed:
                errors.append(message)
        else:
            stale_days = (current_date - incomplete_since).days
            message = (
                f"Discovery has been incomplete for {stale_days} day(s) since "
                f"{incomplete_since.isoformat()} ({discovery_progress(last_run)})."
            )
            emit_warning(message)
            if enforce_freshness and stale_days > grace_days and not coverage_freshness_failed:
                errors.append(
                    f"{message} The allowed incomplete-discovery window is {grace_days} day(s)."
                )
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--enforce-pipeline-freshness",
        action="store_true",
        help="Fail when completed discovery coverage or an incomplete cycle exceeds the grace window.",
    )
    args = parser.parse_args(argv)

    errors = validate_cases(load_json(CASES_PATH))
    errors.extend(validate_updates(load_json(UPDATES_PATH)))
    errors.extend(
        validate_pipeline_state(
            load_json(LAST_RUN_PATH),
            enforce_freshness=args.enforce_pipeline_freshness,
        )
    )
    if errors:
        print("Tracker data validation failed:", file=sys.stderr)
        for error in errors:
            print(f"- {error}", file=sys.stderr)
        return 1
    print("Tracker data validation passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
