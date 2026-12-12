"""Read three public entries and check the actual production Claude adapter, without publishing."""

import json
import shutil
import tempfile
from pathlib import Path

from anthropic import Anthropic

from scripts import evidence, summarize, update_dockets
from scripts.cl_client import CourtListenerClient, RequestLedger

SAMPLES = (
    ("73145933", "61", "denial"),
    ("74694928", "23", "moot"),
    ("74728439", "38", "dismissal_request"),
)


def check(client, model, cases, docket, ref, kind):
    case = next(c for c in cases if str(c["courtlistener_docket_id"]) == docket)
    target = next(e for e in case["docket_entries"] if evidence.number(e) == ref)
    # Same v4 endpoint, response normalization, client, credentials and quota ledger as polling.
    page = client.get_json(update_dockets.DOCKET_ENTRIES_URL,
                           params={"docket": docket, "entry_number": ref, "date_filed__gte": target["date"],
                                   "date_filed__lte": target["date"],
                                   "order_by": "-entry_number", "page_size": 50})
    rows = [r for r in page["results"] if update_dockets.normalize_entry_number(r) == ref]
    if len(rows) != 1:
        print(f"Expected one docket match, received {len(rows)} of {len(page['results'])} rows")
        return False
    item = rows[0]
    if update_dockets.entry_date(item) != target["date"] or update_dockets.entry_text(item) != target["raw_text"]:
        raise ValueError("docket mismatch")
    target["raw_text"] = update_dockets.entry_text(item)
    print(f"CourtListener v4 OK, docket {docket}, entry {ref}, date and text matched")
    if evidence.event_type(target) != kind:
        raise ValueError("unexpected event type")
    result = summarize.summarize_entry(model, case, target)
    if result["summary_method"] != "claude":
        print(f"Claude citation checks failed for {docket} #{ref}, fallback selected")
        return False
    print(f"Claude Messages OK, {kind}, {len(result['sources'])} checked quote(s)")
    print(result["summary"])
    return True


def main():
    cases = json.loads(summarize.CASES_PATH.read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp) / "requests.json"
        shutil.copyfile(summarize.DATA_DIR / "cl_request_log.json", dest)
        client = CourtListenerClient(summarize.require_env("COURTLISTENER_API_KEY"), ledger=RequestLedger(dest),
                                     time_budget_seconds=90)
        model = Anthropic(api_key=summarize.require_env("ANTHROPIC_API_KEY"), timeout=30, max_retries=0)
        passed = 0
        for sample in SAMPLES:
            try:
                passed += check(client, model, cases, *sample)
            except Exception as exc:
                status = getattr(getattr(exc, "response", None), "status_code", None)
                print(f"Sample {sample[0]} failed ({type(exc).__name__}, HTTP {status})")
        print(f"Passed {passed}/{len(SAMPLES)} live examples")
        return int(passed != len(SAMPLES))


if __name__ == "__main__":
    raise SystemExit(main())
