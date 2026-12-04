import { api } from "../api.js";
import { ICONS } from "../icons.js";
import { copyText, esc, fmtTime, freshnessBadge, openModal, renderColoredDiff, shortHash, showToast, stageBadge } from "../ui.js";

const TRUST_BADGE = {
  authoritative_policy: ["权威策略红线", "badge-bad"],
  task_contract: ["任务契约", "badge-info"],
  verified_evidence: ["独立验证/AST证据", "badge-good"],
  unverified_agent_claim: ["Agent 未核验自述", "badge-warn"],
};

export async function renderTasks(root, ctx) {
  const [{ items: tasks }, { items: workspaces }] = await Promise.all([api.tasks(), api.workspaces()]);
  if (!ctx.state.selectedTaskId || !tasks.some((t) => t.id === ctx.state.selectedTaskId)) {
    ctx.state.selectedTaskId = tasks[0]?.id || "";
  }
  const activeTab = ctx.state.taskTab || "gate";

  let detail = null;
  if (ctx.state.selectedTaskId) {
    const [taskDet, readiness] = await Promise.all([
      api.taskDetail(ctx.state.selectedTaskId),
      api.prReadiness(ctx.state.selectedTaskId).catch(() => null),
    ]);
    detail = { ...taskDet, readiness };
  }

  root.innerHTML = `
    <div class="split-12">
      <!-- Left Task List -->
      <aside class="card card-compact stack">
        <div class="row-between">
          <h2 class="card-title">${ICONS.layers} 任务台账 (${tasks.length})</h2>
          <button class="btn btn-primary btn-xs" id="btn-new-task">${ICONS.plus} 新建</button>
        </div>
        <div class="stack">
          ${
            tasks.length === 0
              ? `<div class="alert text-xs">暂无任务，点击右上角「新建」。</div>`
              : tasks
                  .map(
                    (t) => `
                <div class="list-item clickable ${t.id === ctx.state.selectedTaskId ? "selected" : ""}" data-select-task="${esc(t.id)}">
                  <div class="row-between">
                    <span class="badge badge-info">#${t.issue_number || 0}</span>
                    ${stageBadge(t.gate.current_stage)}
                  </div>
                  <div class="fw-bold text-sm" style="margin-top:6px;">${esc(t.title)}</div>
                  <div class="text-xs muted mono" style="margin-top:4px;">${esc(t.workspace_name)} · Rev v${t.revision}</div>
                </div>
              `
                  )
                  .join("")
          }
        </div>
      </aside>

      <!-- Right Task Workbench -->
      <div class="stack" id="task-detail-pane">
        ${!detail ? `<div class="card"><div class="alert">请从左侧选择一个任务，或新建任务开始。</div></div>` : renderTaskWorkbench(detail, activeTab, ctx)}
      </div>
    </div>
  `;

  root.querySelectorAll("[data-select-task]").forEach((el) => {
    el.addEventListener("click", () => {
      ctx.state.selectedTaskId = el.getAttribute("data-select-task");
      ctx.refresh();
    });
  });

  root.querySelector("#btn-new-task")?.addEventListener("click", () => {
    openModal(
      "新建任务契约",
      `
      <form id="create-task-form" class="stack">
        <div class="grid-2">
          <div class="field">
            <label>所属工作区</label>
            <select class="select" name="workspace_id" required>
              ${workspaces.map((w) => `<option value="${esc(w.id)}">${esc(w.name)}</option>`).join("")}
            </select>
          </div>
          <div class="field">
            <label>关联 Issue 编号</label>
            <input class="input mono" type="number" name="issue_number" value="108" min="0" />
          </div>
        </div>
        <div class="field">
          <label>任务标题</label>
          <input class="input" name="title" required placeholder="例如：优化并发幂等校验并补齐边界单测" />
        </div>
        <div class="field">
          <label>任务目标 (Goal)</label>
          <textarea class="textarea" name="goal" rows="2" placeholder="明确本次任务要解决的工程问题与最终状态"></textarea>
        </div>
        <div class="field">
          <label>验收标准（每行一条）</label>
          <textarea class="textarea" name="criteria" rows="3" placeholder="单元测试全量通过&#10;无新增未声明依赖"></textarea>
        </div>
        <div class="field">
          <label>范围边界（每行一条）</label>
          <textarea class="textarea" name="boundaries" rows="2" placeholder="仅修改核心业务与 tests 目录"></textarea>
        </div>
        <div class="row" style="justify-content:flex-end;">
          <button type="submit" class="btn btn-primary">创建任务</button>
        </div>
      </form>
      `,
      (mRoot, close) => {
        mRoot.querySelector("#create-task-form")?.addEventListener("submit", async (e) => {
          e.preventDefault();
          const fd = new FormData(e.target);
          const splitLines = (s) =>
            String(s || "")
              .split("\n")
              .map((l) => l.trim())
              .filter(Boolean);
          try {
            const res = await api.createTask({
              workspace_id: fd.get("workspace_id"),
              issue_number: Number(fd.get("issue_number") || 0),
              title: fd.get("title"),
              goal: fd.get("goal"),
              acceptance_criteria: splitLines(fd.get("criteria")),
              scope_boundaries: splitLines(fd.get("boundaries")),
            });
            ctx.state.selectedTaskId = res.id;
            close();
            showToast("任务契约已写入 SQLite 台账", "good");
            ctx.refresh();
          } catch (err) {
            showToast(err.message, "bad");
          }
        });
      }
    );
  });

  if (detail) {
    bindTaskWorkbenchEvents(root, detail, activeTab, ctx);
  }
}

