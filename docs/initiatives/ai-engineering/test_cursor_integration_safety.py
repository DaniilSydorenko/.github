"""Integration and recovery safety on the real tick call graph (offline, no POST).

Builds on test_cursor_engine_e2e: real GitHubRefStore, queue, gates, launch,
verification, merge and reporting; only the HTTP edges are faked.
"""
from __future__ import annotations

import io
import json
import os
import re
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import cursor_delivery_cycle as cycle
import cursor_integration_exec
import cursor_queue as q
import cursor_queue_ops as ops
import cursor_run_report
from cursor_readonly import SCAN_DEADLINE_S, global_run_preflight
from github_ref_lease import (
    MAX_HISTORY_WALK, PREFIX, Controller, LeaseError, RefConflict, Snapshot,
)
from sequential_handoff import request_id_for_issue
from test_cursor_engine_e2e import ISSUES, REPO, Engine, sha
from trusted_github_evidence import GitHubHTTPError

URL = f"https://github.com/{REPO}/issues/237"
RID = request_id_for_issue(REPO, 237)


class Merging(Engine):
    """Helpers: stop right before verification, and tamper with GitHub."""

    def to_verifying(self):
        self.tick(steps=2)  # dispatch, observe
        self.assertEqual((self.phase(), self.states()[0]), ("VERIFYING", "RUNNING"))

    def evidence(self, issue=237):
        return self.queue()["progress"][str(issue)]["evidence"]

    def checks(self, issue, status="completed", conclusion="success", times=None,
               then=None, hook=None):
        """CI of one head: the given result for ``times`` reads (None = always)."""
        real, reads = self.target.get_json, []

        def get(path, params=None):
            out = real(path, params)
            if path.endswith(f"/{sha('head', issue)}/check-runs"):
                reads.append(1)
                if hook:
                    hook(len(reads))
                if times is None or len(reads) <= times:
                    out["check_runs"][0].update(status=status, conclusion=conclusion)
                elif then:
                    out["check_runs"][0].update(status="completed", conclusion=then)
            return out

        patcher = patch.object(self.target, "get_json", get)
        patcher.start()
        self.addCleanup(patcher.stop)
        return reads

    def count_puts(self):
        real, puts = self.target.put_json, []

        def put(path, body):
            puts.append(body["sha"])
            return real(path, body)

        patcher = patch.object(self.target, "put_json", put)
        patcher.start()
        self.addCleanup(patcher.stop)
        return puts


class CombinedAcceptanceTests(Merging):
    def test_one_post_and_one_merge_per_task_and_every_output_names_it(self):
        puts, outputs = self.count_puts(), []
        with tempfile.NamedTemporaryFile("r") as summary, \
                patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": summary.name}):
            for _ in range(4):
                outputs.append(self.tick())
            report = summary.read()
        self.assert_complete()
        self.assertEqual(puts, [sha("head", n) for n in ISSUES])
        self.assertEqual(outputs[-1]["reason"], "queue_complete")
        self.assertNotRegex(json.dumps(outputs), r'"issue": 220\b')
        self.assertNotIn("| issue | 220 |", report)
        self.assertIn("| tasks_done | 3 |", report)
        for n in ISSUES:
            self.assertEqual(self.evidence(n)["exact_head"], sha("head", n))


