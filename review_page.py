"""Render the audited queue as an offline HTML file."""
from __future__ import annotations

from datetime import datetime, timezone
from html import escape
from pathlib import Path

from grantwatch import AWARD_TERMS, atomic_text, changes, verify_bundle
from policy import amount, floor_adjustment

LABELS = {"WITHIN_POLICY": "Within grant policy", "MINT_MISMATCH": "Mint does not match",
          "BELOW_USD_FLOOR": "Below USD minimum", "TOKEN_FEE_OVER_LIMIT": "Transfer fee exceeds limit",
          "PRICE_NOT_FRESH": "Quote is stale", "CHAIN_UNAVAILABLE": "Chain evidence unavailable"}


def h(value):
    return escape(str(value), quote=True)


def link(url, text):
    return f'<a href="{h(url)}" rel="noreferrer">{h(text)}</a>'


def field(label, value):
    return f"<div><dt>{h(label)}</dt><dd>{h(value)}</dd></div>"


def watch_delta(bundle, previous, previous_name):
    old_rows = verify_bundle(previous)
    new_rows = verify_bundle(bundle)
    old_time = previous["evidence"]["snapshot"]["captured_at"]
    new_time = bundle["evidence"]["snapshot"]["captured_at"]
    if new_time <= old_time:
        raise ValueError("previous observation must precede the current one")
    old_grants = {g["id"]: g for g in previous["evidence"]["manifest"]["grants"]}
    new_grants = {g["id"]: g for g in bundle["evidence"]["manifest"]["grants"]}
    keys, _, _ = changes({}, old_rows, old_grants.values())
    _, changed, removed = changes(keys, new_rows, new_grants.values())
    old = {row["id"]: row for row in old_rows}
    new = {row["id"]: row for row in new_rows}
    items = []
    for row_id in changed:
        before = old[row_id]["status"] if row_id in old else "ADDED"
        current = new[row_id]
        why = ", ".join(LABELS.get(r, r.replace("_", " ").lower()) for r in current["reasons"])
        fields = []
        prior = old.get(row_id, {})
        if (prior.get("asset") == current["asset"] and prior.get("expected_mint")
                and current.get("expected_mint") and prior["expected_mint"] != current["expected_mint"]):
            fields.extend((field("Previous CoinGecko mint", prior["expected_mint"]),
                           field("Current CoinGecko mint", current["expected_mint"])))
        if row_id in old_grants:
            before_terms, after_terms = old_grants[row_id], new_grants[row_id]
            for name, label in AWARD_TERMS.items():
                if amount(before_terms[name]) != amount(after_terms[name]):
                    fields.append(field(label, f"{before_terms[name]} → {after_terms[name]}"))
        details = "<dl>" + "".join(fields) + "</dl>" if fields else ""
        items.append(f"<li><b>{h(row_id)}</b> {h(before)} &rarr; {h(current['status'])} &middot; {h(why)}{details}</li>")
    for row_id in removed:
        items.append(f"<li><b>{h(row_id)}</b> removed from manifest</li>")
    delta = "<ul>" + "".join(items) + "</ul>" if items else "<p>No policy decisions changed.</p>"
    return (f'<section class="history"><h2>Changes since the previous check</h2>{delta}'
            f'<p>{new_time-old_time}s between observations &middot; '
            f'{link(previous_name, "Previous evidence JSON")}</p></section>')


