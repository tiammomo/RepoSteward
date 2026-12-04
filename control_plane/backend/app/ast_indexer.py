"""AST Static Code Understanding, Double-Inventory Freshness, and Bounded Code Evidence."""

from __future__ import annotations

import ast
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .db import LedgerStore, new_id, safe_git_env, sha256_hex, utc_now_iso

IGNORED_DIRS = {
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "__pycache__",
    "node_modules",
    "dist",
    "build",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    ".reposteward",
    ".next",
    ".nuxt",
    "target",
}

ALLOWED_EXTS = {
    ".py": "python",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".js": "javascript",
    ".jsx": "javascript",
    ".vue": "vue",
    ".go": "go",
    ".rs": "rust",
    ".md": "markdown",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".json": "json",
    ".sql": "sql",
    ".sh": "shell",
}

MAX_FILE_BYTES = 512_000
MAX_SCAN_FILES = 600


@dataclass(frozen=True)
class FileFingerprint:
    rel_path: str
    content_sha256: str
    size_bytes: int
    line_count: int
    language: str


@dataclass(frozen=True)
class SymbolRecord:
    file_path: str
    symbol_name: str
    symbol_kind: str
    start_line: int
    end_line: int
    signature: str
    docstring: str
    content_sha256: str
    evidence_id: str


def _run_git(repo_path: Path, args: list[str]) -> str:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_path), *args],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
            env=safe_git_env(),
        )
        if proc.returncode == 0:
            return proc.stdout.strip()
    except OSError:
        pass
    return ""


def inspect_git_meta(repo_path: Path) -> dict[str, Any]:
    branch = _run_git(repo_path, ["rev-parse", "--abbrev-ref", "HEAD"]) or "detached"
    head = _run_git(repo_path, ["rev-parse", "--short=12", "HEAD"])
    status_raw = _run_git(repo_path, ["status", "--porcelain"])
    dirty_files = (
        [line for line in status_raw.splitlines() if line.strip()] if status_raw else []
    )
    diff_stat = _run_git(repo_path, ["diff", "--stat"])
    diff_text = _run_git(repo_path, ["diff", "--unified=3"])
    if len(diff_text) > 40_000:
        diff_text = diff_text[:40_000] + "\n... (diff truncated at 40KB)"
    return {
        "is_git": bool(head),
        "branch": branch,
        "head_commit": head,
        "dirty": len(dirty_files) > 0,
        "dirty_files": dirty_files[:50],
        "diff_stat": diff_stat,
        "diff_text": diff_text,
    }


def collect_inventory(repo_path: Path) -> tuple[str, list[FileFingerprint]]:
    """Deterministically walk tracked source files and compute a 64-char SHA-256 snapshot digest."""
    root = repo_path.resolve()
    files: list[FileFingerprint] = []

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d for d in dirnames if d not in IGNORED_DIRS and not d.startswith(".")
        )
        for fname in sorted(filenames):
            if fname.startswith(".") and fname not in {".env.example"}:
                continue
            ext = Path(fname).suffix.lower()
            if ext not in ALLOWED_EXTS:
                continue
            full = Path(dirpath) / fname
            if full.is_symlink():
                continue
            try:
                stat = full.stat()
                if stat.st_size > MAX_FILE_BYTES:
                    continue
                raw = full.read_bytes()
            except OSError:
                continue
            rel = full.relative_to(root).as_posix()
            digest = sha256_hex(raw)
            line_count = raw.count(b"\n") + (
                1 if raw and not raw.endswith(b"\n") else 0
            )
            files.append(
                FileFingerprint(
                    rel_path=rel,
                    content_sha256=digest,
                    size_bytes=len(raw),
                    line_count=line_count,
                    language=ALLOWED_EXTS[ext],
                )
            )
            if len(files) >= MAX_SCAN_FILES:
                break
        if len(files) >= MAX_SCAN_FILES:
            break

    files.sort(key=lambda f: f.rel_path)
    manifest = "\n".join(f"{f.rel_path}:{f.content_sha256}" for f in files)
    snapshot_digest = sha256_hex(manifest)
    return snapshot_digest, files


