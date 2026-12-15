import copy
import io
import json
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import grantwatch
import handoff
import handoff_demo


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.sample = json.loads(next(handoff_demo.FOLDER.glob("0001-*.json")).read_bytes())
        self.ev = self.sample["evidence"]
        self.terms = copy.deepcopy(self.ev["manifest"])
        self.t = self.ev["snapshot"]["captured_at"]
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.run = self.root / "review"
        self.run.mkdir()
        self.manifest = self.root / "proposal.json"
        self.queue = self.run / "queue.json"

    def store(self):
        self.sample["sha256"] = grantwatch.digest(self.ev)
        self.sample["decisions"] = grantwatch.evaluate(self.ev["manifest"], self.ev["snapshot"])
        name = "0001-" + self.sample["sha256"][:16] + ".json"
        (self.run / name).write_text(json.dumps(self.sample), encoding="utf8")
        self.manifest.write_text(json.dumps(self.terms), encoding="utf8")
        self.queue.write_text(json.dumps({"bundle": name, "observed_at": self.t,
                                         "within_policy": ["copied-mint"]}), encoding="utf8")
        return self.run / name

    def check(self, delay):
        return handoff.assess(self.sample, self.terms, self.t + delay)

    def test_observed_quote_age_counts_towards_limit(self):
        result = self.check(296)
        self.assertFalse(result["all_current_pass"])
        self.assertEqual(result["rows"][2]["status"], "PASS")
        self.assertEqual(result["rows"][2]["age_seconds"], 300)
        row = self.check(297)["rows"][2]
        self.assertEqual((row["recorded"], row["status"], row["last_valid_unix"]),
                         ("PASS", "REVIEW", self.t + 296))
        self.assertEqual(self.check(0), handoff.assess(self.sample, self.terms, self.t))

    def test_each_quote_expires_separately(self):
        self.ev["manifest"]["grants"][0]["minimum_net_usd"] = "48"
        self.terms = copy.deepcopy(self.ev["manifest"])
        self.store()
        rows = self.check(285)["rows"]
        self.assertEqual([x["status"] for x in rows], ["REVIEW", "HOLD", "PASS", "HOLD"])

    def test_unavailable_stays_review_without_promotion(self):
        for i in (3, 19, 44, 46):
            b = json.loads(next(handoff_demo.FOLDER.glob(f"{i:04d}-*.json")).read_bytes())
            rows = handoff.assess(b, self.terms, b["evidence"]["snapshot"]["captured_at"] + 3600)["rows"]
            self.assertEqual([r["status"] for r in rows], [r["recorded"] for r in rows])
            self.assertNotIn("PASS", [r["status"] for r in rows])

    def test_reserve_boundary_never_promotes_other_grants(self):
        for reserve in (0, 1, 60, 295, 296, 297, 300):
            for delay in (0, 1, 235, 236, 237, 295, 296, 297, 600):
                result = handoff.assess(self.sample, self.terms, self.t + delay, reserve_seconds=reserve)
                row = result["rows"][2]
                self.assertEqual(row["status"] == "PASS", delay + reserve <= 296)
                self.assertEqual(row["last_start_unix"], self.t + 296 - reserve)
                self.assertEqual(row["seconds_remaining"], max(0, 296 - delay))
                for item in result["rows"]:
                    if item["recorded"] != "PASS":
                        self.assertEqual(item["recorded"], item["status"])
                if delay > 296:
                    self.assertEqual(row["reason"], "QUOTE_EXPIRED_SINCE_CAPTURE")
                elif delay + reserve > 296:
                    self.assertEqual(row["reason"], "QUOTE_WINDOW_TOO_SHORT")

    def test_bad_reserve(self):
        for reserve in (-1, 301, 3.4, True, "60", None):
            with self.assertRaisesRegex(ValueError, "reserve"):
                handoff.assess(self.sample, self.terms, self.t, reserve_seconds=reserve)

    def test_elapsed_time_during_disk_check(self):
        self.store()
        with patch("handoff.time.time", side_effect=[self.t + 236, self.t + 237]):
            result = handoff.latest(self.run, self.manifest, reserve_seconds=60)
        self.assertEqual(result["rows"][2]["reason"], "QUOTE_WINDOW_TOO_SHORT")
        with patch("handoff.time.time", side_effect=[self.t + 236, self.t + 235]):
            with self.assertRaisesRegex(ValueError, "clock moved"):
                handoff.latest(self.run, self.manifest)

    def test_evidence_replaced_during_handoff(self):
        path = self.store()
        assess = handoff.assess

        def replace(*args, **kwargs):
            result = assess(*args, **kwargs)
            path.write_bytes(b"{}")
            return result

        with patch("handoff.assess", side_effect=replace):
            with self.assertRaisesRegex(ValueError, "changed during"):
                handoff.latest(self.run, self.manifest)

    def test_reserve_cli(self):
        self.ev["manifest"]["grants"] = self.ev["manifest"]["grants"][2:3]
        self.terms = copy.deepcopy(self.ev["manifest"])
        self.store()
        for delay, code in [(236, 0), (237, 1)]:
            stdout = io.StringIO()
            argv = ["handoff.py", str(self.run), str(self.manifest), "--reserve-seconds", "60"]
            with patch("sys.argv", argv), patch("handoff.time.time", return_value=self.t + delay), redirect_stdout(stdout):
                self.assertEqual(handoff.main(), code)
            self.assertEqual(json.loads(stdout.getvalue())["reserve_seconds"], 60)

    def test_changed_or_missing_terms(self):
        self.terms["grants"].reverse()
        self.assertEqual(self.check(0)["rows"][2]["status"], "PASS")
        self.terms["grants"][0]["tokens"] = "1001"
        with self.assertRaisesRegex(ValueError, "changed"):
            self.check(0)
        self.terms["grants"].pop(0)
        with self.assertRaisesRegex(ValueError, "changed"):
            self.check(0)

    def test_inconsistent_time(self):
        for ts in [self.t - 1, True, self.t + 0.5]:
            with self.assertRaises(ValueError):
                handoff.assess(self.sample, self.terms, ts)

    def test_tampered_evidence_and_verdict(self):
        self.sample["decisions"][0]["status"] = "PASS"
        with self.assertRaisesRegex(ValueError, "stored decisions"):
            self.check(0)
        self.ev["snapshot"]["captured_at"] += 1
        with self.assertRaisesRegex(ValueError, "fingerprint"):
            self.check(1)

    def test_ignore_queue_claims(self):
        self.store()
        with patch("handoff.time.time", return_value=self.t):
            r = handoff.latest(self.run, self.manifest)
        self.assertEqual([row["id"] for row in r["rows"] if row["status"] == "PASS"], ["usd-floor"])

    def test_ambiguous_queue(self):
        original = self.store()
        for name in ("../" + original.name, "missing.json", "0001-aaaaaaaaaaaaaaaa.json"):
            self.queue.write_text(json.dumps({"bundle": name, "observed_at": self.t}), encoding="utf8")
            with self.assertRaises((OSError, ValueError)):
                handoff.latest(self.run, self.manifest)

    def test_partial_write(self):
        original = self.store()
        (self.run / original.name.replace("0001-", "0002-")).write_bytes(original.read_bytes())
        with self.assertRaisesRegex(ValueError, "incomplete"):
            handoff.latest(self.run, self.manifest)

    def test_changed_during_read(self):
        self.store()
        assess = handoff.assess
        def simultaneous(*args, **kwargs):
            result = assess(*args, **kwargs)
            self.manifest.write_text("{}", encoding="utf8")
            return result
        with patch("handoff.assess", side_effect=simultaneous):
            with self.assertRaisesRegex(ValueError, "changed during"):
                handoff.latest(self.run, self.manifest)

    def test_cli_exit_codes(self):
        self.ev["manifest"]["grants"] = self.ev["manifest"]["grants"][2:3]
        self.terms = copy.deepcopy(self.ev["manifest"])
        self.store()
        for delay, code in [(296, 0), (297, 1), (-1, 2)]:
            stdout, stderr = io.StringIO(), io.StringIO()
            with patch("sys.argv", ["handoff.py", str(self.run), str(self.manifest)]), \
                    patch("handoff.time.time", return_value=self.t + delay), \
                    redirect_stdout(stdout), redirect_stderr(stderr):
                self.assertEqual(handoff.main(), code)
            answer = json.loads((stderr if code == 2 else stdout).getvalue())
            self.assertIs(answer["all_current_pass"], code == 0)

    def test_rebuild_demo(self):
        text = handoff_demo.render()
        self.assertEqual(text, (handoff_demo.FOLDER / "index.html").read_text("utf8"))
        self.assertEqual(text.count('<tr id="round-'), handoff_demo.EXPECTED)
        self.assertNotIn("@@", text)

    def test_interval_threshold_and_source_errors_are_independent(self):
        earlier = {"stamp": 1, "errors": {}}
        current = {"stamp": 1861, "errors": {}, "changed": []}
        self.assertEqual(handoff_demo.event(current, earlier), [])
        current["errors"] = {"quotes": "missing"}
        current["stamp"] += 1
        self.assertEqual(handoff_demo.event(current, earlier),
                         ["Gap of 31m 01s", "quotes · missing"])
        following = {"stamp": 3662, "errors": {}, "changed": ["usd-floor"]}
        self.assertEqual(handoff_demo.event(following, current), ["Sources available again"])

    def test_offline_navigation_links_to_each_gap_and_recovery(self):
        page = handoff_demo.render()
        run = handoff_demo.audit(handoff_demo.FOLDER, expected=handoff_demo.EXPECTED)
        previous = None
        events = {1, handoff_demo.EXPECTED}
        gaps = set()
        for i, step in enumerate(run, 1):
            if previous and step["stamp"] - previous["stamp"] > 1860:
                gaps.add(i)
            if step["errors"] or (previous and previous["errors"]) or step["changed"]:
                events.add(i)
            previous = step
        self.assertTrue({3, 4, 19, 20} <= events)
        self.assertTrue({14, 18, 32} <= gaps)
        for number in sorted(events | gaps):
            self.assertIn(f'<tr id="round-{number}" data-event>', page)
        for number in sorted(gaps):
            self.assertIn(f'<a href="#round-{number}">Check {number} · ', page)
        self.assertIn('class="before">was PASS', page)
        self.assertIn("13 Dec · 04:48:07", page)

    def test_table_preserves_dates_across_midnight_utc(self):
        row = {"status": "HOLD", "reasons": ["BELOW_USD_FLOOR"]}
        step = {"file": "test.json", "stamp": 86399, "rows": dict.fromkeys(handoff_demo.ORDER, row),
                "changed": [], "errors": {}}
        table = handoff_demo.table([step, dict(step, stamp=86401)])
        self.assertIn("01 Jan · 23:59:59", table)
        self.assertIn("02 Jan · 00:00:01", table)
        self.assertIn("Last recorded check", table)
