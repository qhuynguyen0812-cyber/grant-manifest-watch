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


def assess(bundle, manifest, now=None, *, reserve_seconds=0, seconds_per_row=0):
    """Never promote a hold, a missing input or a failed check from an old run."""
    if type(reserve_seconds) is not int or not 0 <= reserve_seconds <= MAX_QUOTE_AGE:
        raise ValueError(f"reserve must be between 0 and {MAX_QUOTE_AGE} whole seconds")
    if type(seconds_per_row) is not int or not 0 <= seconds_per_row <= MAX_QUOTE_AGE:
        raise ValueError(f"seconds per row must be between 0 and {MAX_QUOTE_AGE}")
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
    if seconds_per_row:
        # Only the current manifest defines the review order. Terms still match by ID.
        indexed = {row["id"]: row for row in rows}
        rows = [indexed[grant["id"]] for grant in current]
    for position, row in enumerate(rows, 1):
        item = {"id": row["id"], "recorded": row["status"], "status": row["status"],
                "reason": row["reasons"][0]}
        required = reserve_seconds + position * seconds_per_row
        if seconds_per_row:
            item.update(review_position=position, projected_finish_unix=now + required)
        if row["status"] == "PASS":
            age = row["quote_age_seconds"] + now - captured
            item["age_seconds"] = age
            item["last_valid_unix"] = now + MAX_QUOTE_AGE - age
            item["seconds_remaining"] = max(0, MAX_QUOTE_AGE - age)
            item["last_start_unix"] = item["last_valid_unix"] - required
            if seconds_per_row:
                item["projected_age_seconds"] = age + required
            if age > MAX_QUOTE_AGE:
                item.update(status="REVIEW", reason="QUOTE_EXPIRED_SINCE_CAPTURE")
            elif age + reserve_seconds > MAX_QUOTE_AGE:
                item.update(status="REVIEW", reason="QUOTE_WINDOW_TOO_SHORT")
            elif age + required > MAX_QUOTE_AGE:
                item.update(status="REVIEW", reason="SERIAL_REVIEW_TOO_LATE")
        result.append(item)
    report = {"evidence": bundle["sha256"], "captured_at": captured, "checked_at": now,
              "reserve_seconds": reserve_seconds, "rows": result,
              "all_current_pass": all(r["status"] == "PASS" for r in result)}
    if seconds_per_row:
        report["seconds_per_row"] = seconds_per_row
    return report


def latest(folder, manifest_path, *, reserve_seconds=0, seconds_per_row=0):
    # Treat the queue as an index only. Recompute the verdicts from the bundle.
    queue_path = folder / "queue.json"
    if queue_path.is_symlink() or not queue_path.is_file():
        raise ValueError("expected a regular local queue")
    index = queue_path.read_bytes()
    queue = read_json(index)
    name = queue["bundle"]
    if not isinstance(name, str) or not re.fullmatch(r"[0-9]{4,}-[0-9a-f]{16}\.json", name):
        raise ValueError("expected a local observation filename")
    path = folder / name
    if path.is_symlink() or not path.is_file():
        raise ValueError("observation must be a regular local file")
    observation = path.read_bytes()
    bundle = read_json(observation)
    if (name != f"{int(name.split('-')[0]):04d}-{bundle['sha256'][:16]}.json"
            or queue["observed_at"] != bundle["evidence"]["snapshot"]["captured_at"]):
        raise ValueError("queue does not match evidence")
    manifest = manifest_path.read_bytes()
    terms = read_json(manifest)
    timing = dict(reserve_seconds=reserve_seconds, seconds_per_row=seconds_per_row)
    result = assess(bundle, terms, **timing)
    # An interrupted or simultaneous write may leave the queue one round behind.
    files = sorted((p.name for p in folder.glob("*.json") if p.name != "queue.json"),
                   key=lambda f: (len(f), f))
    if (not files or files[-1] != name or len(files) != int(name.split("-")[0])
            or any(not re.fullmatch(f"{i:04d}-[0-9a-f]{{16}}\\.json", f)
                   for i, f in enumerate(files, 1))
            or path.is_symlink() or path.read_bytes() != observation
            or queue_path.is_symlink() or queue_path.read_bytes() != index
            or manifest_path.read_bytes() != manifest):
        raise ValueError("run incomplete or changed during handoff")
    # Directory checks can cross the deadline on a slow disk.
    finished = int(time.time())
    if finished < result["checked_at"]:
        raise ValueError("clock moved backwards during handoff")
    if finished != result["checked_at"]:
        return assess(bundle, terms, finished, **timing)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path, help="one review-* directory from the watcher")
    parser.add_argument("manifest", type=Path, help="the current proposal file")
    parser.add_argument("--reserve-seconds", type=int, default=0,
                        help="require this much quote lifetime at handoff (0 to 300 seconds)")
    parser.add_argument("--seconds-per-row", type=int, default=0,
                        help="after the shared reserve, allow 0 to 300 seconds per grant in manifest order")
    args = parser.parse_args()
    try:
        result = latest(args.run, args.manifest, reserve_seconds=args.reserve_seconds,
                        seconds_per_row=args.seconds_per_row)
    except (ValueError, OSError, KeyError, IndexError, TypeError, AttributeError, ArithmeticError) as exc:
        print(json.dumps({"all_current_pass": False, "error": str(exc)}), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0 if result["all_current_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