def compute_policy_digest(
    repo_path: Path, policy_path: str = "AGENTS.md"
) -> tuple[str, str]:
    target = (repo_path / policy_path).resolve()
    try:
        target.relative_to(repo_path.resolve())
    except ValueError:
        return "", ""
    if not target.is_file():
        return "", ""
    text = target.read_text(encoding="utf-8", errors="replace")
    return sha256_hex(text), text


def _extract_python_symbols(
    rel_path: str, source: str, file_sha: str
) -> list[SymbolRecord]:
    symbols: list[SymbolRecord] = []
    try:
        tree = ast.parse(source, filename=rel_path)
    except SyntaxError:
        return symbols

    lines = source.splitlines()

    def make_record(node: ast.AST, name: str, kind: str, sig: str) -> SymbolRecord:
        start = getattr(node, "lineno", 1)
        end = getattr(node, "end_lineno", start) or start
        snippet = "\n".join(lines[start - 1 : end])
        sym_sha = sha256_hex(f"{rel_path}:{start}:{end}:{snippet}")
        doc = (
            (ast.get_docstring(node) or "").strip().splitlines()[0]
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and ast.get_docstring(node)
            else ""
        )
        return SymbolRecord(
            file_path=rel_path,
            symbol_name=name,
            symbol_kind=kind,
            start_line=start,
            end_line=end,
            signature=sig,
            docstring=doc[:160],
            content_sha256=file_sha,
            evidence_id=f"code:{sym_sha}",
        )

    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            bases = ", ".join(ast.unparse(b) for b in node.bases) if node.bases else ""
            sig = f"class {node.name}({bases})" if bases else f"class {node.name}"
            symbols.append(make_record(node, node.name, "class", sig))
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    args = ast.unparse(child.args)
                    prefix = (
                        "async def "
                        if isinstance(child, ast.AsyncFunctionDef)
                        else "def "
                    )
                    ret = f" -> {ast.unparse(child.returns)}" if child.returns else ""
                    symbols.append(
                        make_record(
                            child,
                            f"{node.name}.{child.name}",
                            "method",
                            f"{prefix}{child.name}({args}){ret}",
                        )
                    )
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = ast.unparse(node.args)
            prefix = "async def " if isinstance(node, ast.AsyncFunctionDef) else "def "
            ret = f" -> {ast.unparse(node.returns)}" if node.returns else ""
            symbols.append(
                make_record(
                    node, node.name, "function", f"{prefix}{node.name}({args}){ret}"
                )
            )

    return symbols


_GENERIC_DEF_RE = re.compile(
    r"^\s*(?:export\s+)?(?:async\s+)?(?:function|class|func|type|interface)\s+([A-Za-z_][A-Za-z0-9_]*)"
)


def _extract_generic_symbols(
    rel_path: str, source: str, file_sha: str
) -> list[SymbolRecord]:
    symbols: list[SymbolRecord] = []
    lines = source.splitlines()
    for idx, line in enumerate(lines, start=1):
        match = _GENERIC_DEF_RE.match(line)
        if not match:
            continue
        name = match.group(1)
        end = min(len(lines), idx + 15)
        snippet = "\n".join(lines[idx - 1 : end])
        sym_sha = sha256_hex(f"{rel_path}:{idx}:{end}:{snippet}")
        kind = (
            "class"
            if "class " in line
            else "type"
            if ("type " in line or "interface " in line)
            else "function"
        )
        symbols.append(
            SymbolRecord(
                file_path=rel_path,
                symbol_name=name,
                symbol_kind=kind,
                start_line=idx,
                end_line=end,
                signature=line.strip()[:140],
                docstring="",
                content_sha256=file_sha,
                evidence_id=f"code:{sym_sha}",
            )
        )
    return symbols


