#!/usr/bin/env python3
"""One-way-at-a-time handover of the single protected lease between control planes (#232).

``freeze`` appends a MOVED marker to this plane's lease ref. Its message is not a
lease state, so every engine path that reads the ref (gate, dispatch, verify,
reject, queue writes) stops. ``adopt`` runs in the other plane and continues the
revision chain with the identical replay ledger. Order is always freeze, then
adopt: at no point are two leases writable; an interruption between them leaves
none writable and ``adopt`` can simply be run again.

Both writes are non-forced ref updates by the App writer of the running plane.
No lease history is rewritten, no queue is copied and no request id is dropped.
Output carries digests and revisions only: never queue content or work URLs.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from typing import Any, Mapping

import cursor_queue
from control_plane import PRIVATE_CONTROL_REPO, PUBLIC_CONTROL_REPO, control_repo
from cursor_protected_dispatch import LEASE_REF, owner_workflow_env_ok
from github_ref_lease import (
    PREFIX, SHA, GitHubRefStore, LeaseError, Snapshot, check_state, initial_state,
)

OPERATION = "cursor-lease-handover"
MOVED_PREFIX = "AI_ENG_CURSOR_LEASE_MOVED_V1\n"
MARKER_KEYS = {"version", "from", "to", "revision", "replay_count", "replay_digest",
               "previous_commit"}
RECORD = "handover.json"


def replay_digest(hashes: list[str]) -> str:
    return hashlib.sha256(json.dumps(hashes, separators=(",", ":")).encode()).hexdigest()


def other_plane(repository: str) -> str:
    return PRIVATE_CONTROL_REPO if repository == PUBLIC_CONTROL_REPO else PUBLIC_CONTROL_REPO


def _out(outcome: str, **fields: Any) -> dict[str, Any]:
    return {"outcome": outcome, "cursor_post_attempted": False, **fields}


def _summary(state: Mapping[str, Any]) -> dict[str, Any]:
    hashes = state["consumed_request_hashes"]
    return {"revision": state["revision"], "replay_count": len(hashes),
            "replay_digest": replay_digest(hashes)}


def _tip(store: Any) -> str | None:
    """Commit of the lease ref, or None only for a definite 404."""
    try:
        ref = store._call("GET", "/git/ref/heads/" + store.ref)
    except LeaseError as exc:
        if str(exc).startswith("GitHub HTTP 404 on GET"):
            return None
        raise
    sha = (ref.get("object") or {}).get("sha")
    if not isinstance(sha, str) or not SHA.fullmatch(sha):
        raise LeaseError("invalid ref commit")
    return sha


def _commit(store: Any, sha: str) -> tuple[str, str, list[str]]:
    c = store._call("GET", "/git/commits/" + sha)
    msg, tree = c.get("message"), (c.get("tree") or {}).get("sha")
    parents = [p.get("sha") for p in c.get("parents") or []]
    if not isinstance(msg, str) or not SHA.fullmatch(str(tree)):
        raise LeaseError("lease commit unreadable")
    return msg, tree, parents


def read_marker(store: Any, sha: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """(marker, final lease state) of a frozen ref, cross-checked against its parent."""
    msg, _tree, parents = _commit(store, sha)
    if not msg.startswith(MOVED_PREFIX):
        raise LeaseError("ref is not frozen")
    try:
        marker = json.loads(msg[len(MOVED_PREFIX):])
        if not isinstance(marker, dict) or set(marker) != MARKER_KEYS or marker["version"] != 1:
            raise ValueError
        if parents != [marker["previous_commit"]]:
            raise ValueError
        before, _t, _p = _commit(store, parents[0])
        if not before.startswith(PREFIX):
            raise ValueError
        state = json.loads(before[len(PREFIX):])
        check_state(state)
    except (ValueError, TypeError, KeyError):
        raise LeaseError("handover marker invalid") from None
    expected = _summary(state)
    if state["phase"] != "IDLE" or any(marker[k] != v for k, v in expected.items()):
        raise LeaseError("handover marker does not match the frozen state")
    return marker, state


def freeze(store: Any, *, here: str, expected_sha: str) -> dict[str, Any]:
    """Make this plane's lease permanently unwritable by the engine."""
    snap = store.read()
    if snap.sha != expected_sha:
        return _out("STOP", reason="lease_moved_since_review")
    if snap.state["phase"] != "IDLE":
        return _out("STOP", reason="lease_not_idle")
    doc = cursor_queue.load(store, snap)
    if doc is not None:
        states = [p["state"] for p in doc["progress"].values()]
        if "RUNNING" in states:
            return _out("STOP", reason="queue_task_running")
        if doc["control"]["state"] != "STOPPED" and any(s != "DONE" for s in states):
            return _out("STOP", reason="queue_not_complete_or_stopped")
    marker = {"version": 1, "from": here, "to": other_plane(here),
              "previous_commit": snap.sha, **_summary(snap.state)}
    commit = store._call("POST", "/git/commits", {
        "message": MOVED_PREFIX + json.dumps(marker, sort_keys=True, separators=(",", ":")),
        "tree": snap.tree, "parents": [snap.sha]})
    sha = commit.get("sha")
    if not isinstance(sha, str) or not SHA.fullmatch(sha):
        raise LeaseError("commit create outcome unknown; stop")
    store._call("PATCH", "/git/refs/heads/" + store.ref, {"sha": sha, "force": False})
    return _out("FROZEN", marker_commit=sha, destination=marker["to"], **_summary(snap.state))


