"""Signed owner authorization of a bounded queue in the private control plane (#232).

A private repository has no reviewer-gated environment, so the right to start paid
work is an Ed25519 signature made by the owner outside GitHub. One signature covers
one exact queue: its canonical spec, the text of every queued issue, the repository
policy, the engine files, the lease revision it may be admitted on and a validity
window. It is verified at admission and again at every paid launch; it grants nothing
for observation, verification, pause, stop or reject, which never need it.

Signatures are OpenSSH SSHSIG, verified by ``ssh-keygen -Y verify``: no cryptography
is implemented here. The trusted public keys arrive only through the environment the
protected workflow sets. Every doubt is a refusal.

Limit, by construction: whoever can change the control repository's workflows,
secrets or variables can bypass any check that runs there. See PRIVATE_APPROVAL_GATE_232.md.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import secrets
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

import cursor_queue as q
import cursor_queue_ops as ops
import repository_policy
from control_plane import PRIVATE_CONTROL_REPO, control_repo, private_targets_allowed
from cursor_pr_payload import single_issue_payload
from sequential_handoff import request_id_for_issue

SCHEMA = "ai-eng-owner-authorization/1"
NAMESPACE = "ai-eng-owner-authorization-v1"  # SSHSIG namespace: no reuse of other signatures
PRINCIPAL = "owner"
SIGNERS_ENV = "AI_ENG_OWNER_ALLOWED_SIGNERS"
REVOKED_ENV = "AI_ENG_OWNER_REVOKED"
KEY_TYPES = ("ssh-ed25519", "sk-ssh-ed25519@openssh.com")
LEASE_REF = "ai-eng-cursor-lease-v1"
PROVIDER = {"name": "cursor", "create": "POST https://api.cursor.com/v1/agents", "mode": "agent",
            "branch": "one_new_branch_and_pr", "agents_per_task": 1}
MAX_LIFETIME = timedelta(hours=168)
CLOCK_SKEW = timedelta(minutes=5)
MAX_ENVELOPE_BYTES = 40_000  # the signed bundle must fit one workflow_dispatch input
MAX_COMMENTS = 100
TIME = "%Y-%m-%dT%H:%M:%SZ"
ENVELOPE_KEYS = {"schema", "authorization_id", "control_plane", "lease_ref", "lease_revision",
                 "repository", "queue_id", "spec", "spec_digest", "task_content", "provider",
                 "policy_digest", "engine_digest", "issued_at", "expires_at"}
BLOCK_KEYS = {"authorization_id", "key_fingerprint", "envelope_digest", "envelope", "signature"}
AUTH_ID = re.compile(r"[0-9a-f]{32}\Z")
FINGERPRINT = re.compile(r"SHA256:[A-Za-z0-9+/]{43}\Z")


class AuthorizationRefused(q.QueueError):
    """``reason`` is one of our own literals; it never carries task or key material."""

    def __init__(self, reason: str):
        super().__init__("owner authorization refused: " + reason)
        self.reason = reason


def required(environ: Mapping[str, str] | None = None, *, repository: str | None = None,
             store: Any = None) -> bool:
    """Mandatory in the private plane; also for a private target or a private lease.

    There is deliberately no switch that turns this off.
    """
    return (private_targets_allowed(environ) or repository in q.PRIVATE_REPOSITORIES
            or str(getattr(store, "api", "")).endswith("/" + PRIVATE_CONTROL_REPO))


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def engine_digest(directory: Path | None = None) -> str:
    """Digest of every non-test engine source file: prompt, gates and launch code."""
    root = directory or Path(__file__).resolve().parent
    files = sorted(p for pattern in ("*.py", "*.sh") for p in root.glob(pattern)
                   if not p.name.startswith("test_"))
    if not files:
        raise AuthorizationRefused("engine_files_unavailable")
    return _sha256(q._canonical([[p.name, _sha256(p.read_bytes())] for p in files]))


def policy_digest(repository: str, environ: Mapping[str, str] | None = None) -> str:
    try:
        entry = repository_policy.load(environ).get(repository)
    except repository_policy.PolicyError:
        raise AuthorizationRefused("repository_policy_unreadable") from None
    if entry is None:
        raise AuthorizationRefused("repository_policy_missing")
    return _sha256(q._canonical(entry))


def task_content(gh: Any, repository: str, issue: int) -> dict[str, Any]:
    """The task text an agent will be pointed at: title, body and every comment."""
    item = gh.get_json(f"/repos/{repository}/issues/{issue}")
    if (not isinstance(item, dict) or "pull_request" in item
            or not isinstance(item.get("title"), str)
            or not isinstance(item.get("body") or "", str)):
        raise AuthorizationRefused("task_content_unreadable")
    comments = gh.get_json(f"/repos/{repository}/issues/{issue}/comments",
                           {"per_page": str(MAX_COMMENTS)})
    if (not isinstance(comments, list) or len(comments) >= MAX_COMMENTS
            or any(not isinstance(c, dict) or type(c.get("id")) is not int
                   or not isinstance(c.get("body") or "", str) for c in comments)):
        raise AuthorizationRefused("task_comments_unreadable_or_incomplete")
    return {"title": item["title"], "body": item.get("body") or "",
            "comments": [{"id": c["id"], "body": c.get("body") or ""}
                         for c in sorted(comments, key=lambda c: c["id"])]}


def _time(value: Any) -> datetime:
    if not isinstance(value, str) or not q.EXPIRY.fullmatch(value):
        raise AuthorizationRefused("timestamp_invalid")
    try:
        return datetime.strptime(value, TIME).replace(tzinfo=timezone.utc)
    except ValueError:
        raise AuthorizationRefused("timestamp_invalid") from None


def _now(now: datetime | None) -> datetime:
    return (now or datetime.now(timezone.utc)).astimezone(timezone.utc)


def parse_envelope(text: str) -> dict[str, Any]:
    """Strict, canonical bytes only: what was signed is exactly what is interpreted."""
    if not isinstance(text, str) or len(text.encode()) > MAX_ENVELOPE_BYTES:
        raise AuthorizationRefused("envelope_missing_or_too_large")
    try:
        env = json.loads(text)
    except ValueError:
        raise AuthorizationRefused("envelope_not_json") from None
    if (not isinstance(env, dict) or set(env) != ENVELOPE_KEYS or env["schema"] != SCHEMA
            or q._canonical(env).decode() != text
            or not isinstance(env["authorization_id"], str)
            or not AUTH_ID.fullmatch(env["authorization_id"])
            or type(env["lease_revision"]) is not int or env["lease_revision"] < 0
            or not isinstance(env["spec"], dict) or not isinstance(env["task_content"], dict)):
        raise AuthorizationRefused("envelope_shape_invalid")
    return env


def build_envelope(spec: Mapping[str, Any], content: Mapping[str, Any], *, lease_revision: int,
                   issued_at: str, authorization_id: str | None = None,
                   environ: Mapping[str, str] | None = None) -> str:
    """Canonical text for the owner to review and sign. Creates no authority."""
    text = q._canonical({
        "schema": SCHEMA, "authorization_id": authorization_id or secrets.token_hex(16),
        "control_plane": PRIVATE_CONTROL_REPO, "lease_ref": LEASE_REF,
        "lease_revision": lease_revision, "repository": spec["repository"],
        "queue_id": spec["queue_id"], "spec": spec, "spec_digest": q.spec_digest(spec),
        "task_content": content, "provider": PROVIDER,
        "policy_digest": policy_digest(spec["repository"], environ),
        "engine_digest": engine_digest(), "issued_at": issued_at,
        "expires_at": spec["policy"]["expires_at"]}).decode()
    parse_envelope(text)
    return text


def encode_bundle(envelope: str, signature: str) -> str:
    return base64.b64encode(q._canonical({"envelope": envelope, "signature": signature})).decode()


def decode_bundle(value: Any) -> tuple[str, str]:
    if not isinstance(value, str) or not value.strip():
        raise AuthorizationRefused("signed_authorization_missing")
    try:
        data = json.loads(base64.b64decode(value.strip(), validate=True))
        if set(data) != {"envelope", "signature"}:
            raise ValueError
        envelope, signature = data["envelope"], data["signature"]
        if not isinstance(envelope, str) or not isinstance(signature, str):
            raise ValueError
    except (ValueError, TypeError, binascii.Error):
        raise AuthorizationRefused("signed_authorization_malformed") from None
    return envelope, signature


def trusted_keys(environ: Mapping[str, str] | None = None) -> list[str]:
    """Normalized allowed-signers lines. No options, certificates or other principals."""
    raw = (os.environ if environ is None else environ).get(SIGNERS_ENV) or ""
    out = []
    for line in raw.splitlines():
        parts = line.split()
        if not parts or parts[0].startswith("#"):
            continue
        if len(parts) < 3 or parts[0] != PRINCIPAL or parts[1] not in KEY_TYPES:
            raise AuthorizationRefused("trusted_key_configuration_invalid")
        try:
            base64.b64decode(parts[2], validate=True)
        except (ValueError, binascii.Error):
            raise AuthorizationRefused("trusted_key_configuration_invalid") from None
        out.append(" ".join(parts[:3]))
    if not out:
        raise AuthorizationRefused("trusted_key_not_configured")
    return out


def revocations(environ: Mapping[str, str] | None = None) -> set[str]:
    """Revoked key fingerprints and authorization ids; a typo must not be ignored."""
    tokens = ((os.environ if environ is None else environ).get(REVOKED_ENV) or "").split()
    if any(not (FINGERPRINT.fullmatch(t) or AUTH_ID.fullmatch(t)) for t in tokens):
        raise AuthorizationRefused("revocation_list_invalid")
    return set(tokens)


def verify_signature(envelope: str, signature: str,
                     environ: Mapping[str, str] | None = None) -> str:
    """Fingerprint of the trusted key that signed exactly these bytes, or refuse."""
    keys = trusted_keys(environ)
    if (len(signature) > 4000 or not signature.startswith("-----BEGIN SSH SIGNATURE-----")):
        raise AuthorizationRefused("signature_missing_or_malformed")
    try:
        with tempfile.TemporaryDirectory() as tmp:
            allowed, sig = Path(tmp, "allowed_signers"), Path(tmp, "envelope.sig")
            allowed.write_text("\n".join(keys) + "\n")
            sig.write_text(signature if signature.endswith("\n") else signature + "\n")
            run = subprocess.run(
                ["ssh-keygen", "-Y", "verify", "-f", str(allowed), "-I", PRINCIPAL,
                 "-n", NAMESPACE, "-s", str(sig)],
                input=envelope.encode(), capture_output=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError):
        raise AuthorizationRefused("verification_unavailable") from None
    if run.returncode != 0:
        raise AuthorizationRefused("signature_invalid_or_key_unknown")
    found = re.search(rb"SHA256:[A-Za-z0-9+/]{43}", run.stdout)
    if found is None:
        raise AuthorizationRefused("verification_unavailable")
    return found.group().decode()


def verify_signed(envelope: str, signature: str, spec: Mapping[str, Any], *,
                  environ: Mapping[str, str] | None = None,
                  now: datetime | None = None) -> dict[str, Any]:
    """Every check that needs no GitHub read. Returns the protected-state block."""
    fingerprint = verify_signature(envelope, signature, environ)
    env = parse_envelope(envelope)
    revoked = revocations(environ)
    if fingerprint in revoked:
        raise AuthorizationRefused("signing_key_revoked")
    if env["authorization_id"] in revoked:
        raise AuthorizationRefused("authorization_revoked")
    if (env["control_plane"] != control_repo(environ)
            or env["control_plane"] != PRIVATE_CONTROL_REPO or env["lease_ref"] != LEASE_REF):
        raise AuthorizationRefused("authorization_for_another_control_plane")
    if (env["spec"] != spec or env["spec_digest"] != q.spec_digest(spec)
            or env["repository"] != spec["repository"] or env["queue_id"] != spec["queue_id"]):
        raise AuthorizationRefused("queue_differs_from_signed_authorization")
    if env["provider"] != PROVIDER:
        raise AuthorizationRefused("provider_policy_differs")
    if env["policy_digest"] != policy_digest(spec["repository"], environ):
        raise AuthorizationRefused("repository_policy_changed_since_signing")
    if env["engine_digest"] != engine_digest():
        raise AuthorizationRefused("engine_changed_since_signing")
    if set(env["task_content"]) != {str(t["issue"]) for t in spec["tasks"]}:
        raise AuthorizationRefused("task_content_incomplete")
    issued, expires, current = _time(env["issued_at"]), _time(env["expires_at"]), _now(now)
    if env["expires_at"] != spec["policy"]["expires_at"] \
            or not timedelta(0) < expires - issued <= MAX_LIFETIME:
        raise AuthorizationRefused("validity_window_invalid")
    if issued > current + CLOCK_SKEW:
        raise AuthorizationRefused("authorization_not_yet_valid")
    if current >= expires:
        raise AuthorizationRefused("authorization_expired")
    return {"authorization_id": env["authorization_id"], "key_fingerprint": fingerprint,
            "envelope_digest": _sha256(envelope.encode()), "envelope": envelope,
            "signature": signature}


def check_block(block: Any, spec_digest: str) -> None:
    """Shape of the stored block. No key or clock needed, so safe reconciliation
    keeps working after expiry or revocation; launches verify the signature."""
    if (not isinstance(block, dict) or set(block) != BLOCK_KEYS
            or any(not isinstance(v, str) for v in block.values())):
        raise q.QueueError("owner signature block invalid")
    env = parse_envelope(block["envelope"])
    if (block["envelope_digest"] != _sha256(block["envelope"].encode())
            or block["authorization_id"] != env["authorization_id"]
            or env["spec_digest"] != spec_digest
            or not FINGERPRINT.fullmatch(block["key_fingerprint"])):
        raise q.QueueError("owner signature block does not match the queue")


def request_from_spec(spec: Mapping[str, Any], issued_at: str) -> dict[str, Any]:
    """The owner request that yields exactly this spec at ``issued_at``."""
    try:
        policy, tasks = spec["policy"], spec["tasks"]
        seconds = (_time(policy["expires_at"]) - _time(issued_at)).total_seconds()
        if seconds % 3600:
            raise AuthorizationRefused("validity_window_invalid")
        request = {
            "queue_id": spec["queue_id"], "repository": spec["repository"],
            "issues": [t["issue"] for t in tasks],
            "allowed_paths": {str(t["issue"]): t["allowed_paths"] for t in tasks},
            "dependencies": {str(t["issue"]): t["dependencies"] for t in tasks
                             if t.get("dependencies")},
            "accept_subagent_risk": spec["accept_subagent_risk"],
            "max_launches": spec["max_launches"], "ttl_hours": int(seconds // 3600),
            "max_repairs": policy["max_repairs"], "integration": policy["integration"],
            "continuation": policy["continuation"]}
        if "approval" in policy:
            request["approval"] = policy["approval"]
    except (KeyError, TypeError, AttributeError):
        raise AuthorizationRefused("envelope_shape_invalid") from None
    return request


def admit(gh: Any, store: Any, bundle: str, *, workflow_run_id: str, actor: str,
          environ: Mapping[str, str] | None = None,
          now: datetime | None = None) -> dict[str, Any]:
    """Admit one signed queue: signature first, then equality with live GitHub facts.

    Zero provider calls. ``cursor_queue.submit`` verifies again and binds the lease
    revision under the same CAS that writes the queue, so a bundle admits only once.
    """
    envelope, signature = decode_bundle(bundle)
    verify_signature(envelope, signature, environ)  # nothing is read for an unsigned request
    env = parse_envelope(envelope)
    verify_signed(envelope, signature, env["spec"], environ=environ, now=now)
    spec = ops.build_spec(gh, request_from_spec(env["spec"], env["issued_at"]),
                          now=_time(env["issued_at"]))
    if spec != env["spec"]:
        raise AuthorizationRefused("live_repository_state_differs_from_signed_queue")
    for t in spec["tasks"]:
        if task_content(gh, spec["repository"], t["issue"]) != env["task_content"][str(t["issue"])]:
            raise AuthorizationRefused("task_content_changed_since_signing")
    observed = store.read()
    current = q.load(store, observed)
    return q.submit(store, spec, workflow_run_id=workflow_run_id, actor=actor,
                    expected_queue_revision=None if current is None else current["revision"],
                    owner_bundle=(envelope, signature), now=now)


def _verified_head(doc: Mapping[str, Any], gh: Any, environ: Mapping[str, str] | None,
                   now: datetime | None) -> Any:
    """The queue head, only if the stored signature and its live task text still hold."""
    block = doc.get("owner_signature")
    if block is None:
        raise AuthorizationRefused("owner_signature_missing")
    fresh = verify_signed(block["envelope"], block["signature"], doc["spec"],
                          environ=environ, now=now)
    if fresh != block:
        raise AuthorizationRefused("stored_authorization_identity_mismatch")
    head = q.next_task(doc)
    if head is None:
        raise AuthorizationRefused("queue_complete")
    if gh is None:
        raise AuthorizationRefused("target_evidence_unavailable")
    signed = parse_envelope(block["envelope"])["task_content"][str(head.issue)]
    if task_content(gh, head.repository, head.issue) != signed:
        raise AuthorizationRefused("task_content_changed_since_signing")
    return head


def launch_refusal(store: Any, target_url: str, payload: Mapping[str, Any], gh: Any, *,
                   environ: Mapping[str, str] | None = None,
                   now: datetime | None = None) -> str | None:
    """Why this exact paid POST is not covered by a current owner signature, or None.

    Reads the queue from the protected ref itself: nothing the caller passes about
    authorization is trusted.
    """
    try:
        doc = q.load(store, store.read())
        if doc is None:
            return "queue_missing"
        head = _verified_head(doc, gh, environ, now)
        if head.issue_url != target_url:
            return "target_is_not_the_signed_queue_head"
        blocked = ops.dispatch_gate(doc, head, now)
        if blocked is not None:
            return blocked
        expected = single_issue_payload(
            request_id=request_id_for_issue(head.repository, head.issue),
            repository=head.repository, issue_number=head.issue,
            exact_default_sha=payload["repos"][0]["startingRef"],
            allowed_paths=list(head.allowed_paths), model_id=head.model,
            model_allowlist=frozenset({head.model}))["payload"]
        if payload != expected:
            return "payload_differs_from_signed_scope"
    except AuthorizationRefused as exc:
        return exc.reason
    except Exception:  # noqa: BLE001 - anything unverifiable refuses the launch
        return "verification_unavailable"
    return None


def report(doc: Mapping[str, Any] | None, gh: Any,
           environ: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Read-only diagnosis for preflight: no task text, no key material."""
    try:
        keys = len(trusted_keys(environ))
        revocations(environ)
    except AuthorizationRefused as exc:
        return {"required": True, "verdict": exc.reason}
    if doc is None:
        return {"required": True, "trusted_keys": keys, "verdict": "no_queue"}
    try:
        _verified_head(doc, gh, environ, None)
        verdict = "VALID"
    except AuthorizationRefused as exc:
        verdict = exc.reason
    except Exception:  # noqa: BLE001
        verdict = "verification_unavailable"
    block = doc.get("owner_signature") or {}
    return {"required": True, "trusted_keys": keys, "verdict": verdict,
            "authorization_id": block.get("authorization_id"),
            "key_fingerprint": block.get("key_fingerprint")}
