"""Grouping and presentation helpers for the derived databases.

Tiers support filtering and ranking. Only canonical significance and rulings
establish a ruling date. These helpers never change the published briefs.
"""

from __future__ import annotations

import html
import re
from typing import Any


def clean(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        value = " ".join(clean(item) for item in value)
    elif isinstance(value, dict):
        value = " ".join(clean(item) for item in value.values())
    text = html.unescape(str(value))
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


_ENTITY_SUFFIX = re.compile(r"\b(?:inc|llc|l\.l\.c|corp|corporation|co|company|ltd|limited|pbc|plc|lp|l\.p|group|holdings?|global|foundation|platforms|technologies|technology|labs?|ai)\b\.?", re.I)


def defendant_key(case: dict[str, Any]) -> str:
    parties = case.get("parties") or {}
    name = clean(parties.get("defendant")) if isinstance(parties, dict) else ""
    if not name:
        caption = clean(case.get("name"))
        name = caption.split(" v. ", 1)[1] if " v. " in caption else ""
    name = re.split(r",|\bet al\b|\band\b", name, maxsplit=1)[0]
    name = _ENTITY_SUFFIX.sub(" ", name.lower())
    return re.sub(r"[^a-z0-9]+", " ", name).strip()


CLAIM_FAMILIES: tuple[tuple[str, str, str], ...] = (
    ("copyright", "Copyright", r"copyright|\b501\b|\b106\b"),
    ("dmca", "DMCA § 1202", r"\b1202\b|DMCA|copyright management"),
    ("patent", "Patent", r"patent|\b271\b"),
    ("trade-secret", "Trade secret", r"trade secret|DTSA|misappropriat"),
    ("trademark", "Trademark / Lanham Act", r"(?<!patent/)(?<!patent and )\btrademark\b(?! office)|Lanham|false designation|dilution|false advertising"),
    ("publicity", "Right of publicity", r"publicity|likeness|voice"),
    ("unfair-competition", "Unfair competition", r"unfair competition|UCL|17200|unjust enrichment"),
    ("contract", "Contract / license", r"breach of contract|licen[cs]e|terms of (?:service|use)|breach"),
    ("privacy", "Privacy / biometrics", r"privacy|BIPA|biometric|wiretap|CIPA|CFAA"),
)


def claim_family(value: Any) -> str:
    text = clean(value)
    for slug, _label, pattern in CLAIM_FAMILIES:
        if re.search(pattern, text, re.I):
            return slug
    return "other"


def claim_family_label(slug: str) -> str:
    for candidate, label, _pattern in CLAIM_FAMILIES:
        if candidate == slug:
            return label
    return "Other"


_ROUTINE = (
    (r"\bpro hac vice\b", "Out-of-state attorney admission"),
    (r"\bnotice of appearance\b|\bappearance of counsel\b|\bnotice of attorney appearance\b", "Attorney appearance"),
    (r"\bsummons(?:es)? (?:issued|requested|returned)\b|\bproposed summons\b|\bsummons in a civil action\b", "Summons"),
    (r"\bcivil cover sheet\b", "Civil cover sheet"),
    (r"\bcorporate disclosure\b|\bcertificate of interested\b|\brule 7\.1\b|\bdisclosure statement\b", "Corporate disclosure"),
    (r"\bAO[- ]?12[01]\b|\breport on the filing or determination\b|\bcopyright case-opening\b|\bpatent/trademark\b", "Copyright/patent office report"),
    (r"\bfiling fee\b|\breceipt number\b(?![^.]*complaint)", "Filing fee"),
    # Initial random assignment only. Reassignments are NOT routine: they can vacate
    # hearings and change who decides pending motions (e.g. Reservoir v. Anthropic #14).
    (r"\bcase (?:randomly )?assigned\b(?![^.]*\breassign)|\bjudge assigned\b", "Judge assignment"),
    (r"^\W*(?:\*+\s*)?electronic filing error\b|\bfiling error\b[^.]{0,40}\bre-?file\b|\bdeficien(?:t|cy) (?:notice|filing)\b", "Clerk filing-error notice"),
    (r"\bconsent(?:/declination)? to (?:proceed before|magistrate)\b|\bdeclination to\b", "Magistrate consent form"),
    (r"\bADR certification\b|\bADR (?:clerk|process)\b", "ADR certification"),
    (r"\bwaiver of (?:the )?service\b|\bwaiver of summons\b|\baffidavit of service\b|\bproof of service\b|\bcertificate of service\b", "Service papers"),
    (r"\bstanding order\b|\bindividual practices\b", "Judge's standing order"),
    (r"\bwithdraw(?:al)? (?:of|as) (?:attorney|counsel)\b|\bsubstitution of (?:attorney|counsel)\b", "Counsel change"),
    (r"\btranscript\b(?![^.]*\bhearing on\b[^.]*\bmotion\b)", "Transcript"),
    (r"\backnowledg(?:e)?ment of\b", "Acknowledgment"),
    (r"\bnotice of change of address\b|\bchange of (?:firm|address)\b", "Contact update"),
)

_PROCEDURAL = (
    r"\bscheduling order\b", r"\bcase management (?:conference|statement|order)\b", r"\brule 26\(f\)\b",
    r"\bstipulat\w*\b[^.]{0,80}\b(?:extend|extension|modify|briefing schedule|deadline|time)\b",
    r"\bmotion (?:for|to) (?:extend|extension)\b", r"\bextension of time\b", r"\bhearing (?:set|reset|continued|vacated)\b",
    r"\bset for\b|\breset for\b|\bcontinued to\b", r"\bminute entry\b", r"\bstatus (?:report|conference)\b",
    r"\bjoint (?:status|letter)\b(?![^.]*discovery)", r"\badministrative motion to (?:file under )?seal\b", r"\bmotion to seal\b",
    r"\bprotective order\b(?![^.]*(?:den|grant)\w* in part)", r"\bnotice of (?:related|pendency)\b",
    r"\breassign\w*\b",
)

_DECISIVE = (
    r"\b(?:order|opinion|memorandum)\b[^.]{0,80}\b(?:grant|deny|denie|dismiss)\w*\b[^.]{0,80}\b(?:motion|stipulation)\b[^.]{0,40}\b(?:dismiss|summary judgment|injunction|stay|transfer|consolidat|class|strike|sever|judgment on the pleadings|compel)",
    r"\b(?:granting|denying|granted|denied)\b[^.]{0,30}\b(?:\d+\s+)?(?:motion to dismiss|motion for summary judgment|motion for preliminary injunction|motion to stay|motion to transfer|motion to consolidate|letter motion to consolidate)",
    r"\bopinion and order\b", r"\bmemorandum (?:opinion|and order|decision)\b", r"\bfindings of fact\b",
    r"\b(?:final )?judgment\b[^.]{0,30}\b(?:entered|is entered|in favor)\b", r"\bclerk'?s judgment\b",
    r"\b(?:case|action|proceedings?) (?:is |are |be |shall be |hereby )?stayed\b", r"\border\b[^.]{0,80}\bstay(?:ing|ed)\b",
    r"\bnotice of voluntary dismissal\b", r"\bdismissed with(?:out)? prejudice\b", r"\bnotice of settlement\b(?! conference)", r"\bsettlement\b[^.]{0,30}\b(?:approved|reached)\b",
    r"\bnotice of appeal\b", r"\bmandate\b", r"\btransferr(?:ed|ing) (?:this|the) (?:case|action)\b", r"\bclaim construction order\b",
    r"\border (?:relating|consolidating)\b|\bcases? (?:are|is) (?:hereby )?(?:related|consolidated)\b",
)

_SUBSTANTIVE = (
    r"\bcomplaint\b", r"\bmotion to dismiss\b", r"\bmotion for\b", r"\bmotion to\b", r"\bopposition\b", r"\breply\b",
    r"\bmemorandum of (?:law|points)\b", r"\bbrief\b", r"\banswer\b[^.]{0,40}\b(?:complaint|counterclaim)\b",
    r"\bcounterclaim\b", r"\bdiscovery (?:order|letter)\b", r"\bjoint discovery\b", r"\bdeclaration\b[^.]{0,60}\bin support\b",
    r"\bamicus\b", r"\binter partes review\b", r"\bclaim construction\b", r"\bmarkman\b", r"\bsupplemental authority\b",
    r"\bnotice of (?:related|pendency)\b", r"\bletter\b[^.]{0,40}\b(?:motion|request|regarding|re:)\b",
)


def _hit(patterns, text: str) -> bool:
    return any(re.search(pattern, text, re.I) for pattern in patterns)


def routine_label(raw_text: Any) -> str | None:
    text = clean(raw_text)
    for pattern, label in _ROUTINE:
        if re.search(pattern, text, re.I):
            return label
    return None


_COURT_ACTION_OPENING = re.compile(
    # The optional prefix is case-sensitive capitals ("JOINT STIPULATION AND ", "Text ")
    # so a brief that later mentions "the Order" does not count as an order.
    r"^\W*(?:\*+\s*)?(?:[A-Z][A-Z .,'&-]{0,60}|Text |Minute )?(?i:order|opinion|memorandum|judgment|minute order|minute entry|so ordered|mandate|"
    r"notice of voluntary dismissal|notice of (?:settlement(?! conference)|appeal|dismissal)|stipulat\w*(?: and| with)?(?: proposed)? order)",
)
_PARTY_DISPOSITION = re.compile(r"\bnotice of (?:voluntary dismissal|settlement(?! conference)|appeal)\b|\bstipulat\w* of dismissal\b", re.I)


def classify(raw_text: Any) -> str:
    text = clean(raw_text)
    if not text:
        return "routine"
    opening = text[:90]
    label = routine_label(text)
    if re.search(r"\breassign\w*\b", text, re.I) and not _hit(_DECISIVE, text):
        return "procedural"
    if label and label in {"Out-of-state attorney admission", "Attorney appearance", "Judge assignment", "Clerk filing-error notice"}:
        return "routine"
    # Only an order, opinion, judgment, or a party's dispositive notice can be decisive;
    # briefs that merely discuss an earlier order are not.
    if (_COURT_ACTION_OPENING.search(opening) or _PARTY_DISPOSITION.search(opening)) and _hit(_DECISIVE, text):
        return "decisive"
    # A pro hac vice motion mentions "motion"; complaints mention "filing fee".
    if label and not re.search(r"\bcomplaint\b|\bmotion to dismiss\b|\bsummary judgment\b|\binjunction\b", opening, re.I):
        return "routine"
    if _hit(_PROCEDURAL, text) and not re.search(r"\bmotion to dismiss\b|\bsummary judgment\b|\binjunction\b|\bdiscovery order\b", text, re.I):
        return "procedural"
    if _hit(_SUBSTANTIVE, text):
        return "substantive"
    if re.search(r"\border\b", text, re.I):
        return "procedural"
    return "routine" if label else "procedural"