def scan_workspace(
    store: LedgerStore, workspace_id: str, actor: str = "operator"
) -> dict[str, Any]:
    """Perform double-inventory race-guarded AST scan and refresh rebuildable cache tables."""
    with store.read() as conn:
        ws = conn.execute(
            "SELECT * FROM workspaces WHERE id = ?", (workspace_id,)
        ).fetchone()
        if ws is None:
            raise KeyError(f"Workspace not found: {workspace_id}")
        repo_path = Path(ws["repo_path"])
        policy_path = ws["policy_path"] or "AGENTS.md"

    if not repo_path.is_dir():
        raise FileNotFoundError(f"Repository directory does not exist: {repo_path}")

    # Double-inventory race check (before & after AST extraction)
    before_digest, files = collect_inventory(repo_path)
    symbols: list[SymbolRecord] = []
    for f in files:
        full = repo_path / f.rel_path
        try:
            text = full.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if f.language == "python":
            symbols.extend(_extract_python_symbols(f.rel_path, text, f.content_sha256))
        elif f.language in {"typescript", "javascript", "go", "rust"}:
            symbols.extend(_extract_generic_symbols(f.rel_path, text, f.content_sha256))

    after_digest, _ = collect_inventory(repo_path)
    if before_digest != after_digest:
        raise RuntimeError(
            "Workspace changed mid-scan (double-inventory race detected); please retry scan."
        )

    policy_digest, _ = compute_policy_digest(repo_path, policy_path)
    git_meta = inspect_git_meta(repo_path)
    now = utc_now_iso()
    scope_digest = sha256_hex(f"{workspace_id}:{repo_path.resolve()}:{policy_digest}")

    with store.write_tx() as conn:
        conn.execute("DELETE FROM code_symbols WHERE workspace_id = ?", (workspace_id,))
        conn.execute(
            "DELETE FROM workspace_files WHERE workspace_id = ?", (workspace_id,)
        )
        conn.executemany(
            """
            INSERT INTO workspace_files(workspace_id, file_path, content_sha256, size_bytes, line_count, language)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    workspace_id,
                    f.rel_path,
                    f.content_sha256,
                    f.size_bytes,
                    f.line_count,
                    f.language,
                )
                for f in files
            ],
        )
        conn.executemany(
            """
            INSERT INTO code_symbols(
                id, workspace_id, file_path, symbol_name, symbol_kind,
                start_line, end_line, signature, docstring, content_sha256, evidence_id, snapshot_digest
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    new_id("sym"),
                    workspace_id,
                    s.file_path,
                    s.symbol_name,
                    s.symbol_kind,
                    s.start_line,
                    s.end_line,
                    s.signature,
                    s.docstring,
                    s.content_sha256,
                    s.evidence_id,
                    after_digest,
                )
                for s in symbols
            ],
        )
        conn.execute(
            """
            UPDATE workspaces
            SET git_branch = ?, head_commit = ?, snapshot_digest = ?, policy_digest = ?,
                file_count = ?, symbol_count = ?, scope_digest = ?, last_scanned_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                git_meta["branch"],
                git_meta["head_commit"],
                after_digest,
                policy_digest,
                len(files),
                len(symbols),
                scope_digest,
                now,
                now,
                workspace_id,
            ),
        )
        store.record_audit(
            conn,
            "workspace",
            workspace_id,
            "workspace.scan",
            {
                "snapshot_digest": after_digest,
                "policy_digest": policy_digest,
                "file_count": len(files),
                "symbol_count": len(symbols),
            },
            actor=actor,
        )

    return {
        "workspace_id": workspace_id,
        "snapshot_digest": after_digest,
        "policy_digest": policy_digest,
        "scope_digest": scope_digest,
        "file_count": len(files),
        "symbol_count": len(symbols),
        "freshness": "current",
        "scanned_at": now,
    }


def check_workspace_freshness(store: LedgerStore, workspace_id: str) -> dict[str, Any]:
    """Read-only live freshness comparison between cached SQLite AST index and real disk state."""
    with store.read() as conn:
        ws = conn.execute(
            "SELECT * FROM workspaces WHERE id = ?", (workspace_id,)
        ).fetchone()
        if ws is None:
            raise KeyError(f"Workspace not found: {workspace_id}")
        cached_files = {
            r["file_path"]: r["content_sha256"]
            for r in conn.execute(
                "SELECT file_path, content_sha256 FROM workspace_files WHERE workspace_id = ?",
                (workspace_id,),
            )
        }

    repo_path = Path(ws["repo_path"])
    if not repo_path.is_dir():
        return {
            "workspace_id": workspace_id,
            "status": "missing_path",
            "cached_snapshot_digest": ws["snapshot_digest"],
            "live_snapshot_digest": "",
            "changed_files": [],
            "added_files": [],
            "deleted_files": [],
            "policy_changed": False,
        }

    live_digest, live_files = collect_inventory(repo_path)
    live_map = {f.rel_path: f.content_sha256 for f in live_files}
    live_policy_digest, _ = compute_policy_digest(
        repo_path, ws["policy_path"] or "AGENTS.md"
    )

    changed = sorted(
        p for p, h in live_map.items() if p in cached_files and cached_files[p] != h
    )
    added = sorted(p for p in live_map if p not in cached_files)
    deleted = sorted(p for p in cached_files if p not in live_map)

    if not ws["snapshot_digest"]:
        status = "not_scanned"
    elif (
        live_digest == ws["snapshot_digest"]
        and live_policy_digest == ws["policy_digest"]
    ):
        status = "current"
    else:
        status = "stale"

    return {
        "workspace_id": workspace_id,
        "status": status,
        "cached_snapshot_digest": ws["snapshot_digest"],
        "live_snapshot_digest": live_digest,
        "cached_policy_digest": ws["policy_digest"],
        "live_policy_digest": live_policy_digest,
        "policy_changed": live_policy_digest != ws["policy_digest"],
        "changed_files": changed,
        "added_files": added,
        "deleted_files": deleted,
        "git": inspect_git_meta(repo_path),
    }


def read_code_evidence(
    store: LedgerStore,
    workspace_id: str,
    evidence_id: str,
    context_lines: int = 4,
) -> dict[str, Any]:
    """Fetch bounded line-numbered snippet for a code:<sha256> evidence ID and verify live freshness."""
    with store.read() as conn:
        ws = conn.execute(
            "SELECT * FROM workspaces WHERE id = ?", (workspace_id,)
        ).fetchone()
        if ws is None:
            raise KeyError(f"Workspace not found: {workspace_id}")
        sym = conn.execute(
            "SELECT * FROM code_symbols WHERE workspace_id = ? AND evidence_id = ?",
            (workspace_id, evidence_id),
        ).fetchone()
        if sym is None:
            raise KeyError(f"Evidence not found: {evidence_id}")

    repo_path = Path(ws["repo_path"]).resolve()
    file_path = (repo_path / sym["file_path"]).resolve()
    file_path.relative_to(repo_path)  # prevent traversal

    if not file_path.is_file():
        return {
            "evidence_id": evidence_id,
            "status": "stale_missing_file",
            "file_path": sym["file_path"],
            "symbol_name": sym["symbol_name"],
            "start_line": sym["start_line"],
            "end_line": sym["end_line"],
            "lines": [],
        }

    raw = file_path.read_bytes()
    live_file_sha = sha256_hex(raw)
    text_lines = raw.decode("utf-8", errors="replace").splitlines()
    start = max(1, sym["start_line"] - context_lines)
    end = min(len(text_lines), sym["end_line"] + context_lines)
    bounded = [
        {
            "line": ln,
            "text": text_lines[ln - 1],
            "highlight": sym["start_line"] <= ln <= sym["end_line"],
        }
        for ln in range(start, end + 1)
    ]

    return {
        "evidence_id": evidence_id,
        "status": "current_source"
        if live_file_sha == sym["content_sha256"]
        else "stale_source",
        "file_path": sym["file_path"],
        "symbol_name": sym["symbol_name"],
        "symbol_kind": sym["symbol_kind"],
        "signature": sym["signature"],
        "start_line": sym["start_line"],
        "end_line": sym["end_line"],
        "cached_file_sha256": sym["content_sha256"],
        "live_file_sha256": live_file_sha,
        "lines": bounded,
    }