class ExactHeadTests(Merging):
    def die_before_done(self):
        """Merge and release succeed; the DONE write never happens."""
        real = ops.sync_progress

        def die(store, doc, result, **kw):
            if result.get("outcome") == "RELEASED":
                raise KeyboardInterrupt
            return real(store, doc, result, **kw)

        with patch.object(ops, "sync_progress", die), self.assertRaises(KeyboardInterrupt):
            self.tick()
        self.assertEqual((self.phase(), self.states()[0]), ("IDLE", "RUNNING"))

    def test_original_head_is_recorded_first_and_used_by_recovery(self):
        self.die_before_done()
        recorded = self.evidence()
        self.assertEqual((recorded["bound_head"], recorded["verified_head"],
                          recorded["verified_merge_sha"]),
                         (sha("head", 237), sha("head", 237),
                          self.target.prs[241]["merge_commit_sha"]))
        self.tick(steps=1)
        self.assertEqual(self.states()[0], "DONE")
        self.assertEqual(self.evidence()["exact_head"], sha("head", 237))

    def blocked_after(self, tamper, reason="release_reconciliation_mismatch"):
        self.die_before_done()
        tamper(self.target.prs[241])
        self.tick()
        self.assertEqual(self.states()[0], "BLOCKED")
        self.assertEqual(self.evidence()["reason"], reason)
        self.assertEqual(self.cursor.posts, [237])

    def test_head_that_differs_after_release_is_never_recorded_done(self):
        self.blocked_after(lambda pr: pr["head"].update(sha=sha("pushed later")))

    def test_mismatched_merge_commit_is_never_recorded_done(self):
        self.blocked_after(lambda pr: pr.update(merge_commit_sha=sha("another merge")))

    def waits_after(self, expected="release_reconciliation_inconclusive"):
        out = self.tick()
        self.assertEqual(out["reason"], expected, out)
        self.assertEqual((self.states()[0], self.cursor.posts), ("RUNNING", [237]))

    def test_untrusted_merge_actor_writes_nothing(self):
        self.die_before_done()
        self.target.prs[241]["merged_by"] = {"login": "someone"}
        self.waits_after()

    def test_incomplete_ci_evidence_writes_nothing(self):
        self.die_before_done()
        self.checks(237, status="in_progress", conclusion=None)
        self.waits_after()

    def test_unreadable_protected_history_writes_nothing(self):
        self.die_before_done()
        with patch.object(type(self.store), "released_target",
                          side_effect=LeaseError("GitHub request/response unknown; stop")):
            self.waits_after("release_reconciliation_unavailable")
        self.tick(steps=1)
        self.assertEqual(self.states()[0], "DONE")

    def test_history_that_proves_nothing_blocks_for_the_owner(self):
        self.die_before_done()
        with patch.object(type(self.store), "released_target", return_value=None):
            self.tick()
        self.assertEqual((self.states()[0], self.evidence()["reason"]),
                         ("BLOCKED", "release_history_unproven"))

    def test_missing_head_evidence_is_never_rebuilt_from_the_pull_request(self):
        real = q.record_running_facts

        def drop_verified(store, issue, facts, **kw):
            return None if "verified_head" in facts else real(store, issue, facts, **kw)

        with patch.object(q, "record_running_facts", drop_verified):
            self.die_before_done()
        self.tick()
        self.assertEqual((self.states()[0], self.evidence()["reason"]),
                         ("BLOCKED", "released_without_verified_head_evidence"))

    def test_push_after_binding_is_never_auto_merged_in_a_later_run(self):
        self.to_verifying()
        with patch.object(cycle, "_merge_transport", lambda gh: None):
            self.tick()  # eligible, bound and pinned, not merged
        self.target.prs[241]["head"]["sha"] = sha("pushed after binding")
        puts = self.count_puts()
        out = self.tick()
        self.assertEqual((out["outcome"], out["reason"]),
                         ("OWNER_ACTION", "pr_head_moved_after_binding"), out)
        self.assertEqual((puts, self.phase(), self.states()[0]), ([], "VERIFYING", "RUNNING"))
        with self.assertRaises(q.QueueError):  # the pin is write-once
            q.record_running_facts(self.store, 237, {"bound_head": sha("pushed after binding")},
                                   expected_spec_digest=self.queue()["spec_digest"])
        # The owner's own merge of the new head is the fresh decision that unblocks it.
        self.target.prs[241].update(state="closed", merged=True,
                                    merged_by={"login": "DaniilSydorenko"},
                                    merge_commit_sha=sha("owner merge"))
        self.tick(steps=1)
        self.assertEqual((self.states()[0], self.evidence()["exact_head"]),
                         ("DONE", sha("pushed after binding")))

    def test_bound_lease_without_a_pin_is_never_auto_merged(self):
        self.to_verifying()
        Controller(self.store).bind_generated_pr(
            RID, expected_issue_url=URL, generated_pr_url=f"https://github.com/{REPO}/pull/241")
        puts = self.count_puts()
        out = self.tick()
        self.assertEqual((out["reason"], puts), ("bound_head_evidence_missing", []), out)


