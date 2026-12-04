"""Bootstrap a real local Git repository with Python code, AGENTS.md, and unittest suite."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

from .ast_indexer import scan_workspace
from .db import LedgerStore, new_id, safe_git_env, utc_now_iso
from .issue_manager import auto_triage_issues, create_issue
from .task_ledger import create_task, save_checkpoint
from .verifier import register_verification_profile

AGENTS_MD = """# AGENTS.md — 仓库工程与安全红线

1. **禁止跳过独立验证**：Agent 自述测试通过不能作为 PR 发布或合并依据，必须由控制面在隔离沙箱内执行预注册 VerificationProfile。
2. **源码新鲜度强绑定**：验证完成后任何源码变更（哪怕 1 字节）都会令旧验证回执自动失效（Stale-on-Diff），必须重新验证。
3. **范围边界约束**：本次分页与幂等修复仅允许修改 `order_service/` 与 `tests/`，严禁修改构建配置或引入第三方外部依赖。
4. **双因子乐观锁交接**：跨会话保存 Checkpoint 必须同时携带最新 `expected_revision` 与 `expected_snapshot` 与唯一 `idempotency_key`。
"""

PAGINATION_PY = '''"""Cursor & offset pagination helpers for OrderService."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence, TypeVar

T = TypeVar("T")


@dataclass(frozen=True)
class PageSlice:
    items: list[Any]
    page: int
    page_size: int
    total: int
    has_next: bool


def paginate_items(items: Sequence[T], page: int = 1, page_size: int = 20) -> PageSlice:
    """Slice a sequence into a bounded page with strict boundary validation."""
    if page < 1:
        raise ValueError("page must be >= 1")
    if page_size < 1 or page_size > 100:
        raise ValueError("page_size must be between 1 and 100")

    total = len(items)
    offset = (page - 1) * page_size
    sliced = list(items[offset : offset + page_size])
    has_next = offset + page_size < total
    return PageSlice(
        items=sliced,
        page=page,
        page_size=page_size,
        total=total,
        has_next=has_next,
    )
