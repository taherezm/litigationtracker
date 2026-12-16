"""Offline integration tests, including the original sidebar review regressions."""

import json
import os
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts import briefs, evidence, regenerate_case_summaries as regenerate, summarize
from scripts.case_intelligence import refresh_case_intelligence
from scripts.validate_tracker_data import validate_cases

DATA = Path(__file__).resolve().parents[1] / "data"


def fixture(text, n=1, date="2026-10-01", **extra):
    return {"date": date, "raw_text": text, "entry_number": str(n), **extra}


def record(*entries):
    return {"id": "example", "name": "Example v. Acme", "court": "District court",
            "docket_number": "1:25-cv-00444", "status": "active",
            "docket_entries": list(entries), "date_filed": "2025-10-01"}


class BriefTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = json.loads((DATA / "cases.json").read_text())
        cls.by_id = {c["id"]: c for c in cls.cases}

    def test_local_rebuild_is_repeatable_without_changing_evidence_or_checkpoints(self):
        cases = deepcopy(self.cases)
        updates = json.loads((DATA / "updates.json").read_text())
        snapshot = [(c["id"], c.get("docket_last_checked"), c.get("last_updated"),
                     evidence.fingerprint(evidence.ordered(c))) for c in cases]
        briefs.refresh_history(cases, updates)
        regenerate.regenerate_cases(cases, updates)
        self.assertEqual([], validate_cases(cases))
        first = deepcopy((cases, updates))
        briefs.refresh_history(cases, updates)
        regenerate.regenerate_cases(cases, updates)
        self.assertEqual(first, (cases, updates))
        self.assertEqual(snapshot, [(c["id"], c.get("docket_last_checked"), c.get("last_updated"),
                                     evidence.fingerprint(evidence.ordered(c))) for c in cases])

    def test_every_history_packet_uses_only_earlier_entries(self):
        for c in self.cases:
            rows = evidence.ordered(c)
            index = {evidence.number(e): e for e in rows}
            for e in rows:
                context = evidence.packet(c, e)
                self.assertLessEqual(len(context["earlier"]), 7)
                for ref in context["earlier"]:
                    earlier = index[ref["ref"]]
                    self.assertTrue(evidence.before(earlier, e))
                    self.assertIn(ref["text"], evidence.text(earlier["raw_text"]))

    def test_dated_notes_distinguish_motion_status_and_scope(self):
        # Assert the supported reading at the snapshot, even once later filings arrive.
        for slug, label, focus in (
            ("ted-entertainment-inc-v-apple-inc", "Dismissal denied", "61"),
            ("druyan-sagan-associates-inc-v-luma-ai-inc", "Motion moot", "23"),
            ("kogon-v-google-llc", "Dismissal briefing", "32"),
            ("shakespeare-v-anthropic-pbc", "Discovery pause requested", "73"),
            ("sony-music-publishing-us-llc-v-anthropic-pbc", "Briefing schedule", "49"),
            ("lowery-v-suno-inc", "Renewed dismissal motion", "38"),
            ("chicken-soup-for-the-soul-llc-v-meta-platforms-inc", "Expert discovery", "177"),
            ("anthropic-pbc-v-abnormal-ai-inc", "Conference scheduled", "36"),
            ("round-hill-music-lp-v-suno-inc", "Amended complaint", "45"),
            ("fali-rehab-equipment-llc-v-210-innovation-llc", "Pretrial schedule", "5"),
            ("beaulier-v-meta-platforms-inc", "Dismissal motion granted", "32"),
            ("amazon-com-services-llc-v-perplexity-ai-inc", "Injunction vacated", "61"),
        ):
            c = self.by_id[slug]
            note = briefs.NOTES[str(c["courtlistener_docket_id"])]
            self.assertEqual((note["label"], note["focus"]), (label, focus))
            self.assertTrue(note["limit"])
            self.assertIn(focus, note["refs"])
            if briefs.record_note(c, evidence.ordered(c)) and not any(
                evidence.day(e) > note["through"] for e in c["docket_entries"]
            ):
                b, state, _ = briefs.build(c)
                self.assertEqual((b["label"], b["focus"]), (label, focus))
                self.assertNotEqual(state, "resolved")

    def test_bare_closure_then_reopening_in_reverse_input_order(self):
        c = record(fixture("ORDER The case is reopened.", 5), fixture("Civil Case Terminated.", 4))
        refresh_case_intelligence(c)
        self.assertEqual("active", c["status"])
        self.assertEqual("5", c["brief"]["status_ref"])
        self.assertEqual("Proceedings resumed", c["brief"]["label"])

    def test_clerk_closure_referencing_a_notice_requires_unqualified_termination(self):
        notice = fixture("NOTICE of Voluntary Dismissal", 28, "2026-10-09")
        closed = fixture("***Civil Case Terminated pursuant to 28 . (akw, COURT STAFF) (Filed on 10/13/2026)",
                         481949001, "2026-10-13", unnumbered=True)
        self.assertEqual(briefs.replay([notice]), ("active", None))
        self.assertEqual(briefs.replay([notice, closed]), ("resolved", closed))
        self.assertIsNone(evidence.status_change("Civil Case Terminated pursuant to 28 as to one defendant."))
        self.assertIsNone(evidence.status_change("Civil Case Terminated pursuant to 28. (only as to A)"))

    def test_backfill_keeps_a_dated_review_only_while_the_reviewed_window_matches(self):
        order = fixture("ORDER denying 5 Motion to Dismiss.", 6)
        c = dict(record(order), courtlistener_docket_id="partial")
        note = {"since": order["date"], "through": order["date"], "digest": evidence.fingerprint([order]),
                "refs": ["6"], "focus": "6"}
        with patch.dict(briefs.NOTES, {"partial": note}):
            c["docket_entries"].append(fixture("COMPLAINT", 1, "2026-09-05"))
            self.assertEqual(briefs.record_note(c, evidence.ordered(c)), note)
            order["raw_text"] = "ORDER granting 5 Motion to Dismiss."
            self.assertIsNone(briefs.record_note(c, evidence.ordered(c)))
            c["docket_entries"].pop(0)
            self.assertIsNone(briefs.record_note(c, evidence.ordered(c)))

    def test_no_case_closure_from_proposal_or_partial_order(self):
        for raw in ("ORDER this action is dismissed with leave to amend.",
                    "ORDER the case is dismissed against defendant A only.",
                    "ORDER denying motion to dismiss. A settlement conference is scheduled.",
                    "NOTICE the action is hereby stayed.", "ORDER this case is dismissed in part.",
                    "ORDER staying only discovery.", "STIPULATION WITH PROPOSED ORDER to stay deadlines."):
            with self.subTest(raw=raw):
                c = record(fixture(raw, summary="Settled", significance="case_resolved"))
                c["status"] = "resolved"
                c["key_rulings"] = [{"summary": "Settled."}]
                refresh_case_intelligence(c)
                self.assertEqual("active", c["status"])
                self.assertNotIn("Settled", c["plain_language_summary"])

    def test_missing_source_does_not_get_called_a_ruling(self):
        c = record()
        c["key_rulings"] = [{"summary": "Court granted the motion."}]
        refresh_case_intelligence(c, [{"summary": "A final judgment was entered."}])
        self.assertEqual(c["brief"]["method"], "metadata")
        self.assertEqual(c["brief"]["refs"], [])
        self.assertEqual(c["case_intelligence"]["confidence_level"], "low")

    def test_multicase_and_erroneous_filing(self):
        c = record(fixture("FILING ERROR - COMPLAINT against Acme. Copyright."))
        self.assertEqual(briefs.subject(c["docket_entries"])[0], "")
        e = fixture("ORDER: in case 1:20-cv-04000 other request denied as moot. Filed in associated cases: A, B")
        self.assertEqual(evidence.event_type(e), "order")
        self.assertIsNone(evidence.status_change(e["raw_text"]))

    def test_no_matching_update_stays_unmatched(self):
        c = record(fixture("MOTION to dismiss filed by Acme.", 5))
        updates = [{"case_id": "example", "entry_number": "5", "entry_date": "2025-01-01",
                    "summary": "Judge dismissed the case."}]
        briefs.refresh_history([c], updates)
        self.assertEqual("unmatched", updates[0]["summary_method"])
        self.assertNotIn("dismissed", updates[0]["summary"])

    def test_changed_text_invalidates_note_and_later_evidence_becomes_the_focus(self):
        e = fixture("ORDER denying 5 Motion to Dismiss.", 6)
        c = record(e)
        c["courtlistener_docket_id"] = "123-test"
        note = {"digest": evidence.fingerprint([e]), "through": e["date"], "focus": "6",
                "refs": ["6"], "stage": "significant_ruling", "label": "Earlier order",
                "development": "The court denied dismissal.", "effect": "Effect.", "limit": "Limits."}
        with patch.dict(briefs.NOTES, {"123-test": note}):
            c["docket_entries"].append(fixture("NOTICE OF APPEARANCE", 7, "2026-10-02"))
            self.assertEqual(briefs.build(c)[0]["label"], "Earlier order")
            c["docket_entries"].append(fixture("ANSWER filed by Acme.", 8, "2026-10-03"))
            brief, _, _ = briefs.build(c)
            self.assertEqual(brief["focus"], "8")
            self.assertEqual(brief["background"]["refs"], ["6"])
            e["raw_text"] = "ORDER granting 5 Motion to Dismiss."
            self.assertNotIn("background", briefs.build(c)[0])

    def test_validator_catches_stale_labels_and_grounding(self):
        c = record(fixture("ORDER denying 5 Motion to Dismiss.", 6))
        briefs.refresh_history([c], [])
        refresh_case_intelligence(c)
        self.assertEqual([], briefs.errors(c))
        c["status"] = "resolved"
        c["brief"]["refs"] = ["999"]
        c["docket_entries"][0]["summary"] = "Motion granted."
        self.assertGreaterEqual(len(briefs.errors(c)), 3)

    def test_invalid_regeneration_leaves_files_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            cases, updates, last = [Path(tmp) / name for name in ("cases.json", "updates.json", "last_run.json")]
            bad = record(fixture("ORDER one."), fixture("ORDER two."))
            original = json.dumps([bad])
            cases.write_text(original)
            updates.write_text("[]")
            last.write_text("{}")
            with patch.multiple(regenerate, CASES_PATH=cases, UPDATES_PATH=updates, LAST_RUN_PATH=last):
                self.assertEqual(1, regenerate.main())
            self.assertEqual(cases.read_text(), original)
            self.assertEqual(updates.read_text(), "[]")

    def test_three_live_summary_wordings_remain_compatible_with_local_citations(self):
        # Public sentences from the preview check. Quotes here are independent
        # local fixtures taken from the corresponding stored docket descriptions.
        samples = [
            ("ted-entertainment-inc-v-apple-inc", "61",
             "The court denied Apple, Inc.'s motion to dismiss the amended complaint filed against it by Ted Entertainment, Inc.",
             {"61": "denying 35 Motion to Dismiss", "35": "MOTION to Dismiss Amended Complaint filed by Apple, Inc."}),
            ("druyan-sagan-associates-inc-v-luma-ai-inc", "23",
             "The court denied as moot defendant Luma AI, Inc.'s motion to dismiss in light of the filed First Amended Complaint.",
             {"23": "in light of the filed First Amended Complaint 22, the Motion to Dismiss 19 is denied as moot.",
              "19": "filed by Defendant Luma AI, Inc."}),
            ("lowery-v-suno-inc", "38", "Suno, Inc. filed a motion to dismiss the amended complaint in Lowery v. Suno, Inc.",
             {"38": "MOTION to Dismiss the Amended Complaint by Suno, Inc."}),
        ]
        for slug, ref, summary, quotes in samples:
            c = self.by_id[slug]
            e = next(e for e in c["docket_entries"] if evidence.number(e) == ref)
            result = {"summary": summary, "sources": [{"ref": k, "quote": v} for k, v in quotes.items()]}
            self.assertTrue(evidence.supported_summary(result, evidence.packet(c, e), evidence.event_type(e)), slug)

    def test_unsupported_reason_and_unrelated_actor_are_rejected(self):
        e = fixture("ORDER denying 5 Motion to Dismiss.", 6)
        evidence_packet = evidence.packet(record(e), e)
        for line in ("The court denied the motion to dismiss because Acme lost.",
                     "The court denied the motion to dismiss and found a violation.",
                     "The court denied Amazon’s motion to dismiss."):
            result = {"summary": line, "sources": [{"ref": "6", "quote": e["raw_text"]}]}
            self.assertFalse(evidence.supported_summary(result, evidence_packet, "denial"))

    def test_new_activity_runs_through_claude_adapter_and_rebuild(self):
        c = record(fixture("MOTION to Dismiss Amended Complaint filed by Acme.", 5),
                   fixture("ORDER denying 5 Motion to Dismiss.", 6, "2026-10-02"))
        c["docket_entries"][0].update(summarize.fallback_summary(c["docket_entries"][0]))
        with tempfile.TemporaryDirectory() as tmp:
            cases, updates, last = [Path(tmp) / name for name in ("cases.json", "updates.json", "last_run.json")]
            cases.write_text(json.dumps([c]))
            updates.write_text(json.dumps([{"case_id": c["id"], "entry_number": "6", "entry_date": "2026-10-02"}]))
            last.write_text("{}")
            content = {"summary": "The court denied Acme’s motion to dismiss the amended complaint.",
                       "sources": [{"ref": "6", "quote": "denying 5 Motion to Dismiss"},
                                   {"ref": "5", "quote": "MOTION to Dismiss Amended Complaint filed by Acme."}]}
            with patch.multiple(summarize, CASES_PATH=cases, UPDATES_PATH=updates, LAST_RUN_PATH=last), \
                    patch.dict(os.environ, {"ANTHROPIC_API_KEY": "test", "LEGAL_AI_MODEL": "test"}), \
                    patch.object(summarize, "Anthropic") as mock:
                send = mock.return_value.messages.create
                send.return_value = SimpleNamespace(content=[SimpleNamespace(text=json.dumps(content))])
                summarize.main()
                summarize.main()
                send.assert_called_once()
            result = json.loads(cases.read_text())[0]
            self.assertEqual("claude", result["brief"]["method"])
            self.assertEqual(["6", "5"], result["brief"]["refs"])
            self.assertEqual("active", result["status"])
            self.assertEqual(content["summary"], json.loads(updates.read_text())[0]["summary"])
            self.assertEqual([], validate_cases([result]))
