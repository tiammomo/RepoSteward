"""Automated Coding Agent Iteration Loop: Planner -> Patcher -> Scope Check -> Checkpoint -> Sandbox Verifier."""

from __future__ import annotations

import json
import re
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from .ast_indexer import collect_inventory, inspect_git_meta, scan_workspace
from .context_engine import build_task_context_pack
from .db import LedgerStore, new_id, safe_git_env, utc_now_iso
from .delivery_gate import evaluate_delivery_gate
from .git_pr import ensure_feature_branch
from .task_ledger import save_checkpoint
from .verifier import run_isolated_verification

FORBIDDEN_EDIT_FILES = {"AGENTS.md", ".gitignore"}


def _validate_edit_path(repo: Path, rel_path: str) -> Path:
    clean = rel_path.strip().lstrip("/")
    if not clean or ".." in Path(clean).parts:
        raise ValueError(f"安全拦截：非法补丁路径 '{rel_path}'")
    if Path(clean).name in FORBIDDEN_EDIT_FILES:
        raise PermissionError(
            f"安全红线拦截：严禁自动迭代引擎修改受保护策略文件 '{clean}'"
        )
    full = (repo / clean).resolve()
    full.relative_to(repo.resolve())
    return full


def _apply_atomic_edits(repo: Path, edits: list[dict[str, str]]) -> list[str]:
    """Validate and apply atomic search-and-replace edits with all-or-nothing rollback."""
    backups: dict[Path, str | None] = {}
    touched: list[str] = []
    try:
        for ed in edits:
            rel = str(ed.get("path", "")).strip()
            search = str(ed.get("search", ""))
            replace = str(ed.get("replace", ""))
            target = _validate_edit_path(repo, rel)
            if target not in backups:
                backups[target] = (
                    target.read_text(encoding="utf-8") if target.is_file() else None
                )
            if search == "" and not target.is_file():
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(replace, encoding="utf-8")
            else:
                if not target.is_file():
                    raise ValueError(f"目标文件不存在：{rel}")
                current = target.read_text(encoding="utf-8")
                if search not in current:
                    raise ValueError(f"原子补丁匹配失败：在 {rel} 中未找到预期代码片段")
                updated = current.replace(search, replace, 1)
                target.write_text(updated, encoding="utf-8")
            if rel not in touched:
                touched.append(rel)
    except Exception:
        for path, original in backups.items():
            if original is None:
                path.unlink(missing_ok=True)
            else:
                path.write_text(original, encoding="utf-8")
        raise
    return touched


