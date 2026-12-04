"""Real Git Branch, Commit, Push, GitHub/Local PR Submission, and Real Merge Engine."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import httpx

from .ast_indexer import inspect_git_meta, scan_workspace
from .db import LedgerStore, new_id, safe_git_env, utc_now_iso
from .delivery_gate import evaluate_delivery_gate
from .issue_manager import parse_github_repo

SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("GitHub Token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("GitHub Fine-Grained PAT", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{24,}\b")),
    ("OpenAI / Anthropic Key", re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_-]{20,}\b")),
    ("AWS Access Key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    (
        "Private Key PEM",
        re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH )?PRIVATE KEY-----"),
    ),
    (
        "Hardcoded Secret Literal",
        re.compile(
            r"""(?i)\b(?:api_key|secret_key|access_token|private_token|db_password)\s*=\s*["'][^"'\s]{10,}["']"""
        ),
    ),
]

DEBUG_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("Python breakpoint()", re.compile(r"\bbreakpoint\s*\(")),
    ("pdb trace", re.compile(r"\bpdb\.set_trace\s*\(|\bimport\s+pdb\b")),
    ("Debug print", re.compile(r"""\b(?:print|console\.log)\s*\(\s*["']DEBUG""")),
    (
        "Temporary TODO marker",
        re.compile(r"\b(?:FIXME|TODO)\s*:\s*REMOVE\b", re.IGNORECASE),
    ),
]

PROTECTED_POLICY_FILES = {"AGENTS.md"}


