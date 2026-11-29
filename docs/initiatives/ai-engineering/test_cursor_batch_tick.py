"""Bounded-batch tick (#230 option B): unauthorized triggers cannot dispatch; effective pause/stop."""
from __future__ import annotations

import copy
import unittest
from datetime import datetime, timezone

import cursor_batch_tick as bt
import cursor_queue as q
import cursor_queue_ops as ops
from control_plane import PUBLIC_CONTROL_REPO as REPO
from github_ref_lease import Controller
from test_cursor_queue import AUTH, HV, TreeRef, spec
from test_cursor_queue_ops import FakeGH, lk_routes

NOW = datetime(2026, 11, 29, 12, 0, 0, tzinfo=timezone.utc)
ENV = {"GITHUB_REPOSITORY": REPO, "GITHUB_REF": "refs/heads/main",
       "GITHUB_WORKFLOW_REF": f"{REPO}/{bt.TICK_WORKFLOW}@refs/heads/main",
       "GITHUB_EVENT_NAME": "schedule", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_RUN_ID": "77",
       "AI_ENG_APPROVED_OPERATION": bt.BATCH_OPERATION}
IDLE = {"phase": "IDLE"}


def batch_doc(store=None, **policy):
    s = spec(issues=(1, 7))
    s["policy"] = {**s["policy"], "continuation": "sequential", "approval": "batch", **policy}
    store = store or TreeRef()
    return store, q.submit(store, s, expected_queue_revision=None, **AUTH)


class PolicyContractTests(unittest.TestCase):
    def test_batch_requires_sequential_and_short_window_and_is_digest_bound(self):
        routes = lk_routes()
        req = {"queue_id": "lk-b", "repository": "DaniilSydorenko/haversine-geolocation",
               "issues": [1], "allowed_paths": {"1": ["src/a.ts"]}, "approval": "batch",
               "continuation": "sequential", "ttl_hours": 24}
        self.assertEqual(ops.policy_from_request(req, NOW)["approval"], "batch")
        for bad in ({"continuation": "single"}, {"ttl_hours": 25}, {"approval": "always"}):
            with self.subTest(bad), self.assertRaises(q.QueueError):
                ops.policy_from_request({**req, **bad}, NOW)
        self.assertNotIn("approval", ops.policy_from_request({k: v for k, v in req.items()
                                                              if k != "approval"}, NOW))
        _, doc = batch_doc()
        self.assertEqual(doc["authorization"]["spec_digest"], doc["spec_digest"])
        forged = copy.deepcopy(doc)
        forged["spec"]["policy"].pop("approval")  # downgrade or widen => digest mismatch
        with self.assertRaises(q.QueueError):
            q.validate_document(forged)
        per_run = copy.deepcopy(doc)
        per_run["spec"]["policy"]["approval"] = "per_run"
        with self.assertRaises(q.QueueError):
            q.validate_document(per_run)


