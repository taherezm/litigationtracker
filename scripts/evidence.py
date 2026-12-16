"""Read docket evidence in filing order. Generated text is never input evidence."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date

ADMIN = re.compile(
    r"pro hac vice|appearance of counsel|notice of appearance|notice of (?:withdrawal|change)|"
    r"corporate disclosure|interested (?:entities|persons)|certificate of service|"
    r"clerk['’]?s notice|reassign|transcript|civil cover|electronic filing|"
    r"notice of errata|notice of related|attorney (?:to|for|added)|^related case|"
    r"^consent/declination|^notice of case|^deficiency|^case assigned|^payment|^receipt|"
    r"^notice (?:to|regarding)|^entered in error|^notice of filing|^financial disclosure|"
    r"^notice of electronic|^report on the filing|^initial case management|^adr (?:certification|clerk)",
    re.I,
)
COURT = re.compile(
    r"^(?:(?:text|minute|electronic|oral|paperless|standing|scheduling|general|amended|final|"
    r"joint|stipulation and|opinion and|memorandum(?: opinion)? and|decision and|notice and|"
    r"stipulated|so|default|scheduling notice and) )*(?:order(?:ed)?|judgment|minute entry|"
    r"civil minutes|opinion|mandate|usca|certified copy of .*?order)\b|"
    r"^(?:district |magistrate )?judge [^:]{1,80}: (?:electronic |text )?order\b", re.I,
)
AUTHORITY = re.compile(r"\b(?:proposed order|draft order|order submitted|request for order)\b", re.I)


def text(value):
    return " ".join(str(value or "").split())


def number(entry):
    return text(entry.get("entry_number"))


def sequence(entry):
    key = number(entry)
    # The old importer used a CourtListener object ID when no ECF number existed.
    return int(key) if key.isdigit() and len(key) <= 5 and not entry.get("unnumbered") else None


def day(entry):
    try:
        return date.fromisoformat(text(entry.get("date"))).isoformat()
    except ValueError:
        return ""


def ordered(case):
    return sorted((e for e in case.get("docket_entries", []) if isinstance(e, dict)
                   and number(e) and text(e.get("raw_text")) and day(e)),
                  key=lambda e: (day(e), sequence(e) or 0, number(e)))


def before(entry, target):
    if not day(entry) or not day(target):
        return False
    if day(entry) != day(target):
        return day(entry) < day(target)
    a, b = sequence(entry), sequence(target)
    return a is not None and b is not None and a < b


def fingerprint(entries):
    rows = [(number(e), day(e), e["raw_text"]) for e in entries]
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False).encode()).hexdigest()


def court_entry(raw):
    return bool(COURT.search(raw.lstrip("* ")) and not AUTHORITY.search(raw.split("(Attachments")[0]))


def status_change(raw):
    """Only explicit language about this docket can halt polling."""
    s = text(raw).lower().lstrip("* ")
    if (re.fullmatch(r"civil case terminated\.?(?: \(.*)?", s)
            or re.fullmatch(r"civil case terminated pursuant to \d+ ?\."
                            r"(?: \([a-z]+, court staff\))?(?: \(filed on [\d/]+\))?", s)):
        return "resolved"
    if (s.startswith("joint stipulation and order staying ") and "so ordered" in s
            and "all proceedings and deadlines in the above-captioned action are hereby stayed" in s):
        return "stayed"
    if not court_entry(s) or re.search(
        r"\b(?:if|unless|would|should|may be|not (?:hereby )?(?:dismissed|stayed)|"
        r"other (?:action|case)|related case|as to|only as|in part|in the event|limited to|"
        r"except|with leave to amend|with respect to|only against|against (?:one|defendant)|without closing|"
        r"in associated cases|in case [0-9]|to the extent|in another case|some claims|"
        r"show cause|recommendation|remand(?:ed)?|on appeal|appeal from|"
        r"motion to reopen (?:is )?denied|denying .*?motion to reopen)\b", s
    ):
        return None
    if re.search(r"\b(?:case (?:is |has been )?(?:hereby )?reopened|stay (?:is |has been )?"
                 r"(?:hereby )?(?:lifted|vacated|dissolved)|lifting (?:the )?stay of (?:this |all )?"
                 r"(?:case|action|proceedings))\b", s):
        return "active"
    if re.search(r"\b(?:civil case terminated|(?:this|the) (?:case|action) is (?:hereby )?"
                 r"(?:closed|dismissed)|(?:the )?clerk (?:shall|is directed to) close this case)\b", s):
        return "resolved"
    if re.search(r"\b(?:(?:this|the) (?:case|action) is (?:hereby )?stayed|"
                 r"all proceedings(?: and deadlines)?(?: in the above-captioned action)? are "
                 r"(?:hereby )?stayed|granting (?:\d+ )?(?:stipulation|motion) to stay "
                 r"(?:this case|all proceedings|deadlines and proceedings))\b", s):
        return "stayed"
    return None


def event_type(entry):
    raw = text(entry["raw_text"])
    s = raw.lower().lstrip("* ")
    change = status_change(s)
    if change:
        return {"active": "resumed", "resolved": "closed", "stayed": "stay"}[change]
    if re.search(r"^(?:filed in error|disregard|notice of filing error|filing error|electronic filing error)", s):
        return "administrative"
    if re.match(r"^(?:first |second |third |consolidated |class action |verified |amended )*complaint\b", s):
        return "complaint"
    if re.match(r"^(?:notice of )?(?:partial )?(?:voluntary dismissal|stipulation of dismissal)", s):
        return "dismissal_notice"
    if re.match(r"^(?:amended )?answer\b", s):
        return "answer"
    if re.search(r"\bfiled (?:a |the )?motion to dismiss\b", s) and not court_entry(s) and not re.match(
            r"^(?:notice|order|memorandum|brief|declaration|response|reply|opposition|minute|motion)\b", s):
        return "dismissal_request"
    if ADMIN.search(s[:140]):
        return "administrative"
    if re.match(r"^(?:memorandum|brief|declaration|reply|response|opposition|sur-?reply|affidavit)", s):
        return "briefing"
    if re.match(r"^(?:notice of motion and |renewed |emergency |joint |unopposed |amended )*motion\b", s):
        if re.match(r".{0,40}motion (?:to |for (?:an )?(?:order )?)stay discovery\b", s):
            return "discovery_request"
        if re.match(r"^(?:notice of motion and |renewed |emergency |joint |unopposed |amended )*motion to dismiss\b", s):
            return "dismissal_request"
        return "request"
    if "summons" in s or "service of" in s or "waiver of service" in s:
        return "service"
    if re.match(r"^(?:joint |proposed )*(?:stipulation|proposed|letter motion|request)\b", s) and not court_entry(s):
        return "proposal"
    if court_entry(s):
        if "in associated cases:" in s or s.startswith("order: in case "):
            return "order"
        # Tie the operative verb directly to its object. Never combine unrelated
        # appearances of "granted" and "dismiss" in the same minute entry.
        if not re.search(r"\b(?:in part|as to|without prejudice|except|leave to amend|as moot|"
                         r"in light of|reconsider|proposed|partially|deny as|and denying|and granting)\b", s):
            match = re.match(r"^(?:text |electronic )?order (?:by (?:district )?judge [\w. -]{1,60} )?"
                             r"(denying|granting) (?:\d+ |the )?motion to dismiss\b", s)
            if match:
                return "denial" if match[1] == "denying" else "grant"
        if re.search(r"\bdenied as moot\b", s):
            return "moot"
        if re.match(r"^(?:final |default )?judgment\b", s):
            return "judgment"
        if re.search(r"motion (?:hearing|taken under submission)|oral argument", s):
            return "hearing"
        if re.search(r"(?:set|reset|reschedul|continu|time to|extension|extend|stipulation regarding briefing|scheduling|schedule)", s):
            return "scheduling"
        return "order"
    return "other"


ROUTINE = {"administrative", "service", "other"}
DECISIONS = {"denial", "grant", "moot", "closed", "stay", "resumed", "judgment"}
MOTION_LINK = re.compile(r"(?:re\s*:?\s*|(?:denying|granting|motion|dkt\.?|ecf|document|no\.)\s+)"
                         r"(?:no\.?\s*)?[\[# ]*(\d{1,5})\b|\b(\d{1,5})\s+motion\b", re.I)


def links(entry):
    return {a or b for a, b in MOTION_LINK.findall(text(entry["raw_text"]))}


def packet(case, target):
    """Use only this case's earlier raw entries. Do not import present-day labels."""
    prior = [e for e in ordered(case) if before(e, target)]
    related = links(target)
    opening = next((e for e in prior if event_type(e) == "complaint"), None)
    chosen = []
    for group in (
        [e for e in prior if number(e) in related],
        [e for e in reversed(prior) if related & links(e) and event_type(e) in {"hearing", "briefing", "order"}],
        [opening] if opening else [],
        [e for e in reversed(prior) if event_type(e) not in ROUTINE],
    ):
        for e in group:
            if len(chosen) < 7 and e not in chosen:
                chosen.append(e)

    def row(e, limit):
        return {"ref": number(e), "date": day(e), "text": text(e["raw_text"])[:limit]}

    return {"caption": text(case.get("name")), "court": text(case.get("court")),
            "target": row(target, 2200),
            "earlier": [row(e, 650) for e in prior if e in chosen]}


