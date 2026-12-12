---
schema_version: 1
id: v2.3.0-rc.1-omp-19-4-11-compat
workflow_mode: strict
mode_source: user
mode_note: 用户显式选择 strict；PRD v1.2 §8 指定本 PR 执行严格门禁。
status: "done"
branch: fix/v2.3.0-rc1-omp-19-4-11-compat
created_at: '2026-12-12T04:34:27.886516+08:00'
updated_at: "2026-12-12T14:35:21.538012+08:00"
completed_at: "2026-12-12T14:35:21.538012+08:00"
"sync_scope": ["sbtd-workflow-onboard/scripts/sbtd_omp_sources.py", "sbtd-workflow-onboard/scripts/sbtd_upgrade_hosts.py", "tests/test_sbtd_omp_sources.py", "tests/test_sbtd_upgrade_hosts.py"]
"blocked_reason": null
---
# PR-1.3：OMP 19.4.11+ 扩展开关叠加兼容

## 要求与边界

依据冻结 PRD `/Users/lusonglin/Downloads/prd_640_skills_v2.3.0.md` v1.2，SHA-256 `06674092657052c04e5109d0a5fee2e5c41a47ed6b18d9467cdb439d26ea18c1`，§4 T1.5b 与 §8。PRD 已复审并拍板，不重复调用 `grill-with-docs`；如发现未覆盖的领域边界歧义，停止实施并报告。

解析用户及项目配置层的扩展开关；缺键继承、非空禁用列表叠加、空禁用列表重置、显式开启列表局部重开。保留对动态及非法配置的拒绝。真实宿主配置不写入。验收钉与双宿主隔离真实 Smoke 留待 `rc.3 T3.0`；不涉及 `/home`、`agy`、全局规则和外部 Skills。本任务不合并 PR、不打 tag、不发 Release。

## Book Gate Plan

| Gate | 触发条件 | 阶段 | 状态 |
|---|---|---|---|
| DDD Boundary Review | A1 决定改变生效解析与拒绝边界，用户明确要求独立二阶段复核 | 设计前 | `confirmed`：OMP 19.4.11 隔离原生探针和项目双文件补证确认叠加边界；用户批准 A1 职责分离。证据：`pr13-validation.txt`、`pr13-user-layer-probe.txt` |
| Legacy Change Safety | 修复既有探针判断 | 改前 | `characterized`：`pr13-baseline.txt` 记录改前 403 项，370 通过、33 跳过、0 失败；改后九文件回归和 18 项定点及调用方验证通过 |
| Refactoring Pass | 修改既有生产脚本 | 改前 | `proceed`：不需要先重构；保留接口及 provider 决策。Phase A 独立复核发现并确认关闭无效下层值被丢弃的问题，定点复跑通过 |
| DDIA Data Design | 用户要求，并核对已封存输入与跨进程行为 | 设计前 | `confirmed`：原生设置归 OMP 所有，SBTD 只读，legacy-only 不迁移；Phase A 边界复核确认输入封存、漂移检查、回执、恢复和持久化契约不变 |
| Release Readiness | 影响升级、部署及清理预检路径 | 验证后 | `ready`（本地关卡，可提交推送）：macOS 1,144 项，1,100 通过、44 跳过、0 失败；Ruff、空白检查和边界复核通过。合入与发布条件见下 |

### DDD Boundary Review

