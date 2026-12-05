"""Offline end-to-end acceptance of the bounded-batch engine.

Drives the real ``cursor_delivery_cycle.main(["tick"])`` through the real
GitHubRefStore, queue, gates, bundle, managed launch, observer, binding,
acceptance and merge code. Only the HTTP edges are faked: the Git Data API of the
lease ref, the target repository, and Cursor (no network, never a paid POST).
Runner death is modelled as KeyboardInterrupt, which the engine does not catch.
"""
from __future__ import annotations

import base64
import contextlib
import hashlib
import inspect
import io
import json
import os
import tempfile
import unittest
from unittest.mock import patch

import cursor_batch_tick as bt
import cursor_delivery_cycle as cycle
import cursor_protected_dispatch as protected
import cursor_queue as q
import cursor_queue_ops as ops
import cursor_run_report
import managed_cursor_launch
from cursor_readonly import CursorReadError
from cursor_tasks import DEFAULT_MODEL, deactivate
from github_ref_lease import (
    MAX_PRE_POST_CANCELLATIONS, PREFIX, Controller, GitHubRefStore, RefConflict,
    agent_id_for, fingerprint, initial_state,
)
from sequential_handoff import request_id_for_issue

REPO = "DaniilSydorenko/haversine-geolocation"
BOT = "ai-eng-merge[bot]"
ISSUES = (237, 238, 239)
PATHS = {237: "spec/v2-distance.spec.ts", 238: "spec/v2-nearest.spec.ts",
         239: "spec/v2-units.spec.ts"}
CHECKS = ("Gitleaks", "Test and build")
# Replay of a proven pre-POST cancellation also has to pass the earlier gate (PR #264).
EARLY_GATE_RECOVERS = "proves_cancelled_reservation" in inspect.getsource(protected)
ENV = {"GITHUB_REPOSITORY": "DaniilSydorenko/.github", "GITHUB_REF": "refs/heads/main",
       "GITHUB_WORKFLOW_REF": f"DaniilSydorenko/.github/{bt.TICK_WORKFLOW}@refs/heads/main",
       "GITHUB_EVENT_NAME": "schedule", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_RUN_ID": "77",
       "AI_ENG_APPROVED_OPERATION": bt.BATCH_OPERATION, "AI_ENG_TARGET_MERGE_ACTOR": BOT,
       **{var: "true" for var in protected.OWNER_ATTESTATIONS.values()}}


def sha(*parts) -> str:
    return hashlib.sha1(repr(parts).encode()).hexdigest()


class GitData:
    """Git Data API of the lease ref: content-addressed trees, fast-forward only."""

    def __init__(self):
        self.trees = {sha("empty"): {}}
        self.blobs = {}
        self.commits = {}
        self.head = self._commit(PREFIX + json.dumps(initial_state()), sha("empty"), [])

    def _commit(self, message, tree, parents):
        ident = sha(message, tree, parents, len(self.commits))
        self.commits[ident] = {"message": message, "tree": {"sha": tree},
                               "parents": [{"sha": p} for p in parents]}
        return ident

    def call(self, method, path, body=None):
        if method == "GET" and path.startswith("/git/ref/heads/"):
            return {"object": {"sha": self.head}}
        if method == "GET" and path.startswith("/git/commits/"):
            return self.commits[path.rsplit("/", 1)[1]]
        if method == "GET" and path.startswith("/git/trees/"):
            files = self.trees[path.rsplit("/", 1)[1]]
            return {"tree": [{"path": n, "type": "blob", "sha": b} for n, b in files.items()]}
        if method == "GET" and path.startswith("/git/blobs/"):
            return {"encoding": "base64",
                    "content": base64.b64encode(self.blobs[path.rsplit("/", 1)[1]]).decode()}
        if method == "POST" and path == "/git/trees":
            files = dict(self.trees[body["base_tree"]])
            for entry in body["tree"]:
                blob = sha(entry["content"])
                self.blobs[blob] = entry["content"].encode()
                files[entry["path"]] = blob
            ident = sha(sorted(files.items()))
            self.trees[ident] = files
            return {"sha": ident}
        if method == "POST" and path == "/git/commits":
            return {"sha": self._commit(body["message"], body["tree"], body["parents"])}
        if method == "PATCH":
            if self.commits[body["sha"]]["parents"] != [{"sha": self.head}] or body["force"]:
                raise RefConflict("non-fast-forward")
            self.head = body["sha"]
            return {}
        raise AssertionError((method, path))


