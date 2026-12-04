"""Trust-tiered Context Pack Assembly & Fail-Loud Budget Engine."""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .ast_indexer import check_workspace_freshness, compute_policy_digest
from .db import LedgerStore, canonical_json, new_id, sha256_hex, utc_now_iso

TRUST_TIERS = {
    "authoritative_policy": {
        "label": "权威策略红线",
        "rank": 1,
        "required_default": True,
    },
    "task_contract": {"label": "任务契约与验收", "rank": 2, "required_default": True},
    "verified_evidence": {
        "label": "独立验证与源码证据",
        "rank": 3,
        "required_default": False,
    },
    "unverified_agent_claim": {
        "label": "Agent 自述（未核验）",
        "rank": 4,
        "required_default": False,
    },
}


class ContextBudgetOverflowError(ValueError):
    """Raised loudly whenever mandatory policy/contract items exceed the caller's token budget."""

    def __init__(
        self,
        required_tokens: int,
        token_budget: int,
        required_breakdown: list[dict[str, Any]],
    ) -> None:
        self.required_tokens = required_tokens
        self.token_budget = token_budget
        self.required_breakdown = required_breakdown
        super().__init__(
            f"必填上下文 ({required_tokens} tokens) 超出预算 ({token_budget} tokens)，拒绝静默截断策略或契约红线。"
        )


@dataclass(frozen=True)
class ContextItem:
    item_id: str
    kind: str
    trust_tier: str
    title: str
    content: str
    required: bool = False
    source_path: str = ""
    evidence_id: str = ""


def estimate_tokens(text: str) -> int:
    """Deterministic mixed CJK + ASCII code token estimator."""
    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    other = len(text) - cjk
    return max(1, math.ceil(cjk * 1.15 + other / 3.6))


def assemble_context_pack(
    items: list[ContextItem], token_budget: int
) -> dict[str, Any]:
    """Assemble an immutable, trust-annotated Context Pack with fail-loud required accounting."""
    if token_budget < 64:
        raise ValueError("token_budget must be >= 64")

    required_items = [it for it in items if it.required]
    optional_items = [it for it in items if not it.required]

    required_breakdown = []
    required_tokens = 0
    for it in required_items:
        tok = estimate_tokens(it.content) + 12  # envelope overhead
        required_tokens += tok
        required_breakdown.append(
            {
                "item_id": it.item_id,
                "title": it.title,
                "trust_tier": it.trust_tier,
                "source_path": it.source_path,
                "tokens": tok,
            }
        )

    if required_tokens > token_budget:
        raise ContextBudgetOverflowError(
            required_tokens, token_budget, required_breakdown
        )

    included: list[dict[str, Any]] = []
    retrieval_clues: list[dict[str, Any]] = []
    tokens_used = 0

    for it in required_items:
        tok = estimate_tokens(it.content) + 12
        tokens_used += tok
        included.append(
            {
                **asdict(it),
                "estimated_tokens": tok,
                "trust_label": TRUST_TIERS.get(it.trust_tier, {}).get(
                    "label", it.trust_tier
                ),
            }
        )

    for it in optional_items:
        tok = estimate_tokens(it.content) + 12
        if tokens_used + tok <= token_budget:
            tokens_used += tok
            included.append(
                {
                    **asdict(it),
                    "estimated_tokens": tok,
                    "trust_label": TRUST_TIERS.get(it.trust_tier, {}).get(
                        "label", it.trust_tier
                    ),
                }
            )
        else:
            retrieval_clues.append(
                {
                    "item_id": it.item_id,
                    "title": it.title,
                    "kind": it.kind,
                    "trust_tier": it.trust_tier,
                    "source_path": it.source_path,
                    "evidence_id": it.evidence_id,
                    "estimated_tokens": tok,
                    "reason": "budget_exhausted",
                    "fetch_hint": f"mcp.evidence(evidence_id='{it.evidence_id}')"
                    if it.evidence_id
                    else f"read_file('{it.source_path}')",
                }
            )

    digest_material = canonical_json(
        {
            "token_budget": token_budget,
            "included": [
                {"id": x["item_id"], "sha": sha256_hex(x["content"])} for x in included
            ],
            "omitted": [c["item_id"] for c in retrieval_clues],
        }
    )
    pack_digest = sha256_hex(digest_material)

    return {
        "pack_digest": pack_digest,
        "token_budget": token_budget,
        "required_tokens": required_tokens,
        "tokens_used": tokens_used,
        "tokens_remaining": max(0, token_budget - tokens_used),
        "utilization_pct": round((tokens_used / token_budget) * 100, 1),
        "included_count": len(included),
        "omitted_count": len(retrieval_clues),
        "included": included,
        "retrieval_clues": retrieval_clues,
    }


