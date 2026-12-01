"""Owner license approvals that promote reviewed candidates into the catalog.

The packaged ``catalog.yaml`` stays the reviewed baseline. Candidates in
``catalog_candidates.yaml`` carry a registry-pinned identity but no license
approval; the owner approves one in the app, which records the approval bound
to that exact digest. The effective catalog is the baseline plus approved
candidates marked verified. Installs still go through the bound plan, registry
re-check and post-install digest verification.
"""

from __future__ import annotations

from time import time

from backend.config.loader import CONFIG_ROOT, load_catalog, load_yaml
from backend.model_management.manifest import (
    LicenseStatus,
    ModelCatalog,
    ModelManifest,
    VerificationStatus,
)
from backend.storage.connection import LocalDatabase

CANDIDATES_PATH = CONFIG_ROOT / "catalog_candidates.yaml"


def load_candidates() -> ModelCatalog:
    if not CANDIDATES_PATH.exists():
        return ModelCatalog(models=())
    return load_yaml(CANDIDATES_PATH, ModelCatalog)


class LicenseApprovals:
    def __init__(self, database: LocalDatabase) -> None:
        self._database = database

    def approved(self) -> dict[str, str]:
        """model_id -> pinned digest the owner approved."""
        with self._database.connect() as connection:
            rows = connection.execute(
                "SELECT model_id, pinned_digest FROM license_approvals"
            ).fetchall()
        return {str(row[0]): str(row[1]) for row in rows}

    def approve(self, manifest: ModelManifest, username: str) -> None:
        if manifest.pinned_digest is None:
            raise ValueError("Candidate has no pinned identity")
        with self._database.write() as connection:
            connection.execute(
                "INSERT OR REPLACE INTO license_approvals "
                "(model_id, pinned_digest, approved_by, approved_at) VALUES (?, ?, ?, ?)",
                (manifest.id, manifest.pinned_digest, username, time()),
            )

    def revoke(self, model_id: str) -> None:
        with self._database.write() as connection:
            connection.execute("DELETE FROM license_approvals WHERE model_id = ?", (model_id,))


def promote(manifest: ModelManifest) -> ModelManifest:
    return ModelManifest.model_validate(
        {
            **manifest.model_dump(mode="json"),
            "license_review": {
                **manifest.license_review.model_dump(mode="json"),
                "status": LicenseStatus.APPROVED.value,
            },
            "verification": VerificationStatus.VERIFIED.value,
        }
    )


def effective_catalog(database: LocalDatabase | None) -> ModelCatalog:
    base = load_catalog()
    if database is None:
        return base
    approvals = LicenseApprovals(database).approved()
    known = {item.id for item in base.models} | {item.runtime_tag for item in base.models}
    extra = tuple(
        promote(item)
        for item in load_candidates().models
        if approvals.get(item.id) == item.pinned_digest
        and item.id not in known
        and item.runtime_tag not in known
    )
    return ModelCatalog.model_validate(
        {**base.model_dump(mode="json"), "models": [*base.model_dump(mode="json")["models"], *(m.model_dump(mode="json") for m in extra)]}
    )