class CiWaitTests(Merging):
    def setUp(self):
        super().setUp()
        self.sleeps = []
        patcher = patch.object(cycle.time, "sleep", self.sleeps.append)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.to_verifying()
        self.puts = self.count_puts()

    def test_pending_then_green_merges_in_the_same_run(self):
        self.checks(237, status="in_progress", conclusion=None, times=3)
        out = self.tick(steps=1)
        self.assertEqual((out["outcome"], self.puts), ("RELEASED", [sha("head", 237)]), out)
        self.assertTrue(self.sleeps)

    def test_pending_then_failed_never_merges(self):
        self.checks(237, status="in_progress", conclusion=None, times=3, then="failure")
        out = self.tick(steps=1)
        self.assertEqual((out["outcome"], self.puts), ("OWNER_ACTION", []), out)

    def push_during_read(self, number):
        def push(read):
            if read == number:
                self.target.prs[241]["head"]["sha"] = sha("pushed while waiting")

        self.checks(237, status="in_progress", conclusion=None, times=1, hook=push)
        return self.tick(steps=1)

    def test_head_changing_while_waiting_never_merges_then_or_later(self):
        out = self.push_during_read(1)  # before the next poll reads the PR
        self.assertEqual(out["acceptance"]["reason"], "pr_head_moved_after_binding", out)
        out = self.tick(steps=1)
        self.assertEqual((out["reason"], self.puts, self.phase()),
                         ("pr_head_moved_after_binding", [], "VERIFYING"), out)

    def test_head_changing_after_the_green_read_is_refused_before_the_put(self):
        out = self.push_during_read(2)  # between that poll's PR read and the merge
        self.assertEqual((out["reason"], self.puts), ("head_moved_before_merge", []), out)
        out = self.tick(steps=1)
        self.assertEqual((out["reason"], self.puts), ("pr_head_moved_after_binding", []), out)

    def test_wait_budget_expires_holding_the_lease(self):
        reads = self.checks(237, status="in_progress", conclusion=None)
        out = self.tick(steps=1)
        self.assertEqual((out["outcome"], out["acceptance"]["status"]), ("HOLD", "PENDING_CI"))
        self.assertEqual((len(self.sleeps), self.puts, self.phase()), (9, [], "VERIFYING"))
        self.assertLessEqual(len(reads), 20)

    def test_temporary_read_failure_while_waiting_holds_with_a_named_reason(self):
        def fail(read):
            if read == 2:
                raise GitHubHTTPError(502, "/check-runs")

        self.checks(237, status="in_progress", conclusion=None, hook=fail)
        out = self.tick(steps=1)
        self.assertEqual((out["outcome"], out["reason"], out["error_type"]),
                         ("HOLD", "github_read_unavailable", "GitHubHTTPError"), out)
        self.assertEqual((self.puts, self.phase()), ([], "VERIFYING"))

    def test_run_past_its_budget_does_not_start_another_step(self):
        real = cycle.advance_until_owner_action
        times = iter([0.0] + [5000.0] * 20)
        with patch.object(cycle, "advance_until_owner_action",
                          lambda **kw: real(clock=lambda: next(times), **kw)):
            out = self.tick()
        self.assertEqual((len(out["lifecycle_steps"]), out["stopped_by"], self.cursor.posts),
                         (1, "run_time_budget", [237]), out)

    def test_late_run_releases_but_refuses_to_dispatch_the_next_task(self):
        real = cycle.advance_until_owner_action
        times = iter([0.0, 800.0, 800.0, 800.0, 800.0, 800.0])
        with patch.object(cycle, "advance_until_owner_action",
                          lambda **kw: real(clock=lambda: next(times), **kw)):
            out = self.tick()
        self.assertEqual((out["result"]["reason"], self.states()[0], self.cursor.posts),
                         ("run_time_budget_insufficient_for_dispatch", "DONE", [237]), out)


