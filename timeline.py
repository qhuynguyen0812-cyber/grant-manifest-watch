"""Replay one local watch directory and produce an offline audit trail."""
from __future__ import annotations

import argparse
import re
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from grantwatch import AWARD_TERMS, atomic_text, changes, verify_bundle
from policy import amount, inspect
from review_page import LABELS, h, link
from strict_json import read_json


def explain_edit(before, after, snapshot):
    """Compare adjacent manifests using only the later observation for both decisions."""
    if before is None:
        return ["Added to the manifest."]
    if after is None:
        return ["Removed from the manifest."]
    labels = {"asset": "CoinGecko ID", "mint": "Proposed mint", **AWARD_TERMS}
    lines = []
    for field, label in labels.items():
        left, right = before[field], after[field]
        if field in AWARD_TERMS:
            if amount(left) == amount(right):
                continue
        elif left == right:
            continue
        lines.append(f"{label} changed from {left} to {right}.")
    # A recording may not contain a quote or account for a replaced token.
    if lines and before["mint"] == after["mint"] and before["asset"] == after["asset"]:
        comparison = inspect(before, snapshot)
        lines.append(f"Previous terms with this check’s data → {comparison['status']}.")
    return lines


def replay(folder):
    """Require consecutive filenames from a single run and verify every decision."""
    paths = sorted((p for p in folder.glob("*.json") if p.name != "queue.json"),
                   key=lambda p: (len(p.name), p.name))
    if not paths:
        raise ValueError("no watch observations")
    last = None
    previous = {}
    previous_terms = {}
    observations = []
    for i, path in enumerate(paths, 1):
        if path.is_symlink() or not re.fullmatch(r"[0-9]{4,}-[0-9a-f]{16}\.json", path.name):
            raise ValueError("unexpected evidence filename")
        bundle = read_json(path.read_bytes())
        rows = verify_bundle(bundle)
        if path.name != f"{i:04d}-{bundle['sha256'][:16]}.json":
            raise ValueError("missing, misplaced or renamed observation")
        snapshot = bundle["evidence"]["snapshot"]
        stamp = snapshot["captured_at"]
        if type(stamp) is not int or (last is not None and stamp <= last):
            raise ValueError("observations must advance in time")
        last = stamp
        terms = bundle["evidence"]["manifest"]["grants"]
        previous, changed, removed = changes(previous, rows, terms)
        current_terms = {g["id"]: g for g in terms}
        edits = {key: explain_edit(previous_terms.get(key), current_terms.get(key), snapshot)
                 for key in changed + removed} if i > 1 else {}
        previous_terms = current_terms
        observations.append(dict(file=path.name, stamp=stamp, slot=snapshot["chain"].get("slot"),
                                 terms=current_terms, edits=edits,
                                 rows={r["id"]: r for r in rows}, errors=snapshot.get("errors", {}),
                                 changed=changed if i > 1 else [], removed=removed))
    return observations


def time_label(stamp):
    return datetime.fromtimestamp(stamp, timezone.utc).strftime("%d %b %Y · %H:%M:%S")


def policy_comparison(row, terms):
    """Display the exact limits used for this check, including equality and unavailable prices."""
    if "net_tokens" not in row:
        return ""
    fee = row["fee_tokens"]
    cap = terms["maximum_token_fee"]
    lines = []
    if row["fee_units"] != "0" or amount(cap):
        sign = ">" if Decimal(fee) > amount(cap) else "≤"
        lines.append(f"Fee {fee} {sign} {cap} token cap")
    if "net_usd" in row:
        net, floor = row["net_usd"], terms["minimum_net_usd"]
        sign = "<" if Decimal(net) < amount(floor) else "≥"
        lines.append(f"${net} {sign} ${floor} minimum")
    return "".join(f'<span class="comparison">{h(line)}</span>' for line in lines)


