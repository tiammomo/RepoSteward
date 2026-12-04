"""Issue Triage, AST Impact Mapping, Duplicate Detection, GitHub Sync & Task Promotion."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import httpx

from .db import LedgerStore, new_id, safe_git_env, utc_now_iso
from .task_ledger import create_task

_GH_REMOTE_RE = re.compile(
    r"github\.com[:/](?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+?)(?:\.git)?$"
)


def parse_github_repo(repo_path: Path) -> tuple[str, str] | None:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_path), "remote", "get-url", "origin"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
            env=safe_git_env(),
        )
        if proc.returncode != 0:
            return None
        url = proc.stdout.strip()
        m = _GH_REMOTE_RE.search(url)
        if not m:
            return None
        return m.group("owner"), m.group("repo")
    except OSError:
        return None


def _tokenize(text: str) -> set[str]:
    lower = text.lower()
    latin = set(re.findall(r"[a-z_][a-z0-9_]{2,}", lower))
    cjk_runs = re.findall(r"[\u4e00-\u9fff]{2,}", lower)
    cjk_bigrams: set[str] = set()
    for run in cjk_runs:
        for i in range(len(run) - 1):
            cjk_bigrams.add(run[i : i + 2])
    return latin | cjk_bigrams


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    union = len(a | b)
    return inter / union if union else 0.0


def _classify_issue(title: str, body: str) -> tuple[str, str, list[str]]:
    text = f"{title}\n{body}".lower()
    if any(
        k in text
        for k in [
            "bug",
            "crash",
            "panic",
            "错误",
            "修复",
            "越界",
            "崩溃",
            "漏洞",
            "security",
            "安全",
            "注入",
            "异常",
            "漂移",
            "重复",
        ]
    ):
        category = "bug"
    elif any(
        k in text for k in ["test", "单测", "测试", "覆盖率", "pytest", "unittest"]
    ):
        category = "test"
    elif any(k in text for k in ["doc", "readme", "agents.md", "文档", "说明", "注释"]):
        category = "docs"
    elif any(k in text for k in ["refactor", "重构", "清理", "优化架构"]):
        category = "refactor"
    else:
        category = "feature"

    if any(
        k in text
        for k in [
            "p0",
            "紧急",
            "崩溃",
            "安全",
            "越权",
            "数据丢失",
            "死循环",
            "重复扣款",
            "off-by-one",
            "偏移",
        ]
    ):
        priority = "P0"
    elif category in {"bug", "feature"}:
        priority = "P1"
    else:
        priority = "P2"

    labels = [category, priority.lower()]
    if "paginat" in text or "分页" in text:
        labels.append("pagination")
    if "pric" in text or "计价" in text or "折扣" in text or "满减" in text:
        labels.append("pricing")
    if "idempoten" in text or "幂等" in text:
        labels.append("idempotency")
    return category, priority, sorted(set(labels))


def _match_ast_files(
    title: str, body: str, symbols: list[dict[str, Any]], files: list[dict[str, Any]]
) -> list[str]:
    text = f"{title}\n{body}".lower()
    tokens = _tokenize(text)
    scores: dict[str, int] = {}

    for f in files:
        fp = f["file_path"]
        fp_l = fp.lower()
        stem = Path(fp).stem.lower()
        score = 0
        if fp_l in text:
            score += 10
        if len(stem) >= 3 and stem in text:
            score += 5
        if (
            ("分页" in text and "pagination" in fp_l)
            or ("计价" in text or "满减" in text or "折扣" in text)
            and "pricing" in fp_l
        ):
            score += 8
        if (
            ("幂等" in text and "idempotency" in fp_l)
            or ("文档" in text or "规范" in text)
            and fp_l.endswith(".md")
        ):
            score += 8
        if score > 0:
            scores[fp] = scores.get(fp, 0) + score

    for s in symbols:
        sym = s["symbol_name"].lower()
        base = sym.split(".")[-1]
        if base in text or (len(base) >= 4 and base in tokens):
            fp = s["file_path"]
            scores[fp] = scores.get(fp, 0) + 9

    ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
    result = [fp for fp, _ in ranked[:4]]

    # Include corresponding test file if a source module matched
    if any(fp.startswith("order_service/") for fp in result):
        for f in files:
            fp = f["file_path"]
            if (
                fp.startswith("tests/")
                and fp.endswith(".py")
                and Path(fp).name != "__init__.py"
                and fp not in result
            ):
                result.append(fp)
                break
    return result[:5]


def _serialize_issue(row: Any) -> dict[str, Any]:
    d = dict(row)
    return {
        **d,
        "labels": json.loads(d.pop("labels_json", "[]") or "[]"),
        "affected_files": json.loads(d.pop("affected_files_json", "[]") or "[]"),
    }


def list_issues(
    store: LedgerStore, workspace_id: str = "", triage_status: str = ""
) -> list[dict[str, Any]]:
    with store.read() as conn:
        clauses = []
        params: list[Any] = []
        if workspace_id:
            clauses.append("workspace_id = ?")
            params.append(workspace_id)
        if triage_status and triage_status != "all":
            clauses.append("triage_status = ?")
            params.append(triage_status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = conn.execute(
            f"SELECT * FROM issues {where} ORDER BY CASE priority WHEN 'P0' THEN 0 WHEN 'P1' THEN 1 ELSE 2 END, external_number DESC",
            params,
        ).fetchall()
    return [_serialize_issue(r) for r in rows]


def create_issue(
    store: LedgerStore,
    workspace_id: str,
    *,
    title: str,
    body: str = "",
    external_number: int = 0,
    source: str = "local",
    category: str = "",
    priority: str = "",
    labels: list[str] | None = None,
    external_url: str = "",
    actor: str = "operator",
) -> dict[str, Any]:
    with store.read() as conn:
        ws = conn.execute(
            "SELECT * FROM workspaces WHERE id = ?", (workspace_id,)
        ).fetchone()
        if ws is None:
            raise KeyError(f"Workspace not found: {workspace_id}")
        max_num = conn.execute(
            "SELECT COALESCE(MAX(external_number), 100) FROM issues WHERE workspace_id = ?",
            (workspace_id,),
        ).fetchone()[0]

    num = external_number if external_number > 0 else int(max_num) + 1
    auto_cat, auto_prio, auto_labels = _classify_issue(title, body)
    cat = category.strip() or auto_cat
    prio = priority.strip() or auto_prio
    final_labels = labels if labels is not None else auto_labels

    issue_id = new_id("iss")
    now = utc_now_iso()
    with store.write_tx() as conn:
        conn.execute(
            """
            INSERT INTO issues(
                id, workspace_id, external_number, source, title, body, state,
                category, priority, labels_json, affected_files_json, triage_status,
                triage_summary, duplicate_of, reviewed_by, linked_task_id, external_url,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'open', ?, ?, ?, '[]', 'untriaged', '', 0, '', '', ?, ?, ?)
            """,
            (
                issue_id,
                workspace_id,
                num,
                source,
                title.strip(),
                body.strip(),
                cat,
                prio,
                json.dumps(final_labels, ensure_ascii=False),
                external_url.strip(),
                now,
                now,
            ),
        )
        store.record_audit(
            conn,
            "issue",
            issue_id,
            "issue.create",
            {
                "workspace_id": workspace_id,
                "number": num,
                "title": title.strip(),
                "source": source,
            },
            actor=actor,
        )
        row = conn.execute("SELECT * FROM issues WHERE id = ?", (issue_id,)).fetchone()
    return _serialize_issue(row)


def auto_triage_issues(
    store: LedgerStore, workspace_id: str, actor: str = "triage-engine"
) -> dict[str, Any]:
    """Classify, prioritize, map AST impact files, and detect duplicates across workspace issues."""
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
        symbols = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM code_symbols WHERE workspace_id = ?", (workspace_id,)
            ).fetchall()
        ]
        files = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM workspace_files WHERE workspace_id = ?", (workspace_id,)
            ).fetchall()
        ]

    seen_tokens: list[tuple[int, set[str], set[str]]] = []
    triaged_count = 0
    duplicates_found = 0
    now = utc_now_iso()

    with store.write_tx() as conn:
        for iss in issues:
            title = iss["title"]
            body = iss["body"]
            title_tokens = _tokenize(title)
            full_tokens = _tokenize(f"{title} {body}")

            dup_of = 0
            for prev_num, prev_title_toks, prev_full_toks in seen_tokens:
                sim = max(
                    _jaccard(title_tokens, prev_title_toks),
                    _jaccard(full_tokens, prev_full_toks),
                )
                if sim >= 0.35:
                    dup_of = prev_num
                    duplicates_found += 1
                    break
            seen_tokens.append((iss["external_number"], title_tokens, full_tokens))

            cat, prio, labels = _classify_issue(title, body)
            affected = _match_ast_files(title, body, symbols, files)

            cat_cn = {
                "bug": "缺陷修复",
                "feature": "功能迭代",
                "refactor": "架构重构",
                "test": "测试补齐",
                "docs": "文档规范",
            }.get(cat, cat)
            if dup_of:
                summary = f"[{prio} · {cat_cn}] 检测到与 Issue #{dup_of} 高度相似，建议核对后合并处理。"
            elif affected:
                summary = f"[{prio} · {cat_cn}] AST 定位受影响文件：{', '.join(affected)}；建议审阅后创建受控任务并自动迭代验证。"
            else:
                summary = f"[{prio} · {cat_cn}] 暂未命中特定 AST 符号，建议先补充复现路径或重新扫描工作区。"

            next_status = iss["triage_status"]
            if next_status == "untriaged":
                next_status = "triaged"

            conn.execute(
                """
                UPDATE issues
                SET category = ?, priority = ?, labels_json = ?, affected_files_json = ?,
                    triage_status = ?, triage_summary = ?, duplicate_of = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    cat,
                    prio,
                    json.dumps(labels, ensure_ascii=False),
                    json.dumps(affected, ensure_ascii=False),
                    next_status,
                    summary,
                    dup_of,
                    now,
                    iss["id"],
                ),
            )
            triaged_count += 1

        store.record_audit(
            conn,
            "workspace",
            workspace_id,
            "issues.auto_triage",
            {"triaged": triaged_count, "duplicates_found": duplicates_found},
            actor=actor,
        )

    return {
        "workspace_id": workspace_id,
        "triaged": triaged_count,
        "duplicates_found": duplicates_found,
        "items": list_issues(store, workspace_id=workspace_id),
    }


