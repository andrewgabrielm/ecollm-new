"""Persisted cloud choices: chosen model always, API key only on explicit opt-in.

Keys are encrypted with the operating system's per-user secret store before
they touch SQLite. On Windows that is DPAPI (``CryptProtectData``), which binds
the ciphertext to this Windows account; another account or machine cannot
decrypt it. Where no such store is available, remembering a key is refused and
keys stay in process memory only, as before. Plaintext keys never reach disk,
logs or API responses.
"""

from __future__ import annotations

import ctypes
import sys
from dataclasses import dataclass
from time import time

from backend.storage.connection import LocalDatabase

_ENTROPY = b"ecolm-cloud-credential-v1"


class SecretStoreError(RuntimeError):
    """Encryption/decryption failed; never carries the secret."""


def remember_supported() -> bool:
    return sys.platform == "win32"


if sys.platform == "win32":  # pragma: no cover - exercised on Windows only
    from ctypes import wintypes

    class _Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    _crypt32 = ctypes.windll.crypt32
    _kernel32 = ctypes.windll.kernel32
    _UI_FORBIDDEN = 0x1

    def _call(function: object, data: bytes) -> bytes:
        source = ctypes.create_string_buffer(data, len(data))
        entropy = ctypes.create_string_buffer(_ENTROPY, len(_ENTROPY))
        blob_in = _Blob(len(data), ctypes.cast(source, ctypes.POINTER(ctypes.c_char)))
        blob_entropy = _Blob(len(_ENTROPY), ctypes.cast(entropy, ctypes.POINTER(ctypes.c_char)))
        blob_out = _Blob()
        ok = function(  # type: ignore[operator]
            ctypes.byref(blob_in),
            None,
            ctypes.byref(blob_entropy),
            None,
            None,
            _UI_FORBIDDEN,
            ctypes.byref(blob_out),
        )
        if not ok:
            raise SecretStoreError("Operating-system secret store refused the operation")
        try:
            return ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally:
            _kernel32.LocalFree(blob_out.pbData)

    def _protect(data: bytes) -> bytes:
        return _call(_crypt32.CryptProtectData, data)

    def _unprotect(data: bytes) -> bytes:
        return _call(_crypt32.CryptUnprotectData, data)

else:

    def _protect(data: bytes) -> bytes:
        raise SecretStoreError("No operating-system secret store on this platform")

    def _unprotect(data: bytes) -> bytes:
        raise SecretStoreError("No operating-system secret store on this platform")


@dataclass(frozen=True)
class StoredCloudSettings:
    model_id: str
    runtime_model: str | None
    key_remembered: bool

    def __repr__(self) -> str:
        return f"StoredCloudSettings(model_id={self.model_id!r}, key_remembered={self.key_remembered})"


class CloudCredentialStore:
    def __init__(self, database: LocalDatabase) -> None:
        self._database = database

    def _upsert(self, model_id: str, **fields: object) -> None:
        with self._database.write() as connection:
            connection.execute(
                "INSERT OR IGNORE INTO cloud_credentials (model_id, updated_at) VALUES (?, ?)",
                (model_id, time()),
            )
            for column, value in fields.items():
                # Column names come from this module only, never from input.
                assert column in {"runtime_model", "key_blob"}
                connection.execute(
                    f"UPDATE cloud_credentials SET {column} = ?, updated_at = ? WHERE model_id = ?",
                    (value, time(), model_id),
                )

    def save_model(self, model_id: str, runtime_model: str | None) -> None:
        self._upsert(model_id, runtime_model=runtime_model)

    def remember_key(self, model_id: str, api_key: str) -> None:
        self._upsert(model_id, key_blob=_protect(api_key.encode("ascii")))

    def forget_key(self, model_id: str) -> None:
        self._upsert(model_id, key_blob=None)

    def delete(self, model_id: str) -> None:
        with self._database.write() as connection:
            connection.execute("DELETE FROM cloud_credentials WHERE model_id = ?", (model_id,))

    def settings(self) -> dict[str, StoredCloudSettings]:
        with self._database.connect() as connection:
            rows = connection.execute(
                "SELECT model_id, runtime_model, key_blob IS NOT NULL FROM cloud_credentials"
            ).fetchall()
        return {
            str(row[0]): StoredCloudSettings(
                model_id=str(row[0]),
                runtime_model=str(row[1]) if row[1] is not None else None,
                key_remembered=bool(row[2]),
            )
            for row in rows
        }

    def load_key(self, model_id: str) -> str | None:
        with self._database.connect() as connection:
            row = connection.execute(
                "SELECT key_blob FROM cloud_credentials WHERE model_id = ?", (model_id,)
            ).fetchone()
        if row is None or row[0] is None:
            return None
        try:
            return _unprotect(bytes(row[0])).decode("ascii")
        except (SecretStoreError, UnicodeDecodeError, OSError):
            # Undecryptable (another Windows account, corrupted row): treat as
            # absent so the owner is asked for the key again.
            return None


def protect_secret(data: bytes) -> bytes:
    """Encrypt with the OS per-user secret store (raises SecretStoreError if absent)."""
    return _protect(data)


def unprotect_secret(data: bytes) -> bytes:
    return _unprotect(data)
