import { api } from "../api.js";
import { ICONS } from "../icons.js";
import { esc, fmtTime, openModal, shortHash, showToast } from "../ui.js";

const PRIO_CLS = { P0: "badge-bad", P1: "badge-warn", P2: "" };
const CAT_LABEL = {
  bug: ["缺陷修复", "badge-bad"],
  feature: ["功能迭代", "badge-info"],
  refactor: ["架构重构", "badge-violet"],
  test: ["测试补齐", "badge-good"],
  docs: ["文档规范", ""],
};
const TRIAGE_LABEL = {
  untriaged: ["待整理", "badge-warn"],
  triaged: ["已整理待审", "badge-info"],
  in_progress: ["迭代中", "badge-violet"],
  resolved: ["已合入解决", "badge-good"],
};

export async function renderIssues(root, ctx) {
  const [{ items: workspaces }, settings] = await Promise.all([api.workspaces(), api.getSettings()]);
  if (!ctx.state.issueWorkspaceId || !workspaces.some((w) => w.id === ctx.state.issueWorkspaceId)) {
    ctx.state.issueWorkspaceId = ctx.state.selectedWorkspaceId || workspaces[0]?.id || "";
  }
  const statusFilter = ctx.state.issueFilter || "all";
  const [{ items: issues }, batchPlan] = await Promise.all([
    api.issues(ctx.state.issueWorkspaceId, statusFilter),
    ctx.state.issueWorkspaceId ? api.batchPlan(ctx.state.issueWorkspaceId).catch(() => null) : Promise.resolve(null),
  ]);
  const activeWs = workspaces.find((w) => w.id === ctx.state.issueWorkspaceId);

  const counts = {
    all: issues.length,
    triaged: issues.filter((i) => i.triage_status === "triaged").length,
    in_progress: issues.filter((i) => i.triage_status === "in_progress").length,
    resolved: issues.filter((i) => i.triage_status === "resolved").length,
    dups: issues.filter((i) => i.duplicate_of > 0).length,
  };

  root.innerHTML = `
    <div class="card stack">
      <div class="row-between">
        <div>
          <h2 class="card-title">${ICONS.inbox} Issue 整理中心（分类 · 优先级 · AST 影响定位 · 查重）</h2>
          <p class="card-sub">拉取 GitHub Issues 或登记本地需求，一键整理后经人工审阅转化为受控任务并自动建分支进入迭代</p>
        </div>
        <div class="row">
          <select class="select" id="iss-ws-select" style="width:auto;min-width:200px;">
            ${workspaces.map((w) => `<option value="${esc(w.id)}" ${w.id === ctx.state.issueWorkspaceId ? "selected" : ""}>${esc(w.name)}</option>`).join("")}
          </select>
          <button class="btn btn-primary btn-sm" id="btn-auto-triage">${ICONS.sparkles} 一键智能整理</button>
          <button class="btn btn-secondary btn-sm" id="btn-sync-gh">${ICONS.refresh} 同步 GitHub Issues</button>
          <button class="btn btn-secondary btn-sm" id="btn-create-issue">${ICONS.plus} 新建 Issue</button>
        </div>
      </div>

      <div class="row-between">
        <div class="tabs">
          <button class="tab-btn ${statusFilter === "all" ? "active" : ""}" data-iss-filter="all">全部 (${counts.all})</button>
          <button class="tab-btn ${statusFilter === "untriaged" ? "active" : ""}" data-iss-filter="untriaged">待整理</button>
          <button class="tab-btn ${statusFilter === "triaged" ? "active" : ""}" data-iss-filter="triaged">已整理待审</button>
          <button class="tab-btn ${statusFilter === "in_progress" ? "active" : ""}" data-iss-filter="in_progress">迭代中</button>
          <button class="tab-btn ${statusFilter === "resolved" ? "active" : ""}" data-iss-filter="resolved">已解决</button>
        </div>
        <div class="row text-xs muted">
          ${counts.dups > 0 ? `<span class="badge badge-warn">发现 ${counts.dups} 个疑似重复 Issue</span>` : `<span class="badge badge-good">无重复冲突</span>`}
          <span>当前工作区：<strong>${esc(activeWs?.name || "—")}</strong></span>
        </div>
      </div>
    </div>

    ${
      batchPlan
        ? `
      <section class="card card-compact stack">
        <div class="row-between">
          <div class="row">
            <span class="fw-bold text-sm">${ICONS.layers} 批量排期与冲突波次调度（Batch Maintenance Planner）</span>
            <span class="badge ${batchPlan.wip.over_limit ? "badge-warn" : "badge-good"}">WIP ${batchPlan.wip.active_tasks}/${batchPlan.wip.wip_limit}${batchPlan.wip.over_limit ? " · 达上限" : ` · 剩余 ${batchPlan.wip.remaining_slots} 槽位`}</span>
            <span class="badge badge-info">可并行 ${batchPlan.runnable_count} 项 · ${batchPlan.waves.length} 个波次</span>
          </div>
          <span class="mono text-xs muted">batch_digest: ${shortHash(batchPlan.batch_digest, 12)}</span>
        </div>
        ${
          batchPlan.overlaps.length > 0
            ? `<div class="alert alert-warn text-xs" style="padding:7px 10px;">
                <strong>AST 文件重叠避冲突：</strong>
                ${batchPlan.overlaps.map((o) => `#${o.left_issue} ↔ #${o.right_issue} 共享 <code>${esc(o.shared_files.join(", "))}</code>`).join("；")}（已自动错峰排入不同并行波次）。
              </div>`
            : ""
        }
        ${
          batchPlan.waves.length === 0
            ? `<div class="text-xs muted">暂无可排期的已整理待审 Issue（可先点击「一键智能整理」或新建 Issue）。</div>`
            : `<div class="grid-3">
                ${batchPlan.waves
                  .map(
                    (w) => `
                  <div class="list-item stack" style="background:var(--bg-elevated);gap:6px;">
                    <div class="row-between">
                      <span class="badge badge-violet">Wave ${w.wave}</span>
                      <span class="text-xs muted">可安全并行 ${w.parallel_count} 项</span>
                    </div>
                    ${w.items
                      .map(
                        (it) => `
                      <div class="text-xs">
                        <span class="badge ${PRIO_CLS[it.priority] || ""}" style="margin-right:4px;">${esc(it.priority)}</span>
                        <strong>#${it.issue_number}</strong> ${esc(it.title)}
                      </div>
                    `
                      )
                      .join("")}
                    ${
                      w.files.length > 0
                        ? `<div class="text-xs muted mono">涉及：${w.files.map((f) => esc(f)).join(", ")}</div>`
                        : ""
                    }
                  </div>
                `
                  )
                  .join("")}
              </div>`
        }
      </section>
    `
        : ""
    }

    <div class="stack">
      ${
        issues.length === 0
          ? `<div class="card"><div class="alert">当前筛选条件下暂无 Issue，可点击上方「新建 Issue」或「同步 GitHub Issues」。</div></div>`
          : issues
              .map((iss) => {
                const [catText, catCls] = CAT_LABEL[iss.category] || [iss.category, ""];
                const [stText, stCls] = TRIAGE_LABEL[iss.triage_status] || [iss.triage_status, ""];
                return `
            <article class="card card-compact stack">
              <div class="row-between">
                <div class="row">
                  <span class="badge ${PRIO_CLS[iss.priority] || ""}">${esc(iss.priority)}</span>
                  <span class="badge ${catCls}">${esc(catText)}</span>
                  <span class="badge ${stCls}">${esc(stText)}</span>
                  <span class="mono fw-bold">#${iss.external_number}</span>
                  <span class="fw-bold" style="font-size:14px;">${esc(iss.title)}</span>
                  ${iss.source === "github" ? `<span class="badge badge-info">GitHub</span>` : `<span class="badge">Local</span>`}
                  ${iss.duplicate_of > 0 ? `<span class="badge badge-warn">疑似与 #${iss.duplicate_of} 重复</span>` : ""}
                </div>
                <div class="row">
                  ${
                    iss.linked_task_id
                      ? `<button class="btn btn-emerald btn-sm" data-goto-linked-task="${esc(iss.linked_task_id)}">进入关联任务 &amp; 自动迭代 →</button>`
                      : `<button class="btn btn-primary btn-sm" data-promote-issue="${esc(iss.id)}" data-issue-num="${iss.external_number}" data-issue-title="${esc(iss.title)}">${ICONS.zap} 审阅并开启任务</button>`
                  }
                </div>
              </div>

              ${iss.body ? `<p class="text-sm muted" style="margin:0;">${esc(iss.body)}</p>` : ""}

              ${
                iss.triage_summary
                  ? `<div class="alert ${iss.duplicate_of > 0 ? "alert-warn" : "alert-info"} text-xs" style="padding:8px 11px;">
                      <strong>整理建议：</strong>${esc(iss.triage_summary)}
                    </div>`
                  : ""
              }

              <div class="row-between text-xs muted">
                <div class="row">
                  <span>AST 定位影响文件：</span>
                  ${
                    iss.affected_files.length
                      ? iss.affected_files.map((fp) => `<span class="badge mono">${esc(fp)}</span>`).join("")
                      : `<span>尚未命中（点击「一键智能整理」）</span>`
                  }
                </div>
                <span class="mono">${iss.reviewed_by ? `审阅人：${esc(iss.reviewed_by)} · ` : ""}更新于 ${fmtTime(iss.updated_at)}</span>
              </div>
            </article>
          `;
              })
              .join("")
      }
    </div>
  `;

  root.querySelector("#iss-ws-select")?.addEventListener("change", (e) => {
    ctx.state.issueWorkspaceId = e.target.value;
    ctx.refresh();
  });

  root.querySelectorAll("[data-iss-filter]").forEach((btn) => {
    btn.addEventListener("click", () => {
      ctx.state.issueFilter = btn.getAttribute("data-iss-filter");
      ctx.refresh();
    });
  });

  root.querySelector("#btn-auto-triage")?.addEventListener("click", async () => {
    if (!ctx.state.issueWorkspaceId) return;
    try {
      const res = await api.autoTriageIssues(ctx.state.issueWorkspaceId);
      showToast(`已智能整理 ${res.triaged} 个 Issue（检出 ${res.duplicates_found} 个疑似重复）`, "good");
      ctx.refresh();
    } catch (err) {
      showToast(err.message, "bad");
    }
  });

  root.querySelector("#btn-sync-gh")?.addEventListener("click", async () => {
    if (!ctx.state.issueWorkspaceId) return;
    try {
      const res = await api.syncGithubIssues(ctx.state.issueWorkspaceId);
      showToast(`已从 GitHub (${res.repo}) 同步并整理 ${res.synced} 个 Open Issues`, "good");
      ctx.refresh();
    } catch (err) {
      showToast(err.message, "warn", 5000);
    }
  });

  root.querySelectorAll("[data-goto-linked-task]").forEach((btn) => {
    btn.addEventListener("click", () => {
      ctx.state.selectedTaskId = btn.getAttribute("data-goto-linked-task");
      ctx.state.taskTab = "iterate";
      ctx.navigate("tasks");
    });
  });

  root.querySelectorAll("[data-promote-issue]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const issueId = btn.getAttribute("data-promote-issue");
      const num = btn.getAttribute("data-issue-num");
      const title = btn.getAttribute("data-issue-title");
      openModal(
        `人工审阅并开启任务 · Issue #${num}`,
        `
        <form id="promote-form" class="stack">
          <div class="alert alert-info text-xs">
            <strong>目标 Issue：</strong>#${esc(num)} ${esc(title)}<br/>
            控制面要求先完成人工审阅签章，再自动生成带验收标准与范围边界的任务契约并创建隔离特性分支。
          </div>
          <div class="field">
            <label>人工审阅人 (reviewed_by)</label>
            <input class="input" name="reviewed_by" required value="${esc(settings.default_reviewer || "tiammomo")}" />
          </div>
          <label class="row text-sm" style="cursor:pointer;">
            <input type="checkbox" name="create_branch" checked />
            <span>自动在本地 Git 仓库创建并切换到特性分支（<code>rs/issue-${esc(num)}-...</code>）</span>
          </label>
          <div class="row" style="justify-content:flex-end;margin-top:6px;">
            <button type="submit" class="btn btn-primary">确认审阅并进入自动迭代</button>
          </div>
        </form>
        `,
        (mRoot, close) => {
          mRoot.querySelector("#promote-form")?.addEventListener("submit", async (e) => {
            e.preventDefault();
            const fd = new FormData(e.target);
            try {
              const res = await api.promoteIssue(issueId, {
                reviewed_by: String(fd.get("reviewed_by") || "").trim(),
                create_branch: fd.get("create_branch") === "on",
              });
              close();
              ctx.state.selectedTaskId = res.task_id;
              ctx.state.taskTab = "iterate";
              showToast(`Issue #${num} 已转为任务${res.branch ? `并切出分支 ${res.branch}` : ""}`, "good", 4000);
              ctx.navigate("tasks");
            } catch (err) {
              showToast(err.message, "bad");
            }
          });
        }
      );
    });
  });

  root.querySelector("#btn-create-issue")?.addEventListener("click", () => {
    openModal(
      "新建待整理 Issue",
      `
      <form id="new-issue-form" class="stack">
        <div class="field">
          <label>Issue 标题</label>
          <input class="input" name="title" required placeholder="例如：paginate_items 支持 total_pages 总页数字段" />
        </div>
        <div class="field">
          <label>详细描述 / 复现步骤 / 预期结果</label>
          <textarea class="textarea" name="body" rows="4" placeholder="描述涉及的模块、边界条件与期望行为，系统将自动通过 AST 定位影响文件"></textarea>
        </div>
        <div class="grid-2">
          <div class="field">
            <label>类别（留空自动识别）</label>
            <select class="select" name="category">
              <option value="">自动识别</option>
              <option value="bug">缺陷修复 (bug)</option>
              <option value="feature">功能迭代 (feature)</option>
              <option value="refactor">架构重构 (refactor)</option>
              <option value="test">测试补齐 (test)</option>
              <option value="docs">文档规范 (docs)</option>
            </select>
          </div>
          <div class="field">
            <label>优先级（留空自动判定）</label>
            <select class="select" name="priority">
              <option value="">自动判定</option>
              <option value="P0">P0 · 紧急</option>
              <option value="P1">P1 · 高</option>
              <option value="P2">P2 · 常规</option>
            </select>
          </div>
        </div>
        <div class="row" style="justify-content:flex-end;">
          <button type="submit" class="btn btn-primary">创建并自动整理</button>
        </div>
      </form>
      `,
      (mRoot, close) => {
        mRoot.querySelector("#new-issue-form")?.addEventListener("submit", async (e) => {
          e.preventDefault();
          const fd = new FormData(e.target);
          try {
            await api.createIssue({
              workspace_id: ctx.state.issueWorkspaceId,
              title: fd.get("title"),
              body: fd.get("body"),
              category: fd.get("category"),
              priority: fd.get("priority"),
            });
            await api.autoTriageIssues(ctx.state.issueWorkspaceId);
            close();
            showToast("Issue 已创建并完成 AST 影响面自动整理", "good");
            ctx.refresh();
          } catch (err) {
            showToast(err.message, "bad");
          }
        });
      }
    );
  });
}