def sync_github_issues(
    store: LedgerStore, workspace_id: str, actor: str = "operator"
) -> dict[str, Any]:
    """Pull real open Issues from GitHub origin remote using GitHub Token or local gh CLI."""
    with store.read() as conn:
        ws = conn.execute(
            "SELECT * FROM workspaces WHERE id = ?", (workspace_id,)
        ).fetchone()
        if ws is None:
            raise KeyError(f"Workspace not found: {workspace_id}")

    repo_path = Path(ws["repo_path"])
    parsed = parse_github_repo(repo_path)
    if parsed is None:
        raise ValueError(
            "当前工作区未配置 GitHub origin remote（内置演示仓为纯本地 Git 仓库，可直接在下方「新建 Issue」或关联真实 GitHub 仓库后同步）。"
        )

    owner, repo = parsed
    settings = store.get_settings(mask_secrets=False)
    token = settings.get("github_token", "").strip()
    raw_issues: list[dict[str, Any]] = []

    # Try GitHub REST API first (works cleanly with or without PAT for public repos)
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "RepoSteward-Control-Plane",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    api_err = ""
    try:
        with httpx.Client(timeout=12.0) as client:
            resp = client.get(
                f"https://api.github.com/repos/{owner}/{repo}/issues",
                params={"state": "open", "per_page": 30},
                headers=headers,
            )
            if resp.status_code == 200:
                for item in resp.json():
                    if "pull_request" in item:
                        continue
                    raw_issues.append(
                        {
                            "number": int(item["number"]),
                            "title": item.get("title", ""),
                            "body": item.get("body") or "",
                            "labels": [
                                lb.get("name", "")
                                for lb in item.get("labels", [])
                                if isinstance(lb, dict)
                            ],
                            "url": item.get("html_url", ""),
                        }
                    )
            else:
                api_err = f"GitHub API HTTP {resp.status_code}"
    except (httpx.HTTPError, OSError, ValueError, KeyError) as exc:
        api_err = str(exc)

    # Fallback to local `gh issue list` if REST failed and gh is installed
    if not raw_issues and api_err and shutil.which("gh"):
        proc = subprocess.run(
            [
                "gh",
                "issue",
                "list",
                "--repo",
                f"{owner}/{repo}",
                "--state",
                "open",
                "--limit",
                "30",
                "--json",
                "number,title,body,labels,url",
            ],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if proc.returncode == 0:
            for item in json.loads(proc.stdout or "[]"):
                raw_issues.append(
                    {
                        "number": int(item["number"]),
                        "title": item.get("title", ""),
                        "body": item.get("body") or "",
                        "labels": [
                            lb.get("name", "")
                            for lb in item.get("labels", [])
                            if isinstance(lb, dict)
                        ],
                        "url": item.get("url", ""),
                    }
                )
            api_err = ""
        else:
            api_err = f"{api_err}; gh fallback failed: {proc.stderr.strip()}"

    if api_err and not raw_issues:
        raise RuntimeError(f"同步 GitHub Issues 失败（{owner}/{repo}）：{api_err}")

    synced = 0
    now = utc_now_iso()
    with store.write_tx() as conn:
        for item in raw_issues:
            existing = conn.execute(
                "SELECT id FROM issues WHERE workspace_id = ? AND external_number = ?",
                (workspace_id, item["number"]),
            ).fetchone()
            cat, prio, auto_labels = _classify_issue(item["title"], item["body"])
            merged_labels = sorted(set(item["labels"] + auto_labels))
            if existing:
                conn.execute(
                    """
                    UPDATE issues SET title = ?, body = ?, labels_json = ?, external_url = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        item["title"],
                        item["body"],
                        json.dumps(merged_labels, ensure_ascii=False),
                        item["url"],
                        now,
                        existing["id"],
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO issues(
                        id, workspace_id, external_number, source, title, body, state,
                        category, priority, labels_json, affected_files_json, triage_status,
                        triage_summary, duplicate_of, reviewed_by, linked_task_id, external_url,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, 'github', ?, ?, 'open', ?, ?, ?, '[]', 'untriaged', '', 0, '', '', ?, ?, ?)
                    """,
                    (
                        new_id("iss"),
                        workspace_id,
                        item["number"],
                        item["title"],
                        item["body"],
                        cat,
                        prio,
                        json.dumps(merged_labels, ensure_ascii=False),
                        item["url"],
                        now,
                        now,
                    ),
                )
            synced += 1
        store.record_audit(
            conn,
            "workspace",
            workspace_id,
            "issues.github_sync",
            {"repo": f"{owner}/{repo}", "synced": synced},
            actor=actor,
        )

    triage_res = auto_triage_issues(store, workspace_id, actor="triage-engine")
    return {"repo": f"{owner}/{repo}", "synced": synced, "items": triage_res["items"]}


def promote_issue_to_task(
    store: LedgerStore,
    issue_id: str,
    *,
    reviewed_by: str,
    create_branch: bool = True,
) -> dict[str, Any]:
    """Promote a human-reviewed Issue into a Task Contract and optionally checkout a feature branch."""
    if not reviewed_by.strip():
        raise ValueError(
            "开启任务前必须填写人工审阅人（reviewed_by），严禁未经审阅直接执行 Issue。"
        )

    with store.read() as conn:
        iss_row = conn.execute(
            "SELECT * FROM issues WHERE id = ?", (issue_id,)
        ).fetchone()
        if iss_row is None:
            raise KeyError(f"Issue not found: {issue_id}")
        iss = _serialize_issue(iss_row)
        ws = conn.execute(
            "SELECT * FROM workspaces WHERE id = ?", (iss["workspace_id"],)
        ).fetchone()

    if iss["linked_task_id"]:
        return {
            "issue": iss,
            "task_id": iss["linked_task_id"],
            "already_linked": True,
            "branch": "",
        }

    affected = iss["affected_files"] or []
    scope_boundaries = (
        [f"优先在 AST 定位文件内修改：{', '.join(affected)}"]
        if affected
        else ["仅修改与本 Issue 直接相关的业务与测试文件"]
    )
    scope_boundaries.append("严禁修改 AGENTS.md 策略红线或引入未声明第三方依赖")

    criteria = [
        f"完整实现 Issue #{iss['external_number']} 需求：{iss['title']}",
        "补充或更新对应单元测试用例",
        "隔离沙箱独立验证通过且快照与磁盘 100% 一致",
    ]
    task_res = create_task(
        store,
        iss["workspace_id"],
        title=iss["title"],
        goal=iss["body"] or iss["title"],
        issue_number=iss["external_number"],
        acceptance_criteria=criteria,
        scope_boundaries=scope_boundaries,
        actor=reviewed_by.strip(),
    )

    branch_name = ""
    if create_branch and ws is not None:
        from .git_pr import ensure_feature_branch

        branch_name = ensure_feature_branch(
            Path(ws["repo_path"]), iss["external_number"], iss["title"]
        )

    now = utc_now_iso()
    with store.write_tx() as conn:
        conn.execute(
            """
            UPDATE issues
            SET triage_status = 'in_progress', reviewed_by = ?, linked_task_id = ?, updated_at = ?
            WHERE id = ?
            """,
            (reviewed_by.strip(), task_res["id"], now, issue_id),
        )
        store.record_audit(
            conn,
            "issue",
            issue_id,
            "issue.promote_to_task",
            {
                "task_id": task_res["id"],
                "reviewed_by": reviewed_by.strip(),
                "branch": branch_name,
            },
            actor=reviewed_by.strip(),
        )
        updated_iss = _serialize_issue(
            conn.execute("SELECT * FROM issues WHERE id = ?", (issue_id,)).fetchone()
        )

    return {
        "issue": updated_iss,
        "task_id": task_res["id"],
        "branch": branch_name,
        "already_linked": False,
    }