- 结论：`confirmed`（PASS）。用户采纳补证支持的原生合成规则，保留 A1 职责分离，无未决领域冲突。
- 统一语言：「配置层」是用户或项目的原生设置视图；「有效禁用」是合成后的禁用列表扣除开启项；「拒绝预检」表示不能证明安全，不表示任何扩展已经禁用。
- 限界上下文：生效宿主解析（核心）解释原生 camelCase，只从原生输入导出有效禁用；Fail-Closed 安全预检（支撑）保留静态安全限制，依据敏感键是否出现拒绝，绝不使用拒绝结果推断宿主生效状态。严格文件解析是通用支撑。
- 不变量：先合成项目 JSON 与 YAML，再叠加用户层；缺键继承、非空列表合并、空列表重置。分别合成禁用与开启列表，最后相减。参与解析的每层 camelCase 开关必须是列表，且每项均为非空白字符串，合法字符串不改写；上层空列表不能掩盖下层畸形值。非原生开关不提供有效禁用事实，静态预检独立拒绝不支持的扩展开关。
- 用户层：主 YAML 存在时忽略 legacy JSON；仅有 legacy JSON 时只读消费，不触发迁移。
- 二阶段复核的新增冲突：两个项目文件分别声明非空 `disabledExtensions`（JSON 禁用 `a`、YAML 禁用 `b`）时，实机只显示 `c`。用户禁用 `a,b`，项目 JSON 开启 `a`、YAML 开启 `b` 时，实机显示 `a,b,c`。两个非空列表合并；Phase 1 的场景 10 只证明低优先级空列表不会先重置用户层。若把第二例的 YAML 当成覆盖，`a` 会被误判为停用，可能让实际启用的 MCP 跳过升级探针。原生 `config/settings.ts` 的项目内 `arrays: "combine"` 与跨层 `arrays: "layer"`，以及 `extensibility/settings.ts` 的两个 `merge: "append"`，与探针一致。
- 未完整调用 `grill-with-docs`：用户已明确 A1 与补证后的叠加规则；未找到版本化术语表，不新增通用术语文档。

## 实机核验与停点

隔离 `omp/19.4.11` 的 10 个 `skill list --json` 场景确认，原生 `.omp` 的 camelCase 开关支持继承、叠加、重置与局部重开。该版本不识别 snake_case 文件键，也不使用用户级或项目级 `.claude/settings.json` 中的扩展开关。原生项目 `settings.json` 的 `[]` 后接项目 `config.yml` 非空列表时，OMP 先合并项目文件，再叠加全局设置；全局禁用项仍生效。

Phase 1 在确认原生行为后暂停，未修改生产脚本和测试。用户现已拍板 A1：静态预检拒绝可疑扩展开关，生效宿主解析不把它们计作有效禁用。私有证据：`$HOME/TEMP/v2.3.0-rc1-pr13/pr13-validation.txt`、同 stem `.md`，以及 `pr13-user-layer-probe.txt`。补充探针在一次性隔离 HOME 运行 `skill list --json`；legacy-only 场景的自动迁移只发生在夹具内。

### Legacy Change Safety Review

- `characterized`（PASS）：改前代码按最后一份设置替换禁用集合，未计算原生开启集合。既有静态预检拒绝项目禁用开关、legacy agent 设置、动态覆盖和插件注册。本轮改为只读消费选中的 legacy JSON，保留其他动态拒绝和 provider 开关行为。
- 本机隔离 `python3 -B -m unittest -v` 执行请求指定的八个测试文件。403 项，370 通过、33 平台或环境条件跳过、0 失败；耗时 483.454 秒，退出码 0。私有原生证据：`pr13-baseline.txt`，同 stem 中文汇总。现有 source discovery 和 selected-host probe 是安全网，不需要先增加生产测试接缝。

### Refactoring Review

- `proceed`（仅结构，正常模式）：不先做行为保持重构。`sbtd_omp_sources.py` 的只读 settings 解析与动态守卫保持独立；`sbtd_upgrade_hosts.py` 的设置层和注册观测沿用现有调用接口。扩展开关合成只在原生输入边界共享，既有 provider/MCP 开关和注册观测不重写。
- 安全网：基线已通过；变更后复用注册观测/探针拒绝和部署 discover 入口，覆盖 JSON/YAML 合成、用户层 reopen、非原生和畸形值。

### DDIA Data Design Review

- `confirmed`（数据边界）：OMP 拥有原生设置，`omp/19.4.11` 的隔离行为是语义证据；SBTD 在当前进程从已选路径读取，静态发现继续保留输入封存和漂移检查。恢复、回执、事务、缓存、跨进程协议、持久化 schema 均不改；不会执行宿主的 legacy JSON 迁移。
- 故障策略：不确定的配置不提供有效禁用证据；畸形值按约定拒绝。验证应覆盖设置来源、已封存输入、同一配置下的确定性及隔离探针不启动真实 MCP。

## Phase A 本地验证

