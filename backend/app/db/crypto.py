from __future__ import annotations

import os
from pathlib import Path

from cryptography.fernet import Fernet


class SecretBox:
    """Local Fernet symmetric encryption backed by a 0600-permission key file."""

    def __init__(self, key_file: Path) -> None:
        self.key_file = Path(key_file)
        key = self._load_or_create_key()
        self._fernet = Fernet(key)

    def _load_or_create_key(self) -> bytes:
        self.key_file.parent.mkdir(parents=True, exist_ok=True)
        if not self.key_file.exists():
            key = Fernet.generate_key()
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            try:
                fd = os.open(self.key_file, flags, 0o600)
                try:
                    os.write(fd, key)
                finally:
                    os.close(fd)
                os.chmod(self.key_file, 0o600)
                return key
            except FileExistsError:
                pass

        key = self.key_file.read_bytes().strip()
        os.chmod(self.key_file, 0o600)
        return key

    def encrypt(self, plaintext: str) -> str:
        if not plaintext:
            return ""
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode("ascii")

    def decrypt(self, ciphertext: str) -> str:
        if not ciphertext:
            return ""
        return self._fernet.decrypt(ciphertext.encode("ascii")).decode("utf-8")


def mask_api_key(plaintext: str) -> str:
    """Mask an API key for safe display without exposing secret material."""
    if not plaintext:
        return ""
    if len(plaintext) <= 8:
        return "****"
    return f"{plaintext[:4]}***{plaintext[-4:]}"
