#!/usr/bin/env python3
"""Build structured public case intelligence and case-card summaries."""

from __future__ import annotations

import html
import re
from datetime import date
from typing import Any

try:
    from scripts import briefs, case_transfers
except ModuleNotFoundError:
    import briefs
    import case_transfers


CASE_INTELLIGENCE_FIELDS = (
    "case_theory",
    "current_posture",
    "why_it_matters",
    "latest_change",
    "latest_meaningful_event",
    "latest_meaningful_event_date",
    "claim_category",
    "claims_asserted",
    "ai_conduct_alleged",
    "works_or_data_at_issue",
    "technology_or_model_at_issue",
    "procedural_stage",
    "pending_motion_or_next_event",
    "related_cases",
    "confidence_level",
    "missing_information",
    "source_references",
)

CLAIM_CATEGORIES = {
    "copyright_training_data",
    "copyright_generated_output",
    "copyright_music_or_audio",
    "copyright_news_or_publishing",
    "patent_ai_software",
    "trade_secret_or_transparency",
    "right_of_publicity",
    "privacy_or_consumer_protection",
    "platform_scraping_or_access",
    "securities_or_corporate_ai_disclosure",
    "administrative_or_foia",
    "other_ai_litigation",
    "unknown",
}

PROCEDURAL_STAGES = {
    "newly_filed",
    "service_or_initial_admin",
    "motion_practice",
    "motion_to_dismiss",
    "discovery",
    "stayed",
    "appeal",
    "significant_ruling",
    "settlement_or_voluntary_dismissal",
    "judgment",
    "resolved",
    "unknown",
}

PUBLIC_SUMMARY_BANNED_PHRASES = (
    "the tracker is monitoring",
    "how intellectual property doctrines apply to ai development and use",
    "in a dispute involving artificial intelligence systems, model outputs, or training data",
    "ai systems, model outputs, or training data",
    "artificial intelligence systems, model outputs, or training data",
    "unspecified ip or privacy claims",
    "claims against ai developer claims against",
    "violated copyright infringement rights",
    "violated patent infringement rights",
    "violated trademark rights",
    "violated trade secret rights",
)

TRANSPARENT_FALLBACK_SENTENCE = (
    "The complaint has been docketed, but the available parsed materials do not yet identify "
    "the specific AI system, works, data, or training/output theory at issue."
)

CLAIM_LABEL_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("copyright infringement", ("copyright", "17:501")),
    ("patent infringement", ("patent", "35:")),
    ("trade secret", ("trade secret", "dtsa", "defend trade secrets")),
    ("right of publicity", ("right of publicity", "voice cloning", "deepfake")),
    ("DMCA section 1202", ("dmca", "1202")),
    ("trademark", ("trademark", "15:")),
    ("privacy or consumer protection", ("privacy", "consumer protection", "biometric")),
    ("administrative or FOIA", ("foia", "freedom of information", "administrative procedure")),
)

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


def normalize_for_match(value: Any) -> str:
    return clean_text(value).lower()


def sentence_split(value: Any) -> list[str]:
    text = clean_text(value)
    return [sentence.strip() for sentence in re.findall(r"[^.!?]+(?:[.!?]+|$)", text) if clean_text(sentence)]


def repeated_summary_text(value: Any) -> bool:
    sentences = sentence_split(value)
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


def listify(value: Any) -> list[str]:
    if isinstance(value, list):
        values = value
    elif value:
        values = [value]
    else:
        values = []
    cleaned: list[str] = []
    for item in values:
        text = clean_text(item)
        if text and text not in cleaned:
            cleaned.append(text)
    return cleaned


def english_join(items: list[str]) -> str:
    cleaned = [clean_text(item) for item in items if clean_text(item)]
    if not cleaned:
        return ""
    if len(cleaned) == 1:
        return cleaned[0]
    if len(cleaned) == 2:
        return f"{cleaned[0]} and {cleaned[1]}"
    return f"{', '.join(cleaned[:-1])}, and {cleaned[-1]}"