def evaluate_pr_readiness(
    store: LedgerStore,
    task_id: str,
    *,
    max_diff_lines: int = 400,
) -> dict[str, Any]:
    """Run pre-PR security, secret leak, debug residue, blast-radius, and policy checks."""
    git_status = get_git_delivery_status(store, task_id)
    gate = evaluate_delivery_gate(store, task_id)

    diff_text = git_status.get("diff_text") or ""
    added_lines: list[tuple[str, str]] = []
    added_count = 0
    deleted_count = 0
    touched_files: list[str] = list(git_status.get("dirty_files") or [])

    current_file = ""
    for line in diff_text.splitlines():
        if line.startswith("+++ b/"):
            current_file = line[6:].strip()
            if current_file and current_file not in touched_files:
                touched_files.append(current_file)
        elif line.startswith("+") and not line.startswith("+++"):
            added_count += 1
            added_lines.append((current_file or "(diff)", line[1:]))
        elif line.startswith("-") and not line.startswith("---"):
            deleted_count += 1

    secret_hits: list[dict[str, str]] = []
    debug_hits: list[dict[str, str]] = []
    for fname, content in added_lines:
        for label, pat in SECRET_PATTERNS:
            if pat.search(content):
                secret_hits.append(
                    {"file": fname, "rule": label, "snippet": content.strip()[:80]}
                )
        for label, pat in DEBUG_PATTERNS:
            if pat.search(content):
                debug_hits.append(
                    {"file": fname, "rule": label, "snippet": content.strip()[:80]}
                )

    tampered_policy = [
        f for f in touched_files if Path(f).name in PROTECTED_POLICY_FILES
    ]
    total_churn = added_count + deleted_count
    py_source_touched = [
        f
        for f in touched_files
        if f.endswith(".py") and not Path(f).name.startswith("test_")
    ]
    test_touched = [
        f
        for f in touched_files
        if "test" in Path(f).name.lower() or "/tests/" in f or f.startswith("tests/")
    ]

    checks: list[dict[str, Any]] = []
    blockers: list[str] = []
    warnings: list[str] = []

    if secret_hits:
        msg = f"检测到 {len(secret_hits)} 处疑似密钥/凭证硬编码（{secret_hits[0]['rule']} @ {secret_hits[0]['file']}），已阻断提交"
        blockers.append(msg)
        checks.append(
            {
                "id": "secret_scan",
                "title": "密钥与凭证防泄漏扫描",
                "status": "fail",
                "severity": "block",
                "detail": msg,
                "hits": secret_hits[:5],
            }
        )
    else:
        checks.append(
            {
                "id": "secret_scan",
                "title": "密钥与凭证防泄漏扫描",
                "status": "pass",
                "severity": "info",
                "detail": f"已扫描 {added_count} 行新增代码，未发现硬编码 Token / 私钥 / API Key。",
                "hits": [],
            }
        )

    if tampered_policy:
        msg = (
            f"检测到受保护策略文件被修改：{', '.join(tampered_policy)}，已阻断自动提交"
        )
        blockers.append(msg)
        checks.append(
            {
                "id": "policy_guard",
                "title": "受保护策略文件红线",
                "status": "fail",
                "severity": "block",
                "detail": msg,
                "hits": tampered_policy,
            }
        )
    else:
        checks.append(
            {
                "id": "policy_guard",
                "title": "受保护策略文件红线",
                "status": "pass",
                "severity": "info",
                "detail": "AGENTS.md 等权威策略文件未被补丁篡改。",
                "hits": [],
            }
        )

    if debug_hits:
        msg = f"发现 {len(debug_hits)} 处调试代码残留（{debug_hits[0]['rule']} @ {debug_hits[0]['file']}）"
        warnings.append(msg)
        checks.append(
            {
                "id": "debug_residue",
                "title": "调试残留检查（breakpoint/pdb/DEBUG）",
                "status": "warn",
                "severity": "warn",
                "detail": msg,
                "hits": debug_hits[:5],
            }
        )
    else:
        checks.append(
            {
                "id": "debug_residue",
                "title": "调试残留检查（breakpoint/pdb/DEBUG）",
                "status": "pass",
                "severity": "info",
                "detail": "未发现 breakpoint() / pdb / 调试日志残留。",
                "hits": [],
            }
        )

    if total_churn > max_diff_lines:
        msg = f"变更规模 {total_churn} 行（+{added_count}/-{deleted_count}）超过建议阈值 {max_diff_lines} 行，建议拆分为更小 PR"
        warnings.append(msg)
        checks.append(
            {
                "id": "diff_budget",
                "title": "Diff 爆炸半径控制",
                "status": "warn",
                "severity": "warn",
                "detail": msg,
            }
        )
    else:
        checks.append(
            {
                "id": "diff_budget",
                "title": "Diff 爆炸半径控制",
                "status": "pass",
                "severity": "info",
                "detail": f"变更共 {total_churn} 行（+{added_count}/-{deleted_count}），在 {max_diff_lines} 行安全预算内。",
            }
        )

    if py_source_touched and not test_touched and not gate["stages"]["verified"]:
        msg = "修改了业务源码但尚未补齐对应单测或通过隔离验证"
        warnings.append(msg)
        checks.append(
            {
                "id": "test_pairing",
                "title": "源码变更与单测配对",
                "status": "warn",
                "severity": "warn",
                "detail": msg,
            }
        )
    else:
        detail = (
            f"已配对测试文件（{len(test_touched)} 个）且隔离验证通过。"
            if test_touched and gate["stages"]["verified"]
            else "已通过新鲜隔离沙箱验证或无未验证业务代码变更。"
        )
        checks.append(
            {
                "id": "test_pairing",
                "title": "源码变更与单测配对",
                "status": "pass",
                "severity": "info",
                "detail": detail,
            }
        )

    cur_branch = git_status.get("current_branch", "")
    base_branch = git_status.get("base_branch", "main")
    if (
        git_status.get("is_git")
        and cur_branch == base_branch
        and git_status.get("dirty")
    ):
        msg = f"当前位于默认主干 {base_branch}，提交时将自动切换至独立特性分支"
        warnings.append(msg)
        checks.append(
            {
                "id": "branch_isolation",
                "title": "特性分支隔离卫生",
                "status": "warn",
                "severity": "warn",
                "detail": msg,
            }
        )
    else:
        checks.append(
            {
                "id": "branch_isolation",
                "title": "特性分支隔离卫生",
                "status": "pass",
                "severity": "info",
                "detail": f"当前分支 {cur_branch or 'N/A'}（基线 {base_branch}）满足隔离规范。",
            }
        )

    score = 100 - len(blockers) * 35 - len(warnings) * 10
    score = max(0, min(100, score))

    return {
        "task_id": task_id,
        "score": score,
        "ready_to_submit": len(blockers) == 0,
        "blockers": blockers,
        "warnings": warnings,
        "checks": checks,
        "added_lines": added_count,
        "deleted_lines": deleted_count,
        "touched_files": touched_files,
        "max_diff_lines": max_diff_lines,
    }


