"""Release 1 regressions. All test data is local and never calls an API."""

import json
import unittest
from unittest.mock import patch

from scripts import evidence as ev
from scripts import summarize


def entry(n, raw, day="2026-10-01"):
    return {"entry_number": str(n), "date": day, "raw_text": raw}


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.motion = entry(35, "MOTION to Dismiss Amended Complaint filed by Apple.", "2026-07-28")
        self.opposition = entry(46, "OPPOSITION/RESPONSE re 35 Motion to Dismiss.", "2026-08-24")
        self.hearing = entry(57, "Minute Entry Motion Hearing re 35 MOTION to Dismiss.")
        self.order = entry(61, "ORDER by Judge Richard Seeborg denying 35 Motion to Dismiss.", "2026-10-09")
        self.case = {"name": "Example v. Apple", "court": "N.D. Cal.", "status": "resolved",
                     "key_rulings": [{"summary": "future leak"}], "plain_language_summary": "future leak",
                     "docket_entries": [self.order, self.motion, self.hearing, self.opposition]}
        self.good = {"summary": "The court denied Apple’s motion to dismiss the amended complaint.",
                     "sources": [{"ref": "61", "quote": "denying 35 Motion to Dismiss"},
                                 {"ref": "35", "quote": "MOTION to Dismiss Amended Complaint filed by Apple."}]}

    def test_context_follows_motion_without_importing_present_day_state(self):
        earlier = ev.packet(self.case, self.opposition)
        self.assertEqual(["35"], [e["ref"] for e in earlier["earlier"]])
        self.assertNotIn("future leak", json.dumps(earlier))
        self.assertNotIn("resolved", json.dumps(earlier))
        self.assertEqual(["35", "46", "57"], [e["ref"] for e in ev.packet(self.case, self.order)["earlier"]])

    def test_same_day_ordering_requires_two_known_numbers(self):
        self.assertTrue(ev.before(entry(56, "earlier"), self.hearing))
        self.assertFalse(ev.before(entry(58, "later"), self.hearing))
        self.assertFalse(ev.before(entry(479193924, "unknown order"), self.hearing))
        self.assertFalse(ev.before(self.hearing, entry(479193924, "unknown order")))
        self.assertFalse(ev.before(entry(4, "missing day", ""), self.hearing))

    def test_citations_with_mismatched_or_missing_support_fail(self):
        context = ev.packet(self.case, self.order)
        self.assertTrue(ev.supported_summary(self.good, context, "denial"))
        for bad in ([], [{"ref": "61", "quote": "granting 35 Motion to Dismiss"}],
                    self.good["sources"][1:], [None], [{"ref": "999", "quote": self.order["raw_text"]}]):
            self.assertFalse(ev.supported_summary({**self.good, "sources": bad}, context, "denial"))

    @patch.object(summarize, "anthropic_message")
    def test_failed_repair_discards_entire_model_result(self, message):
        message.return_value = json.dumps({**self.good, "summary": "The court dismissed with prejudice.",
                                           "posture_update": "Settled", "significance": "case_resolved"})
        result = summarize.summarize_entry(None, self.case, self.order)
        self.assertEqual(2, message.call_count)
        self.assertEqual("excerpt", result["summary_method"])
        self.assertIn("denying", result["summary"])
        self.assertNotIn("posture_update", result)
        self.assertNotIn("key_holding", result)
        self.assertNotEqual("case_resolved", result["significance"])

    def test_no_alternative_outcomes_or_deadlines_even_with_real_quotes(self):
        context = ev.packet(self.case, self.order)
        for line in ["The court granted the motion to dismiss.", "The court denied the motion to dismiss with prejudice.",
                     "The court denied the motion to dismiss and Apple must answer in 14 days.",
                     "The court denied the motion to dismiss and ruled that Apple infringed.",
                     "The court denied the motion to dismiss. The case settled."]:
            self.assertFalse(ev.supported_summary({**self.good, "summary": line}, context, "denial"))

    @patch.object(summarize, "anthropic_message")
    def test_malformed_then_supported_repair(self, message):
        message.side_effect = ["bad JSON", json.dumps(self.good)]
        result = summarize.summarize_entry(None, self.case, self.order)
        self.assertEqual("claude", result["summary_method"])
        self.assertIn("OPPOSITION", message.call_args_list[0].args[1])

    def test_do_not_change_case_status_from_out_of_scope_activity(self):
        for raw in ["NOTICE of Voluntary Dismissal as to Warner Music", "ORDER setting settlement conference.",
                    "ORDER to show cause why this case is stayed.", "ORDER staying discovery pending dismissal.",
                    "PROPOSED ORDER this case is dismissed.", "ORDER the case is dismissed as to A only.",
                    "MOTION to stay proceedings", "ORDER granting 21 Motion to Dismiss.",
                    "ORDER denying motion to stay this case", "ORDER denying in part and granting in part",
                    "NOTICE of judgment in another case", "Mandate issued and case remanded.",
                    "ORDER the complaint is dismissed with leave to amend."]:
            self.assertIsNone(ev.status_change(raw), raw)

    def test_distinguish_decisions_from_mentions(self):
        examples = {
            "ORDER granting 35 motion to dismiss.": "grant",
            "ORDER granting 46 stipulation regarding briefing on the motion to dismiss.": "scheduling",
            "ORDER plaintiff may amend after motion to dismiss. Remote access granted.": "order",
            "MOTION to Stay Discovery pending Motion to Dismiss": "discovery_request",
            "MOTION for leave to file surreply on motion to dismiss": "request",
            "MOTION for additional pages re motion to dismiss": "request",
            "MOTION for oral argument on motion to dismiss": "request",
            "MEMORANDUM in support re 38 motion to dismiss": "briefing",
            "ORDER Motion to Dismiss 19 is denied as moot.": "moot",
        }
        for raw, expected in examples.items():
            self.assertEqual(expected, ev.event_type(entry(3, raw)), raw)