def term_in_text(text: str, term: str) -> bool:
    normalized_term = normalize_for_match(term)
    if not normalized_term:
        return False
    if re.fullmatch(r"[a-z0-9 /:-]+", normalized_term):
        return bool(re.search(rf"(?<![a-z0-9]){re.escape(normalized_term)}(?![a-z0-9])", text))
    return normalized_term in text


def normalize_claim_label(value: Any) -> str | None:
    text = normalize_for_match(value)
    if not text:
        return None
    for label, terms in CLAIM_LABEL_RULES:
        if any(term_in_text(text, term) for term in terms):
            return label
    if "ip" in text and "privacy" in text:
        return "privacy or consumer protection"
    if "ai" in text:
        return "other AI litigation"
    return clean_text(value)


def normalize_claims(value: Any) -> list[str]:
    labels: list[str] = []
    for item in listify(value):
        label = normalize_claim_label(item)
        if label and label not in labels:
            labels.append(label)
    return labels


def claim_text(claims: list[str]) -> str:
    return english_join(claims) or "legal"


def party_name(case: dict[str, Any], role: str) -> str:
    parties = case.get("parties")
    if isinstance(parties, dict):
        value = clean_text(parties.get(role))
        if value:
            return value
    name = clean_text(case.get("name"))
    match = re.split(r"\s+v\.?\s+", name, maxsplit=1, flags=re.IGNORECASE)
    if len(match) == 2:
        return clean_text(match[0] if role == "plaintiff" else match[1])
    return ""


def select_latest_meaningful_event(case: dict[str, Any], updates=None):
    """Compatibility accessor. Use the same raw evidence and selection as the public card."""
    brief, _, _ = briefs.build(case)
    if not brief["focus"]:
        return None
    event = next(e for e in briefs.ev.ordered(case) if briefs.ev.number(e) == brief["focus"])
    return {**event, "event_type": brief["stage"]}


def build_case_intelligence(case: dict[str, Any], updates=None) -> dict[str, Any]:
    return briefs.apply(dict(case))["case_intelligence"]


def generate_case_summary(case: dict[str, Any], intelligence=None) -> str:
    return briefs.apply(dict(case))["plain_language_summary"]


