"""Offline regression tests against the four published observations."""
import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from grantwatch import digest
from timeline import render, replay

WATCH = Path(__file__).parent / "demo" / "watch"


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.files = sorted(WATCH.glob("*.json"))
        self.bundles = [json.loads(path.read_bytes()) for path in self.files]

    def save(self, path, number, obj):
        name = f'{number:04d}-{obj["sha256"][:16]}.json'
        (path / name).write_text(json.dumps(obj), encoding="utf-8")

    def test_replay_recovers_without_passing_fee_or_repeating_alert(self):
        records = replay(WATCH)
        self.assertEqual([r["changed"] for r in records], [[], ["zero-fee-award"], ["zero-fee-award"], []])
        self.assertEqual([r["rows"]["zero-fee-award"]["status"] for r in records],
                         ["HOLD", "REVIEW", "HOLD", "HOLD"])
        self.assertEqual(len(records), 4)
        html = render(records, example=True)
        self.assertEqual(html.count('class="pill"'), 16)
        self.assertIn("Mint lookup unavailable", html)
        self.assertIn("Check 2 · HOLD → REVIEW", html)
        self.assertIn("Check 3 · REVIEW → HOLD", html)
        for path in self.files:
            self.assertIn(path.name, html)

    def test_missing_and_relabelled_files(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp)
            with self.assertRaises(ValueError):
                replay(p)
            self.save(p, 2, self.bundles[1])
            with self.assertRaises(ValueError):
                replay(p)
            (p / "0001-0000000000000000.json").write_bytes(self.files[0].read_bytes())
            with self.assertRaises(ValueError):
                replay(p)

    def test_modified_decision_or_evidence_is_rejected(self):
        for field in ("evidence", "decisions"):
            with self.subTest(field=field), TemporaryDirectory() as tmp:
                forged = copy.deepcopy(self.bundles[0])
                if field == "decisions":
                    forged["decisions"][-1]["status"] = "PASS"
                else:
                    forged["evidence"]["manifest"]["grants"][0]["tokens"] = "99"
                self.save(Path(tmp), 1, forged)
                with self.assertRaises(ValueError):
                    replay(Path(tmp))

    def test_duplicate_observation(self):
        with TemporaryDirectory() as tmp:
            for i in (1, 2):
                self.save(Path(tmp), i, self.bundles[0])
            with self.assertRaisesRegex(ValueError, "advance"):
                replay(Path(tmp))

    def test_order_and_source_error_escaping(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp)
            for i, bundle in enumerate(self.bundles[:2], 1):
                if i == 2:
                    bundle["evidence"]["snapshot"]["errors"]["bonkearn"] = "<sample>"
                    bundle["sha256"] = digest(bundle["evidence"])
                self.save(p, i, bundle)
            (p / "queue.json").write_text("{}", encoding="utf-8")
            html = render(replay(p))
            self.assertIn("&lt;sample&gt;", html)
            self.assertNotIn("<sample>", html)
            self.assertLess(html.index("zero-fee-award"), html.index("travel-grant"))
            self.assertNotIn("../index.html", html)

    def test_removed_grant_is_not_a_pass(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp)
            self.save(p, 1, self.bundles[0])
            second = self.bundles[1]
            second["evidence"]["manifest"]["grants"].pop()
            second["decisions"].pop()
            second["sha256"] = digest(second["evidence"])
            self.save(p, 2, second)
            records = replay(p)
            self.assertEqual(records[-1]["removed"], ["zero-fee-award"])
            self.assertIn("ABSENT", render(records))
