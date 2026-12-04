"""Multi-Issue Batch Maintenance Planner, Conflict Wave Scheduler & WIP Capacity Governance."""

from __future__ import annotations

import json
from typing import Any

from .db import LedgerStore, canonical_json, sha256_hex, utc_now_iso
from .issue_manager import auto_triage_issues

PRIORITY_RANK = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}


def _safe_json_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        val = json.loads(raw)
        if isinstance(val, list):
            return [str(x) for x in val if x]
    except (ValueError, TypeError):
        pass
    return []


def build_workspace_batch_plan(
    store: LedgerStore,
    workspace_id: str,
    *,
    wip_limit: int = 3,
    max_parallel: int = 2,
) -> dict[str, Any]:
    """Compute conflict-free parallel execution waves and WIP capacity governance for open Issues."""
    wip_cap = max(1, min(20, int(wip_limit)))
    par_cap = max(1, min(10, int(max_parallel)))

    with store.read() as conn:
        ws = conn.execute(
            "SELECT * FROM workspaces WHERE id = ?", (workspace_id,)
        ).fetchone()
        if ws is None:
            raise KeyError(f"Workspace not found: {workspace_id}")
        issues = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM issues WHERE workspace_id = ? ORDER BY external_number ASC",
                (workspace_id,),
            ).fetchall()
        ]
        tasks = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM tasks WHERE workspace_id = ? ORDER BY created_at DESC",
                (workspace_id,),
            ).fetchall()
        ]

    active_tasks = [t for t in tasks if t["status"] != "merged"]
    wip_count = len(active_tasks)
    over_limit = wip_count >= wip_cap
    remaining_slots = max(0, wip_cap - wip_count)

    runnable: list[dict[str, Any]] = []
    blocked: list[dict[str, Any]] = []

    for iss in issues:
        if iss["state"] == "closed" or iss["triage_status"] == "resolved":
            continue
        affected = _safe_json_list(iss.get("affected_files_json"))
        dup_of = int(iss.get("duplicate_of") or 0)
        ext_num = int(iss["external_number"])
        item = {
            "issue_id": iss["id"],
            "issue_number": ext_num,
            "title": iss["title"],
            "category": iss["category"],
            "priority": iss["priority"],
            "triage_status": iss["triage_status"],
            "linked_task_id": iss["linked_task_id"],
            "affected_files": affected,
        }
        reasons: list[str] = []
        if dup_of > 0:
            reasons.append(f"疑似与 #{dup_of} 重复，需人工去重后再排期")
        if iss["triage_status"] == "untriaged":
            reasons.append("尚未完成智能整理与 AST 影响面定位")
        if iss["triage_status"] == "in_progress" and iss["linked_task_id"]:
            reasons.append(f"已在迭代中（关联任务 {iss['linked_task_id']}）")

        if reasons:
            blocked.append({**item, "reasons": reasons})
        else:
            runnable.append(item)

    # Sort runnable by priority (P0 -> P3) then external_number
    runnable.sort(
        key=lambda x: (PRIORITY_RANK.get(x["priority"], 9), x["issue_number"])
    )

    # Pairwise file overlap graph
    overlaps: list[dict[str, Any]] = []
    overlap_map: dict[int, set[int]] = {it["issue_number"]: set() for it in runnable}
    for i in range(len(runnable)):
        f_left = set(runnable[i]["affected_files"])
        for j in range(i + 1, len(runnable)):
            f_right = set(runnable[j]["affected_files"])
            shared = sorted(f_left & f_right)
            if shared:
                l_num = runnable[i]["issue_number"]
                r_num = runnable[j]["issue_number"]
                overlaps.append(
                    {
                        "left_issue": l_num,
                        "right_issue": r_num,
                        "shared_files": shared,
                    }
                )
                overlap_map[l_num].add(r_num)
                overlap_map[r_num].add(l_num)

    # Greedy graph coloring into conflict-free parallel waves
    waves: list[dict[str, Any]] = []
    unscheduled = list(runnable)
    while unscheduled:
        wave_items: list[dict[str, Any]] = []
        wave_nums: set[int] = set()
        wave_files: set[str] = set()
        next_round: list[dict[str, Any]] = []
        for item in unscheduled:
            num = item["issue_number"]
            has_conflict = bool(overlap_map.get(num, set()) & wave_nums)
            if not has_conflict and len(wave_items) < par_cap:
                wave_items.append(item)
                wave_nums.add(num)
                wave_files.update(item["affected_files"])
            else:
                next_round.append(item)
        waves.append(
            {
                "wave": len(waves) + 1,
                "items": wave_items,
                "files": sorted(wave_files),
                "parallel_count": len(wave_items),
            }
        )
        unscheduled = next_round

    plan_payload = {
        "workspace_id": workspace_id,
        "snapshot_digest": ws["snapshot_digest"],
        "wip": {
            "active_tasks": wip_count,
            "wip_limit": wip_cap,
            "over_limit": over_limit,
            "remaining_slots": remaining_slots,
        },
        "max_parallel": par_cap,
        "runnable_count": len(runnable),
        "blocked_count": len(blocked),
        "waves": waves,
        "overlaps": overlaps,
        "blocked": blocked,
        "overlap_is_authoritative": False,
        "generated_at": utc_now_iso(),
    }
    plan_payload["batch_digest"] = sha256_hex(
        canonical_json(
            {
                "workspace_id": workspace_id,
                "snapshot_digest": ws["snapshot_digest"],
                "waves": [[it["issue_number"] for it in w["items"]] for w in waves],
                "overlaps": overlaps,
                "wip_limit": wip_cap,
                "max_parallel": par_cap,
            }
        )
    )
    return plan_payload


def batch_triage_workspace_issues(
    store: LedgerStore, workspace_id: str, *, actor: str = "batch-triage"
) -> dict[str, Any]:
    """Automatically triage all open Issues in a workspace and compute fresh conflict waves."""
    triage_res = auto_triage_issues(store, workspace_id, actor=actor)
    plan = build_workspace_batch_plan(store, workspace_id)
    return {
        "triaged_count": triage_res.get("triaged", 0),
        "duplicates_found": triage_res.get("duplicates_found", 0),
        "plan": plan,
    }