- 生效解析先合成项目原生文件，再叠加用户层；在两个列表合成完毕后相减。静态预检单独拒绝所选来源中的不受支持的扩展开关；有效禁用不来自 snake_case、Claude 或 Cursor。未改既有 provider 决策、封存字段或恢复行为。
- `unittest` 最终九文件范围：456 项，423 通过、33 跳过、0 失败，571.627 秒，退出码 0。改后定点及两个直接调用方合计 18 项通过。修改的四份 Python 文件通过 `ruff check --no-cache`、UTF-8/LF 检查；`git diff --check origin/main` 通过。
- 独立复核发现非空上层列表可以静默丢弃非列表下层；现拒绝该输入，保留显式空列表重置。独立复核确认问题关闭，未发现其他范围内问题。
- 本地证据：`$HOME/TEMP/v2.3.0-rc1-pr13/pr13-a1-targeted-r2.txt` 及同 stem 中文汇总。改前、红测、首轮定向、复跑和 Phase 1 原件分别保留；本地工作树证据不能替代同 SHA 的 CI。

## Phase B 本地验证

- 首次并行的分片 1–3 有 6 项 Bash 安装器子进程超时，分片 4 通过；保留 `pr13-impl-validation-attempt-1.{txt,md}` 及首轮分片。未改测试超时或实现。
- 六项定点串行复跑 6/6 通过。第二轮串行分片 1–3 全绿，复用未变动的分片 4。聚合确认 1,144 个不同用例：1,100 通过、44 跳过、0 失败；四个 Python 输入的 SHA-256 与首轮封存一致。
- 最终私有证据：`$HOME/TEMP/v2.3.0-rc1-pr13/pr13-impl-validation.txt` 及同 stem 中文汇总。它们记录 `--verify-reports` 原文、Ruff 和 `git diff --check origin/main` 的通过结果；不作为推送后 HEAD 的 CI 证据。

### Release Readiness Review

- 状态：`ready`（本地关卡，可提交推送；不代表可合入或发布）。影响 OMP 升级、部署及清理预检的配置来源发现和注册观测。
- 故障与保护：原生有效开关解析与 Fail-Closed 预检分开。未知或畸形输入按约定拒绝，不当作已禁用；原生读取不迁移 legacy 文件、不写宿主设置。
- 容量与可观测性：只读取受选配置，没有新增队列、重试或容量限制。使用既有预检错误和验证记录诊断；没有新增告警或运行手册要求。
- 上线与回退：本轮仅提交实现，不部署；回退实现提交不需要数据迁移或清理。全平台 CI 和 Reviewy 仍未执行，保持为合入前必需验证。真实双宿主兼容性留待 `rc.3 T3.0` 验收。
- PR #241 Reviewy P2 复核：`ready`（仅本地提交／推送关卡）。12 个定向模块共 551 项，516 通过、35 跳过、0 失败（415.555 秒）；Ruff 通过。原生开关先校验各层，畸形值按 `invalid-config` 拒绝；合法列表重置语义不变。清除索引标记外文本，不改 TaskStore 契约。没有新重试或状态迁移；回退修复提交无需数据恢复。
- 本轮私有证据：`$HOME/TEMP/v2.3.0-rc1-pr13/pr13-review-fix.txt` 及同 stem 中文汇总。未重跑全量四分片；同一实现 SHA 的全平台 CI 与 Reviewy `CLEAN` 仍待验证，不视为可合入或可发布。

## 合入门禁

PR-1.3 仅提交 A1 兼容修复及回归测试，实现提交后的任务保持 `checking`。同一实现 HEAD SHA 必须取得 GitHub Actions 全平台 CI 全绿及 Reviewy 独立审查 `CLEAN`。`capability-matrix.json` 升钉和双宿主真实 Smoke 均留待 `rc.3 T3.0`，本地 macOS 结果不能替代这些验证。

B 方案：同一实现 SHA 的两项门禁通过后，仅对本文件调用 `TaskStore.transition(..., "done")`。`evidence` 是只含 `clean_sha`（实现提交完整 SHA，即收尾提交的父 SHA）和 `ci_run` 的 JSON。只提交本文件的 `status`、`updated_at`、`completed_at` 三个字段与一条 `checking -> done` 事件，不改正文、文件模式或索引。运行 `TaskSync.check_finish_commit()` 检查限定 diff；随后由 Reviewy 复核收尾 diff，并等待新 HEAD 的 GitHub Actions 全平台 CI 全绿。本任务不执行合并。

## 状态事件

