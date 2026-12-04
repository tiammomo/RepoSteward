# RepoSteward · Coding Agent 生产控制面（v2.2 重构版）

一个完全可本地运行、端到端闭环的 **Coding Agent 生产级控制面**，在严守 RepoSteward 不可变工程边界的基础上，完整打通 **仓库健康体检 → Issue 智能整理与冲突波次排期 → SSE 流式自动迭代修复 → PR 安全预检与真实 Git/GitHub 交付合并**。

## 核心工程能力

1. **Issue 整理中心与多 Issue 冲突波次调度（`issue_manager.py` & `batch_planner.py`）**：一键同步 GitHub Open Issues（`gh` CLI / PAT）或本地新建，自动完成分类、`P0–P3` 优先级打分、AST 受影响文件定位与中英文重复检测；基于 AST 影响面自动构建文件重叠冲突图并拆分为不冲突并行波次（Wave 1 / Wave 2...）与 WIP 容量治理，经人工审阅后升级为受控 Task 并自动切出真实特性分支 `rs/issue-<num>-<slug>`。
2. **SSE 实时流式自动迭代引擎 & 安全回滚（`auto_iterator.py`）**：通过 Server-Sent Events 实时推送 `初始化分支 → 组装 Context Pack → 补丁规划 → 原子写盘（拦截 AGENTS.md 等受保护文件）→ 双因子乐观锁 Checkpoint → 隔离沙箱验证（防 TOCTOU + Stale-on-Diff）→ 自愈重试` 全过程，并支持一键安全回滚未提交改动；内置零 Key 确定性引擎，也支持在「模型 & GitHub」配置 OpenAI 兼容大模型并实时检测连通性。
3. **PR 安全预检门禁 & 真实 Git/GitHub 交付（`git_pr.py` & `delivery_gate.py`）**：提交前强制运行 6 项安全预检（硬编码 Token/私钥/API Key 泄漏拦截、受保护策略红线、`breakpoint()/pdb` 调试残留、Diff 爆炸半径预算、源码单测配对、特性分支隔离），自动生成携带 `verification:<sha256>` 证据 ID 的 PR 草稿并执行真实 `git commit`、GitHub PR / 本地 Git PR 与 Owner 审阅后 `git merge --no-ff` + 关联 Issue 自动关闭。
4. **仓库开源健康度 & AI 协作就绪度体检（`repo_health.py`）**：对任意接入本地 Git 仓库进行 8 维度 0–100 分实时体检（`AGENTS.md` 策略、单测覆盖、Git 卫生、受信任 Profile、AST 语法与新鲜度、密钥安全、CI/CD、文档协议），支持一键补齐仓库定制 `AGENTS.md`。
5. **SQLite WAL 台账、租约锁与可导出审计日志（`db.py`）**：Schema v3、读写分离连接、`BEGIN IMMEDIATE` 原子事务、`run_leases` 互斥锁、密钥脱敏存储、只追加审计日志筛选与 JSON 导出，以及全站 `⌘K / Ctrl+K` 命令面板。
6. **AST 静态理解、四级信任 Context Pack 与 MCP 7 工具 `ScopedBridge`**：双重盘点防竞态、`code:<sha256>` 证据核验、Context 必填超预算 Fail-Loud 422 报错与单工作区 `scope_digest` 锁。

## 一键本地启动

```bash
pip install -r requirements.txt
chmod +x start.sh
./start.sh
```

浏览器打开：`http://127.0.0.1:8787`

## 自动化测试（11/11）

```bash
python3 -m unittest discover -s tests -v
```