def _git(repo: Path, *args: str, timeout: int = 20) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        env=safe_git_env(),
    )


def _slugify(text: str) -> str:
    ascii_part = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return ascii_part[:28] if ascii_part else "task"


def detect_default_branch(repo: Path) -> str:
    for candidate in ("main", "master"):
        if _git(repo, "rev-parse", "--verify", candidate).returncode == 0:
            return candidate
    cur = _git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    return cur or "main"


def ensure_feature_branch(
    repo: Path, issue_number: int, title: str, explicit_branch: str = ""
) -> str:
    """Create or switch to a feature branch without discarding uncommitted edits."""
    if not (repo / ".git").exists():
        return ""
    current = _git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    target = (
        explicit_branch.strip()
        or f"rs/issue-{issue_number or 'task'}-{_slugify(title)}"
    )
    if current == target:
        return target
    if current.startswith("rs/issue-") and not explicit_branch:
        return current
    exists = _git(repo, "rev-parse", "--verify", target).returncode == 0
    res = (
        _git(repo, "checkout", target)
        if exists
        else _git(repo, "checkout", "-b", target)
    )
    if res.returncode != 0:
        return current
    return target


def get_git_delivery_status(store: LedgerStore, task_id: str) -> dict[str, Any]:
    with store.read() as conn:
        task = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if task is None:
            raise KeyError(f"Task not found: {task_id}")
        ws = conn.execute(
            "SELECT * FROM workspaces WHERE id = ?", (task["workspace_id"],)
        ).fetchone()
        prs = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM pull_requests WHERE task_id = ? ORDER BY created_at DESC LIMIT 5",
                (task_id,),
            ).fetchall()
        ]

    repo = Path(ws["repo_path"])
    git_meta = inspect_git_meta(repo) if repo.is_dir() else {"is_git": False}
    gh_repo = parse_github_repo(repo) if repo.is_dir() else None
    base_branch = detect_default_branch(repo) if git_meta.get("is_git") else "main"
    cur_branch = git_meta.get("branch", "")

    commits_ahead = 0
    branch_diff = ""
    if git_meta.get("is_git") and cur_branch and cur_branch != base_branch:
        ahead_out = _git(
            repo, "rev-list", "--count", f"{base_branch}..HEAD"
        ).stdout.strip()
        commits_ahead = int(ahead_out) if ahead_out.isdigit() else 0
        branch_diff = _git(repo, "diff", f"{base_branch}...HEAD").stdout[:30_000]

    recent_log = (
        _git(repo, "log", "-n", "5", "--pretty=format:%h|%s|%cr").stdout.splitlines()
        if git_meta.get("is_git")
        else []
    )
    commits = []
    for line in recent_log:
        parts = line.split("|", 2)
        if len(parts) == 3:
            commits.append({"sha": parts[0], "subject": parts[1], "when": parts[2]})

    settings = store.get_settings(mask_secrets=True)
    return {
        "is_git": git_meta.get("is_git", False),
        "base_branch": base_branch,
        "current_branch": cur_branch,
        "head_commit": git_meta.get("head_commit", ""),
        "dirty": git_meta.get("dirty", False),
        "dirty_files": git_meta.get("dirty_files", []),
        "diff_stat": git_meta.get("diff_stat", ""),
        "diff_text": git_meta.get("diff_text", "") or branch_diff,
        "commits_ahead": commits_ahead,
        "recent_commits": commits,
        "github_remote": f"{gh_repo[0]}/{gh_repo[1]}" if gh_repo else "",
        "github_token_set": settings["github_token_set"],
        "gh_cli_available": bool(shutil.which("gh")),
        "pull_requests": prs,
    }


