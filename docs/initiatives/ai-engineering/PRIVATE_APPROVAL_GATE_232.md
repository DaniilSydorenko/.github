# Signed owner authorization for the private control plane (#232)

Owner decision: signed authorization. Dispatch-only authorization is not accepted for paid work in the private plane, and no switch turns the check off. The public plane keeps its reviewer-gated environment unchanged.

Status: implemented and tested offline. No real key exists, nothing is provisioned and no live run has used it.

## How it works

1. The owner **drafts** an envelope locally (`owner_sign.py draft`, GET only), then **reviews and signs** it (`owner_sign.py sign`).
2. The signed bundle is the only input of `submit-queue`. Admission verifies the signature before reading the target, rebuilds the queue from live GitHub facts, and writes it only if both match exactly.
3. The envelope and signature are stored with the queue in the protected lease ref. Every paid launch verifies them again, before the lease is reserved and once more right before `DISPATCHING`, inside the single function that can create a provider agent.
4. One signature covers the whole queue: sequential tasks, later ticks and restarts need no new one.

Signatures are OpenSSH SSHSIG with Ed25519 keys (`ssh-keygen -Y sign` / `-Y verify`, namespace `ai-eng-owner-authorization-v1`, principal `owner`). The engine implements no cryptography and adds no dependency.

## Envelope (`ai-eng-owner-authorization/1`)

| Field | Binds |
|---|---|
| `authorization_id` | random id; can be revoked by itself |
| `control_plane`, `lease_ref`, `lease_revision` | this plane, and the one lease state the queue may be admitted on |
| `repository`, `queue_id`, `spec`, `spec_digest` | default branch, model, issues in order, allowed paths, required checks, dependencies, launch and repair limits, merge policy, continuation, accepted subagent risk, expiry |
| `task_content` | title, body and every comment of each queued issue, in clear text |
| `provider` | provider, create route, mode, one agent per task |
| `policy_digest` | the repository policy entry |
| `engine_digest` | every non-test engine source file, which includes the agent prompt and the gates |
| `issued_at`, `expires_at` | at most 168 h; `expires_at` equals the queue expiry |

The bytes are canonical JSON; anything else is refused even when signed.

Replay protection reuses the lease chain: the lease revision only increases (handover included) and admission advances it under the same compare-and-swap that writes the queue. Per-task replay protection stays the existing consumed-request ledger.

## What needs a signature

| Action | Needs a current signature |
|---|---|
| admit a queue | yes, new |
| every paid launch | yes: re-verified against the current trusted key, revocations, policy, engine and live task text |
| observe, verify, bind, release after the owner's merge, reconcile, reject | no |
| `pause`, `stop` | no: they only take permission away |
| `resume`, `reorder` | refused; sign and submit a new queue with the remaining tasks |

**Expiry or revocation while an agent runs:** no new launch. The agent is not killed. A tick does nothing after expiry; the owner's manual `advance` still observes, verifies and releases. After revocation without expiry, ticks also keep reconciling.

## Trusted key configuration

- `AI_ENG_OWNER_ALLOWED_SIGNERS`: environment variable of the private repository, one line per key: `owner ssh-ed25519 AAAA...` (or `sk-ssh-ed25519@openssh.com`). Options, certificates, other principals and other key types are refused. Empty or unreadable: no launch.
- `AI_ENG_OWNER_REVOKED`: whitespace-separated key fingerprints (`SHA256:...`) and authorization ids. A malformed entry stops all launches rather than being ignored.
- Define both on the environments only. A repository or organization variable of the same name is used by GitHub when the environment one is missing.

A pull request cannot change either value. Someone who can administer environments can.

## Owner signing instructions

Work on a device and user account where no agent runs. An agent running as your user can replace the signer, `ssh-keygen` or the checkout it runs from.

**Key generation (once).** Preferred, a FIDO2 security key, which needs a touch for each signature and needs an OpenSSH build with FIDO support:

```
ssh-keygen -t ed25519-sk -O verify-required -C ladvero-owner -f ~/owner-keys/ladvero-owner
```

Otherwise a key file with a strong passphrase:

