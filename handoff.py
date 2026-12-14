"""Revalidate the latest local observation when a person picks up the queue."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
import time

from grantwatch import verify_bundle
from policy import check_manifest, MAX_QUOTE_AGE
from strict_json import read_json


def assess(bundle, manifest, now=None):
    """Never promote a hold, a missing input or a failed check from an old run."""
    rows = verify_bundle(bundle)
    current = check_manifest(manifest)
    saved = bundle["evidence"]["manifest"]["grants"]
    if {r["id"]: r for r in current} != {r["id"]: r for r in saved}:
        raise ValueError("grant list changed since capture")
    captured = bundle["evidence"]["snapshot"]["captured_at"]
    if now is None:
        now = int(time.time())
    if type(captured) is not int or type(now) is not int or not 0 <= captured <= now:
        raise ValueError("invalid observation or local clock")
    result = []
    for row in rows:
        item = {"id": row["id"], "recorded": row["status"], "status": row["status"],
                "reason": row["reasons"][0]}
        if row["status"] == "PASS":
            age = row["quote_age_seconds"] + now - captured
            item["age_seconds"] = age
            item["last_valid_unix"] = now + MAX_QUOTE_AGE - age
            if age > MAX_QUOTE_AGE:
                item.update(status="REVIEW", reason="QUOTE_EXPIRED_SINCE_CAPTURE")
        result.append(item)
    return {"evidence": bundle["sha256"], "captured_at": captured, "checked_at": now,
            "rows": result, "all_current_pass": all(r["status"] == "PASS" for r in result)}


def latest(folder, manifest_path):
    # Treat the queue as an index only. Recompute the verdicts from the bundle.
    queue_path = folder / "queue.json"
    index = queue_path.read_bytes()
    queue = read_json(index)
    name = queue["bundle"]
    if not isinstance(name, str) or not re.fullmatch(r"[0-9]{4,}-[0-9a-f]{16}\.json", name):
        raise ValueError("expected a local observation filename")
    path = folder / name
    if path.is_symlink():
        raise ValueError("observation must be a regular local file")
    bundle = read_json(path.read_bytes())
    if (name != f"{int(name.split('-')[0]):04d}-{bundle['sha256'][:16]}.json"
            or queue["observed_at"] != bundle["evidence"]["snapshot"]["captured_at"]):
        raise ValueError("queue does not match evidence")
    manifest = manifest_path.read_bytes()
    result = assess(bundle, read_json(manifest))
    # An interrupted or simultaneous write may leave the queue one round behind.
    files = sorted((p.name for p in folder.glob("*.json") if p.name != "queue.json"),
                   key=lambda f: (len(f), f))
    if (not files or files[-1] != name or len(files) != int(name.split("-")[0])
            or any(not re.fullmatch(f"{i:04d}-[0-9a-f]{{16}}\\.json", f)
                   for i, f in enumerate(files, 1))
            or queue_path.read_bytes() != index or manifest_path.read_bytes() != manifest):
        raise ValueError("run incomplete or changed during handoff")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path, help="one review-* directory from the watcher")
    parser.add_argument("manifest", type=Path, help="the current proposal file")
    args = parser.parse_args()
    try:
        result = latest(args.run, args.manifest)
    except (ValueError, OSError, KeyError, IndexError, TypeError, AttributeError, ArithmeticError) as exc:
        print(json.dumps({"all_current_pass": False, "error": str(exc)}), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0 if result["all_current_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
