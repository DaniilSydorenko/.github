"""Dispatch resilience on the real call graph: run_gates_only -> managed launch -> lease.

Offline: memory ref, GET-only provider fake, fake create. Never a Cursor POST.
"""
from __future__ import annotations

import unittest
from unittest.mock import patch

import cursor_protected_dispatch as dispatch
import cursor_queue as q
import managed_cursor_launch
from cursor_bundle_builder import build_launch_bundle
from cursor_readonly import CursorReadError
from cursor_tasks import activate, deactivate
from github_ref_lease import Controller
from test_cursor_delivery_cycle import (
    ALL_ATTESTED, CTX, START, TASK, FakeCreate, FakeCursor, bundle_gh, collected,
)
from test_cursor_queue import AUTH, TreeRef


class ScanFake(FakeCursor):
    """Fails or turns busy from the Nth agent-list scan on (1-based)."""

    def __init__(self, *, from_scan, mode, **kw):
        super().__init__(**kw)
        self.from_scan, self.mode, self.scans = from_scan, mode, 0

    def get_json(self, path, params=None):
        if path == "/v1/agents":
            self.scans += 1
            if self.scans >= self.from_scan:
                if self.mode == "busy":
                    return {"items": [{"id": "bc-00000000-0000-0000-0000-000000000009",
                                       "status": "ACTIVE"}]}
                raise CursorReadError("Cursor HTTP 429 (body withheld)", status=429)
        return super().get_json(path, params)


def queue_spec(expires="2099-01-01T00:00:00Z"):
    return {"schema": 1, "queue_id": "resilience", "repository": TASK.repository,
            "default_branch": TASK.default_branch, "model": TASK.model,
            "accept_subagent_risk": False, "max_launches": 1,
            "policy": {"expires_at": expires, "max_repairs": 0, "integration": "owner_only",
                       "continuation": "single", "risk": "low_only"},
            "tasks": [{"issue": TASK.issue, "order": 1,
                       "allowed_paths": list(TASK.allowed_paths),
                       "required_checks": list(TASK.required_checks)}]}


class DispatchResilienceTests(unittest.TestCase):
    def setUp(self):
        self.store, self.create = TreeRef(), FakeCreate()
        self.addCleanup(deactivate)

    def run_dispatch(self, cursor, *, binding=None, during_scan=None, audit=None):
        def builder(*, task, main_sha, lease_state, inventory):
            return build_launch_bundle(bundle_gh(), task, collected=collected(),
                                       main_sha=main_sha, lease_state=lease_state,
                                       owner_bootstrap_authorized=True)
        with patch.object(managed_cursor_launch, "PILOT_ACTIVATION_ENABLED", True), \
                patch.object(managed_cursor_launch, "_trusted_lease_ref_audit",
                             audit or (lambda c: True)):
            return dispatch.run_gates_only(
                CTX, issue_preflight=lambda: {
                    "reason": "scope_preflight_passed_but_live_gates_unverified"},
                lease_state_reader=lambda: self.store.read().state,
                main_sha_reader=lambda: START, cursor_api=cursor, attestations=ALL_ATTESTED,
                bundle_builder=builder, controller=Controller(self.store),
                cursor_create=self.create, queue_binding=binding)

    def test_post_reservation_failures_are_named_and_cancel_without_post(self):
        for mode, reason in (("error", "provider_inventory_unverified_after_reservation"),
                             ("busy", "provider_busy_after_reservation")):
            with self.subTest(mode):
                self.store = TreeRef()
                out = self.run_dispatch(ScanFake(from_scan=3, mode=mode))
                self.assertEqual(out["reason"], "managed_launch_" + reason, out)
                self.assertEqual((out["cursor_post_attempted"], out["provider_outcome_known"],
                                  out["reservation_cancelled_before_post"]),
                                 (False, True, True))
                self.assertEqual(out["issue"], TASK.issue)
                if mode == "error":
                    self.assertEqual(out["inventory_detail"], "Cursor HTTP 429 (body withheld)")
                    self.assertEqual(out["inventory_phase"], "list")
                self.assertEqual((self.store.state["phase"], self.create.calls), ("IDLE", []))

    def test_ref_audit_refusal_after_reservation_names_its_subcondition(self):
        seen = []

        def audit(controller):
            seen.append(1)
            if len(seen) == 1:
                return True
            managed_cursor_launch._AUDIT_REFUSAL["reason"] = "ruleset_provider_evidence_unavailable"
            return False

        out = self.run_dispatch(FakeCursor(), audit=audit)
        self.assertEqual(out["reason"], "managed_launch_lease_ref_audit_failed_after_reservation")
        self.assertEqual(out["ref_audit_reason"], "ruleset_provider_evidence_unavailable")
        self.assertEqual((self.store.state["phase"], self.create.calls), ("IDLE", []))

    def test_ambiguous_create_never_claims_a_known_outcome(self):
        self.create = FakeCreate(fail=True)
        out = self.run_dispatch(FakeCursor())
        self.assertEqual((out["cursor_post_attempted"], out["provider_outcome_known"]),
                         (True, False))
        self.assertEqual(self.store.state["phase"], "DISPATCHING")

    def test_every_early_stop_names_the_selected_task_not_the_pilot(self):
        ctx = dispatch.ProtectedCursorContext(**{**CTX.__dict__, "owner_go_issue": 235})
        out = dispatch.run_gates_only(
            ctx, issue_preflight=lambda: {"reason": "issue_not_open"},
            lease_state_reader=lambda: self.store.read().state, main_sha_reader=lambda: START)
        self.assertEqual((out["reason"], out["issue"]), ("issue_preflight_issue_not_open", 235))

    def _submit(self, expires="2099-01-01T00:00:00Z"):
        doc = q.submit(self.store, queue_spec(expires), expected_queue_revision=None, **AUTH)
        activate(q.validate_document(doc))
        return doc, {"spec_digest": doc["spec_digest"], "repository": TASK.repository,
                     "issue": TASK.issue, "accept_subagent_risk": False}

    def test_authorized_queue_dispatches_once(self):
        _, binding = self._submit()
        out = self.run_dispatch(FakeCursor(), binding=binding)
        self.assertEqual((out["decision"], len(self.create.calls)), ("STARTED", 1), out)

    def test_authorization_lost_during_the_scan_cancels_before_post(self):
        for name, change, reason in (
                ("expired", None, "queue_authorization_expired"),
                ("paused", "pause", "queue_paused"),
                ("stopped", "stop", "queue_stopped")):
            with self.subTest(name):
                self.store, self.create = TreeRef(), FakeCreate()
                doc, binding = self._submit("2000-01-01T00:00:00Z" if change is None
                                            else "2099-01-01T00:00:00Z")
                if change:
                    q.set_control(self.store, change,
                                  expected_queue_revision=doc["revision"], **AUTH)
                out = self.run_dispatch(FakeCursor(), binding=binding)
                self.assertEqual(out["reason"], "managed_launch_" + reason, out)
                self.assertEqual((self.store.state["phase"], self.create.calls), ("IDLE", []))


if __name__ == "__main__":
    unittest.main()