class MergeOutcomeTests(Merging):
    """The real write transport; only urlopen is faked."""

    def run_with(self, *, apply, error):
        calls = []

        def urlopen(request, timeout=0):
            calls.append(request.get_method())
            if apply:
                self.target.put_json(request.full_url.split("api.github.com")[1],
                                     json.loads(request.data))
            raise error

        self.to_verifying()
        transport = cursor_integration_exec.GitHubMergeTransport("fake", self.target)
        with patch.object(cycle, "_merge_transport", lambda gh: transport), \
                patch("urllib.request.urlopen", urlopen):
            out = self.tick(steps=1)
        return out, calls

    def test_success_with_lost_response_is_reconciled_without_a_second_put(self):
        out, calls = self.run_with(apply=True, error=TimeoutError())
        self.assertEqual((out["outcome"], out["reason"]),
                         ("HOLD", "merge_outcome_unknown"), out)
        self.assertEqual(self.phase(), "VERIFYING")
        puts = self.count_puts()
        self.tick(steps=1)
        self.assertEqual((self.states()[0], calls, puts), ("DONE", ["PUT"], []))

    def test_unapplied_lost_request_is_re_read_before_any_new_put(self):
        out, calls = self.run_with(apply=False, error=TimeoutError())
        self.assertEqual(out["reason"], "merge_outcome_unknown")
        puts = self.count_puts()
        self.tick(steps=1)
        self.assertEqual((self.states()[0], puts), ("DONE", [sha("head", 237)]))

    def test_refusal_is_distinct_from_unknown(self):
        from urllib.error import HTTPError
        for code, outcome, reason in ((405, "OWNER_ACTION", "merge_refused_by_github"),
                                      (409, "OWNER_ACTION", "merge_refused_by_github"),
                                      (502, "HOLD", "merge_outcome_unknown")):
            with self.subTest(code):
                self.setUp()
                out, _ = self.run_with(apply=False,
                                       error=HTTPError("u", code, "m", {}, None))
                self.assertEqual((out["outcome"], out["reason"]), (outcome, reason), out)
                self.assertEqual(self.phase(), "VERIFYING")


