#!/usr/bin/env python3
"""Owner-operated drafting, review, signing and verification of a queue authorization (#232).

Run it yourself, on a machine and user account no agent can use. ``draft`` only reads
GitHub; ``sign`` shows every signed fact, asks for typed confirmation and lets
``ssh-keygen`` ask for the key passphrase (or hardware touch) on your terminal. The
private key is read by ``ssh-keygen`` only. Nothing here uploads or dispatches.

    draft  --request request.json --policy repository-policy.json --out draft.json
    sign   draft.json --key ~/keys/ladvero-owner --policy repository-policy.json --out signed.b64
    verify signed.b64 --allowed-signers allowed_signers --policy repository-policy.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import owner_authorization as auth
from control_plane import PRIVATE_CONTROL_REPO


class SignerError(Exception):
    pass


def printable(text: str) -> str:
    """Make control, bidirectional and zero-width characters visible: a preview must
    never hide or reorder what is being signed."""
    return "".join(c if c == "\n" or unicodedata.category(c)[0] != "C"
                   else f"\\u{{{ord(c):04x}}}" for c in text)


def preview(envelope: str) -> str:
    env = auth.parse_envelope(envelope)
    spec, policy = env["spec"], env["spec"]["policy"]
    lines = [
        "OWNER AUTHORIZATION OF PAID AGENT LAUNCHES",
        f"authorization id : {env['authorization_id']}",
        f"control plane    : {env['control_plane']} (lease {env['lease_ref']}, "
        f"revision {env['lease_revision']})",
        f"target           : {env['repository']} @ {spec['default_branch']}",
        f"queue            : {env['queue_id']}",
        f"valid            : {env['issued_at']} -> {env['expires_at']}",
        f"provider / model : {env['provider']['name']} / {spec['model']}",
        f"paid launches    : at most {spec['max_launches']}; repairs per task: "
        f"{policy['max_repairs']}",
        f"merge policy     : {policy['integration']}; continuation: {policy['continuation']}; "
        f"approval: {policy.get('approval', 'per_run')}",
        "accepted risk    : " + ("PROVIDER SUBAGENTS NOT BLOCKED" if spec["accept_subagent_risk"]
                                 else "none"),
        f"spec digest      : {env['spec_digest']}",
        f"policy digest    : {env['policy_digest']}",
        f"engine digest    : {env['engine_digest']}",
    ]
    for t in spec["tasks"]:
        content = env["task_content"][str(t["issue"])]
        lines += ["", f"--- task {t['order']}: issue #{t['issue']} ---",
                  "may change       : " + ", ".join(t["allowed_paths"]),
                  "required checks  : " + ", ".join(t["required_checks"]),
                  "depends on       : " + (", ".join(map(str, t.get("dependencies", []))) or "-"),
                  "title: " + content["title"], content["body"]]
        for c in content["comments"]:
            lines += [f"[comment {c['id']}]", c["body"]]
    lines += ["", "envelope sha256  : " + hashlib.sha256(envelope.encode()).hexdigest()]
    return printable("\n".join(lines))


def confirmation_phrase(envelope: str) -> str:
    env = auth.parse_envelope(envelope)
    return f"SIGN {env['queue_id']} {hashlib.sha256(envelope.encode()).hexdigest()[:12]}"


def sign_bytes(envelope: str, key: Path) -> str:
    """SSHSIG over exactly these bytes. No agent socket: the key must be used directly."""
    env = {k: v for k, v in os.environ.items() if k != "SSH_AUTH_SOCK"}
    run = subprocess.run(["ssh-keygen", "-q", "-Y", "sign", "-f", str(key), "-n", auth.NAMESPACE],
                         input=envelope.encode(), stdout=subprocess.PIPE, env=env, check=False)
    if run.returncode != 0:
        raise SignerError("ssh-keygen did not sign")
    return run.stdout.decode()


def key_refusal(key: Path) -> str | None:
    resolved = key.expanduser().resolve()
    if not resolved.is_file():
        return "key file not found"
    if any((parent / ".git").exists() for parent in resolved.parents):
        return "the private key is inside a git work tree; move it out"
    probe = subprocess.run(["ssh-keygen", "-y", "-P", "", "-f", str(resolved)],
                           capture_output=True, stdin=subprocess.DEVNULL, check=False)
    if probe.returncode == 0 and not probe.stdout.startswith(b"sk-ssh-ed25519"):
        return "the private key has no passphrase: any local process could sign with it"
    return None


def sign(envelope: str, key: Path, *, ask: Callable[[str], str], show: Callable[[str], None],
         signer: Callable[[str, Path], str] = sign_bytes) -> str:
    env = auth.parse_envelope(envelope)
    if env["engine_digest"] != auth.engine_digest():
        raise SignerError("draft was made with different engine files than this checkout")
    if env["policy_digest"] != auth.policy_digest(env["repository"]):
        raise SignerError("draft does not match the policy file you named")
    if env["spec_digest"] != auth.q.spec_digest(env["spec"]):
        raise SignerError("draft spec digest is wrong")
    auth.q.validate_spec(env["spec"])
    if datetime.now(timezone.utc) >= auth._time(env["expires_at"]):
        raise SignerError("draft already expired")
    show(preview(envelope))
    phrase = confirmation_phrase(envelope)
    if ask(f"\nType exactly '{phrase}' to sign, anything else aborts: ").strip() != phrase:
        raise SignerError("not confirmed; nothing signed")
    return auth.encode_bundle(envelope, signer(envelope, key))


def draft(request: dict[str, Any], gh: Any, store: Any, *, now: datetime | None = None) -> str:
    issued = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(microsecond=0)
    observed = store.read()
    if observed.state["phase"] != "IDLE":
        raise SignerError("the lease is not IDLE; no queue can be admitted now")
    spec = auth.ops.build_spec(gh, request, now=issued)
    content = {str(t["issue"]): auth.task_content(gh, spec["repository"], t["issue"])
               for t in spec["tasks"]}
    return auth.build_envelope(spec, content, lease_revision=observed.state["revision"],
                               issued_at=issued.strftime(auth.TIME))


def _write_private(path: str, text: str) -> None:
    """New file, owner-readable only. The output names private tasks: keep it private."""
    if any((parent / ".git").exists() for parent in Path(path).resolve().parents):
        raise SignerError("write authorization files outside any git work tree")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(text)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="action", required=True)
    d = sub.add_parser("draft")
    d.add_argument("--request", required=True)
    d.add_argument("--out", required=True)
    s = sub.add_parser("sign")
    s.add_argument("draft")
    s.add_argument("--key", required=True)
    s.add_argument("--out", required=True)
    v = sub.add_parser("verify")
    v.add_argument("bundle")
    v.add_argument("--allowed-signers", required=True)
    for p in (d, s, v):
        p.add_argument("--policy", required=True)
    args = parser.parse_args(argv)
    # The tool always speaks for the private plane; the engine reads these at call time.
    os.environ["GITHUB_REPOSITORY"] = PRIVATE_CONTROL_REPO
    os.environ["AI_ENG_REPOSITORY_POLICY"] = str(Path(args.policy).resolve())
    try:
        if args.action == "draft":
            from github_ref_lease import GitHubRefStore
            from trusted_github_evidence import LiveGitHub

            token = os.environ.get("GH_TOKEN")
            if not token:
                raise SignerError("set GH_TOKEN to a token that can read both repositories")
            request = json.loads(Path(args.request).read_text())
            text = draft(request, LiveGitHub(token),
                         GitHubRefStore(PRIVATE_CONTROL_REPO, token, auth.LEASE_REF))
            _write_private(args.out, text)
            print(preview(text))
        elif args.action == "sign":
            if not (sys.stdin.isatty() and sys.stdout.isatty()):
                raise SignerError("signing needs an interactive terminal")
            key = Path(args.key).expanduser()
            refused = key_refusal(key)
            if refused:
                raise SignerError(refused)
            bundle = sign(Path(args.draft).read_text(), key, ask=input, show=print)
            _write_private(args.out, bundle)
            print("signed bundle written to " + args.out)
        else:
            os.environ[auth.SIGNERS_ENV] = Path(args.allowed_signers).read_text()
            envelope, signature = auth.decode_bundle(Path(args.bundle).read_text())
            block = auth.verify_signed(envelope, signature, auth.parse_envelope(envelope)["spec"])
            print(preview(envelope))
            print("\nVALID signature by " + block["key_fingerprint"])
    except (SignerError, auth.q.QueueError, OSError, ValueError) as exc:
        print("STOP: " + printable(str(exc)), file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
