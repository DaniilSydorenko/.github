import unittest

import cursor_integration_exec as ex
import cursor_integration_policy as pol
import cursor_queue as q
from test_cursor_queue import AUTH, TreeRef, spec

HEAD, REPO = "a" * 40, "DaniilSydorenko/haversine-geolocation"
PATHS = ["src/v2/nearest.ts", "spec/v2-nearest.spec.ts"]


class Transport:
    def __init__(self, head=HEAD, state="open", files=None, merged=True):
        self.head, self.state, self.merged = head, state, merged
        self.files = PATHS if files is None else files
        self.puts = []

    def get_json(self, path, params=None):
        if path.endswith("/files"):
            return [{"filename": f} for f in self.files]
        return {"state": self.state, "head": {"sha": self.head}}

    def put_json(self, path, body):
        self.puts.append((path, body))
        return {"merged": self.merged, "sha": "b" * 40, "message": "Head branch was modified"}


def eligible(active):
    d = {"decision": "AUTO_MERGE_ELIGIBLE", "reasons": ["all_gates_passed"]}
    return {**d, "may_merge": active}


class MergeTests(unittest.TestCase):
    def call(self, t, decision, **kw):
        return ex.merge_exact_head(t, repository=REPO, pr_number=7, head_sha=HEAD,
                                   decision=decision, allowed_paths=PATHS, **kw)

    def test_inert_while_the_policy_is_not_activated(self):
        old = pol.AUTO_INTEGRATION_ACTIVE
        pol.AUTO_INTEGRATION_ACTIVE = False
        try:
            t = Transport()
            verdict = {"status": "INTEGRATION_ELIGIBLE", "exact_head": HEAD, "ci": "SUCCESS", "files": PATHS}
            decision = pol.integration_decision(
                policy={"integration": "low_risk_auto"}, control_state="ACTIVE", expired=False,
                verdict=verdict, allowed_paths=PATHS, bound_head_sha=HEAD, branch_protection_verified=True)
            self.assertEqual(decision["decision"], "AUTO_MERGE_ELIGIBLE")
            self.assertEqual(self.call(t, decision)["reason"], "integration_not_activated_or_not_eligible")
            self.assertEqual(t.puts, [])
        finally:
            pol.AUTO_INTEGRATION_ACTIVE = old

    def test_merges_only_the_exact_head_when_activated(self):
        t = Transport()
        out = self.call(t, eligible(True))
        self.assertEqual((out["outcome"], out["exact_head"]), ("MERGED", HEAD))
        self.assertEqual(t.puts, [(f"/repos/{REPO}/pulls/7/merge", {"sha": HEAD, "merge_method": "squash"})])

    def test_any_drift_or_refusal_stops_without_a_second_attempt(self):
        cases = {"head_moved_before_merge": Transport(head="c" * 40),
                 "pr_not_open": Transport(state="closed"),
                 "scope_recheck_failed": Transport(files=PATHS + [".github/workflows/x.yml"]),
                 "merge_refused_by_github": Transport(merged=False)}
        for reason, t in cases.items():
            with self.subTest(reason):
                self.assertEqual(self.call(t, eligible(True))["reason"], reason)
                self.assertLessEqual(len(t.puts), 1)
        self.assertEqual(self.call(Transport(), {"decision": "OWNER_REQUIRED", "may_merge": True})
                         ["reason"], "integration_not_activated_or_not_eligible")


class RepairAccountingTests(unittest.TestCase):
    def running(self, max_repairs):
        s = spec(issues=(1,))
        s["policy"] = {**s["policy"], "max_repairs": max_repairs}
        store = TreeRef()
        doc = q.submit(store, s, expected_queue_revision=None, **AUTH)
        doc = q.set_progress(store, 1, "RUNNING", {"request_id": "r"}, expected_spec_digest=doc["spec_digest"])
        return store, doc

    def test_write_ahead_budget_is_never_exceeded_and_replay_is_idempotent(self):
        store, doc = self.running(1)
        d = doc["spec_digest"]
        first = q.record_repair(store, 1, expected_spec_digest=d, request_id="repair-1")
        self.assertEqual(first["progress"]["1"]["evidence"]["repairs_used"], 1)
        again = q.record_repair(store, 1, expected_spec_digest=d, request_id="repair-1")
        self.assertEqual(again["revision"], first["revision"])
        with self.assertRaisesRegex(q.QueueError, "exhausted"):
            q.record_repair(store, 1, expected_spec_digest=d, request_id="repair-2")

    def test_zero_budget_stale_digest_and_not_running_are_refused(self):
        store, doc = self.running(0)
        with self.assertRaisesRegex(q.QueueError, "exhausted"):
            q.record_repair(store, 1, expected_spec_digest=doc["spec_digest"], request_id="x")
        with self.assertRaisesRegex(q.QueueError, "spec changed"):
            q.record_repair(store, 1, expected_spec_digest="0" * 64, request_id="x")
        q.set_progress(store, 1, "DONE", {}, expected_spec_digest=doc["spec_digest"])
        with self.assertRaisesRegex(q.QueueError, "RUNNING"):
            q.record_repair(store, 1, expected_spec_digest=doc["spec_digest"], request_id="x")

    def test_accounting_never_touches_spec_or_authorization(self):
        store, doc = self.running(1)
        out = q.record_repair(store, 1, expected_spec_digest=doc["spec_digest"], request_id="r1")
        for k in ("spec", "spec_digest", "authorization", "control"):
            self.assertEqual(out[k], doc[k])
        self.assertTrue(pol.repair_decision(policy=out["spec"]["policy"], control_state="ACTIVE",
                        expired=False, failure="required_ci_failed",
                        repairs_used=out["progress"]["1"]["evidence"]["repairs_used"],
                        provider_state_clear=True)["reason"] == "repair_budget_exhausted")


if __name__ == "__main__":
    unittest.main()
