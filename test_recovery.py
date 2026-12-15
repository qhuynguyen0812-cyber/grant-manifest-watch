import json
import unittest
from unittest.mock import patch

import recovery


class RecoveryTests(unittest.TestCase):
    def test_first_three_checks_including_the_price_outage(self):
        records = json.loads((recovery.published.FOLDER.parent / "recovery.json").read_bytes())
        self.assertEqual(len(records), recovery.published.EXPECTED)
        self.assertEqual(recovery.exercise(3), records[:3])

    def test_an_incorrect_control_page_fails_the_drill(self):
        original = recovery.trial

        def changed(*args, **kwargs):
            result = original(*args, **kwargs)
            if isinstance(result[0], dict):
                result[0]["index.html"] = b"obsolete"
            return result

        with patch("recovery.trial", side_effect=changed):
            with self.assertRaisesRegex(ValueError, "view mismatch"):
                recovery.exercise(1)

    def test_the_report_links_to_the_same_recording(self):
        folder = recovery.published.FOLDER
        rows = json.loads((folder.parent / "recovery.json").read_bytes())
        self.assertEqual([r["check"] for r in rows], list(range(1, 50)))
        for row in rows:
            self.assertTrue((folder / row["file"]).is_file())
            self.assertEqual(row["extra_fetches"], 0)
            self.assertEqual(row["stops"], ["bundle", "page"])
        interrupted = json.loads((folder / rows[18]["file"]).read_bytes())
        self.assertEqual(sorted(r["status"] for r in interrupted["decisions"]),
                         ["HOLD", "REVIEW", "REVIEW", "REVIEW"])
        page = recovery.published.render()
        self.assertIn('id="recovery"', page)
        self.assertIn('href="../recovery.json"', page)