def transfer_details(tx, decimals, label):
    # These two examples are pinned by bern_panel before any text is rendered.
    from decimal import Decimal

    def units(value):
        return format(Decimal(value).scaleb(-decimals), f'.{decimals}f')

    def account(key):
        return h(key[:4] + '…' + key[-4:])

    legs = []
    for item in tx['transfers']:
        gross, fee = int(item['gross_units']), int(item['predicted_fee_units'])
        legs.append(f'''<li><b>{account(item["source"])} → {account(item["destination"])}</b>
            <span>{units(gross)} sent − {units(fee)} fee = <strong>{units(gross-fee)} received</strong></span></li>''')
    balances = ''.join(
        f'''<tr><th scope="row">{account(row['account'])}</th>
        <td>{units(row['predicted_units'])}</td><td>{units(row['observed_units'])}</td></tr>'''
        for row in tx['account_deltas']
    )
    return f'''<details class="trace"><summary>{h(label)}</summary>
    <p>Slot {tx['slot']:,} · BERN amounts</p>
    <ol>{''.join(legs)}</ol>
    <table><caption>Net change per token account (BERN)</caption>
    <thead><tr><th scope="col">Account</th><th scope="col">Expected</th><th scope="col">Observed</th></tr></thead>
    <tbody>{balances}</tbody></table></details>'''


def bern_panel(bundle, check, filename):
    # Build the optional panel for the recorded example only.
    import hashlib
    import json
    from collections import Counter
    from decimal import Decimal
    from policy import inspect
    from verify_bern_example import SIGNATURES

    snap = bundle["evidence"]["snapshot"]
    row = next((g for g in bundle["evidence"]["manifest"]["grants"] if g["id"] == "zero-fee-award"), None)
    txs = check["transactions"]
    if (row is None or check["bundle_sha256"] != bundle["sha256"] or check["mint"] != row["mint"]
            or check["observation_slot"] != snap["chain"]["slot"]
            or tuple(tx["signature"] for tx in txs) != SIGNATURES):
        raise ValueError("The fee check belongs to a different observation.")
    decimals = inspect(row, snap)["decimals"]
    links = []
    transfers = balances = 0
    for tx in txs:
        if tx["slot"] <= check["observation_slot"] or not tx["transfers"]:
            raise ValueError("Expected a later transfer.")
        expected = Counter()
        for item in tx["transfers"]:
            gross = int(item["gross_units"])
            tokens = format(Decimal(gross).scaleb(-decimals), "f")
            fee = int(inspect({**row, "tokens": tokens}, snap)["fee_units"])
            if str(fee) != item["predicted_fee_units"]:
                raise ValueError("Fee differs from recorded policy.")
            expected[item["source"]] -= gross
            expected[item["destination"]] += gross - fee
            transfers += 1
        changes = tx["account_deltas"]
        if len(changes) != len(expected) or {a["account"] for a in changes} != set(expected):
            raise ValueError("Missing or repeated balance record.")
        for a in changes:
            if not str(expected[a["account"]]) == a["predicted_units"] == a["observed_units"]:
                raise ValueError("Recorded balance change differs.")
            balances += 1
        links.append(link("https://explorer.solana.com/tx/" + tx["signature"], f"Slot {tx['slot']:,}"))
    # Bind the narrative to the exact two replays, even for coordinated edits to the inputs.
    encoded = json.dumps(check, sort_keys=True, separators=(",", ":")).encode()
    if hashlib.sha256(encoded).hexdigest() != "8657529ea804d735f708e906509d86731173454e395f2a2893576c8bde9c8553":
        raise ValueError("The comparison differs from the archived BERN example.")
    return f'''<section class="history" id="fee-check"><h2>Did the fee match on Solana?</h2>
<p>The fee rule behind <b>zero-fee-award</b> matched <b>{balances} account balance changes</b>
across <b>{transfers} transfers</b>. One account forwarded everything it received.
Its balance ended unchanged, even though both transfers incurred fees.</p>
<p>These are public transactions selected after settlement. The grants in the queue are examples.</p>
{transfer_details(txs[1], decimals, "Trace the forwarded amount")}
{transfer_details(txs[0], decimals, "Trace the split payment")}
<p>{' · '.join(links)} · {link(filename, "Compare the numbers (JSON)")}</p></section>'''


