---
schema_version: 1
id: v2.3.0-rc.3-pin-upgrade
workflow_mode: strict
mode_source: user
mode_note: 用户明确指定 strict；阶段二 B 延续原任务模式。
status: "done"
branch: feat/v2.3.0-rc3-pin-upgrade
created_at: '2026-12-14T23:25:48Z'
updated_at: "2026-12-15T12:03:19.094237+08:00"
completed_at: "2026-12-15T12:03:19.094237+08:00"
sync_scope:
- ai/tasks/v2.3.0-rc.3-pin-upgrade
"blocked_reason": null
---
# T3.0 / PR-3.1：双宿主验收升钉（阶段二 B）

## 范围、依据与恢复

- 基线：主工作树从干净 `main` 的 `b88ed3831ed199ff9fe1cf0cd495f92eb5e39e26` 切至 `feat/v2.3.0-rc3-pin-upgrade`。阶段一仅写本任务及 `ai/tasks/index.md`；不改代码、契约、测试或其他文档，不升钉、不提交、不 push、不建 PR、不升级或重装工具。
- 依据：PRD v1.4（`prd_640_skills_v2.3.0.md`，SHA-256 `0aae8b8018461dd7731ebcc67020dc4e37eadddb5b92a3349e1fb2c560cae287`）§6.1／AC-10；2026-12-15 用户二次确认 `codex@0.177.4` + `omp@19.6.1` 并明确 strict。目标、门禁和步骤已冻结，没有待澄清的领域规则，因此未完整调用 `grill-with-docs`，不触发 post-grill DDD。
- 用户已完成官方隔离登录，任务恢复为 `in-progress`。阶段二 A 的编码范围仅为本任务卡、`omp_adapter.py` 和 `tests/test_omp_adapter.py`。真实 smoke 与夹具消费回归分别取证；任一宿主缺少真实通过证据均不晋升。

## 阶段一：已核查的证据