def build_task_context_pack(
    store: LedgerStore,
    task_id: str,
    token_budget: int = 4000,
    client_name: str = "codex",
) -> dict[str, Any]:
    """Build a live, trust-annotated Context Pack for a task from SQLite + workspace disk."""
    with store.read() as conn:
        task = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if task is None:
            raise KeyError(f"Task not found: {task_id}")
        ws = conn.execute(
            "SELECT * FROM workspaces WHERE id = ?", (task["workspace_id"],)
        ).fetchone()
        latest_cp = conn.execute(
            "SELECT * FROM checkpoints WHERE task_id = ? ORDER BY revision DESC LIMIT 1",
            (task_id,),
        ).fetchone()
        latest_ver = conn.execute(
            "SELECT * FROM verification_runs WHERE task_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (task_id,),
        ).fetchone()
        symbols = conn.execute(
            "SELECT * FROM code_symbols WHERE workspace_id = ? ORDER BY file_path, start_line LIMIT 24",
            (task["workspace_id"],),
        ).fetchall()

    repo_path = Path(ws["repo_path"])
    policy_path = ws["policy_path"] or "AGENTS.md"
    policy_digest, policy_text = compute_policy_digest(repo_path, policy_path)
    freshness = check_workspace_freshness(store, ws["id"])

    items: list[ContextItem] = []

    # Tier 1: Authoritative Policy (REQUIRED)
    items.append(
        ContextItem(
            item_id="policy:agents_md",
            kind="policy",
            trust_tier="authoritative_policy",
            title=f"仓库安全与交付红线 ({policy_path})",
            content=policy_text.strip()
            or "1. 所有代码修改必须通过独立沙箱验证。\n2. 严禁轻信 Agent 自述作为合并依据。\n3. 严禁越界修改范围外文件。",
            required=True,
            source_path=policy_path,
        )
    )

    # Tier 2: Task Contract (REQUIRED)
    criteria = json.loads(task["acceptance_criteria_json"] or "[]")
    boundaries = json.loads(task["scope_boundaries_json"] or "[]")
    contract_text = (
        f"任务 ID: {task['id']} (Issue #{task['issue_number']})\n"
        f"标题: {task['title']}\n"
        f"当前 Revision: v{task['revision']} | 目标快照: {freshness['live_snapshot_digest'][:12]}\n"
        f"目标: {task['goal']}\n"
        f"验收标准:\n" + "\n".join(f"- {c}" for c in criteria) + "\n"
        "范围边界:\n" + "\n".join(f"- {b}" for b in boundaries)
    )
    items.append(
        ContextItem(
            item_id=f"contract:{task['id']}",
            kind="task_contract",
            trust_tier="task_contract",
            title=f"任务契约 #{task['issue_number']} · {task['title']}",
            content=contract_text,
            required=True,
            source_path=f"ledger://tasks/{task['id']}",
        )
    )

    # Tier 3: Latest Independent Verification (OPTIONAL, high priority)
    if latest_ver is not None:
        is_fresh = (
            latest_ver["source_snapshot_digest"] == freshness["live_snapshot_digest"]
        )
        ver_text = (
            f"证据 ID: {latest_ver['evidence_id']}\n"
            f"验证配置: {latest_ver['profile_name']} (exit={latest_ver['exit_code']}, {latest_ver['duration_ms']}ms)\n"
            f"状态: {latest_ver['status']} | 新鲜度: {'CURRENT (匹配当前源码)' if is_fresh else 'STALE (源码已变更，需重验)'}\n"
            f"输出摘录:\n{(latest_ver['stdout'] or latest_ver['stderr'])[:600]}"
        )
        items.append(
            ContextItem(
                item_id=f"verification:{latest_ver['id']}",
                kind="verification_evidence",
                trust_tier="verified_evidence",
                title=f"独立沙箱验证回执 ({latest_ver['profile_name']})",
                content=ver_text,
                required=False,
                source_path=f"ledger://verifications/{latest_ver['id']}",
                evidence_id=latest_ver["evidence_id"],
            )
        )

    # Tier 4: Latest Checkpoint / Agent Claims (OPTIONAL, explicitly untrusted)
    if latest_cp is not None:
        cp_text = (
            f"Checkpoint Revision: v{latest_cp['revision']} (客户端: {latest_cp['client_name']})\n"
            f"注意: 以下自述尚未经独立验证，不授予发布权限。\n"
            f"已完成(自述): {json.dumps(json.loads(latest_cp['completed_json']), ensure_ascii=False)}\n"
            f"未完成: {json.dumps(json.loads(latest_cp['remaining_json']), ensure_ascii=False)}\n"
            f"已做决定: {json.dumps(json.loads(latest_cp['decisions_json']), ensure_ascii=False)}\n"
            f"阻塞项: {json.dumps(json.loads(latest_cp['blockers_json']), ensure_ascii=False)}\n"
            f"下一步: {latest_cp['next_action']}"
        )
        items.append(
            ContextItem(
                item_id=f"checkpoint:rev{latest_cp['revision']}",
                kind="checkpoint_handoff",
                trust_tier="unverified_agent_claim",
                title=f"上轮交接 Checkpoint v{latest_cp['revision']}（未核验自述）",
                content=cp_text,
                required=False,
                source_path=f"ledger://checkpoints/{latest_cp['id']}",
            )
        )

    # Tier 3: AST Code Symbols & Bounded Snippets (OPTIONAL — trimmed cleanly under tight budgets)
    by_file: dict[str, list[Any]] = {}
    for sym in symbols:
        by_file.setdefault(sym["file_path"], []).append(sym)

    for rel_path, file_syms in by_file.items():
        full = repo_path / rel_path
        excerpt = ""
        if full.is_file():
            excerpt = full.read_text(encoding="utf-8", errors="replace")[:900]
        sym_lines = [
            f"- L{s['start_line']}-{s['end_line']} `{s['signature']}` ({s['evidence_id'][:20]}...)"
            for s in file_syms[:8]
        ]
        items.append(
            ContextItem(
                item_id=f"ast:{rel_path}",
                kind="code_evidence",
                trust_tier="verified_evidence",
                title=f"源码 AST 索引 · {rel_path}",
                content=f"文件: {rel_path}\n符号清单:\n"
                + "\n".join(sym_lines)
                + f"\n\n源码摘录:\n{excerpt}",
                required=False,
                source_path=rel_path,
                evidence_id=file_syms[0]["evidence_id"] if file_syms else "",
            )
        )

    pack = assemble_context_pack(items, token_budget=token_budget)
    pack.update(
        {
            "task_id": task_id,
            "workspace_id": ws["id"],
            "client_name": client_name,
            "revision": task["revision"],
            "live_snapshot_digest": freshness["live_snapshot_digest"],
            "policy_digest": policy_digest,
            "workspace_freshness": freshness["status"],
        }
    )
    return pack