class ReplayProofSecurityTests(Engine):
    def cancel_once(self):
        gate = Controller(self.store)
        self.assertEqual(gate.acquire(RID, URL, recover_pre_post=True), "ACQUIRED")
        gate.transition(RID, "RESERVED", "IDLE")

    def proof(self, snapshot=None):
        return self.store.proves_cancelled_reservation(snapshot or self.store.read(), RID, URL)

    def queue_write(self):
        doc = self.queue()
        q.set_control(self.store, "pause" if doc["control"]["state"] == "ACTIVE" else "resume",
                      workflow_run_id="2", actor="DaniilSydorenko",
                      expected_queue_revision=doc["revision"])

    def assert_never_replayable(self):
        self.assertFalse(self.proof())
        if self.phase() == "IDLE":
            self.assertEqual(Controller(self.store).acquire(RID, URL, recover_pre_post=True),
                             "ALREADY_CONSUMED")

    def dispatched(self, *tail):
        self.cancel_once()
        gate = Controller(self.store)
        gate.acquire(RID, URL, recover_pre_post=True)
        gate.transition(RID, "RESERVED", "DISPATCHING")
        for old, new in tail:
            gate.transition(RID, old, new, run_id="run-1")
        return gate

    def test_ambiguous_post_stays_held_and_unprovable_through_queue_writes(self):
        self.dispatched()
        self.queue_write()
        self.assertEqual(Controller(self.store).acquire(RID, URL, recover_pre_post=True),
                         "ALREADY_OWNED")
        self.assert_never_replayable()

    def test_successful_execution_stays_unreplayable_behind_queue_writes(self):
        gate = self.dispatched(("DISPATCHING", "RUNNING"), ("RUNNING", "VERIFYING"))
        gate.release_verified(RID, provider_terminal=True, integration_accepted=True,
                              manual_approval=True)
        for _ in range(3):
            self.queue_write()
        self.assert_never_replayable()

    def test_history_longer_than_the_walk_is_unproven(self):
        self.cancel_once()
        for _ in range(MAX_HISTORY_WALK):
            self.queue_write()
        self.assertFalse(self.proof())

    def test_forged_or_malformed_history_is_refused(self):
        self.cancel_once()
        head, good = self.git.head, dict(self.git.commits[self.git.head])
        self.assertTrue(self.proof())
        parent = good["parents"][0]["sha"]
        for name, change in {
                "merge commit": {"parents": good["parents"] * 2},
                "root commit": {"parents": []},
                "parent not an object": {"parents": ["x"]},
                "unrelated parent": {"parents": [{"sha": parent[::-1]}]},
                "foreign message": {"message": "hello"},
                "broken json": {"message": PREFIX + "{"},
                "tree not an object": {"tree": None}}.items():
            with self.subTest(name):
                snapshot = self.store.read()
                self.git.commits[parent[::-1]] = {"message": "x", "tree": {}, "parents": []}
                self.git.commits[head] = {**good, **change}
                try:
                    self.assertFalse(self.proof(snapshot))
                finally:
                    self.git.commits[head] = good
        with self.subTest("parent is not a commit"):
            real = self.git.commits[parent]
            self.git.commits[parent] = []
            self.assertFalse(self.proof())
            self.git.commits[parent] = real

    def test_snapshot_that_differs_from_its_commit_proves_nothing(self):
        self.cancel_once()
        real = self.store.read()
        forged = Snapshot(real.sha, real.tree, {**real.state, "revision": 99})
        self.assertFalse(self.proof(forged))
        self.assertFalse(self.proof(Snapshot(real.sha, "f" * 40, real.state)))

    def test_stale_snapshot_loses_the_compare_and_swap(self):
        self.cancel_once()
        stale = self.store.read()
        self.queue_write()
        nxt = {**stale.state, "revision": stale.state["revision"] + 1, "phase": "RESERVED",
               "request_id": RID, "agent_id": "bc-x", "pr_url": URL, "run_id": None,
               "source_issue_url": URL}
        with self.assertRaises(RefConflict):
            self.store.advance(stale, nxt)
        self.assertEqual(self.phase(), "IDLE")

    def test_unavailable_history_admits_nothing(self):
        self.cancel_once()
        real, snapshot = self.git.call, self.store.read()

        def down(method, path, body=None):
            if path.startswith("/git/commits/") and not path.endswith(snapshot.sha):
                raise LeaseError("GitHub request/response unknown; stop")
            return real(method, path, body)

        self.store._call = down
        with self.assertRaises(LeaseError):
            Controller(self.store).acquire(RID, URL, recover_pre_post=True)
        self.store._call = real
        self.assertEqual(self.store.read().sha, snapshot.sha)

    def test_only_one_holder_can_ever_reach_dispatching(self):
        """Even without the concurrency group, cancelling a reservation cannot double POST."""
        slow, fast = Controller(self.store), Controller(self.store)
        slow.acquire(RID, URL, recover_pre_post=True)
        fast.transition(RID, "RESERVED", "IDLE")       # "abandoned" while slow is alive
        with self.assertRaises(LeaseError):
            slow.transition(RID, "RESERVED", "DISPATCHING")
        fast.acquire(RID, URL, recover_pre_post=True)  # re-admitted
        slow.transition(RID, "RESERVED", "DISPATCHING")  # at most one of them wins
        with self.assertRaises(LeaseError):
            fast.transition(RID, "RESERVED", "DISPATCHING")

    def test_cancellation_between_read_and_write_is_a_conflict(self):
        gate = Controller(self.store)
        gate.acquire(RID, URL)
        stale = self.store.read()
        gate.transition(RID, "RESERVED", "IDLE")
        with self.assertRaises(RefConflict):
            self.store.advance(stale, {**stale.state, "phase": "DISPATCHING",
                                       "revision": stale.state["revision"] + 1})


