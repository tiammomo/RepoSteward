import { api } from "./api.js";
import { ICONS, hydrateIcons } from "./icons.js";
import { esc, openModal, showToast } from "./ui.js";
import { renderAudit } from "./views/audit.js";
import { renderIssues } from "./views/issues.js";
import { renderMcp } from "./views/mcp.js";
import { renderOverview } from "./views/overview.js";
import { renderTasks } from "./views/tasks.js";
import { renderWorkspaces } from "./views/workspaces.js";

const ROUTE_TITLES = {
  overview: "控制面总览",
  workspaces: "工作区 & AST 索引",
  issues: "Issue 整理中心",
  tasks: "任务台账 & 自动化迭代",
  mcp: "MCP 7工具桥接",
  audit: "只追加审计日志",
};

const ROUTE_RENDERERS = {
  overview: renderOverview,
  workspaces: renderWorkspaces,
  issues: renderIssues,
  tasks: renderTasks,
  mcp: renderMcp,
  audit: renderAudit,
};

const state = {
  route: "overview",
  selectedWorkspaceId: "",
  selectedEvidenceId: "",
  symbolQuery: "",
  issueWorkspaceId: "",
  issueFilter: "all",
  selectedTaskId: "",
  taskTab: "gate",
  iterEngine: "deterministic",
  contextBudget: 2400,
  handoffClient: "codex",
  lastCheckpointPayload: null,
  mcpWorkspaceId: "",
  mcpSelectedTool: "project",
};

function applyTheme(theme) {
  document.documentElement.setAttribute("data-theme", theme);
  localStorage.setItem("reposteward-theme", theme);
  const btn = document.getElementById("btn-theme-toggle");
  if (btn) {
    btn.innerHTML = theme === "dark" ? ICONS.sun : ICONS.moon;
  }
}

async function updateTopbarStatus() {
  const slot = document.getElementById("topbar-status");
  if (!slot) return;
  try {
    const ov = await api.overview();
    const stale = ov.stats.stale_workspaces;
    slot.innerHTML =
      stale > 0
        ? `<span class="badge badge-warn">${stale} 工作区 STALE</span>`
        : `<span class="badge badge-good">全部工作区 CURRENT</span>`;
  } catch {
    slot.innerHTML = `<span class="badge badge-bad">API 未连接</span>`;
  }
}

async function renderCurrent() {
  const viewRoot = document.getElementById("view-root");
  const titleEl = document.getElementById("topbar-title");
  if (!viewRoot) return;

  if (titleEl) {
    titleEl.textContent = ROUTE_TITLES[state.route] || "RepoSteward";
  }

  document.querySelectorAll("#nav-list .nav-item").forEach((btn) => {
    btn.classList.toggle("active", btn.getAttribute("data-route") === state.route);
  });

  const renderer = ROUTE_RENDERERS[state.route] || renderOverview;
  try {
    await renderer(viewRoot, ctx);
    void updateTopbarStatus();
  } catch (err) {
    viewRoot.innerHTML = `<div class="card"><div class="alert alert-bad">加载视图失败：${err.message}</div></div>`;
  }
}

const ctx = {
  state,
  navigate(route) {
    state.route = route;
    window.scrollTo({ top: 0, behavior: "instant" });
    void renderCurrent();
  },
  refresh() {
    void renderCurrent();
  },
};