- 固定路径 omp 二进制 `--version` → `omp/19.6.1`；固定路径 Bun 二进制 `--version` → `1.4.4`，均 exit 0。Codex 版本是 PRD 和用户确认值，未在 OMP 阶段一实测。
- `0700` 根：`$HOME/TEMP/v2.3.0-rc3-t30-omp/`；独立 HOME、agent、sessions、probe-project、runtime home、XDG、缓存与临时目录。`probe.txt` 精确为 `sbtd-v2.3.0-rc3-t30-isolated-smoke`。白名单环境清除外层宿主／Orca 和认证注入；未读取或修改真实 `~/.omp`、未复制任何认证存储。只读核对隔离库（含 WAL）得凭据、密封行和命名秘密均为 0；无会话。隔离模型列表诊断有 SIGSEGV，原因未定，见报告，不作认证证据。
- 本地脱敏证据位于上述根的 `evidence/omp-phase1-isolation.txt` 与同 stem `.md`；建档验证证据位于 `evidence/task-contract-validation.txt` 与同 stem `.md`。只保留本地路径指示，不将报告纳入 Git。验证基线是本地检查，不是 PR head 或 CI。
- Upstream：[v19.6.0](https://github.com/can1357/oh-my-pi/releases/tag/v19.6.0)、[v19.6.1](https://github.com/can1357/oh-my-pi/releases/tag/v19.6.1)、[#22619](https://github.com/can1357/oh-my-pi/pull/22619)、[#22555](https://github.com/can1357/oh-my-pi/pull/22555)；分别核对两个 tag 的 `commands/session.ts`、`session/lease-client.ts`、`session/session-manager.ts` 与 `session/runtime-identity.ts`，及 19.6.1 的 `tools/bash.ts`、`tools/shell-viz.ts`、`commands/login.ts`、目录与认证解析源码。官方帮助、仓内 `sbtd-runtime/docs/host-adapters.md`、历史记录示例和测试夹具分开使用；没有读现行主会话或将 fixture 当实测。

### OMP 适配结论

- **租约线协议无需改代码。** 两 tag 均返回 `{held: string[], unknown: string[]}`。19.6.0 改的是共享 daemon 的生命周期与失联释放，19.6.1 保留该结构。真实 19.6.1 的 `session --help` / `session lease --help` 都 exit 0；无 ID 的 `session lease --json` exit 1（`Missing session id`），带合成 UUID 的 `session lease --json -- 00000000-0000-4000-8000-000000000001` exit 0 并返回 `{"held":[],"unknown":[]}`。适配器已传目标 ID，且对 held/unknown、非 JSON、畸形类型、非零和超时都 fail closed；现有 `SessionLeaseTests` 覆盖这些路径。空列表不证明有 daemon 且可见活跃 writer。后续用同一固定二进制、agent/daemon/profile 环境、实际会话 ID 验证持有→释放，并核对自定义 `--session-dir` 与 lease 命名空间；不绕过 lease。
- **JSONL 解析暂不需因 bash 脱参改代码。** 两 tag 仍由 session 头记录会话 id，消息记录带 id/timestamp/runtime.version；assistant `toolCall` 携 id/name，`toolResult` 携 toolCallId/toolName/isError。19.6.0 移除持久化 bash 结果 shell trace 的进程 argv 等值（19.6.1 保留），不是移除 assistant toolCall 或 result envelope。解析器不读结果正文/details/argv；只在 assistant `read` 的 arguments.path 判定 `skill://`，status、关联和时长靠 envelope。`session_init` / `model_preset` 等非 message 元数据按既有规则跳过，不伪造执行。`ParseSessionTests` 与 18.19.0 形状夹具已有参数不入库、额外键和状态保护；不因删 argv 单独增一份推测夹具。若真实 19.6.1 出现影响关联、状态或版本的差异，再加最小脱敏回归并改代码。真实隔离 JSONL 尚未生成。
- **PRD 的 OMP 显式 `--host-version` 缺口需要代码与单测。** `omp_adapter.py` 的入口无此参数，只从记录的 `runtime.version` 取值；Codex 已有参数。终局候选需让 OMP 接收固定二进制版本原文 `omp/19.6.1`，规范为 `19.6.1`，核对实际执行记录版本一致；不能用目标版本覆盖矛盾或缺失的来源来冒充 PASS。保留不传参数的历史导入行为及 source_event_id、parser_version、去重语义。为 OMP CLI→回执→重放→能力消费者增加一条真实消费接口回归，含 banner/裸版本、重复导入与不一致拒绝的负例；以带真实凭据的安全 read smoke 独立验证，不用夹具或跳过租约取代。版本证据接口落地前，仅能用仓内现有解析器做实测准备或旧行为特征化，不能称为 PRD 完整消费链已通过。

## PR-3.1 对齐清单（阶段二 A 制定，阶段二 B 已获授权）

发布身份按候选方案同步为 `v2.3.0-rc.3`。顶层 release 元数据与独立的数据／API／指标／面板版本分开；导出 operation 的历史交付标记保持 `v2.1.0`。保留数据库、事件信封、指标语义和历史证据。以下清单以双宿主完整链路 PASS 为晋升前提；候选矩阵先只在隔离根复制并改写。

| 文件（除根文件外均在 `sbtd-runtime/`） | 计划 |
| --- | --- |
| `contracts/capability-matrix.json` | `release=v2.3.0-rc.3`。`acceptance_pins` 和 `completion_gate.hosts` 同序为 Codex 0.177.4、OMP 19.6.1。更新 `statement`、`pass_condition`、`both_unsupported=rc3-fail-return-to-user` 与 `smoke_note`；保持 `minimum_passing_hosts=2`、`evidence=real-smoke`、`parser_fixture_counts=false`、`event=skill-or-tool-call`、`release_when_both_unsupported=false`。任一宿主未 PASS 即挡。原 `smoke` 两对象按宿主原样放到既有 `smoke_history` 数组头；不删、不重写旧历史。实测后填写本轮 smoke 与汇总，区分基础只读覆盖与审批/MCP/失败/中断。 |
| `contracts/openapi.yaml` | 只对齐 `info.x-sbtd-release` 及摘要的当前契约发行标识。`info.version=1.0.0`、事件与 QueryScope 1.0、CSV 1.1、导出 POST/GET/DELETE/file 的 `x-sbtd-release=v2.1.0`、`x-sbtd-rc1-blocking=false` 均不随升钉改；refresh 仍不增加标记。`OpenApiDraftTests` 拆分当前发行与导出历史断言。 |
| `contracts/metrics-catalog.json` | 只对齐根 `release`；保留 `metrics_version=1.0.0`、指标版本/语义和支持枚举。`stats_query.serve_catalog()` 对外透出 release；覆盖实际 catalog 读路径及 `test_stats_query.py`，不把单个宿主 unsupported 变成指标 unsupported。 |
| `contracts/panel-manifest.json` | 对齐顶层 `release`；文件级版本按既有规则升至 `manifest_version=1.1.1`，schema 1.0、面板排序、字段与依赖不变。`tests/test_panel_manifest.py::ManifestVersionTests` 同改 release、预期文件级版本、canonical SHA-256；不得只绕过哈希检查。 |
| `contracts/data-dictionary.md` | 更新当前 pin / 完成门示例与版本原文规范化边界；说明 pinned 不等于通过、历史保留、事件 schema 不变。 |
| `docs/host-adapters.md` | 更新当前版本、`--host-version` 用法、实际 lease/daemon 边界、当前真实 smoke 小节和命令；旧 0.171.0/19.1.0 小节改为历史，证据原文不动。 |
| `docs/install-and-use.md` | 更新当前门禁段落、新旧证据及未覆盖矩阵；不改安装、真实 HOME 或导出行为。 |
| `golden/dataset.json` | 只换目标宿主版本字段：五条 Codex（`evt_loaded`、`evt_inv1_start`、`evt_inv1_host`、`evt_inv1_finish`、`evt_inv1_conflict`）与三条 OMP（`evt_inv2_start`、`evt_inv2_finish`、`evt_gap`）。保留 0.164.0 非门禁样本、事件 ID、来源键、冲突组、时间窗、去重及指标期望。旧 pin 负例由消费测试覆盖。 |
| `spec/r1.0-contract-scenarios.md` | 更新三条当前宿主门禁/capability 场景，覆盖新 pin、旧 pin/未知/预发布、双 PASS、单宿主失败不得放行及 fixture 不计；导出场景单独对齐已发行的 `v2.1.0` 标记，不把历史改成 rc.3。 |
| `spec/r1.2b-host-adapter-scenarios.md` | Codex 当前 banner、裸版本、重放与去重改用 0.177.4；旧 raw-version 冲突场景继续用旧样本。增加 OMP 显式版本校验及来源不一致不得写库的场景；租约继续失败即拒绝。 |
| `spec/r1.4-acceptance-scenarios.md` | 把「诚实缺口」扩展到两个当前宿主并链接真实 smoke/负例；当前完成门为 rc.3。导出段落的旧 rc.2 标签与已发布 operation 的 `v2.1.0` 实值对齐；不改导出职责、schema 或阻塞布尔值。`tests/test_r1_acceptance.py` 现有 operation 断言保持，若仅改说明，不重钉行为。已发布的 `docs/r1.4-acceptance-report.md` 为历史报告，不重写。 |
| `tests/test_codex_adapter.py` | `test_official_banner_cli_replay_matches_capability` 改新版本；负例加入旧精确版本和目标版本 alpha/beta/RC，保留历史 raw-version 冲突与原样事件。Codex 子代理新 JSONL 类型只按真机样本决定是否需要修正。 |
| `tests/test_omp_adapter.py` | 保持历史夹具与 lease 负例；补显式版本入口、重放/去重与不一致输入失败测试。仅在 19.6.1 真实形状揭示未覆盖行为时新增对应 JSONL／lease 回归。 |
| `tests/test_golden_contracts.py` | 更新 `CapabilityMatrixTests` 门禁、两个新 pin、两个原 pin、unknown 和预发布负例；`GoldenContractTests` 用真实 `evaluate` 验新 pin 和独立指标支持；`OpenApiDraftTests` 区分根 release、导出历史标记、refresh 无标记。增加四份顶层发行元数据一致性断言，保留非版本行为断言。 |
| 根 `ENTRYPOINT.md` | §0 与 §9 实际仍为 Codex `v0.177.1`、OMP `v19.4.11`，不是目标版本。经后续明确版本基线写回授权后按工具行更新两处至 `v0.177.4`、`v19.6.1`；不把验收针与普通监控写回混同。已确认没有 Caveman 监控行。 |

全仓跟踪文件搜索 `0.171.0`、`19.4.11`、`both_unsupported` 并交叉查旧 OMP `19.1.0`。当前依赖为上表所列契约、spec、夹具和断言；已发布 `CHANGELOG.md` / `CHANGELOG.zh.md` 条目、`archive/UPDATED-2026-12-11-1.md`、既有任务记录、`sbtd-workflow-onboard/templates/skills/home/references/home-repo-spec.md` 的 `19.4.11` 实测及 Onboard `19.4.11+` 兼容边界属历史／独立语义，保留。当前有效旧值只在成功晋升时替换；新负例和历史证据有意保留旧版本。未来晋升时再评估双语 Unreleased 条目、README 双语与版本化 automation prompt；阶段一这些入口均不变，不同步 live automation。

## Book Gate Plan

| 门禁 | 触发、顺序与通过条件 | 当前 |
| --- | --- | --- |
| DDD Boundary Review | 完整 grill 后必跑；本轮无完整 grill、无领域歧义。 | `not-required` |
| DDIA Data Design | 显式版本只核验 JSONL 事实；矛盾、缺来源或先有事件均不落库。保留去重键、重放与历史导入，不迁移或回写旧数据。 | 阶段二 A 入口 `confirmed`；双宿主 smoke 齐备后在阶段二 B 最终确认完整升钉 DDIA。 |
| Legacy Change Safety | 修改适配器前运行原 OMP 测试，特征化解析、lease fail-closed、审批拒绝与去重。 | `characterized`：32 项通过，exit 0。 |
| Refactoring Pass | 在 Legacy Gate 后检查现有解析与入库边界；维持 `parse_session_records`、`parse_session_file`、`ingest_session`、`main` 的既有调用及 `PARSER_VERSION`、`SOURCE_ID`。 | `proceed`：不做结构重构。 |
| BDD / TDD | 阶段二 A 以本卡场景和 CLI → 回执 → 重放 → 能力消费者及 Python API 为边界；先运行回归取得 red，再做最小生产变更至 green。持久 spec 留待获准后统一对齐。 | 本卡场景可追踪；red → green 已取证。 |
| project-validation / Testing-tool Gate | 阶段二 A 定向验证适配器、黄金契约、工作流和任务结构。后续晋升仍按 PRD 验证 R1、面板、catalog 与全 runtime 范围；本轮没有 Web／Mobile 改动。 | 本地定向验证通过；晋升验证 `planned`。 |
| 独立复核 / Code Readability | 阶段二 A 按 `ponytail-review` 检查单适配器与回归测试；双宿主、公开契约、看板与证据跨面更新仍需独立审查。 | 本轮代码和测试可读性复核无阻断项；跨面独立复核 `planned`。 |
| Release Readiness | 真机 + 消费链、项目验证及适用 testing-tool gates 后独立执行。核对 CI、证据新鲜度、锁/失败边界、同步晋升和整组回滚，达 `ready` 前不交付为可发版。 | `blocked`（缺双宿主真实验收） |

## 阶段二 A：开发前核对与行为场景

- **DDIA Data Design Review — `confirmed`（本适配器入口）**：宿主 JSONL 持有版本事实；事件库只存派生事件，矩阵只分类。显式参数在租约守卫后、开库前核验整个会话；按记录顺序保留版本来源，不补填已经产生的事件。坏输入返回可诊断错误，不留部分导入；修正输入后可重试。`source_event_id`、去重键、重放、历史导入与既有数据均不变，无迁移或回填；用重复导入和前后顺序负例验证。
- **Legacy Change Safety Review — `characterized`**：改动前执行 `PYTHONPATH=sbtd-runtime:. python3 -B -m unittest -v sbtd-runtime/tests/test_omp_adapter.py`。默认临时目录含 symlink，首次 exit 1（3 failures、4 errors，事件库拒绝该路径）。仅将 `TMPDIR` 指向同一目录的物理路径后，32 项全部通过（exit 0）；不改租约、审批、解析或存储守卫。
- **Refactoring Review — `proceed`**：原有解析、入库和消费接口足以测试，不引入新 seam 或结构重构。仅增加可选显式参数，不改默认版本语义、解析器或来源标识。

### Scenario: 核验后的版本可重放并精确分类

Given 会话提供一致的 `runtime.version`
When CLI 传入对应的 `omp/` banner 或裸版本后导入
Then 回执与重放携带规范版本，能力消费者只按矩阵精确匹配
And 同一来源以任一参数形式或不带参数重复导入时只计 duplicate，不产生新的记录或冲突

### Scenario: 显式版本缺少可靠来源时拒绝整次导入

Given 显式版本无效，或会话版本缺失、无效、矛盾，或有事件早于版本来源
When 通过 CLI 或 Python API 导入
Then CLI 返回退出码 2 和 JSON error，不创建事件库
And Python API 拒绝整次导入，不留下部分重放记录

### Scenario: 未指定版本时保留历史导入

Given 历史会话未提供 `runtime.version`
When 不指定 `--host-version` 导入
Then 回执与重放继续使用 `unknown`

## 阶段二 A：TDD 与定向验证

- **Red（生产代码未改）**：`PYTHONPATH=sbtd-runtime:. python3 -B -m unittest -v sbtd-runtime.tests.test_omp_adapter.ExplicitHostVersionTests`，7 项，含子用例报 7 failures、36 errors，exit 1。CLI 拒绝未知参数，只有 argparse stderr 而没有预期 JSON error；Python API 不接受 `host_version`，报 `TypeError`。无参数历史用例已通过。
- **Green（适配器实现后）**：新增 7 项全部通过；真实 Python CLI 进程、临时事件库和实际能力消费者验证已有钉 `19.1.0` 与内存候选钉 `19.6.1`。版本不可信或文件不可读时 CLI 无 `audit.db`；Python API 拒绝时重放为空。无参数历史记录继续保留原样或 `unknown`。
- **定向验证**（`darwin/arm64`，Python `3.13.11`，基于 `b88ed3831ed199ff9fe1cf0cd495f92eb5e39e26` 的本地未提交工作树；非 CI、未发布）。使用物理路径 `TMPDIR` 和原生 runner，未用 RTK 包装测试。
  - `PYTHONPATH=sbtd-runtime:. python3 -B -m unittest -v sbtd-runtime/tests/test_omp_adapter.py sbtd-runtime/tests/test_codex_adapter.py sbtd-runtime/tests/test_golden_contracts.py`：120 项通过，exit 0。
  - `python3 -B -m unittest -v tests.test_workflow_contracts`：46 项通过，exit 0。
  - `TaskStore(Path("."), read_only=True).inspect("v2.3.0-rc.3-pin-upgrade")`、`Draft202012Validator`（含时间格式）、`git diff --check`、矩阵与 `HEAD` 的 Git diff 和内容哈希核对：均 exit 0。`ai/tasks/index.md` 内容与本轮开始时一致。
  - `ruff check --no-cache sbtd-runtime/omp_adapter.py sbtd-runtime/tests/test_omp_adapter.py`：exit 0。补充 `ty check`：exit 1，仅未改动的历史测试将 tuple 传给声明为 list 的 `validate_events`；不改既有测试范围外的类型问题。
- **证据边界**：本轮是夹具 CLI／Python API 回归，不是 `omp@19.6.1` 登录后的真实隔离调用。未访问凭据或真实 OMP 配置，未执行真实双端 smoke、CI 或晋升；Release Readiness 仍 `blocked`。撤回本次入口改动不涉及数据库迁移或历史记录改写。
- **文档范围**：`README.md`、`README.zh.md` 的工作流与安装说明不受影响；版本化 automation prompt 的监控范围和规则不变。双语变更日志及宿主文档／spec 属后续晋升范围，本次按三文件红线不修改。

## 阶段二 A 后的实测顺序与止损条件（已执行，见阶段二 B 证据）

1. 用户官方登录后，仅用本轮私有 home 检查认证可用。用相同绝对路径捕获原始版本，按 `host-adapters.md` 仅运行一次受控 `read probe.txt`；主进程与工具 exit 0。另在需要验证 bash 持久化差异时做一次受控只读 bash 字段形状检查，不用包含秘密的命令；所有原生日志先脱敏。
2. 主进程退出后，同一 daemon/profile 以实际 ID 核验 lease；隔离 `SBTD_RUNTIME_HOME` 经显式确认启用 metadata 观察。用原生适配器 CLI 传 `--host-version`，首次 `accepted > 0`、预期 invocation 可见，二次 `accepted=0`、`duplicate=首轮 accepted`、`conflict=rejected=0`。核对回执、重放版本、双端实现哈希。Codex 侧另行确认 `--ignore-user-config` + `-c approval_policy` 路线和 JSONL 新项；不拿 OMP 代证。
3. 在隔离候选矩阵上用真实能力消费者检查新目标 pinned；旧 0.171.0/19.1.0、OMP 19.4.11、unknown 和预发布 unsupported，指标不被连带降级。证据不足、租约未知、版本矛盾、重放偏差或任一宿主不通过立即停，不写主仓升钉。双宿主通过并获后续授权后才按清单同轮晋升和验证；旧日志、数据库和历史失败一律保留。

## 阶段二 B：双宿主实测与升钉

| 宿主 | 本机隔离真实 smoke | 导入、重放与能力消费 |
| --- | --- | --- |
| `codex@0.177.4` | 2026-12-15T01:42:46.087Z–01:43:01.392Z；`gpt-6.2-sol`，read-only、`approval_policy=never`、ephemeral、ignore-user-config、ignore-rules。一次 `exec`、一个完成的模型回合、一次真实 `cat probe.txt`，进程与工具均 exit 0。 | 脱敏 JSONL 7 行，SHA-256 `a96f5f1438d0f40617f7803ccdc4e86721535e6f7933881bd00a8c31393a6ed0`。原生 CLI 传版本横幅，跳过 4 行、接受 2 条；重导新增 0、重复 2、conflict/rejected=0。重放 `tool:command_execution` 成功配对、版本 `0.177.4`；候选消费者判新钉 pinned，旧钉、unknown 与预发布 unsupported。 |
| `omp@19.6.1` | 2026-12-15T01:53:19.237667Z–01:53:25.290639Z；固定路径 omp 二进制（omp/19.6.1），`openai-codex/gpt-6.2-sol`，仅 read、`always-ask`。真实 `read probe.txt`，进程与工具均 exit 0，独立探针项目零写入。两次零提示 RPC 在同一会话实测租约持有 → fail-closed（exit 2、无库）→ 释放。 | 会话 14 行加 4 行 RPC 元数据，SHA-256 `875b99def7994aaf6e45afb3d4ac267a4d75f63573304c4b0782961e6d774e38`。原生 CLI `--host-version` 读取 18、跳过 14、接受 2 条；横幅及裸版本重导新增 0、重复 2、conflict/rejected=0。版本矛盾 exit 2、不建库。重放 `tool:read` 成功、wall 10 ms、版本 `19.6.1`；候选消费者判新钉 pinned，旧钉、19.4.11、unknown、预发布与未规范化横幅 unsupported，指标支持不降级。 |

- CodeX 本地证据：`$HOME/TEMP/v2.3.0-rc3-t30-codex/evidence/` 下 `t30-codex-stage1.md`、`t30-codex-stage2.md`、`t30-codex-stage2-matrix-metadata.json` 和 `t30-codex-stage2.exec.sanitized.jsonl`。
- OMP 本地证据：`$HOME/TEMP/v2.3.0-rc3-t30-omp/evidence/` 下 `omp-phase2a-smoke.md` 与同 stem 原生记录；原生记录 SHA-256 `9a0ef108bed4414a1707864090c32132d6c0053058ed4677d9ab1e8df4b6dee6`。阶段二 A 适配器实现与实测哈希一致。
- 双端 PASS 只证明基础只读隔离冒烟与版本消费链。不证明审批拒绝、MCP、失败或中断全矩阵。Codex #66223 用公开结构夹具测试；真实 Codex 流未派生子代理。不同 Codex 捕获复用 `item_N` 的既有冲突不在同一捕获幂等的验收范围。
- 四份顶层契约同为 `v2.3.0-rc.3`，面板文件版本 `1.1.1`；导出历史标记 `v2.1.0`、API/指标/事件 schema 与去重键保持不变。原基础 smoke 各移到对应历史数组首位，既有历史记录不改。`ENTRYPOINT.md` 同步 §0／§9；不恢复 Caveman 监控行，不改 Onboard `19.4.11+` 兼容边界。

### 阶段二 B Book Gates

| 门禁 | 判定与证据 |
| --- | --- |
| DDD Boundary Review | `not-required`：沿用已冻结 PRD 与用户明确授权，未完整调用 grill，无新增领域边界。 |
| DDIA Data Design | `confirmed`：宿主 JSONL 是版本事实来源；矩阵只分类。OMP 先核租约再核版本、最后开库；一次导入先确认整次版本证据。保留历史导入、来源键、顺序、重放、冲突留旧与重复确认。不迁移、不回写；失败看 CLI 回执，只有在独立库重新解释旧捕获。 |
| Legacy Change Safety | `characterized`：升钉前真实 `host_capability`／`evaluate` 确认旧版 pinned、新版 unsupported。阶段二 A 的 32 项原行为与 7 项 red→green 已留证。保留历史样本、租约失败即拒绝、指标支持和导出契约。 |
| Refactoring Pass | `proceed`：无需新 seam 或结构重构。保留实测过的 OMP 入口及 Codex 既有解析器，使用现有 CLI、回执、重放与真实能力消费者回归。 |
| BDD / TDD | 持久场景见 `sbtd-runtime/spec/r1.0-contract-scenarios.md`、`r1.2b-host-adapter-scenarios.md`、`r1.4-acceptance-scenarios.md`。沿用中文正文、英文关键词，无 `.feature`；Python unittest 追踪，夹具不替代实测。阶段二 A 有 red→green；阶段二 B 的升钉前消费者对照为旧行为证据，#66223／消息 phase 是已有解析行为回归。 |
| project-validation / Testing-tool Gate | 本地计划覆盖 runtime、工作流、原生 macOS CI runner、任务和契约结构、隐私与权限。不改 Web／Mobile 界面或发布流程，不另跑浏览器／设备 E2E。 |
| Code Readability / 独立复核 | 本地独立复核分别核对契约与适配器。已修正 OMP 仅显式导入规范化的说明、Codex 回放的 `scope.session_id` 断言与物理临时路径；#66223 真实源码形状与额外隐私负载分开。定点及受影响子集已绿；本地复核不是 Reviewy `CLEAN`。 |
| Release Readiness | `blocked`：本地 PR-3.1 收尾验证已通过计划范围，上一轮 runtime 全量仍有两项范围外失败。仍待精确 PR head 的远端全平台 CI（可用既有 macOS 兜底）、Reviewy `CLEAN` 及限定收尾复核。维持 `checking`，不发布。 |

### 阶段二 B：本地验证

证据只在 `$HOME/TEMP/v2.3.0-rc3-t30-omp/evidence/`，原生 `omp-phase2b-validation.txt` 与同 stem 中文 `.md`，均为 `0600`。运行绑定本分支和基线 SHA `b88ed3831ed199ff9fe1cf0cd495f92eb5e39e26` 的未提交工作树（`developer-local` / `dirty` / `local-only`），不代表远端 CI 或 PR head。命令原生执行，不经 RTK。

- `PYTHONPATH=sbtd-runtime:. python3 -B -m unittest discover -s sbtd-runtime/tests -p 'test_*.py' -v`：最终轮 502 项，2 failures、10 skips，exit 1。`TMPDIR`／`TMP`／`TEMP` 指向私有物理路径。首轮缺 Serve 依赖并发现新 Codex 测试的回放字段错误，保留首轮输出。随后用私有 venv 的 site 路径加载仓库固定依赖，使重设 `PYTHONPATH` 的 Serve 子进程同样可用。
- 两项剩余失败均未改动：`test_browser_renderer.CapabilityTests.test_fc_match_rejects_non_cjk_fallback` 只替换 Linux `fc-match`，macOS 实际查系统字体；`test_runtime_perf_smoke.RuntimePerfSmokeTests.test_cli_preserves_dataset_and_reports_unmeasured_boundaries` 只数精确的 `class="panel"`，漏掉 `class="panel panel-kpi"` 的 `overview`。101 事件诊断的真实导出含全部 13 个面板。全量跳过项是缺 Chromium 测试环境 7 项与仅 Windows 可跑的 junction／Job Object 3 项。
- 修正后 Codex 单例 exit 0；`python3 -B -m unittest -v` 对 `test_codex_adapter`、`test_omp_adapter`、`test_golden_contracts`、`test_panel_manifest`、`test_stats_query`、`test_r1_acceptance` 共 186 项通过；`python3 -B -m unittest -v tests.test_workflow_contracts` 46 项通过，均 exit 0。
- `ruff check --no-cache` 对适配器与消费链测试通过；纳入面板测试时，既有未改 import 分组报 `I001`。`ty check` 对适配器及两端测试 exit 1，仅既有 Codex 夹具列表返回注解与 OMP 夹具 tuple 实参两处。无独立 Web／Mobile E2E：未改相应界面或设备流程。
- `TaskStore.inspect` 与启用日期格式检查的 `Draft202012Validator` 验证任务元数据、事件和索引导航；`git diff --check` 通过。结构校验确认原 smoke 条目与更早历史逐字节保留（移入数组只调整缩进）、旧钉引用仅用于历史或负例、黄金数据仅改 8 处版本字段。全变更文件扫描不含本机私有路径、邮箱或常见密钥模式；任务卡为 `0644`。

#### PR-3.1 收尾补验

| 本地门禁 | 原生结果 |
| --- | --- |
| Dashboard D1 | `npm test` 74 项通过；两次 `npm run build` 后目录逐字节一致。静态包内嵌面板清单 `1.1.1`，`index.html` 引用新 JS，无旧哈希残留。`check_artifacts.py` 通过：3 个文件、291834 / 524288 字节。 |
| Runtime 面板及核心回归 | `test_panel_manifest.py` 22 项、Codex／OMP 适配器、黄金契约、统计查询与 R1 验收五个模块 164 项，均通过。 |
| Serve／Export CI 对应测试 | 私有 venv 与物理路径 `TMPDIR`：`test_serve.py` 28 项通过，`test_export*.py` 43 项通过、1 项 Windows 专属用例跳过。 |
| 仓库 CI 映射 | `tests.test_workflow_contracts` 与 12 个 runtime／task 模块合计 462 项通过、3 项平台／环境跳过，exit 0。 |
| macOS 清单 | `python3 -B tests/run_ci.py --platform macos --list --output "$CI_OUTPUT"` 发现 1225 个唯一用例，无发现错误。只列清单；上轮四分片超时，本轮不重跑无关 onboard／migration 全量。 |
| 任务与隐私 | `TaskStore.inspect`、`Draft202012Validator`（含时间格式）、索引受管区、`git diff --check` 与全变更隐私扫描通过。任务卡 `0644`、`checking`、`completed_at: null`；无需再改索引。 |

`README.md` 与 `README.zh.md` 的工作流、安装和文档导航不变；版本化 automation prompt 仍动态读取 `ENTRYPOINT.md`，监控规则不变。双语 CHANGELOG 补记 `v2.3.0-rc.3` 未发布条目，旧章节不改，未执行 live sync。

发布预检：观察失败由 CLI 回执与租约错误暴露，指标支持与宿主能力独立。本次不引入队列或容量限制，不回填、不迁移；若撤回，成组恢复阶段二 B 的契约、静态制品、文档和回归，保留事件库、原始证据与阶段二 A 已实测的 OMP 实现。远端和发布动作须另行达标。

## 状态事件

| at | from | to | reason | evidence |
|---|---|---|---|---|
| 2026-12-14T23:25:48Z | planned | in-progress | OMP：开始 OMP 阶段一核查与隔离准备 | 干净 main b88ed3831ed199ff9fe1cf0cd495f92eb5e39e26 切入 feat/v2.3.0-rc3-pin-upgrade；创建私有隔离根。 |
| 2026-12-14T23:34:06.105834+00:00 | in-progress | in-progress | OMP：完成 OMP 阶段一核查与隔离准备 | {"changed_files": ["ai/tasks/v2.3.0-rc.3-pin-upgrade/task.md", "ai/tasks/index.md"], "local_report_sha256": {"omp-phase1-isolation.md": "f4186a7292e76d4e9dda9483a39994b80ff2f71e5e46dc74b44aa96f8791794a", "omp-phase1-isolation.txt": "4b1119dc08a4aabb43306e63bcb6f2016c1f74f4965c5d93f3ef26915fcd964e"}, "sync_files": {}, "validation": "PRD 哈希、固定版本、lease JSON、隔离 config path 与零凭据记录已核对；真实 smoke 未运行。"} |
| 2026-12-14T23:34:06.194520+00:00 | in-progress | blocked | OMP：等待用户通过官方 CLI 完成 OMP 19.6.1 隔离登录；之后才能取证真实调用、会话 JSONL 和完整消费链。 | 隔离 agent.db 凭据计数为 0；未执行登录或真实模型调用。 |
| 2026-12-15T01:45:26.870449+00:00 | blocked | in-progress | OMP：用户已完成 omp@19.6.1 官方隔离登录；开始阶段二 A（实现 --host-version 与真实隔离 smoke）。 | OMP：按用户提供的核验结果，隔离库 auth_credentials 计数为 1，零读取凭据原文；未以登录代替真实调用证据。 |
| 2026-12-15T01:50:03Z | in-progress | in-progress | OMP：完成阶段二 A 编码与本地定向验证，保留真实 smoke 待验。 | TDD red exit 1；运行时 120 项与工作流 46 项各 exit 0；范围仅本任务卡、omp_adapter.py 和 test_omp_adapter.py。 |
| 2026-12-15T02:03:29.163142+00:00 | in-progress | in-progress | OMP：开始 阶段二 B 双宿主升钉与本地验证 | {"changed_files": [], "evidence_files": [], "sync_files": {}, "validation": "已核对 CodeX 阶段二与 OMP 阶段二 A 的真实隔离 PASS，关闭双宿主验收证据等待；分支匹配，保留 strict。"} |
| 2026-12-15T02:11:25.026515+00:00 | in-progress | checking | OMP：进入阶段二 B 本地核验 | 双宿主真实隔离 smoke 与版本消费链已通过；当前候选契约、回归和入口已对齐，待本地全量验证。 |
| 2026-12-15T10:58:36.882133+08:00 | checking | checking | OMP：开始 PR-3.1 阶段二 B 收尾与本地验证 | {"changed_files": [], "evidence_files": [], "sync_files": {}, "validation": "确认 strict 与分支绑定；双宿主证据已齐，dashboard 静态包待同步，保留 checking。"} |
| 2026-12-15T11:07:40.043707+08:00 | checking | checking | OMP：完成 PR-3.1 阶段二 B 收尾与本地验证 | {"changed_files": ["ai/tasks/v2.3.0-rc.3-pin-upgrade/task.md", "ai/tasks/index.md", "CHANGELOG.md", "CHANGELOG.zh.md", "sbtd-runtime/dashboard/static/index.html", "sbtd-runtime/dashboard/static/assets/index-_X6i-PfJ.js", "sbtd-runtime/dashboard/static/assets/index-6pa7Is1u.js"], "evidence_files": [], "sync_files": {"CHANGELOG.md": {"mtime_ns": 1797303713668909694, "sha256": "1b7ee590c66657efb0863ebe4deecd8728ff36b704ec9ac46f90c085c02fd426", "size": 227211}, "CHANGELOG.zh.md": {"mtime_ns": 1797303713673851199, "sha256": "9ff493b141273fb482ec179c799cc78f714eec88754beadba1b1b10d54124c76", "size": 187288}, "ai/tasks/index.md": {"mtime_ns": 1797300555291450616, "sha256": "9d63984078ba2f81d4f956102b0c41b81000278dbcca69f5e32aa618b2246237", "size": 8636}, "sbtd-runtime/dashboard/static/assets/index-_X6i-PfJ.js": {"mtime_ns": 1797303522301417422, "sha256": "cbddd0f99fc558e0f4a7a2783783c59a338ae93ed2d49588317f3081619b44ad", "size": 279252}, "sbtd-runtime/dashboard/static/index.html": {"mtime_ns": 1797303522301265547, "sha256": "3378cdcfd3ae678aa68a57ed85d3de6f8c4da7802ce8f4eea8a20edd6bf6f596", "size": 461}}, "validation": "D1、面板、五个 runtime 模块、Serve/Export、仓库 13 个 CI 映射模块、macOS 清单与前置结构隐私核验通过；任务卡记载两项既有失败和远端门禁，保持 checking。"} |
| 2026-12-15T12:03:19.094237+08:00 | checking | done | OMP：PR #248 的 Reviewy 独立审查裁决为 CLEAN（P0: 0 / P1: 0 / P2: 0 / P3: 1）。用户裁定 ai/tasks/index.md:3 非受管提示行留待 PR-3.2 清理。远端 CI run #49452795204（https://github.com/KunoLu/640-skills/actions/runs/49452795204）15/15 全绿；Release Readiness 门禁通过。执行 B 方案单文件收尾。 | {"clean_sha": "cafb7105e55daadbbb936c10ae667a48fc5fa299", "ci_run": "49452795204"} |
