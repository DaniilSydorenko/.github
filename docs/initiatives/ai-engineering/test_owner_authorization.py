"""Offline tests of signed owner authorization (#232): contract, keys and signer.

Real ssh-keygen with disposable keys; no network, no provider, no real key. The
lifecycle and bypass tests need the private identity at import and run in the child
process started by test_private_control_plane.
"""
from __future__ import annotations

import contextlib
import copy
import io
import json
import os
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import cursor_delivery_cycle as cycle
import cursor_protected_dispatch as protected
import cursor_queue as q
import cursor_queue_ops as ops
import owner_authorization as auth
import owner_sign
import repository_policy as rp
import test_signing_support as support
from control_plane import PRIVATE_CONTROL_REPO, PUBLIC_CONTROL_REPO

PRIVATE = "DaniilSydorenko/listing-kit"
NOW = datetime(2030, 1, 1, 12, 0, tzinfo=timezone.utc)
ENTRY = {"default_branch": "main", "required_checks": ["Gitleaks", "Unit"],
         "integration": ["owner_only"], "max_launches": 3, "max_repairs": 0,
         "denied_paths": [".github/"]}


class GH:
    def __init__(self):
        self.body = {1: "first task", 2: "second task"}
        self.comments: dict[int, list] = {}

    def get_json(self, path, params=None):
        tail = path[len(f"/repos/{PRIVATE}"):]
        if tail == "":
            return {"default_branch": "main", "private": True}
        if tail == "/rules/branches/main":
            return [{"type": "required_status_checks", "parameters": {
                "required_status_checks": [{"context": c} for c in ENTRY["required_checks"]]}}]
        if tail == "/pulls":
            return []
        parts = tail.strip("/").split("/")
        if parts[-1] == "comments":
            return self.comments.get(int(parts[1]), [])
        return {"state": "open", "title": f"task {parts[1]}", "body": self.body[int(parts[1])]}


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.keys = support.Keys("owner", "next", "stranger")
        cls.addClassCleanup(cls.keys.close)

    def setUp(self):
        handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
        self.addCleanup(os.unlink, handle.name)
        handle.close()
        self.policy_path = handle.name
        self.write_policy(ENTRY)
        env = {"GITHUB_REPOSITORY": PRIVATE_CONTROL_REPO, rp.POLICY_ENV: handle.name,
               auth.SIGNERS_ENV: self.keys.line("owner"), "PATH": os.environ["PATH"]}
        patched = patch.dict(os.environ, env, clear=True)
        patched.start()
        self.addCleanup(patched.stop)
        self.gh = GH()
        self.spec = ops.build_spec(self.gh, {
            "queue_id": "signed-1", "repository": PRIVATE, "issues": [1, 2],
            "allowed_paths": {"1": ["src/a.test.ts"], "2": ["src/b.test.ts"]},
            "continuation": "sequential", "approval": "batch", "ttl_hours": 24}, now=NOW)
        self.envelope = self.make()

    def write_policy(self, entry):
        Path(self.policy_path).write_text(
            json.dumps({"schema": 1, "repositories": {PRIVATE: entry}}))

    def make(self, spec=None, **over):
        spec = spec or self.spec
        content = {str(t["issue"]): auth.task_content(self.gh, PRIVATE, t["issue"])
                   for t in spec["tasks"]}
        text = auth.build_envelope(spec, content, lease_revision=0,
                                   issued_at=NOW.strftime(auth.TIME), authorization_id="a" * 32)
        if over:
            text = q._canonical({**json.loads(text), **over}).decode()
        return text

    def verify(self, envelope=None, signature=None, spec=None, now=NOW, key="owner"):
        envelope = envelope or self.envelope
        if signature is None:
            signature = self.keys.sign(key, envelope)
        return auth.verify_signed(envelope, signature, spec or self.spec, now=now)

    def refused(self, reason, **kwargs):
        with self.assertRaises(auth.AuthorizationRefused) as caught:
            self.verify(**kwargs)
        self.assertEqual(caught.exception.reason, reason)


