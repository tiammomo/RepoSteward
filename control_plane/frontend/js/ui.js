/** Shared UI helpers: HTML escaping, badges, toasts, modals, clipboard, time formatting */

export function esc(val) {
  return String(val ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function shortHash(hash, len = 12) {
  if (!hash) return "—";
  return String(hash).slice(0, len);
}

export function fmtTime(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("zh-CN", { hour12: false });
}

export function showToast(message, tone = "info", duration = 3200) {
  const root = document.getElementById("toast-root");
  if (!root) return;
  const el = document.createElement("div");
  el.className = `toast ${tone === "good" ? "toast-good" : tone === "bad" ? "toast-bad" : tone === "warn" ? "toast-warn" : ""}`;
  el.textContent = message;
  root.appendChild(el);
  setTimeout(() => {
    el.style.opacity = "0";
    el.style.transition = "opacity 0.2s ease";
    setTimeout(() => el.remove(), 220);
  }, duration);
}

export async function copyText(text, successMsg = "已复制到剪贴板") {
  try {
    await navigator.clipboard.writeText(text);
    showToast(successMsg, "good");
    return true;
  } catch {
    showToast("复制失败，请手动选中复制", "warn");
    return false;
  }
}

export function freshnessBadge(status) {
  const map = {
    current: ["CURRENT · 最新", "badge-good"],
    current_source: ["CURRENT · 源码一致", "badge-good"],
    stale: ["STALE · 源码已漂移", "badge-warn"],
    stale_source: ["STALE · 文件已变更", "badge-warn"],
    stale_source_changed: ["STALE · 源码已变更", "badge-warn"],
    stale_profile_changed: ["STALE · 配置已变更", "badge-warn"],
    not_scanned: ["未扫描", "badge-info"],
    missing: ["未验证", "badge-warn"],
    missing_path: ["路径缺失", "badge-bad"],
  };
  const [label, cls] = map[status] || [status || "未知", ""];
  return `<span class="badge ${cls}">${esc(label)}</span>`;
}

export function stageBadge(stage) {
  const map = {
    draft: ["草稿", ""],
    prepared: ["1/4 Prepared", "badge-info"],
    verified: ["2/4 Verified", "badge-good"],
    published: ["3/4 PR Published", "badge-violet"],
    mergeable: ["4/4 Ready to Merge", "badge-good"],
    merged: ["已合并 Merged", "badge-good"],
  };
  const [label, cls] = map[stage] || [stage || "未知", ""];
  return `<span class="badge ${cls}">${esc(label)}</span>`;
}

export function renderColoredDiff(diffText) {
  if (!diffText || !diffText.trim()) {
    return `<div class="alert alert-good text-xs">当前无未提交代码 Diff。</div>`;
  }
  const lines = String(diffText).split("\n");
  const html = lines
    .map((line) => {
      if (line.startsWith("+++") || line.startsWith("---") || line.startsWith("@@") || line.startsWith("diff ")) {
        return `<span class="diff-hunk">${esc(line)}</span>`;
      }
      if (line.startsWith("+")) {
        return `<span class="diff-add">${esc(line)}</span>`;
      }
      if (line.startsWith("-")) {
        return `<span class="diff-del">${esc(line)}</span>`;
      }
      return `<span class="diff-ctx">${esc(line)}</span>`;
    })
    .join("");
  return `<div class="code-box" style="padding:8px 0;">${html}</div>`;
}

export function openModal(title, bodyHtml, onBind) {
  const root = document.getElementById("modal-root");
  if (!root) return;
  root.innerHTML = `
    <div class="modal-backdrop" id="active-modal">
      <div class="modal-card">
        <div class="row-between" style="margin-bottom: 14px;">
          <h3 class="card-title">${esc(title)}</h3>
          <button class="btn btn-ghost btn-xs" id="modal-close-btn">关闭</button>
        </div>
        <div>${bodyHtml}</div>
      </div>
    </div>
  `;
  const close = () => {
    root.innerHTML = "";
  };
  root.querySelector("#modal-close-btn")?.addEventListener("click", close);
  root.querySelector("#active-modal")?.addEventListener("click", (e) => {
    if (e.target.id === "active-modal") close();
  });
  if (onBind) onBind(root, close);
}
