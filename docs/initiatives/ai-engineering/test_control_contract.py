import json
import re
import unittest
from pathlib import Path

import control_cli
import control_contract as cc

WF = Path(__file__).resolve().parents[3] / ".github" / "workflows"
EXAMPLE = json.dumps({"queue_id": "hv-batch-1", "issues": [232],
                      "allowed_paths": {"232": ["src/v2/nearest.ts"]}, "max_launches": 1})
HV = "DaniilSydorenko/haversine-geolocation"


def workflow_inputs(name):
    text = (WF / name).read_text()
    block = text.split("workflow_dispatch:\n    inputs:\n", 1)[1].split("\npermissions:", 1)[0]
    return set(re.findall(r"^      ([a-z_]+):\n", block, re.M))


class ContractTests(unittest.TestCase):
    def test_every_input_exists_in_the_real_workflow(self):
        for name, spec in cc.OPERATIONS.items():
            declared = workflow_inputs(spec["workflow"])
            used = set(spec["fixed"]) | set(spec["inputs"])
            self.assertLessEqual(used, declared, name)

    def test_privileged_operations_require_reviewer_approval_and_reads_do_not(self):
        for name, spec in cc.OPERATIONS.items():
            self.assertEqual(spec["approval"], spec["workflow"] == cc.DELIVERY, name)

    def test_submit_example_and_flat_allowed_paths(self):
        d = cc.build_dispatch("submit", queue_repository=HV, queue_request=EXAMPLE,
                              expected_queue_revision="none")
        self.assertEqual(d["inputs"]["action"], "submit-queue")
        self.assertTrue(d["approval_required"])
        flat = json.dumps({"queue_id": "x", "issues": [1], "allowed_paths": ["a"]})
        for bad in (flat, json.dumps({**json.loads(EXAMPLE), "repository": HV}), "{", "[]"):
            with self.subTest(bad), self.assertRaises(cc.ContractError):
                cc.build_dispatch("submit", queue_repository=HV, queue_request=bad,
                                  expected_queue_revision="none")

    def test_private_or_unknown_targets_and_stale_inputs_are_refused(self):
        for repo in ("DaniilSydorenko/listing-kit", "x/y", ""):
            with self.assertRaises(cc.ContractError):
                cc.build_dispatch("prepare", prepare_repository=repo, prepare_issues="1",
                                  prepare_queue_id="q")
        with self.assertRaises(cc.ContractError):
            cc.build_dispatch("stop")  # revision required (stale-state guard)
        with self.assertRaises(cc.ContractError):
            cc.build_dispatch("stop", expected_queue_revision="2", queue_control="resume")
        with self.assertRaises(cc.ContractError):
            cc.build_dispatch("reorder", issue_order="1,x", expected_queue_revision="1")
        with self.assertRaises(cc.ContractError):
            cc.build_dispatch("nope")

    def test_control_operations_carry_fixed_semantics(self):
        for op in ("pause", "resume", "stop"):
            d = cc.build_dispatch(op, expected_queue_revision="3")
            self.assertEqual((d["inputs"]["action"], d["inputs"]["queue_control"]), ("control-queue", op))
        self.assertIn("no provider cancellation", cc.OPERATIONS["stop"]["effect"])

    def test_export_is_stable_and_complete(self):
        out = cc.export()
        self.assertEqual(sorted(out["operations"]), ["inspect", "pause", "prepare", "reorder",
                                                     "resume", "stop", "submit"])
        self.assertEqual(json.loads(json.dumps(out)), out)

    def test_cli_plans_without_running_and_refuses_bad_input(self):
        import io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = control_cli.main(["stop", "--set", "expected_queue_revision=2"])
        out = json.loads(buf.getvalue())
        self.assertEqual((rc, out["outcome"]), (0, "PLAN"))
        self.assertEqual(out["argv"][:5], ["gh", "workflow", "run", cc.DELIVERY, "--ref"])
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(control_cli.main(["stop"]), 2)


if __name__ == "__main__":
    unittest.main()
