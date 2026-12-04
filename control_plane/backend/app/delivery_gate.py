"""Four-State PR Delivery Gate: Prepared -> Verified -> Published -> Owner-Reviewed Mergeable."""

from __future__ import annotations

from typing import Any

from .ast_indexer import check_workspace_freshness
from .db import LedgerStore, utc_now_iso
from .verifier import evaluate_evidence_applicability


def evaluate_delivery_gate(store: LedgerStore, task_id: str) -> dict[str, Any]:
    """Deterministically evaluate all 4 delivery stages without trusting Agent self-reports."""
    with store.read() as conn:
        task = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if task is None:
            raise KeyError(f"Task not found: {task_id}")
        latest_ver = conn.execute(
            "SELECT * FROM verification_runs WHERE task_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (task_id,),
        ).fetchone()
        current_prof_digest = ""
        if latest_ver is not None:
            prof = conn.execute(
                "SELECT profile_digest FROM verification_profiles WHERE id = ?",
                (latest_ver["profile_id"],),
            ).fetchone()
            if prof:
                current_prof_digest = prof["profile_digest"]

    freshness = check_workspace_freshness(store, task["workspace_id"])
    live_snap = freshness["live_snapshot_digest"]
    ev_dict = dict(latest_ver) if latest_ver is not None else None
    applicability = evaluate_evidence_applicability(
        ev_dict,
        current_snapshot_digest=live_snap,
        current_profile_digest=current_prof_digest,
    )

    prepared = bool(task["has_prepared_patch"]) or bool(
        freshness.get("git", {}).get("dirty")
    )
    verified = bool(applicability["allows_publish"])
    pr_published = bool(task["pr_published"])
    owner_reviewed = bool(task["owner_reviewed"])
    merged = bool(task["merged_at"])

    blockers: list[dict[str, str]] = []
    if not prepared:
        blockers.append(
            {
                "code": "missing_prepared_patch",
                "message": "尚未准备代码补丁（工作区无修改且未标记补丁就绪）。",
            }
        )
    if not verified:
        blockers.append(
            {
                "code": "missing_fresh_independent_verification",
                "message": applicability["reason"]
                + (
                    "（注意：Agent 自述已完成不能替代独立沙箱验证）"
                    if task["agent_claimed_done"]
                    else ""
                ),
            }
        )
    if not pr_published:
        blockers.append({"code": "pr_not_published", "message": "PR 尚未对外发布。"})
    if not owner_reviewed:
        blockers.append(
            {"code": "missing_owner_review", "message": "尚未完成人工 Owner 审阅签章。"}
        )

    can_publish_pr = prepared and verified and not merged
    can_attest_review = pr_published and verified and not merged
    can_merge = prepared and verified and pr_published and owner_reviewed and not merged

    if merged:
        current_stage = "merged"
    elif can_merge:
        current_stage = "mergeable"
    elif pr_published:
        current_stage = "published"
    elif verified:
        current_stage = "verified"
    elif prepared:
        current_stage = "prepared"
    else:
        current_stage = "draft"

    return {
        "task_id": task_id,
        "current_stage": current_stage,
        "live_snapshot_digest": live_snap,
        "workspace_freshness": freshness["status"],
        "agent_claimed_done": bool(task["agent_claimed_done"]),
        "stages": {
            "prepared": prepared,
            "verified": verified,
            "published": pr_published,
            "owner_reviewed": owner_reviewed,
            "merged": merged,
        },
        "verification": applicability,
        "can_publish_pr": can_publish_pr,
        "can_attest_review": can_attest_review,
        "can_merge": can_merge,
        "pr_url": task["pr_url"],
        "owner_reviewer": task["owner_reviewer"],
        "owner_review_note": task["owner_review_note"],
        "merged_at": task["merged_at"],
        "blockers": blockers,
    }


def publish_pr(
    store: LedgerStore, task_id: str, pr_url: str = "", actor: str = "operator"
) -> dict[str, Any]:
    gate = evaluate_delivery_gate(store, task_id)
    if not gate["can_publish_pr"]:
        reasons = "；".join(
            b["message"]
            for b in gate["blockers"]
            if b["code"]
            in {"missing_prepared_patch", "missing_fresh_independent_verification"}
        )
        raise PermissionError(f"PR 发布被门禁拦截：{reasons or '不满足发布条件'}")

    now = utc_now_iso()
    final_url = (
        pr_url.strip() or f"https://github.com/local-demo/repo/pull/{task_id[-4:]}"
    )
    with store.write_tx() as conn:
        conn.execute(
            "UPDATE tasks SET pr_published = 1, pr_url = ?, status = 'submitted', updated_at = ? WHERE id = ?",
            (final_url, now, task_id),
        )
        store.record_audit(
            conn,
            "delivery_gate",
            task_id,
            "gate.publish_pr",
            {"pr_url": final_url},
            actor=actor,
        )
    return evaluate_delivery_gate(store, task_id)


def attest_owner_review(
    store: LedgerStore,
    task_id: str,
    reviewer: str,
    note: str = "",
    actor: str = "owner",
) -> dict[str, Any]:
    gate = evaluate_delivery_gate(store, task_id)
    if not gate["can_attest_review"]:
        raise PermissionError(
            "人工审阅签章被拦截：需先具备新鲜的独立验证回执并已发布 PR。"
        )
    if not reviewer.strip():
        raise ValueError("请填写审阅人姓名或 GitHub 账号")

    now = utc_now_iso()
    with store.write_tx() as conn:
        conn.execute(
            "UPDATE tasks SET owner_reviewed = 1, owner_reviewer = ?, owner_review_note = ?, updated_at = ? WHERE id = ?",
            (reviewer.strip(), note.strip(), now, task_id),
        )
        store.record_audit(
            conn,
            "delivery_gate",
            task_id,
            "gate.owner_review",
            {"reviewer": reviewer.strip(), "note": note.strip()},
            actor=actor,
        )
    return evaluate_delivery_gate(store, task_id)


def execute_merge(
    store: LedgerStore, task_id: str, actor: str = "owner"
) -> dict[str, Any]:
    gate = evaluate_delivery_gate(store, task_id)
    if not gate["can_merge"]:
        reasons = "；".join(b["message"] for b in gate["blockers"])
        raise PermissionError(f"合并执行被四态门禁拦截：{reasons}")

    now = utc_now_iso()
    with store.write_tx() as conn:
        conn.execute(
            "UPDATE tasks SET status = 'merged', merged_at = ?, updated_at = ? WHERE id = ?",
            (now, now, task_id),
        )
        store.record_audit(
            conn,
            "delivery_gate",
            task_id,
            "gate.execute_merge",
            {
                "snapshot_digest": gate["live_snapshot_digest"][:12],
                "reviewer": gate["owner_reviewer"],
            },
            actor=actor,
        )
    return evaluate_delivery_gate(store, task_id)
