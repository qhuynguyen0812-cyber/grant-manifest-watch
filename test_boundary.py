"""Regression checks for the recorded observations and review order."""
import json
import shutil
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from boundary import FOLDER, TARGETS, audit, crosscheck, render, recovery
from review_page import page


class BoundaryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.run_data = audit()
        cls.demo = FOLDER.parent
        cls.example = json.loads((cls.demo / "observation.json").read_bytes())

    def test_recorded_page_and_all_links(self):
        doc = render(self.run_data)
        self.assertEqual(doc, (FOLDER / "index.html").read_text(encoding="utf8"))
        for obs in self.run_data:
            self.assertEqual(doc.count(f'href="{obs["file"]}"'), 1)
        self.assertIn("8 of 20 priced checks", doc)
        self.assertIn("44 recorded decisions", doc)

    def test_interruption_cannot_count_as_a_pass(self):
        statuses = [[o["rows"][k]["status"] for k in TARGETS] for o in self.run_data[6:9]]
        self.assertEqual(statuses, [["HOLD", "PASS"], ["REVIEW", "REVIEW"], ["HOLD", "HOLD"]])
        bad = deepcopy(self.run_data)
        bad[7]["errors"].clear()
        with self.assertRaises(ValueError):
            render(bad)

    def test_recovery_evidence(self):
        html = recovery(self.run_data)
        self.assertIn("$0.001200 short", html)
        self.assertIn("HTTP 429", html)
        for i in (7, 8, 9):
            self.assertIn(f'href="#check-{i}"', html)
        self.assertEqual(html.count("<li "), 3)
        self.assertIn('href="boundary/index.html#recovery"',
                      page(self.example, "demo.json", True, boundary_name="boundary/index.html"))
        self.assertNotIn("#recovery", page(self.example, "demo.json"))

    def test_recovery_rejects_misleading_inputs(self):
        for key, value in (("quote_usd", "1.0"), ("net_usd", "50.0"), ("status", "PASS")):
            bad = deepcopy(self.run_data)
            bad[7]["rows"]["usd-floor"][key] = value
            with self.assertRaises(ValueError):
                recovery(bad)
        bad = deepcopy(self.run_data)
        bad[8]["terms"]["usd-floor"]["minimum_net_usd"] = "49"
        with self.assertRaises(ValueError):
            recovery(bad)

    def test_recovery_gap_uses_full_precision(self):
        modified = deepcopy(self.run_data)
        modified[8]["rows"]["usd-floor"]["net_usd"] = "49.99999999"
        self.assertIn("$0.00000001 short", recovery(modified))
        modified[8]["rows"]["usd-floor"]["net_usd"] = "50"
        with self.assertRaises(ValueError):
            recovery(modified)

    def test_truncated_tail(self):
        with tempfile.TemporaryDirectory() as d:
            for obs in self.run_data[:-1]:
                shutil.copyfile(FOLDER / obs["file"], Path(d) / obs["file"])
            with self.assertRaisesRegex(ValueError, "incomplete"):
                audit(Path(d))

    def test_stale_future_and_equal(self):
        item = self.run_data[2]
        data = json.loads((FOLDER / item["file"]).read_bytes())["evidence"]["snapshot"]
        grant = item["terms"]["usd-floor"]
        self.assertEqual(crosscheck(grant, data), ("PASS", 50))
        q = data["quotes"]["paypal-usd"]
        q["usd"] = "0.9999999999999999999"
        self.assertEqual(crosscheck(grant, data)[0], "HOLD")
        for age in (-1, 301):
            q["asof"] = data["captured_at"] - age
            self.assertEqual(crosscheck(grant, data), ("REVIEW", None))

    def test_demo_link_never_appears_in_personal_watch(self):
        self.assertNotIn("Replay the agent", page(self.example, "file.json"))
        with self.assertRaises(ValueError):
            page(self.example, "file.json", boundary_name="boundary/index.html")

    def test_queue_precedes_examples(self):
        doc = page(self.example, "observation.json", True, boundary_name="boundary/index.html")
        self.assertLess(doc.index("Proposed grants"), doc.index("Replay the agent"))
        self.assertIn("address for USDC", doc)
        self.assertIn('href="boundary/index.html"', doc)

    def test_published_queue_is_reproducible(self):
        doc = page(self.example, "observation.json", True, history_name="history.html",
                   timeline_name="watch/timeline.html", floor_name="floors/index.html",
                   edits_name="edits/timeline.html", boundary_name="boundary/index.html",
                   handoff_name="handoff/index.html", overlap_name="boundary/overlap.html",
                   bern_check=json.loads((self.demo / "bern-settlement.json").read_bytes()),
                   bern_name="bern-settlement.json")
        self.assertEqual(doc, (self.demo / "index.html").read_text(encoding="utf8"))

