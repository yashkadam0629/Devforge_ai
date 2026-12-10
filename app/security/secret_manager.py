"""Encryption for secrets saved through the Settings UI (API keys).

Keys from the environment are never written to the database. Keys entered in the UI are
Fernet-encrypted at rest and only ever returned to the browser as a mask like `sk-…a1B2`.
"""
from __future__ import annotations

import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from app.utils.exceptions import DevForgeError


class SecretManager:
    def __init__(self, key_file: Path, env_key: str | None = None):
        key = env_key or os.environ.get("DEVFORGE_SECRET_KEY")
        if not key:
            key_file = Path(key_file)
            if key_file.exists():
                key = key_file.read_text(encoding="utf-8").strip()
            else:
                key = Fernet.generate_key().decode()
                key_file.write_text(key, encoding="utf-8")
                try:
                    key_file.chmod(0o600)
                except OSError:  # pragma: no cover - Windows
                    pass
        self._fernet = Fernet(key.encode() if isinstance(key, str) else key)

    def encrypt(self, plaintext: str) -> str:
        return self._fernet.encrypt(plaintext.encode()).decode()

    def decrypt(self, token: str) -> str:
        try:
            return self._fernet.decrypt(token.encode()).decode()
        except InvalidToken as exc:
            raise DevForgeError("Stored secret could not be decrypted (secret key changed?)") from exc


def mask_secret(value: str | None) -> str | None:
    if not value:
        return None
    if len(value) <= 8:
        return "•" * len(value)
    return f"{value[:3]}…{value[-4:]}"
