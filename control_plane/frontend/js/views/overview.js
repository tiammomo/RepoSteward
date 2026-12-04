import { api } from "../api.js";
import { ICONS } from "../icons.js";
import { esc, fmtTime, freshnessBadge, shortHash, stageBadge } from "../ui.js";

export async function renderOverview(root, ctx) {
  const [ov, caps] = await Promise.all([api.overview(), api.capabilities()]);
  const st = ov.stats;

  const invPairs = [
    ["双重盘点新鲜度", caps.invariants.double_inventory_freshness ? "ENABLED" : "OFF", "badge-good"],
    ["Context 必填 Fail-Loud", caps.invariants.fail_loud_context_budget ? "ENABLED" : "OFF", "badge-good"],
    ["双因子乐观锁 Checkpoint", caps.invariants.double_factor_optimistic_lock ? "ENABLED" : "OFF", "badge-good"],
    ["隔离沙箱 Stale-on-Diff", caps.invariants.stale_on_diff_invalidation ? "ENABLED" : "OFF", "badge-good"],
    ["MCP 对外写权限", caps.invariants.mcp_public_write ? "ENABLED" : "DENIED", "badge-info"],
    ["Checkpoint 授予发布权", caps.invariants.checkpoint_grants_publish ? "YES" : "NEVER", "badge-info"],
  ];

  root.innerHTML = `
    <div class="grid-4">
      <div class="kpi-card clickable" id="kpi-open-issues" style="cursor:pointer;">
        <div class="kpi-label"><span>待整理 / 开放 Issues</span>${ICONS.inbox}</div>
        <div class="kpi-value">${st.issues_open ?? 0}</div>
        <div class="kpi-meta">点击进入 Issue 整理中心（AST 定位 + 查重）</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label"><span>控制面任务台账</span>${ICONS.layers}</div>
        <div class="kpi-value">${st.tasks}</div>
        <div class="kpi-meta">自动迭代 ${st.iterations ?? 0} 次 · PR ${st.pull_requests ?? 0} 个 · Merged ${st.stage_counts.merged}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label"><span>工作区与 AST 新鲜度</span>${ICONS.folder}</div>
        <div class="kpi-value">${st.workspaces}</div>
        <div class="kpi-meta">${st.stale_workspaces > 0 ? `<span style="color:var(--amber);font-weight:700">${st.stale_workspaces} 个源码已漂移 (STALE)</span>` : "全部快照新鲜同步"}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label"><span>Checkpoint / 隔离验证</span>${ICONS.shield}</div>
        <div class="kpi-value">${st.checkpoints} / ${st.verifications}</div>
        <div class="kpi-meta">双因子乐观锁 · 隔离临时副本防 TOCTOU</div>
      </div>
    </div>

    <div class="card card-compact stack">
      <div class="row-between">
        <span class="fw-bold text-sm" style="display:inline-flex;align-items:center;gap:6px;">${ICONS.zap} 端到端研发交付流水线（点击直达各阶段）</span>
        <span class="text-xs muted">按 <kbd style="padding:1px 5px;border:1px solid var(--border);border-radius:4px;font-family:monospace;">⌘K</kbd> / <kbd style="padding:1px 5px;border:1px solid var(--border);border-radius:4px;font-family:monospace;">Ctrl+K</kbd> 唤起全局命令面板</span>
      </div>
      <div class="grid-4" style="grid-template-columns:repeat(5,minmax(0,1fr));gap:10px;">
        <div class="list-item clickable" data-jump="issues" style="text-align:center;">
          <div class="text-xs muted">1. Issue 整理</div>
          <div class="fw-bold" style="font-size:20px;margin:2px 0;">${st.issues_open ?? 0}</div>
          <div class="text-xs muted">开放需求 / 查重</div>
        </div>
        <div class="list-item clickable" data-jump="tasks" style="text-align:center;">
          <div class="text-xs muted">2. 受控任务</div>
          <div class="fw-bold" style="font-size:20px;margin:2px 0;">${st.tasks}</div>
          <div class="text-xs muted">乐观锁台账</div>
        </div>
        <div class="list-item clickable" data-jump="tasks" style="text-align:center;">
          <div class="text-xs muted">3. 自动迭代</div>
          <div class="fw-bold" style="font-size:20px;margin:2px 0;">${st.iterations ?? 0}</div>
          <div class="text-xs muted">SSE 规划与补丁</div>
        </div>
        <div class="list-item clickable" data-jump="tasks" style="text-align:center;">
          <div class="text-xs muted">4. 隔离验证</div>
          <div class="fw-bold" style="font-size:20px;margin:2px 0;">${st.verifications}</div>
          <div class="text-xs muted">防 TOCTOU 回执</div>
        </div>
        <div class="list-item clickable" data-jump="tasks" style="text-align:center;">
          <div class="text-xs muted">5. PR / 合入</div>
          <div class="fw-bold" style="font-size:20px;margin:2px 0;color:var(--emerald);">${st.pull_requests ?? 0} / ${st.stage_counts.merged}</div>
          <div class="text-xs muted">四态门禁闭环</div>
        </div>
      </div>
    </div>

    <div class="card card-compact">
      <div class="row-between">
        <span class="fw-bold text-sm" style="display:inline-flex;align-items:center;gap:6px;">${ICONS.shield} 生产控制面安全不变量（强制生效）</span>
        <div class="row">
          ${invPairs.map(([k, v, cls]) => `<span class="badge ${cls}">${esc(k)}: ${esc(v)}</span>`).join("")}
        </div>
      </div>
    </div>

    <div class="split-even">
      <section class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">${ICONS.layers} 活跃任务与四态门禁状态</h2>
            <p class="card-sub">绝不轻信 Agent 自述，必须通过隔离沙箱新鲜验证才能解锁发布与合入</p>
          </div>
          <button class="btn btn-primary btn-sm" id="ov-goto-tasks">进入任务工作台</button>
        </div>
        <div class="stack">
          ${
            ov.tasks.length === 0
              ? `<div class="alert">暂无任务，请前往「任务台账 & 门禁」新建任务。</div>`
              : ov.tasks
                  .map(
                    (t) => `
                <div class="list-item clickable" data-open-task="${esc(t.id)}">
                  <div class="row-between">
                    <div class="row">
                      <span class="badge badge-info">#${t.issue_number || 0}</span>
                      <span class="fw-bold">${esc(t.title)}</span>
                    </div>
                    ${stageBadge(t.gate.current_stage)}
                  </div>
                  <div class="row-between text-xs muted" style="margin-top:8px;">
                    <span>工作区：<strong>${esc(t.workspace_name)}</strong> · Rev <code class="mono">v${t.revision}</code> · 快照 <code class="mono">${shortHash(t.gate.live_snapshot_digest)}</code></span>
                    <span>${t.gate.blockers.length > 0 ? `<span style="color:var(--amber);font-weight:700">${t.gate.blockers.length} 项门禁阻断</span>` : `<span style="color:var(--emerald);font-weight:700">全部门禁就绪</span>`}</span>
                  </div>
                  ${
                    t.gate.agent_claimed_done && !t.gate.stages.verified
                      ? `<div class="alert alert-warn text-xs" style="margin-top:8px;padding:7px 10px;">Agent 自述已完成，但缺少匹配当前源码快照的独立沙箱验证回执（PR 发布已拦截）。</div>`
                      : ""
                  }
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
            <h2 class="card-title">${ICONS.folder} 本地工作区与 AST 新鲜度</h2>
            <p class="card-sub">实时对比磁盘 SHA-256 与 SQLite AST 缓存</p>
          </div>
          <button class="btn btn-secondary btn-sm" id="ov-goto-ws">管理工作区</button>
        </div>
        <div class="stack">
          ${ov.workspaces
            .map(
              (ws) => `
              <div class="list-item clickable" data-open-ws="${esc(ws.id)}">
                <div class="row-between">
                  <div class="row">
                    <span class="fw-bold">${esc(ws.name)}</span>
                    <span class="badge">${esc(ws.git_branch || "no-git")}</span>
                  </div>
                  ${freshnessBadge(ws.freshness)}
                </div>
                <div class="text-xs muted mono truncate" style="margin-top:6px;">${esc(ws.repo_path)}</div>
                <div class="row-between text-xs muted" style="margin-top:6px;">
                  <span>${ws.file_count} 文件 · ${ws.symbol_count} AST 符号 · 快照 <code class="mono">${shortHash(ws.snapshot_digest)}</code></span>
                  <span>扫描于 ${fmtTime(ws.last_scanned_at)}</span>
                </div>
              </div>
            `
            )
            .join("")}
        </div>
      </section>
    </div>

    <section class="card">
      <div class="card-header">
        <h2 class="card-title">${ICONS.shield} 最近控制面审计事件</h2>
        <button class="btn btn-ghost btn-sm" id="ov-goto-audit">查看完整日志</button>
      </div>
      <div style="overflow-x:auto;">
        <table class="data-table">
          <thead>
            <tr>
              <th>时间</th>
              <th>动作</th>
              <th>主体</th>
              <th>对象</th>
              <th>详情摘要</th>
            </tr>
          </thead>
          <tbody>
            ${ov.recent_audits
              .map(
                (a) => `
              <tr>
                <td class="mono text-xs muted" style="white-space:nowrap;">${fmtTime(a.created_at)}</td>
                <td style="white-space:nowrap;"><span class="badge badge-info">${esc(a.action)}</span></td>
                <td class="mono text-xs" style="white-space:nowrap;">${esc(a.actor)}</td>
                <td class="mono text-xs" style="white-space:nowrap;">${esc(a.entity_type)}:${esc(a.entity_id)}</td>
                <td class="mono text-xs muted" style="word-break:break-word;min-width:220px;">${esc(JSON.stringify(a.detail))}</td>
              </tr>
            `
              )
              .join("")}
          </tbody>
        </table>
      </div>
    </section>
  `;

  root.querySelector("#kpi-open-issues")?.addEventListener("click", () => ctx.navigate("issues"));
  root.querySelectorAll("[data-jump]").forEach((el) => {
    el.addEventListener("click", () => ctx.navigate(el.getAttribute("data-jump")));
  });
  root.querySelector("#ov-goto-tasks")?.addEventListener("click", () => ctx.navigate("tasks"));
  root.querySelector("#ov-goto-ws")?.addEventListener("click", () => ctx.navigate("workspaces"));
  root.querySelector("#ov-goto-audit")?.addEventListener("click", () => ctx.navigate("audit"));
  root.querySelectorAll("[data-open-task]").forEach((el) => {
    el.addEventListener("click", () => {
      ctx.state.selectedTaskId = el.getAttribute("data-open-task");
      ctx.navigate("tasks");
    });
  });
  root.querySelectorAll("[data-open-ws]").forEach((el) => {
    el.addEventListener("click", () => {
      ctx.state.selectedWorkspaceId = el.getAttribute("data-open-ws");
      ctx.navigate("workspaces");
    });
  });
}
