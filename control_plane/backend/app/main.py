"""RepoSteward Production Control Plane — FastAPI Application & Static SPA Server."""

from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__
from .ast_indexer import (
    check_workspace_freshness,
    read_code_evidence,
    scan_workspace,
)
from .auto_iterator import (
    rollback_task_workspace,
    rollback_workspace_changes,
    run_auto_iteration,
)
from .batch_planner import batch_triage_workspace_issues, build_workspace_batch_plan
from .context_engine import (
    ContextBudgetOverflowError,
    build_task_context_pack,
    export_handoff_pack,
)
from .db import LedgerStore, new_id, safe_git_env, utc_now_iso
from .delivery_gate import (
    attest_owner_review,
    evaluate_delivery_gate,
    publish_pr,
)
from .demo_seed import seed_if_empty
from .git_pr import (
    commit_and_submit_pr,
    evaluate_pr_readiness,
    execute_real_merge,
    generate_pr_draft,
    get_git_delivery_status,
)
from .issue_manager import (
    auto_triage_issues,
    create_issue,
    list_issues,
    promote_issue_to_task,
    sync_github_issues,
)
from .mcp_bridge import MCP_TOOL_SPECS, ScopedBridge, ScopedBridgeError
from .repo_health import (
    audit_workspace_health,
    generate_agents_policy,
    test_connectivity,
)
from .task_ledger import OptimisticConflictError, create_task, save_checkpoint
from .verifier import register_verification_profile, run_isolated_verification

BASE_DIR = Path(__file__).resolve().parents[2]
DEFAULT_DB_PATH = BASE_DIR / "data" / "reposteward.sqlite3"
DEFAULT_DEMO_DIR = BASE_DIR / "demo_repo"
FRONTEND_DIR = BASE_DIR / "frontend"


class LinkWorkspaceRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    repo_path: str = Field(min_length=1, max_length=512)
    description: str = Field(default="", max_length=400)
    policy_path: str = Field(default="AGENTS.md", max_length=128)


class CreateTaskRequest(BaseModel):
    workspace_id: str = Field(min_length=1)
    issue_number: int = Field(default=0, ge=0)
    title: str = Field(min_length=1, max_length=200)
    goal: str = Field(default="", max_length=2000)
    acceptance_criteria: list[str] = Field(default_factory=list)
    scope_boundaries: list[str] = Field(default_factory=list)


class SaveCheckpointRequest(BaseModel):
    expected_revision: int = Field(ge=1)
    expected_snapshot: str = Field(min_length=8, max_length=128)
    idempotency_key: str = Field(min_length=1, max_length=128)
    client_name: str = Field(default="codex", max_length=64)
    completed: list[str] = Field(default_factory=list)
    remaining: list[str] = Field(default_factory=list)
    decisions: list[str] = Field(default_factory=list)
    blockers: list[str] = Field(default_factory=list)
    next_action: str = Field(default="", max_length=500)
    mark_patch_prepared: bool | None = None
    agent_claimed_done: bool | None = None


