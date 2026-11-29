"""Offline tests: low-risk integration + bounded repair policy (#231). Inert by default."""
from __future__ import annotations

import unittest

import cursor_integration_policy as pol

HEAD = "a" * 40
ALLOWED = ["src/v2/nearest.ts", "spec/v2-nearest.spec.ts"]
AUTO = {"integration": "low_risk_auto", "max_repairs": 1}


def verdict(**kw):
    v = {"status": "INTEGRATION_ELIGIBLE", "exact_head": HEAD, "ci": "SUCCESS",
         "files": ["spec/v2-nearest.spec.ts", "src/v2/nearest.ts"]}
    v.update(kw)
    return v


def decide(policy=AUTO, control="ACTIVE", expired=False, v=None, allowed=ALLOWED, bp=True, head=HEAD):
    return pol.integration_decision(policy=policy, control_state=control, expired=expired,
                                    verdict=v or verdict(), allowed_paths=allowed,
                                    bound_head_sha=head, branch_protection_verified=bp)


class IntegrationTests(unittest.TestCase):
    def test_activation_flag_is_on_and_gates_still_apply(self):
        self.assertIs(pol.AUTO_INTEGRATION_ACTIVE, True)
        d = decide()
        self.assertEqual(d["decision"], "AUTO_MERGE_ELIGIBLE")
        self.assertIs(d["may_merge"], True)
        self.assertIs(decide(policy={**AUTO, "integration": "owner_only"})["may_merge"], False)

    def test_activation_switch_is_the_only_difference(self):
        old = pol.AUTO_INTEGRATION_ACTIVE
        pol.AUTO_INTEGRATION_ACTIVE = True
        try:
            self.assertIs(decide()["may_merge"], True)
            self.assertIs(decide(policy={**AUTO, "integration": "owner_only"})["may_merge"], False)
            self.assertIs(decide(bp=False)["may_merge"], False)
        finally:
            pol.AUTO_INTEGRATION_ACTIVE = old

    def test_owner_only_policy_and_high_risk_need_the_owner(self):
        self.assertEqual(decide(policy={**AUTO, "integration": "owner_only"})["reasons"],
                         ["policy_owner_only"])
        for path in (".github/workflows/ci.yml", "package.json", "src/auth/session.ts",
                     "db/migrations/001.sql", "infra/main.tf", "AGENTS.md", "src/payments/x.ts",
                     "CODEOWNERS", "src/config/credentials.ts"):
            d = decide(v=verdict(files=[path]), allowed=[path, "spec/x.spec.ts"])
            self.assertEqual(d["decision"], "OWNER_REQUIRED", path)
            self.assertIn("high_risk_paths", d["reasons"], path)

    def test_docs_tests_frontend_and_ordinary_backend_are_low_risk(self):
        for files in (["docs/guide.md"], ["spec/a.spec.ts"], ["src/ui/Button.vue", "spec/button.spec.ts"],
                      ["src/v2/nearest.ts", "spec/v2-nearest.spec.ts"]):
            d = decide(v=verdict(files=files), allowed=files)
            self.assertEqual(d["decision"], "AUTO_MERGE_ELIGIBLE", files)

    def test_scope_drift_unverified_head_or_ci_and_branch_protection_stop(self):
        cases = {"scope": decide(v=verdict(files=["src/other.ts"])),
                 "empty": decide(v=verdict(files=[])),
                 "head": decide(head="b" * 40),
                 "ci": decide(v=verdict(ci="PENDING")),
                 "bp": decide(bp=False),
                 "rejected": decide(v={"status": "REJECTED", "reason": "pr_scope_violation"}),
                 "big": decide(v=verdict(files=[f"src/f{i}.ts" for i in range(13)]),
                               allowed=[f"src/f{i}.ts" for i in range(13)])}
        for name, d in cases.items():
            self.assertEqual(d["decision"], "STOP", name)
            self.assertFalse(d["may_merge"])
        self.assertEqual(decide(v={"status": "PENDING_CI"})["decision"], "WAIT")

    def test_missing_regression_test_needs_the_owner(self):
        d = decide(v=verdict(files=["src/v2/nearest.ts"]))
        self.assertEqual((d["decision"], d["reasons"]), ("OWNER_REQUIRED", ["regression_test_missing"]))

    def test_paused_stopped_or_expired_authorization_stops(self):
        self.assertEqual(decide(control="PAUSED")["reasons"], ["queue_paused"])
        self.assertEqual(decide(control="STOPPED")["reasons"], ["queue_stopped"])
        self.assertEqual(decide(expired=True)["reasons"], ["queue_authorization_expired"])


def repair(**kw):
    args = dict(policy=AUTO, control_state="ACTIVE", expired=False, failure="required_ci_failed",
                repairs_used=0, provider_state_clear=True)
    args.update(kw)
    return pol.repair_decision(**args)


class RepairTests(unittest.TestCase):
    def test_one_budgeted_repair_then_stop(self):
        self.assertEqual(repair()["decision"], "REPAIR")
        self.assertEqual(repair(repairs_used=1)["reason"], "repair_budget_exhausted")  # repeated failure
        self.assertEqual(repair(policy={**AUTO, "max_repairs": 0})["reason"], "repair_budget_exhausted")
        self.assertEqual(repair(policy={**AUTO, "max_repairs": 2})["reason"], "repair_budget_exhausted")

    def test_fail_closed_on_unknown_ambiguous_or_unrepairable(self):
        self.assertEqual(repair(repairs_used=None)["reason"], "repair_count_unknown")
        self.assertEqual(repair(repairs_used=True)["reason"], "repair_count_unknown")
        self.assertEqual(repair(provider_state_clear=False)["reason"], "ambiguous_provider_state")
        self.assertEqual(repair(failure="pr_scope_violation")["reason"],
                         "failure_not_repairable:pr_scope_violation")
        self.assertEqual(repair(control_state="PAUSED")["reason"], "queue_paused")
        self.assertEqual(repair(expired=True)["reason"], "queue_authorization_expired")


if __name__ == "__main__":
    unittest.main()
