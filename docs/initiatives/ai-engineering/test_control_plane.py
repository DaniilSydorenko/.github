import unittest
from unittest.mock import patch

import control_plane as cp
import cursor_queue as q
import cursor_queue_ops as ops


class ControlPlaneTests(unittest.TestCase):
    def test_default_and_unknown_repositories_fall_back_to_public(self):
        for env in ({}, {"GITHUB_REPOSITORY": "someone/fork"},
                    {"GITHUB_REPOSITORY": cp.PUBLIC_CONTROL_REPO}):
            with self.subTest(env):
                self.assertEqual(cp.control_repo(env), cp.PUBLIC_CONTROL_REPO)
                self.assertFalse(cp.private_targets_allowed(env))

    def test_private_control_plane_is_recognised_only_by_exact_name(self):
        env = {"GITHUB_REPOSITORY": cp.PRIVATE_CONTROL_REPO}
        self.assertEqual(cp.control_repo(env), cp.PRIVATE_CONTROL_REPO)
        self.assertTrue(cp.private_targets_allowed(env))
        self.assertFalse(cp.private_targets_allowed({"GITHUB_REPOSITORY": cp.PRIVATE_CONTROL_REPO + "-x"}))

    def test_private_targets_refused_in_public_and_allowed_in_private_deployment(self):
        private = sorted(q.PRIVATE_REPOSITORIES)[0]
        public_target = "DaniilSydorenko/haversine-geolocation"
        with patch.dict("os.environ", {"GITHUB_REPOSITORY": cp.PUBLIC_CONTROL_REPO}):
            self.assertTrue(q.private_refused(private))
            self.assertFalse(q.private_refused(public_target))
        with patch.dict("os.environ", {"GITHUB_REPOSITORY": cp.PRIVATE_CONTROL_REPO}):
            self.assertFalse(q.private_refused(private))
        with self.assertRaisesRegex(q.QueueError, "private"):  # default test env = public
            ops.build_spec(object(), {"repository": private, "issues": [1], "allowed_paths": {}})


if __name__ == "__main__":
    unittest.main()
