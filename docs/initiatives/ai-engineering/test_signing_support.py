"""Disposable Ed25519 test keys for the signed-authorization tests. Never a real key."""
from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

import owner_authorization as auth
import owner_sign


class Keys:
    def __init__(self, *names: str, passphrase: str = ""):
        self._dir = tempfile.TemporaryDirectory()
        self.root = Path(self._dir.name)
        for name in names:
            self.add(name, passphrase)

    def add(self, name: str, passphrase: str = "") -> Path:
        path = self.root / name
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", passphrase, "-C", name,
                        "-f", str(path)], check=True, capture_output=True)
        return path

    def path(self, name: str) -> Path:
        return self.root / name

    def line(self, name: str) -> str:
        kind, blob = (self.root / (name + ".pub")).read_text().split()[:2]
        return f"{auth.PRINCIPAL} {kind} {blob}"

    def sign(self, name: str, envelope: str) -> str:
        return owner_sign.sign_bytes(envelope, self.path(name))

    def close(self) -> None:
        self._dir.cleanup()