class UnauthorizedTriggerTests(unittest.TestCase):
    def test_untrusted_identity_never_acts(self):
        _, doc = batch_doc()
        self.assertTrue(bt.tick_gate(doc, IDLE, ENV, NOW)["act"])
        for name, over in {
                "pull_request": {"GITHUB_EVENT_NAME": "pull_request"},
                "issue_comment": {"GITHUB_EVENT_NAME": "issue_comment"},
                "other branch": {"GITHUB_REF": "refs/heads/feature"},
                "other workflow": {"GITHUB_WORKFLOW_REF": f"{REPO}/.github/workflows/x.yml@refs/heads/main"},
                "fork": {"GITHUB_REPOSITORY": "someone/fork"},
                "rerun": {"GITHUB_RUN_ATTEMPT": "2"},
                "wrong operation": {"AI_ENG_APPROVED_OPERATION": "cursor-managed-delivery"},
                "no run id": {"GITHUB_RUN_ID": ""}}.items():
            with self.subTest(name):
                gate = bt.tick_gate(doc, IDLE, {**ENV, **over}, NOW)
                self.assertEqual((gate["act"], gate["reason"]), (False, "untrusted_trigger"))
                self.assertIsNone(bt.batch_context(doc, {"act": True, "issue": 1}, {**ENV, **over}))

    def test_queue_must_be_batch_authorized_by_the_reviewed_owner_run(self):
        store = TreeRef()
        per_run = q.submit(store, spec(issues=(1, 7)), expected_queue_revision=None, **AUTH)
        self.assertEqual(bt.tick_gate(per_run, IDLE, ENV, NOW)["reason"], "not_batch_authorized")
        self.assertEqual(bt.tick_gate(None, IDLE, ENV, NOW)["reason"], "no_queue")
        _, doc = batch_doc()
        for who in ({"actor": "someone-else"}, {"environment": "other-env"}):
            bad = copy.deepcopy(doc)
            bad["authorization"].update(who)
            self.assertEqual(bt.tick_gate(bad, IDLE, ENV, NOW)["reason"], "queue_invalid"
                             if "environment" in who else "authorization_not_owner_reviewed")

    def test_expired_revoked_and_exhausted_batches_never_dispatch(self):
        _, expired = batch_doc(expires_at="2026-11-29T12:00:00Z")
        self.assertEqual(bt.tick_gate(expired, IDLE, ENV, NOW)["reason"], "queue_authorization_expired")
        store, doc = batch_doc()
        for action, reason in (("pause", "queue_paused"), ("stop", "queue_stopped")):
            doc = q.set_control(store, action, expected_queue_revision=doc["revision"], **AUTH)
            self.assertEqual(bt.tick_gate(doc, IDLE, ENV, NOW)["reason"], reason)
        store, doc = batch_doc()
        for i in ("1", "7"):
            doc = q.set_progress(store, int(i), "RUNNING", {}, expected_spec_digest=doc["spec_digest"])
            doc = q.set_progress(store, int(i), "DONE", {}, expected_spec_digest=doc["spec_digest"])
        self.assertEqual(bt.tick_gate(doc, IDLE, ENV, NOW)["reason"], "queue_complete")

    def test_launch_limit_and_foreign_lease_block_dispatch(self):
        s = spec(issues=(1, 7), max_launches=1)
        s["policy"] = {**s["policy"], "continuation": "sequential", "approval": "batch"}
        store = TreeRef()
        doc = q.submit(store, s, expected_queue_revision=None, **AUTH)
        doc = q.set_progress(store, 1, "RUNNING", {}, expected_spec_digest=doc["spec_digest"])
        doc = q.set_progress(store, 1, "DONE", {}, expected_spec_digest=doc["spec_digest"])
        self.assertEqual(bt.tick_gate(doc, IDLE, ENV, NOW)["reason"], "queue_launch_limit_reached")
        busy = {"phase": "RUNNING", "source_issue_url": "https://github.com/x/y/issues/9"}
        self.assertEqual(bt.tick_gate(doc, busy, ENV, NOW)["reason"], "lease_not_held_by_queue_task")


