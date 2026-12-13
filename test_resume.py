import io
import json
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import grantwatch
import handoff
import timeline
import watch_store


class ResumeTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        data = Path(__file__).parent / "demo" / "handoff"
        self.samples = [json.loads(p.read_bytes()) for p in sorted(data.glob("0*.json"))[:4]]
        self.snap = [b["evidence"]["snapshot"] for b in self.samples]
        self.manifest = self.root / "awards.json"
        self.manifest.write_text(json.dumps(self.samples[0]["evidence"]["manifest"]), encoding="utf-8")
        with patch("grantwatch.collect", return_value=self.snap[0]), redirect_stdout(io.StringIO()):
            grantwatch.run(self.manifest, self.root, 1, 60)
        self.folder, = self.root.glob("review-*")
        self.first, = self.folder.glob("0001-*.json")
        self.queue = self.folder / "queue.json"
        self.page = self.folder / "index.html"
        self.t = self.snap[0]["captured_at"]

    def resume(self, rounds=2, when=None, snapshots=None):
        with patch("grantwatch.collect", side_effect=self.snap[1:] if snapshots is None else snapshots) as get, \
                patch("grantwatch.time.sleep") as sleep, \
                patch("grantwatch.time.time", return_value=self.t + 99999 if when is None else when), \
                redirect_stdout(io.StringIO()):
            grantwatch.run(self.manifest, self.root, rounds, 1800, resume=self.folder)
        return get, sleep

    def test_elapsed_interval_only_adds_actual_observations(self):
        original = self.first.read_bytes()
        get, sleep = self.resume()
        self.assertEqual(get.call_count, 1)
        sleep.assert_not_called()
        self.assertEqual(self.first.read_bytes(), original)
        self.assertEqual(len(timeline.replay(self.folder)), 2)
        q = json.loads(self.queue.read_bytes())
        self.assertEqual(q["seconds_since_previous"], self.snap[1]["captured_at"] - self.t)
        self.assertIn(self.first.name, self.page.read_text("utf-8"))
        self.assertIn(q["bundle"], self.page.read_text("utf-8"))
        self.assertNotIn("copied-mint", q["changed"])

    def test_waits_only_the_remaining_time_and_uses_normal_interval_afterwards(self):
        get, sleep = self.resume(3, when=self.t + 75)
        self.assertEqual([args.args[0] for args in sleep.call_args_list], [1725, 1800])
        self.assertEqual(get.call_count, 2)
        self.assertEqual(len(timeline.replay(self.folder)), 3)

    def test_missing_first_queue_and_page_are_rebuilt_without_a_fetch(self):
        self.queue.unlink()
        self.page.unlink()
        get, sleep = self.resume(1)
        get.assert_not_called()
        sleep.assert_not_called()
        self.assertEqual(json.loads(self.queue.read_bytes())["bundle"], self.first.name)
        self.assertIn(self.first.name, self.page.read_text("utf-8"))
        with patch("handoff.time.time", return_value=self.t + 600):
            self.assertEqual(handoff.latest(self.folder, self.manifest)["rows"][2]["status"], "REVIEW")

    def test_index_one_behind_is_repaired_before_new_checks(self):
        previous = self.queue.read_bytes()
        self.resume()
        newest = self.queue.read_bytes()
        self.queue.write_bytes(previous)
        with self.assertRaises(ValueError):
            handoff.latest(self.folder, self.manifest)
        get, _ = self.resume()
        get.assert_not_called()
        self.assertEqual(self.queue.read_bytes(), newest)
        self.assertEqual(handoff.latest(self.folder, self.manifest)["captured_at"], self.snap[1]["captured_at"])

    def test_manifest_edits_are_not_treated_as_a_first_round(self):
        manifest = json.loads(self.manifest.read_bytes())
        removed = manifest["grants"].pop(1)
        manifest["grants"][0]["minimum_net_usd"] = "45"
        self.manifest.write_text(json.dumps(manifest), encoding="utf-8")
        self.resume()
        q = json.loads(self.queue.read_bytes())
        self.assertEqual(q["removed"], [removed["id"]])
        self.assertIn("travel-grant", q["changed"])
        self.assertNotIn("zero-fee-award", q["changed"])

    def test_corruption_in_an_older_round_prevents_new_observations(self):
        self.resume(3)
        b = json.loads(self.first.read_bytes())
        b["decisions"][0]["status"] = "PASS"
        self.first.write_text(json.dumps(b), encoding="utf-8")
        before = self.queue.read_bytes()
        with self.assertRaisesRegex(ValueError, "decisions"):
            self.resume(4, snapshots=[])
        self.assertEqual(self.queue.read_bytes(), before)
        self.assertFalse(list(self.folder.glob("0004-*")))

    def test_missing_middle_round_is_rejected(self):
        self.resume(3)
        next(self.folder.glob("0002-*")).unlink()
        with self.assertRaisesRegex(ValueError, "missing"):
            self.resume(4, snapshots=[])

    def test_queue_two_behind_or_ahead_is_not_silently_replaced(self):
        stale = self.queue.read_bytes()
        self.resume(3)
        latest = self.queue.read_bytes()
        self.queue.write_bytes(stale)
        with self.assertRaisesRegex(ValueError, "queue"):
            self.resume(4, snapshots=[])
        self.queue.write_bytes(latest)
        next(self.folder.glob("0003-*")).unlink()
        with self.assertRaisesRegex(ValueError, "queue"):
            self.resume(3, snapshots=[])

    def test_queue_is_an_index_never_a_source_of_verdicts(self):
        q = json.loads(self.queue.read_bytes())
        q["within_policy"] = ["copied-mint"]
        self.queue.write_text(json.dumps(q), encoding="utf-8")
        self.resume(1)
        self.assertEqual(json.loads(self.queue.read_bytes())["within_policy"], ["usd-floor"])

    def test_clock_rollback_does_not_append_an_out_of_order_bundle(self):
        with self.assertRaisesRegex(ValueError, "clock"):
            self.resume(when=self.t - 1, snapshots=[])
        with self.assertRaisesRegex(ValueError, "advance"):
            self.resume(snapshots=[self.snap[0]])
        self.assertEqual(len(timeline.replay(self.folder)), 1)

    def test_writer_is_exclusive_and_releases_on_error(self):
        with self.assertRaisesRegex(RuntimeError, "active watcher"):
            with watch_store.writer(self.folder):
                self.resume(snapshots=[])
        self.resume()
        self.assertEqual(len(timeline.replay(self.folder)), 2)

    def test_cli_resume_never_creates_another_run(self):
        args = ["grantwatch.py", "watch", str(self.manifest), "--resume", str(self.folder), "--rounds", "1"]
        with patch("sys.argv", args), patch("grantwatch.collect") as get, redirect_stdout(io.StringIO()):
            grantwatch.main()
        get.assert_not_called()
        self.assertEqual(list(self.root.glob("review-*")), [self.folder])

    def test_stop_after_bundle_before_queue_recovers_exactly_once(self):
        save = grantwatch.atomic_text

        def fail_second_queue(path, data):
            if path == self.queue and '0002-' in data:
                raise OSError("interrupted")
            save(path, data)

        with patch("grantwatch.atomic_text", side_effect=fail_second_queue):
            with self.assertRaisesRegex(OSError, "interrupted"):
                self.resume()
        self.assertEqual(json.loads(self.queue.read_bytes())["bundle"], self.first.name)
        path, = self.folder.glob("0002-*")
        original = path.read_bytes()
        get, _ = self.resume(3, snapshots=[self.snap[2]])
        self.assertEqual(get.call_count, 1)
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(len(timeline.replay(self.folder)), 3)

    def test_unknown_location_does_not_start_a_fresh_watch(self):
        with self.assertRaisesRegex(ValueError, "review-"):
            grantwatch.run(self.manifest, self.root, 2, 90, resume=self.root / "review-wrong")
        self.assertFalse((self.root / "review-wrong").exists())
