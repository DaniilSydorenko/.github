"""#231 live wiring: exact-head merge inside the verified lifecycle, behind the inactive gate."""
from __future__ import annotations

import copy
import os
import unittest
from unittest.mock import patch

import cursor_delivery_cycle as cycle
import cursor_integration_policy as pol
from test_cursor_delivery_cycle import (
    ALL_ATTESTED, CTX, HEAD, HEAD2, MERGE, OWNER, PATH, PR, RID, TASK, FakeCursor, FakeGH,
    gh_routes, lease_in, pr_body)

BOT = "ai-eng-merge[bot]"
DOC = {"control": {"state": "ACTIVE"},
       "spec": {"policy": {"integration": "low_risk_auto", "expires_at": "2999-01-01T00:00:00Z",
                           "max_repairs": 0, "continuation": "sequential"}}}


class Transport:
    """Merge writer fake: a successful PUT flips the PR to merged by ``merger``."""

    def __init__(self, gh, *, merger=BOT, result=None, merged_head=HEAD):
        self.gh, self.merger, self.puts, self.result = gh, merger, [], result
        self.merged_head = merged_head

    def get_json(self, path, params=None):
        return self.gh.get_json(path, params)

    def put_json(self, path, body):
        self.puts.append((path, body))
        if self.result is not None:
            return self.result
        self.gh.routes.update(gh_routes(
            pr=pr_body(state="closed", merged=True, merged_by=self.merger, head=self.merged_head),
            open_prs=[]))
        return {"merged": True, "sha": MERGE}


class LiveMergeTests(unittest.TestCase):
    def run_verify(self, *, active=True, doc=DOC, routes=None, transport=None, actor=BOT, **kw):
        store = lease_in("VERIFYING", pr_url=PR)
        gh = FakeGH(routes or {**gh_routes(), f"/repos/{TASK.repository}/rules/branches/{TASK.default_branch}": [
            {"type": "required_status_checks",
             "parameters": {"required_status_checks": [{"context": "ci"}]}}]})
        tr = transport or Transport(gh, **kw)
        env = {"AI_ENG_TARGET_MERGE_ACTOR": actor} if actor else {}
        with patch.object(pol, "AUTO_INTEGRATION_ACTIVE", active), \
                patch.object(cycle.cursor_queue, "load", lambda s, snap: copy.deepcopy(doc)), \
                patch.object(cycle, "_merge_transport", lambda g: tr), \
                patch.dict(os.environ, env, clear=False):
            out = cycle.advance(store=store, gh=gh, cursor_api=FakeCursor(), ctx=CTX,
                                attestations=ALL_ATTESTED, dispatch=lambda s: {"decision": "STOP"})
        return out, store, tr

    def test_inactive_gate_never_merges(self):
        out, store, tr = self.run_verify(active=False)
        self.assertEqual(out["outcome"], "INTEGRATION_READY")
        self.assertEqual((tr.puts, store.state["phase"]), ([], "VERIFYING"))

    def test_active_exact_head_merge_is_verified_then_lease_released(self):
        out, store, tr = self.run_verify()
        self.assertEqual(out["outcome"], "RELEASED", out)
        self.assertEqual(tr.puts, [(f"/repos/{TASK.repository}/pulls/301/merge",
                                    {"sha": HEAD, "merge_method": "squash"})])
        self.assertEqual(out["acceptance"]["reason"], "policy_merged_verified_head")
        self.assertEqual(store.state["phase"], "IDLE")

    def test_owner_only_policy_and_missing_actor_or_queue_do_not_merge(self):
        owner_only = {**DOC, "spec": {"policy": {**DOC["spec"]["policy"], "integration": "owner_only"}}}
        for kw in ({"doc": owner_only}, {"actor": None}):
            out, _, tr = self.run_verify(**kw)
            self.assertEqual((out["outcome"], tr.puts), ("INTEGRATION_READY", []))

    def test_changed_head_is_rejected_by_github_and_keeps_lease(self):
        out, store, tr = self.run_verify(result={"merged": False, "message": "http_409"})
        self.assertEqual((out["outcome"], out["merge"]["reason"]),
                         ("OWNER_ACTION", "merge_refused_by_github"))
        self.assertEqual(store.state["phase"], "VERIFYING")

    def test_head_moved_before_merge_never_puts(self):
        routes = gh_routes()
        routes[f"/repos/{TASK.repository}/rules/branches/{TASK.default_branch}"] = [
            {"type": "required_status_checks",
             "parameters": {"required_status_checks": [{"context": "ci"}]}}]
        gh = FakeGH(routes)
        # PR is read twice: acceptance sees HEAD, merge pre-check sees a moved head.
        seq = iter([pr_body(), pr_body(), pr_body(head=HEAD2), pr_body(head=HEAD2)])
        last = {}
        def moving(params):
            last["v"] = next(seq, last.get("v") or pr_body(head=HEAD2))
            return last["v"]
        gh.routes[f"/repos/{TASK.repository}/pulls/301"] = moving
        out, store, tr = self.run_verify(routes=routes, transport=Transport(gh))
        self.assertEqual(tr.puts, [])
        self.assertNotEqual(out["outcome"], "RELEASED")
        self.assertEqual(store.state["phase"], "VERIFYING")

    def test_untrusted_merger_or_wrong_merge_sha_is_not_accepted(self):
        out, store, _ = self.run_verify(merger="someone-else")
        self.assertEqual((out["outcome"], out["reason"]), ("OWNER_ACTION", "merge_not_verified"))
        self.assertEqual(store.state["phase"], "VERIFYING")

    def test_ci_not_green_never_merges(self):
        routes = gh_routes(checks=[{"name": n, "status": "completed", "conclusion": "failure"}
                                   for n in TASK.required_checks])
        out, _, tr = self.run_verify(routes=routes)
        self.assertEqual(tr.puts, [])
        self.assertNotIn(out["outcome"], ("RELEASED", "INTEGRATION_READY"))

    def test_scope_drift_never_merges(self):
        routes = gh_routes(files=(PATH, "src/other.ts"))
        out, _, tr = self.run_verify(routes=routes)
        self.assertEqual(tr.puts, [])
        self.assertNotEqual(out["outcome"], "RELEASED")


class TransportDefaultTests(unittest.TestCase):
    def test_no_token_means_no_transport(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(cycle._merge_transport(object()))


if __name__ == "__main__":
    unittest.main()