def generate_pr_draft(store: LedgerStore, task_id: str) -> dict[str, Any]:
    with store.read() as conn:
        task = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if task is None:
            raise KeyError(f"Task not found: {task_id}")
        latest_cp = conn.execute(
            "SELECT * FROM checkpoints WHERE task_id = ? ORDER BY revision DESC LIMIT 1",
            (task_id,),
        ).fetchone()
        latest_ver = conn.execute(
            "SELECT * FROM verification_runs WHERE task_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (task_id,),
        ).fetchone()

    git_status = get_git_delivery_status(store, task_id)
    issue_num = task["issue_number"]
    prefix = (
        "fix"
        if any(
            k in task["title"].lower() for k in ["修复", "bug", "越界", "错误", "fix"]
        )
        else "feat"
    )
    commit_msg = f"{prefix}: {task['title']}" + (
        f" (#{issue_num})" if issue_num else ""
    )
    pr_title = f"[{prefix}] {task['title']}" + (
        f" (Closes #{issue_num})" if issue_num else ""
    )

    decisions = json.loads(latest_cp["decisions_json"]) if latest_cp else []
    completed = json.loads(latest_cp["completed_json"]) if latest_cp else []

    lines = [
        "## 变更摘要",
        f"- **任务目标**：{task['goal'] or task['title']}",
    ]
    if issue_num:
        lines.append(f"- **关联 Issue**：Closes #{issue_num}")
    if completed:
        lines.append("\n## 主要改动")
        for item in completed:
            lines.append(f"- {item}")
    if decisions:
        lines.append("\n## 关键架构决策")
        for d in decisions:
            lines.append(f"- {d}")
    if latest_ver:
        lines.extend(
            [
                "\n## 独立隔离沙箱验证回执",
                f"- **Profile**：`{latest_ver['profile_name']}`",
                f"- **状态**：`{latest_ver['status']}` (`exit_code={latest_ver['exit_code']}`, `{latest_ver['duration_ms']}ms`)",
                f"- **证据 ID**：`{latest_ver['evidence_id']}`",
                f"- **绑定源码快照**：`{latest_ver['source_snapshot_digest']}`",
            ]
        )
    if git_status.get("diff_stat"):
        lines.extend(["\n## Diff 统计", "```text", git_status["diff_stat"], "```"])

    return {
        "commit_message": commit_msg,
        "pr_title": pr_title,
        "pr_body": "\n".join(lines),
        "suggested_branch": (
            git_status["current_branch"]
            if git_status["current_branch"].startswith("rs/")
            else f"rs/issue-{issue_num or 'task'}-{_slugify(task['title'])}"
        ),
        "base_branch": git_status["base_branch"],
    }


