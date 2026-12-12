"""Cases where a price display and a policy decision disagree."""
import copy
from decimal import Decimal
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from floors import CASES, DIR, load_run, render, scenario
from grantwatch import digest, evaluate


class FloorComparison(unittest.TestCase):
    def setUp(self):
        self.bundle = json.loads(sorted(DIR.glob("*.json"))[0].read_bytes())

    def test_replay_exposes_subcent_shortfalls(self):
        records = load_run(DIR)
        self.assertEqual(len(records), 9)
        self.assertEqual(records[-1]["stamp"] - records[0]["stamp"], 769)
        for limit, expected in [("50", [0, 2]), ("49.995", [0, 9]), ("49.99", [9, 9]), (None, [9, 0])]:
            counts = [sum(r["views"][limit][i]["status"] == "PASS" for r in records) for i in range(2)]
            self.assertEqual(counts, expected)
        for r in records:
            row = r["views"]["50"][1]
            self.assertEqual(format(Decimal(row["net_usd"]), ".2f"), "50.00")
            self.assertEqual(row["status"] == "PASS", Decimal(row["net_usd"]) >= 50)
        self.assertEqual(render(records), (DIR / "index.html").read_text(encoding="utf-8"))

    def test_same_observation_different_terms(self):
        original = copy.deepcopy(self.bundle)
        rows = scenario(self.bundle, "50")
        self.assertEqual(original, self.bundle)
        for row, (key, _) in zip(rows, CASES):
            source = next(r for r in original["decisions"] if r["id"] == key)
            for field in ("net_usd", "mint", "quote_age_seconds", "net_tokens", "fee_units"):
                self.assertEqual(row[field], source[field])

    def test_price_missing_at_zero_floor_stays_in_review(self):
        evidence = self.bundle["evidence"]
        del evidence["snapshot"]["quotes"]["usd-coin"]
        self.bundle["decisions"] = evaluate(evidence["manifest"], evidence["snapshot"])
        self.bundle["sha256"] = digest(evidence)
        self.assertEqual(scenario(self.bundle, "0")[0]["status"], "REVIEW")

    def test_changed_record_rejected(self):
        self.bundle["decisions"][0]["status"] = "HOLD"
        with self.assertRaises(ValueError):
            scenario(self.bundle, "50")

    def test_missing_final_observation_rejected(self):
        with TemporaryDirectory() as tmp:
            for file in sorted(DIR.glob("*.json"))[:-1]:
                (Path(tmp) / file.name).write_bytes(file.read_bytes())
            with self.assertRaisesRegex(ValueError, "nine observations"):
                load_run(Path(tmp))
