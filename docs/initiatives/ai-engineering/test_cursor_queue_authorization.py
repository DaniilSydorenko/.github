"""Bounded queue authorization contract (#230): policy, control, expiry, continuation."""
from __future__ import annotations

import copy
import unittest
from datetime import datetime, timezone

import cursor_delivery_cycle as cycle
import cursor_queue as q
import cursor_queue_ops as ops
from github_ref_lease import Controller
from test_cursor_queue import AUTH, HV, TreeRef, spec
from test_cursor_queue_ops import FakeGH, lk_routes

NOW = datetime(2026, 11, 29, 12, 0, 0, tzinfo=timezone.utc)


def submit(store=None, **kw):
    store = store or TreeRef()
    return store, q.submit(store, spec(issues=(1, 7), **kw), expected_queue_revision=None, **AUTH)


class PolicyTests(unittest.TestCase):
    def test_policy_is_required_and_strictly_validated(self):
        base = spec()["policy"]
        for bad in ({**base, "max_repairs": 2}, {**base, "integration": "auto"},
                    {**base, "continuation": "parallel"}, {**base, "risk": "any"},
                    {**base, "expires_at": "tomorrow"}, {**base, "extra": 1}):
            with self.assertRaises(q.QueueError, msg=str(bad)):
                q.validate_spec(spec(policy=bad))
        s = spec()
        del s["policy"]
        with self.assertRaises(q.QueueError):
            q.validate_spec(s)

    def test_request_defaults_are_most_restrictive_and_bound_to_digest(self):
        req = {"queue_id": "hv-batch-1", "repository": HV, "issues": [1, 7, 5],
               "allowed_paths": {"1": ["src/a.ts"], "7": ["src/b.ts"], "5": ["src/c.ts"]}}
        s = ops.build_spec(FakeGH(lk_routes()), req, now=NOW)
        self.assertEqual(s["policy"], {"expires_at": "2026-11-30T12:00:00Z", "max_repairs": 0,
                                       "integration": "owner_only", "continuation": "single",
                                       "risk": "low_only"})
        wider = ops.build_spec(FakeGH(lk_routes()), {**req, "continuation": "sequential"}, now=NOW)
        self.assertNotEqual(q.spec_digest(s), q.spec_digest(wider))
        for bad in ({"ttl_hours": 0}, {"ttl_hours": 169}, {"max_repairs": 2},
                    {"integration": "yolo"}, {"risk": "high"}):
            with self.assertRaises(q.QueueError, msg=str(bad)):
                ops.build_spec(FakeGH(lk_routes()), {**req, **bad}, now=NOW)


class ControlTests(unittest.TestCase):
    def test_pause_resume_stop_never_touch_authorization_or_progress(self):
        store, doc = submit()
        before = {k: copy.deepcopy(doc[k]) for k in ("spec", "spec_digest", "authorization", "progress")}
        auth2 = dict(workflow_run_id="46200000002", actor="DaniilSydorenko")
        paused = q.set_control(store, "pause", expected_queue_revision=1, **auth2)
        self.assertEqual((paused["control"]["state"], paused["revision"]), ("PAUSED", 2))
        self.assertEqual(q.set_control(store, "pause", expected_queue_revision=2, **auth2)["revision"], 2)
        resumed = q.set_control(store, "resume", expected_queue_revision=2, **auth2)
        stopped = q.set_control(store, "stop", expected_queue_revision=resumed["revision"], **auth2)
        self.assertEqual(stopped["control"]["state"], "STOPPED")
        for k, v in before.items():
            self.assertEqual(stopped[k], v)
        with self.assertRaises(q.QueueError):  # STOPPED is terminal
            q.set_control(store, "resume", expected_queue_revision=stopped["revision"], **auth2)
        with self.assertRaises(q.QueueError):
            q.reorder(store, [7, 1], expected_queue_revision=stopped["revision"], **auth2)

    def test_stale_revision_and_unknown_action_refused(self):
        store, _ = submit()
        for action, rev in (("pause", 9), ("explode", 1)):
            with self.assertRaises(q.QueueError):
                q.set_control(store, action, expected_queue_revision=rev, **AUTH)

    def test_stop_works_while_a_run_holds_the_lease(self):
        store, _ = submit()
        Controller(store).acquire("seq-0000000000000001", f"https://github.com/{HV}/issues/1")
        doc = q.set_control(store, "stop", expected_queue_revision=1, **AUTH)
        self.assertEqual(doc["control"]["state"], "STOPPED")
        self.assertNotEqual(store.read().state["phase"], "IDLE")  # lease preserved


