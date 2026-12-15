import unittest
from unittest.mock import patch
from copy import deepcopy

from overlap import FOLDER, replay_pairs, render, summary
from review_page import page
from strict_json import read_json


class OverlapTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = replay_pairs()

    def test_exactly_the_eligible_pairs(self):
        found = [(r["earlier"], r["later"], r["age"]) for r in self.rows]
        self.assertEqual(found, [(3,4,103), (3,5,189), (3,6,273), (6,7,103),
                                 (6,8,188), (7,8,105), (6,9,273), (7,9,190), (7,10,273)])
        self.assertEqual(len({r["later"] for r in self.rows}), 7)
        for r in self.rows:
            old = read_json((FOLDER / r["before"]).read_bytes())["evidence"]["snapshot"]
            new = read_json((FOLDER / r["after"]).read_bytes())["evidence"]["snapshot"]
            self.assertEqual(r["age"], new["captured_at"] - old["quotes"]["paypal-usd"]["asof"])
            self.assertEqual(r["cached"], "PASS")
            self.assertEqual(r["slot"], new["chain"]["slot"])

    def test_all_limits(self):
        for n in range(301):
            self.assertEqual(summary(self.rows, n), (int(n>=103)+int(n>=273),
                int(n>=105)+int(n>=188), int(n>=103)+int(n>=189)+int(n>=190)+2*int(n>=273)))
        for cap in [True, 0.5, -1, 301]:
            with self.assertRaises(ValueError):
                summary(self.rows, cap)

    def test_rate_limit_is_one_outage(self):
        outages = [r for r in self.rows if r["status"] == "REVIEW"]
        self.assertEqual([(r["later"], r["usd"]) for r in outages], [(8,None),(8,None)])

    def test_reproduction(self):
        self.assertEqual(render(self.rows), (FOLDER / "overlap.html").read_text(encoding="utf8"))
        changed = deepcopy(self.rows)
        changed[0]["usd"] = "50.0"
        with self.assertRaises(ValueError):
            render(changed)

    def test_uses_current_queue(self):
        with patch("overlap.latest", return_value={"evidence":"wrong", "rows":[{"id":"usd-floor"}]}):
            with self.assertRaisesRegex(ValueError, "disagree"):
                replay_pairs()

    def test_no_unrelated_examples(self):
        sample = read_json((FOLDER.parent / "observation.json").read_bytes())
        with self.assertRaises(ValueError):
            page(sample, "local.json", overlap_name="overlap.html")
        self.assertNotIn("overlap.html",page(sample, "local.json"))