def render(records, *, example=False):
    ids = list(dict.fromkeys(key for o in records for key in o["rows"]))
    touched = {key for o in records for key in o["changed"] + o["removed"]}
    decisions = sum(len(o["rows"]) for o in records)
    issue_count = sum(bool(o["errors"]) for o in records)
    source_label = "Check with source errors" if issue_count == 1 else "Checks with source errors"
    cards = []
    for key in sorted(ids, key=lambda k: k not in touched):
        steps = []
        transitions = []
        for i, o in enumerate(records, 1):
            row = o["rows"].get(key)
            status, reason, value = "ABSENT", "Outside this manifest", ""
            if row:
                status = row["status"]
                code = row["reasons"][0]
                reason = LABELS.get(code, code.replace("_", " ").capitalize())
                if code == "CATALOG_UNAVAILABLE":
                    reason = "Mint lookup unavailable"
                if "net_tokens" in row:
                    value = f'{row["net_tokens"]} {row["asset"]} net'
            comparison = policy_comparison(row, o["terms"][key]) if row else ""
            if i > 1 and (key in o["changed"] or key in o["removed"]):
                prior = records[i-2]["rows"].get(key, {}).get("status", "ABSENT")
                transitions.append(f"Check {i} · {prior} → {status}")
            edit = "".join(f'<span class="edit">{h(line)}</span>' for line in o["edits"].get(key, []))
            steps.append(f'<li class="{status.lower()}"><a href="#check-{i}">Check {i}</a>'
                         f'<b class="pill">{status}</b><span>{h(reason)}</span><small>{h(value)}</small>{comparison}{edit}</li>')
        label = "Changed" if key in touched else "Steady" if len(records) > 1 else "First check"
        summary = f'<p class="changes">{h("  /  ".join(transitions))}</p>' if transitions else ""
        cards.append(f'<article id="grant-{h(key)}"><h3>{h(key)} <small>{label}</small></h3>'
                     f'{summary}<ol>{"".join(steps)}</ol></article>')
    evidence = []
    for i, o in enumerate(records, 1):
        slot = o["slot"]
        block = link(f"https://explorer.solana.com/block/{slot}", f"Slot {slot:,}") if type(slot) is int else "No chain record"
        issues = " · ".join(f"{k} — {v}" for k, v in o["errors"].items()) or "No source errors recorded"
        evidence.append(f'<section id="check-{i}"><h3>Check {i} · {time_label(o["stamp"])} UTC</h3>'
                        f'<p>{h(issues)}</p>{block} · {link(o["file"], "Evidence JSON")}</section>')
    intro = ('<a href="../index.html">← Review queue</a>'
             '<p>Example grants checked against public data. No payments were sent.</p>') if example else ""
    note = ""
    if any(any(o["edits"].values()) for o in records):
        note = ('<p class="note">Green notes show edits to the grant list. When the asset and mint stay '
                'the same, the extra verdict applies the previous terms to the new data. '
                'It is a comparison only and does not change the recorded decision.</p>')
    css = Path(__file__).with_name("report.css").read_text(encoding="utf-8")
    return f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="icon" href="data:,"><title>Watch replay · Grant Manifest Watch</title>
<style>{css}
main{{max-width:1060px;overflow-wrap:anywhere}}p{{line-height:1.5}}h2{{font-size:20px;margin:32px 0 12px}}
h3{{font-size:16px;margin:0}}.changes{{font-size:13px;color:#305f54;margin:12px 0}}h3 small{{float:right;color:#475f57;font-weight:400}}
.head h1{{margin-top:16px}}.metric b{{white-space:nowrap}}.metrics{{margin:20px 0}}
article,section[id]{{border:1px solid #cbd5cd;background:white;padding:18px 20px;border-radius:12px;margin:12px 0}}
ol{{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,185px),1fr));gap:12px;list-style:none;padding:0;margin:18px 0 0}}
li{{display:grid;align-content:start;justify-items:start;gap:8px;font-size:14px;line-height:1.4;border-left:3px solid #eee;padding-left:12px}}
li .comparison{{font:600 13px/1.45 system-ui;font-variant-numeric:tabular-nums;color:#213f39}}
li .edit{{color:#174740;background:#ebf6f0;font-size:13px;padding:6px 9px;border-radius:5px;line-height:1.5}}
li.review{{border-color:#d5a03c}}li.pass{{border-color:#51a383}}li.hold{{border-color:#d77c55}}
li small{{font:12px/1.45 Consolas,monospace;color:#435c57}}section[id]{{font-size:14px;scroll-margin:20px}}
article[id]{{scroll-margin:20px}}article:target,section:target{{outline:3px solid #2b7b68}}section p{{margin:7px 0}}
@media(max-width:540px){{article,section[id]{{padding:14px}}li{{grid-template-columns:1fr auto}}li span,li small{{grid-column:1/-1}}
ol{{grid-template-columns:1fr}}.metric b{{font-size:25px}}}}
</style>
<header><div class="brand"><i aria-hidden="true"></i> Grant Manifest Watch</div><span class="network">Offline replay</span></header>
<main>{intro}<div class="head"><h1>What changed between checks?</h1></div>
<p class="stamp">{time_label(records[0]["stamp"])} to {time_label(records[-1]["stamp"])} UTC</p>
<div class="metrics"><div class="metric"><b>{len(records)}</b><span>Checks</span></div>
<div class="metric"><b>{decisions}</b><span>Decisions replayed</span></div>
<div class="metric review"><b>{issue_count}</b><span>{source_label}</span></div></div>
<p>Hold blocks a proposal. Review pauses it until the evidence is sufficient. A pass applies only to that check.</p>
<h2>Grant history</h2><p class="note">Changed grants appear first. Select a check to inspect its source file.</p>{note}
{"".join(cards)}
<h2>Evidence for each check</h2>{"".join(evidence)}
<footer>Market data by {link("https://www.coingecko.com/en/api","CoinGecko")}. 
This report replays the supplied records. It checks decisions and fingerprints. It cannot authenticate sources or detect a missing final check.
Small price changes that leave the decision unchanged are visible in the evidence.</footer></main></html>"""


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--example", action="store_true", help="link to the demo queue one level up")
    args = parser.parse_args()
    target = args.folder / "timeline.html"
    atomic_text(target, render(replay(args.folder), example=args.example))
    print(target)