def significance(entry):
    kind = event_type(entry)
    if kind == "closed":
        return "case_resolved"
    return "significant_ruling" if kind in DECISIONS else "minor_update"


def excerpt(entry):
    """A visibly quoted fallback, never an unverified paraphrase."""
    raw = text(entry.get("raw_text"))
    short = re.split(r"\s*\((?:Attachments?:|Entered:|Filed on |Date Filed:)", raw, maxsplit=1, flags=re.I)[0]
    short = short or raw
    if len(short) > 210:
        short = short[:210].rsplit(" ", 1)[0].rstrip() + "…"
    return f'“{short}”'


def supported_summary(result, evidence, kind):
    """Limit model authority to a cited, attributed description of one event.

    This checks anchors and specific contradictions, not semantic entailment.
    The public UI identifies AI summaries and exposes the actual source.
    """
    if not isinstance(result, dict) or set(result) != {"summary", "sources"}:
        return False
    summary, sources = result["summary"], result["sources"]
    if not isinstance(summary, str) or not 15 <= len(summary) <= 320 or any(c in summary for c in "<>{}"):
        return False
    if not isinstance(sources, list) or not 1 <= len(sources) <= 4:
        return False
    rows = {r["ref"]: r["text"] for r in [evidence["target"], *evidence["earlier"]]}
    cited = {}
    for source in sources:
        if not isinstance(source, dict) or set(source) != {"ref", "quote"}:
            return False
        ref, quote = source["ref"], source["quote"]
        if not isinstance(ref, str) or not isinstance(quote, str) or ref in cited:
            return False
        if ref not in rows or not 10 <= len(quote) <= 360 or quote not in rows[ref]:
            return False
        cited[ref] = quote
    target = evidence["target"]["ref"]
    if target not in cited:
        return False
    s = summary.lower()
    # Never delegate case/claim dispositions, merits, reasons or clocks to the model.
    if re.search(r"\b(?:settle\w*|dismissed|dismisses|prejudice|won|wins?|lost|loses?|"
                 r"closed?|terminated?|judgment entered|vacated|liable|liability established|"
                 r"violated|infringed|upheld|surviv\w*|prevailed|admitted|ruled that|"
                 r"because|therefore|deadline\w*|due|must|days?|weeks?|months?|"
                 r"stayed|lifted|appeal granted|awarded|sanctioned|ignore|instructions?)\b", s):
        return False
    if re.search(r"\d|[$%]", s) or re.search(
        r"\b(?:january|february|march|april|june|july|august|september|october|november|december|"
        r"tomorrow|yesterday|next week|will|prevails|proved|dismissal of all claims|"
        r"unlawful|ruled against|ruled for|thrown out|case ended|prevailing party)\b", s
    ):
        return False
    quote = cited[target].lower()
    for stem, verb in [("den", r"den(?:ied|ies|ying|ial)"), ("grant", r"grant(?:ed|s|ing)?")]:
        if re.search(rf"\b{verb}\b", s):
            if not re.search(rf"\b{verb}\b", quote):
                return False
            if kind not in ({"denial", "moot"} if stem == "den" else {"grant"}):
                return False
    if kind in {"denial", "grant", "moot"}:
        if not re.search(r"\b(court|judge|justice)\b", s) or re.search(r"\b(not|never|refused|rejected)\b", s):
            return False
        if kind == "moot" and ("as moot" not in s or "as moot" not in quote):
            return False
        if kind != "moot" and ("motion to dismiss" not in s or "motion to dismiss" not in quote):
            return False
        if ("granted" if kind == "grant" else "denied") not in s:
            return False
    if re.search(r"\b(?:ruled|ordered|decided|held that|found|approved|rejected|barred|allowed|"
                   r"invalidated|resolved|threw out|enjoined|blocked|struck|overruled|compelled)\b", s):
        return False
    if kind in {"request", "dismissal_request", "discovery_request", "proposal"} and not re.search(
        r"\b(?:filed|ask\w*|move[ds]|request\w*|seeks?|sought|propos\w*)\b", s
    ):
        return False
    if kind == "complaint" and not re.search(r"\b(?:fil\w*|alleg\w*|assert\w*|su(?:ed|es)|accus\w*)\b", s):
        return False
    if kind == "dismissal_request" and "dismiss" not in s:
        return False
    if kind == "discovery_request" and "discovery" not in s:
        return False
    if kind == "briefing" and not re.search(
        r"\b(?:support\w*|oppos\w*|repl\w*|respond\w*|response|brief\w*|memorandum|declaration|affidavit)\b", s
    ):
        return False
    combined = " ".join(cited.values()).lower()
    # Reject a new proper name even when unrelated valid quotes were attached.
    names = combined + " " + evidence["caption"].lower() + " " + evidence["court"].lower()
    for word in re.findall(r"\b[A-Z][a-zA-Z]{2,}\b", summary):
        if word.lower() not in names and word.lower() not in {
            "the", "court", "judge", "plaintiff", "plaintiffs", "defendant", "defendants",
            "both", "parties", "counsel", "after", "following", "this", "magistrate", "district"
        }:
            return False
    for term in ("amended", "copyright", "patent", "trademark", "discovery", "injunction",
                 "fraud", "defamation", "damages", "moot", "partial", "settlement", "appeal",
                 "antitrust", "privacy", "fair use", "infringement", "preliminary", "permanent"):
        if term in s and term not in combined:
            return False
    return True
