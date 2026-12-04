"""Task Ledger with Double-Factor Optimistic Lock (revision + snapshot) & Idempotent Replay."""

from __future__ import annotations

import json
from typing import Any

from .ast_indexer import (
    check_workspace_freshness,
    collect_inventory,
    compute_policy_digest,
)
from .db import LedgerStore, canonical_json, new_id, sha256_hex, utc_now_iso


class OptimisticConflictError(RuntimeError):
    """Raised on stale revision, drifted source snapshot, or conflicting idempotency payload."""

    def __init__(
        self, code: str, message: str, detail: dict[str, Any] | None = None
    ) -> None:
        self.code = code
        self.detail = detail or {}
        super().__init__(message)


def create_task(
    store: LedgerStore,
    workspace_id: str,
    title: str,
    goal: str,
    issue_number: int = 0,
    acceptance_criteria: list[str] | None = None,
    scope_boundaries: list[str] | None = None,
    actor: str = "operator",
) -> dict[str, Any]:
    with store.read() as conn:
        ws = conn.execute(
            "SELECT * FROM workspaces WHERE id = ?", (workspace_id,)
        ).fetchone()
        if ws is None:
            raise KeyError(f"Workspace not found: {workspace_id}")

    freshness = check_workspace_freshness(store, workspace_id)
    snap = freshness["live_snapshot_digest"] or ws["snapshot_digest"]
    pol = freshness["live_policy_digest"] or ws["policy_digest"]
    task_id = new_id("task")
    now = utc_now_iso()

    with store.write_tx() as conn:
        conn.execute(
            """
            INSERT INTO tasks(
                id, workspace_id, issue_number, title, goal,
                acceptance_criteria_json, scope_boundaries_json,
                status, revision, snapshot_digest, policy_digest,
                has_prepared_patch, agent_claimed_done, pr_published, pr_url,
                owner_reviewed, owner_reviewer, owner_review_note, merged_at,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'open', 1, ?, ?, 0, 0, 0, '', 0, '', '', '', ?, ?)
            """,
            (
                task_id,
                workspace_id,
                issue_number,
                title.strip(),
                goal.strip(),
                json.dumps(acceptance_criteria or [], ensure_ascii=False),
                json.dumps(scope_boundaries or [], ensure_ascii=False),
                snap,
                pol,
                now,
                now,
            ),
        )
        store.record_audit(
            conn,
            "task",
            task_id,
            "task.create",
            {
                "workspace_id": workspace_id,
                "issue_number": issue_number,
                "title": title.strip(),
                "snapshot": snap[:12],
            },
            actor=actor,
        )

    return {"id": task_id, "revision": 1, "snapshot_digest": snap}


