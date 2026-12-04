"""MCP Seven-Tool Single-Workspace ScopedBridge with Strict Read/Write Isolation."""

from __future__ import annotations

import json
from typing import Any

from .ast_indexer import check_workspace_freshness, read_code_evidence
from .context_engine import build_task_context_pack
from .db import LedgerStore
from .delivery_gate import evaluate_delivery_gate
from .task_ledger import save_checkpoint
from .verifier import run_isolated_verification

MAX_FRAME_BYTES = 64_000

MCP_TOOL_SPECS = [
    {
        "name": "project",
        "mode": "read_only",
        "summary": "读取当前绑定单工作区的仓库元信息、策略指纹与新鲜度状态。",
        "writes_state": False,
        "public_write": False,
        "example_args": {},
    },
    {
        "name": "understanding",
        "mode": "read_only",
        "summary": "查询 AST 静态代码符号缓存（严禁从 MCP 触发磁盘扫描或写库）。",
        "writes_state": False,
        "public_write": False,
        "example_args": {"query": "paginate", "limit": 10},
    },
    {
        "name": "context",
        "mode": "read_only",
        "summary": "按指定 Token 预算组装带四级信任标记的任务 Context Pack（必填溢出 Fail-Loud）。",
        "writes_state": False,
        "public_write": False,
        "example_args": {"task_id": "<task_id>", "token_budget": 1800},
    },
    {
        "name": "evidence",
        "mode": "read_only",
        "summary": "按 code:<sha256> 证据 ID 拉取有界行号源码并实时校验磁盘新鲜度。",
        "writes_state": False,
        "public_write": False,
        "example_args": {"evidence_id": "<evidence_id>"},
    },
    {
        "name": "checkpoint",
        "mode": "controlled_write",
        "summary": "在双因子乐观锁（expected_revision + expected_snapshot）与幂等键下写入交接记录；不授予验证或发布权。",
        "writes_state": True,
        "public_write": False,
        "example_args": {
            "task_id": "<task_id>",
            "expected_revision": 1,
            "expected_snapshot": "<live_snapshot_digest>",
            "idempotency_key": "mcp-cp-demo-1",
            "next_action": "运行 pytest 隔离验证并复核边界条件",
        },
    },
    {
        "name": "verification",
        "mode": "controlled_exec",
        "summary": "仅允许按名请求管理员预配置的 VerificationProfile 在隔离沙箱内验证，拒绝任意 Shell 命令。",
        "writes_state": True,
        "public_write": False,
        "example_args": {"task_id": "<task_id>", "profile": "unittest-suite"},
    },
    {
        "name": "operation",
        "mode": "read_only",
        "summary": "查询任务四态交付门禁、阻塞项清单与最近审计记录（对外发布与合并保留给显式人工操作）。",
        "writes_state": False,
        "public_write": False,
        "example_args": {"task_id": "<task_id>"},
    },
]


class ScopedBridgeError(RuntimeError):
    def __init__(self, code: str, message: str, status: int = 400) -> None:
        self.code = code
        self.status = status
        super().__init__(message)


