"""Link a transferred civil action only when both courts document the move."""

from __future__ import annotations

import re
from collections import Counter, defaultdict

try:
    from scripts import evidence as ev
except ModuleNotFoundError:
    import evidence as ev


CIVIL_NUMBER = r"\d+:\d{2}-cv-\d+"
RECEIPT = re.compile(
    r"^(?:MDL )?(?:CASE )?TRANSFERRED IN from the United States District Court - "
    r"District of ([A-Za-z. ]+); Case Number: (" + CIVIL_NUMBER + r")\.(?= |$)",
    re.I,
)
DIRECTIONS = {"N": "Northern", "S": "Southern", "E": "Eastern", "W": "Western",
              "C": "Central", "M": "Middle"}
EXCLUDE = re.compile(r"\b(?:subpoena|quash|ancillary|proposed|in part|in error|vacated|rescinded)\b", re.I)
DOCKET_URL = re.compile(r"https://(?:www\.)?courtlistener\.com/docket/([1-9]\d*)/(?:[\w-]+/?)?")


def district_names(case):
    """Return the court's names as used in a clerk's receipt and a transfer order."""
    court = ev.text(case.get("court_full") or case.get("court"))
    match = re.fullmatch(r"District Court, (?:([NSEWCM])\.)?D\. (.+)", court)
    if not match:
        return None
    direction = DIRECTIONS.get(match[1], "")
    state = match[2]
    return f"{state} {direction}".strip().lower(), f"{direction} District of {state}".strip()


def transfer_order(entry, destination):
    raw = ev.text(entry.get("raw_text"))
    if not ev.court_entry(raw) or EXCLUDE.search(raw):
        return False
    return re.match(
        r"^(?:certified copy of (?:conditional )?transfer |opinion and )?order[.:]? "
        r"(?:transferring (?:this|the) (?:case|action)|(?:this|the) (?:case|action) is (?:hereby )?transferred)"
        r" to (?:the )?" + re.escape(destination) + r"\b", raw, re.I,
    ) is not None


def unique_chains(candidates):
    """Only publish complete, unbranched chains. Cycles have no starting node."""
    incoming = Counter(target for choices in candidates.values() for target in choices)
    links = {}
    for source in candidates.keys() - incoming.keys():
        chain = {}
        received = ""
        while source in candidates:
            choices = candidates[source]
            if len(choices) != 1:
                break
            target, (order, receipt) = next(iter(choices.items()))
            # An order copied from an earlier docket can predate receipt here.
            if incoming[target] != 1 or ev.day(order) < received:
                break
            chain[source] = {
                "to_docket_id": target,
                "order_entry": ev.number(order),
                "receipt_entry": ev.number(receipt),
            }
            received = ev.day(receipt)
            source = target
        else:
            links.update(chain)
    return links


def verified_transfers(cases):
    """Index exact originating court + number cited in an incoming transfer receipt.

    Require the sending court's whole-action order to name the receiving
    district. When it links to a transferred copy, that docket ID must agree.
    Never use summaries, captions, MDL associations or party names as evidence.
    """
    by_id = {}
    origins = defaultdict(list)
    ids = Counter(ev.text(c.get("courtlistener_docket_id")) for c in cases if isinstance(c, dict))
    for case in cases:
        if not isinstance(case, dict):
            continue
        docket = ev.text(case.get("courtlistener_docket_id"))
        number = ev.text(case.get("docket_number")).lower()
        names = district_names(case)
        # A miscellaneous subpoena matter is distinct from the civil action.
        if not names or not re.fullmatch(CIVIL_NUMBER, number):
            continue
        origins[names[0], number].append(docket)
        if docket.isdigit() and ids[docket] == 1:
            by_id[docket] = case

    candidates = defaultdict(dict)
    for target, case in by_id.items():
        district, destination = district_names(case)
        for receipt in ev.ordered(case):
            raw = ev.text(receipt["raw_text"])
            match = RECEIPT.match(raw)
            if not match or EXCLUDE.search(raw) or "[transferred from" in raw.lower():
                continue
            origin = (match[1].lower(), match[2].lower())
            senders = origins.get(origin, [])
            if len(senders) != 1 or senders[0] not in by_id or origin[0] == district:
                continue
            source = senders[0]
            orders = [e for e in ev.ordered(by_id[source])
                      if ev.day(e) <= ev.day(receipt) and transfer_order(e, destination)]
            if not orders:
                continue
            linked = [e for e in orders if e.get("source_url")]
            urls = [DOCKET_URL.fullmatch(ev.text(e["source_url"])) for e in linked]
            if any(not url or url[1] != target for url in urls):
                continue
            candidates[source][target] = ((linked or orders)[-1], receipt)

    return unique_chains(candidates)