class ActiveExecutionControlTests(unittest.TestCase):
    def _running(self):
        store, doc = batch_doc()
        task = q.next_task(doc)
        Controller(store).acquire(f"seq-{task.issue:016d}", task.issue_url)
        doc = q.set_progress(store, task.issue, "RUNNING", {"request_id": "r"},
                             expected_spec_digest=doc["spec_digest"])
        return store, doc, store.read().state

    def test_pause_lets_the_in_flight_task_finish_but_blocks_new_launch(self):
        store, doc, lease = self._running()
        self.assertEqual(bt.tick_gate(doc, lease, ENV, NOW)["mode"], "continue_in_flight")
        paused = q.set_control(store, "pause", expected_queue_revision=doc["revision"], **AUTH)
        gate = bt.tick_gate(paused, lease, ENV, NOW)
        self.assertEqual((gate["act"], gate["mode"], gate["paused"]), (True, "continue_in_flight", True))
        released = {"phase": "IDLE"}
        self.assertEqual(bt.tick_gate(paused, released, ENV, NOW)["reason"], "queue_paused")

    def test_stop_halts_ticks_even_while_the_lease_is_held(self):
        store, doc, lease = self._running()
        stopped = q.set_control(store, "stop", expected_queue_revision=doc["revision"], **AUTH)
        gate = bt.tick_gate(stopped, lease, ENV, NOW)
        self.assertEqual((gate["act"], gate["reason"]), (False, "queue_stopped"))
        self.assertIs(gate["cursor_post_attempted"], False)

    def test_gate_is_deterministic_on_restart(self):
        _, doc, lease = self._running()
        first = bt.tick_gate(doc, lease, ENV, NOW)
        self.assertEqual(first, bt.tick_gate(copy.deepcopy(doc), dict(lease), ENV, NOW))
        ctx = bt.batch_context(doc, first, ENV)
        self.assertEqual((ctx.repository, ctx.actor, ctx.operation, ctx.event_name),
                         (REPO, "DaniilSydorenko", "cursor-managed-delivery", "schedule"))


class TickWorkflowBoundaryTests(unittest.TestCase):
    WF = (__import__("pathlib").Path(__file__).resolve().parents[3]
          / ".github" / "workflows" / "ai-eng-batch-tick.yml")

    def _jobs(self):
        text = self.WF.read_text()
        head, _, rest = text.partition("\njobs:\n")
        gate, _, tick = rest.partition("\n  tick:\n")
        return head, gate, tick

    def test_gate_job_is_readonly_with_no_environment_or_secrets(self):
        _, gate, _ = self._jobs()
        self.assertNotIn("environment:", gate)
        self.assertNotIn("CURSOR_API_KEY", gate)
        self.assertNotIn("PRIVATE_KEY", gate)
        self.assertNotIn("AI_ENG_LEASE_WRITER_TOKEN", gate)
        self.assertIn("github.ref == 'refs/heads/main'", gate)
        self.assertIn("github.run_attempt == 1", gate)

    def test_tick_yields_to_a_pending_delivery_or_control_run(self):
        _, gate, _ = self._jobs()
        script = (self.WF.parents[2] / "docs/initiatives/ai-engineering/tick_yield.sh").read_text()
        self.assertIn("ai-eng-cursor-delivery.yml/runs", script)
        for st in ("queued", "waiting", "pending", "cancelled", "success"):
            self.assertIn(st, script)
        self.assertIn('[[ "$cancelled" > "$success" ]]', script)  # durable, no time window
        self.assertNotIn("minutes ago", script)
        self.assertIn("tick_yield.sh", gate)
        self.assertIn("act: ${{ steps.decide.outputs.act }}", gate)
        self.assertIn('os.environ["CLEAR"] == "true"', gate)
        self.assertNotIn("AI_ENG_LEASE_WRITER_TOKEN", gate)

    def test_tick_rechecks_for_the_admission_race_and_has_actions_read(self):
        head, gate, tick = self._jobs()
        self.assertIn("id: race", tick)
        self.assertIn("tick_yield.sh", tick)
        self.assertIn("actions: read", gate)
        self.assertIn("actions: read", tick)
        after = tick.split("id: race", 1)[1]
        for step in ("Mint lease-writer", "Offline self-test", "Bounded batch tick"):
            seg = after.split(step, 1)[1][:120]
            self.assertIn("steps.race.outputs.clear == 'true'", seg)
        # environment protection and secrets stay on the privileged job only
        self.assertIn("environment: ai-eng-batch-owner", tick)

    def test_privileged_job_needs_the_gate_shares_the_executor_group_and_is_bounded(self):
        head, _, tick = self._jobs()
        self.assertIn("needs: gate", tick)
        self.assertIn("needs.gate.outputs.act == 'true'", tick)
        self.assertIn("environment: ai-eng-batch-owner", tick)
        self.assertIn("group: ai-eng-single-live-executor", tick)
        self.assertIn("cancel-in-progress: false", tick)
        self.assertIn("timeout-minutes: 25", tick)
        self.assertIn("--max-steps 8", tick)

    def test_only_schedule_and_manual_triggers_and_no_untrusted_inputs(self):
        head, gate, tick = self._jobs()
        on = head.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
        self.assertEqual(sorted(l.strip().rstrip(":") for l in on.splitlines()
                                if l.startswith("  ") and not l.startswith("    ")),
                         ["schedule", "workflow_dispatch"])
        self.assertNotIn("inputs.", head + gate + tick)
        self.assertNotIn("github.event.", gate + tick)  # no attacker-controlled event text
        self.assertNotIn("pull_request", on)
        self.assertEqual(self.WF.read_text().count("uses: actions/"), 4)  # pinned by SHA below
        for line in self.WF.read_text().splitlines():
            if "uses:" in line:
                self.assertRegex(line, r"@[0-9a-f]{40}")


