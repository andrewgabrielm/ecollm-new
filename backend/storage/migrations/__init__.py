"""Trusted immutable schema source; no migration paths are accepted from users."""

import json
from dataclasses import dataclass
from hashlib import sha256


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    statements: tuple[str, ...]

    @property
    def checksum(self) -> str:
        encoded = json.dumps(
            [self.version, self.name, self.statements],
            ensure_ascii=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return sha256(encoded).hexdigest()


MIGRATIONS = (
    Migration(
        version=1,
        name="storage_metadata",
        statements=(
            "CREATE TABLE schema_metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
            "INSERT INTO schema_metadata (key, value) VALUES ('storage_schema', '1')",
        ),
    ),
    Migration(
        version=2,
        name="exact_cache_and_preferences",
        statements=(
            "CREATE TABLE exact_cache ("
            "cache_key TEXT PRIMARY KEY, "
            "answer TEXT NOT NULL, "
            "model_id TEXT NOT NULL, "
            "model_version TEXT NOT NULL, "
            "task TEXT NOT NULL, "
            "created_at REAL NOT NULL)",
            "CREATE INDEX idx_exact_cache_created ON exact_cache (created_at)",
            "CREATE TABLE preferences ("
            "profile_id TEXT PRIMARY KEY, "
            "data TEXT NOT NULL, "
            "updated_at REAL NOT NULL)",
        ),
    ),
    Migration(
        version=3,
        name="benchmark_observations",
        statements=(
            "CREATE TABLE observations ("
            "run_id TEXT NOT NULL, "
            "task_id TEXT NOT NULL, "
            "model_id TEXT NOT NULL, "
            "model_version TEXT NOT NULL, "
            "split TEXT NOT NULL, "
            "task_category TEXT NOT NULL, "
            "schema_version TEXT NOT NULL, "
            "feature_hash TEXT NOT NULL, "
            "status TEXT NOT NULL, "
            "error_code TEXT, "
            "quality REAL, "
            "format_valid INTEGER, "
            "input_tokens INTEGER, "
            "output_tokens INTEGER, "
            "total_ms REAL, "
            "privacy_ms REAL, "
            "routing_ms REAL, "
            "generation_ms REAL, "
            "inspection_ms REAL, "
            "load_ms REAL, "
            "prompt_ms REAL, "
            "resident INTEGER, "
            "policy_version TEXT NOT NULL, "
            "mock INTEGER NOT NULL, "
            "created_at REAL NOT NULL, "
            "PRIMARY KEY (run_id, task_id, model_id, model_version))",
            "CREATE INDEX idx_observations_run ON observations (run_id)",
            "CREATE INDEX idx_observations_task_model "
            "ON observations (task_id, model_id, model_version)",
        ),
    ),
    Migration(
        version=4,
        name="observation_features",
        statements=("ALTER TABLE observations ADD COLUMN features_json TEXT",),
    ),
    Migration(
        version=5,
        name="telemetry_records",
        statements=(
            "CREATE TABLE telemetry ("
            "schema_version TEXT NOT NULL, "
            "request_id TEXT NOT NULL, "
            "created_at REAL NOT NULL, "
            "task TEXT NOT NULL, "
            "route TEXT NOT NULL, "
            "reason TEXT NOT NULL, "
            "model_id TEXT, "
            "model_version TEXT, "
            "router_type TEXT NOT NULL, "
            "router_version TEXT NOT NULL, "
            "outcome TEXT NOT NULL, "
            "error_code TEXT, "
            "cache_status TEXT NOT NULL, "
            "total_ms REAL, "
            "privacy_ms REAL, "
            "routing_ms REAL, "
            "generation_ms REAL, "
            "input_tokens INTEGER, "
            "output_tokens INTEGER, "
            "pii_type_counts_json TEXT NOT NULL, "
            "mock INTEGER NOT NULL, "
            "policy_version TEXT NOT NULL, "
            "PRIMARY KEY (request_id))",
            "CREATE INDEX idx_telemetry_created ON telemetry (created_at)",
        ),
    ),
    Migration(
        version=6,
        name="saved_conversations",
        statements=(
            # Opt-in chat history. This is the one place raw prompts and answers
            # are written to disk, so it is gated on workload_persistence_enabled
            # and nothing else reads these tables. Turning the preference off
            # deletes every row.
            "CREATE TABLE conversations ("
            "id TEXT NOT NULL, "
            "title TEXT NOT NULL, "
            "created_at REAL NOT NULL, "
            "updated_at REAL NOT NULL, "
            "PRIMARY KEY (id))",
            "CREATE INDEX idx_conversations_updated ON conversations (updated_at)",
            "CREATE TABLE conversation_messages ("
            "conversation_id TEXT NOT NULL, "
            "position INTEGER NOT NULL, "
            "role TEXT NOT NULL CHECK (role IN ('user', 'assistant')), "
            "content TEXT NOT NULL, "
            "model_id TEXT, "
            "created_at REAL NOT NULL, "
            "PRIMARY KEY (conversation_id, position), "
            "FOREIGN KEY (conversation_id) REFERENCES conversations (id) ON DELETE CASCADE)",
        ),
    ),
    Migration(
        version=7,
        name="owner_cloud_destinations",
        statements=(
            # Owner-added cloud destinations. Endpoints are validated against the
            # same rules as the packaged ones before a row is written; API keys
            # are never stored here and stay in process memory.
            "CREATE TABLE owner_cloud_destinations ("
            "model_id TEXT NOT NULL, "
            "display_name TEXT NOT NULL, "
            "endpoint TEXT NOT NULL, "
            "health_endpoint TEXT, "
            "created_at REAL NOT NULL, "
            "PRIMARY KEY (model_id))",
        ),
    ),
    Migration(
        version=8,
        name="cloud_runtime_model_and_auth_sessions",
        statements=(
            "ALTER TABLE owner_cloud_destinations ADD COLUMN runtime_model TEXT",
            "CREATE TABLE users ("
            "user_id TEXT NOT NULL, "
            "username TEXT NOT NULL UNIQUE, "
            "password_hash TEXT NOT NULL, "
            "created_at REAL NOT NULL, "
            "PRIMARY KEY (user_id))",
            "CREATE TABLE sessions ("
            "session_id TEXT NOT NULL, "
            "user_id TEXT NOT NULL, "
            "token_hash TEXT NOT NULL UNIQUE, "
            "expires_at REAL NOT NULL, "
            "created_at REAL NOT NULL, "
            "PRIMARY KEY (session_id), "
            "FOREIGN KEY (user_id) REFERENCES users (user_id) ON DELETE CASCADE)",
            "CREATE INDEX idx_sessions_user ON sessions (user_id)",
            "CREATE INDEX idx_sessions_expires ON sessions (expires_at)",
        ),
    ),
    Migration(
        version=9,
        name="per_user_conversations_and_workspace_state",
        statements=(
            # Owner column: NULL marks rows saved before accounts existed. They
            # are claimed by the first account registered, never shared.
            "ALTER TABLE conversations ADD COLUMN user_id TEXT",
            "CREATE INDEX idx_conversations_user ON conversations (user_id, updated_at)",
            # Workspace choices only (mode, scope, task hint, last conversation
            # id). No prompt or answer text is ever written here.
            "CREATE TABLE user_state ("
            "user_id TEXT NOT NULL, "
            "state_json TEXT NOT NULL, "
            "updated_at REAL NOT NULL, "
            "PRIMARY KEY (user_id), "
            "FOREIGN KEY (user_id) REFERENCES users (user_id) ON DELETE CASCADE)",
        ),
    ),
    Migration(
        version=10,
        name="cloud_credentials_user_scoping_benchmarks_and_license_approvals",
        statements=(
            # Owner-chosen model per destination survives restarts. The key is
            # stored only on explicit opt-in, encrypted with the OS user store
            # (Windows DPAPI); a NULL blob means "session only".
            "CREATE TABLE cloud_credentials ("
            "model_id TEXT NOT NULL, "
            "runtime_model TEXT, "
            "key_blob BLOB, "
            "updated_at REAL NOT NULL, "
            "PRIMARY KEY (model_id))",
            "ALTER TABLE telemetry ADD COLUMN user_id TEXT",
            "CREATE INDEX idx_telemetry_user ON telemetry (user_id, created_at)",
            # Local measurements only: timings and token rates, never text.
            "CREATE TABLE model_benchmarks ("
            "model_id TEXT NOT NULL, "
            "model_version TEXT NOT NULL, "
            "measured_at REAL NOT NULL, "
            "runs INTEGER NOT NULL, "
            "median_total_ms REAL, "
            "output_tokens_per_second REAL, "
            "load_ms REAL, "
            "PRIMARY KEY (model_id))",
            # Owner sign-off for a candidate's license, bound to its digest.
            "CREATE TABLE license_approvals ("
            "model_id TEXT NOT NULL, "
            "pinned_digest TEXT NOT NULL, "
            "approved_by TEXT NOT NULL, "
            "approved_at REAL NOT NULL, "
            "PRIMARY KEY (model_id))",
        ),
    ),
    Migration(
        version=11,
        name="per_account_mask_terms",
        statements=(
            # Owner-chosen words to always mask. Encrypted with the OS per-user
            # secret store before storage; never plaintext on disk.
            "CREATE TABLE user_mask_terms ("
            "user_id TEXT NOT NULL, "
            "terms_blob BLOB NOT NULL, "
            "updated_at REAL NOT NULL, "
            "PRIMARY KEY (user_id), "
            "FOREIGN KEY (user_id) REFERENCES users (user_id) ON DELETE CASCADE)",
        ),
    ),
)