function init() {
  hydrateIcons(document);
  const savedTheme = localStorage.getItem("reposteward-theme") || "light";
  applyTheme(savedTheme);

  document.querySelectorAll("#nav-list .nav-item").forEach((btn) => {
    btn.addEventListener("click", () => {
      ctx.navigate(btn.getAttribute("data-route") || "overview");
    });
  });

  document.getElementById("btn-open-settings")?.addEventListener("click", async () => {
    try {
      const cfg = await api.getSettings();
      openModal(
        "LLM 模型与 GitHub 交付配置",
        `
        <form id="settings-form" class="stack">
          <div class="alert alert-info text-xs">
            配置保存在本地 SQLite；若未填写 LLM Key，内置确定性自动修复引擎仍可在本地零依赖运行演示迭代闭环。
          </div>
          <div class="row">
            <span class="text-xs muted">快速预设：</span>
            <button type="button" class="btn btn-ghost btn-xs" data-llm-preset="https://api.deepseek.com/v1|deepseek-chat">DeepSeek</button>
            <button type="button" class="btn btn-ghost btn-xs" data-llm-preset="https://dashscope.aliyuncs.com/compatible-mode/v1|qwen-coder-plus">通义千问 Qwen</button>
            <button type="button" class="btn btn-ghost btn-xs" data-llm-preset="https://api.openai.com/v1|gpt-4o-mini">OpenAI</button>
            <button type="button" class="btn btn-ghost btn-xs" data-llm-preset="http://127.0.0.1:11434/v1|qwen2.5-coder:14b">本地 Ollama</button>
          </div>
          <div class="field">
            <label>OpenAI 兼容 Base URL</label>
            <input class="input mono" name="llm_base_url" id="cfg-base-url" value="${esc(cfg.llm_base_url || "")}" />
          </div>
          <div class="grid-2">
            <div class="field">
              <label>模型名称 (Model)</label>
              <input class="input mono" name="llm_model" id="cfg-model" value="${esc(cfg.llm_model || "")}" />
            </div>
            <div class="field">
              <label>默认人工审阅人 (Owner)</label>
              <input class="input" name="default_reviewer" value="${esc(cfg.default_reviewer || "tiammomo")}" />
            </div>
          </div>
          <div class="field">
            <label>LLM API Key ${cfg.llm_api_key_set ? `<span class="badge badge-good">已配置 ${esc(cfg.llm_api_key_masked)}</span>` : `<span class="badge">未配置</span>`}</label>
            <input class="input mono" type="password" name="llm_api_key" placeholder="留空则保持当前 Key 不变" />
          </div>
          <div class="field">
            <label>GitHub Personal Access Token (用于远程 Issue 同步 &amp; 真实 PR 提交) ${cfg.github_token_set ? `<span class="badge badge-good">已配置 ${esc(cfg.github_token_masked)}</span>` : `<span class="badge">未配置 / 可用本机 gh CLI</span>`}</label>
            <input class="input mono" type="password" name="github_token" placeholder="ghp_...（留空保持不变）" />
          </div>
          <div id="settings-diag-slot"></div>
          <div class="row-between" style="margin-top:6px;">
            <button type="button" class="btn btn-secondary" id="btn-test-conn">检测 LLM / GitHub 连通性</button>
            <button type="submit" class="btn btn-primary">保存配置</button>
          </div>
        </form>
        `,
        (mRoot, close) => {
          mRoot.querySelector("#btn-test-conn")?.addEventListener("click", async (ev) => {
            const b = ev.currentTarget;
            const slot = mRoot.querySelector("#settings-diag-slot");
            b.disabled = true;
            b.textContent = "检测中…";
            try {
              const diag = await api.testSettings();
              if (slot) {
                slot.innerHTML = `
                  <div class="stack" style="gap:6px;">
                    <div class="alert ${diag.llm.ok ? "alert-good" : "alert-bad"} text-xs" style="padding:7px 10px;">
                      <strong>LLM 引擎：</strong>${esc(diag.llm.message)}
                    </div>
                    <div class="alert ${diag.github.ok ? "alert-good" : "alert-warn"} text-xs" style="padding:7px 10px;">
                      <strong>GitHub 鉴权：</strong>${esc(diag.github.message)}
                    </div>
                  </div>
                `;
              }
            } catch (err) {
              showToast(err.message, "bad");
            } finally {
              b.disabled = false;
              b.textContent = "检测 LLM / GitHub 连通性";
            }
          });
          mRoot.querySelectorAll("[data-llm-preset]").forEach((btn) => {
            btn.addEventListener("click", () => {
              const [url, model] = (btn.getAttribute("data-llm-preset") || "").split("|");
              const uEl = mRoot.querySelector("#cfg-base-url");
              const mEl = mRoot.querySelector("#cfg-model");
              if (uEl) uEl.value = url;
              if (mEl) mEl.value = model;
            });
          });
          mRoot.querySelector("#settings-form")?.addEventListener("submit", async (e) => {
            e.preventDefault();
            const fd = new FormData(e.target);
            const rawKey = String(fd.get("llm_api_key") || "").trim();
            const rawGh = String(fd.get("github_token") || "").trim();
            try {
              await api.updateSettings({
                llm_base_url: String(fd.get("llm_base_url") || "").trim(),
                llm_model: String(fd.get("llm_model") || "").trim(),
                default_reviewer: String(fd.get("default_reviewer") || "tiammomo").trim(),
                llm_api_key: rawKey || "__KEEP__",
                github_token: rawGh || "__KEEP__",
              });
              close();
              showToast("模型与 GitHub 配置已保存到本地 SQLite", "good");
            } catch (err) {
              showToast(err.message, "bad");
            }
          });
        }
      );
    } catch (err) {
      showToast(err.message, "bad");
    }
  });

  document.getElementById("btn-global-refresh")?.addEventListener("click", () => {
    showToast("已刷新本地控制面状态", "info", 1500);
    ctx.refresh();
  });

  document.getElementById("btn-theme-toggle")?.addEventListener("click", () => {
    const current = document.documentElement.getAttribute("data-theme") || "light";
    applyTheme(current === "dark" ? "light" : "dark");
  });

  document.getElementById("btn-reset-demo")?.addEventListener("click", async () => {
    if (!confirm("确定重置演示仓库与初始任务数据吗？")) return;
    try {
      await api.resetDemo();
      state.selectedWorkspaceId = "";
      state.selectedTaskId = "";
      state.selectedEvidenceId = "";
      state.lastCheckpointPayload = null;
      showToast("演示环境已重置为初始状态", "good");
      ctx.navigate("overview");
    } catch (err) {
      showToast(err.message, "bad");
    }
  });

  document.getElementById("btn-cmd-palette")?.addEventListener("click", () => {
    openCommandPalette();
  });

  window.addEventListener("keydown", (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      openCommandPalette();
    }
  });

  void renderCurrent();
}