| at | from | to | reason | evidence |
|---|---|---|---|---|
| 2026-12-12T04:37:47.051316+08:00 | planned | in-progress | OMP：开始 改前验证（隔离宿主语义探针；代码基线待解阻） | {"changed_files": [], "evidence_files": [], "sync_files": {}, "validation": ""} |
| 2026-12-12T04:38:03.253440+08:00 | in-progress | in-progress | OMP：完成 改前验证（隔离宿主语义探针；代码基线待解阻） | {"changed_files": ["ai/tasks/index.md"], "evidence_files": [], "sync_files": {"ai/tasks/index.md": {"mtime_ns": 1797021267930512007, "sha256": "3896ba9c8d66e187a563bbeab816813b73c9818ee9d3d8c45042eab377764547", "size": 8050}}, "validation": "隔离 omp/19.4.11 探针执行 10 个场景，CLI 零失败；证实设置来源与重置层级冲突。无代码和测试修改，改前 unittest 未执行。"} |
| 2026-12-12T04:38:19.545668+08:00 | in-progress | blocked | OMP：宿主实测与 PRD 的兼容边界冲突，待确认原生语义策略。 | 本机 omp/19.4.11 隔离实测：snake_case 及 Claude settings 开关不生效，项目文件先合并再与全局层叠加。证据 $HOME/TEMP/v2.3.0-rc1-pr13/pr13-validation.txt 和同 stem 中文汇总。 |
| 2026-12-12T10:51:20.375317+08:00 | blocked | in-progress | OMP：用户明确拍板 A1（fail-closed），解阻 Phase A（strict） | Phase 1 的 10 项 omp/19.4.11 隔离原生探针；用户授权 TaskStore 标准同目录原子写入，其他隔离与发布边界保持。 |
| 2026-12-12T11:03:34.481001+08:00 | in-progress | blocked | OMP：改前门禁发现项目双文件原生合成与 YAML 覆盖要求冲突，可能漏检实际启用的 MCP，待裁定。 | pr13-user-layer-probe.txt：两个项目文件的非空 enabledExtensions 与 disabledExtensions 均合并；pr13-baseline.txt：403 项，33 跳过，0 失败，退出码 0。生产与测试代码未改。 |
| 2026-12-12T11:05:06.563407+08:00 | blocked | in-progress | OMP：用户确认按 omp/19.4.11 原生项目内合成规则继续 A1（fail-closed） | 项目内和跨层均先合成两个原生列表：非空合并，显式空列表重置，缺键继承；最终禁用减开启。用户 YAML 忽略 legacy JSON，legacy-only 只读消费。非原生来源不计为生效禁用。 |
| 2026-12-12T11:14:02.855036+08:00 | in-progress | in-progress | OMP：开始 Phase A 本地验证及独立审查 | {"changed_files": [], "evidence_files": [], "sync_files": {"ai/tasks/index.md": {"mtime_ns": 1797021267930512007, "sha256": "3896ba9c8d66e187a563bbeab816813b73c9818ee9d3d8c45042eab377764547", "size": 8050}}, "validation": "定点 red 复现错误禁用集合，改后 16 项定点回归通过。已启动九文件定向套件和独立只读审查。"} |
| 2026-12-12T11:32:06.916422+08:00 | in-progress | in-progress | OMP：完成 Phase A 本地验证及独立审查 | {"changed_files": ["sbtd-workflow-onboard/scripts/sbtd_omp_sources.py", "sbtd-workflow-onboard/scripts/sbtd_upgrade_hosts.py", "tests/test_sbtd_omp_sources.py", "tests/test_sbtd_upgrade_hosts.py"], "evidence_files": [], "sync_files": {"ai/tasks/index.md": {"mtime_ns": 1797021267930512007, "sha256": "3896ba9c8d66e187a563bbeab816813b73c9818ee9d3d8c45042eab377764547", "size": 8050}, "sbtd-workflow-onboard/scripts/sbtd_omp_sources.py": {"mtime_ns": 1797045659416151045, "sha256": "eda49257e158f3503e4c19e92cbb0265397278a4fa1705f8425075bf91a46035", "size": 26146}, "sbtd-workflow-onboard/scripts/sbtd_upgrade_hosts.py": {"mtime_ns": 1797045040223862097, "sha256": "1dd10cd4f5ca68f468fd42b96b5196d2d87517ab7778019275db30efc017ba4f", "size": 116019}, "tests/test_sbtd_omp_sources.py": {"mtime_ns": 1797044977127976295, "sha256": "c5b3e5925dd6c7a252510a0655db8a4f73b8f5217b69e4fa8d5b45d7b909938c", "size": 11643}, "tests/test_sbtd_upgrade_hosts.py": {"mtime_ns": 1797045667298001289, "sha256": "5d92c7352155749167269d8619534a13d29d0d795d5db3b522eeaceb1222401e", "size": 76234}}, "validation": "九文件 456 项，423 通过、33 跳过、0 失败。独立复核发现并关闭畸形列表追加问题；18 项定点及调用方复跑通过，四份 Python Ruff 和 git diff --check origin/main 通过。证据 pr13-a1-targeted-r2.txt 与同名中文汇总，未经发布。"} |
| 2026-12-12T11:32:53.655415+08:00 | in-progress | checking | OMP：Phase A 完成，进入 Phase B 审查前状态 | 九文件定向、Ruff、空白检查及本地独立复核通过；四分片、同 SHA 全平台 CI、Reviewy 和 Release Readiness 仍待 Phase B。未提交、推送或开 PR。 |
| 2026-12-12T11:36:53.937569+08:00 | checking | checking | OMP：开始 Phase B 全量四分片与发布门禁复核 | {"changed_files": [], "evidence_files": [], "sync_files": {"ai/tasks/index.md": {"mtime_ns": 1797021267930512007, "sha256": "3896ba9c8d66e187a563bbeab816813b73c9818ee9d3d8c45042eab377764547", "size": 8050}, "sbtd-workflow-onboard/scripts/sbtd_omp_sources.py": {"mtime_ns": 1797045659416151045, "sha256": "eda49257e158f3503e4c19e92cbb0265397278a4fa1705f8425075bf91a46035", "size": 26146}, "sbtd-workflow-onboard/scripts/sbtd_upgrade_hosts.py": {"mtime_ns": 1797045040223862097, "sha256": "1dd10cd4f5ca68f468fd42b96b5196d2d87517ab7778019275db30efc017ba4f", "size": 116019}, "tests/test_sbtd_omp_sources.py": {"mtime_ns": 1797044977127976295, "sha256": "c5b3e5925dd6c7a252510a0655db8a4f73b8f5217b69e4fa8d5b45d7b909938c", "size": 11643}, "tests/test_sbtd_upgrade_hosts.py": {"mtime_ns": 1797045667298001289, "sha256": "5d92c7352155749167269d8619534a13d29d0d795d5db3b522eeaceb1222401e", "size": 76234}}, "validation": ""} |
| 2026-12-12T12:57:15.111837+08:00 | checking | checking | OMP：完成 Phase B 全量四分片与发布门禁复核 | {"changed_files": ["ai/tasks/v2.3.0-rc.1-omp-19-4-11-compat/task.md", "ai/tasks/index.md"], "evidence_files": [], "sync_files": {"ai/tasks/index.md": {"mtime_ns": 1797051224547585779, "sha256": "69db5f104a934a60c79a1c95b2d577740eb3c99c91f71466574bdacf18b96f1d", "size": 8193}, "sbtd-workflow-onboard/scripts/sbtd_omp_sources.py": {"mtime_ns": 1797045659416151045, "sha256": "eda49257e158f3503e4c19e92cbb0265397278a4fa1705f8425075bf91a46035", "size": 26146}, "sbtd-workflow-onboard/scripts/sbtd_upgrade_hosts.py": {"mtime_ns": 1797045040223862097, "sha256": "1dd10cd4f5ca68f468fd42b96b5196d2d87517ab7778019275db30efc017ba4f", "size": 116019}, "tests/test_sbtd_omp_sources.py": {"mtime_ns": 1797044977127976295, "sha256": "c5b3e5925dd6c7a252510a0655db8a4f73b8f5217b69e4fa8d5b45d7b909938c", "size": 11643}, "tests/test_sbtd_upgrade_hosts.py": {"mtime_ns": 1797045667298001289, "sha256": "5d92c7352155749167269d8619534a13d29d0d795d5db3b522eeaceb1222401e", "size": 76234}}, "validation": "首轮保留六项安装器超时；定点串行 6/6。第二轮串行分片 1–3 与未变动的分片 4 合计 1,144 项，1,100 通过、44 跳过、0 失败。原生聚合、Ruff 和空白检查通过；Release Readiness 本地 ready，最终私有证据 pr13-impl-validation.txt 与同 stem 中文汇总。保持 checking；合入须同一实现 SHA 的全平台 CI 全绿及 Reviewy CLEAN。升钉及双宿主真实 Smoke 留待 rc.3 T3.0。"} |
| 2026-12-12T13:18:55.190213+08:00 | checking | checking | OMP：开始 PR #241 Reviewy P2 修复与定向验证 | {"changed_files": [], "evidence_files": [], "sync_files": {"ai/tasks/index.md": {"mtime_ns": 1797051224547585779, "sha256": "69db5f104a934a60c79a1c95b2d577740eb3c99c91f71466574bdacf18b96f1d", "size": 8193}, "sbtd-workflow-onboard/scripts/sbtd_omp_sources.py": {"mtime_ns": 1797045659416151045, "sha256": "eda49257e158f3503e4c19e92cbb0265397278a4fa1705f8425075bf91a46035", "size": 26146}, "sbtd-workflow-onboard/scripts/sbtd_upgrade_hosts.py": {"mtime_ns": 1797045040223862097, "sha256": "1dd10cd4f5ca68f468fd42b96b5196d2d87517ab7778019275db30efc017ba4f", "size": 116019}, "tests/test_sbtd_omp_sources.py": {"mtime_ns": 1797044977127976295, "sha256": "c5b3e5925dd6c7a252510a0655db8a4f73b8f5217b69e4fa8d5b45d7b909938c", "size": 11643}, "tests/test_sbtd_upgrade_hosts.py": {"mtime_ns": 1797045667298001289, "sha256": "5d92c7352155749167269d8619534a13d29d0d795d5db3b522eeaceb1222401e", "size": 76234}}, "validation": "给定选中的原生设置层含空或纯空白扩展名，或项目 JSON 含畸形扩展开关且 YAML 显式设为空列表；当分析设置时，须报告 invalid-config。两层均合法时，保留继承、叠加、重置和未经改写的字符串。B 方案以同一 SHA 的 CI 与 CLEAN 通过为前提，本轮不转换任务状态。"} |
| 2026-12-12T13:27:26.873074+08:00 | checking | checking | OMP：完成 PR #241 Reviewy P2 修复与定向验证 | {"changed_files": ["sbtd-workflow-onboard/scripts/sbtd_omp_sources.py", "tests/test_sbtd_omp_sources.py", "tests/test_sbtd_upgrade_hosts.py", "ai/tasks/index.md", "ai/tasks/v2.3.0-rc.1-omp-19-4-11-compat/task.md"], "evidence_files": [], "sync_files": {"ai/tasks/index.md": {"mtime_ns": 1797052750656372348, "sha256": "3896ba9c8d66e187a563bbeab816813b73c9818ee9d3d8c45042eab377764547", "size": 8050}, "sbtd-workflow-onboard/scripts/sbtd_omp_sources.py": {"mtime_ns": 1797052750645082761, "sha256": "15e8b70729b6601b545a5989eb0d455e2830e2d179f60d129dd7969a7b88d3bd", "size": 26244}, "sbtd-workflow-onboard/scripts/sbtd_upgrade_hosts.py": {"mtime_ns": 1797045040223862097, "sha256": "1dd10cd4f5ca68f468fd42b96b5196d2d87517ab7778019275db30efc017ba4f", "size": 116019}, "tests/test_sbtd_omp_sources.py": {"mtime_ns": 1797052750647633980, "sha256": "9c795ee353c5bc79fdf12c54cc2314ab7cc23a2381237a9e8e39e6b843df5ed0", "size": 11674}, "tests/test_sbtd_upgrade_hosts.py": {"mtime_ns": 1797052750648343858, "sha256": "87d2b5e0ec820df5a3517385c9842e2082e5d460394ea4e94a35d9e1634938b1", "size": 76604}}, "validation": "551 项，516 通过、35 跳过、0 失败；Ruff 通过。P2-1 覆盖两键的空白项、上层空列表遮蔽畸形下层及合法字符串原样保留；P2-2 索引末尾为受管标记加 LF。原生报告及中文汇总为 pr13-review-fix 同 stem，证据仅本地。保留 checking；B 方案需同 SHA 的 CI 和 Reviewy CLEAN，当前不转换。"} |
| 2026-12-12T14:35:21.538012+08:00 | checking | done | OMP：PR #241 Reviewy CLEAN 且 CI Run 48936495234 15/15 通过，执行 B 方案单文件收尾 | {"clean_sha": "23bf03643094408ef4b00cdad7cd391047a4fb46", "ci_run": "48936495234"} |