def commit_and_submit_pr(
    store: LedgerStore,
    task_id: str,
    *,
    commit_message: str = "",
    pr_title: str = "",
    pr_body: str = "",
    branch_name: str = "",
    mode: str = "auto",
    actor: str = "operator",
) -> dict[str, Any]:
    """Commit verified changes onto a real feature branch and publish either a real GitHub PR or Local Git PR."""
    gate = evaluate_delivery_gate(store, task_id)
    if not gate["can_publish_pr"]:
        reasons = "；".join(
            b["message"]
            for b in gate["blockers"]
            if b["code"]
            in {"missing_prepared_patch", "missing_fresh_independent_verification"}
        )
        raise PermissionError(
            f"PR 提交被门禁拦截：{reasons or '必须先准备补丁并通过新鲜独立沙箱验证'}"
        )

    readiness = evaluate_pr_readiness(store, task_id)
    if not readiness["ready_to_submit"]:
        raise PermissionError("PR 安全预检拦截：" + "；".join(readiness["blockers"]))

    with store.read() as conn:
        task = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        ws = conn.execute(
            "SELECT * FROM workspaces WHERE id = ?", (task["workspace_id"],)
        ).fetchone()
        latest_ver = conn.execute(
            "SELECT * FROM verification_runs WHERE task_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (task_id,),
        ).fetchone()

    repo = Path(ws["repo_path"]).resolve()
    draft = generate_pr_draft(store, task_id)
    final_commit_msg = commit_message.strip() or draft["commit_message"]
    final_pr_title = pr_title.strip() or draft["pr_title"]
    final_pr_body = pr_body.strip() or draft["pr_body"]
    base_branch = detect_default_branch(repo)
    head_branch = ensure_feature_branch(
        repo, task["issue_number"], task["title"], explicit_branch=branch_name
    )

    # Stage & commit real changes if working tree is dirty
    status_out = _git(repo, "status", "--porcelain").stdout.strip()
    if status_out:
        _git(repo, "add", "-A")
        commit_res = _git(repo, "commit", "-m", final_commit_msg)
        if commit_res.returncode != 0:
            raise RuntimeError(
                f"Git commit 失败：{commit_res.stderr.strip() or commit_res.stdout.strip()}"
            )

    commit_sha = _git(repo, "rev-parse", "--short=12", "HEAD").stdout.strip()
    diff_stat = _git(repo, "diff", "--stat", f"{base_branch}...HEAD").stdout.strip()

    # Keep AST index aligned with committed tree
    scan_workspace(store, ws["id"], actor="pr-pipeline")

    gh_repo = parse_github_repo(repo)
    settings = store.get_settings(mask_secrets=False)
    gh_token = settings.get("github_token", "").strip()
    effective_mode = mode
    if effective_mode == "auto":
        effective_mode = (
            "github" if (gh_repo and (gh_token or shutil.which("gh"))) else "local_git"
        )

    pr_number = 0
    pr_url = ""
    if effective_mode == "github":
        if not gh_repo:
            raise ValueError(
                "当前仓库未配置 GitHub remote，无法提交远程 GitHub PR；请切换为「本地 Git PR」模式。"
            )
        owner, repo_name = gh_repo
        push_res = _git(repo, "push", "-u", "origin", head_branch, timeout=30)
        if push_res.returncode != 0:
            raise RuntimeError(
                f"git push origin {head_branch} 失败：{push_res.stderr.strip()}"
            )

        if gh_token:
            with httpx.Client(timeout=15.0) as client:
                resp = client.post(
                    f"https://api.github.com/repos/{owner}/{repo_name}/pulls",
                    headers={
                        "Authorization": f"Bearer {gh_token}",
                        "Accept": "application/vnd.github+json",
                        "User-Agent": "RepoSteward-Control-Plane",
                    },
                    json={
                        "title": final_pr_title,
                        "body": final_pr_body,
                        "head": head_branch,
                        "base": base_branch,
                    },
                )
                if resp.status_code not in (200, 201):
                    raise RuntimeError(
                        f"GitHub 创建 PR 失败 (HTTP {resp.status_code})：{resp.text[:300]}"
                    )
                data = resp.json()
                pr_number = int(data["number"])
                pr_url = data["html_url"]
        elif shutil.which("gh"):
            gh_res = subprocess.run(
                [
                    "gh",
                    "pr",
                    "create",
                    "--repo",
                    f"{owner}/{repo_name}",
                    "--base",
                    base_branch,
                    "--head",
                    head_branch,
                    "--title",
                    final_pr_title,
                    "--body",
                    final_pr_body,
                ],
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            if gh_res.returncode != 0:
                raise RuntimeError(f"gh pr create 失败：{gh_res.stderr.strip()}")
            pr_url = gh_res.stdout.strip().splitlines()[-1]
            m = re.search(r"/pull/(\d+)", pr_url)
            pr_number = int(m.group(1)) if m else 0
        else:
            raise RuntimeError(
                "请先在右上角「模型 & GitHub 配置」填写 GitHub Token 或登录本机 gh CLI。"
            )
    else:
        # Local Git PR backed by real branch & commit SHA
        with store.read() as conn:
            pr_cnt = conn.execute(
                "SELECT COUNT(*) FROM pull_requests WHERE workspace_id = ?", (ws["id"],)
            ).fetchone()[0]
        pr_number = int(pr_cnt) + 1
        pr_url = f"git://{ws['name']}/pull/{pr_number} ({head_branch} -> {base_branch} @ {commit_sha})"

    pr_id = new_id("pr")
    now = utc_now_iso()
    ev_id = latest_ver["evidence_id"] if latest_ver else ""
    snap = gate["live_snapshot_digest"]

    with store.write_tx() as conn:
        conn.execute(
            """
            INSERT INTO pull_requests(
                id, task_id, workspace_id, issue_number, mode, pr_number, title, body_markdown,
                base_branch, head_branch, commit_sha, pr_url, status,
                verification_evidence_id, snapshot_digest, diff_stat, created_at, merged_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?, ?, ?, '')
            """,
            (
                pr_id,
                task_id,
                ws["id"],
                task["issue_number"],
                effective_mode,
                pr_number,
                final_pr_title,
                final_pr_body,
                base_branch,
                head_branch,
                commit_sha,
                pr_url,
                ev_id,
                snap,
                diff_stat,
                now,
            ),
        )
        conn.execute(
            "UPDATE tasks SET pr_published = 1, pr_url = ?, status = 'submitted', updated_at = ? WHERE id = ?",
            (pr_url, now, task_id),
        )
        store.record_audit(
            conn,
            "pull_request",
            pr_id,
            "pr.submit",
            {
                "task_id": task_id,
                "mode": effective_mode,
                "branch": head_branch,
                "commit_sha": commit_sha,
                "pr_url": pr_url,
            },
            actor=actor,
        )

    return {
        "pr_id": pr_id,
        "mode": effective_mode,
        "pr_number": pr_number,
        "head_branch": head_branch,
        "base_branch": base_branch,
        "commit_sha": commit_sha,
        "pr_url": pr_url,
        "gate": evaluate_delivery_gate(store, task_id),
    }


def execute_real_merge(
    store: LedgerStore, task_id: str, actor: str = "owner"
) -> dict[str, Any]:
    """Execute a real git merge --no-ff (for local_git PRs) or record GitHub merge after all 4 gate stages pass."""
    gate = evaluate_delivery_gate(store, task_id)
    if not gate["can_merge"]:
        reasons = "；".join(b["message"] for b in gate["blockers"])
        raise PermissionError(f"合并执行被四态门禁拦截：{reasons}")

    with store.read() as conn:
        task = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        ws = conn.execute(
            "SELECT * FROM workspaces WHERE id = ?", (task["workspace_id"],)
        ).fetchone()
        pr = conn.execute(
            "SELECT * FROM pull_requests WHERE task_id = ? AND status = 'open' ORDER BY created_at DESC LIMIT 1",
            (task_id,),
        ).fetchone()

    repo = Path(ws["repo_path"]).resolve()
    merge_sha = ""
    if (
        pr is not None
        and pr["mode"] == "local_git"
        and pr["head_branch"]
        and pr["head_branch"] != pr["base_branch"]
    ):
        base = pr["base_branch"] or detect_default_branch(repo)
        co = _git(repo, "checkout", base)
        if co.returncode != 0:
            raise RuntimeError(f"切换目标分支 {base} 失败：{co.stderr.strip()}")
        mg = _git(
            repo,
            "merge",
            "--no-ff",
            pr["head_branch"],
            "-m",
            f"Merge PR #{pr['pr_number']}: {pr['title']}",
        )
        if mg.returncode != 0:
            _git(repo, "merge", "--abort")
            raise RuntimeError(
                f"Git merge 冲突，已自动中止回滚：{mg.stderr.strip() or mg.stdout.strip()}"
            )
        merge_sha = _git(repo, "rev-parse", "--short=12", "HEAD").stdout.strip()
        scan_workspace(store, ws["id"], actor="merge-pipeline")

    now = utc_now_iso()
    with store.write_tx() as conn:
        conn.execute(
            "UPDATE tasks SET status = 'merged', merged_at = ?, updated_at = ? WHERE id = ?",
            (now, now, task_id),
        )
        if pr is not None:
            conn.execute(
                "UPDATE pull_requests SET status = 'merged', merged_at = ? WHERE id = ?",
                (now, pr["id"]),
            )
        conn.execute(
            "UPDATE issues SET triage_status = 'resolved', state = 'closed', updated_at = ? WHERE linked_task_id = ?",
            (now, task_id),
        )
        store.record_audit(
            conn,
            "delivery_gate",
            task_id,
            "gate.execute_merge",
            {
                "merge_sha": merge_sha,
                "snapshot_digest": gate["live_snapshot_digest"][:12],
                "reviewer": gate["owner_reviewer"],
            },
            actor=actor,
        )

    final_gate = evaluate_delivery_gate(store, task_id)
    return {
        "merged": True,
        "merge_sha": merge_sha,
        "current_stage": final_gate["current_stage"],
        "gate": final_gate,
    }