function renderTaskWorkbench(detail, activeTab, ctx) {
  const { task, workspace, gate } = detail;
  const st = gate.stages;

  return `
    <!-- Task Header + 4-State Delivery Stepper -->
    <section class="card stack">
      <div class="row-between">
        <div>
          <div class="row">
            <span class="badge badge-info">Issue #${task.issue_number || 0}</span>
            <h2 class="card-title">${esc(task.title)}</h2>
            ${stageBadge(gate.current_stage)}
          </div>
          <p class="card-sub">
            工作区 <strong>${esc(workspace.name)}</strong> ·
            当前版本 <code class="mono">Rev v${task.revision}</code> ·
            磁盘实时快照 <code class="mono">${shortHash(gate.live_snapshot_digest)}</code> ·
            ${freshnessBadge(gate.workspace_freshness)}
          </p>
        </div>
        ${
          workspace.is_demo
            ? `<div class="row">
                <button class="btn btn-amber btn-xs" id="task-demo-drift">模拟改码触发 Stale</button>
                <button class="btn btn-emerald btn-xs" id="task-demo-restore">还原基准</button>
              </div>`
            : ""
        }
      </div>

      <!-- 4-State Gate Visual Stepper -->
      <div class="gate-stepper">
        <div class="gate-step ${st.prepared ? "done" : ""}">
          <div class="gate-step-num">STAGE 1 · PREPARED</div>
          <div class="gate-step-title">${st.prepared ? "✓ 补丁已就绪" : "待准备补丁"}</div>
          <div class="gate-step-desc">本地改动或补丁标记完成</div>
        </div>
        <div class="gate-step ${st.verified ? "done" : "blocked"}">
          <div class="gate-step-num">STAGE 2 · VERIFIED</div>
          <div class="gate-step-title">${st.verified ? "✓ 隔离沙箱验证通过" : "✗ 缺少新鲜独立验证"}</div>
          <div class="gate-step-desc">${esc(gate.verification.freshness === "current" ? "与当前源码摘要 100% 一致" : gate.verification.freshness)}</div>
        </div>
        <div class="gate-step ${st.published ? "done" : ""}">
          <div class="gate-step-num">STAGE 3 · PUBLISHED</div>
          <div class="gate-step-title">${st.published ? "✓ PR 已对外发布" : "待发布 PR"}</div>
          <div class="gate-step-desc">${st.published ? esc(gate.pr_url) : "需先通过 Stage 1 + 2"}</div>
        </div>
        <div class="gate-step ${st.merged ? "done" : st.owner_reviewed ? "done" : ""}">
          <div class="gate-step-num">STAGE 4 · MERGED</div>
          <div class="gate-step-title">${st.merged ? "✓ 已合入主干" : st.owner_reviewed ? "✓ Owner 已签章可合入" : "待 Owner 人工复核"}</div>
          <div class="gate-step-desc">${st.merged ? fmtTime(gate.merged_at) : st.owner_reviewed ? `审阅人：${esc(gate.owner_reviewer)}` : "审阅与执行合入严格分离"}</div>
        </div>
      </div>

      <!-- Sub-navigation Tabs -->
      <div class="row-between">
        <div class="tabs">
          <button class="tab-btn ${activeTab === "gate" ? "active" : ""}" data-task-tab="gate">四态门禁 &amp; 提交 PR</button>
          <button class="tab-btn ${activeTab === "iterate" ? "active" : ""}" data-task-tab="iterate">自动化迭代 (${detail.iterations?.length || 0})</button>
          <button class="tab-btn ${activeTab === "verify" ? "active" : ""}" data-task-tab="verify">隔离沙箱验证 (${detail.verifications.length})</button>
          <button class="tab-btn ${activeTab === "context" ? "active" : ""}" data-task-tab="context">Context 预算引擎</button>
          <button class="tab-btn ${activeTab === "checkpoint" ? "active" : ""}" data-task-tab="checkpoint">乐观锁 Checkpoint (${detail.checkpoints.length})</button>
        </div>
        <span class="text-xs muted mono">分支：${esc(detail.git?.current_branch || "main")} · 领先 ${detail.git?.commits_ahead || 0} 提交</span>
      </div>
    </section>

    ${activeTab === "gate" ? renderGateTab(detail) : ""}
    ${activeTab === "iterate" ? renderIterateTab(detail, ctx) : ""}
    ${activeTab === "verify" ? renderVerifyTab(detail) : ""}
    ${activeTab === "context" ? renderContextTab(detail, ctx) : ""}
    ${activeTab === "checkpoint" ? renderCheckpointTab(detail) : ""}
  `;
}

function renderIterateTab(detail, ctx) {
  const { profiles, git, iterations = [] } = detail;
  const engine = ctx.state.iterEngine || "deterministic";
  const defaultProf =
    ctx.state.iterProfile && profiles.some((p) => p.name === ctx.state.iterProfile)
      ? ctx.state.iterProfile
      : profiles.find((p) => p.name === "unittest-suite")?.name || profiles[0]?.name || "";
  return `
    <section class="card stack">
      <div class="row-between">
        <div>
          <h3 class="card-title">${ICONS.zap} 自动化迭代闭环（Planner → Patcher → 范围校验 → Checkpoint → 隔离沙箱验证）</h3>
          <p class="card-sub">自动切出特性分支、按 Context 预算生成原子补丁、阻断越界修改 <code>AGENTS.md</code>、写入乐观锁交接并自动在隔离沙箱执行单测自愈</p>
        </div>
        <div class="row">
          <span class="badge badge-info">${ICONS.git} ${esc(git?.current_branch || "main")}</span>
          ${git?.dirty ? `<button class="btn btn-danger btn-xs" id="btn-rollback-ws">回滚未提交改动</button>` : ""}
        </div>
      </div>

      <div class="grid-4">
        <div class="field">
          <label>迭代引擎</label>
          <select class="select" id="iter-engine">
            <option value="deterministic" ${engine === "deterministic" ? "selected" : ""}>内置确定性自动修复引擎（零 Key 实跑）</option>
            <option value="llm_openai" ${engine === "llm_openai" ? "selected" : ""}>OpenAI 兼容 LLM（右上角配置 API Key）</option>
          </select>
        </div>
        <div class="field">
          <label>受信任验证 Profile</label>
          <select class="select mono" id="iter-profile">
            ${profiles.map((p) => `<option value="${esc(p.name)}" ${p.name === defaultProf ? "selected" : ""}>${esc(p.name)}</option>`).join("")}
          </select>
        </div>
        <div class="field">
          <label>最大自愈迭代轮数</label>
          <select class="select mono" id="iter-max-rounds">
            <option value="1">1 轮</option>
            <option value="2">2 轮</option>
            <option value="3" selected>3 轮（推荐）</option>
            <option value="5">5 轮</option>
          </select>
        </div>
        <div class="field">
          <label>Context Token 预算</label>
          <input class="input mono" id="iter-budget" type="number" min="512" max="64000" value="2400" />
        </div>
      </div>

      <div class="row-between">
        <span class="text-xs muted">提示：在「Issue 整理中心」将 Issue #105（满减优惠券）或 #106（total_pages）转为任务后点启动，可直接观察实时 SSE 流式规划 → 写码 → 加单测 → 沙箱全绿！</span>
        <button class="btn btn-primary" id="btn-start-iteration">${ICONS.zap} 启动流式自动迭代 (SSE)</button>
      </div>
      <div id="iter-live-stream" class="stack" style="display:none;background:var(--bg-elevated);border:1px solid var(--border);border-radius:10px;padding:12px;"></div>
    </section>

    <section class="card stack">
      <div class="row-between">
        <h3 class="card-title">自动化迭代记录 (${iterations.length})</h3>
        <span class="text-xs muted">每轮保留规划、补丁 Diff、Checkpoint 版本与隔离验证输出</span>
      </div>
      ${
        iterations.length === 0
          ? `<div class="alert">尚未运行自动化迭代。点击上方「启动自动化迭代」即可执行完整闭环。</div>`
          : iterations
              .map(
                (run) => `
            <div class="list-item stack">
              <div class="row-between">
                <div class="row">
                  <span class="badge ${run.status === "succeeded" ? "badge-good" : "badge-bad"}">${esc(run.status.toUpperCase())}</span>
                  <span class="badge badge-info">${esc(run.engine)} · ${esc(run.model_name)}</span>
                  <span class="badge">${ICONS.git} ${esc(run.branch_name || "main")}</span>
                  <span class="fw-bold text-sm">共 ${run.current_iteration} 轮迭代</span>
                </div>
                <span class="text-xs muted mono">${fmtTime(run.created_at)}</span>
              </div>
              <div class="text-sm">${esc(run.summary)}</div>
              ${(run.steps || [])
                .map(
                  (st) => `
                <div class="list-item stack" style="background:var(--bg-elevated);">
                  <div class="row-between text-xs">
                    <div class="row">
                      <span class="badge badge-violet">第 ${st.iteration} 轮</span>
                      <span class="badge ${st.verification_status === "passed" ? "badge-good" : st.error ? "badge-bad" : "badge-warn"}">
                        ${st.error ? "ERROR" : `沙箱 ${esc(st.verification_status || "skipped")} (exit ${st.exit_code})`}
                      </span>
                      ${st.checkpoint_revision ? `<span class="badge">Checkpoint v${st.checkpoint_revision}</span>` : ""}
                      ${(st.edited_files || []).map((f) => `<span class="badge mono">${esc(f)}</span>`).join("")}
                    </div>
                    <span class="mono muted">${st.duration_ms}ms</span>
                  </div>
                  <div class="text-xs"><strong>规划说明：</strong>${esc(st.plan)}</div>
                  ${st.error ? `<div class="alert alert-bad text-xs">${esc(st.error)}</div>` : ""}
                  ${st.diff_text ? renderColoredDiff(st.diff_text) : ""}
                  ${
                    st.output_tail
                      ? `<div class="code-box"><pre class="terminal-pre">${esc(st.output_tail)}</pre></div>`
                      : ""
                  }
                </div>
              `
                )
                .join("")}
            </div>
          `
              )
              .join("")
      }
    </section>
  `;
}