def _plan_deterministic_patch(
    repo: Path, task: dict[str, Any], last_error: str
) -> tuple[str, list[dict[str, str]]]:
    """Built-in zero-API-key deterministic auto-patcher for real bugs and demo tasks."""
    title_goal = f"{task['title']}\n{task['goal']}".lower()
    edits: list[dict[str, str]] = []

    pag_file = repo / "order_service" / "pagination.py"
    price_file = repo / "order_service" / "pricing.py"
    test_file = repo / "tests" / "test_order_service.py"

    # 1. Self-heal injected off-by-one pagination bug
    if pag_file.is_file():
        pag_src = pag_file.read_text(encoding="utf-8")
        if "offset = page * page_size" in pag_src:
            bad_line = next(
                (
                    ln
                    for ln in pag_src.splitlines()
                    if "offset = page * page_size" in ln
                ),
                "",
            )
            if bad_line:
                edits.append(
                    {
                        "path": "order_service/pagination.py",
                        "search": bad_line,
                        "replace": "    offset = (page - 1) * page_size",
                    }
                )
                return (
                    "定位到 order_service/pagination.py 中的分页偏移 off-by-one 缺陷，恢复 1-based offset = (page - 1) * page_size。",
                    edits,
                )

        # 2. Implement total_pages feature if task asks for it
        if (
            "total_pages" in title_goal or "总页数" in title_goal
        ) and "total_pages:" not in pag_src:
            edits.append(
                {
                    "path": "order_service/pagination.py",
                    "search": "    total: int\n    has_next: bool",
                    "replace": "    total: int\n    total_pages: int\n    has_next: bool",
                }
            )
            edits.append(
                {
                    "path": "order_service/pagination.py",
                    "search": "    has_next = offset + page_size < total\n    return PageSlice(\n        items=sliced,\n        page=page,\n        page_size=page_size,\n        total=total,\n        has_next=has_next,\n    )",
                    "replace": "    total_pages = (total + page_size - 1) // page_size if total > 0 else 0\n    has_next = offset + page_size < total\n    return PageSlice(\n        items=sliced,\n        page=page,\n        page_size=page_size,\n        total=total,\n        total_pages=total_pages,\n        has_next=has_next,\n    )",
                }
            )
            if test_file.is_file():
                test_src = test_file.read_text(encoding="utf-8")
                if (
                    "total_pages" not in test_src
                    and "self.assertTrue(p1.has_next)" in test_src
                ):
                    edits.append(
                        {
                            "path": "tests/test_order_service.py",
                            "search": "        self.assertTrue(p1.has_next)",
                            "replace": "        self.assertEqual(p1.total_pages, 3)\n        self.assertTrue(p1.has_next)",
                        }
                    )
            return (
                "在 PageSlice 与 paginate_items 中实现 total_pages 总页数计算，并在 tests/test_order_service.py 补齐断言。",
                edits,
            )

    # 3. Implement coupon / zero-floor protection on pricing.py if task asks for it
    if price_file.is_file() and (
        "满减" in title_goal
        or "coupon" in title_goal
        or "优惠券" in title_goal
        or "0 元" in title_goal
    ):
        price_src = price_file.read_text(encoding="utf-8")
        if "coupon_cents" not in price_src:
            edits.append(
                {
                    "path": "order_service/pricing.py",
                    "search": 'def calculate_order_total_cents(items: list[LineItem], discount_pct: float = 0.0) -> int:\n    """Compute final payable amount in integer cents without float drift."""\n    if not 0.0 <= discount_pct <= 0.8:\n        raise ValueError("discount_pct must be within [0.0, 0.8]")\n    subtotal = 0\n    for item in items:\n        if item.unit_price_cents < 0 or item.quantity <= 0:\n            raise ValueError(f"invalid line item: {item.sku}")\n        subtotal += item.unit_price_cents * item.quantity\n    return round(subtotal * (1.0 - discount_pct))',
                    "replace": 'def calculate_order_total_cents(\n    items: list[LineItem],\n    discount_pct: float = 0.0,\n    coupon_cents: int = 0,\n) -> int:\n    """Compute final payable amount in integer cents with coupon floor protection (>= 0)."""\n    if not 0.0 <= discount_pct <= 0.8:\n        raise ValueError("discount_pct must be within [0.0, 0.8]")\n    if coupon_cents < 0:\n        raise ValueError("coupon_cents must be >= 0")\n    subtotal = 0\n    for item in items:\n        if item.unit_price_cents < 0 or item.quantity <= 0:\n            raise ValueError(f"invalid line item: {item.sku}")\n        subtotal += item.unit_price_cents * item.quantity\n    discounted = round(subtotal * (1.0 - discount_pct))\n    return max(0, discounted - coupon_cents)',
                }
            )
            if test_file.is_file():
                test_src = test_file.read_text(encoding="utf-8")
                if (
                    "coupon_cents" not in test_src
                    and "self.assertEqual(calculate_order_total_cents(items, discount_pct=0.1), 4032)"
                    in test_src
                ):
                    edits.append(
                        {
                            "path": "tests/test_order_service.py",
                            "search": "        self.assertEqual(calculate_order_total_cents(items, discount_pct=0.1), 4032)",
                            "replace": "        self.assertEqual(calculate_order_total_cents(items, discount_pct=0.1), 4032)\n        self.assertEqual(calculate_order_total_cents(items, coupon_cents=500), 3980)\n        self.assertEqual(calculate_order_total_cents(items, coupon_cents=99999), 0)",
                        }
                    )
            return (
                "在 calculate_order_total_cents 中新增 coupon_cents 满减参数与 0 元下界保护，并补充对应单测。",
                edits,
            )

    # 4. If tests already pass and no bug needs patching, run verification directly
    if not last_error:
        return "当前源码已具备目标逻辑，直接进入隔离沙箱执行独立验证并核对新鲜度。", []

    return (
        "检测到验证失败日志，当前确定性规则未命中特定自动补丁，建议配置 OpenAI 兼容 LLM 引擎进行自由代码修复。",
        [],
    )