def adopt(source: Any, destination: Any, *, here: str,
          expected_marker_sha: str) -> dict[str, Any]:
    """Continue the other plane's frozen lease here, ledger carried over verbatim."""
    if _tip(source) != expected_marker_sha:
        return _out("STOP", reason="source_marker_moved_or_missing")
    marker, last = read_marker(source, expected_marker_sha)
    if marker["to"] != here or marker["from"] != other_plane(here):
        return _out("STOP", reason="marker_names_another_destination")
    state = {**initial_state(), "revision": marker["revision"] + 1,
             "consumed_request_hashes": list(last["consumed_request_hashes"])}
    check_state(state)
    tip = _tip(destination)
    parents, base_tree = [], None
    if tip is not None:
        msg, tree, _p = _commit(destination, tip)
        if msg == PREFIX + json.dumps(state, sort_keys=True, separators=(",", ":")):
            return _out("ALREADY_ADOPTED", lease_commit=tip, **_summary(state))
        # Only a lease this plane froze earlier (a return handover) may be continued.
        _old_marker, old = read_marker(destination, tip)
        prior = old["consumed_request_hashes"]
        incoming = state["consumed_request_hashes"]
        if incoming[:len(prior)] != prior or marker["revision"] <= old["revision"]:
            return _out("STOP", reason="replay_ledger_would_roll_back")
        if here == PUBLIC_CONTROL_REPO and incoming != prior:
            # Request hashes are derived from repository and issue number and are
            # guessable: ids admitted privately must not be published.
            return _out("STOP", reason="private_request_ids_must_not_become_public")
        parents, base_tree = [tip], tree
    record = {"adopted_from": marker["from"], "marker_commit": expected_marker_sha,
              **_summary(state)}
    body: dict[str, Any] = {"tree": [{"path": RECORD, "mode": "100644", "type": "blob",
                                      "content": json.dumps(record, sort_keys=True)}]}
    if base_tree is not None:
        # The queue of the previous period on this plane must not be revived.
        body["tree"].append({"path": cursor_queue.QUEUE_FILE, "mode": "100644",
                             "type": "blob", "sha": None})
        body["base_tree"] = base_tree
        if destination.read_file(base_tree, cursor_queue.QUEUE_FILE) is None:
            body["tree"].pop()
    tree_sha = destination._call("POST", "/git/trees", body).get("sha")
    if not isinstance(tree_sha, str) or not SHA.fullmatch(tree_sha):
        raise LeaseError("tree create outcome unknown; stop")
    commit = destination._call("POST", "/git/commits", {
        "message": PREFIX + json.dumps(state, sort_keys=True, separators=(",", ":")),
        "tree": tree_sha, "parents": parents})
    sha = commit.get("sha")
    if not isinstance(sha, str) or not SHA.fullmatch(sha):
        raise LeaseError("commit create outcome unknown; stop")
    if tip is None:
        destination._call("POST", "/git/refs", {"ref": "refs/heads/" + destination.ref,
                                                "sha": sha})
    else:
        destination._call("PATCH", "/git/refs/heads/" + destination.ref,
                          {"sha": sha, "force": False})
    seen: Snapshot = destination.read()
    if seen.sha != sha or seen.state != state:
        raise LeaseError("adopted lease did not read back")
    return _out("ADOPTED", lease_commit=sha, **_summary(state))


def status(store: Any) -> dict[str, Any]:
    """Read-only: is this ref a writable lease, frozen, or absent?"""
    tip = _tip(store)
    if tip is None:
        return _out("ABSENT")
    msg, _tree, _parents = _commit(store, tip)
    if msg.startswith(MOVED_PREFIX):
        marker, last = read_marker(store, tip)
        return _out("FROZEN", marker_commit=tip, destination=marker["to"], **_summary(last))
    snap = store.read()
    return _out("WRITABLE", lease_commit=tip, phase=snap.state["phase"], **_summary(snap.state))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("status")
    sub.add_parser("freeze").add_argument("--expected-lease-sha", required=True)
    sub.add_parser("adopt").add_argument("--expected-marker-sha", required=True)
    args = parser.parse_args(argv)
    here = control_repo()
    try:
        if args.action == "status":
            result = status(GitHubRefStore(here, os.environ.get("GH_TOKEN", ""), LEASE_REF))
        elif not owner_workflow_env_ok(operation=OPERATION):
            result = _out("STOP", reason="handover_workflow_context_missing_or_untrusted")
        else:
            writer = GitHubRefStore(here, os.environ.get("AI_ENG_LEASE_WRITER_TOKEN", ""),
                                    LEASE_REF)
            if args.action == "freeze":
                result = freeze(writer, here=here, expected_sha=args.expected_lease_sha)
            else:
                token = (os.environ.get("AI_ENG_HANDOVER_SOURCE_TOKEN")
                         or os.environ.get("GH_TOKEN", ""))
                source = GitHubRefStore(other_plane(here), token, LEASE_REF)
                result = adopt(source, writer, here=here,
                               expected_marker_sha=args.expected_marker_sha)
    except LeaseError as exc:  # our own literals; ambiguous writes are never retried
        result = _out("STOP", reason="lease_error", detail=str(exc))
    print(json.dumps(result, sort_keys=True))
    return 3 if result["outcome"] == "STOP" else 0


if __name__ == "__main__":
    sys.exit(main())
