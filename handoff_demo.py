"""Build the static handoff experiment from the first 25 observations of one run."""
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from boundary import audit
from grantwatch import atomic_text
from handoff import assess
from policy import MAX_QUOTE_AGE
from review_page import h

HERE = Path(__file__).resolve().parent
FOLDER = HERE / "demo" / "handoff"
FINGERPRINT = "baabeeeb05b5410c01bc7eb90432f653788cdf2e63d6d0b08c1e133e739b98d0"


def elapsed(seconds):
    return f"{seconds // 3600:d}h {seconds % 3600 // 60:02d}m {seconds % 60:02d}s"


def render(folder=FOLDER):
    run = audit(folder, expected=25)
    bundles = [json.loads((folder / item["file"]).read_bytes()) for item in run]
    fingerprint = hashlib.sha256("".join(b["sha256"] for b in bundles).encode()).hexdigest()
    if fingerprint != FINGERPRINT:
        raise ValueError("different recordings from the published experiment")
    totals = Counter(row["status"] for step in run for row in step["rows"].values())
    if totals != {"PASS": 1, "HOLD": 94, "REVIEW": 5}:
        raise ValueError("decision totals changed")
    first = bundles[0]
    manifest = first["evidence"]["manifest"]
    captured = run[0]["stamp"]
    age = run[0]["rows"]["usd-floor"]["quote_age_seconds"]
    remaining = MAX_QUOTE_AGE - age
    scenarios = []
    for delay in (0, remaining, remaining + 1, 600):
        result = assess(first, manifest, captured + delay)
        grant = next(r for r in result["rows"] if r["id"] == "usd-floor")
        scenarios.append({"delay": delay, "age": grant["age_seconds"], "status": grant["status"]})
    if [s["status"] for s in scenarios] != ["PASS", "PASS", "REVIEW", "REVIEW"]:
        raise ValueError("unexpected quote lifetime")
    items = []
    for i, step in enumerate(run):
        stamp = datetime.fromtimestamp(step["stamp"], timezone.utc).strftime("%H:%M:%S")
        gap = step["stamp"] - run[i - 1]["stamp"] if i else 0
        if step["errors"]:
            label = ", ".join(f"{k} · {v}" for k, v in step["errors"].items())
        elif gap > 3600:
            label = "Gap of " + elapsed(gap)
        elif i and run[i - 1]["errors"]:
            label = "Sources available again"
        else:
            label = "Sources available"
        data = []
        for key in ("travel-grant", "usd-floor", "copied-mint", "zero-fee-award"):
            row = step["rows"][key]
            reason = row["reasons"][0].replace("_", " ").lower()
            detail = "$" + row["net_usd"] if "net_usd" in row else reason
            data.append(f'<td class="{row["status"].lower()}">{row["status"]}<small>{h(detail)}</small></td>')
        items.append(f'<tr id="round-{i+1}"><th scope="row"><a href="{step["file"]}" '
                     f'aria-label="Evidence for check {i+1}">{i+1:02d} ↗</a><small>{stamp}</small></th>'
                     + "".join(data) + f'<td>{h(label)}</td></tr>')
    template = (HERE / "handoff_template.html").read_text(encoding="utf8")
    return (template.replace("@@SCENARIOS@@", json.dumps(scenarios))
            .replace("@@BUNDLE@@", run[0]["file"])
            .replace("@@LENGTH@@", elapsed(run[-1]["stamp"] - captured))
            .replace("@@ROWS@@", "\n".join(items)))


if __name__ == "__main__":
    atomic_text(FOLDER / "index.html", render())
    print("25 consecutive checks, 100 decisions verified. Open demo/handoff/index.html.")