class FinalAuthorizationTests(Engine):
    def during_third_scan(self, change):
        real = self.cursor.get_json

        def get(path, params=None):
            out = real(path, params)
            if path == "/v1/agents" and self.cursor.list_calls == 3:
                change()
            return out

        with patch.object(self.cursor, "get_json", get):
            out = self.tick(steps=1)
        self.assertEqual((self.cursor.posts, self.phase()), ([], "IDLE"), out)
        return out["result"]["reason"]

    def control(self, action):
        q.set_control(self.store, action, workflow_run_id="2", actor="DaniilSydorenko",
                      expected_queue_revision=self.queue()["revision"])

    def test_pause_and_stop_during_the_scan_cancel_before_post(self):
        for action, reason in (("pause", "queue_paused"), ("stop", "queue_stopped")):
            with self.subTest(action):
                self.setUp()
                self.assertEqual(self.during_third_scan(lambda: self.control(action)),
                                 "managed_launch_" + reason)

    def test_expiry_during_the_scan_cancels_before_post(self):
        class Later(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2100, 1, 1, tzinfo=timezone.utc)

        patcher = patch.object(ops, "datetime", Later)
        self.addCleanup(patcher.stop)
        self.assertEqual(self.during_third_scan(patcher.start),
                         "managed_launch_queue_authorization_expired")

    def test_queue_write_between_the_last_check_and_dispatching_is_never_posted(self):
        real, fired = ops.dispatch_gate, []

        def gate(doc, task, *args):
            verdict = real(doc, task, *args)
            if self.phase() == "RESERVED" and not fired:
                fired.append(1)
                self.control("stop")  # lands after the gate read the queue
            return verdict

        with patch.object(ops, "dispatch_gate", gate):
            out = self.tick(steps=1)
        self.assertTrue(fired)
        self.assertEqual(out["result"]["reason"],
                         "managed_launch_lease_changed_after_authorization_check", out)
        self.assertEqual((self.cursor.posts, self.phase()), ([], "IDLE"))

    def test_foreign_reservation_owner_cannot_pass_the_last_transition(self):
        gate = Controller(self.store)
        gate.acquire(RID, URL)
        with self.assertRaises(LeaseError):
            gate.transition(request_id_for_issue(REPO, 238), "RESERVED", "DISPATCHING")

    def test_the_spec_cannot_be_replaced_while_reserved(self):
        Controller(self.store).acquire(RID, URL)
        with self.assertRaisesRegex(q.QueueError, "only while the lease is IDLE"):
            self.submit()


class ScanDeadlineTests(unittest.TestCase):
    class Api:
        def __init__(self, clock, per_read, agents=12):
            self.clock, self.per_read, self.reads = clock, per_read, 0
            self.items = [{"id": f"bc-00000000-0000-0000-0000-{i:012d}", "status": "IDLE",
                           "latestRunId": f"run-00000000-0000-0000-0000-{i:012d}"}
                          for i in range(agents)]

        def get_json(self, path, params=None):
            if path == "/v1/agents":
                return {"items": self.items}
            self.reads += 1
            self.clock[0] += self.per_read
            n = path.rsplit("-", 1)[1]
            return {"id": "run-00000000-0000-0000-0000-" + n,
                    "agentId": path.split("/")[3], "status": "FINISHED"}

    def scan(self, per_read, **kw):
        clock = [0.0]
        api = self.Api(clock, per_read)
        return global_run_preflight(api, global_account_scope_verified=True, concurrency=1,
                                    clock=lambda: clock[0], **kw), api

    def test_exceeding_the_deadline_is_incomplete_never_clear(self):
        out, api = self.scan(100.0)
        self.assertEqual((out["status"], out["detail"], out["can_launch"]),
                         ("STOP", "scan deadline exceeded", False))
        self.assertLess(api.reads, 12)  # queued reads fail fast

    def test_last_read_finishing_late_is_not_clear(self):
        self.assertEqual(self.scan(SCAN_DEADLINE_S / 11)[0]["status"], "STOP")
        self.assertEqual(self.scan(1.0)[0]["status"], "CLEAR")

    def test_headroom_over_observed_scans_and_a_first_dispatch_fits_the_tick_job(self):
        slowest_observed = 215.0
        self.assertGreaterEqual(SCAN_DEADLINE_S, 1.5 * slowest_observed)
        workflow = (Path(__file__).resolve().parents[3] / ".github/workflows"
                    / "ai-eng-batch-tick.yml").read_text()
        job = max(int(m) for m in re.findall(r"timeout-minutes: (\d+)", workflow)) * 60
        # A run's first dispatch fits even if all three scans hit the deadline; a chained
        # one (started by 720 s) fits at the slowest observed scan.
        self.assertLess(3 * SCAN_DEADLINE_S + 60, job)
        self.assertLess(720 + 3 * slowest_observed + 60, job)