def _plan_llm_patch(
    store: LedgerStore,
    repo: Path,
    task: dict[str, Any],
    context_pack: dict[str, Any],
    last_error: str,
) -> tuple[str, list[dict[str, str]]]:
    """Call configured OpenAI-compatible Chat Completions API to generate atomic search/replace edits."""
    cfg = store.get_settings(mask_secrets=False)
    base_url = cfg.get("llm_base_url", "").rstrip("/")
    api_key = cfg.get("llm_api_key", "").strip()
    model = cfg.get("llm_model", "gpt-4o-mini").strip()

    if not base_url or not api_key:
        raise ValueError(
            "请先在右上角「模型 & GitHub 配置」填写 LLM Base URL 与 API Key，或切换为内置确定性自动迭代引擎。"
        )

    system_prompt = (
        "You are RepoSteward Patcher, a disciplined Coding Agent operating inside a policy-gated control plane. "
        "You MUST return ONLY a valid JSON object matching:\n"
        '{"plan": "concise Chinese explanation of the change", "edits": [{"path": "relative/path.py", "search": "exact existing snippet", "replace": "replacement snippet"}]}\n'
        "Rules: 1) Never edit AGENTS.md. 2) Every search snippet must match existing file contents verbatim. 3) Keep diffs minimal and testable."
    )
    user_payload = {
        "task": {"title": task["title"], "goal": task["goal"]},
        "context_items": [
            {
                "title": it["title"],
                "trust_tier": it["trust_tier"],
                "source_path": it["source_path"],
                "content": it["content"][:1800],
            }
            for it in context_pack.get("included", [])[:8]
        ],
        "previous_sandbox_failure": last_error[:2000] if last_error else "",
    }

    with httpx.Client(timeout=45.0) as client:
        resp = client.post(
            f"{base_url}/chat/completions",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": model,
                "temperature": 0.1,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {
                        "role": "user",
                        "content": json.dumps(user_payload, ensure_ascii=False),
                    },
                ],
            },
        )
        if resp.status_code != 200:
            raise RuntimeError(
                f"LLM API 请求失败 (HTTP {resp.status_code})：{resp.text[:300]}"
            )
        content = resp.json()["choices"][0]["message"]["content"]

    m = re.search(r"\{[\s\S]*\}", content)
    if not m:
        raise ValueError("LLM 返回内容未包含合法 JSON 补丁对象")
    parsed = json.loads(m.group(0))
    plan = str(parsed.get("plan") or "LLM 生成原子补丁")
    edits = parsed.get("edits") if isinstance(parsed.get("edits"), list) else []
    return plan, edits


