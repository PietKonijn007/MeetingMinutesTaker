"""Optional at-rest encryption for meeting data files."""

from __future__ import annotations

import logging
import os
from pathlib import Path

from meeting_minutes.config import EncryptionKeyError, SecurityConfig

logger = logging.getLogger(__name__)

_MAGIC = b"gAAAAA"  # How every Fernet token starts


def get_fernet(key: str):
    """Get a Fernet cipher from a key string."""
    try:
        from cryptography.fernet import Fernet

        return Fernet(key.encode() if isinstance(key, str) else key)
    except ImportError:
        raise RuntimeError(
            "cryptography package not installed. Run: pip install cryptography"
        )


def encrypt_file(file_path: Path, key: str) -> None:
    """Encrypt a file in-place using Fernet."""
    if not key:
        return
    f = get_fernet(key)
    data = file_path.read_bytes()
    encrypted = f.encrypt(data)
    file_path.write_bytes(encrypted)
    logger.debug("Encrypted: %s", file_path.name)


def decrypt_file(file_path: Path, key: str) -> bytes:
    """The contents of a file, decrypted when it is encrypted.

    Files written before encryption was turned on are returned as they are.
    Raises EncryptionKeyError when ``key`` can't open an encrypted file, so
    encrypted bytes are never taken for the contents.
    """
    data = file_path.read_bytes()
    if not data.startswith(_MAGIC):
        return data
    if not key:
        raise EncryptionKeyError(
            f"{file_path.name} is encrypted, but no encryption key is set. Set the "
            "key it was encrypted with as MM_ENCRYPTION_KEY."
        )
    from cryptography.fernet import InvalidToken

    try:
        return get_fernet(key).decrypt(data)
    except (InvalidToken, ValueError) as exc:
        raise EncryptionKeyError(
            f"{file_path.name} can't be opened with the current encryption key. "
            "It is damaged or was encrypted with another key; if you replaced the "
            "key, set the old one again."
        ) from exc


def decrypt_file_text(file_path: Path, key: str, encoding: str = "utf-8") -> str:
    """Like :func:`decrypt_file`, as text."""
    return decrypt_file(file_path, key).decode(encoding)


def replace_file_text(file_path: Path, text: str, security: SecurityConfig) -> None:
    """Write ``text``, encrypted when encryption is on or the file already was.

    The file is swapped in one step: if anything fails, the old one is intact,
    and a readable version never touches the disk when it should be encrypted.
    """
    key = security.active_encryption_key()
    if not key and file_path.exists() and is_encrypted(file_path):
        key = security.encryption_key
    data = text.encode("utf-8")
    if key:
        data = get_fernet(key).encrypt(data)
    partial = file_path.with_name(file_path.name + ".tmp")
    try:
        partial.write_bytes(data)
        os.replace(partial, file_path)
    finally:
        partial.unlink(missing_ok=True)


def is_encrypted(file_path: Path) -> bool:
    """Check if a file appears to be Fernet-encrypted (starts with gAAAAA)."""
    try:
        with open(file_path, "rb") as f:
            return f.read(len(_MAGIC)) == _MAGIC
    except OSError:
        return False