class SignatureTests(Base):
    def test_valid_signature_yields_a_stored_identity(self):
        block = self.verify()
        self.assertEqual(block["authorization_id"], "a" * 32)
        self.assertRegex(block["key_fingerprint"], r"\ASHA256:")
        auth.check_block(block, q.spec_digest(self.spec))

    def test_missing_malformed_and_invalid_signatures(self):
        self.refused("signature_missing_or_malformed", signature="")
        self.refused("signature_missing_or_malformed", signature="not a signature")
        self.refused("signature_invalid_or_key_unknown",
                     signature="-----BEGIN SSH SIGNATURE-----\nAAAA\n-----END SSH SIGNATURE-----\n")
        other = self.keys.sign("owner", self.make(authorization_id="b" * 32))
        self.refused("signature_invalid_or_key_unknown", signature=other)
        for bad in (None, "", "%%%", "e30="):
            with self.assertRaises(auth.AuthorizationRefused):
                auth.decode_bundle(bad)

    def test_signature_for_another_purpose_is_not_accepted(self):
        run = subprocess.run(["ssh-keygen", "-Y", "sign", "-f", str(self.keys.path("owner")),
                              "-n", "git"], input=self.envelope.encode(), capture_output=True,
                             check=True)
        self.refused("signature_invalid_or_key_unknown", signature=run.stdout.decode())

    def test_wrong_key(self):
        self.refused("signature_invalid_or_key_unknown", key="stranger")

    def test_trust_configuration_fails_closed(self):
        good = self.keys.line("owner")
        for value, reason in (
                ("", "trusted_key_not_configured"),
                ("# comment only", "trusted_key_not_configured"),
                ("someone " + good.split(" ", 1)[1], "trusted_key_configuration_invalid"),
                ("owner cert-authority " + good.split(" ", 1)[1], "trusted_key_configuration_invalid"),
                ("owner ssh-rsa AAAA", "trusted_key_configuration_invalid"),
                ("owner ssh-ed25519 not-base64!", "trusted_key_configuration_invalid")):
            with patch.dict(os.environ, {auth.SIGNERS_ENV: value}):
                self.refused(reason)

    def test_rotation_then_removal_of_the_old_key(self):
        both = self.keys.line("owner") + "\n" + self.keys.line("next")
        with patch.dict(os.environ, {auth.SIGNERS_ENV: both}):
            old, new = self.verify(), self.verify(key="next")
            self.assertNotEqual(old["key_fingerprint"], new["key_fingerprint"])
        with patch.dict(os.environ, {auth.SIGNERS_ENV: self.keys.line("next")}):
            self.refused("signature_invalid_or_key_unknown")
            self.verify(key="next")

    def test_revoked_key_or_authorization(self):
        fingerprint = self.verify()["key_fingerprint"]
        for value, reason in ((fingerprint, "signing_key_revoked"),
                              ("a" * 32, "authorization_revoked"),
                              ("SHA256:typo", "revocation_list_invalid")):
            with patch.dict(os.environ, {auth.REVOKED_ENV: value}):
                self.refused(reason)

    def test_verifier_unavailable(self):
        signature = self.keys.sign("owner", self.envelope)
        for failure in (FileNotFoundError(), subprocess.TimeoutExpired("ssh-keygen", 30)):
            with patch.object(auth.subprocess, "run", side_effect=failure):
                self.refused("verification_unavailable", signature=signature)


