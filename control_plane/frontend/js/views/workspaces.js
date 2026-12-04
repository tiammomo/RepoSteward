import { api } from "../api.js";
import { ICONS } from "../icons.js";
import { copyText, esc, fmtTime, freshnessBadge, openModal, shortHash, showToast } from "../ui.js";

export async function renderWorkspaces(root, ctx) {
  const { items: workspaces } = await api.workspaces();
  if (!ctx.state.selectedWorkspaceId || !workspaces.some((w) => w.id === ctx.state.selectedWorkspaceId)) {
    ctx.state.selectedWorkspaceId = workspaces[0]?.id || "";
  }

  let detail = null;
  let health = null;
  if (ctx.state.selectedWorkspaceId) {
    [detail, health] = await Promise.all([
      api.workspaceDetail(ctx.state.selectedWorkspaceId, ctx.state.symbolQuery || ""),
      api.workspaceHealth(ctx.state.selectedWorkspaceId).catch(() => null),
    ]);
  }

  const ws = detail?.workspace;
  const fresh = detail?.freshness;
  const git = fresh?.git || {};

  root.innerHTML = `
    <div class="row-between">
      <div class="row">
        <select class="select" id="ws-selector" style="width:auto;min-width:240px;">
          ${workspaces
            .map(
              (w) =>
                `<option value="${esc(w.id)}" ${w.id === ctx.state.selectedWorkspaceId ? "selected" : ""}>${esc(w.name)} (${esc(w.freshness.status)})</option>`
            )
            .join("")}
        </select>
        ${ws ? `<button class="btn btn-primary btn-sm" id="btn-rescan">${ICONS.refresh} 重新扫描 AST</button>` : ""}
      </div>
      <div class="row">
        <button class="btn btn-secondary btn-sm" id="btn-link-ws">${ICONS.plus} 关联本地仓库</button>
        ${ws && !ws.is_demo ? `<button class="btn btn-danger btn-sm" id="btn-unlink-ws">移除关联</button>` : ""}
      </div>
    </div>

    ${
      !ws
        ? `<div class="card"><div class="alert">尚未关联工作区，点击右上角「关联本地仓库」或左下角「重置演示环境」。</div></div>`
        : `
      <div class="card">
        <div class="row-between">
          <div>
            <div class="row">
              <h2 class="card-title">${ICONS.folder} ${esc(ws.name)}</h2>
              ${freshnessBadge(fresh.status)}
              <span class="badge">${ICONS.git} ${esc(git.branch || ws.git_branch || "detached")} · ${esc(git.head_commit || ws.head_commit || "no-commit")}</span>
              ${ws.is_demo ? `<span class="badge badge-violet">内置真实 Git 演示仓</span>` : ""}
            </div>
            <p class="card-sub mono">${esc(ws.repo_path)}</p>
          </div>
          <div class="row">
            ${
              ws.is_demo
                ? `
              <button class="btn btn-amber btn-sm" id="btn-demo-drift" title="在 order_service/pagination.py 写入 1 行新内容，立即触发 Stale-on-Diff">
                模拟改码 (触发 Stale)
              </button>
              <button class="btn btn-danger btn-sm" id="btn-demo-bug" title="注入分页偏移 Bug，用于观察隔离沙箱单测失败">
                注入分页 Bug
              </button>
              <button class="btn btn-emerald btn-sm" id="btn-demo-restore" title="还原演示仓至干净状态并重扫 AST">
                还原基准
              </button>
            `
                : ""
            }
          </div>
        </div>

        <div class="grid-4" style="margin-top:14px;">
          <div class="kpi-card">
            <div class="kpi-label">缓存快照摘要 (SHA-256)</div>
            <div class="mono fw-bold" style="margin-top:6px;font-size:13px;">${shortHash(fresh.cached_snapshot_digest, 16)}</div>
            <div class="kpi-meta">上次扫描：${fmtTime(ws.last_scanned_at)}</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">磁盘实时摘要 (Live)</div>
            <div class="mono fw-bold" style="margin-top:6px;font-size:13px;color:${fresh.status === "current" ? "var(--emerald)" : "var(--amber)"}">${shortHash(fresh.live_snapshot_digest, 16)}</div>
            <div class="kpi-meta">${fresh.changed_files.length} 修改 · ${fresh.added_files.length} 新增 · ${fresh.deleted_files.length} 删除</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">策略红线指纹 (${esc(ws.policy_path)})</div>
            <div class="mono fw-bold" style="margin-top:6px;font-size:13px;">${shortHash(fresh.live_policy_digest, 16)}</div>
            <div class="kpi-meta">${fresh.policy_changed ? "策略文件已变化" : "与基线一致"}</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">MCP 作用域锁 (scope_digest)</div>
            <div class="mono fw-bold" style="margin-top:6px;font-size:13px;">${shortHash(ws.scope_digest, 16)}</div>
            <div class="kpi-meta">${ws.file_count} 文件 · ${ws.symbol_count} AST 符号</div>
          </div>
        </div>

        ${
          fresh.status === "stale"
            ? `<div class="alert alert-warn" style="margin-top:12px;">
                <strong>检测到源码漂移（Stale-on-Diff）：</strong>
                变更文件：<code>${esc([...fresh.changed_files, ...fresh.added_files, ...fresh.deleted_files].join(", ") || "策略或目录变更")}</code>。
                此前基于旧快照生成的 AST 证据与验证回执均已自动失效，请点击「重新扫描 AST」更新索引，并重新执行隔离验证。
              </div>`
            : ""
        }
      </div>

      ${
        health
          ? `
        <section class="card card-compact stack">
          <div class="row-between">
            <div class="row">
              <h3 class="card-title">${ICONS.shield} 仓库开源健康度 &amp; AI 协作就绪度体检</h3>
              <span class="badge ${health.score >= 82 ? "badge-good" : health.score >= 65 ? "badge-warn" : "badge-bad"}">
                ${health.score} / 100 · 等级 ${esc(health.grade)}
              </span>
            </div>
            <div class="row">
              ${
                health.can_generate_agents_md
                  ? `<button class="btn btn-primary btn-xs" id="btn-gen-agents-md">${ICONS.sparkles} 一键生成 AGENTS.md</button>`
                  : `<span class="badge badge-good">AGENTS.md 策略已就位</span>`
              }
            </div>
          </div>
          <div class="progress-track">
            <div class="progress-fill" style="width:${health.score}%;background:${health.score >= 82 ? "var(--emerald)" : health.score >= 65 ? "var(--amber)" : "var(--rose)"};"></div>
          </div>
          <div class="grid-4">
            ${(health.checks || [])
              .map(
                (ck) => `
              <div class="list-item stack" style="gap:4px;background:var(--bg-elevated);">
                <div class="row-between">
                  <span class="badge ${ck.status === "pass" ? "badge-good" : ck.status === "warn" ? "badge-warn" : "badge-bad"}">${ck.points}/${ck.max_points}</span>
                  <span class="text-xs muted">${ck.status.toUpperCase()}</span>
                </div>
                <div class="fw-bold text-xs">${esc(ck.title)}</div>
                <div class="text-xs muted">${esc(ck.detail)}</div>
                ${ck.action_hint ? `<div class="text-xs" style="color:var(--brand);">${esc(ck.action_hint)}</div>` : ""}
              </div>
            `
              )
              .join("")}
          </div>
        </section>
      `
          : ""
      }

      <div class="split-even">
        <section class="card">
          <div class="card-header">
            <div>
              <h3 class="card-title">${ICONS.code} AST 静态符号索引 (${detail.total_symbols})</h3>
              <p class="card-sub">点击任意符号拉取带行号与 SHA-256 核验的源码证据</p>
            </div>
            <input class="input" id="sym-search" style="width:200px;" placeholder="过滤符号名或文件…" value="${esc(ctx.state.symbolQuery || "")}" />
          </div>
          <div class="stack" style="max-height:460px;overflow-y:auto;">
            ${
              detail.symbols.length === 0
                ? `<div class="alert">未匹配到 AST 符号。</div>`
                : detail.symbols
                    .map(
                      (s) => `
                  <div class="list-item clickable ${ctx.state.selectedEvidenceId === s.evidence_id ? "selected" : ""}" data-ev-id="${esc(s.evidence_id)}">
                    <div class="row-between">
                      <div class="row">
                        <span class="badge ${s.symbol_kind === "class" ? "badge-violet" : s.symbol_kind === "method" ? "badge-info" : "badge-good"}">${esc(s.symbol_kind)}</span>
                        <span class="fw-bold mono text-sm">${esc(s.symbol_name)}</span>
                      </div>
                      <span class="mono text-xs muted">${esc(s.file_path)}:L${s.start_line}-${s.end_line}</span>
                    </div>
                    <div class="mono text-xs muted truncate" style="margin-top:5px;">${esc(s.signature)}</div>
                    <div class="text-xs muted mono" style="margin-top:4px;">${esc(s.evidence_id.slice(0, 28))}…</div>
                  </div>
                `
                    )
                    .join("")
            }
          </div>
        </section>

        <section class="card">
          <div class="card-header">
            <div>
              <h3 class="card-title">${ICONS.shield} 源码证据实时核验</h3>
              <p class="card-sub">每次读取都会对磁盘文件重算 SHA-256，防止展示过时源码</p>
            </div>
            <div id="ev-status-slot"></div>
          </div>
          <div id="ev-viewer">
            <div class="alert">← 点击左侧任意 AST 符号，在此处核验带行号的真实源码证据。</div>
          </div>
        </section>
      </div>

      <div class="split-even">
        <section class="card">
          <div class="card-header">
            <div>
              <h3 class="card-title">${ICONS.lock} 受信任验证配置 (Verification Profiles)</h3>
              <p class="card-sub">隔离沙箱与 MCP 仅允许按名执行下列白名单 Profile，严禁任意 Shell</p>
            </div>
            <button class="btn btn-secondary btn-sm" id="btn-add-profile">${ICONS.plus} 新增 Profile</button>
          </div>
          <div class="stack">
            ${detail.profiles
              .map(
                (p) => `
                <div class="list-item">
                  <div class="row-between">
                    <span class="fw-bold mono">${esc(p.name)}</span>
                    <span class="badge badge-good">timeout ${p.timeout_seconds}s · digest ${shortHash(p.profile_digest, 10)}</span>
                  </div>
                  <div class="text-xs muted" style="margin-top:4px;">${esc(p.description || "无描述")}</div>
                  <div class="mono text-xs" style="margin-top:6px;padding:6px 8px;border-radius:6px;background:var(--bg-elevated);">${esc(JSON.stringify(p.command))}</div>
                </div>
              `
              )
              .join("")}
          </div>
        </section>

        <section class="card">
          <div class="card-header">
            <h3 class="card-title">${ICONS.git} 工作区实时 Git Diff</h3>
            <span class="badge ${git.dirty ? "badge-warn" : "badge-good"}">${git.dirty ? `${git.dirty_files?.length || 0} 项未提交变更` : "工作区干净"}</span>
          </div>
          ${
            git.diff_text
              ? `<div class="code-box"><pre class="terminal-pre">${esc(git.diff_text)}</pre></div>`
              : `<div class="alert alert-good">当前 Git 工作区无未提交 diff。</div>`
          }
        </section>
      </div>
    `
    }
  `;

  root.querySelector("#ws-selector")?.addEventListener("change", (e) => {
    ctx.state.selectedWorkspaceId = e.target.value;
    ctx.state.selectedEvidenceId = "";
    ctx.refresh();
  });

  root.querySelector("#btn-rescan")?.addEventListener("click", async () => {
    try {
      const res = await api.scanWorkspace(ws.id);
      showToast(`AST 扫描完成：${res.file_count} 文件，${res.symbol_count} 符号`, "good");
      ctx.refresh();
    } catch (err) {
      showToast(err.message, "bad");
    }
  });

  root.querySelector("#btn-unlink-ws")?.addEventListener("click", async () => {
    if (!confirm(`确定移除工作区「${ws.name}」的关联吗？（不会删除本地文件）`)) return;
    try {
      await api.unlinkWorkspace(ws.id);
      ctx.state.selectedWorkspaceId = "";
      showToast("已移除工作区关联", "info");
      ctx.refresh();
    } catch (err) {
      showToast(err.message, "bad");
    }
  });

  const bindDemo = (id, mode) => {
    root.querySelector(id)?.addEventListener("click", async () => {
      try {
        const res = await api.demoMutate(ws.id, mode);
        showToast(res.message, mode === "restore" ? "good" : "warn", 4500);
        ctx.refresh();
      } catch (err) {
        showToast(err.message, "bad");
      }
    });
  };
  bindDemo("#btn-demo-drift", "drift");
  bindDemo("#btn-demo-bug", "break_test");
  bindDemo("#btn-demo-restore", "restore");

  const symSearch = root.querySelector("#sym-search");
  if (symSearch) {
    let timer;
    symSearch.addEventListener("input", (e) => {
      clearTimeout(timer);
      timer = setTimeout(() => {
        ctx.state.symbolQuery = e.target.value;
        ctx.refresh();
      }, 220);
    });
  }

  async function loadEvidence(evId) {
    if (!ws || !evId) return;
    ctx.state.selectedEvidenceId = evId;
    root.querySelectorAll("[data-ev-id]").forEach((el) => {
      el.classList.toggle("selected", el.getAttribute("data-ev-id") === evId);
    });
    const viewer = root.querySelector("#ev-viewer");
    const slot = root.querySelector("#ev-status-slot");
    if (!viewer) return;
    viewer.innerHTML = `<div class="alert">正在校验磁盘 SHA-256 并拉取行号片段…</div>`;
    try {
      const ev = await api.readEvidence(ws.id, evId);
      if (slot) slot.innerHTML = freshnessBadge(ev.status);
      viewer.innerHTML = `
        <div class="row-between text-xs muted" style="margin-bottom:8px;">
          <span class="mono"><strong>${esc(ev.file_path)}</strong> : L${ev.start_line}-${ev.end_line}</span>
          <button class="btn btn-ghost btn-xs" id="btn-copy-ev-id">${ICONS.copy} 复制 evidence_id</button>
        </div>
        ${
          ev.status !== "current_source"
            ? `<div class="alert alert-warn text-xs" style="margin-bottom:8px;">文件哈希已变化（缓存 ${shortHash(ev.cached_file_sha256)} ≠ 磁盘 ${shortHash(ev.live_file_sha256)}），请重新扫描 AST。</div>`
            : ""
        }
        <div class="code-box">
          ${ev.lines
            .map(
              (ln) =>
                `<div class="code-line ${ln.highlight ? "hl" : ""}"><span class="code-ln">${ln.line}</span><span class="code-text">${esc(ln.text)}</span></div>`
            )
            .join("")}
        </div>
      `;
      viewer.querySelector("#btn-copy-ev-id")?.addEventListener("click", () => copyText(ev.evidence_id, "已复制 evidence_id"));
    } catch (err) {
      viewer.innerHTML = `<div class="alert alert-bad">${esc(err.message)}</div>`;
    }
  }

  root.querySelectorAll("[data-ev-id]").forEach((el) => {
    el.addEventListener("click", () => loadEvidence(el.getAttribute("data-ev-id")));
  });

  if (detail?.symbols?.length) {
    const initialEv = ctx.state.selectedEvidenceId || detail.symbols[0].evidence_id;
    if (detail.symbols.some((s) => s.evidence_id === initialEv)) {
      void loadEvidence(initialEv);
    }
  }

  root.querySelector("#btn-link-ws")?.addEventListener("click", () => {
    openModal(
      "关联本地 Git 仓库",
      `
      <form id="link-ws-form" class="stack">
        <div class="field">
          <label>工作区名称</label>
          <input class="input" name="name" required placeholder="例如：teach-reposteward" />
        </div>
        <div class="field">
          <label>本机绝对路径</label>
          <input class="input mono" name="repo_path" required placeholder="/Users/macmini/Projects/Teach-Projects/teach-reposteward" />
        </div>
        <div class="field">
          <label>策略红线文件（相对仓库根目录）</label>
          <input class="input mono" name="policy_path" value="AGENTS.md" />
        </div>
        <div class="field">
          <label>说明（选填）</label>
          <input class="input" name="description" placeholder="一句话说明项目用途" />
        </div>
        <div class="row" style="justify-content:flex-end;margin-top:6px;">
          <button type="submit" class="btn btn-primary">关联并扫描 AST</button>
        </div>
      </form>
      `,
      (mRoot, close) => {
        mRoot.querySelector("#link-ws-form")?.addEventListener("submit", async (e) => {
          e.preventDefault();
          const fd = new FormData(e.target);
          try {
            const res = await api.linkWorkspace({
              name: fd.get("name"),
              repo_path: fd.get("repo_path"),
              policy_path: fd.get("policy_path"),
              description: fd.get("description"),
            });
            ctx.state.selectedWorkspaceId = res.id;
            ctx.state.selectedEvidenceId = "";
            close();
            showToast(`已关联并扫描：${res.scan.file_count} 文件，${res.scan.symbol_count} 符号`, "good");
            ctx.refresh();
          } catch (err) {
            showToast(err.message, "bad");
          }
        });
      }
    );
  });

  root.querySelector("#btn-gen-agents-md")?.addEventListener("click", async () => {
    try {
      const res = await api.generateAgentsMd(ws.id);
      showToast(`已生成 AGENTS.md，仓库健康分提升至 ${res.health.score}/100`, "good");
      ctx.refresh();
    } catch (err) {
      showToast(err.message, "bad");
    }
  });

  root.querySelector("#btn-add-profile")?.addEventListener("click", () => {
    openModal(
      "注册受信任验证 Profile",
      `
      <form id="add-prof-form" class="stack">
        <div class="field">
          <label>Profile 名称</label>
          <input class="input mono" name="name" required placeholder="例如：pytest-fast" />
        </div>
        <div class="field">
          <label>命令参数数组（JSON 数组，可用 {{PYTHON}} 指代当前 Python 解释器）</label>
          <input class="input mono" name="command" required value='["{{PYTHON}}", "-m", "unittest", "discover", "-v"]' />
        </div>
        <div class="field">
          <label>描述</label>
          <input class="input" name="description" placeholder="说明该验证配置的检查目标" />
        </div>
        <div class="field">
          <label>超时（秒）</label>
          <input class="input mono" name="timeout_seconds" type="number" min="5" max="300" value="30" />
        </div>
        <div class="row" style="justify-content:flex-end;margin-top:6px;">
          <button type="submit" class="btn btn-primary">保存 Profile</button>
        </div>
      </form>
      `,
      (mRoot, close) => {
        mRoot.querySelector("#add-prof-form")?.addEventListener("submit", async (e) => {
          e.preventDefault();
          const fd = new FormData(e.target);
          try {
            const cmd = JSON.parse(String(fd.get("command") || "[]"));
            await api.registerProfile(ws.id, {
              name: fd.get("name"),
              description: fd.get("description"),
              command: cmd,
              timeout_seconds: Number(fd.get("timeout_seconds") || 30),
            });
            close();
            showToast("验证 Profile 已注册（Profile 摘要变更将使旧证据自动失效）", "good");
            ctx.refresh();
          } catch (err) {
            showToast(err.message, "bad");
          }
        });
      }
    );
  });
}
