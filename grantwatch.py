"""Run a read-only grant preflight or replay the evidence behind an earlier check."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
from datetime import datetime, timezone

from policy import amount, check_manifest, inspect
from sources import collect


def digest(obj):
    data = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(data.encode()).hexdigest()


def evaluate(manifest, observed):
    return [inspect(row, observed) for row in check_manifest(manifest)]


def verify_bundle(bundle):
    if bundle.get("schema") != 1 or bundle["sha256"] != digest(bundle["evidence"]):
        raise ValueError("bundle fingerprint mismatch")
    data = bundle["evidence"]
    rows = evaluate(data["manifest"], data["snapshot"])
    if rows != bundle["decisions"]:
        raise ValueError("stored decisions differ from replay")
    return rows


def atomic_text(target, contents):
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="\n", dir=target.parent,
                                         prefix=".grantwatch-", delete=False) as stream:
            temp = Path(stream.name)
            stream.write(contents)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, target)
    finally:
        if temp:
            temp.unlink(missing_ok=True)


def report(bundle):
    snapshot = bundle["evidence"]["snapshot"]
    at = datetime.fromtimestamp(snapshot["captured_at"], timezone.utc).isoformat(timespec="seconds")
    lines = [f"Grant Manifest Watch | {at}",
             f"Finalized Solana slot {snapshot['chain'].get('slot', 'unavailable')} | "
             f"Evidence {bundle['sha256'][:16]}", ""]
    for r in bundle["decisions"]:
        lines.append(f"{r['status']:6} {r['id']:24} {', '.join(r['reasons'])}")
        if "net_tokens" in r:
            lines.append(f"       {r['net_tokens']} {r['asset']} after token fees (fee {r['fee_tokens']})"
                         + (f" | indicative USD {r['net_usd']}" if "net_usd" in r else ""))
        if "MINT_MISMATCH" in r["reasons"]:
            lines.append(f"       Expected {r['expected_mint']}\n       Supplied {r['mint']}")
        for note in r.get("notes", []):
            lines.append(f"       {note}")
    for source, error in snapshot.get("errors", {}).items():
        lines.append(f"Source {source}: {error}")
    lines += ["", "Market data: CoinGecko (https://www.coingecko.com/en/api).",
              "Policy check only. No transaction or recipient account was inspected or signed."]
    return "\n".join(lines)


AWARD_TERMS = {
    "tokens": "Proposed quantity (tokens)",
    "minimum_net_usd": "Minimum net value (USD)",
    "maximum_token_fee": "Maximum fee (tokens)",
}


def changes(previous, current, grants=()):
    terms = {g["id"]: tuple(amount(g[name]) for name in AWARD_TERMS) for g in grants}

    def key(row):
        return (row["status"], tuple(row["reasons"]), row["asset"], row["mint"], row.get("expected_mint"), row.get("fee_units"),
                row.get("net_tokens"), row.get("next_fee"), tuple(row.get("notes", [])), terms.get(row["id"]))
    updated = {r["id"]: key(r) for r in current}
    changed = [i for i in updated if i not in previous or previous[i] != updated[i]]
    removed = sorted(previous.keys() - updated.keys())
    return updated, changed, removed


def change_summary(changed, removed):
    parts = []
    if changed:
        parts.append("New or changed: " + ", ".join(changed))
    if removed:
        parts.append("Removed: " + ", ".join(removed))
    return ". ".join(parts) + "." if parts else "No grant changes."


def run(manifest_path, output, rounds, interval):
    from review_page import page

    previous = {}
    prior_bundle = prior_name = None
    output.mkdir(parents=True, exist_ok=True)
    # Each watcher owns a directory; a second process cannot overwrite its latest decision.
    run_dir = Path(tempfile.mkdtemp(prefix="review-", dir=output))
    for i in range(rounds):
        manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        grants = check_manifest(manifest)
        snapshot = collect(grants)
        evidence = {"manifest": manifest, "snapshot": snapshot}
        rows = evaluate(manifest, snapshot)
        bundle = {"schema": 1, "sha256": digest(evidence), "evidence": evidence, "decisions": rows}
        verify_bundle(bundle)
        previous, changed, removed = changes(previous, rows, grants)
        target = run_dir / f"{i+1:04d}-{bundle['sha256'][:16]}.json"
        atomic_text(target, json.dumps(bundle, indent=2, default=str) + "\n")
        # Each page links to immutable evidence, even while the next round is running.
        comparable = prior_bundle and prior_bundle["evidence"]["snapshot"]["captured_at"] < snapshot["captured_at"]
        review = page(bundle, target.name, previous=prior_bundle if comparable else None, previous_name=prior_name)
        review_path = run_dir / "index.html"
        atomic_text(review_path, review)
        prior_bundle, prior_name = bundle, target.name
        queue = {"bundle": target.name, "observed_at": snapshot["captured_at"],
                 "finalized_slot": snapshot["chain"].get("slot"), "changed": changed, "removed": removed,
                 "hold": [r["id"] for r in rows if r["status"] == "HOLD"],
                 "review": [r["id"] for r in rows if r["status"] == "REVIEW"],
                 "within_policy": [r["id"] for r in rows if r["status"] == "PASS"]}
        atomic_text(run_dir / "queue.json", json.dumps(queue, indent=2) + "\n")
        print(report(bundle), flush=True)
        print(f"Saved {target}. {change_summary(changed, removed)}", flush=True)
        print(f"Open {review_path.resolve()} to review this round.", flush=True)
        if i+1 < rounds:
            time.sleep(interval)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "watch"):
        p = sub.add_parser(name)
        p.add_argument("manifest", type=Path)
        p.add_argument("--out", type=Path, default=Path("runs"))
        if name == "watch":
            p.add_argument("--rounds", type=int, default=3)
            p.add_argument("--interval", type=int, default=90, help="seconds, at least 60")
    p = sub.add_parser("replay")
    p.add_argument("bundle", type=Path)
    args = parser.parse_args()
    if args.command == "replay":
        bundle = json.loads(args.bundle.read_text(encoding="utf-8-sig"))
        verify_bundle(bundle)
        print(report(bundle))
        return
    rounds, interval = getattr(args, "rounds", 1), getattr(args, "interval", 90)
    if rounds < 1 or interval < 60:
        parser.error("rounds must be positive, interval must be at least 60 seconds")
    run(args.manifest, args.out, rounds, interval)


if __name__ == "__main__":
    main()
