"""Flatten canonical case JSON into normalized rows shared by SQLite and Supabase."""

from __future__ import annotations

import re
from typing import Any, Iterator

from scripts.db.classification import claim_family, claim_family_label, classify, clean, defendant_key

COURT_SHORT = {
    "N.D. California": "N.D. Cal.", "C.D. California": "C.D. Cal.", "S.D. California": "S.D. Cal.", "E.D. California": "E.D. Cal.",
    "S.D. New York": "S.D.N.Y.", "E.D. New York": "E.D.N.Y.", "N.D. New York": "N.D.N.Y.", "W.D. New York": "W.D.N.Y.",
    "E.D. Texas": "E.D. Tex.", "W.D. Texas": "W.D. Tex.", "N.D. Texas": "N.D. Tex.", "S.D. Texas": "S.D. Tex.",
    "D. Delaware": "D. Del.", "N.D. Illinois": "N.D. Ill.", "W.D. Washington": "W.D. Wash.", "D. Massachusetts": "D. Mass.",
    "D. New Jersey": "D.N.J.", "D. Colorado": "D. Colo.", "N.D. Georgia": "N.D. Ga.", "S.D. Florida": "S.D. Fla.",
    "M.D. Florida": "M.D. Fla.", "D. Oregon": "D. Or.", "D. Utah": "D. Utah", "E.D. Virginia": "E.D. Va.",
    "D. Maryland": "D. Md.", "District of Columbia": "D.D.C.", "M.D. Tennessee": "M.D. Tenn.", "D. Minnesota": "D. Minn.",
    "D. Arizona": "D. Ariz.", "D. Nevada": "D. Nev.", "E.D. Pennsylvania": "E.D. Pa.", "W.D. Pennsylvania": "W.D. Pa.",
}


def court_short(court: Any) -> str:
    text = clean(court)
    if "Court of Appeals" in text:
        match = re.search(r"(\w+) Circuit", text)
        return f"{match.group(1)} Cir." if match else "Court of Appeals"
    if "Federal Circuit" in text:
        return "Fed. Cir."
    if "Supreme Court" in text:
        return "U.S."
    tail = text.replace("District Court, ", "")
    return COURT_SHORT.get(tail, tail)