class HaversineRequestTests(unittest.TestCase):
    """The exact owner request for haversine-acceptance-001 against the real build_spec."""
    REPO = "DaniilSydorenko/haversine-geolocation"
    REQUEST = {"queue_id": "haversine-acceptance-001", "issues": [237, 238, 239],
               "allowed_paths": {"237": ["spec/v2-distance.spec.ts"],
                                 "238": ["spec/v2-nearest.spec.ts"],
                                 "239": ["spec/v2-units.spec.ts"]},
               "max_launches": 3, "max_repairs": 0, "ttl_hours": 24,
               "continuation": "sequential", "integration": "low_risk_auto",
               "approval": "batch", "accept_subagent_risk": False}

    def _gh(self):
        from test_cursor_queue_ops import FakeGH
        r = self.REPO
        return FakeGH({
            f"/repos/{r}": {"default_branch": "master", "private": False},
            f"/repos/{r}/rules/branches/master": [
                {"type": "pull_request"},
                {"type": "required_status_checks", "parameters": {"required_status_checks": [
                    {"context": "Test and build"}, {"context": "Gitleaks"}]}}],
            f"/repos/{r}/pulls": [],
            **{f"/repos/{r}/issues/{n}": {"state": "open"} for n in (237, 238, 239)}})

    def test_corrected_request_builds_a_batch_spec(self):
        import cursor_queue as q
        import cursor_queue_ops as ops
        spec = ops.build_spec(self._gh(), {**self.REQUEST, "repository": self.REPO})
        self.assertEqual(spec["policy"]["approval"], "batch")
        self.assertEqual((spec["policy"]["continuation"], spec["policy"]["integration"],
                          spec["policy"]["max_repairs"], spec["max_launches"]),
                         ("sequential", "low_risk_auto", 0, 3))
        self.assertEqual([t["issue"] for t in spec["tasks"]], [237, 238, 239])
        self.assertIs(spec["accept_subagent_risk"], False)
        q.validate_spec(spec)

    def test_request_without_approval_batch_is_not_a_batch(self):
        import cursor_queue_ops as ops
        req = {k: v for k, v in self.REQUEST.items() if k != "approval"}
        spec = ops.build_spec(self._gh(), {**req, "repository": self.REPO})
        self.assertNotIn("approval", spec["policy"])

    def test_batch_needs_sequential_and_bounded_ttl(self):
        import cursor_queue as q
        import cursor_queue_ops as ops
        for bad in ({"continuation": "single"}, {"ttl_hours": 25}):
            with self.assertRaises(q.QueueError):
                ops.build_spec(self._gh(), {**self.REQUEST, **bad, "repository": self.REPO})


if __name__ == "__main__":
    unittest.main()
