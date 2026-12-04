# RepoSteward · Coding Agent 生产控制面（v2.1 重构版）

一个完全可本地运行、端到端闭环的 **Coding Agent 生产级控制面**，在保留 RepoSteward 核心不可变工程边界的基础上，完整打通 **Issue 智能整理 → 自动迭代修复闭环 → 真实 Git/GitHub PR 提交与合并**。

## 核心工程能力

1. **Issue 整理中心（`backend/app/issue_manager.py`）**：支持从 GitHub 仓库一键同步 Open Issues（支持 `gh` CLI 或 PAT），也支持本地新建；自动完成 `bug / feature / chore / docs / security` 分类、`P0–P3` 优先级打分、基于 AST 索引的受影响文件定位与中英文重复 Issue 检测，并在人类审核确认后升级为受控 Task + 自动切出真实特性分支 `rs/issue-<num>-<slug>`。
2. **自动化项目迭代引擎（`backend/app/auto_iterator.py`）**：严格按 **Plan → Patch（作用域守卫拦截 `AGENTS.md` 等受保护文件）→ Checkpoint（双因子乐观锁，不授予验证权）→ Isolated Sandbox Verifier（隔离副本 + 防 TOCTOU）→ Self-Healing Retry（失败日志驱动自愈）** 闭环执行；开箱支持零 Key 确定性引擎，也支持在 Web UI 右上角「模型 & GitHub」配置 OpenAI 兼容 LLM（GPT / DeepSeek / Claude / 本地 vLLM）。
3. **真实 Git Commit & PR 交付门禁（`backend/app/git_pr.py` & `delivery_gate.py`）**：通过隔离验证后自动生成 Conventional Commit 消息与附带 `verification:<sha256>` 证据 ID 的 PR Markdown 草稿；一键执行真实 `git commit`，支持提交真实 GitHub PR（`git push` + GitHub API / `gh`）或本地 Git PR，经 Owner 审阅后执行真实 `git merge --no-ff` 并自动关闭关联 Issue。
4. **SQLite WAL 台账、租约锁与审计日志（`backend/app/db.py`）**：Schema v3、读写分离连接、`BEGIN IMMEDIATE` 原子事务、`run_leases` 互斥锁、密钥脱敏配置与只追加审计日志。
5. **AST 静态理解与双重盘点新鲜度（`backend/app/ast_indexer.py`）**：提取源码符号与 `code:<sha256>` 证据 ID，扫描前后双重盘点防竞态，源码改动 1 字节立即标为 `STALE`。
6. **四级信任分级 Context Pack 预算引擎（`backend/app/context_engine.py`）**：区分权威策略 / 任务契约 / 独立证据 / Agent 未核验自述；必填超预算 **Fail-Loud 抛出 422**，支持导出不可变 Handoff Pack。
7. **双因子乐观锁 Checkpoint 与幂等重放（`backend/app/task_ledger.py`）**：同时校验 `expected_revision` 与 `expected_snapshot`；相同 `idempotency_key` + 相同载荷安全重放，不同载荷 409 拒绝。
8. **MCP 七工具单工作区 ScopedBridge（`backend/app/mcp_bridge.py`）**：`project / understanding / context / evidence / checkpoint / verification / operation` 强绑定单一 `workspace_id` 与 `scope_digest`，严格限制只读边界与 64KB 帧体积。

## 一键本地启动

```bash
pip install -r requirements.txt   # 如环境尚未安装 fastapi/uvicorn/httpx
chmod +x start.sh
./start.sh
```

浏览器打开：`http://127.0.0.1:8787`

## 自动化测试

```bash
python3 -m unittest discover -s tests -v
```
