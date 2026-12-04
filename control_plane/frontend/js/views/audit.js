import { api } from "../api.js";
import { ICONS } from "../icons.js";
import { esc, fmtTime } from "../ui.js";

export async function renderAudit(root) {
  const { items } = await api.audit(100);
  root.innerHTML = `
    <section class="card">
      <div class="card-header">
        <div>
          <h2 class="card-title">${ICONS.shield} 只追加审计日志 (${items.length})</h2>
          <p class="card-sub">完整记录工作区扫描、任务创建、Checkpoint 写入、隔离沙箱验证、交接包导出与四态门禁流转</p>
        </div>
        <input class="input" id="audit-filter" style="width:240px;" placeholder="过滤动作 / 对象 / 主体…" />
      </div>
      <div style="overflow-x:auto;">
        <table class="data-table" id="audit-table">
          <thead>
            <tr>
              <th>#</th>
              <th>时间</th>
              <th>动作</th>
              <th>主体</th>
              <th>目标对象</th>
              <th>结构化详情</th>
            </tr>
          </thead>
          <tbody>
            ${items
              .map(
                (a) => `
              <tr data-search="${esc(`${a.action} ${a.actor} ${a.entity_type} ${a.entity_id} ${JSON.stringify(a.detail)}`.toLowerCase())}">
                <td class="mono text-xs muted">${a.id}</td>
                <td class="mono text-xs muted">${fmtTime(a.created_at)}</td>
                <td><span class="badge badge-info">${esc(a.action)}</span></td>
                <td class="mono text-xs">${esc(a.actor)}</td>
                <td class="mono text-xs">${esc(a.entity_type)}:${esc(a.entity_id)}</td>
                <td class="mono text-xs muted">${esc(JSON.stringify(a.detail))}</td>
              </tr>
            `
              )
              .join("")}
          </tbody>
        </table>
      </div>
    </section>
  `;

  root.querySelector("#audit-filter")?.addEventListener("input", (e) => {
    const q = e.target.value.trim().toLowerCase();
    root.querySelectorAll("#audit-table tbody tr").forEach((tr) => {
      const hay = tr.getAttribute("data-search") || "";
      tr.style.display = !q || hay.includes(q) ? "" : "none";
    });
  });
}