def export_handoff_pack(
    store: LedgerStore,
    task_id: str,
    token_budget: int = 4000,
    client_name: str = "codex",
    actor: str = "operator",
) -> dict[str, Any]:
    """Persist an immutable Handoff Pack snapshot ready to pass to Codex / Claude Code."""
    pack = build_task_context_pack(
        store, task_id=task_id, token_budget=token_budget, client_name=client_name
    )
    handoff_id = new_id("ho")
    now = utc_now_iso()
    with store.write_tx() as conn:
        conn.execute(
            """
            INSERT INTO handoff_packs(
                id, task_id, client_name, token_budget, tokens_used, pack_digest,
                included_count, omitted_count, payload_json, acknowledged_at, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?)
            """,
            (
                handoff_id,
                task_id,
                client_name,
                token_budget,
                pack["tokens_used"],
                pack["pack_digest"],
                pack["included_count"],
                pack["omitted_count"],
                json.dumps(pack, ensure_ascii=False),
                now,
            ),
        )
        store.record_audit(
            conn,
            "handoff",
            handoff_id,
            "handoff.export",
            {
                "task_id": task_id,
                "client": client_name,
                "token_budget": token_budget,
                "tokens_used": pack["tokens_used"],
                "pack_digest": pack["pack_digest"],
            },
            actor=actor,
        )
    return {
        "id": handoff_id,
        "created_at": now,
        "pack": pack,
    }
