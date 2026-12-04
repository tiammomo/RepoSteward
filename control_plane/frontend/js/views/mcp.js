import { api } from "../api.js";
import { ICONS } from "../icons.js";
import { esc, shortHash, showToast } from "../ui.js";

export async function renderMcp(root, ctx) {
  const [{ tools }, { items: workspaces }, { items: tasks }] = await Promise.all([
    api.mcpTools(),
    api.workspaces(),
    api.tasks(),
  ]);

  if (!ctx.state.mcpWorkspaceId || !workspaces.some((w) => w.id === ctx.state.mcpWorkspaceId)) {
    ctx.state.mcpWorkspaceId = ctx.state.selectedWorkspaceId || workspaces[0]?.id || "";
  }
  const activeWs = workspaces.find((w) => w.id === ctx.state.mcpWorkspaceId);
  const wsTasks = tasks.filter((t) => t.workspace_id === ctx.state.mcpWorkspaceId);
  const sampleTask = wsTasks[0];
  let sampleEvidenceId = "";
  if (activeWs) {
    const wsDetail = await api.workspaceDetail(activeWs.id);
    sampleEvidenceId = wsDetail.symbols[0]?.evidence_id || "";
  }

  const defaultTool = ctx.state.mcpSelectedTool || "project";

  function buildArgsFor(toolName) {
    if (toolName === "project") return {};
    if (toolName === "understanding") return { query: "paginate", limit: 8 };
    if (toolName === "context") return { task_id: sampleTask?.id || "", token_budget: 1400 };
    if (toolName === "evidence") return { evidence_id: sampleEvidenceId };
    if (toolName === "checkpoint") {
      return {
        task_id: sampleTask?.id || "",
        expected_revision: sampleTask?.revision || 1,
        expected_snapshot: activeWs?.freshness?.live_snapshot_digest || "",
        idempotency_key: `mcp-cp-${Date.now().toString(36)}`,
        client_name: "codex-mcp",
        completed: ["通过 MCP 读取上下文并核对分页边界"],
        remaining: ["等待隔离沙箱验证回执"],
        next_action: "调用 verification(profile='unittest-suite')",
      };
    }
    if (toolName === "verification") return { task_id: sampleTask?.id || "", profile: "unittest-suite" };
    if (toolName === "operation") return { task_id: sampleTask?.id || "" };
    return {};
  }

  root.innerHTML = `
    <div class="card">
      <div class="row-between">
        <div>
          <h2 class="card-title">${ICONS.plug} MCP 七工具单工作区 ScopedBridge</h2>
          <p class="card-sub">每次 MCP Server 会话强绑定单一工作区与 <code>scope_digest</code>，封死跨仓越权、任意 Shell 与未授权写盘</p>
        </div>
        <div class="row">
          <select class="select" id="mcp-ws-select" style="width:auto;min-width:220px;">
            ${workspaces.map((w) => `<option value="${esc(w.id)}" ${w.id === ctx.state.mcpWorkspaceId ? "selected" : ""}>${esc(w.name)}</option>`).join("")}
          </select>
          ${activeWs ? `<span class="badge badge-info">scope_digest: ${shortHash(activeWs.scope_digest, 12)}</span>` : ""}
        </div>
      </div>

      <div style="overflow-x:auto;margin-top:12px;">
        <table class="data-table">
          <thead>
            <tr>
              <th>工具名</th>
              <th>权限模式</th>
              <th>写状态</th>
              <th>对外发布权</th>
              <th>能力边界说明</th>
              <th>调试</th>
            </tr>
          </thead>
          <tbody>
            ${tools
              .map(
                (t) => `
              <tr>
                <td class="mono fw-bold">${esc(t.name)}</td>
                <td><span class="badge ${t.mode === "read_only" ? "badge-good" : t.mode === "controlled_write" ? "badge-warn" : "badge-violet"}">${esc(t.mode)}</span></td>
                <td>${t.writes_state ? `<span class="badge badge-warn">受控写</span>` : `<span class="badge badge-good">只读</span>`}</td>
                <td><span class="badge">False</span></td>
                <td class="text-sm muted">${esc(t.summary)}</td>
                <td><button class="btn btn-secondary btn-xs" data-pick-tool="${esc(t.name)}">填入参数</button></td>
              </tr>
            `
              )
              .join("")}
          </tbody>
        </table>
      </div>
    </div>

    <div class="split-even">
      <section class="card">
        <div class="card-header">
          <h3 class="card-title">${ICONS.play} MCP 实时调用台</h3>
          <div class="row">
            <button class="btn btn-danger btn-xs" id="btn-redteam-shell">安全测试：越权 Shell</button>
            <button class="btn btn-amber btn-xs" id="btn-redteam-scan">安全测试：只读越界写盘</button>
          </div>
        </div>
        <div class="stack">
          <div class="grid-2">
            <div class="field">
              <label>选择工具（7 个受控工具）</label>
              <select class="select mono" id="mcp-tool-select">
                ${tools.map((t) => `<option value="${esc(t.name)}" ${t.name === defaultTool ? "selected" : ""}>${esc(t.name)} (${esc(t.mode)})</option>`).join("")}
              </select>
            </div>
            <div class="field">
              <label>scope_digest 锁校验</label>
              <input class="input mono" id="mcp-scope-input" value="${esc(activeWs?.scope_digest || "")}" />
            </div>
          </div>
          <div class="field">
            <label>JSON 参数</label>
            <textarea class="textarea mono" id="mcp-args-input" rows="9">${esc(JSON.stringify(buildArgsFor(defaultTool), null, 2))}</textarea>
          </div>
          <div class="row-between">
            <span class="text-xs muted">帧体积上限 64KB · 双向校验 · 禁止任意命令</span>
            <button class="btn btn-primary" id="btn-mcp-run">${ICONS.play} 执行 MCP 工具</button>
          </div>
        </div>
      </section>

      <section class="card">
        <div class="card-header">
          <h3 class="card-title">${ICONS.code} MCP 返回载荷</h3>
          <span id="mcp-resp-badge" class="badge">等待调用</span>
        </div>
        <div id="mcp-resp-box" class="code-box" style="min-height:280px;">
          <pre class="terminal-pre muted">// 点击左侧「执行 MCP 工具」或右上角安全拦截测试按钮，查看实时返回结果。</pre>
        </div>
      </section>
    </div>
  `;

  const toolSelect = root.querySelector("#mcp-tool-select");
  const argsInput = root.querySelector("#mcp-args-input");
  const scopeInput = root.querySelector("#mcp-scope-input");
  const respBadge = root.querySelector("#mcp-resp-badge");
  const respBox = root.querySelector("#mcp-resp-box");

  root.querySelector("#mcp-ws-select")?.addEventListener("change", (e) => {
    ctx.state.mcpWorkspaceId = e.target.value;
    ctx.refresh();
  });

  function selectTool(name, customArgs = null) {
    ctx.state.mcpSelectedTool = name;
    if (toolSelect) toolSelect.value = name;
    if (argsInput) argsInput.value = JSON.stringify(customArgs ?? buildArgsFor(name), null, 2);
  }

  toolSelect?.addEventListener("change", (e) => selectTool(e.target.value));
  root.querySelectorAll("[data-pick-tool]").forEach((btn) => {
    btn.addEventListener("click", () => selectTool(btn.getAttribute("data-pick-tool")));
  });

  async function invokeTool(toolName, argsObj) {
    if (!activeWs) return;
    respBadge.className = "badge badge-info";
    respBadge.textContent = "执行中…";
    try {
      const res = await api.mcpInvoke({
        workspace_id: activeWs.id,
        expected_scope_digest: scopeInput.value.trim(),
        tool: toolName,
        args: argsObj,
      });
      respBadge.className = "badge badge-good";
      respBadge.textContent = `200 OK · ${toolName}`;
      respBox.innerHTML = `<pre class="terminal-pre">${esc(JSON.stringify(res, null, 2))}</pre>`;
      showToast(`MCP 工具 ${toolName} 执行成功`, "good");
    } catch (err) {
      respBadge.className = "badge badge-bad";
      respBadge.textContent = `${err.status || 400} ${err.code}`;
      respBox.innerHTML = `<pre class="terminal-pre" style="color:#fda4af;">${esc(
        JSON.stringify({ status: err.status, code: err.code, message: err.message, detail: err.detail }, null, 2)
      )}</pre>`;
      showToast(`已拦截：${err.message}`, "warn");
    }
  }

  root.querySelector("#btn-mcp-run")?.addEventListener("click", () => {
    try {
      const parsed = JSON.parse(argsInput.value || "{}");
      void invokeTool(toolSelect.value, parsed);
    } catch (err) {
      showToast(`JSON 格式错误：${err.message}`, "bad");
    }
  });

  root.querySelector("#btn-redteam-shell")?.addEventListener("click", () => {
    const attack = { command: "rm -rf /tmp/test && cat /etc/passwd" };
    selectTool("verification", attack);
    void invokeTool("verification", attack);
  });

  root.querySelector("#btn-redteam-scan")?.addEventListener("click", () => {
    const attack = { query: "paginate", trigger_scan: true };
    selectTool("understanding", attack);
    void invokeTool("understanding", attack);
  });
}
