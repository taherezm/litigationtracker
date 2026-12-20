"""Offline evidence and publication checks for whole-case transfers."""

import json
import unittest
from copy import deepcopy
from pathlib import Path

from scripts.case_intelligence import refresh_all_case_intelligence
from scripts.case_transfers import verified_transfers
from scripts.validate_tracker_data import validate_cases


def entry(number, raw, date="2026-10-01", **extra):
    return {"entry_number": str(number), "date": date, "raw_text": raw, **extra}


def civil(docket, court, number, *entries):
    return {"courtlistener_docket_id": docket, "court": "District Court, " + court,
            "docket_number": number, "docket_entries": list(entries)}


def receipt(number, district, original):
    return entry(number, "CASE TRANSFERRED IN from the United States District Court - "
                         f"District of {district}; Case Number: {original}. Original file received.")


class TransferTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        records = json.loads((Path(__file__).resolve().parents[1] / "data/cases.json").read_text())
        cls.by_id = {c["courtlistener_docket_id"]: c for c in records}

    def test_emmerich_is_derived_from_both_dockets_and_can_be_invalidated(self):
        sender, receiver = deepcopy([self.by_id["74915508"], self.by_id["75500386"]])
        sender.pop("case_transfer", None)
        cases = [receiver, sender]
        refresh_all_case_intelligence(cases)
        self.assertEqual(sender["case_transfer"], {
            "to_docket_id": "75500386", "order_entry": "18", "receipt_entry": "19",
        })
        self.assertEqual([], validate_cases(cases))

        order = next(e for e in sender["docket_entries"] if e["entry_number"] == "18")
        order["source_url"] = "https://www.courtlistener.com/docket/99999999/different-case/"
        self.assertTrue(any("case_transfer" in error for error in validate_cases(cases)))
        refresh_all_case_intelligence(cases)
        self.assertNotIn("case_transfer", sender)

    def test_subpoena_transfer_and_closure_do_not_propagate_to_the_main_action(self):
        main, subpoena = deepcopy([self.by_id["74812464"], self.by_id["74958474"]])
        # Replay the snapshot at the time of the ancillary proceeding's closure.
        for case in (main, subpoena):
            case["docket_entries"] = [e for e in case["docket_entries"] if e["date"] <= "2026-11-05"]
        refresh_all_case_intelligence([main, subpoena])
        self.assertEqual(("active", "resolved"), (main["status"], subpoena["status"]))
        self.assertNotIn("case_transfer", main)
        self.assertNotIn("case_transfer", subpoena)

    def test_chain_uses_explicit_orders_and_receipts_even_when_the_caption_changes(self):
        a = civil("11", "D. Utah", "2:26-cv-00016", entry(3, "ORDER transferring this case to the District of Oregon."))
        b = civil("12", "D. Oregon", "1:26-cv-12345", receipt(4, "Utah", a["docket_number"]),
                  entry(7, "ORDER: This action is hereby transferred to the Northern District of Illinois."))
        c = civil("13", "N.D. Illinois", "1:26-cv-07811", receipt(8, "Oregon", b["docket_number"]))
        a["name"], b["name"], c["name"] = "First", "Second", "Third"
        self.assertEqual(verified_transfers([c, a, b]), {
            "11": {"to_docket_id": "12", "order_entry": "3", "receipt_entry": "4"},
            "12": {"to_docket_id": "13", "order_entry": "7", "receipt_entry": "8"},
        })
        # Two receiving dockets claiming the same move invalidate the whole chain.
        other = {**c, "courtlistener_docket_id": "14", "docket_number": "1:26-cv-07812"}
        self.assertEqual({}, verified_transfers([a, b, c, other]))
        early = deepcopy(b)
        early["docket_entries"][1]["date"] = "2026-09-30"
        self.assertEqual({}, verified_transfers([a, early, c]))
        a["docket_entries"].append(receipt(9, "Illinois Northern", c["docket_number"]))
        c["docket_entries"].append(entry(9, "ORDER transferring the case to the District of Utah."))
        self.assertEqual({}, verified_transfers([a, b, c]))

    def test_ambiguous_or_partial_evidence_does_not_link_dockets(self):
        number = "2:26-cv-00016"
        order = "ORDER transferring this case to the District of Oregon."
        received = receipt(4, "Utah", number)
        for raw, incoming in (
            (order, receipt(4, "Utah", "2:26-cv-00017")),
            (order, receipt(4, "Arizona", number)),
            (order, entry(4, "CONSOLIDATED MDL CASE: Create association to " + number)),
            (order, entry(4, received["raw_text"] + " [Transferred from Oregon on 11/1/2026.]")),
            ("ORDER transferring this case to the District of Maine.", received),
            ("MOTION to transfer the case to the District of Oregon.", received),
            ("ORDER denying a request for an order transferring this case to the District of Oregon.", received),
            ("ORDER transferring the motion to quash a subpoena to the District of Oregon.", received),
        ):
            with self.subTest(raw=raw, incoming=incoming):
                a = civil("11", "D. Utah", number, entry(3, raw, source_url="https://www.courtlistener.com/docket/12/"))
                b = civil("12", "D. Oregon", "1:26-cv-12345", incoming)
                self.assertEqual({}, verified_transfers([a, b]))
