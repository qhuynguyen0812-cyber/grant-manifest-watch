"""Regression cases for conflicting grant terms and evidence during a watch."""
import io
import json
from contextlib import redirect_stdout
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import grantwatch
import handoff
import sources
import timeline
import watch_store


class InputTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.path = self.root / "proposal.json"
        self.raw = (Path(__file__).parent / "demo/observation.json").read_bytes()
        evidence = json.loads(self.raw)["evidence"]
        self.snap = evidence["snapshot"]
        self.terms = {"grants": evidence["manifest"]["grants"][:1]}
        self.good = json.dumps(self.terms).encode()
        self.ambiguous = self.good.replace(b'"minimum_net_usd":', br'"minimum_net_usd":"60","minimum_net_\u0075sd":')
        self.path.write_bytes(self.good)

    def check(self, callback=None):
        with patch("grantwatch.collect", return_value=self.snap, side_effect=callback) as get, \
                redirect_stdout(io.StringIO()):
            grantwatch.run(self.path, self.root, 1, 60)
        (folder,) = self.root.glob("review-*")
        get.assert_called_once()
        return folder

    def test_conflicting_minimum_rejected_before_requests(self):
        self.assertEqual(grantwatch.evaluate(self.terms, self.snap)[0]["status"], "PASS")
        strict = dict(self.terms["grants"][0], minimum_net_usd="60")
        self.assertEqual(grantwatch.evaluate({"grants": [strict]}, self.snap)[0]["status"], "HOLD")
        for data in (self.ambiguous, b'{"grants":[],' + self.good[1:]):
            self.path.write_bytes(data)
            with patch("grantwatch.collect") as get, self.assertRaisesRegex(ValueError, "duplicate"):
                grantwatch.run(self.path, self.root, 1, 60)
            get.assert_not_called()

    def test_manifest_edited_during_collection_cannot_publish_old_pass(self):
        def change(_):
            self.path.write_bytes(self.good.replace(b'"48"', b'"60"'))
            return self.snap
        with self.assertRaisesRegex(ValueError, "manifest changed"):
            self.check(change)
        self.assertEqual(list(self.root.glob("review-*/*.json")), [])
        self.assertEqual(list(self.root.glob("review-*/index.html")), [])

    def test_encoding_or_spacing_change_keeps_single_valid_observation(self):
        def reformat(_):
            self.path.write_bytes(b"\xef\xbb\xbf  " + self.good + b"\n")
            return self.snap
        folder = self.check(reformat)
        self.assertEqual(json.loads((folder / "queue.json").read_bytes())["within_policy"], ["travel-grant"])

    def test_conflict_in_saved_terms_cannot_hide_behind_a_valid_fingerprint(self):
        folder = self.check()
        (path,) = folder.glob("0001-*.json")
        raw = path.read_bytes()
        altered = raw.replace(b'"minimum_net_usd":', b'"minimum_net_usd":"60","minimum_net_usd":')
        self.assertNotEqual(raw, altered)
        self.assertEqual(json.loads(raw), json.loads(altered))
        path.write_bytes(altered)
        for fn, args in [(handoff.latest, (folder, self.path)), (timeline.replay, (folder,)),
                         (watch_store.restore, (folder,))]:
            with self.subTest(reader=fn.__name__), self.assertRaisesRegex(ValueError, "duplicate"):
                fn(*args)

    def test_replay_reports_duplicate_field_with_no_decision(self):
        from contextlib import redirect_stderr
        path = self.root / "record.json"
        path.write_bytes(self.raw.replace(b'"schema":', b'"schema":0,"schema":'))
        err, out = io.StringIO(), io.StringIO()
        with patch("sys.argv", ["grantwatch.py", "replay", str(path)]), \
                redirect_stderr(err), redirect_stdout(out), self.assertRaises(SystemExit) as stop:
            grantwatch.main()
        self.assertEqual(stop.exception.code, 2)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("duplicate", err.getvalue())

    def test_conflict_in_handoff_terms(self):
        folder = self.check()
        self.path.write_bytes(self.ambiguous)
        with patch("handoff.time.time", return_value=self.snap["captured_at"]), \
                self.assertRaisesRegex(ValueError, "duplicate"):
            handoff.latest(folder, self.path)

    def test_conflict_in_queue_blocks_handoff_and_resume(self):
        folder = self.check()
        queue = folder / "queue.json"
        queue.write_bytes(b'{"bundle":"0001-other.json",' + queue.read_bytes()[1:])
        with self.assertRaisesRegex(ValueError, "duplicate"):
            handoff.latest(folder, self.path)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            watch_store.restore(folder)

    def test_duplicate_price_keeps_mint_checks_available(self):
        response = io.BytesIO(b'{"usd-coin":{"usd":0.2,"usd":1,"last_updated_at":1}}')
        with patch.object(sources.DIRECT, "open", return_value=response), \
                patch("sources.catalog", side_effect=self.snap["catalog"].__getitem__), \
                patch("sources.read_chain", return_value=self.snap["chain"]):
            obs = sources.collect(self.terms["grants"])
        self.assertEqual(obs["quotes"], {})
        self.assertIn("duplicate", obs["errors"]["quotes"])
        self.assertEqual(obs["chain"], self.snap["chain"])
        self.assertEqual(grantwatch.evaluate(self.terms, obs)[0]["reasons"], ["PRICE_UNAVAILABLE"])

    def test_price_feed_rejects_nonstandard_constants(self):
        for value in (b"NaN", b"Infinity", b"-Infinity"):
            with patch.object(sources.DIRECT, "open", return_value=io.BytesIO(b'{"usd":' + value + b'}')), \
                    self.assertRaisesRegex(ValueError, "non-finite"):
                sources.fetch(sources.CG)

    def test_quote_parser_preserves_decimal_precision(self):
        with patch.object(sources.DIRECT, "open",
                          return_value=io.BytesIO(b'{"usd":0.99999999999999999995}')):
            self.assertEqual(sources.fetch(sources.CG)["usd"], Decimal("0.99999999999999999995"))


if __name__ == "__main__":
    unittest.main()
