"""Build the recorded handoff experiment and a short path through its evidence."""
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
from strict_json import read_json

HERE = Path(__file__).resolve().parent
FOLDER = HERE / "demo" / "handoff"
EXPECTED = 49
FINGERPRINT = "a207b6dc8bd73f37b9357803b182a67422241f888c23412b8af46f4256df603c"
ORDER = ("travel-grant", "usd-floor", "copied-mint", "zero-fee-award")
# The collector waits 30 minutes, then requests data. Allow one minute for collection.
LONG_INTERVAL = 31 * 60


def elapsed(seconds):
    hours, rest = divmod(seconds, 3600)
    return (f"{hours}h " if hours else "") + f"{rest // 60:02d}m {rest % 60:02d}s"


def utc(stamp):
    return datetime.fromtimestamp(stamp, timezone.utc)


def event(step, previous):
    """Keep simultaneous events distinct, including a slow check with a source failure."""
    notes = []
    if previous is None:
        notes.append("First check")
    else:
        gap = step["stamp"] - previous["stamp"]
        if gap > LONG_INTERVAL:
            notes.append("Gap of " + elapsed(gap))
        if previous["errors"] and not step["errors"]:
            notes.append("Sources available again")
        if step["changed"] and not step["errors"] and not previous["errors"]:
            notes.append("Decision or reason changed")
    notes.extend(f"{key} · {value}" for key, value in step["errors"].items())
    return notes


def explain(row, previous):
    """Report exact USD, reason, and any switch in verdict since the preceding check."""
    reason = row["reasons"][0].replace("_", " ").lower()
    detail = "$" + row["net_usd"] if "net_usd" in row else reason
    status = row["status"]
    before = ""
    if previous and previous["status"] != status:
        before = f'<small class="before">was {h(previous["status"])}</small>'
    return f'<td class="{status.lower()}">{status}<small>{h(detail)}</small>{before}</td>'


def table(run):
    rows = []
    for i, step in enumerate(run, 1):
        previous = run[i-2] if i > 1 else None
        notes = event(step, previous)
        if i == len(run):
            notes.append("Last recorded check")
        stamp = utc(step["stamp"])
        date = stamp.strftime("%d %b")
        clock = stamp.strftime("%H:%M:%S")
        label = "<br>".join(h(note) for note in notes) or "No change in decision"
        cells = "".join(explain(step["rows"][key], previous["rows"][key] if previous else None)
                        for key in ORDER)
        flag = ' data-event' if notes else ""
        rows.append(f'<tr id="round-{i}"{flag}><th scope="row"><a href="{step["file"]}" '
                    f'aria-label="Evidence for check {i}">{i:02d} ↗</a>'
                    f'<small>{date} · {clock}</small></th>{cells}<td>{label}</td></tr>')
    return "\n".join(rows)


def gaps(run):
    links = []
    for i, (before, after) in enumerate(zip(run, run[1:]), 2):
        gap = after["stamp"] - before["stamp"]
        if gap > LONG_INTERVAL:
            links.append(f'<a href="#round-{i}">Check {i} · {elapsed(gap)}</a>')
    return " &nbsp; ".join(links) or "None"


def serial_example(bundle):
    """Change only the review schedule. Leave all recorded terms and prices intact."""
    data = bundle["evidence"]
    grants = data["manifest"]["grants"]
    if [r["id"] for r in grants] != ["travel-grant", "copied-mint", "usd-floor", "zero-fee-award"]:
        raise ValueError("recorded review order changed")
    upfront = [grants[2], grants[0], grants[1], grants[3]]
    examples = []
    for seconds in (60, 98, 99, 120):
        for order in (grants, upfront):
            check = assess(bundle, {"grants": order}, data["snapshot"]["captured_at"],
                           seconds_per_row=seconds)
            item = next(r for r in check["rows"] if r["id"] == "usd-floor")
            if sum(r["status"] == "HOLD" for r in check["rows"]) != 3:
                raise ValueError("a held grant changed")
            examples.append(dict(seconds=seconds, position=item["review_position"],
                                 age=item["projected_age_seconds"], status=item["status"],
                                 order=[r["id"] for r in check["rows"]]))
    if [r["status"] for r in examples] != ["PASS"] * 4 + ["REVIEW", "PASS"] * 2:
        raise ValueError("review boundary changed")
    return examples


def render(folder=FOLDER):
    run = audit(folder, expected=EXPECTED)
    bundles = [read_json((folder / item["file"]).read_bytes()) for item in run]
    fingerprint = hashlib.sha256("".join(b["sha256"] for b in bundles).encode()).hexdigest()
    if fingerprint != FINGERPRINT:
        raise ValueError("different recordings from the published experiment")
    totals = Counter(row["status"] for step in run for row in step["rows"].values())
    if totals != {"HOLD": 185, "PASS": 1, "REVIEW": 10}:
        raise ValueError("decision totals changed")
    first = bundles[0]
    manifest = first["evidence"]["manifest"]
    captured = run[0]["stamp"]
    age = run[0]["rows"]["usd-floor"]["quote_age_seconds"]
    remaining = MAX_QUOTE_AGE - age
    scenarios = []
    for delay in (0, remaining - 60, remaining - 59, remaining, remaining + 1, 600):
        result = assess(first, manifest, captured + delay)
        grant = next(r for r in result["rows"] if r["id"] == "usd-floor")
        buffered = assess(first, manifest, captured + delay, reserve_seconds=60)
        guarded = next(r for r in buffered["rows"] if r["id"] == "usd-floor")
        scenarios.append({"delay": delay, "age": grant["age_seconds"], "status": grant["status"],
                          "reserved": guarded["status"]})
    if ([s["status"] for s in scenarios] != ["PASS"] * 4 + ["REVIEW"] * 2
            or [s["reserved"] for s in scenarios] != ["PASS"] * 2 + ["REVIEW"] * 4):
        raise ValueError("unexpected quote lifetime")
    template = (HERE / "handoff_template.html").read_text(encoding="utf8")
    period = utc(captured).strftime("%d %b %Y %H:%M:%S") + " to " + utc(run[-1]["stamp"]).strftime("%d %b %Y %H:%M:%S")
    return (template.replace("@@SCENARIOS@@", json.dumps(scenarios))
            .replace("@@BUNDLE@@", run[0]["file"])
            .replace("@@SERIAL@@", json.dumps(serial_example(first)))
            .replace("@@LENGTH@@", elapsed(run[-1]["stamp"] - captured))
            .replace("@@PERIOD@@", period)
            .replace("@@COUNT@@", str(len(run)))
            .replace("@@TOTAL@@", str(sum(totals.values())))
            .replace("@@HOLD@@", str(totals["HOLD"]))
            .replace("@@REVIEW@@", str(totals["REVIEW"]))
            .replace("@@PASS@@", str(totals["PASS"]))
            .replace("@@GAPS@@", gaps(run))
            .replace("@@ROWS@@", table(run)))


if __name__ == "__main__":
    atomic_text(FOLDER / "index.html", render())
    print(f"{EXPECTED} checks, {EXPECTED * len(ORDER)} decisions verified. Open demo/handoff/index.html.")
