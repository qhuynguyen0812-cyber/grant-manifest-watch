import copy
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import grantwatch
import policy
import sources

DEMO = Path(__file__).with_name("demo") / "observation.json"


class GrantTest(unittest.TestCase):
    def setUp(self):
        self.bundle = json.loads(DEMO.read_bytes())
        self.snapshot = self.bundle["evidence"]["snapshot"]
        self.grants = self.bundle["evidence"]["manifest"]["grants"]
        self.travel, self.wrong, self.floor, self.bern = self.grants

    def test_real_example_replays(self):
        statuses = [r["status"] for r in grantwatch.verify_bundle(self.bundle)]
        self.assertEqual(statuses, ["PASS", "HOLD", "HOLD", "HOLD"])
        row = policy.inspect(self.bern, self.snapshot)
        self.assertEqual((row["fee_tokens"], row["net_tokens"]), ("26.9", "973.1"))

    def test_bad_mint_excluded_even_at_identical_decimals(self):
        row = policy.inspect(self.wrong, self.snapshot)
        self.assertEqual(row["reasons"], ["MINT_MISMATCH"])

    def test_price_floor_and_inclusive_boundary(self):
        self.assertEqual(policy.inspect(self.floor, self.snapshot)["reasons"], ["BELOW_USD_FLOOR"])
        row = policy.inspect(self.travel, self.snapshot)
        self.travel["minimum_net_usd"] = row["net_usd"]
        self.assertEqual(policy.inspect(self.travel, self.snapshot)["status"], "PASS")

    def test_fee_rounds_up_and_caps_exactly(self):
        cfg = {"olderTransferFee":{"epoch":10,"transferFeeBasisPoints":1,"maximumFee":8},
               "newerTransferFee":{"epoch":15,"transferFeeBasisPoints":10000,"maximumFee":42}}
        for epoch, gross, expected in [(14,0,0), (14,1,1), (14,10001,2), (14,10**15,8),
                                       (15,5,5), (16,500,42)]:
            self.assertEqual(policy.fee_at(cfg, epoch, gross)[0], expected)

    def test_scheduled_fee_change_and_limit_equality(self):
        mint = self.snapshot["chain"]["accounts"][self.bern["mint"]]["data"]["parsed"]["info"]
        config = next(e["state"] for e in mint["extensions"] if e["extension"]=="transferFeeConfig")
        epoch = self.snapshot["chain"]["epoch"]
        config["olderTransferFee"] = dict(config["newerTransferFee"], epoch=epoch)
        config["newerTransferFee"] = dict(config["olderTransferFee"], epoch=epoch+1, transferFeeBasisPoints=300)
        self.bern["maximum_token_fee"] = "26.9"
        row = policy.inspect(self.bern, self.snapshot)
        self.assertNotIn("TOKEN_FEE_OVER_LIMIT",row["reasons"])
        self.assertEqual(row["next_fee"], {"epoch":epoch+1, "fee_units":"3000000"})
        self.assertIn("FEE_CHANGES_NEXT_SCHEDULE",row["notes"])

    def test_malformed_schedule_fails_closed(self):
        with self.assertRaises(ValueError):
            policy.fee_at({"olderTransferFee":{"epoch":5},"newerTransferFee":{"epoch":2}},1,1)

    def test_zero_or_stale_price_never_passes(self):
        q = self.snapshot["quotes"]["usd-coin"]
        for age, price in [(301,"1"),(-1,"1"),(0,"0"),(0,"NaN"),(0,"Infinity")]:
            q.update(asof=self.snapshot["captured_at"]-age,usd=price)
            self.assertEqual(policy.inspect(self.travel, self.snapshot)["status"],"REVIEW")

    def test_missing_sources_do_not_release(self):
        for key in ("quotes","catalog","chain"):
            s = dict(self.snapshot, **{key:{}})
            self.assertEqual(policy.inspect(self.travel,s)["status"],"REVIEW")

    def test_hook_program_and_unknown_extension_require_review(self):
        mint = self.snapshot["chain"]["accounts"][self.floor["mint"]]["data"]["parsed"]["info"]
        hook = next(e for e in mint["extensions"] if e["extension"]=="transferHook")
        hook["state"]["programId"]=self.travel["mint"]
        self.assertEqual(policy.inspect(self.floor,self.snapshot)["reasons"],["TRANSFER_HOOK_REQUIRES_REVIEW"])
        mint["extensions"].append({"extension":"futureExtension"})
        self.assertEqual(policy.inspect(self.floor,self.snapshot)["reasons"],["EXTENSION_REQUIRES_REVIEW"])

    def test_wrong_chain_and_epoch_race(self):
        with patch("sources.rpc", return_value="devnet"):
            with self.assertRaisesRegex(ValueError,"genesis"):
                sources.read_chain([self.travel["mint"]])
        replies = [sources.MAINNET, {"epoch":2,"absoluteSlot":22},{"context":{"slot":23},"value":[None]},
                   {"epoch":3,"absoluteSlot":23}]
        with patch("sources.rpc", side_effect=replies):
            with self.assertRaisesRegex(ValueError,"epoch"):
                sources.read_chain([self.travel["mint"]])

    def test_integrity_and_recomputation(self):
        affected=copy.deepcopy(self.bundle)
        affected["decisions"][0]["net_usd"]="100000"
        with self.assertRaisesRegex(ValueError,"decisions"):
            grantwatch.verify_bundle(affected)
        self.bundle["evidence"]["manifest"]["grants"][0]["tokens"]="60"
        with self.assertRaisesRegex(ValueError,"fingerprint"):
            grantwatch.verify_bundle(self.bundle)

    def test_manifest_and_units_validation(self):
        with self.assertRaises(ValueError):
            policy.check_manifest({"grants":[self.travel,self.travel]})
        self.assertFalse(sources.mint_address("test"))
        self.assertFalse(sources.mint_address("1"*31))
        self.assertTrue(sources.mint_address("1"*32))
        for txt in ("0.0000001", "18446744073709551616"):
            with self.assertRaises(ValueError):
                policy.base_units(policy.amount(txt),6)

    def test_watch_history_reproduces_real_source_failure(self):
        from review_page import watch_delta
        prior = json.loads(DEMO.with_name("round-one.json").read_bytes())
        current = json.loads(DEMO.with_name("round-two.json").read_bytes())
        delta = watch_delta(current, prior, "round-one.json")
        self.assertIn("<b>travel-grant</b> PASS &rarr; REVIEW", delta)
        self.assertIn("<b>usd-floor</b> HOLD &rarr; REVIEW", delta)
        self.assertNotIn("zero-fee-award", delta)
        with self.assertRaisesRegex(ValueError, "precede"):
            watch_delta(prior, current, "round-two.json")

    def test_changed_queue_only_flags_decision_changes(self):
        rows = grantwatch.verify_bundle(self.bundle)
        prev,changed,removed=grantwatch.changes({},rows)
        self.assertEqual(len(changed),4)
        self.assertFalse(removed)
        rows[0]["net_usd"]="49.999"
        _,changed,removed=grantwatch.changes(prev,rows[:2])
        self.assertEqual(changed,[])
        self.assertEqual(removed,["usd-floor","zero-fee-award"])


if __name__ == "__main__":
    unittest.main()