```
ssh-keygen -t ed25519 -a 100 -C ladvero-owner -f ~/owner-keys/ladvero-owner
```

Never place the private key in a repository, CI, a cloud agent, a synced folder agents can read, or `ssh-agent`. Do not paste it or the passphrase into any chat. The signer refuses a key without a passphrase and a key inside a git work tree, and drops the agent socket.

**Backup and rotation.** Prefer a second key on separate offline media or a second security key over copies of one key, and list both public lines. To rotate: add the new line, sign with the new key, then remove the old line.

**Revocation.** Lost or suspected key: `control-queue stop`, remove its line, add its fingerprint to `AI_ENG_OWNER_REVOKED`, rotate the Cursor key if misuse is possible. One bad authorization: add its id to the revocation list.

**Each queue.** Use a fresh clone of this repository at the pinned engine commit and a copy of the policy file from the reviewed private commit:

```
python3 owner_sign.py draft --request request.json --policy repository-policy.json --out draft.json
python3 owner_sign.py sign draft.json --key ~/owner-keys/ladvero-owner --policy repository-policy.json --out signed.b64
python3 owner_sign.py verify signed.b64 --allowed-signers allowed_signers --policy repository-policy.json
gh workflow run ai-eng-cursor-delivery.yml -R <private control repository> -f action=submit-queue -F signed_authorization=@signed.b64
```

`draft` needs `GH_TOKEN` with read access. `sign` prints everything it signs, with control and invisible characters made visible, and asks for a typed confirmation. Read the task text and the allowed paths, not only the digests. The draft and bundle contain private task text: keep them outside any repository and delete them after submission. The bundle must fit one workflow input (envelope up to 40,000 bytes).

## Threat model

Trusted: the owner's signing device, GitHub, the reviewed private workflows and the pinned engine commit.

| Attempt | Result |
|---|---|
| dispatch `submit-queue` without a signature, or with a changed, expired, reused or foreign one | refused, nothing written |
| dispatch `advance` or a tick | runs only what the stored signature covers, within its window and limits |
| edit an issue or add a comment before its launch | refused; sign again |
| change policy, engine pin, key list or revocations mid-queue | next launch refused |
| strip or edit the stored signature or queue | next launch refused |
| call another launch function of the engine, including the existing-PR route | refused at the shared create chokepoint |

## Residual risks

The signature check runs in code that the control repository selects. It raises the bar from "may dispatch a workflow" to "may change what runs there or its settings". It does not make the provider key unusable without the owner.

1. **Write access to the control repository's `main` bypasses it.** Such a writer can change a workflow, skip the engine, or read `CURSOR_API_KEY`. Branch rules that only block deletion and force push do not prevent this. A token with `repo` and `workflow` scope for the owner account is such a writer.
2. **Environment or repository administration bypasses it:** replace the trusted key or the secrets, or remove branch rules.
3. **The Cursor key or console works without GitHub.** The provider spend limit is the only hard ceiling.
4. **Signing device compromise** (key and passphrase theft, tampered signer or checkout). A security key limits theft, not a deceived touch.
5. **Task text can change after the launch**, while the agent reads it. Repository content at the base commit, linked issues and labels are not signed. The owner's review and merge of the exact head remains the control on the result.
6. **A dispatcher chooses timing** within the window, and can pause, stop, reject or freeze (denial of service, no new permission).
7. **Engine digest is reported by the running engine.** It detects drift between what was reviewed and what runs; the workflow pin is the control against a substituted engine.
8. **Clock:** validity uses the runner's clock, with five minutes of tolerance for a future `issued_at`.

Closing 1 to 3 fully would need the provider key to live in a separate service that verifies signatures itself. That is new infrastructure and is not proposed here.

## Tests

`test_owner_authorization.py` (contract, keys, signer, chokepoint) and `test_private_plane_lifecycle.py` (real queue, tick and launch code under the private identity, run in a child process by `test_private_control_plane.py`). Real `ssh-keygen` with disposable keys; GitHub and Cursor are in-memory fakes.

Not verified live: `ssh-keygen` output on the hosted runner beyond CI, FIDO keys, the environment variables, and any run of the private plane.