class Target:
    """The target repository as GitHub reports it."""

    def __init__(self):
        self.main = sha("main", 0)
        self.prs = {}
        self.fail = None  # substring of a path that is temporarily unreadable

    def open_pr(self, issue):
        number = 240 + len(self.prs) + 1
        self.prs[number] = {
            "number": number, "state": "open", "merged": False, "draft": False,
            "merged_by": None, "merge_commit_sha": None,
            "head": {"sha": sha("head", issue), "ref": f"cursor/issue-{issue}",
                     "repo": {"full_name": REPO}},
            "base": {"ref": "master", "sha": self.main, "repo": {"full_name": REPO}},
            "issue": issue}
        return number

    def get_json(self, path, params=None):
        if self.fail and self.fail in path:
            raise OSError("temporary")
        root = f"/repos/{REPO}"
        tail = path[len(root):]
        if tail == "":
            return {"default_branch": "master", "private": False}
        if tail == "/rules/branches/master":
            return [{"type": "required_status_checks", "parameters": {
                "required_status_checks": [{"context": c} for c in CHECKS]}}]
        if tail == "/git/ref/heads/master":
            return {"object": {"sha": self.main}}
        if tail == "/commits":
            return [{"sha": self.main}]
        if tail == "/pulls":
            return [p for p in self.prs.values() if p["state"] == "open"]
        if tail.startswith("/compare/"):
            return {"status": "ahead", "behind_by": 0}
        if tail.endswith("/check-runs"):
            return {"check_runs": [{"name": c, "status": "completed", "conclusion": "success"}
                                   for c in CHECKS]}
        parts = tail.strip("/").split("/")
        if parts[0] == "issues":
            if parts[-1] == "events":
                return []
            return {"number": int(parts[1]), "state": "open", "body": ""}  # F: stays open
        if parts[0] == "pulls":
            pr = self.prs[int(parts[1])]
            if len(parts) == 2:
                return dict(pr)
            if parts[2] == "files":
                return [{"filename": PATHS[pr["issue"]]}]
            return []
        raise AssertionError(path)

    def put_json(self, path, body):
        pr = self.prs[int(path.split("/")[-2])]
        if body["sha"] != pr["head"]["sha"]:
            return {"merged": False, "message": "http_409"}
        self.main = sha("merge", pr["number"])
        pr.update(state="closed", merged=True, merged_by={"login": BOT},
                  merge_commit_sha=self.main)
        return {"merged": True, "sha": self.main}


class Cursor:
    def __init__(self, target):
        self.target, self.agents, self.posts = target, {}, []
        self.list_calls, self.failing_scans = 0, set()
        self.die = None  # "before_post" | "after_post"

    def create(self, payload):
        if self.die == "before_post":
            self.die = None
            raise KeyboardInterrupt
        agent = payload["agentId"]
        issue = next(n for n in ISSUES if agent_id_for(request_id_for_issue(REPO, n)) == agent)
        assert agent not in self.agents, "duplicate paid launch"
        self.posts.append(issue)
        number = self.target.open_pr(issue)
        run = "run-" + agent[3:]
        self.agents[agent] = {"id": agent, "status": "IDLE", "latestRunId": run, "issue": issue,
                              "pr": number, "start": payload["repos"][0]["startingRef"]}
        if self.die == "after_post":
            self.die = None
            raise KeyboardInterrupt
        return {"agent_id": agent, "run_id": run}

    def get_json(self, path, params=None):
        if path == "/v1/me":
            return {"apiKeyName": "ci", "createdAt": "2026-01-01T00:00:00Z"}
        if path == "/v1/models":
            return {"items": [{"id": DEFAULT_MODEL}]}
        if path == "/v1/agents":
            self.list_calls += 1
            if self.list_calls in self.failing_scans:
                raise CursorReadError("Cursor HTTP 429 (body withheld)", status=429)
            return {"items": list(self.agents.values())}
        parts = path.split("/")
        agent = self.agents.get(parts[3])
        if agent is None:
            raise CursorReadError("Cursor HTTP 404 (body withheld)", status=404)
        if len(parts) == 4:
            return {**agent, "repos": [{"url": "https://github.com/" + REPO,
                                        "startingRef": agent["start"]}]}
        return {"id": agent["latestRunId"], "agentId": agent["id"], "status": "FINISHED",
                "git": {"branches": [{"repoUrl": "github.com/" + REPO,
                                      "branch": f"cursor/issue-{agent['issue']}",
                                      "prUrl": f"https://github.com/{REPO}/pull/{agent['pr']}"}]}}


