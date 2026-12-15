"""Replay the current queue against all earlier passes still inside the age limit."""
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from boundary import FOLDER, audit
from grantwatch import atomic_text
from handoff import assess, latest
from policy import MAX_QUOTE_AGE
from review_page import h
from strict_json import read_json
from watch_store import publish

GRANT = "usd-floor"
FINGERPRINT = "f495dc4d0cb1f665a31527c690799bbad923df392518976d88c460507d05535f"


def decision(result):
    return next(r for r in result["rows"] if r["id"] == GRANT)


def replay_pairs(folder=FOLDER):
    steps = audit(folder)
    inputs = [(s["file"], read_json((folder / s["file"]).read_bytes())) for s in steps]
    if sha256("".join(b["sha256"] for _, b in inputs).encode()).hexdigest() != FINGERPRINT:
        raise ValueError("Not the published recording")
    manifest = inputs[0][1]["evidence"]["manifest"]
    comparisons = []
    with TemporaryDirectory() as tmp:
        run = Path(tmp) / "review"
        run.mkdir()
        terms = run.parent / "manifest.json"
        terms.write_text(json.dumps(manifest), encoding="utf8")
        for j, (filename, bundle) in enumerate(inputs):
            now = steps[j]["stamp"]
            (run / filename).write_bytes((folder / filename).read_bytes())
            publish(run, inputs[j], inputs[j-1] if j else None)
            with patch("handoff.time.time", return_value=now):
                result = latest(run, terms)
            new = decision(result)
            row = steps[j]["rows"][GRANT]
            if result["evidence"] != bundle["sha256"] or new["status"] != row["status"]:
                raise ValueError("Handoff and independent check disagree")
            for i, (name, old) in enumerate(inputs[:j]):
                source = steps[i]["rows"][GRANT]
                if source["status"] != "PASS":
                    continue
                old_quote = old["evidence"]["snapshot"]["quotes"]["paypal-usd"]
                age = now - old_quote["asof"]
                cached = decision(assess(old, manifest, now))
                eligible = 0 <= age <= MAX_QUOTE_AGE
                if (cached["status"] == "PASS") != eligible or age != cached["age_seconds"]:
                    raise ValueError("Quote timestamp and revalidation disagree")
                if not eligible:
                    continue
                observations = steps[j]["errors"]
                value = row.get("net_usd")
                if value is None and observations.get("quotes") != "HTTP 429":
                    raise ValueError("Unexpected source failure")
                comparisons.append(dict(earlier=i+1, later=j+1, before=name, after=filename,
                                        checked=now, age=age, cached=cached["status"],
                                        status=new["status"], usd=value, slot=steps[j]["slot"]))
    return comparisons


def summary(rows, cap):
    if type(cap) is not int or not 0 <= cap <= MAX_QUOTE_AGE:
        raise ValueError("Invalid age limit")
    subset = [row for row in rows if row["age"] <= cap]
    return tuple(sum(row["status"] == state for row in subset) for state in ("PASS", "REVIEW", "HOLD"))


def render(rows):
    if summary(rows, 300) != (2, 2, 5) or summary(rows, 103) != (1, 0, 1):
        raise ValueError("Unexpected comparison totals")
    example = {(x["earlier"], x["later"]): x for x in rows}
    if (example[3, 4]["age"] != 103 or example[6, 7]["age"] != 103
            or Decimal(example[3, 4]["usd"]) != Decimal("49.9994")
            or Decimal(example[6, 7]["usd"]) != 50):
        raise ValueError("Examples no longer match")
    lines = []
    for r in sorted(rows, key=lambda x: (x["age"], x["earlier"])):
        at = datetime.fromtimestamp(r["checked"], timezone.utc).strftime("%H:%M:%S")
        value = "HTTP 429" if r["usd"] is None else f'${Decimal(r["usd"]):.6f}'
        lines.append(
            f'<tr data-age="{r["age"]}" data-result="{h(r["status"])}">'
            f'<th scope="row"><a href="{h(r["before"])}">#{r["earlier"]}</a> → '
            f'<a href="{h(r["after"])}">#{r["later"]}</a></th>'
            f'<td>{r["age"]} s</td><td>{at}</td><td><b>{h(r["status"])}</b></td>'
            f'<td>{value}</td></tr>')
    return Path(__file__).with_name("overlap_template.html").read_text(encoding="utf8").replace(
        "<!--evidence-->", chr(10).join(lines))


if __name__ == "__main__":
    data = replay_pairs()
    html = render(data)
    atomic_text(FOLDER / "overlap.html", html)
    print("Earlier passes compared with later checks:", len(data))
    print("PASS, REVIEW, HOLD:", summary(data, 300))