def page(bundle, evidence_name, example=False, previous=None, previous_name=None, history_name=None,
         *, bern_check=None, bern_name=None, timeline_name=None, floor_name=None, edits_name=None, boundary_name=None,
         handoff_name=None, overlap_name=None):
    decisions = verify_bundle(bundle)
    panel = ""
    if bern_check is not None:
        if not example or not bern_name:
            raise ValueError("The BERN check requires the recorded example and a filename.")
        panel = bern_panel(bundle, bern_check, bern_name)
    story = ""
    if edits_name:
        if not example:
            raise ValueError("The edit replay belongs to the recorded demo.")
        story = (f'<p class="note">{link(edits_name, "Why did a passing grant go on hold?")} '
                 'Compare the old and new award terms at the same price.</p>')
    if floor_name:
        if not example:
            raise ValueError("The floor comparison belongs to the recorded demo.")
        story += (f'<p class="note">{link(floor_name, "Would 50 tokens cover $50?")} '
                 'Replay nine separate observations. A price rounded to cents can hide a shortfall.</p>')
    if boundary_name:
        if not example:
            raise ValueError("The fixed threshold run belongs to the example queue.")
        story = (f'<p class="note">{link(boundary_name, "When did the $50 decision change?")} '
                 'Compare consecutive checks of an unchanged grant list.</p>') + story
    if handoff_name:
        if not example:
            raise ValueError("The handoff replay belongs to the example queue.")
        story = (f'<p class="note">{link(handoff_name, "Is a pass still fresh five minutes later?")} '
                 'Move the clock forward and filter the recorded checks by changes, outages and gaps.</p>'
                 f'<p class="note">{link(handoff_name + "#serial", "What if you review the grants one by one?")} '
                 'Compare 98 and 99 seconds per row. Keep the grant terms fixed.</p>'
                 f'<p class="note">{link(handoff_name + "#recovery", "What if the watcher stops mid-save?")} '
                 'Inspect the recovery of check 19 and repeat 98 simulated interruptions offline.</p>') + story
    if story:
        story = '<section class="history experiments"><h2>Replay the agent</h2>' + story + '</section>'
    snap = bundle["evidence"]["snapshot"]
    grants = {r["id"]: r for r in bundle["evidence"]["manifest"]["grants"]}
    at = datetime.fromtimestamp(snap["captured_at"], timezone.utc).strftime("%d %b %Y · %H:%M UTC")
    cards = []
    for row in sorted(decisions, key=lambda r: (r["status"] == "PASS", r["id"])):
        g = grants[row["id"]]
        code = row["reasons"][0]
        token = (snap["catalog"].get(row["asset"]) or {}).get("symbol") or row["asset"]
        token = token.upper()
        fields = [field("Proposed mint", row["mint"]), field("CoinGecko mint", row.get("expected_mint", "Unavailable"))]
        if "fee_tokens" in row:
            fields += [field("Token fee / allowed", f"{row['fee_tokens']} / {g['maximum_token_fee']} {token}"),
                       field("Recipient quantity", f"{row['net_tokens']} {token}")]
        if "net_usd" in row:
            fields += [field("Indicative value / minimum", f"\u0024{row['net_usd']} / \u0024{g['minimum_net_usd']}"),
                       field("USD quote age", f"{row['quote_age_seconds']}s at capture")]
        if row.get("extensions"):
            fields.append(field("Mint extensions", ", ".join(row["extensions"])))
        if "next_fee" in row:
            fields.append(field("Scheduled fee", f"{row['next_fee']['fee_units']} base units at epoch {row['next_fee']['epoch']}"))
        if code == "MINT_MISMATCH":
            explanation = f"The proposed mint differs from CoinGecko’s Solana address for {token}. Confirm the intended asset before changing the list."
        elif code == "TOKEN_FEE_OVER_LIMIT":
            explanation = f"The recipient would get {row['net_tokens']} {token} after a {row['fee_tokens']} {token} fee."
        elif code == "BELOW_USD_FLOOR":
            explanation = f"The indicative value is \u0024{row['net_usd']}. The grant requires at least \u0024{g['minimum_net_usd']}."
            adjustment = floor_adjustment(g, row, snap)
            if adjustment is None:
                fields.append(field("At the recorded quote", "No representable quantity meets both the USD minimum and the token fee limit."))
            else:
                gross, increase = adjustment
                fields.extend((field("Minimum gross at the recorded quote", f"{gross} {token}"),
                               field("Increase over proposal", f"{increase} {token}")))
        elif code == "WITHIN_POLICY":
            explanation = f"The supplied mint matches. The token fee and indicative USD value meet this grant's limits."
        else:
            explanation = "Check the evidence or refresh the observation before releasing this row."
        sources = link("https://www.coingecko.com/en/coins/"+row["asset"], "CoinGecko asset") + " · " + link(
            "https://explorer.solana.com/address/"+row["mint"], "Solana mint")
        cards.append(f'''<details class="row {h(row['status'].lower())}" data-status="{h(row['status'])}">
<summary><span class="pill">{h(row['status'])}</span>
<span class="identity"><b>{h(row['id'])}</b><small>{h(LABELS.get(code, code.replace('_',' ').title()))}</small></span>
<span class="amount">{h(g['tokens'])} {h(token)}</span><span class="toggle" aria-hidden="true">+</span></summary>
<div class="evidence"><p>{h(explanation)}</p><dl>{''.join(fields)}</dl><div class="links">{sources}</div></div></details>''')
    metrics = "".join(f'<div class="metric {s.lower()}"><b>{sum(r["status"]==s for r in decisions)}</b><span>{title}</span></div>'
                      for s, title in (("HOLD","Hold"),("REVIEW","Needs review"),("PASS","Within policy")))
    css = Path(__file__).with_name("report.css").read_text(encoding="utf-8")
    css += Path(__file__).with_name("queue.css").read_text(encoding="utf-8")
    if panel:
        css += Path(__file__).with_name("trace.css").read_text(encoding="utf-8")
    slot = snap["chain"].get("slot")
    epoch = snap["chain"].get("epoch")
    slot_label = link("https://explorer.solana.com/block/"+str(slot), f"Finalized slot {slot:,}") if slot else "Chain evidence unavailable"
    fixture = "<p class='note'>Sample grants with recorded market and mint data. Open a row to check the decision.</p>" if example else ""
    if boundary_name:
        fixture = ('<p class="note">Sample grants from a recorded check. Open any row for evidence. '
                   + link(boundary_name + "#recovery", "See how the agent handled a missing price →") + '</p>')
    if overlap_name:
        css += (".queue .overlap{margin:12px 0;background:#e7f2eb;font-size:15px;line-height:1.5;"
                "border-color:#b9d4c3;padding:12px 16px}.overlap small{display:block;margin-top:4px}"
                ".queue .overlap a{color:#125043}.overlap strong{margin-right:5px}")
        if not example or not boundary_name:
            raise ValueError("The overlap replay requires the recorded boundary example.")
        fixture = ('<p class="note">Open a grant below for evidence from this recorded example.</p>'
                   '<aside class="overlap"><strong>When should the agent stop trusting a pass?</strong> '
                   + link(overlap_name, "Compare two 103-second-old quotes →")
                   + ' <small>Separate replay · 12 Dec · 50 PYUSD · '
                   + link(boundary_name + "#recovery", "Missing price") + '</small></aside>')
    errors = "".join(f"<li>{h(source)} · {h(message)}</li>" for source, message in snap.get("errors",{}).items())
    if errors:
        errors = "<aside><strong>Unavailable sources</strong><ul>"+errors+"</ul></aside>"
    delta = watch_delta(bundle, previous, previous_name) if previous is not None else ""
    history_link = link(history_name, "Watch history") if history_name else ""
    if timeline_name:
        history_link += link(timeline_name, "Replay checks")
    title = "Watch history" if previous is not None else "Grant review queue"
    return f'''<!doctype html><html lang="en" class="queue"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="icon" href="data:,"><title>{title} · Grant Manifest Watch</title><style>{css}</style>
<header><div class="brand"><i aria-hidden="true"></i> Grant Manifest Watch</div><span class="network">Solana mainnet</span></header>
<main><section class="head"><div><h1>{title}</h1><p class="stamp">{h(at)} &nbsp; / &nbsp; {slot_label}</p></div>
<div class="actions">{history_link}<a class="download" download href="{h(evidence_name)}">Evidence JSON ↓</a></div></section>
{fixture}<section class="metrics" aria-label="Policy decisions">{metrics}</section>{delta}{errors}
<div class="subhead"><h2>Proposed grants</h2><div class="filters" aria-label="Filter grants">
<button aria-pressed="true" data-filter="all">All</button><button aria-pressed="false" data-filter="attention">Needs attention</button>
</div></div><section class="rows">{''.join(cards)}</section><p id="empty" hidden>Every row is within policy.</p>
{story}{panel}
<footer>Market data by {link("https://www.coingecko.com/en/api","CoinGecko")}. Epoch {h(epoch or '—')}.
Each decision applies to this observation. Recipient account state, rent, and transaction fees are outside this check.
<code>SHA-256 {h(bundle['sha256'])}</code></footer></main>
<script>document.querySelectorAll('[data-filter]').forEach(b=>b.onclick=()=>{{let visible=0;
for(const row of document.querySelectorAll('[data-status]')){{row.hidden=b.dataset.filter==='attention' && row.dataset.status==='PASS'; if(!row.hidden)visible++;}}
for(const other of document.querySelectorAll('[data-filter]'))other.setAttribute('aria-pressed',String(b===other));
document.getElementById('empty').hidden=visible!==0;}});</script></html>'''


