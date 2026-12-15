"""Offline interruption drill using the 49 archived observations and the actual watcher."""
from contextlib import redirect_stdout
from hashlib import sha256
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import grantwatch
import handoff
import handoff_demo as published


class StopAfterSave(Exception):
    pass


def require(condition, message):
    if not condition:
        raise ValueError(message)


def views(folder):
    return {f: (folder / f).read_bytes() for f in ("queue.json", "index.html")}


def trial(work, manifest, recordings, stop=None, baseline=None):
    """A clean run captures both views after each round. Fault runs stop once per round."""
    original = grantwatch.atomic_text
    saved = []
    checkpoints = []
    work.mkdir()
    interrupted = False

    def on_write(path, contents):
        nonlocal interrupted
        original(path, contents)
        if path.name == "queue.json":
            if stop is None:
                checkpoints.append(views(path.parent))
            return
        kind = "page" if path.name == "index.html" else "bundle"
        if kind == "bundle":
            name, sample = recordings[len(saved)]
            require(path.name == name and json.loads(path.read_bytes()) == sample,
                    f"replay mismatch at {name}")
            saved.append((name, path.read_bytes()))
        if kind == stop and not interrupted and len(saved) == number and len(checkpoints) < number:
            interrupted = True
            raise StopAfterSave

    source = [b["evidence"]["snapshot"] for _, b in recordings]
    with patch("grantwatch.collect", side_effect=source) as get, \
            patch("grantwatch.time.sleep") as sleep, redirect_stdout(io.StringIO()):
        if stop is None:
            with patch("grantwatch.atomic_text", side_effect=on_write):
                grantwatch.run(manifest, work, len(source), 1800)
            require(get.call_count == len(source) == len(checkpoints) == len(saved),
                    "incomplete control")
            return checkpoints

        folder = None
        for number, sample in enumerate(source, 1):
            interrupted = False
            with patch("grantwatch.atomic_text", side_effect=on_write), \
                    patch("grantwatch.time.time", return_value=sample["captured_at"]):
                try:
                    grantwatch.run(manifest, work, number, 1800, resume=folder)
                except StopAfterSave:
                    pass
                else:
                    raise ValueError("interruption did not fire")
            (folder,) = work.glob("review-*")
            require(len(saved) == number == get.call_count, "unexpected input count")
            for filename in ("index.html", "queue.json"):
                # Check the interrupted state before replay can repair it.
                position = number if stop == "page" and filename == "index.html" else number - 1
                path = folder / filename
                if position:
                    require(path.read_bytes() == baseline[position-1][filename], "wrong interruption")
                else:
                    require(not path.exists(), "unexpected first view")
            # An older queue may still exist. Handoff must refuse it.
            with patch("handoff.time.time", return_value=sample["captured_at"]):
                try:
                    handoff.latest(folder, manifest)
                except ValueError as exc:
                    expected = ("expected a regular local queue" if number == 1
                                else "run incomplete or changed during handoff")
                    require(str(exc) == expected, f"unexpected refusal: {exc}")
                else:
                    raise ValueError("incomplete queue reached a reviewer")
            with patch("grantwatch.time.time", return_value=sample["captured_at"]):
                grantwatch.run(manifest, work, number, 1800, resume=folder)
                result = handoff.latest(folder, manifest)
            sleep.assert_not_called()
            require(get.call_count == number, "recovery consumed another sample")
            require(result["evidence"] == recordings[number-1][1]["sha256"], "wrong handoff")
            require(views(folder) == baseline[number-1], f"view mismatch at {number}")
            require(sorted(p.name for p in folder.glob("*.json")) ==
                    sorted(["queue.json"] + [key for key, _ in saved]), "unexpected observations")
            require(all((folder / name).read_bytes() == data for name, data in saved),
                    "saved evidence was overwritten")
            checkpoints.append(number)
    return checkpoints


def exercise(limit=published.EXPECTED):
    # render() verifies the fixed fingerprints, independent rule audit and timeline.
    published.render()
    records = [(p.name, json.loads(p.read_bytes()))
               for p in sorted(published.FOLDER.glob("[0-9]*.json"))]
    require(len(records) == published.EXPECTED and 1 <= limit <= len(records), "invalid run length")
    records = records[:limit]
    with TemporaryDirectory() as path:
        root = Path(path)
        manifest = root / "proposal.json"
        manifest.write_text(json.dumps(records[0][1]["evidence"]["manifest"]), encoding="utf8")
        control = trial(root / "control", manifest, records)
        for key in ("bundle", "page"):
            recovered = trial(root / key, manifest, records, key, control)
            require(recovered == list(range(1, limit+1)), "missing interruption")
    return [{"check": i, "file": name, "stops": ["bundle", "page"],
             "review": "refused until rebuilt", "extra_fetches": 0,
             "queue_sha256": sha256(view["queue.json"]).hexdigest(),
             "page_sha256": sha256(view["index.html"]).hexdigest()}
            for i, ((name, _), view) in enumerate(zip(records, control), 1)]


if __name__ == "__main__":
    result = exercise()
    grantwatch.atomic_text(published.FOLDER.parent / "recovery.json", json.dumps(result, indent=2) + "\n")
    print(f"{2*len(result)} interruptions. All incomplete queues refused. "
          "Recovered views match uninterrupted replay. No extra fetches.")
