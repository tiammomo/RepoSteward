"""SQLite WAL Ledger with BEGIN IMMEDIATE transactions, leases, and append-only audit logs."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import sqlite3
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 3


def safe_git_env() -> dict[str, str]:
    """Isolated git env that avoids unreadable host-global ~/.gitconfig includes while respecting repo .git/config."""
    env = dict(os.environ)
    env["GIT_CONFIG_GLOBAL"] = "/dev/null"
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    return env


def utc_now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def sha256_hex(data: str | bytes) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def new_id(prefix: str = "") -> str:
    raw = uuid.uuid4().hex[:16]
    return f"{prefix}_{raw}" if prefix else raw


SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS workspaces (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    repo_path TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL DEFAULT '',
    git_branch TEXT NOT NULL DEFAULT '',
    head_commit TEXT NOT NULL DEFAULT '',
    snapshot_digest TEXT NOT NULL DEFAULT '',
    policy_path TEXT NOT NULL DEFAULT 'AGENTS.md',
    policy_digest TEXT NOT NULL DEFAULT '',
    file_count INTEGER NOT NULL DEFAULT 0,
    symbol_count INTEGER NOT NULL DEFAULT 0,
    scope_digest TEXT NOT NULL DEFAULT '',
    last_scanned_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS code_symbols (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    file_path TEXT NOT NULL,
    symbol_name TEXT NOT NULL,
    symbol_kind TEXT NOT NULL,
    start_line INTEGER NOT NULL,
    end_line INTEGER NOT NULL,
    signature TEXT NOT NULL DEFAULT '',
    docstring TEXT NOT NULL DEFAULT '',
    content_sha256 TEXT NOT NULL,
    evidence_id TEXT NOT NULL,
    snapshot_digest TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_code_symbols_ws ON code_symbols(workspace_id, file_path);
CREATE INDEX IF NOT EXISTS idx_code_symbols_evidence ON code_symbols(workspace_id, evidence_id);

CREATE TABLE IF NOT EXISTS workspace_files (
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    file_path TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    line_count INTEGER NOT NULL,
    language TEXT NOT NULL DEFAULT 'text',
    PRIMARY KEY (workspace_id, file_path)
);

CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    issue_number INTEGER NOT NULL DEFAULT 0,
    title TEXT NOT NULL,
    goal TEXT NOT NULL DEFAULT '',
    acceptance_criteria_json TEXT NOT NULL DEFAULT '[]',
    scope_boundaries_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'open',
    revision INTEGER NOT NULL DEFAULT 1,
    snapshot_digest TEXT NOT NULL DEFAULT '',
    policy_digest TEXT NOT NULL DEFAULT '',
    has_prepared_patch INTEGER NOT NULL DEFAULT 0,
    agent_claimed_done INTEGER NOT NULL DEFAULT 0,
    pr_published INTEGER NOT NULL DEFAULT 0,
    pr_url TEXT NOT NULL DEFAULT '',
    owner_reviewed INTEGER NOT NULL DEFAULT 0,
    owner_reviewer TEXT NOT NULL DEFAULT '',
    owner_review_note TEXT NOT NULL DEFAULT '',
    merged_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tasks_ws ON tasks(workspace_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS checkpoints (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL,
    snapshot_digest TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    request_digest TEXT NOT NULL,
    client_name TEXT NOT NULL DEFAULT 'codex',
    completed_json TEXT NOT NULL DEFAULT '[]',
    remaining_json TEXT NOT NULL DEFAULT '[]',
    decisions_json TEXT NOT NULL DEFAULT '[]',
    blockers_json TEXT NOT NULL DEFAULT '[]',
    next_action TEXT NOT NULL DEFAULT '',
    agent_claims_json TEXT NOT NULL DEFAULT '{}',
    verified INTEGER NOT NULL DEFAULT 0,
    grants_publication_authority INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    UNIQUE (task_id, idempotency_key)
);
CREATE INDEX IF NOT EXISTS idx_checkpoints_task ON checkpoints(task_id, revision DESC);

CREATE TABLE IF NOT EXISTS verification_profiles (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    command_json TEXT NOT NULL,
    timeout_seconds INTEGER NOT NULL DEFAULT 60,
    profile_digest TEXT NOT NULL,
    read_only_sandbox INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (workspace_id, name)
);

CREATE TABLE IF NOT EXISTS verification_runs (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    profile_id TEXT NOT NULL REFERENCES verification_profiles(id) ON DELETE CASCADE,
    profile_name TEXT NOT NULL,
    profile_digest TEXT NOT NULL,
    source_snapshot_digest TEXT NOT NULL,
    evidence_id TEXT NOT NULL,
    status TEXT NOT NULL,
    exit_code INTEGER NOT NULL,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    stdout TEXT NOT NULL DEFAULT '',
    stderr TEXT NOT NULL DEFAULT '',
    sandbox_mode TEXT NOT NULL DEFAULT 'isolated_temp_copy',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_verifications_task ON verification_runs(task_id, created_at DESC);

CREATE TABLE IF NOT EXISTS handoff_packs (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    client_name TEXT NOT NULL,
    token_budget INTEGER NOT NULL,
    tokens_used INTEGER NOT NULL,
    pack_digest TEXT NOT NULL,
    included_count INTEGER NOT NULL,
    omitted_count INTEGER NOT NULL,
    payload_json TEXT NOT NULL,
    acknowledged_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_handoffs_task ON handoff_packs(task_id, created_at DESC);

CREATE TABLE IF NOT EXISTS run_leases (
    lease_key TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    acquired_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    action TEXT NOT NULL,
    actor TEXT NOT NULL DEFAULT 'control-plane',
    detail_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_logs(created_at DESC, id DESC);

CREATE TABLE IF NOT EXISTS issues (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    external_number INTEGER NOT NULL,
    source TEXT NOT NULL DEFAULT 'local',
    title TEXT NOT NULL,
    body TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'open',
    category TEXT NOT NULL DEFAULT 'bug',
    priority TEXT NOT NULL DEFAULT 'P1',
    labels_json TEXT NOT NULL DEFAULT '[]',
    affected_files_json TEXT NOT NULL DEFAULT '[]',
    triage_status TEXT NOT NULL DEFAULT 'untriaged',
    triage_summary TEXT NOT NULL DEFAULT '',
    duplicate_of INTEGER NOT NULL DEFAULT 0,
    reviewed_by TEXT NOT NULL DEFAULT '',
    linked_task_id TEXT NOT NULL DEFAULT '',
    external_url TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (workspace_id, external_number)
);
CREATE INDEX IF NOT EXISTS idx_issues_ws ON issues(workspace_id, triage_status, external_number DESC);

CREATE TABLE IF NOT EXISTS iteration_runs (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    engine TEXT NOT NULL DEFAULT 'deterministic',
    model_name TEXT NOT NULL DEFAULT '',
    max_iterations INTEGER NOT NULL DEFAULT 3,
    current_iteration INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'running',
    branch_name TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    steps_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    finished_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_iterations_task ON iteration_runs(task_id, created_at DESC);

CREATE TABLE IF NOT EXISTS pull_requests (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    issue_number INTEGER NOT NULL DEFAULT 0,
    mode TEXT NOT NULL DEFAULT 'local_git',
    pr_number INTEGER NOT NULL DEFAULT 0,
    title TEXT NOT NULL,
    body_markdown TEXT NOT NULL DEFAULT '',
    base_branch TEXT NOT NULL DEFAULT 'main',
    head_branch TEXT NOT NULL DEFAULT '',
    commit_sha TEXT NOT NULL DEFAULT '',
    pr_url TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'open',
    verification_evidence_id TEXT NOT NULL DEFAULT '',
    snapshot_digest TEXT NOT NULL DEFAULT '',
    diff_stat TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    merged_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_prs_task ON pull_requests(task_id, created_at DESC);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);
"""


