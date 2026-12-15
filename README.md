# Grant Manifest Watch

Before a Solana grant goes out, will the recipient get the asset and value they were promised? The watcher reads public mint records and CoinGecko prices, checks every grant, and reports what changed. It never asks for a wallet or initiates a payment.

[Open the review queue](https://qhuynguyen0812-cyber.github.io/grant-manifest-watch/demo/) · [Run offline with Python 3.10+](#try-it-offline)

**[When is a recent pass already wrong?](https://qhuynguyen0812-cyber.github.io/grant-manifest-watch/demo/boundary/overlap.html)** Set the age limit to 103 seconds. Two saved CoinGecko prices valued the same sample grant at exactly $50. By the next check, one still met the minimum and the other fell $0.000600 short. Set the limit to 300 seconds to see every eligible pair, including a rate limit.

1. **Find the mistake.** Expand **copied-mint**. A row promising USDC points at the PYUSD mint. Compare the expected and supplied addresses.
2. **Explain a reversal.** [Compare checks 2 and 4](https://qhuynguyen0812-cyber.github.io/grant-manifest-watch/demo/edits/timeline.html#grant-travel-grant). The same 50 USDC value produced different decisions. Follow either check to the supporting JSON.
3. **Watch a price lookup fail.** [Follow one 50 PYUSD grant through three checks](https://qhuynguyen0812-cyber.github.io/grant-manifest-watch/demo/boundary/index.html#recovery). It met the $50 minimum exactly. A rate limit triggered review. When the feed recovered, the grant fell $0.001200 short. Select a check to see the USDC comparison, then open its JSON.

**Would a 1,000 BERN award arrive in full?** The recorded fee leaves 973.1 BERN, so the agent holds the example grant. [Check the fee against real transfers](https://qhuynguyen0812-cyber.github.io/grant-manifest-watch/demo/#fee-check) in two mainnet transactions. The same rule accounted for all six balance changes across four transfers, including an account that forwarded everything. These transactions were selected after settlement to check the arithmetic.

## Does checking the age alone work?

Run [`python overlap.py`](overlap.py) locally with Python 3.10+ and open [the comparison](demo/boundary/overlap.html). It uses the eleven recorded checks of the same 50 PYUSD award. A temporary queue is rebuilt in order. At each recorded time the standard handoff reads the latest observation. Separately, the replay revalidates each earlier passing observation in isolation with the same clock and terms. The age is calculated from the original CoinGecko quote timestamp, including its age at capture.

| Earlier check | Later check | Old quote age | Isolated old result | Latest evidence |
| --- | --- | ---: | --- | --- |
| 3 | 4 | 103 s | PASS | HOLD at $49.999400 |
| 6 | 7 | 103 s | PASS | PASS at $50.000000 |
| 7 | 8 | 105 s | PASS | REVIEW after HTTP 429 |

At the 300-second limit, three earlier passes formed nine pairs with seven distinct later checks. The latest queue passed twice, held five times and asked for review twice across those pairs. Both review pairs refer to the same outage. These are overlapping comparisons on a short fixed recording. The agent does not fall back to an old pass. The filter only selects pairs for inspection, leaving actual verdicts unchanged.

## Would a stale queue reach the reviewer?

[Replay the interrupted save at check 19](https://qhuynguyen0812-cyber.github.io/grant-manifest-watch/demo/handoff/#recovery). Check 18 held four awards. A Solana lookup then failed. Stop the watcher after writing page 19 and the old queue still lists four holds. The handoff command refuses to return those results. Resume at the same target count and the queue shows one hold and three requests for review.

Run [`python recovery.py`](recovery.py) offline. One uninterrupted replay establishes a reference for every check. Two more runs stop after each evidence write or each page write. The drill checks the files at interruption, rejects incomplete handoffs, resumes through the normal watch command and compares every repaired queue and page with its reference. It also checks the original evidence and counts calls to the simulated collector.

All **98 interruptions** recovered without another fetch. The [49 pairs of SHA-256 hashes](demo/recovery.json) cover the rebuilt queue and page at each step. These are simulated exceptions between completed atomic writes, using recorded inputs and a controlled clock. They do not test disk failure, power loss or recovery of prices between observations.

## Will the quote last until the reviewer reaches it?

[Compare the original order with reviewing the 50 PYUSD grant first](https://qhuynguyen0812-cyber.github.io/grant-manifest-watch/demo/handoff/#serial). The [first recorded manifest](demo/handoff/0001-3d4303766d28c486.json) puts this grant third. The price was four seconds old. At 98 seconds per row its age at the end of review would be 298 seconds. At 99 seconds per row it would be 301 seconds and the agent asks for a fresh check. Moving this row to the front for comparison leaves 197 seconds. The three held rows remain held.

```sh
python handoff.py runs/review-YOUR_DIRECTORY examples/review.json --seconds-per-row 99
```

Use the current manifest for your run. The optional duration is a whole number of seconds from 0 to 300. Zero keeps the original handoff. With a positive duration the report follows the current file order and checks each passing price at its projected finish time. Every row takes time, including holds. The agent never rearranges or edits the manifest. A changed grant still requires a new observation.

The shared reserve applies once before row one. For row *k* starting at 1, add the reserve and *k* times the duration to the current quote age. Exactly 300 seconds is allowed. If the per-row delay pushes a pass past the limit, the row becomes `REVIEW` with reason `SERIAL_REVIEW_TOO_LATE`. The last start time refers to starting the whole review. A later grant does not extend an earlier quote. Run a new check before relying on prices again. Review durations are illustrative, and this tool makes no payments.

## Can the reviewer finish in time?

[Try a 60-second review](https://qhuynguyen0812-cyber.github.io/grant-manifest-watch/demo/handoff/). Select **3m 57s later**. The price still passes, but 59 seconds remain. Check **Allow 60 seconds for review** to see the watcher request a fresh observation. Step back to **3m 56s later**. The same grant now has exactly one minute left.

Add `--reserve-seconds 60` to the handoff command below. The optional value is a whole number from 0 to 300 and defaults to zero. The agent checks the time again after reading the local files. Each original pass reports the latest start time in Unix seconds. A short window returns `QUOTE_WINDOW_TOO_SHORT` and an expired quote returns `QUOTE_EXPIRED_SINCE_CAPTURE`. This allowance tests only quote age. Market prices and onchain conditions may change sooner.

## What if a reviewer arrives late?

[Move the clock forward by one second](https://qhuynguyen0812-cyber.github.io/grant-manifest-watch/demo/handoff/). At capture, the 50 PYUSD proposal met its $50 floor. The price was already four seconds old. A reviewer arriving 296 seconds later would see the last valid second. At 297 seconds the result changes to review. The delay is simulated using the first recorded quote.

The table covers **all 49 planned checks** from 13 Dec 2026 04:48:07 to 14 Dec 2026 06:29:49 UTC. Four unchanged proposals produced 185 holds, 10 requests for review and 1 pass. Choose **Key checks** to see the first and last readings, changes, source errors, recoveries and longer intervals.

The watcher held the grant with a mismatched mint even when a data source failed. None of the grants passed during those checks.

- Check 3 lacked CoinGecko prices. The watcher sent 2 grants for review. All sources responded at check 4.
- Check 19 lacked Solana account data. The watcher sent 3 grants for review. All sources responded at check 20.
- Check 44 lacked CoinGecko prices. The watcher sent 2 grants for review. All sources responded at check 45.
- Check 46 lacked Solana account data. The watcher sent 3 grants for review. All sources responded at check 47.

The watcher requested a 30-minute delay. With a minute allowed for data collection, 3 intervals exceeded 31 minutes. The longest lasted 82 minutes and 17 seconds. There is no estimate for missing time. Run `python handoff_demo.py` offline to verify the evidence hashes, replay all 196 decisions, cross-check prices and fees with exact arithmetic and rebuild the table. The [watcher version used for capture](https://github.com/qhuynguyen0812-cyber/grant-manifest-watch/commit/2a89aae9510c65df6e9aac96c340b630b0bb623a) predates the handoff check.

## When the price service drops out

[Inspect the 11 checks](https://qhuynguyen0812-cyber.github.io/grant-manifest-watch/demo/boundary/index.html) · [Jump to the interruption](https://qhuynguyen0812-cyber.github.io/grant-manifest-watch/demo/boundary/index.html#check-8)

In a separate unattended run, the agent checked two grants with a fixed $50 minimum for 14 minutes and 6 seconds. We set the minimum on both 50 USDC and 50 PYUSD before starting. **Eight of the 20 available valuations rounded to $50.00 but fell short.** The agent held all eight.

| Check | 50 USDC | 50 PYUSD | What changed |
|---|---|---|---|
| 2 | Hold at $49.993850 | Hold at $49.999650 | The unrounded PYUSD value fell short by $0.000350. |
| 3 | Hold at $49.994050 | Pass at $50.00 | An exact match passed. |
| 8 | Review | Review | CoinGecko returned HTTP 429. Neither grant reused its last price. |
| 9 | Hold at $49.993650 | Hold at $49.998800 | Prices recovered. Both grants fell short. |

The copied mint and the BERN fee stayed on hold in all 11 checks. Run `python boundary.py` to replay the 44 decisions, check the arithmetic with integer fees and rational prices, and rebuild the table. It uses the recorded source data. This short test demonstrates the fallback on one real interruption. It cannot establish uptime.

![Two fixed grants before and after a price request failed](output/playwright/boundary.png)

## Was it the price or a change in the grant?

[Inspect four checks of an edited grant list](https://qhuynguyen0812-cyber.github.io/grant-manifest-watch/demo/edits/timeline.html). Checks 2 and 4 both valued 50 USDC at **49.993600 USD**. The same amount failed a 51 USD minimum and passed a 48 USD minimum. Each card compares the unrounded value with the minimum in effect at that check. The [50 PYUSD grant](https://qhuynguyen0812-cyber.github.io/grant-manifest-watch/demo/edits/timeline.html#grant-usd-floor) in this run required 55 USD. When the asset and mint match, the watcher replays the previous terms against the current observation so a reviewer can isolate the effect of the edit.

For this experiment we edited an example file while the agent was running. The data came from public CoinGecko and Solana reads. The watcher made 15 decisions in four rounds spanning 207 seconds. No transfers were prepared.

| Check | Input change | Travel grant | Copied mint |
|---|---|---|---|
| 1 | Start at a $48 minimum | Pass | Hold |
| 2 | Raise the minimum to $51 | Hold | Hold |
| 3 | Remove the copied mint row | Hold | Absent |
| 4 | Restore the original file | Pass | Hold |

Rebuild the comparison with `python timeline.py demo/edits --example`. Removal appears separately in the CLI and the queue. The comparison skips replaced assets and mint addresses because the new snapshot may only cover their replacements.

## Would 50 tokens cover a $50 promise?

[Replay the same nine observations at four policy settings](https://qhuynguyen0812-cyber.github.io/grant-manifest-watch/demo/floors/). In a separate 12 minute 49 second run, every 50 PYUSD example displayed as $50.00 at two decimals. Only two met a $50 minimum. At check 1 the net value was $49.997200. Check 2 reached exactly $50. The rule accepts equality.

| Minimum net USD | 50 USDC passes | 50 PYUSD passes |
|---|---:|---:|
| $50 | 0 of 9 | 2 of 9 |
| $49.995 | 0 of 9 | 9 of 9 |
| $49.99 | 9 of 9 | 9 of 9 |
| Original terms ($48 and $55 respectively) | 9 of 9 | 0 of 9 |

These are offline policy scenarios using the same Solana mint data and CoinGecko quotes. The unattended run used the original terms. All 36 original decisions replayed, and the queue recorded no changes after the first check. This short sample does not measure future prices or reliability. To reproduce the comparison, run `python floors.py` from the repository root and open `demo/floors/index.html`. Each check links to its complete JSON.

## What if the agent cannot verify a mint?

[Replay four consecutive checks of the BERN grant](https://qhuynguyen0812-cyber.github.io/grant-manifest-watch/demo/watch/timeline.html#grant-zero-fee-award) from a second run on December 12. The same four example grants ran unattended for 4 minutes and 55 seconds between first and last observations. On check 2, the CoinGecko lookup for BERN failed. The agent stopped relying on the previous mapping and marked the grant for review. Check 3 confirmed the mint again and restored the hold for a 26.9 BERN fee. Check 4 produced no new alert. The other three decisions stayed steady.

Run `python timeline.py demo/watch --example` to regenerate the timeline from all 16 decisions. For your own watch run, use `python timeline.py runs/review-YOUR_DIRECTORY` and open `timeline.html` in that directory. Keep each run separate. The tool checks file sequence, observation times, evidence fingerprints and replayed decisions before writing the report. A missing last observation cannot be detected without an external record of the expected count. This short run shows one observed interruption and recovery. It does not estimate uptime.

## Try it offline

Use Python 3.10 or newer. [Configuration example](.env.example) lists the optional credentials for live checks. Offline replay needs no key. The agent uses the Python standard library. Clone the repository and run these commands from its root.

```sh
python grantwatch.py replay demo/observation.json
python grantwatch.py replay demo/round-two.json
python -m unittest -v
```

Open `demo/index.html` directly in a browser. Choose **Needs attention** and expand **zero-fee-award**. At finalized slot 479889813 the BERN mint charged 269 basis points. A proposed 1,000 BERN award with a zero-fee allowance would deliver 973.1 BERN. Open **Watch history** to see what changed when the price endpoint returned HTTP 429 in a separate, two-round run. The missing quotes moved two rows to review. The wrong-mint and excessive-fee rows stayed on hold.

The four proposed amounts and policy limits are examples. The mint mappings, chain records, quotes and source error in the three evidence files were observed on the public APIs. No awards were sent in this demo.

### Check the BERN fee against settled transfers

The demo recorded BERN’s 2.69% transfer fee at slot 479889813. We applied that same snapshot to four transfers in two later public transactions. In the first, one sender transferred 1,355.48231 BERN to a recipient whose balance increased by 1,319.01983 BERN. The model predicted the 36.46248 BERN difference to the smallest unit. In the second, an intermediate account received BERN and forwarded its entire spendable balance. Its net change was zero even though both transfers incurred fees. [Split transfer](https://explorer.solana.com/tx/5XUswTJ8a8v7PLXCewHjK5LBdk6fK3uS3iH5ZVKgQH45F3Lz93EsRdgvp8JbNEzW3gAfP7MWPoPZJELXoSreCC3c) · [Forwarded transfer](https://explorer.solana.com/tx/JjATa6c8aZ9cxr8nZrJc7EjEtLm8Cf4Es4zpeh8r9jSbtLZShqrSzWK4Fka8BdtEvdnBf7gRA23LbUwrvRbzqZz)

Open **Trace the forwarded amount** in the [review queue](https://qhuynguyen0812-cyber.github.io/grant-manifest-watch/demo/#fee-check) to check the two legs without an explorer. The middle account received 1,140.89366 BERN after the first fee and sent exactly that much onward. Its change was zero. The recipient received 1,110.20362 BERN after the second fee. Both tables use the recorded balances. To check the source independently, use the command below.

Run `python verify_bern_example.py` to fetch both finalized transactions, run the grant policy on their gross amounts and compare the predicted change with the recorded change for every BERN account. The script uses public data and needs no wallet or API key. The transactions were selected retrospectively to test the fee calculation. [Recorded results in base units](demo/bern-settlement.json)

Expand **usd-floor** to see how much the proposal falls short. At the recorded price of $1 per PYUSD, a 50 PYUSD proposal needs another 5 PYUSD to meet its $55 floor. The report computes the smallest gross quantity that would pass using the observed price, active fee schedule, mint precision and the grant's fee limit. If the required quantity exceeds those limits, the report says so. A later payout needs a fresh check.

![Review queue for four proposed grants](output/playwright/queue.png)

![Fee evidence for the BERN grant](output/playwright/fee.png)

![Policy changes across two actual observations](output/playwright/history.png)

## Run the agent on a manifest

Copy `examples/review.json`. Give each row a unique ID, a CoinGecko asset ID, the proposed Solana mint, the gross token amount, the minimum acceptable net USD value and the maximum acceptable fee in tokens. Use decimal strings for amounts. A manifest can contain 1 to 50 rows. The program reads your manifest again before each round.

```sh
python grantwatch.py check examples/review.json
python grantwatch.py watch examples/review.json --rounds 3 --interval 90
```

For the hackathon's complimentary Analyst plan, set `COINGECKO_PRO_KEY` in the launching shell. Both the mint lookup and batch quote then use CoinGecko's Pro API. For a Demo key, set `COINGECKO_DEMO_KEY`. The Analyst key takes precedence if both are set. Leaving both unset uses the public API, subject to rate limits. The saved evidence records the source URLs. API keys travel in request headers and stay out of those URLs. [CoinGecko Pro authentication](https://docs.coingecko.com/reference/authentication) · [Demo authentication](https://docs.coingecko.com/demo/reference/authentication)

The command prints the path to a local `index.html`. Open it to review the grants and download the evidence for that round. During a watch, refresh the same page after the next check to see which grants changed and open both sets of evidence. The files stay in a separate directory under `runs/` for each run.

For machine-readable results, open `queue.json` for the hold, review and pass lists, changed IDs, removed IDs and the underlying bundle filename. The first check lists all grants as changed. Later checks flag changes in decisions, fees and registered mints. If an organizer edits the proposed quantity, minimum USD value or fee limit, the history report shows the old and new amounts even when the verdict stays the same. If CoinGecko changes an asset's Solana address, the report shows both addresses. Small price fluctuations that keep a decision the same are available in the bundle.

### If two versions of a grant disagree

Suppose a 50 USDC row lists two minimums, $60 and $48. At the recorded price the first would stop the award and the second would pass. The watcher rejects duplicate fields at any depth before asking for prices. Replay, resume and handoff also reject ambiguous files, even when the last value would match the saved fingerprint. A conflicting price in the batch makes prices unavailable for that check. Independent mint and fee checks still run.

The watcher reads the proposal again after collecting data. If the contents changed during that window, it stops before saving the round. Fix the proposal and rerun the check, or resume a watch that has earlier observations. The previous queue describes the last saved round. Use the handoff check below against the current file before relying on it. Edits between rounds continue to work. This check compares two reads and does not lock the proposal.

Run the offline examples with `python -m unittest -v test_inputs`.

### Continue a stopped watch

If the laptop sleeps or the watcher stops, use the same manifest and the exact local folder printed by the original command. Stop any older version of the watcher first. Only this version takes the local writer lock.

~~~sh
python grantwatch.py watch examples/review.json --resume runs/review-YOUR_DIRECTORY --rounds 12 --interval 90
~~~

The target is **12 checks in total**. With 7 already saved, the agent collects 5 more. Retrying after the twelfth makes no price or chain requests. If the next check is overdue, the watcher takes one new reading and leaves the gap visible in the review page and in `queue.json` under `seconds_since_previous`. It never estimates prices for missed checks.

Before collecting, the agent replays every saved decision, verifies the file sequence and rebuilds the page and queue from evidence. This also recovers a last check saved just before a crash interrupted the queue update. The first new reading compares against that check, including changes to grant terms. A broken history, mismatched index or second active writer stops the run. Use a single local filesystem. Keep the manifest outside the run folder and avoid manually editing saved files. The hashes check consistency and cannot prove who captured the data.

**Try a recovery offline.** Run `python -m unittest test_resume -v`. The tests interrupt a queue write, continue from the saved evidence and confirm the next check appears exactly once. They also cover changed grant terms, a clock moving backward and a second writer. The inputs are archived snapshots and the tests use no API keys.

### Check the latest result before using it

Run `python handoff.py runs/review-YOUR_DIRECTORY examples/review.json` with the actual directory printed by the watcher and the current manifest. The command reads local files only. It replays the latest indexed observation, checks the grant terms by ID and adds elapsed time to each passing quote’s original age. A quote over 300 seconds old moves to review. A previous hold or review cannot turn into a pass.

Exit 0 means every row passed the recorded checks and its price still meets the time limit. Exit 1 means at least one row needs attention. Exit 2 means the command could not validate the inputs, for example if the manifest changed or a newer observation is still being published. Check the JSON result and run a fresh observation if needed.

Use a trusted local directory and an accurate system clock. The check does not refresh prices or chain state. It cannot guarantee execution terms or authorize a payment.

Use either command below to build a portable HTML report. Keep the JSON files beside the report or preserve their relative paths.

```sh
python review_page.py demo/observation.json review.html --example
# Rebuild the published example with its separate, recorded fee check
python review_page.py demo/observation.json demo/index.html --example --history-page demo/history.html --bern-check demo/bern-settlement.json --timeline-page demo/watch/timeline.html --floor-page demo/floors/index.html --edits-page demo/edits/timeline.html --boundary-page demo/boundary/index.html --handoff-page demo/handoff/index.html --overlap-page demo/boundary/overlap.html
python review_page.py demo/round-two.json history.html --previous demo/round-one.json --example
```

## How CoinGecko API is used

The agent looks up each manifest asset with the CoinGecko coin-details endpoint. It takes the Solana contract address and decimals from the platform mapping. A single simple-price request retrieves USD observations and their update timestamps for all unique assets. A stale quote (over five minutes), a future quote or an unavailable mapping sends a row to review. The evidence bundle includes the source URLs and the timestamp used for each decision. [CoinGecko API](https://www.coingecko.com/en/api)

## How Solana is used

The agent checks the RPC genesis hash and reads the proposed mints in one finalized account batch, bracketed by two epoch reads. It checks the owning token program, initialization, decimals and relevant extensions. For a Token-2022 transfer fee it picks the schedule active at the observed epoch, rounds up in integer base units and applies the mint's maximum fee. The net quantity determines the indicative USD value. A configured transfer hook or an unrecognized extension requires review.

A pass means the observed mint, nominal transfer fee and price satisfy the row's stated limits. A later price or epoch can change that decision. Recipient token-account state, account creation costs, transaction fees, liquidity and execution are outside this check. The agent performs only public reads and requires no wallet.

## Reproduce a decision

Each JSON bundle includes the manifest, observation, decisions and a SHA-256 fingerprint of its evidence. Offline replay checks the fingerprint and independently recomputes each decision. The fingerprint detects changes relative to the published bundle. It does not authenticate a third-party RPC response. The published examples can be checked against the fixed repository revision.

This project was built in December 2026 with AI assistance. Policy decisions during operation are deterministic.