class Engine(unittest.TestCase):
    def setUp(self):
        self.git, self.target = GitData(), Target()
        self.cursor = Cursor(self.target)
        self.store = GitHubRefStore(protected.LEASE_REPO, "fake", protected.LEASE_REF)
        self.store._call = self.git.call
        for item in (
                patch.object(cycle, "_live", lambda: (self.store, self.target, self.cursor)),
                patch.object(cycle, "_merge_transport", lambda gh: self.target),
                patch.object(protected, "_live_writers",
                             lambda: (Controller(self.store), self.cursor)),
                patch.object(protected, "live_main_sha", lambda task=None: self.target.main),
                patch.object(managed_cursor_launch, "_trusted_lease_ref_audit", lambda c: True),
                patch.dict(os.environ, ENV, clear=True),
                patch.dict(cycle._HEAD_SET_BY_QUEUE, {}, clear=True)):
            item.start()
            self.addCleanup(item.stop)
        self.addCleanup(deactivate)
        self.submit()

    def submit(self, expires="2099-01-01T00:00:00Z"):
        spec = {"schema": 1, "queue_id": "e2e", "repository": REPO, "default_branch": "master",
                "model": DEFAULT_MODEL, "accept_subagent_risk": False, "max_launches": 3,
                "policy": {"expires_at": expires, "max_repairs": 0,
                           "integration": "low_risk_auto", "continuation": "sequential",
                           "risk": "low_only", "approval": "batch"},
                "tasks": [{"issue": n, "order": i + 1, "allowed_paths": [PATHS[n]],
                           "required_checks": list(CHECKS)} for i, n in enumerate(ISSUES)]}
        q.submit(self.store, spec, workflow_run_id="1", actor="DaniilSydorenko",
                 expected_queue_revision=None)

    def tick(self, steps=8):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            cycle.main(["tick", "--max-steps", str(steps)])
        return json.loads(out.getvalue().strip().splitlines()[-1])

    def queue(self):
        return q.load(self.store, self.store.read())

    def states(self):
        return [self.queue()["progress"][str(n)]["state"] for n in ISSUES]

    def phase(self):
        return self.store.read().state["phase"]

    def finish(self, ticks=4):
        for _ in range(ticks):
            self.tick()

    def assert_complete(self):
        self.assertEqual(self.states(), ["DONE"] * 3)
        self.assertEqual(self.cursor.posts, list(ISSUES))  # exactly one paid launch each
        self.assertEqual(self.phase(), "IDLE")


class SequentialAcceptanceTests(Engine):
    def test_three_tasks_on_one_authorization_then_no_further_paid_work(self):
        self.finish(2)
        self.assert_complete()
        self.assertEqual(self.tick()["reason"], "queue_complete")
        self.assertEqual(len(self.cursor.posts), 3)

    def test_run_that_completes_the_queue_says_so(self):
        self.tick(steps=7)
        out = self.tick(steps=8)
        self.assertEqual(out["result"]["reason"], "queue_complete", out)

    def test_expiry_and_pause_stop_the_next_task(self):
        self.tick(steps=3)
        self.assertEqual(self.states(), ["DONE", "PENDING", "PENDING"])
        doc = self.queue()
        q.set_control(self.store, "pause", workflow_run_id="2", actor="DaniilSydorenko",
                      expected_queue_revision=doc["revision"])
        self.assertEqual(self.tick()["reason"], "queue_paused")
        self.assertEqual(self.cursor.posts, [237])

    def test_next_task_needs_the_previous_merge_to_still_verify(self):
        self.tick(steps=3)  # 237 DONE
        green = self.target.get_json

        def red(path, params=None):
            out = green(path, params)
            if path.endswith(f"/{sha('head', 237)}/check-runs"):
                out["check_runs"][0]["conclusion"] = "failure"
            return out

        with patch.object(self.target, "get_json", red):
            out = self.tick()
        self.assertEqual(out["result"]["reason"], "launch_bundle_previous_queue_merge_unverified",
                         out)
        self.assertEqual((self.cursor.posts, self.phase()), ([237], "IDLE"))

    def test_next_task_needs_protected_completion_evidence(self):
        doc = self.queue()
        for state in ("RUNNING", "DONE"):  # DONE without any recorded merge
            doc = q.set_progress(self.store, 237, state, {},
                                 expected_spec_digest=doc["spec_digest"])
        out = self.tick()
        self.assertEqual(out["result"]["reason"], "launch_bundle_previous_queue_pr_missing", out)
        self.assertEqual((self.cursor.posts, self.phase()), ([], "IDLE"))

    def test_unauthorized_merger_never_advances_the_queue(self):
        self.tick(steps=2)  # dispatch, observe
        pr = self.target.prs[241]
        pr.update(state="closed", merged=True, merged_by={"login": "someone"},
                  merge_commit_sha=sha("rogue"))
        out = self.tick()
        self.assertEqual(self.states(), ["RUNNING", "PENDING", "PENDING"], out)
        self.assertEqual((self.phase(), self.cursor.posts), ("VERIFYING", [237]))


