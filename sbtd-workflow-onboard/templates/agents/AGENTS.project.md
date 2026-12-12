# SBTD 项目规则

项目事实、下层 AGENTS 优先。可见时继承全局规则和 `sbtd-task`；`project-only` 非全局启用。

## 所有模式的项目入口

先验根、任务、分支、授权。模式：本次选择 > 同任务记录 > 新任务 default；旧模式缺失或多候选须问。升降说明现模式、理由及保留选项，暂停等用户决定；`mode_note` 记建议、决定及理由，续接遵守，无新实质风险不重提。分支冲突换 worktree、明确重绑或只读。

开工、续接、审查／决定、提交／推送／开 PR 前及退出时核对 task。成对记开始与完成（验证、写者、时间）；重读、原子追加、与代码同 commit。可写时追加漂移，不改状态、不回填前 PR。

用 `TaskStore.current_binding()`。已跟踪 lite/strict：A fetch 比默认分支；B 无远端比 HEAD／绑定／工作区。C default、未跟踪或非 Git：范围、清单、SHA-256（含 ignored 证据）。git init 后逐项确认重绑、留旧哈希；缺证据不可考。

需求清楚，说明未完整调用 `grill-with-docs` 的原因。完整 `grill-with-docs` 后，所有模式必须调用 `book-ddd-distilled-modeling` 并输出独立 DDD Boundary Review；仅 `confirmed` 可确认需求或设计／实现，缺 Skill 或证据即 `blocked`。

只读三模式均不写 task、active、handoff、developer、ignore 或产生查询副作用。纯问答不建任务；授权、绑定、路径及 ignore 安全后尽早保存模式。

## 无全局 Skill 的最小 fallback

default 调查、实现、定向验证；lite 加目标、步骤、记录和交付；strict 跑适用 before-dev/check/finish-work。先证实 bug 和保留行为。

strict 列 Book Gate Plan：触发、阶段、`planned/running/passed/blocked/not-required`。reviewer 管结论及重试；缺必需 Skill／证据即 `blocked`：

- `book-refactoring-pass`：改既有生产代码前；仅 legacy 批准时先做行为保持 seam，再回 legacy、重过本门。
- `book-legacy-change-safety`：既有 bug、弱测试、行为不清、隐藏依赖或高回归风险；改前建安全网。
- `book-ddd-distilled-modeling`：完整 grill 后必需；术语、领域规则、边界或模型歧义须在需求／设计稳定前复核。
- `book-ddia-data-design`：持久／共享数据或缓存、跨请求／进程缓存、schema／迁移、异步／跨服务流、queue/event/stream/job、ETL/analytics、API／数据归属、真源、事务、读写、backfill/replay/rollback/recovery；设计稳定前。
- `book-release-readiness`：service/API/auth/billing/notification、job/queue/scheduler、外部集成、数据管道、部署／迁移／rollout 或 runtime 变更；适用测试门禁及 `project-validation` 后，完成／发布前。

default 本地 `.sbtd/tasks/<id>/task.md`，lite/strict／共享 `ai/tasks/<id>/task.md`。字段：`schema_version: 1`、id、workflow_mode、mode_source（隐式 default／显式 user）、mode_note、status、branch、created_at、updated_at、completed_at；parent 按需。时间真实带时区，branch 实分支／`detached:<完整 SHA>`／非 Git null。

task 独占模式和状态；active 仅 `schema_version/task_id/task_path`，index 仅导航。未知 schema／模式、逃逸／软链、父子冲突或双副本不覆盖。保存失败须说明，保持会话选择。

`planned → in-progress → checking → done`；退审回 `in-progress`。有验收证据才 done 并记完成时间；否则 `completed_at: null`。重开回 `planned` 留旧证。`cancelled` 不级联；子未终止则父不终止。阻塞写非空 `blocked_reason`，禁 `blocked_from`；解除清原因，恢复最近未解除的入阻塞前态，未知由用户择 planned/in-progress/checking。字段与 `## 状态事件`（at/from/to/reason/evidence）原子写。

旧格式（五列非空、at 合法或 unknown、事件 schema 不符）不追溯；解析错误拒绝。历史直接 done 不改。首次追加才封存旧行数和原文 SHA-256，严验后缀，不补造未知模式／时间。

B 方案：CLEAN 后只提交 `task.md`，仅改 status／completed_at／updated_at，追加 `checking → done`（CLEAN 父 SHA／对应 CI run）。越界重审，Reviewy 复核且 CI 全绿。仅文件核对无审查时可同一步依次 checking、done。

本地写前验路径和 ignore/tracked，缺保护另取窄授权。提升、归档、清理、发布另确认。清理先展示实际清单；同流程重计划展示剩余项，目标效果不变才沿用同意（可减绑定回执证实已完成项）。未知消失、改动、失败先停；用当前 `plan_id`，单列跨项目 MCP 影响。init/reset 不清理，Git tag 不备份 ignored／HOME。

## 路径与工具边界

- 长期规范 `docs/spec`；lesson 沿用项目入口，默认 `docs/spec/lessons.md`。
- handoff 仅真实续接有变化才写受保护的 `docs/handoffs/{YYYY_mm_dd}-{task-key}.md`；完整 ID 安全编码，快照不覆盖 task。任务／会话退出独立、会话优先；仅显式恢复对应范围。只提示七日内分支匹配的未完交接。
- BDD 依项目，默认中文场景＋英文关键词。`project-validation`：MCP 不替 CLI；留原生报告及同 stem 中文汇总，runner current 非归档。mock、旧 SHA、dirty local 不证明当前 full-stack。
- 源码、LSP、契约优先；空结果不证明无影响。仅查授权单仓，显式 `/home` 纳管的 Home Repo 除外。启用 DNT 或用本地工具；禁止外传源码、diff、作者信息及 LLM/cloud。
- UI 用现有设计系统、`impeccable`／`shadcn`。视觉验收须查看真实渲染的 PNG 或截图，确认无裁切、断行或越界，不得仅凭源码或 DOM 验收。

## 身份、输出和交付

仅写长期 lesson 才验 `.sbtd/developer`：正常 UTF-8 文件唯一 name 原样匹配 `^[a-z0-9]+$`。仅确实缺失且已证实 linked worktree 才读同仓主 checkout；异常不绕过。

worktree 归属及允许来源缺失均证实后才询问；确认、验路径和 ignore/tracked 后非覆盖建身份。缺名时 strict 必需 lesson 未完成。只写己方块，新 ID／锚点查重。

样式不改模式。交付列结论、文件、验证、跳过及风险／恢复限制；任务、报告及共享 lesson 不含凭据、PII、生产数据或私密原件。

单职责单写者，单环境单控制者。旧工具仅显式迁移；并发或改动先停写。
