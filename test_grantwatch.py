import copy
import json
import os
from contextlib import redirect_stdout
from io import StringIO
from tempfile import TemporaryDirectory
from datetime import datetime, timezone
from http.client import IncompleteRead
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

    def test_settled_fee_panel_is_opt_in_and_links_both_transactions(self):
        from review_page import page
        check = json.loads(DEMO.with_name("bern-settlement.json").read_bytes())
        self.assertNotIn('id="fee-check"', page(self.bundle, "observation.json", True))
        html = page(self.bundle, "observation.json", True, bern_check=check, bern_name="bern-settlement.json")
        self.assertIn("6 account balance changes", html)
        self.assertIn("4 transfers", html)
        for tx in check["transactions"]:
            self.assertIn("https://explorer.solana.com/tx/" + tx["signature"], html)

    def test_trace_preserves_bern_precision_and_forwarding(self):
        from review_page import page
        proof = json.loads(DEMO.with_name("bern-settlement.json").read_bytes())
        html = page(self.bundle, "observation.json", True, bern_check=proof, bern_name="check.json")
        self.assertEqual(html.count('<details class="trace">'), 2)
        self.assertIn("1172.43209 sent − 31.53843 fee = <strong>1140.89366 received", html)
        self.assertIn("1140.89366 sent − 30.69004 fee = <strong>1110.20362 received", html)
        self.assertIn("<td>0.00000</td><td>0.00000</td>", html)
        self.assertIn("<td>-1715.80042</td><td>-1715.80042</td>", html)
        self.assertIn("360.31811 sent − 9.69256 fee = <strong>350.62555 received", html)

    def test_history_has_its_own_heading_without_demo_transfers(self):
        from review_page import page
        old, new = (json.loads(DEMO.with_name(name).read_bytes())
                    for name in ("round-one.json", "round-two.json"))
        html = page(new, "round-two.json", True, old, "round-one.json")
        self.assertIn("<h1>Watch history</h1>", html)
        self.assertIn("<title>Watch history · Grant Manifest Watch</title>", html)
        self.assertNotIn('class="trace"', html)

    def test_reject_misleading_comparison(self):
        from review_page import page
        check = json.loads(DEMO.with_name("bern-settlement.json").read_bytes())
        def render(example=True):
            return page(self.bundle, "observation.json", example, bern_check=check, bern_name="result.json")
        with self.assertRaises(ValueError):
            render(False)
        for field in ("bundle_sha256", "mint", "observation_slot"):
            with patch.dict(check, {field: "other"}), self.assertRaises(ValueError):
                render()
        tx = check["transactions"][0]
        for obj, key in [(tx, "signature"), (tx["transfers"][0], "predicted_fee_units"),
                         (tx["account_deltas"][0], "observed_units")]:
            with patch.dict(obj, {key: "1"}), self.assertRaises(ValueError):
                render()
        with patch.dict(tx, {"slot": tx["slot"] + 1}), self.assertRaises(ValueError):
            render()
        tx["account_deltas"].pop()
        with self.assertRaises(ValueError):
            render()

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

    def test_minimum_gross_matches_independent_enumeration(self):
        from fractions import Fraction
        from math import ceil
        for rate in (0, 1, 269, 1000, 5000, 9999, 10000):
            for cap in (0, 1, 3, 8, 25):
                for net in range(1, 21):
                    expected = next(g for g in range(net, net + cap + 1)
                                    if g - min(cap, ceil(Fraction(g * rate, 10000))) >= net)
                    self.assertEqual(policy.minimum_gross_units(net, rate, cap), expected)

    def test_floor_adjustment_matches_a_full_policy_recheck(self):
        from decimal import Decimal
        from review_page import page
        html = page(self.bundle, "observation.json")
        self.assertIn("<dd>55 PYUSD</dd>", html)
        self.assertIn("<dd>5 PYUSD</dd>", html)
        self.assertEqual(html.count("Minimum gross at the recorded quote"), 1)
        self.bern.update(minimum_net_usd="1", maximum_token_fee="100")
        before = policy.inspect(self.bern, self.snapshot)
        gross, increase = policy.floor_adjustment(self.bern, before, self.snapshot)
        self.assertEqual(Decimal(gross) - Decimal(increase), Decimal(self.bern["tokens"]))
        at_floor = policy.inspect(dict(self.bern, tokens=gross), self.snapshot)
        one_unit_less = str(Decimal(gross) - Decimal("0.00001"))
        below = policy.inspect(dict(self.bern, tokens=one_unit_less), self.snapshot)
        self.assertEqual(at_floor["status"], "PASS")
        self.assertEqual(below["reasons"], ["BELOW_USD_FLOOR"])
        self.bern["maximum_token_fee"] = before["fee_tokens"]
        self.assertIsNone(policy.floor_adjustment(self.bern, policy.inspect(self.bern, self.snapshot), self.snapshot))
        self.floor["minimum_net_usd"] = str(2**64)
        self.assertIsNone(policy.floor_adjustment(self.floor, policy.inspect(self.floor, self.snapshot), self.snapshot))

    def test_zero_or_stale_price_never_passes(self):
        q = self.snapshot["quotes"]["usd-coin"]
        for age, price in [(301,"1"),(-1,"1"),(0,"0"),(0,"NaN"),(0,"Infinity")]:
            q.update(asof=self.snapshot["captured_at"]-age,usd=price)
            self.assertEqual(policy.inspect(self.travel, self.snapshot)["status"],"REVIEW")

    def test_missing_sources_do_not_release(self):
        for key in ("quotes","catalog","chain"):
            s = dict(self.snapshot, **{key:{}})
            self.assertEqual(policy.inspect(self.travel,s)["status"],"REVIEW")

    def test_live_sources_route_keys_to_the_matching_host(self):
        mint = self.travel["mint"]
        mapping = {"solana": {"contract_address": mint, "decimal_place": 6}}
        catalog = {"id": "usd-coin", "detail_platforms": mapping}
        quotes = {"usd-coin": {"usd": 1, "last_updated_at": self.snapshot["captured_at"]}}
        demo = {"COINGECKO_DEMO_KEY": "demo-test-value"}
        pro = {"COINGECKO_PRO_KEY": "pro-test-value"}
        for env, host, headers in [
            ({}, sources.CG, {}),
            (demo, sources.CG, {"x-cg-demo-api-key": "demo-test-value"}),
            (pro, sources.CG_PRO, {"x-cg-pro-api-key": "pro-test-value"}),
            (demo | pro, sources.CG_PRO, {"x-cg-pro-api-key": "pro-test-value"}),
        ]:
            with self.subTest(host=host, variables=list(env)), patch.dict(os.environ, env, clear=True), \
                 patch("sources.fetch", side_effect=[catalog, quotes, {"result": "fixture"}]) as fetch, \
                 patch("sources.read_chain", return_value=self.snapshot["chain"]):
                evidence = sources.collect([self.travel])
                self.assertFalse(evidence["errors"])
                self.assertEqual(sources.rpc("getGenesisHash", []), "fixture")
                catalogue_call, price_call, chain_call = fetch.call_args_list
                for call, path, url in [
                    (catalogue_call, "/coins/usd-coin?", evidence["catalog"]["usd-coin"]["source"]),
                    (price_call, "/simple/price?", evidence["quote_source"]),
                ]:
                    self.assertTrue(url.startswith(host + path))
                    self.assertEqual(call.args, (url,))
                    self.assertEqual(call.kwargs["headers"], headers)
                self.assertEqual(chain_call.args[0], sources.RPC)
                self.assertEqual(chain_call.args[2], {"Content-Type": "application/json"})
                for sentinel in env.values():
                    self.assertNotIn(sentinel, json.dumps(evidence))

    def test_partial_batch_keeps_valid_quotes_and_chain_checks(self):
        recorded = self.snapshot["quotes"]
        api_quotes = {
            asset: {"usd": quote["usd"], "last_updated_at": quote["asof"]}
            for asset, quote in recorded.items()
        }
        api_quotes["paypal-usd"] = None
        with patch("sources.fetch", return_value=api_quotes), \
             patch("sources.catalog", side_effect=self.snapshot["catalog"].__getitem__), \
             patch("sources.read_chain", return_value=self.snapshot["chain"]) as read_chain, \
             patch("sources.datetime") as clock:
            clock.now.return_value = datetime.fromtimestamp(self.snapshot["captured_at"], timezone.utc)
            result = sources.collect(self.grants)
        read_chain.assert_called_once_with(sorted({row["mint"] for row in self.grants}))
        self.assertEqual(result["quotes"], {asset: recorded[asset] for asset in ("bonkearn", "usd-coin")})
        self.assertEqual(result["errors"], {"quote:paypal-usd": "quote unavailable"})
        decisions = [policy.inspect(row, result) for row in self.grants]
        self.assertEqual([(row["status"], row["reasons"]) for row in decisions], [
            ("PASS", ["WITHIN_POLICY"]), ("HOLD", ["MINT_MISMATCH"]),
            ("REVIEW", ["PRICE_UNAVAILABLE"]), ("HOLD", ["TOKEN_FEE_OVER_LIMIT"]),
        ])

    def test_invalid_price_batch_preserves_chain_evidence(self):
        with patch("sources.catalog", side_effect=self.snapshot["catalog"].__getitem__), \
             patch("sources.fetch", return_value=[]), \
             patch("sources.read_chain", return_value=self.snapshot["chain"]):
            result = sources.collect(self.grants)
        self.assertEqual(result["quotes"], {})
        self.assertEqual(result["errors"], {"quotes": "invalid batch price response"})
        self.assertEqual(result["chain"], self.snapshot["chain"])
        self.assertEqual(policy.inspect(self.bern, result)["reasons"], ["TOKEN_FEE_OVER_LIMIT"])

    def test_catalogue_missing_solana_mapping(self):
        for platforms in (None, {}, {"solana": None}, {"solana": {}}):
            with self.subTest(platforms=platforms), \
                 patch("sources.fetch", return_value={"id": "usd-coin", "detail_platforms": platforms}):
                with self.assertRaisesRegex(ValueError, "mapping unavailable"):
                    sources.catalog("usd-coin")

    def test_transport_failure_records_unavailable_evidence(self):
        for failure in (TimeoutError(), IncompleteRead(b"partial")):
            with self.subTest(failure=type(failure).__name__), \
                 patch.object(sources.DIRECT, "open", side_effect=failure):
                result = sources.collect([self.travel])
            self.assertEqual(result["errors"], dict.fromkeys(("usd-coin", "quotes", "chain"), "source unavailable"))
            self.assertEqual(policy.inspect(self.travel, result)["status"], "REVIEW")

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

    def test_watch_publishes_current_page_linked_to_both_saved_bundles(self):
        rounds = [json.loads(DEMO.with_name(name).read_bytes()) for name in ("round-one.json", "round-two.json")]
        with TemporaryDirectory() as folder:
            root = Path(folder)
            manifest = root / "manifest.json"
            manifest.write_text(json.dumps(rounds[0]["evidence"]["manifest"]), encoding="utf-8")
            def first_round_complete(_interval):
                first_page, = root.glob("review-*/index.html")
                html = first_page.read_text(encoding="utf-8")
                self.assertIn(rounds[0]["sha256"], html)
                self.assertNotIn("Previous evidence JSON", html)
            with patch("grantwatch.collect", side_effect=[r["evidence"]["snapshot"] for r in rounds]), \
                 patch("grantwatch.time.sleep", side_effect=first_round_complete), redirect_stdout(StringIO()):
                grantwatch.run(manifest, root, 2, 60)
            page_path, = root.glob("review-*/index.html")
            html = page_path.read_text(encoding="utf-8")
            self.assertIn("<b>travel-grant</b> PASS &rarr; REVIEW", html)
            queue = json.loads(page_path.with_name("queue.json").read_bytes())
            for i, recorded in enumerate(rounds, 1):
                saved, = page_path.parent.glob(f"{i:04d}-*.json")
                self.assertIn(f'href="{saved.name}"', html)
                self.assertEqual(grantwatch.verify_bundle(json.loads(saved.read_bytes())), recorded["decisions"])
            self.assertEqual(saved.name, queue["bundle"])

    def test_registry_rotation_surfaces_while_grant_stays_on_hold(self):
        from review_page import watch_delta
        previous = self.bundle
        current = copy.deepcopy(previous)
        evidence = current["evidence"]
        snapshot = evidence["snapshot"]
        asset = self.wrong["asset"]
        old_mint = self.snapshot["catalog"][asset]["mint"]
        new_mint = self.bern["mint"]
        self.assertNotIn(new_mint, (old_mint, self.wrong["mint"]))
        snapshot["catalog"][asset]["mint"] = new_mint
        snapshot["captured_at"] += 1
        current["sha256"] = grantwatch.digest(evidence)
        current["decisions"] = grantwatch.evaluate(evidence["manifest"], snapshot)
        keys, _, _ = grantwatch.changes({}, grantwatch.verify_bundle(previous))
        _, changed, _ = grantwatch.changes(keys, grantwatch.verify_bundle(current))
        self.assertIn(self.wrong["id"], changed)
        history = watch_delta(current, previous, "earlier.json")
        self.assertIn(f"<b>{self.wrong['id']}</b> HOLD &rarr; HOLD", history)
        self.assertIn(f"<dt>Previous CoinGecko mint</dt><dd>{old_mint}</dd>", history)
        self.assertIn(f"<dt>Current CoinGecko mint</dt><dd>{new_mint}</dd>", history)

    def test_watch_shows_changed_award_terms_even_when_verdicts_stay_the_same(self):
        snapshots = [copy.deepcopy(self.snapshot) for _ in range(2)]
        snapshots[1]["captured_at"] += 1
        with TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "grants.json"
            manifest = {"grants": self.grants}
            path.write_text(json.dumps(manifest), encoding="utf-8")

            def edit_manifest(_interval):
                self.travel.update(minimum_net_usd="0", maximum_token_fee="1")
                # The wrong mint is held before its token quantity is evaluated.
                self.wrong["tokens"] = "17"
                self.floor["tokens"] += ".00"
                path.write_text(json.dumps({"grants": list(reversed(self.grants))}), encoding="utf-8")

            with patch("grantwatch.collect", side_effect=snapshots), \
                 patch("grantwatch.time.sleep", side_effect=edit_manifest), redirect_stdout(StringIO()):
                grantwatch.run(path, root, 2, 60)
            queue_path, = root.glob("review-*/queue.json")
            queue = json.loads(queue_path.read_bytes())
            self.assertCountEqual(queue["changed"], [self.travel["id"], self.wrong["id"]])
            self.assertFalse(queue["removed"])
            html = queue_path.with_name("index.html").read_text(encoding="utf-8")
            self.assertIn(f"<b>{self.travel['id']}</b> PASS &rarr; PASS", html)
            self.assertIn(f"<b>{self.wrong['id']}</b> HOLD &rarr; HOLD", html)
            self.assertIn("<dt>Minimum net value (USD)</dt><dd>48 → 0</dd>", html)
            self.assertIn("<dt>Maximum fee (tokens)</dt><dd>0 → 1</dd>", html)
            self.assertIn("<dt>Proposed quantity (tokens)</dt>", html)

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
