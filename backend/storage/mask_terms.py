"""Per-account "always mask" word lists.

These words are exactly what the owner considers sensitive, so they are stored
the same way as remembered cloud keys: encrypted with the OS per-user secret
store (Windows DPAPI) before reaching SQLite. Where no such store exists the
list is kept in process memory only and must be re-entered after a restart.
"""

from __future__ import annotations

import json
from time import time
from uuid import UUID

from backend.privacy.custom_terms import normalise_terms
from backend.storage.cloud_credentials import (
    SecretStoreError,
    protect_secret,
    remember_supported,
    unprotect_secret,
)
from backend.storage.connection import LocalDatabase


class MaskTermStore:
    def __init__(self, database: LocalDatabase) -> None:
        self._database = database
        self._memory: dict[str, tuple[str, ...]] = {}

    def __repr__(self) -> str:
        return "MaskTermStore(<redacted>)"

    @property
    def persisted(self) -> bool:
        return remember_supported()

    def load(self, user_id: UUID) -> tuple[str, ...]:
        key = str(user_id)
        if key in self._memory:
            return self._memory[key]
        if not self.persisted:
            return ()
        with self._database.connect() as connection:
            row = connection.execute(
                "SELECT terms_blob FROM user_mask_terms WHERE user_id = ?", (key,)
            ).fetchone()
        terms: tuple[str, ...] = ()
        if row is not None:
            try:
                terms = normalise_terms(json.loads(unprotect_secret(bytes(row[0])).decode("utf-8")))
            except (SecretStoreError, ValueError, OSError, UnicodeDecodeError):
                # Undecryptable (another Windows account, corrupted row): treat as
                # empty rather than failing every chat for this account.
                terms = ()
        self._memory[key] = terms
        return terms

    def save(self, user_id: UUID, values: list[str] | tuple[str, ...]) -> tuple[str, ...]:
        terms = normalise_terms(values)
        key = str(user_id)
        if self.persisted:
            with self._database.write() as connection:
                if terms:
                    blob = protect_secret(json.dumps(list(terms)).encode("utf-8"))
                    connection.execute(
                        "INSERT OR REPLACE INTO user_mask_terms (user_id, terms_blob, updated_at) "
                        "VALUES (?, ?, ?)",
                        (key, blob, time()),
                    )
                else:
                    connection.execute("DELETE FROM user_mask_terms WHERE user_id = ?", (key,))
        self._memory[key] = terms
        return terms