function renderGateTab(detail) {
  const { task, gate, profiles, git = {}, readiness = null } = detail;
  const prs = git.pull_requests || [];
  return `
    <div class="split-even">
      <section class="card stack">
        <h3 class="card-title">${ICONS.shield} 门禁阻断检查清单</h3>
        ${
          gate.agent_claimed_done && !gate.stages.verified
            ? `<div class="alert alert-bad">
                <strong>防 Self-Report Bias 拦截生效：</strong>
                Agent 在 Checkpoint 中自述已完成并观察到测试通过，但控制面<strong>绝不采信自述</strong>，必须运行隔离沙箱 Profile 获取绑定当前 SHA-256 的独立证据！
              </div>`
            : ""
        }
        ${
          gate.blockers.length === 0
            ? `<div class="alert alert-good"><strong>全部四态门禁已满足！</strong>${gate.stages.merged ? "该任务已完成合入并自动关闭关联 Issue。" : "可以安全执行真实 Git Merge (--no-ff)。"}</div>`
            : `<div class="stack">
                ${gate.blockers
                  .map(
                    (b) => `
                  <div class="alert alert-warn">
                    <span class="badge badge-warn" style="margin-right:6px;">${esc(b.code)}</span>
                    <span>${esc(b.message)}</span>
                  </div>
                `
                  )
                  .join("")}
              </div>`
        }

        ${
          readiness
            ? `
          <div class="card card-compact stack" style="background:var(--bg-elevated);">
            <div class="row-between">
              <span class="fw-bold text-sm">${ICONS.shield} PR 提交前安全预检（密钥 / 策略红线 / 调试残留 / Diff 预算）</span>
              <span class="badge ${readiness.ready_to_submit ? (readiness.score >= 90 ? "badge-good" : "badge-warn") : "badge-bad"}">
                ${readiness.ready_to_submit ? `安全评分 ${readiness.score}/100` : `阻断 (${readiness.blockers.length} 项高危)`}
              </span>
            </div>
            <div class="stack" style="gap:6px;">
              ${(readiness.checks || [])
                .map(
                  (ck) => `
                <div class="row-between text-xs" style="padding:5px 8px;border-radius:6px;background:var(--bg-card);border:1px solid var(--border);">
                  <div class="row" style="gap:6px;">
                    <span class="badge ${ck.status === "pass" ? "badge-good" : ck.status === "warn" ? "badge-warn" : "badge-bad"}">${ck.status.toUpperCase()}</span>
                    <strong>${esc(ck.title)}</strong>
                  </div>
                  <span class="muted" style="text-align:right;">${esc(ck.detail)}</span>
                </div>
              `
                )
                .join("")}
            </div>
          </div>
        `
            : ""
        }

        <div class="card card-compact stack" style="background:var(--bg-elevated);">
          <div class="row-between">
            <span class="fw-bold text-sm">${ICONS.git} 本地 Git 分支与实时 Diff</span>
            <div class="row">
              <span class="badge badge-info">${esc(git.current_branch || "main")} → ${esc(git.base_branch || "main")}</span>
              <span class="badge ${git.dirty ? "badge-warn" : "badge-good"}">${git.dirty ? `${git.dirty_files?.length || 0} 未提交文件` : `领先 ${git.commits_ahead || 0} 提交`}</span>
            </div>
          </div>
          ${renderColoredDiff(git.diff_text || "")}
          ${
            (git.recent_commits || []).length > 0
              ? `<div class="text-xs muted mono">最近提交：${git.recent_commits.slice(0, 3).map((c) => `${esc(c.sha)} ${esc(c.subject)}`).join(" | ")}</div>`
              : ""
          }
        </div>

        <div class="card card-compact" style="background:var(--bg-elevated);">
          <div class="fw-bold text-sm" style="margin-bottom:6px;">任务契约与验收标准</div>
          <p class="text-sm muted" style="margin:0 0 8px;">${esc(task.goal || "无")}</p>
          <div class="text-xs fw-bold" style="margin-bottom:4px;">验收条件：</div>
          <ul style="margin:0 0 8px;padding-left:18px;" class="text-xs muted">
            ${(task.acceptance_criteria || []).map((c) => `<li>${esc(c)}</li>`).join("") || "<li>未填写</li>"}
          </ul>
          <div class="text-xs fw-bold" style="margin-bottom:4px;">范围边界：</div>
          <ul style="margin:0;padding-left:18px;" class="text-xs muted">
            ${(task.scope_boundaries || []).map((b) => `<li>${esc(b)}</li>`).join("") || "<li>未填写</li>"}
          </ul>
        </div>
      </section>

      <section class="card stack">
        <div class="row-between">
          <div>
            <h3 class="card-title">${ICONS.play} 真实 Git 交付与 PR 提交（后端四态强校验）</h3>
            <p class="card-sub">支持真实 <code>git commit</code>、本地 Git PR / 远程 GitHub PR 创建与真实 <code>git merge --no-ff</code></p>
          </div>
          <button class="btn btn-secondary btn-xs" id="btn-gen-pr-draft">${ICONS.sparkles} 自动生成 PR 说明</button>
        </div>

        <div class="list-item stack">
          <div class="row-between">
            <span class="fw-bold text-sm">步骤 1：隔离沙箱独立验证（或自动迭代）</span>
            ${freshnessBadge(gate.verification.freshness)}
          </div>
          <div class="row">
            <button class="btn btn-emerald btn-sm" id="btn-goto-iterate">${ICONS.zap} 自动迭代修复并验证</button>
            ${profiles
              .map(
                (p) =>
                  `<button class="btn btn-primary btn-sm" data-quick-verify="${esc(p.name)}">${ICONS.play} 运行 ${esc(p.name)}</button>`
              )
              .join("")}
          </div>
        </div>

        <div class="list-item stack">
          <div class="row-between">
            <span class="fw-bold text-sm">步骤 2：真实 Commit 并提交 PR（需 Prepared + Fresh Verified）</span>
            <span class="badge ${gate.can_publish_pr ? "badge-good" : "badge-warn"}">${gate.can_publish_pr ? "已解锁" : "已锁定"}</span>
          </div>
          <div class="grid-2">
            <div class="field">
              <label>PR 模式</label>
              <select class="select" id="pr-mode">
                <option value="auto">自动检测（${git.github_remote ? `GitHub: ${esc(git.github_remote)}` : "本地 Git 分支 PR"}）</option>
                <option value="local_git">本地 Git PR（真实分支 + Commit）</option>
                <option value="github" ${!git.github_remote ? "disabled" : ""}>真实 GitHub PR（Push + Create PR）</option>
              </select>
            </div>
            <div class="field">
              <label>Commit Message</label>
              <input class="input mono" id="pr-commit-msg" value="feat: ${esc(task.title)}" />
            </div>
          </div>
          <div class="field">
            <label>PR 标题</label>
            <input class="input" id="pr-title" value="${esc(prs[0]?.title || `[PR] ${task.title}`)}" />
          </div>
          <div class="field">
            <label>PR 描述（自动附带沙箱验证 SHA-256 证据）</label>
            <textarea class="textarea mono" id="pr-body" rows="4" placeholder="点击右上角「自动生成 PR 说明」自动填充完整变更与验证回执…">${esc(prs[0]?.body_markdown || "")}</textarea>
          </div>
          <div class="row-between">
            <span class="text-xs muted">${prs.length > 0 ? `已提交 PR #${prs[0].pr_number} (${esc(prs[0].head_branch)} @ ${esc(prs[0].commit_sha)})` : "提交时将自动在特性分支执行 git commit"}</span>
            <button class="btn ${gate.can_publish_pr ? "btn-primary" : "btn-secondary"} btn-sm" id="btn-submit-real-pr">Commit 并提交 PR</button>
          </div>
        </div>

        <div class="list-item stack">
          <div class="row-between">
            <span class="fw-bold text-sm">步骤 3：Owner 人工审阅签章（与执行合入解耦）</span>
            <span class="badge ${gate.stages.owner_reviewed ? "badge-good" : gate.can_attest_review ? "badge-info" : "badge-warn"}">${gate.stages.owner_reviewed ? "已签章" : gate.can_attest_review ? "待签章" : "已锁定"}</span>
          </div>
          <div class="grid-2">
            <input class="input" id="gate-reviewer" placeholder="审阅人（如 tiammomo）" value="${esc(gate.owner_reviewer || "tiammomo")}" />
            <input class="input" id="gate-review-note" placeholder="审阅意见" value="${esc(gate.owner_review_note || "已核对隔离单测回执与 diff 范围，同意合入")}" />
          </div>
          <button class="btn ${gate.can_attest_review ? "btn-primary" : "btn-secondary"} btn-sm" id="btn-gate-review">提交 Owner 审阅签章</button>
        </div>

        <div class="list-item row-between">
          <div>
            <div class="fw-bold text-sm">步骤 4：执行真实 Git Merge (--no-ff)</div>
            <div class="text-xs muted">要求四态门禁全部通过且验证快照未漂移；合并后自动关闭关联 Issue</div>
          </div>
          <button class="btn ${gate.can_merge ? "btn-emerald" : "btn-danger"} btn-sm" id="btn-gate-merge" ${gate.stages.merged ? "disabled" : ""}>
            ${gate.stages.merged ? "✓ 已合入主干" : "执行真实 Merge"}
          </button>
        </div>
      </section>
    </div>
  `;
}

function renderVerifyTab(detail) {
  const { gate, profiles, verifications } = detail;
  return `
    <section class="card stack">
      <div class="row-between">
        <div>
          <h3 class="card-title">${ICONS.shield} 受信任隔离沙箱验证（Stale-on-Diff）</h3>
          <p class="card-sub">每次执行均拷贝纯净临时沙箱副本并做拷贝前后 SHA-256 防 TOCTOU 校验；仅允许预注册白名单 Profile</p>
        </div>
        ${freshnessBadge(gate.verification.freshness)}
      </div>

      <div class="grid-2">
        ${profiles
          .map(
            (p) => `
          <div class="list-item stack">
            <div class="row-between">
              <span class="fw-bold mono">${esc(p.name)}</span>
              <span class="badge badge-info">profile ${shortHash(p.profile_digest, 10)}</span>
            </div>
            <div class="text-xs muted">${esc(p.description)}</div>
            <div class="mono text-xs" style="background:var(--bg-elevated);padding:6px 8px;border-radius:6px;">${esc(JSON.stringify(p.command))}</div>
            <div class="row-between">
              <span class="text-xs muted">独立临时目录 · 超时 ${p.timeout_seconds}s</span>
              <button class="btn btn-primary btn-sm" data-quick-verify="${esc(p.name)}">${ICONS.play} 沙箱执行</button>
            </div>
          </div>
        `
          )
          .join("")}
      </div>
    </section>

    <section class="card stack">
      <h3 class="card-title">历史独立验证回执 (${verifications.length})</h3>
      ${
        verifications.length === 0
          ? `<div class="alert">尚未运行过独立沙箱验证，请点击上方按钮立即运行 <code>unittest-suite</code>。</div>`
          : verifications
              .map((v) => {
                const isFresh = v.source_snapshot_digest === gate.live_snapshot_digest;
                return `
              <div class="list-item stack">
                <div class="row-between">
                  <div class="row">
                    <span class="badge ${v.status === "passed" ? "badge-good" : "badge-bad"}">${esc(v.status.toUpperCase())} (exit ${v.exit_code})</span>
                    <span class="fw-bold mono">${esc(v.profile_name)}</span>
                    <span class="badge ${isFresh ? "badge-good" : "badge-warn"}">${isFresh ? "MATCHES CURRENT SNAPSHOT" : "STALE · 源码已变更"}</span>
                  </div>
                  <span class="text-xs muted mono">${v.duration_ms}ms · ${fmtTime(v.created_at)}</span>
                </div>
                <div class="text-xs muted mono">
                  证据 ID: <strong>${esc(v.evidence_id)}</strong> · 绑定快照: ${shortHash(v.source_snapshot_digest, 16)} · 模式: ${esc(v.sandbox_mode)}
                </div>
                <div class="code-box"><pre class="terminal-pre">${esc((v.stdout || "") + (v.stderr ? "\n" + v.stderr : "") || "(无输出)")}</pre></div>
              </div>
            `;
              })
              .join("")
      }
    </section>
  `;
}

function renderContextTab(detail, ctx) {
  const budget = ctx.state.contextBudget || 2400;
  const client = ctx.state.handoffClient || "codex";
  return `
    <section class="card stack">
      <div class="row-between">
        <div>
          <h3 class="card-title">${ICONS.layers} Context Pack 四级信任分级与预算裁剪引擎</h3>
          <p class="card-sub">拖动预算滑块：必填策略与任务契约超预算时 <strong>Fail-Loud 报错 422</strong>；可选项超预算时自动裁剪并写入 <code>retrieval_clues</code></p>
        </div>
        <div class="row">
          <select class="select" id="ctx-client-select" style="width:auto;">
            <option value="codex" ${client === "codex" ? "selected" : ""}>Codex CLI</option>
            <option value="claude-code" ${client === "claude-code" ? "selected" : ""}>Claude Code</option>
            <option value="cursor" ${client === "cursor" ? "selected" : ""}>Cursor / IDE</option>
          </select>
          <button class="btn btn-primary btn-sm" id="btn-export-handoff">${ICONS.copy} 导出并复制交接包</button>
        </div>
      </div>

      <div class="list-item stack" style="background:var(--bg-elevated);">
        <div class="row-between">
          <label class="fw-bold text-sm" for="ctx-budget-slider">Token 预算上限：<span id="ctx-budget-val" class="mono" style="color:var(--brand);">${budget}</span> tokens</label>
          <div class="row">
            <button class="btn btn-danger btn-xs" data-budget-preset="180">极紧 180 (触发 Fail-Loud)</button>
            <button class="btn btn-amber btn-xs" data-budget-preset="900">紧凑 900 (触发裁剪线索)</button>
            <button class="btn btn-secondary btn-xs" data-budget-preset="2400">标准 2400</button>
            <button class="btn btn-secondary btn-xs" data-budget-preset="6000">宽裕 6000</button>
          </div>
        </div>
        <input id="ctx-budget-slider" type="range" min="120" max="6000" step="60" value="${budget}" style="width:100%;" />
      </div>

      <div id="ctx-preview-slot">
        <div class="alert">正在组装 Context Pack…</div>
      </div>

      ${
        detail.handoffs.length > 0
          ? `
        <div class="stack" style="margin-top:8px;">
          <div class="fw-bold text-sm">已持久化的不可变交接包 (${detail.handoffs.length})</div>
          ${detail.handoffs
            .map(
              (h) => `
            <div class="list-item row-between text-xs">
              <div class="row">
                <span class="badge badge-info">${esc(h.client_name)}</span>
                <span class="mono fw-bold">${esc(h.id)}</span>
                <span class="muted">已用 ${h.tokens_used}/${h.token_budget} tokens · 包含 ${h.included_count} / 省略 ${h.omitted_count}</span>
              </div>
              <span class="mono muted">digest ${shortHash(h.pack_digest, 12)} · ${fmtTime(h.created_at)}</span>
            </div>
          `
            )
            .join("")}
        </div>
      `
          : ""
      }
    </section>
  `;
}

function renderCheckpointTab(detail) {
  const { task, gate, checkpoints } = detail;
  return `
    <div class="split-even">
      <section class="card stack">
        <div class="row-between">
          <div>
            <h3 class="card-title">${ICONS.lock} 双因子乐观锁 Checkpoint 写入</h3>
            <p class="card-sub">必须同时匹配 <code>expected_revision</code> + <code>expected_snapshot</code>；相同 <code>idempotency_key</code> 幂等重放不重复加版本</p>
          </div>
        </div>

        <form id="cp-form" class="stack">
          <div class="grid-3">
            <div class="field">
              <label>expected_revision</label>
              <input class="input mono" name="expected_revision" id="cp-rev" type="number" value="${task.revision}" required />
            </div>
            <div class="field">
              <label>idempotency_key</label>
              <input class="input mono" name="idempotency_key" id="cp-idem" value="cp-rev${task.revision}-${Date.now().toString(36).slice(-4)}" required />
            </div>
            <div class="field">
              <label>客户端</label>
              <select class="select" name="client_name">
                <option value="codex">codex</option>
                <option value="claude-code">claude-code</option>
                <option value="cursor">cursor</option>
              </select>
            </div>
          </div>
          <div class="field">
            <label>expected_snapshot（64 位实时源码快照）</label>
            <input class="input mono" name="expected_snapshot" id="cp-snap" value="${esc(gate.live_snapshot_digest)}" required />
          </div>
          <div class="field">
            <label>已完成项（每行一条，仅记录为 Agent 自述）</label>
            <textarea class="textarea" name="completed" rows="2">核对分页越界逻辑并补充单元测试</textarea>
          </div>
          <div class="field">
            <label>未完成项（每行一条）</label>
            <textarea class="textarea" name="remaining" rows="2">执行隔离沙箱验证并等待 Owner 复核</textarea>
          </div>
          <div class="field">
            <label>下一步行动 (next_action)</label>
            <input class="input" name="next_action" value="运行 unittest-suite 获取最新 SHA-256 验证回执" />
          </div>

          <div class="row">
            <button type="submit" class="btn btn-primary btn-sm">保存 Checkpoint</button>
            <button type="button" class="btn btn-emerald btn-sm" id="btn-cp-replay" title="用刚才提交的相同幂等键与载荷重发，验证幂等重放">测试幂等重放</button>
            <button type="button" class="btn btn-danger btn-sm" id="btn-cp-conflict" title="故意提交过期版本号，触发 409 乐观锁拦截">模拟过期版本冲突 (409)</button>
          </div>
        </form>
        <div id="cp-result-slot"></div>
      </section>

      <section class="card stack">
        <h3 class="card-title">Checkpoint 交接历史 (${checkpoints.length})</h3>
        <div class="stack" style="max-height:520px;overflow-y:auto;">
          ${checkpoints
            .map(
              (cp) => `
            <div class="list-item stack">
              <div class="row-between">
                <div class="row">
                  <span class="badge badge-info">Rev v${cp.revision}</span>
                  <span class="badge">${esc(cp.client_name)}</span>
                  <span class="badge badge-warn">verified=false · 无发布权</span>
                </div>
                <span class="text-xs muted mono">${fmtTime(cp.created_at)}</span>
              </div>
              <div class="text-xs mono muted">快照 ${shortHash(cp.snapshot_digest, 16)} · 幂等键 <code>${esc(cp.idempotency_key)}</code></div>
              <div class="text-sm"><strong>下一步：</strong>${esc(cp.next_action || "—")}</div>
              <div class="grid-2 text-xs muted">
                <div>
                  <strong>已完成(自述)：</strong>
                  <ul style="margin:3px 0 0;padding-left:16px;">${(cp.completed || []).map((x) => `<li>${esc(x)}</li>`).join("") || "<li>无</li>"}</ul>
                </div>
                <div>
                  <strong>未完成：</strong>
                  <ul style="margin:3px 0 0;padding-left:16px;">${(cp.remaining || []).map((x) => `<li>${esc(x)}</li>`).join("") || "<li>无</li>"}</ul>
                </div>
              </div>
            </div>
          `
            )
            .join("")}
        </div>
      </section>
    </div>
  `;
}

function bindTaskWorkbenchEvents(root, detail, activeTab, ctx) {
  const { task, workspace } = detail;

  root.querySelectorAll("[data-task-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      ctx.state.taskTab = btn.getAttribute("data-task-tab");
      ctx.refresh();
    });
  });

  root.querySelector("#task-demo-drift")?.addEventListener("click", async () => {
    try {
      const res = await api.demoMutate(workspace.id, "drift");
      showToast(res.message, "warn", 4500);
      ctx.refresh();
    } catch (err) {
      showToast(err.message, "bad");
    }
  });

  root.querySelector("#task-demo-restore")?.addEventListener("click", async () => {
    try {
      const res = await api.demoMutate(workspace.id, "restore");
      showToast(res.message, "good");
      ctx.refresh();
    } catch (err) {
      showToast(err.message, "bad");
    }
  });

  // Sandbox Verification Buttons
  root.querySelectorAll("[data-quick-verify]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const profileName = btn.getAttribute("data-quick-verify");
      btn.disabled = true;
      btn.textContent = "隔离沙箱运行中…";
      try {
        const res = await api.runVerify(task.id, profileName);
        const passed = res.run.status === "passed";
        showToast(
          passed
            ? `隔离验证通过！(${res.run.duration_ms}ms · ${res.run.evidence_id.slice(0, 22)}…)`
            : `隔离验证失败 (exit=${res.run.exit_code})，已拦截门禁`,
          passed ? "good" : "bad",
          4200
        );
        ctx.state.taskTab = "verify";
        ctx.refresh();
      } catch (err) {
        showToast(err.message, "bad");
        btn.disabled = false;
      }
    });
  });

  // Gate & Real Git PR events
  root.querySelector("#btn-goto-iterate")?.addEventListener("click", () => {
    ctx.state.taskTab = "iterate";
    ctx.refresh();
  });

  root.querySelector("#btn-gen-pr-draft")?.addEventListener("click", async () => {
    try {
      const draft = await api.prDraft(task.id);
      const cm = root.querySelector("#pr-commit-msg");
      const pt = root.querySelector("#pr-title");
      const pb = root.querySelector("#pr-body");
      if (cm) cm.value = draft.commit_message;
      if (pt) pt.value = draft.pr_title;
      if (pb) pb.value = draft.pr_body;
      showToast("已基于最新验证回执与 Diff 自动生成 Commit 与 PR 说明", "good");
    } catch (err) {
      showToast(err.message, "bad");
    }
  });

  root.querySelector("#btn-submit-real-pr")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    try {
      const res = await api.submitPR(task.id, {
        commit_message: root.querySelector("#pr-commit-msg")?.value || "",
        pr_title: root.querySelector("#pr-title")?.value || "",
        pr_body: root.querySelector("#pr-body")?.value || "",
        mode: root.querySelector("#pr-mode")?.value || "auto",
      });
      showToast(`PR #${res.pr_number} 已提交 (${res.head_branch} @ ${res.commit_sha})`, "good", 4500);
      ctx.refresh();
    } catch (err) {
      showToast(err.message, "bad", 4800);
      btn.disabled = false;
    }
  });

  root.querySelector("#btn-gate-review")?.addEventListener("click", async () => {
    const reviewer = root.querySelector("#gate-reviewer")?.value || "";
    const note = root.querySelector("#gate-review-note")?.value || "";
    try {
      await api.ownerReview(task.id, reviewer, note);
      showToast("Owner 人工审阅签章已落账！", "good");
      ctx.refresh();
    } catch (err) {
      showToast(err.message, "bad", 4500);
    }
  });

  root.querySelector("#btn-gate-merge")?.addEventListener("click", async () => {
    try {
      const res = await api.executeMerge(task.id);
      showToast(
        res.merge_sha
          ? `真实 Git Merge 完成 (${res.merge_sha})，关联 Issue 已自动关闭！`
          : "四态门禁全部通过，合并已执行并写入审计台账！",
        "good",
        4800
      );
      ctx.refresh();
    } catch (err) {
      showToast(err.message, "bad", 4500);
    }
  });

  // Auto-Iteration Tab Events
  if (activeTab === "iterate") {
    root.querySelector("#iter-engine")?.addEventListener("change", (e) => {
      ctx.state.iterEngine = e.target.value;
    });
    root.querySelector("#iter-profile")?.addEventListener("change", (e) => {
      ctx.state.iterProfile = e.target.value;
    });
    root.querySelector("#btn-rollback-ws")?.addEventListener("click", async () => {
      if (!confirm("确定回滚工作区所有未提交改动并清理未跟踪文件吗？")) return;
      try {
        await api.rollbackTask(task.id);
        showToast("已安全回滚未提交改动并重新扫描 AST", "info");
        ctx.refresh();
      } catch (err) {
        showToast(err.message, "bad");
      }
    });
    root.querySelector("#btn-start-iteration")?.addEventListener("click", (e) => {
      const btn = e.currentTarget;
      const liveBox = root.querySelector("#iter-live-stream");
      btn.disabled = true;
      btn.textContent = "SSE 实时迭代执行中…";

      const params = {
        engine: root.querySelector("#iter-engine")?.value || "deterministic",
        profile_name: root.querySelector("#iter-profile")?.value || "",
        max_iterations: String(Number(root.querySelector("#iter-max-rounds")?.value || 3)),
        token_budget: String(Number(root.querySelector("#iter-budget")?.value || 2400)),
      };
      const streamUrl = api.autoIterateStreamUrl(task.id, params);

      const events = [];
      const renderLive = () => {
        if (!liveBox) return;
        liveBox.style.display = "flex";
        liveBox.innerHTML = `
          <div class="row-between">
            <span class="fw-bold text-xs" style="color:var(--brand);">● SSE 实时执行事件流</span>
            <span class="mono text-xs muted">${events.length} 事件</span>
          </div>
          ${events
            .map(
              (ev) => `
            <div class="row-between text-xs" style="padding:4px 8px;border-radius:6px;background:var(--bg-card);border:1px solid var(--border);">
              <span><span class="badge badge-info" style="margin-right:6px;">${esc(ev.tag)}</span>${esc(ev.text)}</span>
              <span class="mono muted">${esc(ev.meta || "")}</span>
            </div>
          `
            )
            .join("")}
        `;
      };

      if (typeof EventSource !== "undefined") {
        const es = new EventSource(streamUrl);
        es.onmessage = (msg) => {
          let payload = {};
          try {
            payload = JSON.parse(msg.data || "{}");
          } catch {
            return;
          }
          const kind = payload.event || "";
          if (kind === "init") {
            events.push({ tag: "INIT", text: `已切出特性分支 ${payload.branch || "main"}，引擎 ${payload.engine}`, meta: payload.profile });
          } else if (kind === "round_start") {
            events.push({ tag: `R${payload.iteration}`, text: "正在组装受控 Context Pack（四级信任分级）…" });
          } else if (kind === "context_ready") {
            events.push({ tag: `R${payload.iteration}·CTX`, text: `Context Pack 就绪（省略 ${payload.omitted_count} 项）`, meta: `${payload.tokens_used}/${payload.token_budget} tok` });
          } else if (kind === "planned") {
            events.push({ tag: `R${payload.iteration}·PLAN`, text: payload.plan || "生成补丁方案", meta: `${payload.edit_count} 处编辑` });
          } else if (kind === "patched") {
            events.push({ tag: `R${payload.iteration}·PATCH`, text: `原子写入 ${(payload.edited_files || []).join(", ")}` });
          } else if (kind === "checkpoint_saved") {
            events.push({ tag: `R${payload.iteration}·CP`, text: `双因子乐观锁 Checkpoint v${payload.revision} 已落账`, meta: payload.snapshot });
          } else if (kind === "verifying") {
            events.push({ tag: `R${payload.iteration}·SANDBOX`, text: `正在隔离沙箱运行 ${payload.profile}…` });
          } else if (kind === "round_complete") {
            events.push({ tag: `R${payload.iteration}·DONE`, text: `沙箱结果：${String(payload.verification_status || "").toUpperCase()} (exit ${payload.exit_code})`, meta: `${payload.duration_ms}ms` });
          } else if (kind === "round_error") {
            events.push({ tag: `R${payload.iteration}·ERR`, text: payload.error || "本轮异常", meta: `${payload.duration_ms}ms` });
          } else if (kind === "finished") {
            es.close();
            const res = payload.result || {};
            showToast(res.summary || "自动化迭代执行完毕", res.status === "succeeded" ? "good" : "warn", 5000);
            ctx.refresh();
            return;
          } else if (kind === "error") {
            es.close();
            showToast(payload.message || "流式迭代失败", "bad", 5000);
            btn.disabled = false;
            btn.textContent = "启动流式自动迭代 (SSE)";
            return;
          }
          renderLive();
        };
        es.onerror = () => {
          es.close();
          if (btn.disabled) {
            btn.disabled = false;
            btn.textContent = "启动流式自动迭代 (SSE)";
          }
        };
      } else {
        api
          .autoIterate(task.id, {
            engine: params.engine,
            profile_name: params.profile_name,
            max_iterations: Number(params.max_iterations),
            token_budget: Number(params.token_budget),
          })
          .then((res) => {
            showToast(res.summary, res.status === "succeeded" ? "good" : "warn", 5000);
            ctx.refresh();
          })
          .catch((err) => {
            showToast(err.message, "bad", 5000);
            btn.disabled = false;
            btn.textContent = "启动流式自动迭代 (SSE)";
          });
      }
    });
  }

  // Context Pack Tab
  if (activeTab === "context") {
    const slot = root.querySelector("#ctx-preview-slot");
    const slider = root.querySelector("#ctx-budget-slider");
    const valEl = root.querySelector("#ctx-budget-val");
    const clientSel = root.querySelector("#ctx-client-select");

    async function loadPreview(budget) {
      ctx.state.contextBudget = budget;
      if (valEl) valEl.textContent = String(budget);
      if (slider) slider.value = String(budget);
      if (!slot) return;
      try {
        const pack = await api.contextPreview(task.id, budget, clientSel?.value || "codex");
        const barColor = pack.utilization_pct > 90 ? "var(--amber)" : "var(--brand)";
        slot.innerHTML = `
          <div class="stack">
            <div class="row-between text-xs">
              <span>预算使用：<strong>${pack.tokens_used} / ${pack.token_budget} tokens</strong> (${pack.utilization_pct}%) · 必填开销 ${pack.required_tokens} tokens</span>
              <span class="mono muted">pack_digest: ${shortHash(pack.pack_digest, 16)} · 包含 ${pack.included_count} / 省略 ${pack.omitted_count}</span>
            </div>
            <div class="progress-track">
              <div class="progress-fill" style="width:${Math.min(100, pack.utilization_pct)}%;background:${barColor};"></div>
            </div>

            <div class="split-even">
              <div class="stack">
                <div class="fw-bold text-sm">已装入上下文条目 (${pack.included_count})</div>
                ${pack.included
                  .map((it) => {
                    const [tLabel, tCls] = TRUST_BADGE[it.trust_tier] || [it.trust_tier, ""];
                    return `
                    <div class="list-item stack" style="gap:5px;">
                      <div class="row-between">
                        <div class="row">
                          <span class="badge ${tCls}">${esc(tLabel)}</span>
                          ${it.required ? `<span class="badge badge-bad">REQUIRED</span>` : `<span class="badge">OPTIONAL</span>`}
                        </div>
                        <span class="mono text-xs muted">${it.estimated_tokens} tok</span>
                      </div>
                      <div class="fw-bold text-sm">${esc(it.title)}</div>
                      <div class="text-xs muted mono truncate">${esc(it.source_path)}</div>
                      <pre style="margin:0;white-space:pre-wrap;font-size:11px;color:var(--text-secondary);background:var(--bg-elevated);padding:8px;border-radius:6px;max-height:110px;overflow:auto;">${esc(it.content.slice(0, 320))}${it.content.length > 320 ? "…" : ""}</pre>
                    </div>
                  `;
                  })
                  .join("")}
              </div>

              <div class="stack">
                <div class="fw-bold text-sm">预算裁剪省略清单 &amp; 补取线索 (${pack.omitted_count})</div>
                ${
                  pack.retrieval_clues.length === 0
                    ? `<div class="alert alert-good text-xs">当前预算充裕，无可选条目被裁剪。尝试点击上方「紧凑 900」或拖动滑块观察动态裁剪！</div>`
                    : pack.retrieval_clues
                        .map(
                          (c) => `
                      <div class="list-item stack" style="gap:4px;border-style:dashed;">
                        <div class="row-between">
                          <span class="fw-bold text-sm">${esc(c.title)}</span>
                          <span class="badge badge-warn">-${c.estimated_tokens} tok · ${esc(c.reason)}</span>
                        </div>
                        <div class="text-xs muted mono">补取线索：<code>${esc(c.fetch_hint)}</code></div>
                      </div>
                    `
                        )
                        .join("")
                }
              </div>
            </div>
          </div>
        `;
      } catch (err) {
        if (err.code === "context_budget_overflow") {
          const det = err.detail || {};
          slot.innerHTML = `
            <div class="alert alert-bad stack">
              <div class="row-between">
                <strong>422 Fail-Loud · ContextBudgetOverflowError（拒绝静默截断）</strong>
                <span class="badge badge-bad">必填 ${det.required_tokens} &gt; 预算 ${det.token_budget}</span>
              </div>
              <div>${esc(err.message)}</div>
              <div class="stack">
                ${(det.required_breakdown || [])
                  .map(
                    (b) =>
                      `<div class="text-xs mono">• [REQUIRED] ${esc(b.title)} (${esc(b.source_path)}) = <strong>${b.tokens} tokens</strong></div>`
                  )
                  .join("")}
              </div>
            </div>
          `;
        } else {
          slot.innerHTML = `<div class="alert alert-bad">${esc(err.message)}</div>`;
        }
      }
    }

    let t;
    slider?.addEventListener("input", (e) => {
      const v = Number(e.target.value);
      if (valEl) valEl.textContent = String(v);
      clearTimeout(t);
      t = setTimeout(() => void loadPreview(v), 120);
    });
    root.querySelectorAll("[data-budget-preset]").forEach((btn) => {
      btn.addEventListener("click", () => void loadPreview(Number(btn.getAttribute("data-budget-preset"))));
    });
    clientSel?.addEventListener("change", (e) => {
      ctx.state.handoffClient = e.target.value;
      void loadPreview(ctx.state.contextBudget || 2400);
    });
    root.querySelector("#btn-export-handoff")?.addEventListener("click", async () => {
      try {
        const res = await api.exportHandoff(task.id, {
          client_name: clientSel?.value || "codex",
          token_budget: ctx.state.contextBudget || 2400,
        });
        await copyText(JSON.stringify(res.pack, null, 2), `交接包 ${res.id} 已保存并复制到剪贴板！`);
        ctx.refresh();
      } catch (err) {
        showToast(err.message, "bad");
      }
    });

    void loadPreview(ctx.state.contextBudget || 2400);
  }

  // Checkpoint Tab
  if (activeTab === "checkpoint") {
    const form = root.querySelector("#cp-form");
    const resultSlot = root.querySelector("#cp-result-slot");
    const splitLines = (s) =>
      String(s || "")
        .split("\n")
        .map((l) => l.trim())
        .filter(Boolean);

    function collectPayload(override = {}) {
      const fd = new FormData(form);
      return {
        expected_revision: Number(fd.get("expected_revision")),
        expected_snapshot: String(fd.get("expected_snapshot") || "").trim(),
        idempotency_key: String(fd.get("idempotency_key") || "").trim(),
        client_name: String(fd.get("client_name") || "codex"),
        completed: splitLines(fd.get("completed")),
        remaining: splitLines(fd.get("remaining")),
        decisions: [],
        blockers: [],
        next_action: String(fd.get("next_action") || ""),
        ...override,
      };
    }

    async function submitCp(payload) {
      try {
        const res = await api.saveCheckpoint(task.id, payload);
        ctx.state.lastCheckpointPayload = payload;
        if (resultSlot) {
          resultSlot.innerHTML = `
            <div class="alert ${res.replayed ? "alert-info" : "alert-good"} text-xs mono">
              <strong>${res.replayed ? "幂等重放成功 (replayed=true，版本号未重复推进)" : `Checkpoint 已原子落账 -> Rev v${res.revision}`}</strong><br/>
              checkpoint_id=${esc(res.checkpoint_id)} | verified=${res.verified} | grants_publication_authority=${res.grants_publication_authority}
            </div>
          `;
        }
        showToast(res.replayed ? "幂等重放命中：未产生重复记录" : `Checkpoint 保存成功 (Rev v${res.revision})`, "good");
        if (!res.replayed) {
          setTimeout(() => ctx.refresh(), 550);
        }
      } catch (err) {
        if (resultSlot) {
          resultSlot.innerHTML = `<div class="alert alert-bad text-xs"><strong>${err.status} ${esc(err.code)}：</strong>${esc(err.message)}</div>`;
        }
        showToast(err.message, "bad", 4500);
      }
    }

    form?.addEventListener("submit", (e) => {
      e.preventDefault();
      void submitCp(collectPayload());
    });

    root.querySelector("#btn-cp-replay")?.addEventListener("click", () => {
      if (!ctx.state.lastCheckpointPayload) {
        showToast("请先点击「保存 Checkpoint」，再点击「测试幂等重放」", "warn");
        return;
      }
      void submitCp(ctx.state.lastCheckpointPayload);
    });

    root.querySelector("#btn-cp-conflict")?.addEventListener("click", () => {
      void submitCp(
        collectPayload({
          expected_revision: Math.max(1, task.revision - 1),
          idempotency_key: `stale-test-${Date.now().toString(36)}`,
        })
      );
    });
  }
}
