"""Publish a small, reproducible cross-check of the recorded $50 run."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

from grantwatch import atomic_text
from review_page import h
from timeline import replay
from strict_json import read_json

HERE = Path(__file__).resolve().parent
FOLDER = HERE / "demo" / "boundary"
EXPECTED = 11
TARGETS = ("travel-grant", "usd-floor")
CONTROLS = ("copied-mint", "zero-fee-award")


def expected_manifest():
    rows = read_json((HERE / "examples" / "review.json").read_bytes())["grants"]
    for row in rows:
        if row["id"] in TARGETS:
            row["minimum_net_usd"] = "50"
    return {r["id"]: r for r in rows}


def crosscheck(grant, observation):
    """Second calculation for this fixed experiment, in integer units and fractions."""
    asset, mint = grant["asset"], grant["mint"]
    mapped = observation["catalog"].get(asset)
    if not mapped:
        return "REVIEW", None
    if mapped["mint"] != mint:
        return "HOLD", None
    chain = observation["chain"]
    if not chain or mint not in chain.get("accounts", {}):
        return "REVIEW", None
    if (chain["genesis"] != "5eykt4UsFv8P8NJdTREpY1vzqKqZKvdpKuc147dw2N9d"
            or not chain["before_slot"] <= chain["slot"] <= chain["after_slot"]):
        raise ValueError("unexpected network or slot")
    info = chain["accounts"][mint]["data"]["parsed"]["info"]
    if not info["isInitialized"] or mapped["decimals"] != info["decimals"]:
        raise ValueError("mint precision differs")
    scale = 10 ** info["decimals"]
    gross = int(grant["tokens"]) * scale
    fee = 0
    for ext in info.get("extensions", []):
        if ext["extension"] == "transferFeeConfig":
            config = ext["state"]
            schedule = config["newerTransferFee"]
            if schedule["epoch"] > chain["epoch"]:
                schedule = config["olderTransferFee"]
            raw = gross * schedule["transferFeeBasisPoints"]
            fee = min(schedule["maximumFee"], -(-raw // 10_000))
    if fee > int(grant["maximum_token_fee"]) * scale:
        return "HOLD", None
    quote = observation["quotes"].get(asset)
    if not quote or not 0 <= observation["captured_at"] - quote["asof"] <= 300:
        return "REVIEW", None
    value = Fraction(gross - fee, scale) * Fraction(quote["usd"])
    return ("PASS" if value >= int(grant["minimum_net_usd"]) else "HOLD"), value


def audit(folder=FOLDER, *, expected=EXPECTED):
    run = replay(folder)
    if len(run) != expected:
        raise ValueError("incomplete or extended run")
    terms = expected_manifest()
    for step in run:
        if step["terms"] != terms:
            raise ValueError("unexpected grant list")
        snap = read_json((folder / step["file"]).read_bytes())["evidence"]["snapshot"]
        for key, grant in terms.items():
            row = step["rows"][key]
            status, value = crosscheck(grant, snap)
            if row["status"] != status or (value is None) != ("net_usd" not in row):
                raise ValueError("decision mismatch")
            if value is not None and Fraction(row["net_usd"]) != value:
                raise ValueError("net value mismatch")
    return run


def cell(row, previous):
    state = row["status"]
    changed = previous is not None and previous["status"] != state
    exact = "$" + row["net_usd"] if "net_usd" in row else "Unavailable"
    transition = f' <small>from {h(previous["status"])}</small>' if changed else ""
    return (f'<td class="{state.lower()}"><b>{h(state)}</b>{transition}'
            f'<span>{h(exact)}</span></td>')


def recovery(run):
    """Explain one interruption using the audited observations, without a new API call."""
    before, missing, after = run[6:9]
    grant_id = "usd-floor"
    rows = [s["rows"][grant_id] for s in (before, missing, after)]
    if ([r["status"] for r in rows] != ["PASS", "REVIEW", "HOLD"]
            or missing["errors"].get("quotes") != "HTTP 429"
            or "net_usd" in rows[1] or "quote_usd" in rows[1]
            or any(step["terms"][grant_id] != before["terms"][grant_id] for step in (missing, after))):
        raise ValueError("unexpected PYUSD recovery sequence")
    terms = before["terms"][grant_id]
    floor = Decimal(terms["minimum_net_usd"])
    gap = floor - Decimal(rows[2]["net_usd"])
    if (terms["asset"] != "paypal-usd" or Decimal(terms["tokens"]) != 50 or floor != 50
            or Decimal(rows[0]["net_usd"]) != floor or gap <= 0):
        raise ValueError("unexpected example amounts")
    labels = ("Met the minimum", "No price available", "Below the minimum")
    amounts = (f"${floor:.6f}", "HTTP 429", "$" + rows[2]["net_usd"])
    parts = []
    for n, row in enumerate(rows):
        state = row["status"]
        step = run[6 + n]
        stamp = datetime.fromtimestamp(step["stamp"], timezone.utc).strftime("%H:%M:%S")
        parts.append(f'<li class="{state.lower()}"><a aria-label="Check {n+7} in the comparison table" href="#check-{n+7}">Check {n+7}</a>'
                     f'<time>{stamp} UTC</time><b>{state}</b><span>{h(amounts[n])}</span>'
                     f'<small>{labels[n]}</small></li>')
    day = datetime.fromtimestamp(before["stamp"], timezone.utc).strftime("%d %b %Y")
    return (f'<section id="recovery" aria-labelledby="why"><h2 id="why">One grant, three decisions</h2>'
            f'<p>On {day}, the agent checked the same 50 PYUSD against a $50 minimum.</p>'
            f'<ol>{"".join(parts)}</ol><p>When CoinGecko rate-limited the request, the agent discarded '
            f'the earlier pass. The next price left the grant <strong>${gap:f} short</strong>. '
            f'Choose a check to compare both grants and inspect the source JSON.</p></section>')


def render(run):
    if (run[7]["errors"].get("quotes") != "HTTP 429" or run[8]["errors"]
            or any(run[7]["rows"][k]["status"] != "REVIEW" or run[8]["rows"][k]["status"] != "HOLD"
                   for k in TARGETS)
            or any(step["rows"][k]["status"] != "HOLD" for step in run for k in CONTROLS)):
        raise ValueError("source interruption differs from the recorded example")
    table = []
    for i, step in enumerate(run):
        at = datetime.fromtimestamp(step["stamp"], timezone.utc).strftime("%H:%M:%S")
        prev = run[i - 1]["rows"] if i else {}
        cells = "".join(cell(step["rows"][key], prev.get(key)) for key in TARGETS)
        table.append(f'<tr id="check-{i+1}"><th scope="row"><a href="{h(step["file"])}">'
                     f'Check {i+1}</a><time>{at}</time></th>{cells}</tr>')
    seconds = run[-1]["stamp"] - run[0]["stamp"]
    count = len(run)
    date = datetime.fromtimestamp(run[0]["stamp"], timezone.utc).strftime("%d %b %Y")
    controls = sum(s["rows"][k]["status"] == "HOLD" for s in run for k in CONTROLS)
    flips = sum(left["rows"][k]["status"] != right["rows"][k]["status"]
                for left, right in zip(run, run[1:]) for k in TARGETS)
    rounded = sum(r["status"] == "HOLD" and "net_usd" in r and
                  Decimal(r["net_usd"]).quantize(Decimal("0.01")) == 50
                  for step in run for k in TARGETS for r in [step["rows"][k]])
    unavailable = sum(step["rows"][k]["status"] == "REVIEW" for step in run for k in TARGETS)
    return f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="icon" href="data:,"><title>One fixed $50 rule · Grant Manifest Watch</title>
<style>
*{{box-sizing:border-box}}body{{margin:0;color:#193a36;background:#f7f8f4;font:16px/1.55 system-ui,sans-serif}}
main{{max-width:820px;margin:auto;padding:28px 22px}}a{{color:#166252;text-underline-offset:3px}}
h1{{font:normal clamp(32px,6vw,50px)/1.04 Georgia,serif;letter-spacing:-1.3px;margin:22px 0 15px}}
p{{max-width:67ch}}.eyebrow,footer,caption,time,small{{font-size:13px;color:#455f5c;font-weight:400}}
.eyebrow{{margin-top:24px;font-variant-numeric:tabular-nums}}
aside{{background:#153d38;color:white;padding:15px 20px;border-radius:12px;margin:20px 0}}
aside strong{{color:#a8f6c9}}table{{width:100%;border-collapse:collapse;background:white;font-variant-numeric:tabular-nums}}
caption{{text-align:left;margin-bottom:8px}}th,td{{padding:10px 16px;text-align:left;border-bottom:1px solid #d4e2db}}
thead{{background:#e4efe9}}span,time{{display:block}}td b{{font-size:12px;letter-spacing:.4px}}
td span{{font-family:Consolas,monospace}}.pass b{{color:#086444}}.hold b{{color:#933b26}}.review b{{color:#815312}}
tr:target{{outline:2px solid #196753;outline-offset:-2px;background:#eaf9ec}}h2{{font-size:19px;margin-top:24px}}
#recovery{{scroll-margin:16px;background:#fff;border:1px solid #cbd9d4;border-radius:12px;padding:18px;margin:20px 0}}
#recovery h2,#recovery p{{margin:0}}#recovery p{{font-size:14px;margin-top:6px}}
ol{{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));margin:16px 0;list-style:none;padding:0;gap:10px}}
li{{padding:12px;border-left:3px solid #bdd1c8;background:#f5f8f5}}li b,li small{{display:block}}
li span{{font:16px/1.5 Consolas,monospace}}li b{{margin-top:10px;font-size:13px}}li a{{font-weight:600}}
li.pass{{border-color:#17835a}}li.review{{border-color:#b97c12}}li.hold{{border-color:#af4a32}}
tr{{scroll-margin-top:65px}}:focus-visible{{outline:3px solid #247860;outline-offset:3px}}
@media(max-width:630px){{ol{{grid-template-columns:1fr;gap:6px}}li{{display:grid;grid-template-columns:1fr auto;gap:0 8px;padding:8px 10px}}
li a{{font-size:14px}}li time{{align-self:center;font-size:12px}}li b{{margin:0;align-self:center}}li small{{grid-column:1/-1}}
#recovery{{padding:12px}}li span{{font-size:14px;text-align:right}}}}
@media(max-width:540px){{main{{padding:18px 10px}}th,td{{padding:9px 4px;font-size:13px}}
td small{{display:block;font-size:11px}}span{{font-size:12px;overflow-wrap:anywhere}}time{{font-size:11px}}}}
</style><main><a href="../index.html">← Review queue</a>
<div class="eyebrow">{date} UTC · {count} checks over {seconds//60}m {seconds%60}s · Solana mainnet</div>
<h1>When does $50.00 fall short?</h1>
<p>Two example grants promise at least $50 each. We kept the proposals fixed at 50 USDC and 50 PYUSD.
The agent rechecked their mints, token fees and CoinGecko prices on its own. No payments were sent.</p>
<aside><strong>{rounded} of {count*2-unavailable} priced checks</strong> would display $50.00 to the nearest cent even though
the observed net amount fell short. The agent held those grants. Across the two rows there were
<strong>{flips} changes of status</strong> and {unavailable} decisions requiring review.</aside>
{recovery(run)}
<table><caption>Net USD at each check. Open a check for the original JSON.</caption>
<thead><tr><th scope="col">UTC</th><th scope="col">50 USDC</th><th scope="col">50 PYUSD</th></tr></thead>
<tbody>{''.join(table)}</tbody></table>
<h2>Read the decision</h2>
<p>Pass requires a matching mint, no token fee and a net value of at least $50 before rounding.
A missing or stale price requires review. Each observation stands alone. A later check can reverse a pass.</p>
<p>Two other rows test a copied mint address and a BERN fee above the permitted zero.
The agent held {controls} of {count*2} control decisions. A second calculation using fractions and integer
token units reproduced all {count*4} recorded decisions. The two calculations use the same source records.</p>
<footer>Market data by <a href="https://www.coingecko.com/en/api">CoinGecko</a>.
This short run measures decisions for an example list. It cannot establish long-term reliability or the value of an actual transfer.</footer>
</main></html>"""


if __name__ == "__main__":
    atomic_text(FOLDER / "index.html", render(audit()))