class InterruptionTests(Engine):
    def die_in(self, target, name, when=lambda *a, **k: True):
        real, fired = getattr(target, name), []

        def wrapper(*args, **kwargs):
            if not fired and when(*args, **kwargs):
                fired.append(1)
                raise KeyboardInterrupt
            return real(*args, **kwargs)

        with patch.object(target, name, wrapper), self.assertRaises(KeyboardInterrupt):
            self.tick()
        self.assertTrue(fired)

    def test_died_after_post_before_response_is_reconciled_without_second_post(self):
        self.cursor.die = "after_post"
        with self.assertRaises(KeyboardInterrupt):
            self.tick()
        self.assertEqual((self.phase(), self.states()[0]), ("DISPATCHING", "PENDING"))
        self.finish()
        self.assert_complete()

    def test_died_after_dispatching_before_post_blocks_and_never_reposts(self):
        self.cursor.die = "before_post"
        with self.assertRaises(KeyboardInterrupt):
            self.tick()
        self.finish()
        self.assertEqual((self.phase(), self.cursor.posts), ("BLOCKED", []))

    def test_died_after_merge_before_release(self):
        self.die_in(Controller, "release_verified")
        self.assertEqual(self.phase(), "VERIFYING")
        self.finish()
        self.assert_complete()

    def test_died_after_release_before_done_is_reconciled_from_evidence(self):
        self.die_in(ops, "sync_progress",
                    lambda store, doc, result, **k: result.get("outcome") == "RELEASED")
        self.assertEqual((self.phase(), self.states()[0]), ("IDLE", "RUNNING"))
        self.finish()
        self.assert_complete()
        self.assertIs(self.queue()["progress"]["237"]["evidence"]["reconciled"], True)

    def test_unreadable_evidence_during_reconciliation_never_becomes_blocked(self):
        self.die_in(ops, "sync_progress",
                    lambda store, doc, result, **k: result.get("outcome") == "RELEASED")
        self.target.fail = "/pulls/241"
        out = self.tick()
        self.assertEqual(out["reason"], "release_reconciliation_unavailable", out)
        self.assertEqual((self.states()[0], self.cursor.posts), ("RUNNING", [237]))
        self.target.fail = None
        self.finish()
        self.assert_complete()

    def test_died_while_reserved_cancels_the_reservation(self):
        real = Controller.transition

        def die(controller, rid, old, new, **kwargs):
            if new == "DISPATCHING":
                raise KeyboardInterrupt
            return real(controller, rid, old, new, **kwargs)

        with patch.object(Controller, "transition", die), self.assertRaises(KeyboardInterrupt):
            self.tick()
        self.assertEqual((self.phase(), self.cursor.posts), ("RESERVED", []))
        out = self.tick()
        self.assertEqual(out["outcome"], "RESERVATION_CANCELLED", out)
        self.assertEqual((self.phase(), self.states()[0]), ("IDLE", "PENDING"))
        rid = request_id_for_issue(REPO, 237)
        self.assertTrue(self.store.proves_cancelled_reservation(
            self.store.read(), rid, f"https://github.com/{REPO}/issues/237"))
        if EARLY_GATE_RECOVERS:
            self.finish()
            self.assert_complete()