class LeaseWriterBoundaryTests(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[3] / ".github/workflows"

    def test_every_lease_writing_job_shares_one_non_cancelling_group(self):
        group = re.compile(r"group: ai-eng-single-live-executor\n\s+cancel-in-progress: false")
        writers = []
        for path in sorted(self.ROOT.glob("*.y*ml")):
            text = path.read_text()
            if "AI_ENG_WRITER_APP_PRIVATE_KEY" not in text:
                continue
            head, _, body = text.partition("\njobs:\n")
            top_level = re.search(r"(?m)^concurrency:\n  " + group.pattern, head)
            for job in re.split(r"(?m)^(?=  [A-Za-z0-9_-]+:\s*$)", body):
                if "AI_ENG_WRITER_APP_PRIVATE_KEY" not in job \
                        or "permission-contents: write" not in job:
                    continue
                writers.append(path.name)
                self.assertTrue(top_level or group.search(job), (path.name, job[:60]))
        self.assertEqual(sorted(set(writers)), [
            "ai-eng-164-protected-pilot.yml", "ai-eng-batch-tick.yml",
            "ai-eng-cursor-delivery.yml", "ai-eng-lease-handover.yml"])


class ReportTests(Merging):
    TICK_REASONS = {
        "untrusted_trigger": "SECURITY_STOP", "queue_invalid": "SECURITY_STOP",
        "authorization_not_owner_reviewed": "SECURITY_STOP", "no_queue": "WAITING",
        "not_batch_authorized": "OWNER_ACTION_REQUIRED", "queue_stopped": "OWNER_ACTION_REQUIRED",
        "queue_complete": "COMPLETED", "queue_paused": "WAITING",
        "queue_authorization_expired": "AUTHORIZATION_EXPIRED",
        "queue_head_blocked": "OWNER_ACTION_REQUIRED",
        "queue_head_running": "OWNER_ACTION_REQUIRED",
        "queue_launch_limit_reached": "OWNER_ACTION_REQUIRED",
        "queue_dependency_not_done": "OWNER_ACTION_REQUIRED",
        "lease_not_held_by_queue_task": "OWNER_ACTION_REQUIRED",
        "queue_or_lease_unreadable": "RETRYABLE"}

    def test_every_tick_gate_noop_is_classified(self):
        for reason, category in self.TICK_REASONS.items():
            self.assertEqual(cursor_run_report.classify(f"NOOP {reason} None "), category, reason)

    def test_report_carries_identity_authorization_and_lease(self):
        event = cursor_run_report.build(
            {"step": "dispatch", "outcome": "DISPATCH_ATTEMPTED", "result": {
                "decision": "STOP", "issue": 237, "cursor_post_attempted": True,
                "reason": "managed_launch_cursor_create_result_unknown"}},
            doc=self.queue(), lease=self.store.read().state, environ={})
        self.assertEqual(
            (event["queue_id"], event["issue"], event["task_position"], event["lease_phase"],
             event["lease_revision"], event["launches_remaining"], event["decision"],
             event["provider_post_attempted"], event["provider_outcome_known"],
             event["task_delivered"], event["owner_action_required"]),
            ("e2e", 237, "1/3", "IDLE", 1, 3, "AMBIGUOUS_EXTERNAL_STATE", True, False,
             False, True))
        self.assertGreater(event["authorization_seconds_remaining"], 0)
        self.assertTrue(event["next_action"])

    def test_reporting_failures_never_change_outcome_or_stdout(self):
        class Closed(io.StringIO):
            def write(self, text):
                raise OSError("closed")

        cursor_run_report.emit({"outcome": "STOP"}, doc=None, lease=None,
                               environ={"GITHUB_ACTIONS": "true"}, stream=Closed())
        with tempfile.TemporaryDirectory() as unwritable, \
                patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": unwritable}):
            first = self.tick(steps=2)
        self.assertEqual((first["outcome"], self.cursor.posts), ("VERIFYING", [237]), first)

        def last_read_fails(real_report):
            def report(result, store, doc, started):
                with patch.object(type(self.store), "read", side_effect=LeaseError("down")):
                    real_report(result, store, doc, started)
            return report

        with patch.object(cycle, "_report", last_read_fails(cycle._report)), \
                patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}):
            out = self.tick(steps=1)
        self.assertEqual(out["outcome"], "RELEASED", out)


if __name__ == "__main__":
    unittest.main()
