"""Offline regression tests against the published watch runs."""
import copy
import json
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from grantwatch import change_summary, digest, run
from timeline import explain_edit, policy_comparison, render, replay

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

    def test_removed_only_and_mixed_cli_messages(self):
        self.assertEqual(change_summary([], ["old"]), "Removed: old.")
        self.assertEqual(change_summary(["new"], ["old"]), "New or changed: new. Removed: old.")
        self.assertEqual(change_summary([], []), "No grant changes.")

    def test_watch_rereads_manifest_and_reports_removal(self):
        # Replace only the network and timer. Exercise actual disk I/O and reports.
        source = WATCH.parent / "edits"
        files = sorted(source.glob("*.json"))
        evidence = [json.loads(path.read_bytes())["evidence"] for path in files]
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "list.json"
            dest = Path(tmp) / "reports"
            messages = StringIO()
            snapshots = iter(record["snapshot"] for record in evidence)
            next_file = iter(record["manifest"] for record in evidence)
            queues = []

            def advance(seconds):
                self.assertEqual(seconds, 60)
                queue, = dest.glob("review-*/queue.json")
                queues.append(json.loads(queue.read_bytes()))
                path.write_text(json.dumps(next(next_file)), encoding="utf-8")

            path.write_text(json.dumps(next(next_file)), encoding="utf-8")
            with patch("grantwatch.collect", side_effect=snapshots), patch(
                "grantwatch.time.sleep", side_effect=advance
            ), redirect_stdout(messages):
                run(path, dest, len(files), 60)
            folder, = dest.iterdir()
            self.assertEqual(queues[2]["removed"], ["copied-mint"])
            self.assertEqual(queues[2]["changed"], [])
            self.assertIn("Removed: copied-mint.", messages.getvalue())
            self.assertEqual(json.loads((folder / "queue.json").read_bytes())["changed"],
                             ["travel-grant", "copied-mint"])
            self.assertEqual(replay(folder), replay(source))
            self.assertIn(files[-1].name, (folder / "index.html").read_text("utf-8"))

    def test_readme_examples_link_to_the_correct_grant(self):
        for directory, grant in [("watch", "zero-fee-award"), ("edits", "travel-grant")]:
            markup = render(replay(WATCH.parent / directory), example=True)
            self.assertEqual(markup.count(f'id="grant-{grant}"'), 1)
            self.assertIn(f"{directory}/timeline.html#grant-{grant}",
                          (WATCH.parents[1] / "README.md").read_text("utf-8"))

    def test_limits_belong_to_each_check_and_each_grant(self):
        page = render(replay(WATCH.parent / "edits"))
        self.assertEqual(page.count("$49.993600 &lt; $51 minimum"), 1)
        self.assertEqual(page.count("$49.993600 ≥ $48 minimum"), 1)
        self.assertEqual(page.count("$50.0 &lt; $55 minimum"), 4)
        self.assertEqual(page.count("Fee 26.9 &gt; 0 token cap"), 4)

    def test_exact_floor_equal_and_one_small_unit_below(self):
        record = replay(WATCH.parent / "edits")[0]
        terms = dict(record["terms"]["usd-floor"], minimum_net_usd="50")
        row = record["rows"]["usd-floor"]
        self.assertIn("$50.0 ≥ $50 minimum", policy_comparison(row, terms))
        below = "49." + "9" * 36
        self.assertIn(f"${below} &lt; $50 minimum", policy_comparison(dict(row, net_usd=below), terms))

    def test_missing_data_never_looks_like_a_usd_comparison(self):
        record = replay(WATCH)[1]
        self.assertEqual(policy_comparison(record["rows"]["zero-fee-award"],
                                           record["terms"]["zero-fee-award"]), "")
        record = replay(WATCH)[0]
        row = record["rows"]["zero-fee-award"]
        self.assertNotIn("minimum", policy_comparison(row, record["terms"]["zero-fee-award"]))

    def test_reports_match_the_two_archived_runs(self):
        for folder in (WATCH, WATCH.parent / "edits"):
            self.assertEqual(render(replay(folder), example=True),
                             (folder / "timeline.html").read_text("utf-8"))

    def test_same_recorded_price_different_floors(self):
        data = replay(WATCH.parent / "edits")
        self.assertEqual(sum(len(r["rows"]) for r in data), 15)
        self.assertEqual([r["changed"] for r in data],
                         [[], ["travel-grant"], [], ["travel-grant", "copied-mint"]])
        self.assertEqual(data[2]["removed"], ["copied-mint"])
        self.assertEqual([r["rows"]["travel-grant"]["status"] for r in data],
                         ["PASS", "HOLD", "HOLD", "PASS"])
        for index, verdict in [(1, "PASS"), (3, "HOLD")]:
            self.assertEqual(data[index]["rows"]["travel-grant"]["net_usd"], "49.993600")
            self.assertIn("→ " + verdict, data[index]["edits"]["travel-grant"][-1])
        self.assertEqual(data[2]["edits"]["copied-mint"], ["Removed from the manifest."])
        self.assertEqual(data[3]["edits"]["copied-mint"], ["Added to the manifest."])
        page = render(data, example=True)
        self.assertIn("Minimum net value (USD) changed from 48 to 51.", page)
        self.assertIn("HOLD → ABSENT", page)
        self.assertIn("ABSENT → HOLD", page)

    def test_no_fictitious_comparison_on_mint_or_asset_change(self):
        record = self.bundles[0]["evidence"]
        grant = record["manifest"]["grants"][0]
        for key in ("mint", "asset"):
            diff = explain_edit(grant, {**grant, key: "different"}, {})
            self.assertEqual(len(diff), 1)
            self.assertIn("different", diff[0])

    def test_equivalent_numbers_and_same_verdict_edits(self):
        observation = self.bundles[0]["evidence"]
        grant = observation["manifest"]["grants"][0]
        equivalent = dict(grant, minimum_net_usd="48.000")
        self.assertEqual(explain_edit(grant, equivalent, {}), [])
        modified = dict(grant, minimum_net_usd="47")
        diff = explain_edit(grant, modified, observation["snapshot"])
        self.assertIn("48 to 47", diff[0])
        self.assertIn("→ PASS", diff[1])

    def test_compare_against_current_data_even_when_evidence_is_missing(self):
        observation = self.bundles[0]["evidence"]
        row = observation["manifest"]["grants"][0]
        later = dict(observation["snapshot"], quotes={})
        changes = explain_edit(row, dict(row, tokens="60", maximum_token_fee="1"), later)
        self.assertEqual(len(changes), 3)
        self.assertIn("→ REVIEW", changes[-1])
