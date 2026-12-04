import { api } from "../api.js";
import { ICONS } from "../icons.js";
import { esc, fmtTime, showToast } from "../ui.js";

export async function renderAudit(root) {
  const { items } = await api.audit(120);
  const entityTypes = Array.from(new Set(items.map((i) => i.entity_type))).sort();

  root.innerHTML = `
    <section class="card stack">
      <div class="card-header">
        <div>
          <h2 class="card-title">${ICONS.shield} 只追加审计日志 (${items.length})</h2>
          <p class="card-sub">完整记录工作区扫描、Issue 整理、任务创建、Checkpoint 写入、隔离沙箱验证、自动迭代与四态门禁流转</p>
        </div>
        <div class="row">
          <select class="select" id="audit-entity-filter" style="width:auto;min-width:130px;">
            <option value="">全部对象类型</option>
            ${entityTypes.map((et) => `<option value="${esc(et)}">${esc(et)}</option>`).join("")}
          </select>
          <input class="input" id="audit-filter" style="width:220px;" placeholder="过滤动作 / 对象 / 主体…" />
          <button class="btn btn-secondary btn-sm" id="btn-export-audit">导出审计 JSON</button>
        </div>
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
              <tr data-entity="${esc(a.entity_type)}" data-search="${esc(`${a.action} ${a.actor} ${a.entity_type} ${a.entity_id} ${JSON.stringify(a.detail)}`.toLowerCase())}">
                <td class="mono text-xs muted" style="white-space:nowrap;">${a.id}</td>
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

  const applyFilter = () => {
    const q = (root.querySelector("#audit-filter")?.value || "").trim().toLowerCase();
    const et = root.querySelector("#audit-entity-filter")?.value || "";
    root.querySelectorAll("#audit-table tbody tr").forEach((tr) => {
      const hay = tr.getAttribute("data-search") || "";
      const rowEt = tr.getAttribute("data-entity") || "";
      const match = (!q || hay.includes(q)) && (!et || rowEt === et);
      tr.style.display = match ? "" : "none";
    });
  };

  root.querySelector("#audit-filter")?.addEventListener("input", applyFilter);
  root.querySelector("#audit-entity-filter")?.addEventListener("change", applyFilter);
  root.querySelector("#btn-export-audit")?.addEventListener("click", () => {
    const blob = new Blob(
      [JSON.stringify({ exported_at: new Date().toISOString(), count: items.length, items }, null, 2)],
      { type: "application/json" }
    );
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `reposteward-audit-${Date.now()}.json`;
    a.click();
    URL.revokeObjectURL(url);
    showToast(`已导出 ${items.length} 条只追加审计记录`, "good");
  });
}
