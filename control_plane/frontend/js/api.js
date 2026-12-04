/** Typed Fetch client for RepoSteward Control Plane API */

export class ApiError extends Error {
  constructor(status, code, message, detail = null) {
    super(message || `HTTP ${status}`);
    this.status = status;
    this.code = code || "error";
    this.detail = detail;
  }
}

async function request(method, path, body = null) {
  const opts = {
    method,
    headers: { Accept: "application/json" },
  };
  if (body !== null) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const resp = await fetch(path, opts);
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    const errObj = data?.error || {};
    const msg = errObj.message || data?.detail || `请求失败 (${resp.status})`;
    throw new ApiError(resp.status, errObj.code || "http_error", msg, errObj.detail || null);
  }
  return data;
}

export const api = {
  capabilities: () => request("GET", "/api/v1/capabilities"),
  overview: () => request("GET", "/api/v1/overview"),
  workspaces: () => request("GET", "/api/v1/workspaces"),
  linkWorkspace: (payload) => request("POST", "/api/v1/workspaces", payload),
  unlinkWorkspace: (id) => request("DELETE", `/api/v1/workspaces/${id}`),
  workspaceDetail: (id, q = "") =>
    request("GET", `/api/v1/workspaces/${id}${q ? `?q=${encodeURIComponent(q)}` : ""}`),
  scanWorkspace: (id) => request("POST", `/api/v1/workspaces/${id}/scan`),
  readEvidence: (wsId, evidenceId) =>
    request("GET", `/api/v1/workspaces/${wsId}/evidence/${encodeURIComponent(evidenceId)}`),
  registerProfile: (wsId, payload) => request("POST", `/api/v1/workspaces/${wsId}/profiles`, payload),
  demoMutate: (wsId, mode) => request("POST", `/api/v1/workspaces/${wsId}/demo-mutate`, { mode }),
  resetDemo: () => request("POST", "/api/v1/demo/reset"),

  tasks: (workspaceId = "") =>
    request("GET", `/api/v1/tasks${workspaceId ? `?workspace_id=${encodeURIComponent(workspaceId)}` : ""}`),
  createTask: (payload) => request("POST", "/api/v1/tasks", payload),
  taskDetail: (id) => request("GET", `/api/v1/tasks/${id}`),
  saveCheckpoint: (taskId, payload) => request("POST", `/api/v1/tasks/${taskId}/checkpoints`, payload),
  contextPreview: (taskId, budget, client = "codex") =>
    request("GET", `/api/v1/tasks/${taskId}/context-preview?token_budget=${budget}&client_name=${encodeURIComponent(client)}`),
  exportHandoff: (taskId, payload) => request("POST", `/api/v1/tasks/${taskId}/handoffs`, payload),
  runVerify: (taskId, profileName) =>
    request("POST", `/api/v1/tasks/${taskId}/verify`, { profile_name: profileName }),
  publishPR: (taskId, prUrl) => request("POST", `/api/v1/tasks/${taskId}/gate/publish-pr`, { pr_url: prUrl }),
  ownerReview: (taskId, reviewer, note) =>
    request("POST", `/api/v1/tasks/${taskId}/gate/owner-review`, { reviewer, note }),
  executeMerge: (taskId) => request("POST", `/api/v1/tasks/${taskId}/gate/merge`, {}),
  gitDelivery: (taskId) => request("GET", `/api/v1/tasks/${taskId}/git-delivery`),
  prDraft: (taskId) => request("GET", `/api/v1/tasks/${taskId}/pr-draft`),
  prReadiness: (taskId) => request("GET", `/api/v1/tasks/${taskId}/pr-readiness`),
  rollbackTask: (taskId) => request("POST", `/api/v1/tasks/${taskId}/rollback`, {}),
  submitPR: (taskId, payload) => request("POST", `/api/v1/tasks/${taskId}/pr/submit`, payload),
  autoIterate: (taskId, payload) => request("POST", `/api/v1/tasks/${taskId}/iterate`, payload),
  autoIterateStreamUrl: (taskId, params = {}) => {
    const qs = new URLSearchParams(params).toString();
    return `/api/v1/tasks/${taskId}/iterate/stream${qs ? `?${qs}` : ""}`;
  },
  rollbackWorkspace: (wsId) => request("POST", `/api/v1/workspaces/${wsId}/rollback`, {}),
  batchPlan: (wsId, wipLimit = 3, maxParallel = 2) =>
    request("GET", `/api/v1/workspaces/${wsId}/batch-plan?wip_limit=${wipLimit}&max_parallel=${maxParallel}`),
  batchTriage: (wsId) => request("POST", `/api/v1/workspaces/${wsId}/batch-triage`, {}),
  workspaceHealth: (wsId) => request("GET", `/api/v1/workspaces/${wsId}/health`),
  generateAgentsMd: (wsId) => request("POST", `/api/v1/workspaces/${wsId}/generate-agents-md`, {}),

  issues: (wsId = "", status = "all") =>
    request("GET", `/api/v1/issues?workspace_id=${encodeURIComponent(wsId)}&triage_status=${encodeURIComponent(status)}`),
  createIssue: (payload) => request("POST", "/api/v1/issues", payload),
  syncGithubIssues: (wsId) => request("POST", `/api/v1/workspaces/${wsId}/issues/sync-github`, {}),
  autoTriageIssues: (wsId) => request("POST", `/api/v1/workspaces/${wsId}/issues/auto-triage`, {}),
  promoteIssue: (issueId, payload) => request("POST", `/api/v1/issues/${issueId}/promote`, payload),

  getSettings: () => request("GET", "/api/v1/settings"),
  updateSettings: (payload) => request("PUT", "/api/v1/settings", payload),
  testSettings: () => request("POST", "/api/v1/settings/test", {}),

  mcpTools: () => request("GET", "/api/v1/mcp/tools"),
  mcpInvoke: (payload) => request("POST", "/api/v1/mcp/invoke", payload),
  audit: (limit = 80, filters = {}) => {
    const qs = new URLSearchParams({ limit: String(limit) });
    if (filters.q) qs.set("q", filters.q);
    if (filters.action) qs.set("action", filters.action);
    if (filters.entity_type) qs.set("entity_type", filters.entity_type);
    return request("GET", `/api/v1/audit?${qs.toString()}`);
  },
};