class PrePostRecoveryTests(Engine):
    URL = f"https://github.com/{REPO}/issues/237"
    RID = request_id_for_issue(REPO, 237)

    def cancel_once(self):
        gate = Controller(self.store)
        self.assertEqual(gate.acquire(self.RID, self.URL, recover_pre_post=True), "ACQUIRED")
        gate.transition(self.RID, "RESERVED", "IDLE")

    def proof(self):
        return self.store.proves_cancelled_reservation(self.store.read(), self.RID, self.URL)

    def test_proof_survives_queue_writes_and_repeated_cancellation_but_is_bounded(self):
        self.cancel_once()
        for action in ("pause", "resume"):
            q.set_control(self.store, action, workflow_run_id="2", actor="DaniilSydorenko",
                          expected_queue_revision=self.queue()["revision"])
        self.assertTrue(self.proof())
        for _ in range(MAX_PRE_POST_CANCELLATIONS - 1):
            self.cancel_once()
        self.assertTrue(self.proof())
        self.cancel_once()
        self.assertFalse(self.proof())
        self.assertEqual(Controller(self.store).acquire(self.RID, self.URL, recover_pre_post=True),
                         "ALREADY_CONSUMED")
        ledger = self.store.read().state["consumed_request_hashes"]
        self.assertEqual(ledger, [fingerprint(self.RID)])  # never rewritten

    def test_anything_that_reached_dispatching_is_never_replayable(self):
        self.cancel_once()
        gate = Controller(self.store)
        gate.acquire(self.RID, self.URL, recover_pre_post=True)
        gate.transition(self.RID, "RESERVED", "DISPATCHING")
        gate.transition(self.RID, "DISPATCHING", "BLOCKED")
        gate.release_rejected(self.RID, expected_sha=self.store.read().sha, pr_url=self.URL,
                              provider_terminal=True, rejection_verified=True,
                              manual_approval=True)
        self.assertFalse(self.proof())

    @unittest.skipUnless(EARLY_GATE_RECOVERS, "needs the early replay gate fix (PR #264)")
    def test_haversine_239_incident_recovers_after_a_failed_post_reservation_scan(self):
        # Scans: three per dispatch; the third of the third dispatch fails (#239).
        self.cursor.failing_scans = {9}
        out = self.tick()
        self.assertFalse(out["result"]["cursor_post_attempted"], out)
        self.assertEqual(self.states(), ["DONE", "DONE", "PENDING"])
        self.assertEqual((self.phase(), self.cursor.posts), ("IDLE", [237, 238]))
        self.finish(2)
        self.assert_complete()


class ReportTests(Engine):
    def test_summary_names_the_selected_task_and_separates_job_success_from_delivery(self):
        self.cursor.failing_scans = {3}
        with tempfile.NamedTemporaryFile("r", suffix=".md") as handle, \
                patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": handle.name}):
            self.tick()
            text = handle.read()
        self.assertIn("RETRYABLE (task delivered this run: no)", text)
        self.assertIn("| issue | 237 |", text)
        self.assertIn("| task_position | 1/3 |", text)
        self.assertIn("| reason_code | managed_launch_provider", text)
        self.assertNotIn("220", text.split("| issue |")[1].split("\n")[0])

    def test_classification(self):
        for text, category in (
                ("STOP managed_launch_queue_authorization_expired None", "AUTHORIZATION_EXPIRED"),
                ("STOP managed_launch_cursor_create_result_unknown None",
                 "AMBIGUOUS_EXTERNAL_STATE"),
                ("HOLD merged_by_non_owner merged_by_non_owner", "SECURITY_STOP"),
                ("STOP request_already_consumed None", "OWNER_ACTION_REQUIRED"),
                ("HOLD required_ci_pending required_ci_pending", "WAITING"),
                ("STOP queue_complete None", "COMPLETED"),
                ("STOP something_new None", "BLOCKED")):
            self.assertEqual(cursor_run_report.classify(text), category, text)

    def test_report_never_raises_and_strips_injection(self):
        stream = io.StringIO()
        cursor_run_report.emit({"outcome": "STOP", "reason": "x\n::error::|`"}, doc=None,
                               lease=None, environ={"GITHUB_ACTIONS": "true"}, stream=stream)
        self.assertNotIn("\n::error", stream.getvalue())
        cursor_run_report.emit({"lifecycle_steps": 5}, doc=None, lease=None,
                               environ={"GITHUB_ACTIONS": "true"}, stream=stream)
        self.assertIn("AI_ENG_EVENT_UNAVAILABLE", stream.getvalue())


class BudgetAndCiTests(unittest.TestCase):
    def test_late_run_refuses_to_start_a_dispatch(self):
        times = iter((0.0, 800.0, 800.0))
        out = cycle.advance_until_owner_action(
            max_steps=1, dispatch=lambda s: self.fail("no dispatch"), dispatch_window_s=720,
            clock=lambda: next(times),
            advance_once=lambda once: {"step": "dispatch", "outcome": "DISPATCH_ATTEMPTED",
                                       "result": once({})})
        self.assertEqual(out["result"]["reason"], "run_time_budget_insufficient_for_dispatch")

    def test_chain_stops_before_the_job_limit(self):
        times = iter((0.0, 1100.0))
        out = cycle.advance_until_owner_action(
            max_steps=8, dispatch=lambda s: {}, step_window_s=1020, clock=lambda: next(times),
            advance_once=lambda once: {"step": "reconcile", "outcome": "RUNNING"})
        self.assertEqual((out["stopped_by"], len(out["lifecycle_steps"])), ("run_time_budget", 1))


if __name__ == "__main__":
    unittest.main()