class RegisterProfileRequest(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    description: str = Field(default="", max_length=300)
    command: list[str] = Field(min_length=1)
    timeout_seconds: int = Field(default=45, ge=5, le=300)
    read_only_sandbox: bool = True


class RunVerificationRequest(BaseModel):
    profile_name: str = Field(min_length=1, max_length=64)


class ExportHandoffRequest(BaseModel):
    client_name: str = Field(default="codex", max_length=64)
    token_budget: int = Field(default=4000, ge=64, le=100_000)


class PublishPRRequest(BaseModel):
    pr_url: str = Field(default="", max_length=500)


class OwnerReviewRequest(BaseModel):
    reviewer: str = Field(min_length=1, max_length=80)
    note: str = Field(default="", max_length=500)


class McpInvokeRequest(BaseModel):
    workspace_id: str = Field(min_length=1)
    expected_scope_digest: str = Field(default="")
    tool: str = Field(min_length=1, max_length=64)
    args: dict[str, Any] = Field(default_factory=dict)


class DemoMutateRequest(BaseModel):
    mode: str = Field(pattern=r"^(drift|break_test|restore)$")


class CreateIssueRequest(BaseModel):
    workspace_id: str = Field(min_length=1)
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(default="", max_length=4000)
    category: str = Field(default="", max_length=32)
    priority: str = Field(default="", max_length=8)


class PromoteIssueRequest(BaseModel):
    reviewed_by: str = Field(min_length=1, max_length=80)
    create_branch: bool = True


class AutoIterateRequest(BaseModel):
    engine: str = Field(
        default="deterministic", pattern=r"^(deterministic|llm_openai)$"
    )
    profile_name: str = Field(default="", max_length=64)
    max_iterations: int = Field(default=3, ge=1, le=5)
    token_budget: int = Field(default=2400, ge=256, le=64_000)


class SubmitPRRequest(BaseModel):
    commit_message: str = Field(default="", max_length=300)
    pr_title: str = Field(default="", max_length=200)
    pr_body: str = Field(default="", max_length=12_000)
    branch_name: str = Field(default="", max_length=120)
    mode: str = Field(default="auto", pattern=r"^(auto|local_git|github)$")


class UpdateSettingsRequest(BaseModel):
    llm_base_url: str = Field(default="https://api.openai.com/v1", max_length=300)
    llm_api_key: str = Field(default="__KEEP__", max_length=300)
    llm_model: str = Field(default="gpt-4o-mini", max_length=120)
    github_token: str = Field(default="__KEEP__", max_length=300)
    default_reviewer: str = Field(default="tiammomo", max_length=80)


def create_app(
    db_path: str | Path | None = None,
    demo_dir: str | Path | None = None,
    *,
    auto_seed: bool = True,
) -> FastAPI:
    resolved_db = (
        Path(db_path)
        if db_path
        else Path(os.environ.get("REPOSTEWARD_DB_PATH", DEFAULT_DB_PATH))
    )
    resolved_demo = (
        Path(demo_dir)
        if demo_dir
        else Path(os.environ.get("REPOSTEWARD_DEMO_DIR", DEFAULT_DEMO_DIR))
    )
    store = LedgerStore(resolved_db)

    if auto_seed:
        seed_if_empty(store, resolved_demo, force_reset=False)

    app = FastAPI(title="RepoSteward · Coding Agent 生产控制面", version=__version__)
    app.state.store = store
    app.state.demo_dir = resolved_demo

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        resp = await call_next(request)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "no-referrer"
        if request.url.path.startswith("/api/"):
            resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.exception_handler(KeyError)
    async def handle_not_found(_req: Request, exc: KeyError):
        return JSONResponse(
            {"error": {"code": "not_found", "message": str(exc).strip("'")}},
            status_code=404,
        )

    @app.exception_handler(OptimisticConflictError)
    async def handle_conflict(_req: Request, exc: OptimisticConflictError):
        return JSONResponse(
            {"error": {"code": exc.code, "message": str(exc), "detail": exc.detail}},
            status_code=409,
        )

    @app.exception_handler(ContextBudgetOverflowError)
    async def handle_budget_overflow(_req: Request, exc: ContextBudgetOverflowError):
        return JSONResponse(
            {
                "error": {
                    "code": "context_budget_overflow",
                    "message": str(exc),
                    "detail": {
                        "required_tokens": exc.required_tokens,
                        "token_budget": exc.token_budget,
                        "required_breakdown": exc.required_breakdown,
                    },
                }
            },
            status_code=422,
        )

    @app.exception_handler(ScopedBridgeError)
    async def handle_mcp_error(_req: Request, exc: ScopedBridgeError):
        return JSONResponse(
            {"error": {"code": exc.code, "message": str(exc)}},
            status_code=exc.status,
        )

    @app.exception_handler(PermissionError)
    async def handle_permission(_req: Request, exc: PermissionError):
        return JSONResponse(
            {"error": {"code": "gate_blocked", "message": str(exc)}}, status_code=403
        )

    @app.exception_handler(ValueError)
    async def handle_value_error(_req: Request, exc: ValueError):
        return JSONResponse(
            {"error": {"code": "bad_request", "message": str(exc)}}, status_code=400
        )

    @app.exception_handler(RuntimeError)
    async def handle_runtime_error(_req: Request, exc: RuntimeError):
        return JSONResponse(
            {"error": {"code": "runtime_error", "message": str(exc)}}, status_code=400
        )

    # ── Capabilities & Overview ─────────────────────────────────────────────

    @app.get("/api/v1/capabilities")
    def get_capabilities():
        return {
            "name": "RepoSteward · Coding Agent 生产控制面",
            "version": __version__,
            "storage": "SQLite WAL + BEGIN IMMEDIATE",
            "invariants": {
                "double_inventory_freshness": True,
                "fail_loud_context_budget": True,
                "double_factor_optimistic_lock": True,
                "isolated_sandbox_verification": True,
                "stale_on_diff_invalidation": True,
                "mcp_single_workspace_scoped_bridge": True,
                "four_state_delivery_gate": True,
                "mcp_public_write": False,
                "checkpoint_grants_publish": False,
            },
            "mcp_tools": MCP_TOOL_SPECS,
        }

    @app.get("/api/v1/overview")
    def get_overview():
        with store.read() as conn:
            workspaces = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM workspaces ORDER BY created_at DESC"
                ).fetchall()
            ]
            tasks = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM tasks ORDER BY updated_at DESC"
                ).fetchall()
            ]
            recent_audits = [
                {**dict(r), "detail": json.loads(r["detail_json"] or "{}")}
                for r in conn.execute(
                    "SELECT * FROM audit_logs ORDER BY id DESC LIMIT 12"
                ).fetchall()
            ]
            ver_total = conn.execute(
                "SELECT COUNT(*) FROM verification_runs"
            ).fetchone()[0]
            cp_total = conn.execute("SELECT COUNT(*) FROM checkpoints").fetchone()[0]
            issues_total = conn.execute(
                "SELECT COUNT(*) FROM issues WHERE state = 'open'"
            ).fetchone()[0]
            iters_total = conn.execute(
                "SELECT COUNT(*) FROM iteration_runs"
            ).fetchone()[0]
            prs_total = conn.execute("SELECT COUNT(*) FROM pull_requests").fetchone()[0]

        ws_summaries = []
        stale_ws = 0
        for ws in workspaces:
            fresh = check_workspace_freshness(store, ws["id"])
            if fresh["status"] != "current":
                stale_ws += 1
            ws_summaries.append(
                {
                    **ws,
                    "freshness": fresh["status"],
                    "changed_files": fresh["changed_files"],
                }
            )

        stage_counts = {
            "draft": 0,
            "prepared": 0,
            "verified": 0,
            "published": 0,
            "mergeable": 0,
            "merged": 0,
        }
        task_summaries = []
        ws_by_id = {w["id"]: w for w in workspaces}
        for t in tasks:
            gate = evaluate_delivery_gate(store, t["id"])
            stage_counts[gate["current_stage"]] = (
                stage_counts.get(gate["current_stage"], 0) + 1
            )
            task_summaries.append(
                {
                    "id": t["id"],
                    "workspace_id": t["workspace_id"],
                    "workspace_name": ws_by_id.get(t["workspace_id"], {}).get(
                        "name", ""
                    ),
                    "issue_number": t["issue_number"],
                    "title": t["title"],
                    "revision": t["revision"],
                    "status": t["status"],
                    "gate": gate,
                    "updated_at": t["updated_at"],
                }
            )

        return {
            "stats": {
                "workspaces": len(workspaces),
                "stale_workspaces": stale_ws,
                "issues_open": issues_total,
                "tasks": len(tasks),
                "checkpoints": cp_total,
                "verifications": ver_total,
                "iterations": iters_total,
                "pull_requests": prs_total,
                "stage_counts": stage_counts,
            },
            "workspaces": ws_summaries,
            "tasks": task_summaries,
            "recent_audits": recent_audits,
        }

    # ── Workspaces & AST Index ──────────────────────────────────────────────

    @app.get("/api/v1/workspaces")
    def list_workspaces():
        with store.read() as conn:
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM workspaces ORDER BY created_at DESC"
                ).fetchall()
            ]
        result = []
        for ws in rows:
            fresh = check_workspace_freshness(store, ws["id"])
            result.append(
                {
                    **ws,
                    "is_demo": Path(ws["repo_path"]).resolve()
                    == resolved_demo.resolve(),
                    "freshness": fresh,
                }
            )
        return {"items": result}

    @app.post("/api/v1/workspaces", status_code=201)
    def link_workspace(req: LinkWorkspaceRequest):
        repo = Path(req.repo_path).expanduser().resolve()
        if not repo.is_dir():
            raise HTTPException(
                status_code=400, detail=f"本地路径不存在或不是目录：{repo}"
            )
        ws_id = new_id("ws")
        now = utc_now_iso()
        try:
            with store.write_tx() as conn:
                conn.execute(
                    """
                    INSERT INTO workspaces(id, name, repo_path, description, policy_path, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ws_id,
                        req.name.strip(),
                        str(repo),
                        req.description.strip(),
                        req.policy_path.strip() or "AGENTS.md",
                        now,
                        now,
                    ),
                )
                store.record_audit(
                    conn,
                    "workspace",
                    ws_id,
                    "workspace.link",
                    {"repo_path": str(repo)},
                    actor="operator",
                )
        except Exception as exc:
            if "UNIQUE" in str(exc):
                raise HTTPException(
                    status_code=409, detail="该本地仓库路径已关联到控制面"
                ) from exc
            raise

        scan_res = scan_workspace(store, ws_id, actor="operator")
        # Auto-register a safe compile check profile for Python repos
        register_verification_profile(
            store,
            ws_id,
            name="python-syntax-check",
            description="在隔离沙箱内校验工作区 Python 语法",
            command=["{{PYTHON}}", "-m", "compileall", "-q", "."],
            timeout_seconds=30,
            actor="operator",
        )
        return {"id": ws_id, "scan": scan_res}

    @app.delete("/api/v1/workspaces/{workspace_id}")
    def unlink_workspace(workspace_id: str):
        with store.write_tx() as conn:
            row = conn.execute(
                "SELECT name FROM workspaces WHERE id = ?", (workspace_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Workspace not found: {workspace_id}")
            conn.execute("DELETE FROM workspaces WHERE id = ?", (workspace_id,))
            store.record_audit(
                conn,
                "workspace",
                workspace_id,
                "workspace.unlink",
                {"name": row["name"]},
                actor="operator",
            )
        return {"deleted": True, "workspace_id": workspace_id}

    @app.get("/api/v1/workspaces/{workspace_id}")
    def get_workspace_detail(workspace_id: str, q: str = Query(default="")):
        with store.read() as conn:
            ws = conn.execute(
                "SELECT * FROM workspaces WHERE id = ?", (workspace_id,)
            ).fetchone()
            if ws is None:
                raise KeyError(f"Workspace not found: {workspace_id}")
            files = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM workspace_files WHERE workspace_id = ? ORDER BY file_path",
                    (workspace_id,),
                ).fetchall()
            ]
            symbols = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM code_symbols WHERE workspace_id = ? ORDER BY file_path, start_line",
                    (workspace_id,),
                ).fetchall()
            ]
            profiles = [
                {**dict(r), "command": json.loads(r["command_json"])}
                for r in conn.execute(
                    "SELECT * FROM verification_profiles WHERE workspace_id = ? ORDER BY name",
                    (workspace_id,),
                ).fetchall()
            ]

        if q.strip():
            ql = q.strip().lower()
            symbols = [
                s
                for s in symbols
                if ql in s["symbol_name"].lower()
                or ql in s["file_path"].lower()
                or ql in s["signature"].lower()
            ]

        fresh = check_workspace_freshness(store, workspace_id)
        return {
            "workspace": {
                **dict(ws),
                "is_demo": Path(ws["repo_path"]).resolve() == resolved_demo.resolve(),
            },
            "freshness": fresh,
            "files": files,
            "symbols": symbols[:200],
            "total_symbols": len(symbols),
            "profiles": profiles,
        }

    @app.post("/api/v1/workspaces/{workspace_id}/scan")
    def trigger_workspace_scan(workspace_id: str):
        return scan_workspace(store, workspace_id, actor="operator")

    @app.get("/api/v1/workspaces/{workspace_id}/evidence/{evidence_id:path}")
    def get_workspace_evidence(workspace_id: str, evidence_id: str):
        return read_code_evidence(store, workspace_id, evidence_id)

    @app.post("/api/v1/workspaces/{workspace_id}/profiles", status_code=201)
    def add_profile(workspace_id: str, req: RegisterProfileRequest):
        return register_verification_profile(
            store,
            workspace_id,
            name=req.name,
            description=req.description,
            command=req.command,
            timeout_seconds=req.timeout_seconds,
            read_only_sandbox=req.read_only_sandbox,
            actor="operator",
        )

    @app.post("/api/v1/workspaces/{workspace_id}/demo-mutate")
    def mutate_demo_workspace(workspace_id: str, req: DemoMutateRequest):
        """Interactive helper for the built-in demo repo to demonstrate Stale-on-Diff & sandbox failures."""
        with store.read() as conn:
            ws = conn.execute(
                "SELECT * FROM workspaces WHERE id = ?", (workspace_id,)
            ).fetchone()
            if ws is None:
                raise KeyError(f"Workspace not found: {workspace_id}")
        repo = Path(ws["repo_path"]).resolve()
        if repo != resolved_demo.resolve():
            raise HTTPException(
                status_code=400,
                detail="安全保护：仅允许对内置演示仓库执行模拟改码操作。",
            )

        target = repo / "order_service" / "pagination.py"
        if req.mode == "restore":
            subprocess.run(
                ["git", "-C", str(repo), "checkout", "--", "."],
                check=False,
                capture_output=True,
                env=safe_git_env(),
            )
            scan_res = scan_workspace(store, workspace_id, actor="demo-simulator")
            return {
                "mode": "restore",
                "message": "演示仓库已还原至干净基准并完成重新扫描。",
                "scan": scan_res,
            }

        text = target.read_text(encoding="utf-8")
        if req.mode == "drift":
            marker = f"\n# drift-timestamp: {utc_now_iso()}\n"
            target.write_text(text.rstrip() + marker, encoding="utf-8")
            msg = "已在 order_service/pagination.py 写入 1 行新变更：未重新扫描与重验前，AST 缓存与历史验证将立即失效（Stale-on-Diff）。"
        else:
            broken = text.replace(
                "offset = (page - 1) * page_size",
                "offset = page * page_size  # injected off-by-one bug",
            )
            if broken == text:
                broken = text + "\n# injected bug marker\n"
            target.write_text(broken, encoding="utf-8")
            msg = "已在 order_service/pagination.py 注入分页偏移 Bug：现在运行隔离沙箱单测可观察真实的失败日志与门禁拦截。"

        with store.write_tx() as conn:
            store.record_audit(
                conn,
                "workspace",
                workspace_id,
                f"demo.{req.mode}",
                {"file": "order_service/pagination.py"},
                actor="demo-simulator",
            )
        return {
            "mode": req.mode,
            "message": msg,
            "freshness": check_workspace_freshness(store, workspace_id),
        }

    @app.post("/api/v1/demo/reset")
    def reset_demo():
        res = seed_if_empty(store, resolved_demo, force_reset=True)
        return {"reset": True, **res}

    # ── Tasks, Checkpoints, Context Pack, Verification & 4-State Gate ──────

    @app.get("/api/v1/tasks")
    def list_tasks(workspace_id: str = Query(default="")):
        with store.read() as conn:
            if workspace_id:
                rows = conn.execute(
                    "SELECT * FROM tasks WHERE workspace_id = ? ORDER BY updated_at DESC",
                    (workspace_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM tasks ORDER BY updated_at DESC"
                ).fetchall()
            ws_map = {
                r["id"]: r["name"]
                for r in conn.execute("SELECT id, name FROM workspaces").fetchall()
            }

        items = []
        for r in rows:
            d = dict(r)
            gate = evaluate_delivery_gate(store, d["id"])
            items.append(
                {
                    **d,
                    "workspace_name": ws_map.get(d["workspace_id"], ""),
                    "acceptance_criteria": json.loads(
                        d["acceptance_criteria_json"] or "[]"
                    ),
                    "scope_boundaries": json.loads(d["scope_boundaries_json"] or "[]"),
                    "gate": gate,
                }
            )
        return {"items": items}

    @app.post("/api/v1/tasks", status_code=201)
    def post_task(req: CreateTaskRequest):
        return create_task(
            store,
            req.workspace_id,
            title=req.title,
            goal=req.goal,
            issue_number=req.issue_number,
            acceptance_criteria=req.acceptance_criteria,
            scope_boundaries=req.scope_boundaries,
            actor="operator",
        )

    @app.get("/api/v1/tasks/{task_id}")
    def get_task_detail(task_id: str):
        with store.read() as conn:
            task = conn.execute(
                "SELECT * FROM tasks WHERE id = ?", (task_id,)
            ).fetchone()
            if task is None:
                raise KeyError(f"Task not found: {task_id}")
            ws = conn.execute(
                "SELECT * FROM workspaces WHERE id = ?", (task["workspace_id"],)
            ).fetchone()
            checkpoints = [
                {
                    **dict(c),
                    "completed": json.loads(c["completed_json"] or "[]"),
                    "remaining": json.loads(c["remaining_json"] or "[]"),
                    "decisions": json.loads(c["decisions_json"] or "[]"),
                    "blockers": json.loads(c["blockers_json"] or "[]"),
                    "agent_claims": json.loads(c["agent_claims_json"] or "{}"),
                }
                for c in conn.execute(
                    "SELECT * FROM checkpoints WHERE task_id = ? ORDER BY revision DESC",
                    (task_id,),
                ).fetchall()
            ]
            verifications = [
                dict(v)
                for v in conn.execute(
                    "SELECT * FROM verification_runs WHERE task_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 20",
                    (task_id,),
                ).fetchall()
            ]
            profiles = [
                {**dict(p), "command": json.loads(p["command_json"])}
                for p in conn.execute(
                    "SELECT * FROM verification_profiles WHERE workspace_id = ? ORDER BY name",
                    (task["workspace_id"],),
                ).fetchall()
            ]
            handoffs = [
                {k: v for k, v in dict(h).items() if k != "payload_json"}
                for h in conn.execute(
                    "SELECT * FROM handoff_packs WHERE task_id = ? ORDER BY created_at DESC LIMIT 10",
                    (task_id,),
                ).fetchall()
            ]
            iterations = [
                {
                    **{k: v for k, v in dict(it).items() if k != "steps_json"},
                    "steps": json.loads(it["steps_json"] or "[]"),
                }
                for it in conn.execute(
                    "SELECT * FROM iteration_runs WHERE task_id = ? ORDER BY created_at DESC LIMIT 10",
                    (task_id,),
                ).fetchall()
            ]

        gate = evaluate_delivery_gate(store, task_id)
        git_delivery = get_git_delivery_status(store, task_id)
        return {
            "task": {
                **dict(task),
                "acceptance_criteria": json.loads(
                    task["acceptance_criteria_json"] or "[]"
                ),
                "scope_boundaries": json.loads(task["scope_boundaries_json"] or "[]"),
            },
            "workspace": {
                **dict(ws),
                "is_demo": Path(ws["repo_path"]).resolve() == resolved_demo.resolve(),
            },
            "gate": gate,
            "git": git_delivery,
            "checkpoints": checkpoints,
            "verifications": verifications,
            "profiles": profiles,
            "handoffs": handoffs,
            "iterations": iterations,
        }

    @app.post("/api/v1/tasks/{task_id}/checkpoints")
    def post_checkpoint(task_id: str, req: SaveCheckpointRequest):
        return save_checkpoint(
            store,
            task_id,
            expected_revision=req.expected_revision,
            expected_snapshot=req.expected_snapshot,
            idempotency_key=req.idempotency_key,
            client_name=req.client_name,
            completed=req.completed,
            remaining=req.remaining,
            decisions=req.decisions,
            blockers=req.blockers,
            next_action=req.next_action,
            mark_patch_prepared=req.mark_patch_prepared,
            agent_claimed_done=req.agent_claimed_done,
            actor=req.client_name,
        )

    @app.get("/api/v1/tasks/{task_id}/context-preview")
    def get_context_preview(
        task_id: str,
        token_budget: int = Query(default=2400, ge=64, le=100_000),
        client_name: str = Query(default="codex"),
    ):
        return build_task_context_pack(
            store, task_id=task_id, token_budget=token_budget, client_name=client_name
        )

    @app.post("/api/v1/tasks/{task_id}/handoffs", status_code=201)
    def post_handoff(task_id: str, req: ExportHandoffRequest):
        return export_handoff_pack(
            store,
            task_id=task_id,
            token_budget=req.token_budget,
            client_name=req.client_name,
            actor="operator",
        )

    @app.post("/api/v1/tasks/{task_id}/verify", status_code=201)
    def post_verify(task_id: str, req: RunVerificationRequest):
        run = run_isolated_verification(
            store, task_id=task_id, profile_name=req.profile_name, actor="operator"
        )
        gate = evaluate_delivery_gate(store, task_id)
        return {"run": run, "gate": gate}

    @app.post("/api/v1/tasks/{task_id}/gate/publish-pr")
    def post_publish_pr(task_id: str, req: PublishPRRequest):
        return publish_pr(store, task_id, pr_url=req.pr_url, actor="operator")

    @app.post("/api/v1/tasks/{task_id}/gate/owner-review")
    def post_owner_review(task_id: str, req: OwnerReviewRequest):
        return attest_owner_review(
            store, task_id, reviewer=req.reviewer, note=req.note, actor=req.reviewer
        )

    @app.post("/api/v1/tasks/{task_id}/gate/merge")
    def post_merge(task_id: str):
        return execute_real_merge(store, task_id, actor="owner")

    @app.get("/api/v1/tasks/{task_id}/git-delivery")
    def get_task_git_delivery(task_id: str):
        return get_git_delivery_status(store, task_id)

    @app.get("/api/v1/tasks/{task_id}/pr-draft")
    def get_task_pr_draft(task_id: str):
        return generate_pr_draft(store, task_id)

    @app.get("/api/v1/tasks/{task_id}/pr-readiness")
    def get_task_pr_readiness(
        task_id: str, max_diff_lines: int = Query(default=400, ge=50, le=5000)
    ):
        return evaluate_pr_readiness(store, task_id, max_diff_lines=max_diff_lines)

    @app.post("/api/v1/tasks/{task_id}/rollback")
    def post_task_rollback(task_id: str):
        return rollback_task_workspace(store, task_id, actor="operator")

    @app.post("/api/v1/tasks/{task_id}/pr/submit", status_code=201)
    def post_submit_pr(task_id: str, req: SubmitPRRequest):
        return commit_and_submit_pr(
            store,
            task_id,
            commit_message=req.commit_message,
            pr_title=req.pr_title,
            pr_body=req.pr_body,
            branch_name=req.branch_name,
            mode=req.mode,
            actor="operator",
        )

    @app.post("/api/v1/tasks/{task_id}/iterate", status_code=201)
    def post_auto_iterate(task_id: str, req: AutoIterateRequest):
        return run_auto_iteration(
            store,
            task_id,
            engine=req.engine,
            profile_name=req.profile_name,
            max_iterations=req.max_iterations,
            token_budget=req.token_budget,
            actor="auto-iterator",
        )

    @app.get("/api/v1/tasks/{task_id}/iterate/stream")
    def stream_auto_iterate(
        task_id: str,
        engine: str = Query(default="deterministic"),
        profile_name: str = Query(default=""),
        max_iterations: int = Query(default=3, ge=1, le=5),
        token_budget: int = Query(default=2400, ge=300, le=16000),
    ):
        ev_queue: queue.Queue[dict[str, Any] | None] = queue.Queue()

        def worker() -> None:
            try:
                run_auto_iteration(
                    store,
                    task_id,
                    engine=engine,
                    profile_name=profile_name,
                    max_iterations=max_iterations,
                    token_budget=token_budget,
                    actor="auto-iterator",
                    on_event=ev_queue.put,
                )
            except (
                KeyError,
                ValueError,
                PermissionError,
                RuntimeError,
                OSError,
            ) as exc:
                ev_queue.put({"event": "error", "message": str(exc)})
            finally:
                ev_queue.put(None)

        threading.Thread(target=worker, daemon=True).start()

        def event_gen():
            while True:
                item = ev_queue.get()
                if item is None:
                    break
                yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"

        return StreamingResponse(
            event_gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/v1/workspaces/{workspace_id}/rollback")
    def post_rollback_workspace(workspace_id: str):
        return rollback_workspace_changes(store, workspace_id, actor="operator")

    @app.get("/api/v1/workspaces/{workspace_id}/batch-plan")
    def get_workspace_batch_plan(
        workspace_id: str,
        wip_limit: int = Query(default=3, ge=1, le=20),
        max_parallel: int = Query(default=2, ge=1, le=10),
    ):
        return build_workspace_batch_plan(
            store, workspace_id, wip_limit=wip_limit, max_parallel=max_parallel
        )

    @app.post("/api/v1/workspaces/{workspace_id}/batch-triage")
    def post_workspace_batch_triage(workspace_id: str):
        return batch_triage_workspace_issues(store, workspace_id, actor="batch-triage")

    @app.get("/api/v1/workspaces/{workspace_id}/health")
    def get_workspace_health(workspace_id: str):
        return audit_workspace_health(store, workspace_id)

    @app.post("/api/v1/workspaces/{workspace_id}/generate-agents-md", status_code=201)
    def post_generate_agents_md(workspace_id: str):
        return generate_agents_policy(store, workspace_id, actor="operator")

    # ── Issues Triage & GitHub Sync ─────────────────────────────────────────

    @app.get("/api/v1/issues")
    def get_issues(
        workspace_id: str = Query(default=""), triage_status: str = Query(default="all")
    ):
        return {
            "items": list_issues(
                store, workspace_id=workspace_id, triage_status=triage_status
            )
        }

    @app.post("/api/v1/issues", status_code=201)
    def post_issue(req: CreateIssueRequest):
        return create_issue(
            store,
            req.workspace_id,
            title=req.title,
            body=req.body,
            category=req.category,
            priority=req.priority,
            actor="operator",
        )

    @app.post("/api/v1/workspaces/{workspace_id}/issues/sync-github")
    def post_sync_github_issues(workspace_id: str):
        return sync_github_issues(store, workspace_id, actor="operator")

    @app.post("/api/v1/workspaces/{workspace_id}/issues/auto-triage")
    def post_auto_triage(workspace_id: str):
        return auto_triage_issues(store, workspace_id, actor="triage-engine")

    @app.post("/api/v1/issues/{issue_id}/promote")
    def post_promote_issue(issue_id: str, req: PromoteIssueRequest):
        return promote_issue_to_task(
            store,
            issue_id,
            reviewed_by=req.reviewed_by,
            create_branch=req.create_branch,
        )

    # ── Settings (LLM Provider & GitHub Token) ──────────────────────────────

    @app.get("/api/v1/settings")
    def get_settings():
        return store.get_settings(mask_secrets=True)

    @app.put("/api/v1/settings")
    def put_settings(req: UpdateSettingsRequest):
        return store.update_settings(req.model_dump(), actor="operator")

    @app.post("/api/v1/settings/test")
    def post_test_settings():
        return test_connectivity(store)

    # ── MCP Seven-Tool Single-Workspace ScopedBridge ────────────────────────

    @app.get("/api/v1/mcp/tools")
    def list_mcp_tools():
        return {"tools": MCP_TOOL_SPECS}

    @app.post("/api/v1/mcp/invoke")
    def invoke_mcp(req: McpInvokeRequest):
        bridge = ScopedBridge(
            store, req.workspace_id, expected_scope_digest=req.expected_scope_digest
        )
        return bridge.invoke(req.tool, req.args)

    # ── Append-Only Audit Log ───────────────────────────────────────────────

    @app.get("/api/v1/audit")
    def list_audit(
        limit: int = Query(default=60, ge=1, le=200),
        q: str = Query(default=""),
        action: str = Query(default=""),
        entity_type: str = Query(default=""),
    ):
        clauses: list[str] = []
        params: list[Any] = []
        if action.strip():
            clauses.append("action LIKE ?")
            params.append(f"%{action.strip()}%")
        if entity_type.strip():
            clauses.append("entity_type = ?")
            params.append(entity_type.strip())
        if q.strip():
            like = f"%{q.strip()}%"
            clauses.append(
                "(action LIKE ? OR actor LIKE ? OR entity_id LIKE ? OR detail_json LIKE ?)"
            )
            params.extend([like, like, like, like])
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with store.read() as conn:
            rows = conn.execute(
                f"SELECT * FROM audit_logs {where_sql} ORDER BY id DESC LIMIT ?",
                (*params, limit),
            ).fetchall()
        return {
            "items": [
                {**dict(r), "detail": json.loads(r["detail_json"] or "{}")}
                for r in rows
            ]
        }

    # ── Frontend Static SPA ─────────────────────────────────────────────────

    if FRONTEND_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")

        @app.get("/", include_in_schema=False)
        def serve_index():
            return FileResponse(FRONTEND_DIR / "index.html")

    return app


app = create_app()