if __name__ == "__main__":
    import argparse
    from strict_json import read_json
    import os
    from urllib.parse import quote
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("bundle", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--example", action="store_true")
    p.add_argument("--previous", type=Path, help="earlier bundle from the same watch run")
    p.add_argument("--history-page", type=Path, help="link to a separately rendered watch history")
    p.add_argument("--boundary-page", type=Path, help="link to the unchanged $50 example")
    p.add_argument("--edits-page", type=Path, help="link to the example with changed grant terms")
    p.add_argument("--floor-page", type=Path, help="link to the example minimum-value comparison")
    p.add_argument("--timeline-page", type=Path, help="link to the replay of a watch run")
    p.add_argument("--bern-check", type=Path, help="recorded demo only, path to the BERN comparison")
    p.add_argument("--handoff-page", type=Path, help="the recorded handoff experiment")
    p.add_argument("--overlap-page", type=Path, help="the paired quote-age replay")
    args = p.parse_args()
    def relative(path):
        return quote(Path(os.path.relpath(path.resolve(), args.output.resolve().parent)).as_posix())
    previous = read_json(args.previous.read_bytes()) if args.previous else None
    atomic_text(args.output, page(read_json(args.bundle.read_bytes()), relative(args.bundle), args.example,
                                  previous, relative(args.previous) if previous else None,
                                  relative(args.history_page) if args.history_page else None,
                                  bern_check=read_json(args.bern_check.read_bytes()) if args.bern_check else None,
                                  bern_name=relative(args.bern_check) if args.bern_check else None,
                                  boundary_name=relative(args.boundary_page) if args.boundary_page else None,
                                  handoff_name=relative(args.handoff_page) if args.handoff_page else None,
                                  edits_name=relative(args.edits_page) if args.edits_page else None,
                                  floor_name=relative(args.floor_page) if args.floor_page else None,
                                  overlap_name=relative(args.overlap_page) if args.overlap_page else None,
                                  timeline_name=relative(args.timeline_page) if args.timeline_page else None))