function openCommandPalette() {
  const cmds = [
    { label: "前往：控制面总览", hint: "Overview", run: () => ctx.navigate("overview") },
    { label: "前往：工作区 & AST 索引 + 仓库健康体检", hint: "Workspaces", run: () => ctx.navigate("workspaces") },
    { label: "前往：Issue 整理中心 & 冲突波次排期", hint: "Issues", run: () => ctx.navigate("issues") },
    { label: "前往：任务台账 & SSE 流式自动迭代 / PR 门禁", hint: "Tasks", run: () => ctx.navigate("tasks") },
    { label: "前往：MCP 7工具桥接调试器", hint: "MCP", run: () => ctx.navigate("mcp") },
    { label: "前往：只追加审计日志 & JSON 导出", hint: "Audit", run: () => ctx.navigate("audit") },
    {
      label: "打开：LLM 模型与 GitHub 连通性配置",
      hint: "Settings",
      run: () => document.getElementById("btn-open-settings")?.click(),
    },
    {
      label: "切换：浅色 / 深色主题",
      hint: "Theme",
      run: () => document.getElementById("btn-theme-toggle")?.click(),
    },
  ];
  openModal(
    "全局命令面板 (⌘K / Ctrl+K)",
    `
      <div class="stack">
        <input class="input" id="cmd-search" placeholder="输入关键词快速跳转（如 Issue / 迭代 / 健康 / MCP / 配置）…" autofocus />
        <div class="stack" id="cmd-list" style="gap:6px;">
          ${cmds
            .map(
              (c, idx) => `
            <button type="button" class="list-item clickable row-between" data-cmd-idx="${idx}" style="width:100%;text-align:left;">
              <span class="fw-bold text-sm">${esc(c.label)}</span>
              <span class="badge">${esc(c.hint)}</span>
            </button>
          `
            )
            .join("")}
        </div>
      </div>
    `,
    (mRoot, close) => {
      const inp = mRoot.querySelector("#cmd-search");
      inp?.focus();
      inp?.addEventListener("input", () => {
        const q = inp.value.trim().toLowerCase();
        mRoot.querySelectorAll("[data-cmd-idx]").forEach((btn) => {
          const txt = btn.textContent.toLowerCase();
          btn.style.display = !q || txt.includes(q) ? "" : "none";
        });
      });
      mRoot.querySelectorAll("[data-cmd-idx]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const idx = Number(btn.getAttribute("data-cmd-idx"));
          close();
          cmds[idx]?.run();
        });
      });
    }
  );
}

init();