class GateTests(unittest.TestCase):
    def test_paused_stopped_and_expired_queues_never_dispatch(self):
        store, doc = submit()
        task = {t.issue: t for t in q.validate_document(doc)}[1]
        self.assertIsNone(ops.dispatch_gate(doc, task, NOW))
        paused = q.set_control(store, "pause", expected_queue_revision=1, **AUTH)
        self.assertEqual(ops.dispatch_gate(paused, task, NOW), "queue_paused")
        resumed = q.set_control(store, "resume", expected_queue_revision=2, **AUTH)
        self.assertIsNone(ops.dispatch_gate(resumed, task, NOW))
        stopped = q.set_control(store, "stop", expected_queue_revision=3, **AUTH)
        self.assertEqual(ops.dispatch_gate(stopped, task, NOW), "queue_stopped")
        _, expiring = submit(policy={**spec()["policy"], "expires_at": "2026-11-29T12:00:00Z"})
        self.assertEqual(ops.dispatch_gate(expiring, task, NOW), "queue_authorization_expired")
        self.assertIsNone(ops.dispatch_gate(expiring, task, datetime(2026, 11, 29, 11, 59, 59,
                                                                     tzinfo=timezone.utc)))


class ContinuationTests(unittest.TestCase):
    """Run the real loop with the real progress sync and dispatch gate on a fake lease."""

    def run_loop(self, *, continuation, max_launches=2, after_release=None):
        store, doc = submit(max_launches=max_launches)
        tasks = {t.issue: t for t in q.validate_document(doc)}
        box, launches = {"doc": doc}, []

        def dispatch(_state):
            task = q.next_task(box["doc"])
            gate = ops.dispatch_gate(box["doc"], task, NOW)
            if gate is not None:
                return {"decision": "STOP", "reason": gate, "cursor_post_attempted": False}
            launches.append(task.issue)
            Controller(store).acquire(f"seq-{task.issue:016d}", task.issue_url)
            return {"decision": "STARTED"}

        def advance_once(once):
            state = store.read().state
            if state["phase"] == "IDLE":
                return {"step": "dispatch", "outcome": "DISPATCH_ATTEMPTED", "result": once(state)}
            issue = int(state["source_issue_url"].rsplit("/", 1)[1])
            store.state = {**state, "phase": "IDLE", "request_id": None, "agent_id": None,
                           "run_id": None, "pr_url": None, "source_issue_url": None}
            return {"step": "verify", "outcome": "RELEASED",
                    "pr": f"https://github.com/{HV}/pull/{300 + issue}",
                    "acceptance": {"exact_head": "e" * 40, "merge_sha": "f" * 40}}

        def after_step(result):
            ops.sync_progress(store, box["doc"], result, workflow_run_id="9")
            box["doc"] = q.load(store, store.read())
            if result.get("outcome") == "RELEASED" and after_release:
                after_release(store, box)

        out = cycle.advance_until_owner_action(max_steps=10, advance_once=advance_once,
                                               dispatch=dispatch, continuation=continuation,
                                               after_step=after_step)
        return out, launches, q.load(store, store.read())

    def test_single_policy_stops_after_one_dispatch(self):
        out, launches, doc = self.run_loop(continuation=False)
        self.assertEqual(launches, [1])
        self.assertEqual(doc["progress"]["1"]["state"], "DONE")
        self.assertEqual(doc["progress"]["7"]["state"], "PENDING")

    def test_sequential_runs_in_order_without_skips_or_duplicates(self):
        out, launches, doc = self.run_loop(continuation=True)
        self.assertEqual(launches, [1, 7])
        self.assertEqual([doc["progress"][k]["state"] for k in ("1", "7")], ["DONE", "DONE"])
        self.assertEqual([doc["progress"][k]["evidence"]["pr_number"] for k in ("1", "7")], [301, 307])
        self.assertEqual(out["lifecycle_steps"][-1]["reason"], "queue_complete")

    def test_launch_limit_stops_sequential_continuation(self):
        _, launches, doc = self.run_loop(continuation=True, max_launches=1)
        self.assertEqual(launches, [1])
        self.assertEqual(doc["progress"]["7"]["state"], "PENDING")

    def test_pause_between_tasks_stops_before_the_next_dispatch(self):
        def pause(store, box):
            box["doc"] = q.set_control(store, "pause", expected_queue_revision=box["doc"]["revision"],
                                       **AUTH)
        out, launches, doc = self.run_loop(continuation=True, after_release=pause)
        self.assertEqual(launches, [1])
        self.assertEqual(out["lifecycle_steps"][-1]["reason"], "queue_paused")
        self.assertEqual(doc["progress"]["7"]["state"], "PENDING")


if __name__ == "__main__":
    unittest.main()
