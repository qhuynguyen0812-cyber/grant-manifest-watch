"""The review queue is read-only. Only the sequential time budget changes."""
from contextlib import redirect_stdout
from copy import deepcopy
from itertools import permutations
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import handoff
import handoff_demo
import grantwatch


class SerialReview(unittest.TestCase):
    def setUp(self):
        self.path = next(handoff_demo.FOLDER.glob("0001-*.json"))
        self.bundle = json.loads(self.path.read_bytes())
        self.manifest = deepcopy(self.bundle["evidence"]["manifest"])
        self.t = self.bundle["evidence"]["snapshot"]["captured_at"]

    def run_at(self, duration, reserve=0, elapsed=0):
        return handoff.assess(self.bundle, self.manifest, self.t + elapsed,
                              reserve_seconds=reserve, seconds_per_row=duration)

    def test_all_orders_and_neighbours(self):
        actual = self.manifest["grants"]
        for order in permutations(actual):
            self.manifest["grants"] = list(order)
            k = next(i for i, r in enumerate(order, 1) if r["id"] == "usd-floor")
            for reserve, elapsed in [(0, 0), (60, 0), (2, 44)]:
                last = (296 - reserve - elapsed) // k
                for duration in (last, last+1):
                    result = self.run_at(duration, reserve, elapsed)
                    rows = result["rows"]
                    self.assertEqual([r["id"] for r in rows], [r["id"] for r in order])
                    self.assertEqual(sum(r["status"] == "HOLD" for r in rows), 3)
                    grant = rows[k-1]
                    self.assertEqual(grant["status"], "PASS" if duration == last else "REVIEW")
                    self.assertEqual(grant["last_start_unix"], self.t + 296 - reserve - k*duration)
                    self.assertEqual(grant["projected_age_seconds"], 4+elapsed+reserve+k*duration)
                    self.assertFalse(result["all_current_pass"])

    def test_default_output_preserved(self):
        old = handoff.assess(self.bundle, self.manifest, self.t)
        self.assertEqual(old, self.run_at(0))
        self.assertNotIn("seconds_per_row", old)
        self.assertNotIn("review_position", old["rows"][0])
        for bad in (-1, 301, 0.0, True, "1", None):
            with self.assertRaises(ValueError):
                self.run_at(bad)

    def test_reasons_in_priority_order(self):
        self.assertEqual(self.run_at(99)["rows"][2]["reason"], "SERIAL_REVIEW_TOO_LATE")
        self.assertEqual(self.run_at(99, 297)["rows"][2]["reason"], "QUOTE_WINDOW_TOO_SHORT")
        self.assertEqual(self.run_at(99, 1, 297)["rows"][2]["reason"], "QUOTE_EXPIRED_SINCE_CAPTURE")
        self.assertEqual(self.run_at(98, 2)["rows"][2]["status"], "PASS")
        self.assertEqual(self.run_at(98, 3)["rows"][2]["status"], "REVIEW")

    def test_queue_cannot_override_a_changed_term_or_source_outage(self):
        self.manifest["grants"].reverse()
        self.manifest["grants"][1]["tokens"] = "60"
        with self.assertRaisesRegex(ValueError, "grant list changed"):
            self.run_at(30)
        for n in (3, 19, 44, 46):
            sample = json.loads(next(handoff_demo.FOLDER.glob(f"{n:04d}-*.json")).read_bytes())
            result = handoff.assess(sample, sample["evidence"]["manifest"],
                                    sample["evidence"]["snapshot"]["captured_at"], seconds_per_row=99)
            self.assertTrue(all(r["recorded"] == r["status"] != "PASS" for r in result["rows"]))

    def test_independent_deadlines_and_all_pass(self):
        # A test-only two-row manifest, using the recorded prices at ages 16s and 4s.
        ev = self.bundle["evidence"]
        items = ev["manifest"]["grants"]
        items[0]["minimum_net_usd"] = "48"
        ev["manifest"]["grants"] = [items[0], items[2]]
        self.manifest = deepcopy(ev["manifest"])
        self.bundle["sha256"] = grantwatch.digest(ev)
        self.bundle["decisions"] = grantwatch.evaluate(ev["manifest"], ev["snapshot"])
        self.assertTrue(self.run_at(148)["all_current_pass"])
        self.assertFalse(self.run_at(149)["all_current_pass"])
        self.manifest["grants"].reverse()
        self.assertFalse(self.run_at(148)["all_current_pass"])
        self.assertTrue(self.run_at(142)["all_current_pass"])
        self.assertFalse(self.run_at(143)["all_current_pass"])

    def test_cli_checks_again_after_disk_delay(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "review"
            folder.mkdir()
            file = folder / self.path.name
            file.write_bytes(self.path.read_bytes())
            terms = Path(tmp) / "input.json"
            terms.write_text(json.dumps(self.manifest), encoding="utf8")
            queue = folder / "queue.json"
            queue.write_text(json.dumps({"bundle": file.name, "observed_at": self.t}), encoding="utf8")
            originals = [p.read_bytes() for p in (terms, file, queue)]
            argv = ["handoff.py", str(folder), str(terms), "--reserve-seconds", "2", "--seconds-per-row", "98"]
            buf = io.StringIO()
            with patch("sys.argv", argv), patch("handoff.time.time", side_effect=[self.t, self.t+1]), redirect_stdout(buf):
                self.assertEqual(handoff.main(), 1)
            result = json.loads(buf.getvalue())
            self.assertEqual(result["seconds_per_row"], 98)
            self.assertEqual(result["rows"][2]["reason"], "SERIAL_REVIEW_TOO_LATE")
            self.assertEqual(result["rows"][2]["projected_finish_unix"], self.t+297)
            self.assertEqual([p.read_bytes() for p in (terms, file, queue)], originals)

    def test_two_schedules_reproduce_the_page(self):
        output = handoff_demo.serial_example(self.bundle)
        self.assertEqual([x["age"] for x in output], [184, 64, 298, 102, 301, 103, 364, 124])
        self.assertEqual(handoff_demo.render(), (handoff_demo.FOLDER/"index.html").read_text("utf8"))
        self.assertEqual(self.bundle, json.loads(self.path.read_bytes()))
