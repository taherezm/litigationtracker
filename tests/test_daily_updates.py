import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from scripts import update_dockets as poll
from scripts import run_docket_update_passes as runner
from scripts.summarize import docket_floor_from_case_checkpoints


def docket(n, last_checked="2026-12-11"):
    return {"id": str(n), "courtlistener_docket_id": str(n), "docket_last_checked": last_checked,
            "date_filed": "2026-03-15", "docket_entries": []}


class DailyChecks(unittest.TestCase):
    def test_recent_activity_first_and_no_starvation(self):
        cases = [docket(n) for n in range(112)]
        recent = {str(n) for n in range(74, 112)}
        first = poll.daily_batch(cases, recent, 28, "2026-12-01")
        self.assertEqual(first[0]["id"], "74")
        self.assertEqual(first[14]["id"], "0")
        seen = set()
        for i in range(8):
            batch = poll.daily_batch(cases, recent, 28, "2026-12-01")
            for case in batch:
                seen.add(case["id"])
                case["docket_last_checked"] = f"2026-12-{12 + i // 2}"
        self.assertEqual(len(seen), 112)

    def test_priority_miss_cannot_mark_an_unpolled_docket_as_checked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cases = root / "cases.json"
            cases.write_text(json.dumps([docket(1), docket(2), docket(3)]))
            client = Mock()
            client.get_json.side_effect = [
                {"results": [{"docket_id": 3}, {"docket_id": 999}]},
                {"results": [], "next": None}, {"results": [], "next": None},
            ]
            with (patch.multiple(poll, CASES_PATH=cases, UPDATES_PATH=root/"updates.json",
                                 LAST_RUN_PATH=root/"last_run.json"),
                  patch.dict(os.environ, {"COURTLISTENER_API_KEY": "test", "MAX_DIRECT_DOCKETS": "2"}),
                  patch.object(poll, "utc_now", return_value=datetime(2026, 12, 13, tzinfo=timezone.utc)),
                  patch.object(poll, "CourtListenerClient", return_value=client)):
                poll.main()
            self.assertEqual(client.get_json.call_count, 3)
            self.assertEqual([c["docket_last_checked"] for c in json.loads(cases.read_text())],
                             ["2026-12-13", "2026-12-11", "2026-12-13"])
            state = json.loads((root/"last_run.json").read_text())
            self.assertEqual(state["dockets_checked"], 2)
            self.assertEqual(state["docket_rotation_remaining"], 1)
            self.assertFalse(state["docket_update_complete"])

    def test_lookup_failure_leaves_oldest_first(self):
        client = Mock()
        client.get_json.side_effect = ValueError("malformed")
        cases = [docket(1), docket(2, "2026-12-01")]
        hints = poll.recent_docket_ids(client, cases, datetime.now(timezone.utc).date())
        self.assertEqual(hints, set())
        self.assertEqual(poll.daily_batch(cases, hints, 1, "2026-09-01"), [cases[1]])

    def test_budget_is_per_job_when_normal_batch_completed(self):
        state = {"docket_rotation_remaining": 84, "docket_update_complete": False}
        with (patch.object(runner, "run_script") as run, patch.object(runner, "load_last_run", return_value=state),
              patch.object(runner, "write_last_run")):
            runner.main()
        self.assertEqual([c.args[0] for c in run.call_args_list], ["scripts/update_dockets.py", "scripts/summarize.py"])

    def test_metadata_only_case_needs_its_own_first_poll(self):
        c = docket(1, None)
        poll.seed_missing_case_checkpoints([c], "2026-12-01")
        self.assertIsNone(c["docket_last_checked"])
        self.assertEqual(poll.case_since_date(c, "2026-12-01"), c["date_filed"])

    def test_partial_first_poll_can_resume_before_a_transfer_without_duplicates(self):
        c = dict(docket(1, None), docket_backlog=True, docket_entries=[{"entry_number": "12"}])
        poll.seed_missing_case_checkpoints([c], "2026-12-01")
        self.assertIsNone(c["docket_last_checked"])
        client = Mock()
        older = {"entry_number": 1, "date_filed": "2025-12-03", "description": "COMPLAINT"}
        client.get_json.side_effect = [
            {"results": [{"entry_number": 12, "description": "ORDER"}], "next": "/page2"},
            {"results": [older], "next": None},
        ]
        since = poll.case_since_date(c, "2026-12-01")
        self.assertEqual(poll.fetch_new_entries(client, "1", since, {"12"}, 10), ([older], True, False))
        self.assertNotIn("date_filed__gte", client.get_json.call_args_list[0].kwargs["params"])
        c["docket_last_checked"] = "2026-12-05"
        self.assertEqual(poll.case_since_date(c, "2026-12-01"), "2026-12-03")

    def test_mailing_receipts_with_addresses_are_skipped_but_orders_are_retained(self):
        receipt = "***DOCUMENT MAILED 18 Notice of Standing Order placed in U.S. Mail to an address."
        self.assertFalse(poll.entry_text({"description": receipt}))
        self.assertEqual(poll.entry_text({"description": "NOTICE OF STANDING ORDER"}), "NOTICE OF STANDING ORDER")

    def test_terminal_cases_do_not_pin_active_checkpoint(self):
        closed = dict(docket(1, "2026-01-10"), status="resolved")
        self.assertEqual(docket_floor_from_case_checkpoints([closed, docket(2)]), "2026-12-11")
        closed["docket_backlog"] = True
        self.assertEqual(docket_floor_from_case_checkpoints([closed, docket(2)]), "2026-01-10")

    def test_malformed_pages_cannot_be_treated_as_a_complete_poll(self):
        client = Mock()
        client.get_json.return_value = {"error": "missing results"}
        with self.assertRaises(ValueError):
            poll.fetch_new_entries(client, "100", "2026-12-01", set(), 100)
