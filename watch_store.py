"""Keep one writer per local watch and verify a stopped run before continuing it."""
from contextlib import contextmanager
import json
import os
from pathlib import Path

from strict_json import read_json


@contextmanager
def writer(folder: Path):
    """The OS releases this lock even if a process dies mid-check."""
    if not folder.is_dir() or folder.is_symlink() or not folder.name.startswith("review-"):
        raise ValueError("use the review-* folder printed by the watcher")
    path = folder / ".watch.lock"
    if path.is_symlink():
        raise ValueError("expected a local lock file")
    with path.open("a+b") as handle:
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError("could not lock the run, check for an active watcher") from exc
        yield


def restore(folder):
    """Return the last two verified observations, including an unindexed final write."""
    from timeline import replay
    from grantwatch import verify_bundle

    history = replay(folder)
    queue = folder / "queue.json"
    if queue.is_symlink() or (folder / "index.html").is_symlink():
        raise ValueError("expected local output files")
    if queue.exists():
        index = read_json(queue.read_bytes())
        # Bundles are saved first. A crash can leave the index ONE record behind.
        if not any(index.get("bundle") == row["file"] and index.get("observed_at") == row["stamp"]
                   for row in history[-2:]):
            raise ValueError("queue does not point to the latest or preceding observation")
    elif len(history) != 1:
        raise ValueError("missing queue for a multi-round run")
    pair = []
    for row in history[-2:]:
        path = folder / row["file"]
        bundle = read_json(path.read_bytes())
        verify_bundle(bundle)
        if not path.name.endswith("-" + bundle["sha256"][:16] + ".json"):
            raise ValueError("observation changed during recovery")
        pair.append((path.name, bundle))
    return len(history), pair


def publish(folder, current, prior=None):
    """Derive both views from evidence. Never rely on cached queue decisions."""
    from grantwatch import atomic_text, changes, verify_bundle
    from review_page import page

    name, bundle = current
    rows = verify_bundle(bundle)
    snapshot = bundle["evidence"]["snapshot"]
    old_name, old = prior or (None, None)
    previous = {}
    if old is not None:
        previous, _, _ = changes({}, verify_bundle(old), old["evidence"]["manifest"]["grants"])
    _, changed, removed = changes(previous, rows, bundle["evidence"]["manifest"]["grants"])
    queue = {"bundle": name, "observed_at": snapshot["captured_at"],
             "finalized_slot": snapshot["chain"].get("slot"), "changed": changed, "removed": removed,
             "hold": [r["id"] for r in rows if r["status"] == "HOLD"],
             "review": [r["id"] for r in rows if r["status"] == "REVIEW"],
             "within_policy": [r["id"] for r in rows if r["status"] == "PASS"]}
    if old is not None:
        queue["seconds_since_previous"] = snapshot["captured_at"] - old["evidence"]["snapshot"]["captured_at"]
    review = page(bundle, name, previous=old, previous_name=old_name)
    atomic_text(folder / "index.html", review)
    atomic_text(folder / "queue.json", json.dumps(queue, indent=2) + "\n")
    return changed, removed