def save_checkpoint(
    store: LedgerStore,
    task_id: str,
    *,
    expected_revision: int,
    expected_snapshot: str,
    idempotency_key: str,
    client_name: str = "codex",
    completed: list[str] | None = None,
    remaining: list[str] | None = None,
    decisions: list[str] | None = None,
    blockers: list[str] | None = None,
    next_action: str = "",
    agent_claims: dict[str, Any] | None = None,
    mark_patch_prepared: bool | None = None,
    agent_claimed_done: bool | None = None,
    actor: str = "agent",
) -> dict[str, Any]:
    """Atomically save a cross-session checkpoint under double-factor optimistic locking.

    1. Snapshot is frozen OUTSIDE SQLite before BEGIN IMMEDIATE.
    2. Inside BEGIN IMMEDIATE:
       - Check (task_id, idempotency_key): identical digest -> clean idempotent replay;
         different digest -> 409 conflict.
       - Verify BOTH expected_revision == task.revision AND expected_snapshot == live_snapshot_digest.
       - Bump revision atomically.
    3. Explicitly preserves verified=False and grants_publication_authority=False.
    """
    if not idempotency_key.strip():
        raise ValueError("idempotency_key is required")

    with store.read() as conn:
        task_row = conn.execute(
            "SELECT * FROM tasks WHERE id = ?", (task_id,)
        ).fetchone()
        if task_row is None:
            raise KeyError(f"Task not found: {task_id}")
        ws_row = conn.execute(
            "SELECT * FROM workspaces WHERE id = ?", (task_row["workspace_id"],)
        ).fetchone()

    from pathlib import Path

    live_snapshot, _ = collect_inventory(Path(ws_row["repo_path"]))
    live_policy, _ = compute_policy_digest(
        Path(ws_row["repo_path"]), ws_row["policy_path"] or "AGENTS.md"
    )

    payload = {
        "client_name": client_name,
        "completed": completed or [],
        "remaining": remaining or [],
        "decisions": decisions or [],
        "blockers": blockers or [],
        "next_action": next_action.strip(),
        "agent_claims": agent_claims or {},
        "mark_patch_prepared": mark_patch_prepared,
        "agent_claimed_done": agent_claimed_done,
    }
    request_digest = sha256_hex(canonical_json(payload))
    now = utc_now_iso()

    with store.write_tx() as conn:
        existing_cp = conn.execute(
            "SELECT * FROM checkpoints WHERE task_id = ? AND idempotency_key = ?",
            (task_id, idempotency_key.strip()),
        ).fetchone()
        if existing_cp is not None:
            if existing_cp["request_digest"] != request_digest:
                raise OptimisticConflictError(
                    "idempotency_payload_mismatch",
                    f"幂等键 '{idempotency_key}' 已被不同内容的请求使用，拒绝覆盖。",
                    {
                        "idempotency_key": idempotency_key,
                        "existing_revision": existing_cp["revision"],
                    },
                )
            return {
                "checkpoint_id": existing_cp["id"],
                "task_id": task_id,
                "revision": existing_cp["revision"],
                "snapshot_digest": existing_cp["snapshot_digest"],
                "idempotency_key": idempotency_key.strip(),
                "replayed": True,
                "verified": False,
                "grants_publication_authority": False,
                "created_at": existing_cp["created_at"],
            }

        task = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if task["revision"] != expected_revision:
            raise OptimisticConflictError(
                "stale_revision",
                f"乐观锁冲突：期望版本 v{expected_revision}，但台账当前版本已推进至 v{task['revision']}，请先重新同步上下文。",
                {
                    "expected_revision": expected_revision,
                    "actual_revision": task["revision"],
                },
            )
        if expected_snapshot.strip() != live_snapshot:
            raise OptimisticConflictError(
                "snapshot_drifted",
                f"源码快照已漂移：期望 {expected_snapshot[:12]}，当前磁盘实时快照为 {live_snapshot[:12]}，请先刷新工作区快照。",
                {
                    "expected_snapshot": expected_snapshot,
                    "live_snapshot": live_snapshot,
                },
            )

        new_rev = task["revision"] + 1
        cp_id = new_id("cp")
        conn.execute(
            """
            INSERT INTO checkpoints(
                id, task_id, revision, snapshot_digest, idempotency_key, request_digest,
                client_name, completed_json, remaining_json, decisions_json, blockers_json,
                next_action, agent_claims_json, verified, grants_publication_authority, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?)
            """,
            (
                cp_id,
                task_id,
                new_rev,
                live_snapshot,
                idempotency_key.strip(),
                request_digest,
                client_name,
                json.dumps(payload["completed"], ensure_ascii=False),
                json.dumps(payload["remaining"], ensure_ascii=False),
                json.dumps(payload["decisions"], ensure_ascii=False),
                json.dumps(payload["blockers"], ensure_ascii=False),
                payload["next_action"],
                json.dumps(payload["agent_claims"], ensure_ascii=False),
                now,
            ),
        )

        next_prepared = (
            task["has_prepared_patch"]
            if mark_patch_prepared is None
            else int(bool(mark_patch_prepared))
        )
        next_claimed = (
            task["agent_claimed_done"]
            if agent_claimed_done is None
            else int(bool(agent_claimed_done))
        )
        conn.execute(
            """
            UPDATE tasks
            SET revision = ?, snapshot_digest = ?, policy_digest = ?,
                has_prepared_patch = ?, agent_claimed_done = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                new_rev,
                live_snapshot,
                live_policy,
                next_prepared,
                next_claimed,
                now,
                task_id,
            ),
        )
        store.record_audit(
            conn,
            "checkpoint",
            cp_id,
            "checkpoint.save",
            {
                "task_id": task_id,
                "revision": new_rev,
                "snapshot_digest": live_snapshot[:12],
                "client": client_name,
                "verified": False,
                "grants_publication_authority": False,
            },
            actor=actor,
        )

    return {
        "checkpoint_id": cp_id,
        "task_id": task_id,
        "revision": new_rev,
        "snapshot_digest": live_snapshot,
        "idempotency_key": idempotency_key.strip(),
        "replayed": False,
        "verified": False,
        "grants_publication_authority": False,
        "created_at": now,
    }