class LedgerStore:
    """Authoritative SQLite WAL store with explicit read/write separation & atomic transactions."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path).resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self, *, read_only: bool = False) -> sqlite3.Connection:
        if read_only:
            uri = f"file:{self.db_path}?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=15.0, check_same_thread=False)
        else:
            conn = sqlite3.connect(
                str(self.db_path),
                timeout=15.0,
                isolation_level=None,
                check_same_thread=False,
            )
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA synchronous = NORMAL;")
            conn.execute("PRAGMA busy_timeout = 10000;")
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        conn = self._connect(read_only=False)
        try:
            conn.executescript(SCHEMA_SQL)
            conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES('schema_version', ?)",
                (str(SCHEMA_VERSION),),
            )
        finally:
            conn.close()

    @contextlib.contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect(read_only=True)
        try:
            yield conn
        finally:
            conn.close()

    @contextlib.contextmanager
    def write_tx(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect(read_only=False)
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.execute("COMMIT")
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def record_audit(
        self,
        conn: sqlite3.Connection,
        entity_type: str,
        entity_id: str,
        action: str,
        detail: dict[str, Any] | None = None,
        actor: str = "operator",
    ) -> None:
        conn.execute(
            """
            INSERT INTO audit_logs(entity_type, entity_id, action, actor, detail_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                entity_type,
                entity_id,
                action,
                actor,
                json.dumps(detail or {}, ensure_ascii=False),
                utc_now_iso(),
            ),
        )

    @contextlib.contextmanager
    def acquire_lease(
        self, lease_key: str, owner: str = "control-plane", ttl_seconds: int = 120
    ) -> Iterator[None]:
        now = datetime.now(UTC)
        now_iso = now.replace(microsecond=0).isoformat().replace("+00:00", "Z")
        exp_iso = (
            (now + timedelta(seconds=ttl_seconds))
            .replace(microsecond=0)
            .isoformat()
            .replace("+00:00", "Z")
        )
        with self.write_tx() as conn:
            conn.execute(
                "DELETE FROM run_leases WHERE lease_key = ? AND expires_at <= ?",
                (lease_key, now_iso),
            )
            existing = conn.execute(
                "SELECT owner, expires_at FROM run_leases WHERE lease_key = ?",
                (lease_key,),
            ).fetchone()
            if existing is not None:
                raise RuntimeError(
                    f"Lease busy for {lease_key} (held by {existing['owner']} until {existing['expires_at']})"
                )
            conn.execute(
                "INSERT INTO run_leases(lease_key, owner, acquired_at, expires_at) VALUES (?, ?, ?, ?)",
                (lease_key, owner, now_iso, exp_iso),
            )
        try:
            yield
        finally:
            with self.write_tx() as conn:
                conn.execute(
                    "DELETE FROM run_leases WHERE lease_key = ? AND owner = ?",
                    (lease_key, owner),
                )

    def get_settings(self, *, mask_secrets: bool = True) -> dict[str, Any]:
        defaults = {
            "llm_base_url": "https://api.openai.com/v1",
            "llm_api_key": "",
            "llm_model": "gpt-4o-mini",
            "github_token": "",
            "default_reviewer": "tiammomo",
        }
        with self.read() as conn:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
        for r in rows:
            defaults[r["key"]] = r["value"]

        if not mask_secrets:
            return defaults

        def _mask(val: str) -> str:
            if not val:
                return ""
            if len(val) <= 8:
                return "****"
            return val[:4] + "****" + val[-4:]

        return {
            "llm_base_url": defaults["llm_base_url"],
            "llm_model": defaults["llm_model"],
            "default_reviewer": defaults["default_reviewer"],
            "llm_api_key_set": bool(defaults["llm_api_key"]),
            "llm_api_key_masked": _mask(defaults["llm_api_key"]),
            "github_token_set": bool(defaults["github_token"]),
            "github_token_masked": _mask(defaults["github_token"]),
        }

    def update_settings(
        self, updates: dict[str, str], actor: str = "operator"
    ) -> dict[str, Any]:
        allowed = {
            "llm_base_url",
            "llm_api_key",
            "llm_model",
            "github_token",
            "default_reviewer",
        }
        now = utc_now_iso()
        changed_keys = []
        with self.write_tx() as conn:
            for k, v in updates.items():
                if k not in allowed:
                    continue
                val = str(v).strip()
                # Preserve existing secret if UI sent empty string on secret field unless explicitly cleared
                if k in {"llm_api_key", "github_token"} and val == "__KEEP__":
                    continue
                conn.execute(
                    "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES (?, ?, ?)",
                    (k, val, now),
                )
                changed_keys.append(k)
            if changed_keys:
                self.record_audit(
                    conn,
                    "settings",
                    "global",
                    "settings.update",
                    {"keys": changed_keys},
                    actor=actor,
                )
        return self.get_settings(mask_secrets=True)