def refresh_case_intelligence(case: dict[str, Any], updates: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    normalized_claims = normalize_claims(case.get("claims"))
    if normalized_claims:
        case["claims"] = normalized_claims
    return briefs.apply(case)


def refresh_all_case_intelligence(cases: list[dict[str, Any]], updates: list[dict[str, Any]] | None = None) -> None:
    transfers = case_transfers.verified_transfers(cases)
    for case in cases:
        if isinstance(case, dict):
            refresh_case_intelligence(case, updates)
            link = transfers.get(str(case.get("courtlistener_docket_id")))
            if link:
                case["case_transfer"] = link
            else:
                case.pop("case_transfer", None)


def summary_case_specific_terms(case: dict[str, Any], intelligence: dict[str, Any]) -> list[str]:
    terms: list[str] = []
    for value in (
        case.get("name"),
        case.get("docket_number"),
        party_name(case, "plaintiff"),
        party_name(case, "defendant"),
        intelligence.get("ai_conduct_alleged"),
        intelligence.get("works_or_data_at_issue"),
        intelligence.get("technology_or_model_at_issue"),
        intelligence.get("latest_meaningful_event_date"),
    ):
        text = clean_text(value)
        if text:
            terms.append(text)
    terms.extend(normalize_claims(case.get("claims")))
    return terms


def summary_has_case_specific_fact(case: dict[str, Any], intelligence: dict[str, Any]) -> bool:
    summary = normalize_for_match(case.get("plain_language_summary"))
    brief = case.get("brief")
    if isinstance(brief, dict) and briefs.ev.day(brief) and brief.get("focus") in (brief.get("refs") or []):
        when = date.fromisoformat(brief["date"]).strftime("%b %d, %Y").replace(" 0", " ")
        if normalize_for_match(when) in summary and normalize_for_match(brief.get("development")) in summary:
            return True
    for term in summary_case_specific_terms(case, intelligence):
        normalized = normalize_for_match(term)
        if normalized and normalized in summary:
            return True
        words = [word for word in re.split(r"[^a-z0-9]+", normalized) if len(word) >= 4]
        if words and any(word in summary for word in words[:3]):
            return True
    return False


def validate_case_summary(case: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    summary = clean_text(case.get("plain_language_summary"))
    lowered = summary.lower()
    label = clean_text(case.get("name")) or clean_text(case.get("id")) or "case"
    if not summary:
        errors.append(f"{label}: missing plain_language_summary.")
        return errors
    for phrase in PUBLIC_SUMMARY_BANNED_PHRASES:
        if phrase in lowered:
            errors.append(f"{label}: plain_language_summary contains banned boilerplate phrase {phrase!r}.")
    for claim in listify(case.get("claims")):
        claim_text_value = normalize_for_match(claim)
        if any(phrase in claim_text_value for phrase in ("unspecified ip or privacy claims", "claims against ai developer")):
            errors.append(f"{label}: claims contain malformed classifier prose {clean_text(claim)!r}.")
    if repeated_summary_text(summary):
        errors.append(f"{label}: plain_language_summary repeats the same sentence block.")
    if re.search(r"\b[a-z]+(?: [a-z]+){2,} claims against ai developer\b", lowered):
        errors.append(f"{label}: plain_language_summary exposes malformed lowercase classifier prose.")

    intelligence = case.get("case_intelligence")
    if not isinstance(intelligence, dict):
        errors.append(f"{label}: missing case_intelligence.")
        return errors
    missing_fields = [field for field in CASE_INTELLIGENCE_FIELDS if field not in intelligence]
    if missing_fields:
        errors.append(f"{label}: case_intelligence missing fields: {', '.join(missing_fields)}.")
    category = clean_text(intelligence.get("claim_category"))
    if category not in CLAIM_CATEGORIES:
        errors.append(f"{label}: unsupported claim_category {category!r}.")
    stage = clean_text(intelligence.get("procedural_stage"))
    if stage not in PROCEDURAL_STAGES:
        errors.append(f"{label}: unsupported procedural_stage {stage!r}.")
    confidence = clean_text(intelligence.get("confidence_level")).lower()
    if confidence not in {"high", "medium", "low"}:
        errors.append(f"{label}: unsupported confidence_level {confidence!r}.")
    if confidence == "low" and not listify(intelligence.get("missing_information")):
        errors.append(f"{label}: low-confidence case_intelligence must explain missing_information.")
    if (clean_text(case.get("status")) == "stayed" or stage == "stayed") and "stay" not in f"{summary} {clean_text(intelligence.get('current_posture'))}".lower():
        errors.append(f"{label}: stayed case must mention the stay in current_posture or plain_language_summary.")
    if not summary_has_case_specific_fact(case, intelligence):
        errors.append(f"{label}: plain_language_summary lacks a case-specific fact.")
    return errors


def summary_boilerplate_fingerprint(case: dict[str, Any]) -> str:
    text = normalize_for_match(case.get("plain_language_summary"))
    replacements = [case.get("name"), party_name(case, "plaintiff"), party_name(case, "defendant")]
    replacements.extend(normalize_claims(case.get("claims")))
    for value in replacements:
        normalized = normalize_for_match(value)
        if normalized:
            text = text.replace(normalized, "<case-fact>")
    text = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", "<date>", text)
    text = re.sub(r"\b\d{1,2}:\d{2}-(?:cv|md|ca|ap|cr)-\d{3,6}\b", "<docket>", text)
    return re.sub(r"\s+", " ", text).strip()
