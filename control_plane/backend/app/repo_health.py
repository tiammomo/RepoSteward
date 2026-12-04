"""Repository Health & AI-Readiness Auditor (0-100) + Connectivity Diagnostics."""

from __future__ import annotations

import ast
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import httpx

from .ast_indexer import check_workspace_freshness, inspect_git_meta, scan_workspace
from .db import LedgerStore, safe_git_env, utc_now_iso

TRACKED_SECRET_REGEX = re.compile(
    r"(?:ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{24,}|sk-(?:proj-|ant-)?[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16}|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----)"
)


def _grade(score: int) -> str:
    if score >= 92:
        return "A+"
    if score >= 82:
        return "A"
    if score >= 70:
        return "B"
    if score >= 55:
        return "C"
    return "D"


def audit_workspace_health(store: LedgerStore, workspace_id: str) -> dict[str, Any]:
    """Audit a linked repository across 8 engineering & AI-collaboration readiness dimensions (0-100)."""
    with store.read() as conn:
        ws = conn.execute(
            "SELECT * FROM workspaces WHERE id = ?", (workspace_id,)
        ).fetchone()
        if ws is None:
            raise KeyError(f"Workspace not found: {workspace_id}")
        profiles = conn.execute(
            "SELECT * FROM verification_profiles WHERE workspace_id = ?",
            (workspace_id,),
        ).fetchall()

    repo = Path(ws["repo_path"]).resolve()
    if not repo.is_dir():
        raise FileNotFoundError(f"Repository path not found: {repo}")

    fresh = check_workspace_freshness(store, workspace_id)
    git_meta = inspect_git_meta(repo)

    checks: list[dict[str, Any]] = []
    total_points = 0

    def add_check(
        cid: str,
        title: str,
        pts: int,
        max_pts: int,
        detail: str,
        action_hint: str = "",
    ) -> None:
        nonlocal total_points
        total_points += pts
        status = "pass" if pts == max_pts else ("warn" if pts > 0 else "fail")
        checks.append(
            {
                "id": cid,
                "title": title,
                "status": status,
                "points": pts,
                "max_points": max_pts,
                "detail": detail,
                "action_hint": action_hint,
            }
        )

    # 1. AI Policy File (15 pts)
    agents_file = repo / "AGENTS.md"
    claude_file = repo / "CLAUDE.md"
    if (
        agents_file.is_file()
        and len(agents_file.read_text(encoding="utf-8", errors="replace").strip()) >= 40
    ):
        add_check(
            "ai_policy",
            "AI 协作策略红线（AGENTS.md）",
            15,
            15,
            "已检测到权威 AGENTS.md 协作规则，Context Pack 将自动以最高信任级别注入。",
        )
    elif claude_file.is_file():
        add_check(
            "ai_policy",
            "AI 协作策略红线（AGENTS.md）",
            10,
            15,
            "检测到 CLAUDE.md，建议同步补齐标准 AGENTS.md 以适配多客户端。",
            "点击右侧「一键生成 AGENTS.md」补齐标准红线策略。",
        )
    else:
        add_check(
            "ai_policy",
            "AI 协作策略红线（AGENTS.md）",
            0,
            15,
            "仓库根目录缺少 AGENTS.md，Coding Agent 缺乏显式边界与禁止项约束。",
            "点击「一键生成 AGENTS.md」自动生成仓库定制策略模板。",
        )

    # 2. Test Suite Presence (15 pts)
    test_files = [
        p
        for p in repo.rglob("*.py")
        if ".git" not in p.parts
        and ".venv" not in p.parts
        and ("test_" in p.name or p.name.endswith("_test.py") or "tests" in p.parts)
    ]
    if len(test_files) >= 1:
        add_check(
            "test_suite",
            "自动化测试套件覆盖",
            15,
            15,
            f"发现 {len(test_files)} 个测试文件，可被隔离沙箱独立执行验证。",
        )
    else:
        add_check(
            "test_suite",
            "自动化测试套件覆盖",
            0,
            15,
            "未检测到 tests/ 或 test_*.py 测试文件，难以阻断 Agent 自述幻觉。",
            "在 tests/ 下补齐 pytest 或 unittest 回归用例。",
        )

    # 3. Git Hygiene (15 pts)
    has_gitignore = (repo / ".gitignore").is_file()
    if git_meta.get("is_git") and has_gitignore and git_meta.get("branch") != "HEAD":
        pts = 15 if not git_meta.get("dirty") else 12
        detail = (
            f"标准 Git 仓（分支 {git_meta['branch']}，已配 .gitignore，工作树干净）。"
            if not git_meta.get("dirty")
            else f"标准 Git 仓（分支 {git_meta['branch']}，有 {len(git_meta.get('dirty_files', []))} 个未提交变更）。"
        )
        add_check("git_hygiene", "Git 仓库与分支卫生", pts, 15, detail)
    elif git_meta.get("is_git"):
        add_check(
            "git_hygiene",
            "Git 仓库与分支卫生",
            8,
            15,
            "已初始化 Git，但缺少 .gitignore 或处于游离 HEAD 状态。",
            "补充 .gitignore 并保持在明确命名分支上开发。",
        )
    else:
        add_check(
            "git_hygiene",
            "Git 仓库与分支卫生",
            0,
            15,
            "当前目录不是 Git 仓库，无法执行特性分支隔离、Diff 审查与 PR 交付。",
            "运行 git init 并建立初始提交。",
        )

    # 4. Trusted Verification Profiles (15 pts)
    if len(profiles) >= 2:
        add_check(
            "verification_profiles",
            "受信任验证配置白名单",
            15,
            15,
            f"已注册 {len(profiles)} 组受信任 VerificationProfile（含语法与单测闭环）。",
        )
    elif len(profiles) == 1:
        add_check(
            "verification_profiles",
            "受信任验证配置白名单",
            10,
            15,
            f"已注册 1 组验证配置（{profiles[0]['name']}），建议同时覆盖单测与静态检查。",
        )
    else:
        add_check(
            "verification_profiles",
            "受信任验证配置白名单",
            0,
            15,
            "未注册任何 VerificationProfile，任务将无法通过独立验证门禁。",
        )

    # 5. AST Freshness & Parseable Python Syntax (10 pts)
    syntax_errors: list[str] = []
    py_count = 0
    for p in repo.rglob("*.py"):
        if any(
            part in {".git", ".venv", "__pycache__", "node_modules"} for part in p.parts
        ):
            continue
        py_count += 1
        try:
            ast.parse(p.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:
            syntax_errors.append(str(p.relative_to(repo)))
    if not syntax_errors and fresh["status"] == "current":
        add_check(
            "ast_freshness",
            "AST 索引新鲜度与语法健康",
            10,
            10,
            f"{py_count} 个 Python 文件语法全通过，AST 缓存与磁盘快照实时一致（CURRENT）。",
        )
    elif not syntax_errors:
        add_check(
            "ast_freshness",
            "AST 索引新鲜度与语法健康",
            6,
            10,
            f"{py_count} 个 Python 文件语法健康，但 AST 缓存已过期（STALE）。",
            "点击「重新扫描 AST」刷新索引。",
        )
    else:
        add_check(
            "ast_freshness",
            "AST 索引新鲜度与语法健康",
            0,
            10,
            f"发现 {len(syntax_errors)} 个 Python 文件存在语法错误：{', '.join(syntax_errors[:3])}",
        )

    # 6. Security Hygiene (10 pts)
    env_files = [
        str(p.relative_to(repo))
        for p in repo.glob(".env*")
        if p.is_file() and p.name not in {".env.example", ".env.sample"}
    ]
    leaked_files: list[str] = []
    for p in repo.rglob("*"):
        if (
            not p.is_file()
            or p.stat().st_size > 150_000
            or any(
                part in {".git", ".venv", "__pycache__", "node_modules"}
                for part in p.parts
            )
        ):
            continue
        if p.suffix in {".py", ".toml", ".yaml", ".yml", ".json", ".sh", ".md", ".txt"}:
            txt = p.read_text(encoding="utf-8", errors="ignore")
            if TRACKED_SECRET_REGEX.search(txt):
                leaked_files.append(str(p.relative_to(repo)))
    if not env_files and not leaked_files:
        add_check(
            "security_hygiene",
            "仓库密钥与敏感文件安全",
            10,
            10,
            "未发现明文 .env 或硬编码 API Key / 私钥泄漏。",
        )
    else:
        detail_parts = []
        if env_files:
            detail_parts.append(f"存在敏感环境文件 {', '.join(env_files[:2])}")
        if leaked_files:
            detail_parts.append(f"疑似硬编码凭证文件 {', '.join(leaked_files[:2])}")
        add_check(
            "security_hygiene",
            "仓库密钥与敏感文件安全",
            0,
            10,
            "；".join(detail_parts),
            "移除明文密钥并加入 .gitignore。",
        )

    # 7. CI/CD Automation (10 pts)
    wf_dir = repo / ".github" / "workflows"
    wf_files = list(wf_dir.glob("*.y*ml")) if wf_dir.is_dir() else []
    if wf_files:
        add_check(
            "ci_workflow",
            "CI/CD 自动化门禁配置",
            10,
            10,
            f"已配置 {len(wf_files)} 个 GitHub Actions 工作流。",
        )
    else:
        add_check(
            "ci_workflow",
            "CI/CD 自动化门禁配置",
            4,
            10,
            "暂未检测到 .github/workflows/*.yml（本地隔离沙箱仍可独立验证）。",
            "推送到 GitHub 前建议配置 CI 测试工作流。",
        )

    # 8. Docs & License (10 pts)
    has_readme = (repo / "README.md").is_file() or (repo / "README.zh-CN.md").is_file()
    has_license = (repo / "LICENSE").is_file() or (repo / "LICENSE.md").is_file()
    if has_readme and has_license:
        add_check(
            "docs_license", "项目文档与开源协议", 10, 10, "README 与 LICENSE 齐全。"
        )
    elif has_readme:
        add_check(
            "docs_license",
            "项目文档与开源协议",
            6,
            10,
            "已有 README，建议补充 LICENSE 文件。",
        )
    else:
        add_check(
            "docs_license",
            "项目文档与开源协议",
            2,
            10,
            "缺少 README.md 入口说明文档。",
        )

    return {
        "workspace_id": workspace_id,
        "workspace_name": ws["name"],
        "score": total_points,
        "grade": _grade(total_points),
        "checks": checks,
        "can_generate_agents_md": not agents_file.is_file(),
        "audited_at": utc_now_iso(),
    }


def generate_agents_policy(
    store: LedgerStore, workspace_id: str, *, actor: str = "operator"
) -> dict[str, Any]:
    """Generate a tailored AGENTS.md policy file if missing and rescan workspace AST."""
    with store.read() as conn:
        ws = conn.execute(
            "SELECT * FROM workspaces WHERE id = ?", (workspace_id,)
        ).fetchone()
        if ws is None:
            raise KeyError(f"Workspace not found: {workspace_id}")
        profiles = [
            r["name"]
            for r in conn.execute(
                "SELECT name FROM verification_profiles WHERE workspace_id = ? ORDER BY name",
                (workspace_id,),
            ).fetchall()
        ]

    repo = Path(ws["repo_path"]).resolve()
    agents_file = repo / "AGENTS.md"
    if agents_file.is_file():
        raise FileExistsError("AGENTS.md 已存在，严禁覆盖现有权威策略文件。")

    top_dirs = sorted(
        p.name
        for p in repo.iterdir()
        if p.is_dir()
        and not p.name.startswith(".")
        and p.name not in {"__pycache__", "node_modules"}
    )
    content = (
        f"# AGENTS.md — {ws['name']} 工程协作与安全红线\n\n"
        "## 1. 权威修改边界\n"
        "- 严禁修改 `AGENTS.md`、`.gitignore` 与 CI 安全门禁配置。\n"
        "- 严禁在源码或测试中硬编码任何 API Key、Token 或私钥。\n"
        "- 所有功能或 Bug 修复必须在独立特性分支上进行，保持最小 Diff 变更范围。\n\n"
        "## 2. 目录结构\n"
        + ("".join(f"- `{d}/`\n" for d in top_dirs[:8]) or "- 根目录源码\n")
        + "\n## 3. 独立验证要求\n"
        "- 保存 Checkpoint 绝不等于验证通过，严禁以模型自述绕过验证。\n"
        + (
            "- 受信任验证配置：" + ", ".join(f"`{p}`" for p in profiles) + "\n"
            if profiles
            else "- 提交 PR 前必须通过全量单元测试。\n"
        )
    )
    agents_file.write_text(content, encoding="utf-8")
    scan = scan_workspace(store, workspace_id, actor=actor)
    health = audit_workspace_health(store, workspace_id)
    with store.write_tx() as conn:
        store.record_audit(
            conn,
            "workspace",
            workspace_id,
            "workspace.generate_agents_md",
            {"score": health["score"], "snapshot": scan["snapshot_digest"][:12]},
            actor=actor,
        )
    return {"created": True, "path": str(agents_file), "health": health, "scan": scan}


def test_connectivity(store: LedgerStore) -> dict[str, Any]:
    """Run live non-destructive connectivity diagnostics for configured LLM & GitHub auth."""
    cfg = store.get_settings(mask_secrets=False)
    llm_result: dict[str, Any] = {
        "configured": bool(cfg.get("llm_api_key")),
        "base_url": cfg.get("llm_base_url", ""),
        "model": cfg.get("llm_model", ""),
        "ok": True,
        "mode": "deterministic_fallback",
        "message": "未配置外部 LLM API Key，内置零 Key 确定性自动迭代引擎已就绪。",
    }
    if cfg.get("llm_api_key"):
        base = cfg.get("llm_base_url", "").rstrip("/")
        try:
            with httpx.Client(timeout=8.0) as client:
                resp = client.get(
                    f"{base}/models",
                    headers={"Authorization": f"Bearer {cfg['llm_api_key']}"},
                )
            if resp.status_code == 200:
                llm_result.update(
                    {
                        "ok": True,
                        "mode": "llm_openai",
                        "message": f"LLM 接口连通正常（HTTP 200 · {cfg.get('llm_model')}）。",
                    }
                )
            else:
                llm_result.update(
                    {
                        "ok": False,
                        "mode": "llm_openai",
                        "message": f"LLM 接口返回 HTTP {resp.status_code}，请检查 Base URL 与 API Key。",
                    }
                )
        except (httpx.HTTPError, OSError) as exc:
            llm_result.update(
                {
                    "ok": False,
                    "mode": "llm_openai",
                    "message": f"LLM 连通失败：{exc}",
                }
            )

    gh_result: dict[str, Any] = {
        "ok": False,
        "source": "none",
        "login": "",
        "message": "未配置 GitHub Token 且本机未登录 gh CLI（仍可使用本地 Git PR 模式）。",
    }
    token = cfg.get("github_token", "").strip()
    if token:
        try:
            with httpx.Client(timeout=8.0) as client:
                resp = client.get(
                    "https://api.github.com/user",
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Accept": "application/vnd.github+json",
                        "User-Agent": "RepoSteward-Control-Plane",
                    },
                )
            if resp.status_code == 200:
                login = resp.json().get("login", "")
                gh_result.update(
                    {
                        "ok": True,
                        "source": "pat",
                        "login": login,
                        "message": f"GitHub PAT 鉴权成功（@{login}）。",
                    }
                )
            else:
                gh_result.update(
                    {
                        "ok": False,
                        "source": "pat",
                        "message": f"GitHub PAT 鉴权失败（HTTP {resp.status_code}）。",
                    }
                )
        except (httpx.HTTPError, OSError, ValueError) as exc:
            gh_result.update(
                {"ok": False, "source": "pat", "message": f"GitHub API 访问失败：{exc}"}
            )
    elif shutil.which("gh"):
        proc = subprocess.run(
            ["gh", "api", "user", "--jq", ".login"],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
            env=safe_git_env(),
        )
        if proc.returncode == 0 and proc.stdout.strip():
            login = proc.stdout.strip().splitlines()[0]
            gh_result.update(
                {
                    "ok": True,
                    "source": "gh_cli",
                    "login": login,
                    "message": f"本机 gh CLI 已登录（@{login}），支持同步远程 Issue 与提交真实 GitHub PR。",
                }
            )

    return {
        "llm": llm_result,
        "github": gh_result,
        "checked_at": utc_now_iso(),
    }