def run_auto_iteration(
    store: LedgerStore,
    task_id: str,
    *,
    engine: str = "deterministic",
    profile_name: str = "",
    max_iterations: int = 3,
    token_budget: int = 2400,
    actor: str = "auto-iterator",
    on_event: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Execute a bounded, policy-gated automated iteration loop with sandbox feedback."""

    def emit(event_name: str, payload: dict[str, Any]) -> None:
        if on_event is not None:
            on_event({"event": event_name, "ts": utc_now_iso(), **payload})

    with store.read() as conn:
        task_row = conn.execute(
            "SELECT * FROM tasks WHERE id = ?", (task_id,)
        ).fetchone()
        if task_row is None:
            raise KeyError(f"Task not found: {task_id}")
        task = dict(task_row)
        ws = dict(
            conn.execute(
                "SELECT * FROM workspaces WHERE id = ?", (task["workspace_id"],)
            ).fetchone()
        )
        profiles = [
            dict(p)
            for p in conn.execute(
                "SELECT * FROM verification_profiles WHERE workspace_id = ? ORDER BY name",
                (ws["id"],),
            ).fetchall()
        ]

    if not profiles:
        raise ValueError(
            "当前工作区尚未注册受信任的 VerificationProfile，请先注册验证配置。"
        )

    chosen_profile = profile_name.strip() or (
        "unittest-suite"
        if any(p["name"] == "unittest-suite" for p in profiles)
        else profiles[0]["name"]
    )
    repo = Path(ws["repo_path"]).resolve()
    branch_name = ensure_feature_branch(repo, task["issue_number"], task["title"])
    max_iters = max(1, min(5, int(max_iterations)))
    cfg = store.get_settings(mask_secrets=True)
    model_name = cfg["llm_model"] if engine == "llm_openai" else "deterministic-v2"

    iter_id = new_id("iter")
    now = utc_now_iso()
    with store.write_tx() as conn:
        conn.execute(
            """
            INSERT INTO iteration_runs(
                id, task_id, workspace_id, engine, model_name, max_iterations,
                current_iteration, status, branch_name, summary, steps_json, created_at, finished_at
            ) VALUES (?, ?, ?, ?, ?, ?, 0, 'running', ?, '', '[]', ?, '')
            """,
            (
                iter_id,
                task_id,
                ws["id"],
                engine,
                model_name,
                max_iters,
                branch_name,
                now,
            ),
        )
        store.record_audit(
            conn,
            "iteration",
            iter_id,
            "iteration.start",
            {
                "task_id": task_id,
                "engine": engine,
                "profile": chosen_profile,
                "max_iterations": max_iters,
                "branch": branch_name,
            },
            actor=actor,
        )

    steps: list[dict[str, Any]] = []
    final_status = "failed"
    final_summary = ""
    last_error = ""

    emit(
        "init",
        {
            "iteration_id": iter_id,
            "branch": branch_name,
            "engine": engine,
            "model_name": model_name,
            "profile": chosen_profile,
            "max_iterations": max_iters,
        },
    )

    for round_idx in range(1, max_iters + 1):
        t0 = time.perf_counter()
        emit("round_start", {"iteration": round_idx, "phase": "构建受控 Context Pack"})
        step_rec: dict[str, Any] = {
            "iteration": round_idx,
            "plan": "",
            "edited_files": [],
            "diff_text": "",
            "checkpoint_revision": 0,
            "verification_id": "",
            "verification_status": "",
            "exit_code": -1,
            "output_tail": "",
            "error": "",
            "duration_ms": 0,
        }
        try:
            pack = build_task_context_pack(
                store,
                task_id=task_id,
                token_budget=token_budget,
                client_name=f"auto-{engine}",
            )
            emit(
                "context_ready",
                {
                    "iteration": round_idx,
                    "tokens_used": pack["tokens_used"],
                    "token_budget": token_budget,
                    "omitted_count": pack["omitted_count"],
                },
            )
            if engine == "llm_openai":
                plan, edits = _plan_llm_patch(store, repo, task, pack, last_error)
            else:
                plan, edits = _plan_deterministic_patch(repo, task, last_error)
            step_rec["plan"] = plan
            emit(
                "planned",
                {
                    "iteration": round_idx,
                    "plan": plan,
                    "edit_count": len(edits),
                },
            )

            if edits:
                touched = _apply_atomic_edits(repo, edits)
                step_rec["edited_files"] = touched
                scan_workspace(store, ws["id"], actor=actor)
                emit("patched", {"iteration": round_idx, "edited_files": touched})

            git_meta = inspect_git_meta(repo)
            step_rec["diff_text"] = git_meta.get("diff_text", "")[:12_000]

            # Save optimistic-lock checkpoint on live snapshot
            with store.read() as conn:
                cur_task = conn.execute(
                    "SELECT revision FROM tasks WHERE id = ?", (task_id,)
                ).fetchone()
            live_snap, _ = collect_inventory(repo)
            cp = save_checkpoint(
                store,
                task_id,
                expected_revision=cur_task["revision"],
                expected_snapshot=live_snap,
                idempotency_key=f"{iter_id}-r{round_idx}",
                client_name=f"auto-{engine}",
                completed=[f"[第 {round_idx} 轮] {plan}"],
                remaining=["等待隔离沙箱独立验证"] if edits else [],
                decisions=[f"使用 {engine} 引擎执行原子补丁并通过边界校验"],
                next_action=f"运行隔离沙箱验证 {chosen_profile}",
                mark_patch_prepared=True,
                agent_claimed_done=True,
                actor=actor,
            )
            step_rec["checkpoint_revision"] = cp["revision"]
            emit(
                "checkpoint_saved",
                {
                    "iteration": round_idx,
                    "revision": cp["revision"],
                    "snapshot": live_snap[:12],
                },
            )

            # Execute real isolated sandbox verification
            emit("verifying", {"iteration": round_idx, "profile": chosen_profile})
            ver = run_isolated_verification(
                store, task_id=task_id, profile_name=chosen_profile, actor=actor
            )
            step_rec["verification_id"] = ver["id"]
            step_rec["verification_status"] = ver["status"]
            step_rec["exit_code"] = ver["exit_code"]
            combined_out = (
                (ver["stdout"] or "") + ("\n" + ver["stderr"] if ver["stderr"] else "")
            ).strip()
            step_rec["output_tail"] = combined_out[-2000:]
            step_rec["duration_ms"] = int((time.perf_counter() - t0) * 1000)
            steps.append(step_rec)
            emit(
                "round_complete",
                {
                    "iteration": round_idx,
                    "verification_status": ver["status"],
                    "exit_code": ver["exit_code"],
                    "duration_ms": step_rec["duration_ms"],
                    "step": step_rec,
                },
            )

            if ver["status"] == "passed" and ver["exit_code"] == 0:
                final_status = "succeeded"
                final_summary = f"第 {round_idx} 轮迭代成功：{plan} 隔离沙箱 {chosen_profile} 全量通过（{ver['duration_ms']}ms）。"
                break
            else:
                last_error = combined_out or f"exit_code={ver['exit_code']}"
                final_summary = f"第 {round_idx} 轮沙箱验证未通过（exit={ver['exit_code']}），已保留失败现场供下轮自愈。"
        except (
            OSError,
            ValueError,
            KeyError,
            RuntimeError,
            subprocess.SubprocessError,
            httpx.HTTPError,
        ) as exc:
            step_rec["error"] = str(exc)
            step_rec["duration_ms"] = int((time.perf_counter() - t0) * 1000)
            steps.append(step_rec)
            last_error = str(exc)
            final_summary = f"第 {round_idx} 轮迭代中止：{exc}"
            emit(
                "round_error",
                {
                    "iteration": round_idx,
                    "error": str(exc),
                    "duration_ms": step_rec["duration_ms"],
                },
            )
            if engine == "deterministic":
                break

    finished = utc_now_iso()
    with store.write_tx() as conn:
        conn.execute(
            """
            UPDATE iteration_runs
            SET current_iteration = ?, status = ?, summary = ?, steps_json = ?, finished_at = ?
            WHERE id = ?
            """,
            (
                len(steps),
                final_status,
                final_summary,
                json.dumps(steps, ensure_ascii=False),
                finished,
                iter_id,
            ),
        )
        store.record_audit(
            conn,
            "iteration",
            iter_id,
            f"iteration.{final_status}",
            {"task_id": task_id, "rounds": len(steps), "summary": final_summary[:180]},
            actor=actor,
        )

    result = {
        "id": iter_id,
        "task_id": task_id,
        "engine": engine,
        "model_name": model_name,
        "branch_name": branch_name,
        "status": final_status,
        "rounds": len(steps),
        "summary": final_summary,
        "steps": steps,
        "gate": evaluate_delivery_gate(store, task_id),
    }
    emit("finished", {"result": result})
    return result


def rollback_workspace_changes(
    store: LedgerStore, workspace_id: str, actor: str = "operator"
) -> dict[str, Any]:
    with store.read() as conn:
        ws = conn.execute(
            "SELECT * FROM workspaces WHERE id = ?", (workspace_id,)
        ).fetchone()
        if ws is None:
            raise KeyError(f"Workspace not found: {workspace_id}")
    repo = Path(ws["repo_path"]).resolve()
    subprocess.run(
        ["git", "-C", str(repo), "checkout", "--", "."],
        capture_output=True,
        text=True,
        check=False,
        env=safe_git_env(),
    )
    subprocess.run(
        ["git", "-C", str(repo), "clean", "-fd"],
        capture_output=True,
        text=True,
        check=False,
        env=safe_git_env(),
    )
    scan_res = scan_workspace(store, workspace_id, actor=actor)
    with store.write_tx() as conn:
        store.record_audit(
            conn,
            "workspace",
            workspace_id,
            "workspace.rollback",
            {"snapshot": scan_res["snapshot_digest"][:12]},
            actor=actor,
        )
    return {"rolled_back": True, "scan": scan_res}


def rollback_task_workspace(
    store: LedgerStore, task_id: str, actor: str = "operator"
) -> dict[str, Any]:
    with store.read() as conn:
        task = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if task is None:
            raise KeyError(f"Task not found: {task_id}")
    res = rollback_workspace_changes(store, task["workspace_id"], actor=actor)
    return {
        "rolled_back": True,
        "task_id": task_id,
        "scan": res["scan"],
        "gate": evaluate_delivery_gate(store, task_id),
    }
