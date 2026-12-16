"""A source-linked reading of the docket, separate from the polling state."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

try:
    from scripts import evidence as ev
except ModuleNotFoundError:
    import evidence as ev


NOTES = json.loads(Path(__file__).with_name("record_notes.json").read_text(encoding="utf-8"))
# event -> visible label, compatible stage, procedural meaning, specific missing evidence
READINGS = {
    "complaint": ("Complaint filed", "newly_filed", "The complaint states the plaintiff’s allegations.",
                  "The docket description does not establish what conduct occurred or whether the claims have merit."),
    "answer": ("Answer filed", "motion_practice", "An answer gives the responding party’s position.",
               "The entry does not identify which allegations remain disputed."),
    "dismissal_request": ("Dismissal requested", "motion_to_dismiss",
                          "A party is challenging the pleading. Filing a motion does not dispose of the claims.",
                          "Check the motion for its scope and a later order for the result."),
    "discovery_request": ("Discovery pause requested", "discovery",
                          "The request concerns when evidence gathering should proceed.",
                          "It does not establish a stay of the case or a ruling on dismissal."),
    "request": ("Motion filed", "motion_practice", "A party has asked the court for relief.",
                "A ruling on this request cannot be inferred from the motion."),
    "proposal": ("Party proposal", "motion_practice", "The entry records what the parties proposed.",
                 "Check for a signed order before relying on proposed terms."),
    "briefing": ("Briefing", "motion_practice", "The filing presents a party’s position on an issue.",
                 "A reference to a motion in a brief does not say how the judge ruled."),
    "denial": ("Dismissal denied", "significant_ruling", "This motion did not end the challenged pleading.",
               "The docket line alone does not establish liability or the court’s reasoning."),
    "grant": ("Dismissal motion granted", "significant_ruling", "The court granted the request for dismissal.",
              "Check the order for affected claims, leave to amend and whether the case ended."),
    "moot": ("Motion moot", "motion_practice", "The court treated the request as no longer requiring a decision.",
             "A mootness ruling does not establish that the challenged claims were legally sufficient."),
    "hearing": ("Hearing", "motion_practice", "The entry concerns argument before the court.",
                "A hearing alone does not establish how the judge decided the motion."),
    "stay": ("Stay ordered", "stayed", "The court directed a pause in proceedings.",
             "The order may be conditional. Check later entries for a change in the stay."),
    "resumed": ("Proceedings resumed", "motion_practice", "The docket records a change to a prior pause or closure.",
                "The timetable for further proceedings may require a separate order."),
    "closed": ("Docket closed", "resolved", "The court recorded or directed closure of this docket.",
               "Closure alone does not identify a winning party or establish a settlement."),
    "dismissal_notice": ("Dismissal notice", "motion_practice",
                         "The entry records a voluntary dismissal filing.",
                         "Check which parties and claims it covers before treating the entire case as closed."),
    "judgment": ("Judgment entered", "judgment", "The court entered judgment on this docket.",
                 "The judgment itself controls its scope and relief."),
    "scheduling": ("Case schedule", "motion_practice", "The court addressed how the case will proceed.",
                   "Scheduling is distinct from resolving the underlying claims. Check later orders for changes."),
    "order": ("Court entry", "unknown", "The entry records court activity.",
              "The order or minutes are needed to determine the precise scope and effect."),
    "service": ("Service activity", "service_or_initial_admin", "This step concerns notice to the parties.",
                "This entry does not resolve the merits or confirm service on every defendant."),
    "administrative": ("Docket administration", "service_or_initial_admin",
                       "This entry concerns administration of the case.",
                       "The available record does not establish the underlying allegations or outcome."),
    "other": ("Limited record", "unknown", "The entry is available for inspection below.",
              "Its effect on the parties or claims cannot be determined reliably from the entry alone."),
}


def subject(entries):
    for e in entries:
        raw = ev.text(e["raw_text"]).lower()
        if any(flag in raw[:160] for flag in ("disregard", "deficient", "re-file", "error", "incorrect")):
            continue
        if ev.event_type(e) == "complaint":
            for phrase, issue, category in (
                ("patent infringement", "The complaint alleges patent infringement.", "patent_ai_software"),
                ("trademark infringement", "The complaint alleges trademark infringement.", "other_ai_litigation"),
                ("stockholder derivative", "A stockholder brought a derivative action.", "securities_or_corporate_ai_disclosure"),
                ("trade secret misappropriation", "The complaint alleges misuse of trade secrets.", "trade_secret_or_transparency"),
                ("copyright infringement", "The complaint alleges copyright infringement.", "unknown"),
                ("class action", "The plaintiff filed a proposed class action.", "unknown"),
                ("jury demand", "The complaint includes a jury demand.", "unknown"),
            ):
                if phrase in raw:
                    return issue, [ev.number(e)], category
        if (raw.startswith(("ao 121", "report on the filing")) and "copyright" in raw
                and "termination of" not in raw):
            return "The docket includes a copyright filing report.", [ev.number(e)], "unknown"
    return "", [], "unknown"


def record_note(case, entries):
    """Invalidate an interpretation if even one reviewed source was edited or removed."""
    note = NOTES.get(str(case.get("courtlistener_docket_id")))
    if not note:
        return None
    # A review that began mid-docket can survive the import of older pages.
    # Changes within the reviewed interval still invalidate the entire note.
    cutoff = [e for e in entries if note.get("since", "") <= ev.day(e) <= note["through"]]
    if not set(note["refs"] + note.get("issue_refs", [])) <= {ev.number(e) for e in cutoff}:
        return None
    if ev.fingerprint(cutoff) != note["digest"]:
        return None
    return note


def model_ok(case, entry):
    if entry.get("summary_method") != "claude":
        return False
    result = {k: entry.get(k) for k in ("summary", "sources")}
    return ev.supported_summary(result, ev.packet(case, entry), ev.event_type(entry))


def replay(entries):
    """'active' means continue checking. Never display it as a legal conclusion."""
    state, source = "active", None
    for e in entries:
        change = ev.status_change(e["raw_text"])
        if change:
            state, source = change, e
        elif state == "stayed" and ev.event_type(e) in {"dismissal_notice", "judgment", "grant", "denial"}:
            # A later, inconsistent event makes present-day operation uncertain.
            state, source = "active", None
    return state, source


def select(entries):
    candidates = [e for e in entries if ev.event_type(e) not in ev.ROUTINE]
    if not candidates:
        return entries[-1]
    recent = candidates[-1]
    # An agreed extension or a hearing date should not bury an actual decision.
    if ev.event_type(recent) in {"proposal", "scheduling"}:
        prior = [e for e in candidates[:-1] if ev.event_type(e) not in {"proposal", "scheduling"}]
        if prior and ev.event_type(prior[-1]) in ev.DECISIONS:
            return prior[-1]
    return recent


def build(case):
    entries = ev.ordered(case)
    by_ref = {ev.number(e): e for e in entries}
    state, authority = replay(entries)
    issue, issue_refs, category = subject(entries)
    intro = ev.text(case.get("name")) or ev.text(case.get("docket_number"))
    if not entries:
        summary = (f"Newly filed case · {intro}. The available parsed materials do not yet identify "
                   "the allegations or any court action.")
        # An old docket with no imported entries need not be a new filing.
        if case.get("docket_last_checked") or case.get("discovered_date"):
            filed = ev.day({"date": case.get("date_filed")})
            when = date.fromisoformat(filed).strftime("%B %d, %Y").replace(" 0", " ") if filed else ""
            summary = f"{intro} · {when or 'Filing date unavailable'}. Only the case record is available."
        return {"stage": "unknown", "label": "Case record only", "method": "metadata",
                "issue": "", "development": summary,
                "effect": "The caption and filing information identify the case.",
                "limit": "The complaint and later filings are needed to assess the allegations and posture.",
                "refs": [], "focus": None, "date": None, "latest": None, "count": 0, "coverage": "limited",
                "status_ref": None, "issue_refs": []}, "active", category

    note = record_note(case, entries)
    fresh = [e for e in entries if note and ev.day(e) > note["through"] and ev.event_type(e) not in ev.ROUTINE]
    if note and not fresh:
        target = by_ref[note["focus"]]
        label, stage = note["label"], note["stage"]
        development, effect, limit = note["development"], note["effect"], note["limit"]
        method, refs = "record", note["refs"].copy()
        issue, issue_refs = note.get("issue", "") or issue, note.get("issue_refs") or issue_refs
    else:
        target = select(fresh or entries)
        kind = ev.event_type(target)
        label, stage, effect, limit = READINGS[kind]
        refs = [ev.number(target)]
        if model_ok(case, target):
            development = target["summary"]
            refs.extend(s["ref"] for s in target["sources"])
            method = "claude"
        elif kind == "complaint":
            specific = issue if ev.number(target) in issue_refs else ""
            if "patent infringement" in specific:
                effect = "The filing puts infringement in dispute. It establishes no finding about use of the patent."
                limit = "The complaint and exhibits are needed to identify the patent claims and accused technology."
            development = f"{intro} — {specific or 'The docket records the filing of a complaint.'}"
            if specific:
                issue, issue_refs = "", []
            method = "record"
        else:
            development = ev.excerpt(target)
            method = "excerpt"
    status_ref = ev.number(authority) if authority else None
    if note and not fresh and not note.get("issue") and issue_refs and set(issue_refs) <= set(refs):
        # Avoid a generic restatement of a cited complaint described in the note.
        issue, issue_refs = "", []
    if state == "stayed" and stage != "stayed":
        limit += " A stay was ordered earlier. Its current scope needs confirmation."
    if state == "resolved" and stage not in {"resolved", "judgment"}:
        label = "Closure recorded"
    brief = {
        "label": label, "stage": stage, "method": method, "issue": issue,
        "issue_refs": issue_refs, "development": development, "effect": effect, "limit": limit,
        "focus": ev.number(target), "refs": list(dict.fromkeys(refs)), "date": ev.day(target),
        "latest": ev.day(entries[-1]), "count": len(entries), "status_ref": status_ref,
        "coverage": "partial" if (note or method == "claude") and len(entries) > 1 else "limited",
    }
    if note and fresh:
        brief["background"] = {"text": note["development"], "refs": note["refs"],
                               "date": ev.day(by_ref[note["focus"]])}
    return brief, state, category


def apply(case):
    brief, state, category = build(case)
    case["brief"] = brief
    case["status"] = state
    case["procedural_posture"] = brief["label"]
    date_str = brief["date"]
    when = date.fromisoformat(date_str).strftime("%b %d, %Y").replace(" 0", " ") if date_str else ""
    summary = brief["development"]
    if date_str:
        summary = f"{when} · {summary}"
    case["plain_language_summary"] = summary
    ids = brief["refs"] + brief["issue_refs"] + brief.get("background", {}).get("refs", [])
    if brief["status_ref"]:
        ids.append(brief["status_ref"])
    case["case_intelligence"] = {
        "case_theory": brief["issue"] or "Specific allegations require the underlying filings.",
        "current_posture": brief["label"] + (" · stay order recorded" if state == "stayed" else ""),
        "why_it_matters": brief["effect"], "latest_change": brief["development"],
        "latest_meaningful_event": brief["development"], "latest_meaningful_event_date": date_str,
        "claim_category": category,
        "claims_asserted": [brief["issue"]] if brief["issue"].startswith("The complaint alleges") else [],
        "ai_conduct_alleged": None,
        "works_or_data_at_issue": None, "technology_or_model_at_issue": None,
        "procedural_stage": brief["stage"], "pending_motion_or_next_event": None,
        "related_cases": [], "confidence_level": "medium" if brief["coverage"] == "partial" else "low",
        "missing_information": [brief["limit"]],
        "source_references": [{"entry_number": ev.number(e), "date": ev.day(e)}
                              for e in ev.ordered(case) if ev.number(e) in ids],
    }
    return case


def refresh_history(cases, updates):
    """Recompute derived text only. No network, changes to raw data or checkpoint writes."""
    index = {}
    for case in cases:
        rulings = []
        for entry in ev.ordered(case):
            if not model_ok(case, entry):
                entry.pop("sources", None)
                entry["summary_method"] = "excerpt"
                entry["summary"] = ev.excerpt(entry)
            entry["significance"] = ev.significance(entry)
            index[(case["id"], ev.number(entry), ev.day(entry))] = entry
            if entry["significance"] == "significant_ruling":
                rulings.append({"entry_number": ev.number(entry), "date": ev.day(entry),
                                "description": READINGS[ev.event_type(entry)][0],
                                "summary": entry["summary"], "significance": entry["significance"]})
        case["key_rulings"] = rulings
    for update in updates:
        entry = index.get((update.get("case_id"), str(update.get("entry_number")), update.get("entry_date")))
        if entry:
            for field in ("summary", "summary_method", "significance"):
                update[field] = entry[field]
        else:
            # Keep unmatched legacy metadata for reconciliation. Never synthesize evidence.
            update["summary_method"] = "unmatched"
            update["summary"] = "No matching docket source is stored for this update."
            update["significance"] = "minor_update"


def errors(case):
    """Validate against recomputed sources, not fields asserted by a generated brief."""
    entries = ev.ordered(case)
    ids = {ev.number(e) for e in entries}
    if len(ids) != len(case.get("docket_entries", [])):
        return ["invalid dates, duplicate entry references or missing docket evidence"]
    expected = apply(dict(case))
    problems = [f"stale or unsupported {key}" for key in
                ("brief", "case_intelligence", "plain_language_summary", "status", "procedural_posture")
                if case.get(key) != expected[key]]
    b = expected["brief"]
    refs = set(b["refs"] + b["issue_refs"] + b.get("background", {}).get("refs", []))
    if not refs <= ids or (ids and b["focus"] not in refs):
        problems.append("brief has an unresolved source")
    for e in entries:
        if e.get("summary_method") not in {"claude", "excerpt"}:
            problems.append(f"unverified source method for entry {ev.number(e)}")
        if e.get("summary_method") == "claude" and not model_ok(case, e):
            problems.append(f"unsupported AI text for entry {ev.number(e)}")
        if e.get("summary_method") == "excerpt" and e.get("summary") != ev.excerpt(e):
            problems.append(f"incorrect source excerpt for entry {ev.number(e)}")
        if e.get("summary_method") and e.get("significance") != ev.significance(e):
            problems.append(f"unsupported significance for entry {ev.number(e)}")
    return problems