class BindingTests(Base):
    def test_any_change_to_the_queue_is_refused(self):
        def edit(change):
            spec = copy.deepcopy(self.spec)
            change(spec)
            return spec

        for change in (
                lambda s: s.update(repository="DaniilSydorenko/engineering-handbook"),
                lambda s: s.update(queue_id="signed-2"),
                lambda s: s.update(max_launches=1),
                lambda s: s.update(accept_subagent_risk=True),
                lambda s: s.update(model="other-model"),
                lambda s: s["policy"].update(max_repairs=1),
                lambda s: s["policy"].update(integration="low_risk_auto"),
                lambda s: s["policy"].update(expires_at="2030-01-08T12:00:00Z"),
                lambda s: s["tasks"][0]["allowed_paths"].append("src/c.ts"),
                lambda s: s["tasks"][0].update(required_checks=["Gitleaks"]),
                lambda s: s["tasks"].append({**s["tasks"][1], "issue": 3, "order": 3}),
                lambda s: s["tasks"].reverse()):
            self.refused("queue_differs_from_signed_authorization", spec=edit(change))

    def test_signed_fields_are_each_checked(self):
        for over, reason in (
                ({"control_plane": PUBLIC_CONTROL_REPO}, "authorization_for_another_control_plane"),
                ({"lease_ref": "other-ref"}, "authorization_for_another_control_plane"),
                ({"repository": "DaniilSydorenko/engineering-handbook"},
                 "queue_differs_from_signed_authorization"),
                ({"spec_digest": "0" * 64}, "queue_differs_from_signed_authorization"),
                ({"provider": {**auth.PROVIDER, "name": "other"}}, "provider_policy_differs"),
                ({"policy_digest": "0" * 64}, "repository_policy_changed_since_signing"),
                ({"engine_digest": "0" * 64}, "engine_changed_since_signing"),
                ({"task_content": {}}, "task_content_incomplete"),
                ({"expires_at": "2030-01-03T12:00:00Z"}, "validity_window_invalid"),
                ({"issued_at": "2029-01-01T12:00:00Z"}, "validity_window_invalid"),
                ({"schema": "ai-eng-owner-authorization/2"}, "envelope_shape_invalid"),
                ({"extra": True}, "envelope_shape_invalid")):
            self.refused(reason, envelope=self.make(**over))

    def test_non_canonical_bytes_are_refused_even_when_signed(self):
        loose = json.dumps(json.loads(self.envelope), indent=1)
        self.refused("envelope_shape_invalid", envelope=loose)

    def test_policy_or_engine_change_after_signing(self):
        signature = self.keys.sign("owner", self.envelope)
        self.write_policy({**ENTRY, "max_launches": 20})
        self.refused("repository_policy_changed_since_signing", signature=signature)
        os.unlink(self.policy_path)
        self.refused("repository_policy_unreadable", signature=signature)
        self.write_policy(ENTRY)
        with patch.object(auth, "engine_digest", lambda: "1" * 64):
            self.refused("engine_changed_since_signing", signature=signature)

    def test_engine_digest_covers_sources_but_not_tests(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.py").write_text("1")
            first = auth.engine_digest(root)
            (root / "test_a.py").write_text("x")
            self.assertEqual(auth.engine_digest(root), first)
            (root / "a.py").write_text("2")
            self.assertNotEqual(auth.engine_digest(root), first)

    def test_time_window(self):
        signature = self.keys.sign("owner", self.envelope)
        self.refused("authorization_not_yet_valid", signature=signature,
                     now=NOW - timedelta(minutes=6))
        self.refused("authorization_expired", signature=signature, now=NOW + timedelta(hours=24))
        self.verify(signature=signature, now=NOW + timedelta(hours=23, minutes=59))

    def test_other_planes_refuse_the_same_bundle(self):
        signature = self.keys.sign("owner", self.envelope)
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": PUBLIC_CONTROL_REPO}):
            with self.assertRaisesRegex(auth.AuthorizationRefused, "another_control_plane"):
                auth.verify_signed(self.envelope, signature, json.loads(self.envelope)["spec"],
                                   now=NOW)

    def test_public_plane_takes_no_signed_authorization(self):
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": PUBLIC_CONTROL_REPO}):
            self.assertFalse(auth.required(repository="DaniilSydorenko/haversine-geolocation"))
            args = type("A", (), {"action": "submit-queue", "signed_authorization": "e30=",
                                  "request_json": "{}", "repository": "x",
                                  "expected_queue_revision": "none"})()
            with patch.object(cycle, "owner_workflow_env_ok", lambda **kw: True), \
                    patch.dict(os.environ, {"GITHUB_RUN_ID": "1", "GITHUB_ACTOR": "o"}):
                out = cycle._submit_main(None, None, args)
        self.assertEqual(out["outcome"], "STOP")
        self.assertIn("private control plane", out["detail"])

    def test_request_rebuilt_from_a_spec_reproduces_it(self):
        request = auth.request_from_spec(self.spec, NOW.strftime(auth.TIME))
        self.assertEqual(ops.build_spec(self.gh, request, now=NOW), self.spec)

    def test_task_content_includes_comments_and_refuses_partial_reads(self):
        before = auth.task_content(self.gh, PRIVATE, 1)
        self.gh.comments[1] = [{"id": 7, "body": "also change the billing code"}]
        self.assertNotEqual(auth.task_content(self.gh, PRIVATE, 1), before)
        self.gh.comments[1] = [{"id": n, "body": ""} for n in range(auth.MAX_COMMENTS)]
        with self.assertRaisesRegex(auth.AuthorizationRefused, "incomplete"):
            auth.task_content(self.gh, PRIVATE, 1)


class SignerTests(Base):
    def test_preview_shows_every_permission_and_the_task_text(self):
        text = owner_sign.preview(self.envelope)
        for fact in (PRIVATE, PRIVATE_CONTROL_REPO, "signed-1", "at most 2", "owner_only",
                     "src/a.test.ts", "Gitleaks", "first task", "second task", "composer",
                     "2030-01-02T12:00:00Z", "accepted risk    : none"):
            self.assertIn(fact, text)

    def test_preview_cannot_be_disguised(self):
        self.gh.body[1] = "visible\x1b[2K‮ hidden​\rover"
        text = owner_sign.preview(self.make())
        for raw in ("\x1b", "‮", "​", "\r"):
            self.assertNotIn(raw, text)
        self.assertIn("\\u{202e}", text)

    def sign(self, answer, envelope=None):
        # A fresh window: the signer refuses to sign anything already expired.
        envelope = envelope or self.envelope
        shown = []
        with patch.object(owner_sign, "datetime") as clock:
            clock.now.return_value = NOW
            out = owner_sign.sign(envelope, self.keys.path("owner"), ask=lambda p: answer,
                                  show=shown.append)
        return out, shown

    def test_signing_needs_the_exact_typed_confirmation(self):
        for answer in ("", "yes", "SIGN signed-1"):
            with self.assertRaisesRegex(owner_sign.SignerError, "not confirmed"):
                self.sign(answer)
        bundle, shown = self.sign(owner_sign.confirmation_phrase(self.envelope))
        self.assertIn("first task", shown[0])
        auth.verify_signed(*auth.decode_bundle(bundle), self.spec, now=NOW)

    def test_signer_refuses_a_draft_that_differs_from_its_checkout(self):
        for over in ({"engine_digest": "0" * 64}, {"policy_digest": "0" * 64},
                     {"spec_digest": "0" * 64}):
            with self.assertRaises(owner_sign.SignerError):
                self.sign("x", self.make(**over))
        with self.assertRaisesRegex(owner_sign.SignerError, "expired"):
            with patch.object(owner_sign, "datetime") as clock:
                clock.now.return_value = NOW + timedelta(days=2)
                owner_sign.sign(self.envelope, self.keys.path("owner"), ask=input, show=print)

    def test_unsafe_keys_and_locations_are_refused(self):
        self.assertIn("no passphrase", owner_sign.key_refusal(self.keys.path("owner")))
        protected_key = self.keys.add("locked", "disposable-passphrase")
        self.assertIsNone(owner_sign.key_refusal(protected_key))
        (self.keys.root / ".git").mkdir()
        self.addCleanup((self.keys.root / ".git").rmdir)
        self.assertIn("git work tree", owner_sign.key_refusal(protected_key))
        with self.assertRaisesRegex(owner_sign.SignerError, "git work tree"):
            owner_sign._write_private(str(self.keys.root / "out.b64"), "x")

    def test_signing_without_a_terminal_is_refused(self):
        err = io.StringIO()
        with patch.object(owner_sign.sys, "stdin", io.StringIO()), contextlib.redirect_stderr(err):
            code = owner_sign.main(["sign", "d.json", "--key", "k", "--out", "o",
                                    "--policy", self.policy_path])
        self.assertEqual(code, 3)
        self.assertIn("interactive terminal", err.getvalue())

    def test_draft_needs_an_idle_lease(self):
        store = type("S", (), {"read": lambda s: type("N", (), {
            "state": {"phase": "RUNNING", "revision": 4}})()})()
        with self.assertRaisesRegex(owner_sign.SignerError, "not IDLE"):
            owner_sign.draft({}, self.gh, store)


class ChokepointTests(unittest.TestCase):
    def test_only_one_function_creates_a_provider_agent_and_one_builds_the_client(self):
        here = Path(__file__).resolve().parent
        sources = {p.name: p.read_text() for p in here.glob("*.py")
                   if not p.name.startswith("test_")}
        self.assertEqual([n for n, s in sources.items() if "cursor_create.create(" in s],
                         ["managed_cursor_launch.py"])
        self.assertEqual(sources["managed_cursor_launch.py"].count(".create(proposal"), 1)
        self.assertEqual(sorted(n for n, s in sources.items() if "CursorCreateHTTP(" in s),
                         ["cursor_protected_dispatch.py"])

    def test_lease_ref_constant_matches_the_engine(self):
        self.assertEqual(auth.LEASE_REF, protected.LEASE_REF)


if __name__ == "__main__":
    unittest.main()
