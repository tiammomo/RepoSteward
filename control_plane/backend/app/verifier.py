"""Trusted Isolated Sandbox Verifier & Stale-on-Diff Evidence Engine."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from .ast_indexer import IGNORED_DIRS, collect_inventory
from .db import LedgerStore, canonical_json, new_id, sha256_hex, utc_now_iso


def compute_profile_digest(
    name: str, command: list[str], timeout_seconds: int, read_only_sandbox: bool
) -> str:
    return sha256_hex(
        canonical_json(
            {
                "name": name,
                "command": command,
                "timeout_seconds": timeout_seconds,
                "read_only_sandbox": read_only_sandbox,
            }
        )
    )


def register_verification_profile(
    store: LedgerStore,
    workspace_id: str,
    *,
    name: str,
    description: str,
    command: list[str],
    timeout_seconds: int = 45,
    read_only_sandbox: bool = True,
    actor: str = "operator",
) -> dict[str, Any]:
    """Register or update a trusted, operator-approved verification profile."""
    if not name.strip() or not command:
        raise ValueError("Profile name and command argv are required")
    digest = compute_profile_digest(
        name.strip(), command, timeout_seconds, read_only_sandbox
    )
    now = utc_now_iso()

    with store.write_tx() as conn:
        existing = conn.execute(
            "SELECT id FROM verification_profiles WHERE workspace_id = ? AND name = ?",
            (workspace_id, name.strip()),
        ).fetchone()
        if existing:
            prof_id = existing["id"]
            conn.execute(
                """
                UPDATE verification_profiles
                SET description = ?, command_json = ?, timeout_seconds = ?,
                    profile_digest = ?, read_only_sandbox = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    description,
                    json.dumps(command),
                    timeout_seconds,
                    digest,
                    int(read_only_sandbox),
                    now,
                    prof_id,
                ),
            )
        else:
            prof_id = new_id("prof")
            conn.execute(
                """
                INSERT INTO verification_profiles(
                    id, workspace_id, name, description, command_json,
                    timeout_seconds, profile_digest, read_only_sandbox, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    prof_id,
                    workspace_id,
                    name.strip(),
                    description,
                    json.dumps(command),
                    timeout_seconds,
                    digest,
                    int(read_only_sandbox),
                    now,
                    now,
                ),
            )
        store.record_audit(
            conn,
            "verification_profile",
            prof_id,
            "profile.register",
            {
                "workspace_id": workspace_id,
                "name": name.strip(),
                "profile_digest": digest[:12],
            },
            actor=actor,
        )

    return {
        "id": prof_id,
        "name": name.strip(),
        "profile_digest": digest,
        "command": command,
    }


def evaluate_evidence_applicability(
    evidence: dict[str, Any] | None,
    *,
    current_snapshot_digest: str,
    current_profile_digest: str,
) -> dict[str, Any]:
    """Stale-on-Diff evaluator: 1-byte source or profile drift immediately invalidates prior pass."""
    if evidence is None:
        return {
            "has_evidence": False,
            "applicable": False,
            "freshness": "missing",
            "status": "not_verified",
            "allows_publish": False,
            "allows_merge": False,
            "reason": "尚无独立沙箱验证回执。",
        }

    if evidence["source_snapshot_digest"] != current_snapshot_digest:
        return {
            "has_evidence": True,
            "applicable": False,
            "freshness": "stale_source_changed",
            "status": evidence["status"],
            "allows_publish": False,
            "allows_merge": False,
            "reason": f"源码快照已变更（证据绑定 {evidence['source_snapshot_digest'][:12]}，当前磁盘 {current_snapshot_digest[:12]}），旧验证已自动失效。",
        }

    if current_profile_digest and evidence["profile_digest"] != current_profile_digest:
        return {
            "has_evidence": True,
            "applicable": False,
            "freshness": "stale_profile_changed",
            "status": evidence["status"],
            "allows_publish": False,
            "allows_merge": False,
            "reason": "验证 Profile 命令或配置已变更，需要重新执行独立验证。",
        }

    passed = evidence["status"] == "passed" and int(evidence["exit_code"]) == 0
    return {
        "has_evidence": True,
        "applicable": True,
        "freshness": "current",
        "status": evidence["status"],
        "allows_publish": passed,
        "allows_merge": passed,
        "reason": "独立验证通过且与当前源码及配置快照完全一致。"
        if passed
        else f"独立验证未通过（exit_code={evidence['exit_code']}）。",
    }


def _copy_to_isolated_sandbox(src_root: Path, dst_root: Path) -> None:
    def _ignore(_dir: str, names: list[str]) -> set[str]:
        return {n for n in names if n in IGNORED_DIRS or n.startswith(".")}

    shutil.copytree(
        src_root, dst_root, ignore=_ignore, symlinks=False, dirs_exist_ok=True
    )


def run_isolated_verification(
    store: LedgerStore,
    task_id: str,
    profile_name: str,
    actor: str = "operator",
) -> dict[str, Any]:
    """Execute a pre-registered VerificationProfile inside a fresh isolated temp sandbox.

    Anti-TOCTOU invariant:
    1. Acquire workspace lease.
    2. Compute source snapshot BEFORE copy.
    3. Copy clean source tree into isolated temp directory.
    4. Recompute BOTH sandbox snapshot and live source snapshot AFTER copy to guarantee exact parity.
    5. Run allowlisted profile argv (never shell=True, never arbitrary agent command) with timeout.
    6. Persist immutable VerificationEvidence bound to (source_snapshot_digest, profile_digest).
    """
    with store.read() as conn:
        task = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if task is None:
            raise KeyError(f"Task not found: {task_id}")
        ws = conn.execute(
            "SELECT * FROM workspaces WHERE id = ?", (task["workspace_id"],)
        ).fetchone()
        profile = conn.execute(
            "SELECT * FROM verification_profiles WHERE workspace_id = ? AND name = ?",
            (task["workspace_id"], profile_name),
        ).fetchone()
        if profile is None:
            raise KeyError(
                f"Trusted verification profile '{profile_name}' is not registered for this workspace."
            )

    repo_path = Path(ws["repo_path"]).resolve()
    raw_cmd: list[str] = json.loads(profile["command_json"])
    resolved_cmd = [
        sys.executable if token == "{{PYTHON}}" else token for token in raw_cmd
    ]
    timeout_s = max(5, min(300, int(profile["timeout_seconds"])))

    with store.acquire_lease(
        f"verify:{ws['id']}", owner=f"verifier:{task_id}", ttl_seconds=timeout_s + 30
    ):
        before_digest, _ = collect_inventory(repo_path)
        tmp_dir = Path(tempfile.mkdtemp(prefix="reposteward-sandbox-"))
        try:
            sandbox_repo = tmp_dir / "workspace"
            _copy_to_isolated_sandbox(repo_path, sandbox_repo)
            sandbox_digest, _ = collect_inventory(sandbox_repo)
            after_digest, _ = collect_inventory(repo_path)

            if before_digest != after_digest or sandbox_digest != before_digest:
                raise RuntimeError(
                    "TOCTOU 校验失败：在复制隔离沙箱期间工作区源码发生变化，已中止本次验证，请重试。"
                )

            t0 = time.perf_counter()
            try:
                proc = subprocess.run(
                    resolved_cmd,
                    cwd=str(sandbox_repo),
                    capture_output=True,
                    text=True,
                    timeout=timeout_s,
                    check=False,
                    env={
                        "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
                        "HOME": str(tmp_dir),
                        "PYTHONDONTWRITEBYTECODE": "1",
                        "REPOSTEWARD_SANDBOX": "1",
                    },
                )
                exit_code = proc.returncode
                stdout = proc.stdout[-24_000:]
                stderr = proc.stderr[-24_000:]
                status = "passed" if exit_code == 0 else "failed"
            except subprocess.TimeoutExpired as exc:
                exit_code = 124
                stdout = (
                    (exc.stdout or "")[-12_000:] if isinstance(exc.stdout, str) else ""
                )
                stderr = f"Verification timed out after {timeout_s}s"
                status = "timeout"
            duration_ms = int((time.perf_counter() - t0) * 1000)
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    run_id = new_id("ver")
    evidence_digest = sha256_hex(
        f"{task_id}:{before_digest}:{profile['profile_digest']}:{status}:{exit_code}:{stdout[:512]}:{stderr[:512]}"
    )
    evidence_id = f"verification:{evidence_digest[:32]}"
    now = utc_now_iso()

    with store.write_tx() as conn:
        conn.execute(
            """
            INSERT INTO verification_runs(
                id, task_id, workspace_id, profile_id, profile_name, profile_digest,
                source_snapshot_digest, evidence_id, status, exit_code, duration_ms,
                stdout, stderr, sandbox_mode, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'isolated_temp_copy', ?)
            """,
            (
                run_id,
                task_id,
                ws["id"],
                profile["id"],
                profile["name"],
                profile["profile_digest"],
                before_digest,
                evidence_id,
                status,
                exit_code,
                duration_ms,
                stdout,
                stderr,
                now,
            ),
        )
        store.record_audit(
            conn,
            "verification",
            run_id,
            "verification.run",
            {
                "task_id": task_id,
                "profile": profile["name"],
                "status": status,
                "exit_code": exit_code,
                "duration_ms": duration_ms,
                "source_snapshot_digest": before_digest[:12],
                "evidence_id": evidence_id,
            },
            actor=actor,
        )

    return {
        "id": run_id,
        "task_id": task_id,
        "profile_name": profile["name"],
        "profile_digest": profile["profile_digest"],
        "source_snapshot_digest": before_digest,
        "evidence_id": evidence_id,
        "status": status,
        "exit_code": exit_code,
        "duration_ms": duration_ms,
        "stdout": stdout,
        "stderr": stderr,
        "sandbox_mode": "isolated_temp_copy",
        "created_at": now,
    }