def court_slug(court: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", court_short(court).lower())


def _entry_sort_key(entry: dict[str, Any]) -> tuple[str, int]:
    try:
        number = int(clean(entry.get("entry_number")))
    except ValueError:
        number = 0
    return clean(entry.get("date")), number if number < 100000 else 0


def last_activity(case: dict[str, Any]) -> str:
    dates = [clean(e.get("date")) for e in case.get("docket_entries") or [] if clean(e.get("date"))]
    dates.append(clean(case.get("date_filed")))
    return max(d for d in dates if d) if any(dates) else ""


def _tier(entry: dict[str, Any]) -> str:
    analysis = entry.get("analysis")
    return (analysis.get("tier") if isinstance(analysis, dict) else None) or classify(entry.get("raw_text"))


def case_row(case: dict[str, Any]) -> dict[str, Any]:
    parties = case.get("parties") if isinstance(case.get("parties"), dict) else {}
    brief = case.get("brief") if isinstance(case.get("brief"), dict) else {}
    intelligence = case.get("case_intelligence") if isinstance(case.get("case_intelligence"), dict) else {}
    entries = case.get("docket_entries") or []
    tiers = [_tier(e) for e in entries]
    families = []
    for claim in case.get("claims") or []:
        slug = claim_family(claim)
        if slug not in families:
            families.append(slug)
    upcoming = case.get("upcoming") or []
    return {
        "id": clean(case.get("id")),
        "name": clean(case.get("name")),
        "court": clean(case.get("court")),
        "court_short": court_short(case.get("court")),
        "court_slug": court_slug(case.get("court")),
        "docket_number": clean(case.get("docket_number")),
        "courtlistener_docket_id": clean(case.get("courtlistener_docket_id")),
        "courtlistener_url": clean(case.get("courtlistener_url")),
        "date_filed": clean(case.get("date_filed")) or None,
        "status": clean(case.get("status")) or "active",
        "posture": clean(case.get("procedural_posture")) or None,
        "plaintiff": clean(parties.get("plaintiff")) or None,
        "defendant": clean(parties.get("defendant")) or None,
        "defendant_key": defendant_key(case) or None,
        "judges": [clean(j) for j in case.get("judges") or [] if clean(j)],
        "claims": [clean(c) for c in case.get("claims") or [] if clean(c)],
        "claim_families": families,
        "issues": list(dict.fromkeys(s for s in case.get("issues") or [] if s)),
        "category": clean(intelligence.get("claim_category")) or "unknown",
        "dispute": clean(brief.get("dispute") or brief.get("issue")) or None,
        "where_it_stands": clean(brief.get("where_it_stands") or brief.get("development")) or None,
        "stakes": clean(brief.get("stakes")) or None,
        "watch_for": clean(brief.get("watch_for")) or None,
        "unknowns": clean(brief.get("unknowns") or brief.get("limit")) or None,
        "ai_system": clean(brief.get("ai_system") or intelligence.get("technology_or_model_at_issue")) or None,
        "works_at_issue": clean(brief.get("works_at_issue") or intelligence.get("works_or_data_at_issue")) or None,
        "brief_source": clean(brief.get("source") or brief.get("method")) or None,
        "summary": clean(case.get("plain_language_summary")) or None,
        "last_activity": last_activity(case) or None,
        "entry_count": len(entries),
        "substantive_count": sum(1 for t in tiers if t in {"substantive", "decisive"}),
        "ruling_count": len(case.get("key_rulings") or []),
        "pending_motion_count": len(case.get("pending_motions") or []),
        "next_event_date": upcoming[0]["date"] if upcoming else None,
        "next_event_label": upcoming[0]["label"] if upcoming else None,
        "discovered_date": clean(case.get("discovered_date")) or None,
        "last_updated": clean(case.get("last_updated")) or None,
    }


def entry_rows(case: dict[str, Any]) -> Iterator[dict[str, Any]]:
    for entry in sorted(case.get("docket_entries") or [], key=_entry_sort_key):
        analysis = entry.get("analysis") if isinstance(entry.get("analysis"), dict) else {}
        yield {
            "case_id": clean(case.get("id")),
            "entry_number": clean(entry.get("entry_number")),
            "date": clean(entry.get("date")) or None,
            "tier": _tier(entry),
            "headline": clean(analysis.get("headline")) or None,
            "what_happened": clean(analysis.get("what_happened") or entry.get("summary")) or None,
            "why_it_matters": clean(analysis.get("why_it_matters")) or None,
            "next_step": clean(analysis.get("next")) or None,
            "outcome": clean(analysis.get("outcome")) or None,
            "significance": clean(entry.get("significance")) or None,
            "issues": list(dict.fromkeys(s for s in analysis.get("issues") or [] if s)),
            "source": clean(analysis.get("source") or entry.get("summary_method")) or None,
            "raw_text": clean(entry.get("raw_text")),
            "has_document_text": bool(clean(entry.get("document_text"))),
        }


def ruling_rows(case: dict[str, Any]) -> Iterator[dict[str, Any]]:
    for ruling in case.get("key_rulings") or []:
        yield {
            "case_id": clean(case.get("id")),
            "date": clean(ruling.get("date")) or None,
            "description": clean(ruling.get("description")),
            "summary": clean(ruling.get("summary")) or None,
        }


def claim_rows(case: dict[str, Any]) -> Iterator[dict[str, Any]]:
    for row in case.get("claim_ledger") or []:
        yield {
            "case_id": clean(case.get("id")),
            "family": row.get("family"),
            "label": row.get("label") or claim_family_label(row.get("family") or "other"),
            "status": row.get("status"),
            "as_of": row.get("as_of"),
            "basis": clean(row.get("basis")) or None,
        }


def event_rows(case: dict[str, Any]) -> Iterator[dict[str, Any]]:
    for event in case.get("upcoming") or []:
        yield {"case_id": clean(case.get("id")), **{k: event.get(k) for k in ("kind", "label", "date", "entry_number")}}


def motion_rows(case: dict[str, Any]) -> Iterator[dict[str, Any]]:
    for motion in case.get("pending_motions") or []:
        yield {"case_id": clean(case.get("id")), **{k: motion.get(k) for k in ("entry_number", "date", "motion", "label", "text")}}