class ScopedBridge:
    """Binds MCP tool calls strictly to one workspace_id and enforces scope_digest + frame limit."""

    def __init__(
        self, store: LedgerStore, workspace_id: str, expected_scope_digest: str = ""
    ) -> None:
        self.store = store
        self.workspace_id = workspace_id
        self.expected_scope_digest = expected_scope_digest

    def _verify_scope(self) -> dict[str, Any]:
        with self.store.read() as conn:
            ws = conn.execute(
                "SELECT * FROM workspaces WHERE id = ?", (self.workspace_id,)
            ).fetchone()
            if ws is None:
                raise ScopedBridgeError(
                    "workspace_not_found", f"绑定工作区不存在: {self.workspace_id}", 404
                )
            ws_dict = dict(ws)
        if (
            self.expected_scope_digest
            and ws_dict["scope_digest"] != self.expected_scope_digest
        ):
            raise ScopedBridgeError(
                "scope_digest_mismatch",
                "工作区 scope_digest 已漂移，ScopedBridge 拒绝跨边界执行。",
                409,
            )
        return ws_dict

    def _assert_task_in_scope(self, task_id: str) -> dict[str, Any]:
        with self.store.read() as conn:
            row = conn.execute(
                "SELECT * FROM tasks WHERE id = ?", (task_id,)
            ).fetchone()
            if row is None:
                raise ScopedBridgeError("task_not_found", f"任务不存在: {task_id}", 404)
            if row["workspace_id"] != self.workspace_id:
                raise ScopedBridgeError(
                    "cross_workspace_blocked",
                    f"ScopedBridge 安全拦截：任务 {task_id} 不属于当前绑定工作区 {self.workspace_id}。",
                    403,
                )
            return dict(row)

    def invoke(
        self, tool_name: str, args: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        payload = args or {}
        if (
            len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
            > MAX_FRAME_BYTES
        ):
            raise ScopedBridgeError(
                "frame_limit_exceeded",
                f"MCP 请求帧超出 {MAX_FRAME_BYTES} 字节安全上限。",
                413,
            )

        ws = self._verify_scope()

        # Explicit security guard against arbitrary shell execution attempts
        if (
            "command" in payload
            or "shell" in payload
            or tool_name in {"exec", "bash", "shell"}
        ):
            raise ScopedBridgeError(
                "arbitrary_command_blocked",
                "安全红线拦截：MCP ScopedBridge 严禁任意 Shell 命令执行，仅允许按名请求预注册 VerificationProfile。",
                403,
            )

        if tool_name == "project":
            fresh = check_workspace_freshness(self.store, self.workspace_id)
            return {
                "tool": "project",
                "mode": "read_only",
                "workspace": {
                    "id": ws["id"],
                    "name": ws["name"],
                    "repo_path": ws["repo_path"],
                    "branch": ws["git_branch"],
                    "head_commit": ws["head_commit"],
                    "scope_digest": ws["scope_digest"],
                    "policy_digest": ws["policy_digest"],
                    "file_count": ws["file_count"],
                    "symbol_count": ws["symbol_count"],
                },
                "freshness": fresh["status"],
                "changed_files": fresh["changed_files"],
            }

        if tool_name == "understanding":
            if payload.get("trigger_scan"):
                raise ScopedBridgeError(
                    "read_only_boundary",
                    "权限边界拦截：understanding 工具严禁从 MCP 触发磁盘扫描写盘，请由人工或 CLI 显式执行 scan。",
                    403,
                )
            query = str(payload.get("query", "")).strip().lower()
            limit = max(1, min(50, int(payload.get("limit", 15))))
            with self.store.read() as conn:
                rows = conn.execute(
                    "SELECT file_path, symbol_name, symbol_kind, start_line, end_line, signature, evidence_id FROM code_symbols WHERE workspace_id = ? ORDER BY file_path, start_line",
                    (self.workspace_id,),
                ).fetchall()
            matched = [
                dict(r)
                for r in rows
                if not query
                or query in r["symbol_name"].lower()
                or query in r["file_path"].lower()
                or query in r["signature"].lower()
            ]
            return {
                "tool": "understanding",
                "mode": "read_only",
                "writes_state": False,
                "total_matched": len(matched),
                "symbols": matched[:limit],
            }

        if tool_name == "context":
            task_id = str(payload.get("task_id", "")).strip()
            if not task_id:
                raise ScopedBridgeError("missing_arg", "缺少参数 task_id")
            self._assert_task_in_scope(task_id)
            budget = int(payload.get("token_budget", 2000))
            pack = build_task_context_pack(
                self.store, task_id=task_id, token_budget=budget, client_name="mcp"
            )
            return {"tool": "context", "mode": "read_only", "pack": pack}

        if tool_name == "evidence":
            ev_id = str(payload.get("evidence_id", "")).strip()
            if not ev_id:
                raise ScopedBridgeError("missing_arg", "缺少参数 evidence_id")
            snippet = read_code_evidence(self.store, self.workspace_id, ev_id)
            return {"tool": "evidence", "mode": "read_only", "evidence": snippet}

        if tool_name == "checkpoint":
            task_id = str(payload.get("task_id", "")).strip()
            if not task_id:
                raise ScopedBridgeError("missing_arg", "缺少参数 task_id")
            self._assert_task_in_scope(task_id)
            result = save_checkpoint(
                self.store,
                task_id,
                expected_revision=int(payload.get("expected_revision", 0)),
                expected_snapshot=str(payload.get("expected_snapshot", "")),
                idempotency_key=str(payload.get("idempotency_key", "")),
                client_name=str(payload.get("client_name", "mcp-agent")),
                completed=payload.get("completed") or [],
                remaining=payload.get("remaining") or [],
                decisions=payload.get("decisions") or [],
                blockers=payload.get("blockers") or [],
                next_action=str(payload.get("next_action", "")),
                actor="mcp-bridge",
            )
            return {"tool": "checkpoint", "mode": "controlled_write", "result": result}

        if tool_name == "verification":
            task_id = str(payload.get("task_id", "")).strip()
            profile = str(payload.get("profile", "")).strip()
            if not task_id or not profile:
                raise ScopedBridgeError("missing_arg", "缺少参数 task_id 或 profile")
            self._assert_task_in_scope(task_id)
            run = run_isolated_verification(
                self.store, task_id=task_id, profile_name=profile, actor="mcp-bridge"
            )
            return {"tool": "verification", "mode": "controlled_exec", "run": run}

        if tool_name == "operation":
            task_id = str(payload.get("task_id", "")).strip()
            if not task_id:
                raise ScopedBridgeError("missing_arg", "缺少参数 task_id")
            self._assert_task_in_scope(task_id)
            gate = evaluate_delivery_gate(self.store, task_id)
            return {"tool": "operation", "mode": "read_only", "delivery_gate": gate}

        raise ScopedBridgeError(
            "unknown_tool", f"未知 MCP 工具 '{tool_name}'（仅开放 7 个受控工具）。", 404
        )