'''

PRICING_PY = '''"""Deterministic order subtotal & discount calculator."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class LineItem:
    sku: str
    unit_price_cents: int
    quantity: int


def calculate_order_total_cents(items: list[LineItem], discount_pct: float = 0.0) -> int:
    """Compute final payable amount in integer cents without float drift."""
    if not 0.0 <= discount_pct <= 0.8:
        raise ValueError("discount_pct must be within [0.0, 0.8]")
    subtotal = 0
    for item in items:
        if item.unit_price_cents < 0 or item.quantity <= 0:
            raise ValueError(f"invalid line item: {item.sku}")
        subtotal += item.unit_price_cents * item.quantity
    return round(subtotal * (1.0 - discount_pct))
'''

IDEMPOTENCY_PY = '''"""In-memory idempotency ledger preventing duplicate order writes on retry."""

from __future__ import annotations

import hashlib
import json
from typing import Any


class IdempotencyConflictError(RuntimeError):
    """Raised when the same idempotency key is reused with a different payload."""


class IdempotencyLedger:
    def __init__(self) -> None:
        self._records: dict[str, tuple[str, dict[str, Any]]] = {}

    @staticmethod
    def _digest(payload: dict[str, Any]) -> str:
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    def execute(self, key: str, payload: dict[str, Any], fn) -> tuple[dict[str, Any], bool]:
        digest = self._digest(payload)
        if key in self._records:
            prev_digest, prev_result = self._records[key]
            if prev_digest != digest:
                raise IdempotencyConflictError(f"idempotency conflict for key={key}")
            return prev_result, True
        result = fn(payload)
        self._records[key] = (digest, result)
        return result, False
'''

TEST_ORDER_SERVICE_PY = '''"""Unit test suite executed inside RepoSteward isolated verification sandbox."""

from __future__ import annotations

import unittest

from order_service.idempotency import IdempotencyConflictError, IdempotencyLedger
from order_service.pagination import paginate_items
from order_service.pricing import LineItem, calculate_order_total_cents


class TestOrderService(unittest.TestCase):
    def test_pagination_boundaries(self) -> None:
        data = list(range(1, 26))
        p1 = paginate_items(data, page=1, page_size=10)
        self.assertEqual(p1.items, list(range(1, 11)))
        self.assertTrue(p1.has_next)

        p3 = paginate_items(data, page=3, page_size=10)
        self.assertEqual(p3.items, [21, 22, 23, 24, 25])
        self.assertFalse(p3.has_next)

        with self.assertRaises(ValueError):
            paginate_items(data, page=0, page_size=10)

    def test_pricing_calculation(self) -> None:
        items = [LineItem("SKU-1", 1990, 2), LineItem("SKU-2", 500, 1)]
        self.assertEqual(calculate_order_total_cents(items), 4480)
        self.assertEqual(calculate_order_total_cents(items, discount_pct=0.1), 4032)

    def test_idempotency_replay_and_conflict(self) -> None:
        ledger = IdempotencyLedger()
        calls = 0

        def create_order(payload: dict) -> dict:
            nonlocal calls
            calls += 1
            return {"order_id": f"ord-{calls}", "amount": payload["amount"]}

        first, replayed1 = ledger.execute("req-001", {"amount": 100}, create_order)
        second, replayed2 = ledger.execute("req-001", {"amount": 100}, create_order)
        self.assertFalse(replayed1)
        self.assertTrue(replayed2)
        self.assertEqual(first, second)
        self.assertEqual(calls, 1)

        with self.assertRaises(IdempotencyConflictError):
            ledger.execute("req-001", {"amount": 200}, create_order)


if __name__ == "__main__":
    unittest.main()
'''


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=False,
        env=safe_git_env(),
    )


def materialize_demo_repo(demo_dir: Path, *, reset: bool = False) -> Path:
    """Create a real local Git repository for hands-on control plane verification."""
    if reset and demo_dir.exists():
        shutil.rmtree(demo_dir)

    if (demo_dir / ".git").is_dir() and not reset:
        return demo_dir

    demo_dir.mkdir(parents=True, exist_ok=True)
    (demo_dir / "order_service").mkdir(exist_ok=True)
    (demo_dir / "tests").mkdir(exist_ok=True)

    (demo_dir / "AGENTS.md").write_text(AGENTS_MD, encoding="utf-8")
    (demo_dir / "README.md").write_text(
        "# Demo Order Service\n\nRepoSteward 控制面内置的真实本地 Git 演示仓库，包含分页、计价与幂等账本模块及完整单测。\n",
        encoding="utf-8",
    )
    (demo_dir / "order_service" / "__init__.py").write_text(
        '"""Demo order service package."""\n', encoding="utf-8"
    )
    (demo_dir / "order_service" / "pagination.py").write_text(
        PAGINATION_PY, encoding="utf-8"
    )
    (demo_dir / "order_service" / "pricing.py").write_text(PRICING_PY, encoding="utf-8")
    (demo_dir / "order_service" / "idempotency.py").write_text(
        IDEMPOTENCY_PY, encoding="utf-8"
    )
    (demo_dir / "tests" / "__init__.py").write_text("", encoding="utf-8")
    (demo_dir / "tests" / "test_order_service.py").write_text(
        TEST_ORDER_SERVICE_PY, encoding="utf-8"
    )

    _git(demo_dir, "init", "-b", "main")
    _git(demo_dir, "config", "user.name", "RepoSteward Demo")
    _git(demo_dir, "config", "user.email", "demo@reposteward.local")
    _git(demo_dir, "add", ".")
    _git(
        demo_dir, "commit", "-m", "feat: initialize demo order service with unit tests"
    )
    return demo_dir


def seed_if_empty(
    store: LedgerStore, demo_dir: Path, *, force_reset: bool = False
) -> dict[str, Any]:
    """Ensure the control plane has a ready-to-use real workspace, profiles, task, and checkpoint."""
    with store.read() as conn:
        count = conn.execute("SELECT COUNT(*) FROM workspaces").fetchone()[0]
    if count > 0 and not force_reset:
        return {"seeded": False, "workspace_count": count}

    if force_reset:
        with store.write_tx() as conn:
            conn.execute("DELETE FROM workspaces")
            conn.execute("DELETE FROM audit_logs")

    repo_path = materialize_demo_repo(demo_dir, reset=force_reset).resolve()
    ws_id = new_id("ws")
    now = utc_now_iso()
    with store.write_tx() as conn:
        conn.execute(
            """
            INSERT INTO workspaces(id, name, repo_path, description, policy_path, created_at, updated_at)
            VALUES (?, ?, ?, ?, 'AGENTS.md', ?, ?)
            """,
            (
                ws_id,
                "order-service-demo",
                str(repo_path),
                "内置真实本地 Git 演示仓：可直接体验 AST 扫描、Context 预算裁剪、乐观锁交接、隔离沙箱单测与 Stale-on-Diff 门禁。",
                now,
                now,
            ),
        )
        store.record_audit(
            conn,
            "workspace",
            ws_id,
            "workspace.link",
            {"repo_path": str(repo_path)},
            actor="bootstrap",
        )

    scan_res = scan_workspace(store, ws_id, actor="bootstrap")

    register_verification_profile(
        store,
        ws_id,
        name="unittest-suite",
        description="在隔离沙箱内执行全量 Python unittest 单测套件（零外部依赖）",
        command=["{{PYTHON}}", "-m", "unittest", "discover", "-s", "tests", "-v"],
        timeout_seconds=30,
        actor="bootstrap",
    )
    register_verification_profile(
        store,
        ws_id,
        name="compile-check",
        description="在隔离沙箱内执行全仓 Python 字节码语法校验",
        command=["{{PYTHON}}", "-m", "compileall", "-q", "order_service", "tests"],
        timeout_seconds=20,
        actor="bootstrap",
    )

    task_res = create_task(
        store,
        ws_id,
        issue_number=104,
        title="修复订单分页边界校验并补齐幂等重放单测",
        goal="确保 paginate_items 在页码越界时严格报错、末页 has_next 准确，并验证 IdempotencyLedger 重试零重复与冲突拦截。",
        acceptance_criteria=[
            "paginate_items 对 page < 1 与 page_size > 100 抛出 ValueError",
            "IdempotencyLedger 相同幂等键重放不重复执行回调，不同载荷抛出 IdempotencyConflictError",
            "独立隔离沙箱运行 unittest-suite 全量通过且快照摘要与磁盘 100% 一致",
        ],
        scope_boundaries=[
            "仅允许改动 order_service/ 与 tests/ 目录",
            "禁止引入第三方依赖或修改 AGENTS.md 红线",
        ],
        actor="bootstrap",
    )

    save_checkpoint(
        store,
        task_res["id"],
        expected_revision=1,
        expected_snapshot=scan_res["snapshot_digest"],
        idempotency_key="bootstrap-cp-v1",
        client_name="claude-code",
        completed=[
            "完成 order_service/pagination.py 边界校验与末页 has_next 计算",
            "补齐 tests/test_order_service.py 中分页、计价与幂等冲突 3 组测试",
        ],
        remaining=[
            "在隔离沙箱内运行受信任的 unittest-suite 获取独立验证回执",
            "发布 PR 并完成 Owner 人工审阅签章",
        ],
        decisions=[
            "计价金额全程使用整数分（cents）避免浮点精度漂移",
            "幂等账本通过 canonical JSON SHA-256 校验载荷一致性",
        ],
        blockers=[],
        next_action="在控制面触发 unittest-suite 隔离验证，通过后解锁 PR 发布门禁。",
        agent_claims={"self_reported_tests": "3 passed (unverified agent claim)"},
        mark_patch_prepared=True,
        agent_claimed_done=True,
        actor="claude-code",
    )

    # Seed realistic Issues for the Issue Triage Center (including 2 actionable features our Auto-Iterator can implement end-to-end!)
    iss104 = create_issue(
        store,
        ws_id,
        external_number=104,
        title="修复订单分页边界校验并补齐幂等重放单测",
        body="paginate_items 需严格拦截 page < 1 与 page_size > 100，并补齐 IdempotencyLedger 重复提交与载荷冲突单测。",
        actor="bootstrap",
    )
    create_issue(
        store,
        ws_id,
        external_number=105,
        title="calculate_order_total_cents 新增满减优惠券 coupon_cents 与 0 元下界保护",
        body="业务接入满减券后，需要在 order_service/pricing.py 的 calculate_order_total_cents 中支持可选参数 coupon_cents（单位分，不可为负），并在优惠金额超过折后价时保证最终应付金额不低于 0 元，同步补齐 tests/test_order_service.py 单测。",
        actor="bootstrap",
    )
    create_issue(
        store,
        ws_id,
        external_number=106,
        title="paginate_items 返回值 PageSlice 新增 total_pages 总页数字段并补充单测",
        body="前端分页条需要总页数展示，请在 order_service/pagination.py 的 PageSlice 中新增 total_pages: int 字段（空列表为 0），并在 tests/test_order_service.py 补齐断言。",
        actor="bootstrap",
    )
    create_issue(
        store,
        ws_id,
        external_number=107,
        title="补充 order_service 分页边界校验与幂等重放单测文档",
        body="和分页边界校验与幂等重放相关的重复 Issue 示例，可用于演示自动查重整理。",
        actor="bootstrap",
    )

    auto_triage_issues(store, ws_id, actor="bootstrap")

    # Link Issue #104 to the bootstrapped task
    with store.write_tx() as conn:
        conn.execute(
            "UPDATE issues SET triage_status = 'in_progress', reviewed_by = 'tiammomo', linked_task_id = ? WHERE id = ?",
            (task_res["id"], iss104["id"]),
        )

    return {"seeded": True, "workspace_id": ws_id, "task_id": task_res["id"]}
