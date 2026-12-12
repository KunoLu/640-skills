---
schema_version: 1
id: v2.3.0-rc.2-agy-and-global-agents
workflow_mode: strict
mode_source: user
mode_note: 用户明确指定 strict；按冻结 PRD v1.2 §8.3 执行。
status: "checking"
branch: feat/v2.3.0-rc2-agy-and-global-agents
created_at: '2026-12-12T19:33:51.760873+08:00'
updated_at: "2026-12-13T01:17:56.532008+08:00"
completed_at: null
"sync_scope": ["ai/tasks/v2.3.0-rc.2-agy-and-global-agents"]
"blocked_reason": null
---
# PR-2.1：Antigravity 接入与五端全局规则落位

## 范围与停点

依据冻结 PRD v1.2，SHA-256 `06674092657052c04e5109d0a5fee2e5c41a47ed6b18d9467cdb439d26ea18c1`，§0.2、§0.3、§2.4、§5.1、§5.3 T2.0 与对应 T2.5、§7 AC-06（agy 部分）与 AC-06b、§8.3。定稿已两轮复审并由用户拍板，不重复调用完整 `grill-with-docs`；发现未覆盖的真实领域边界，先标记 `blocked` 再请用户裁定。

本 PR 包含 agy 平台与单落位、D6-A 五端规则落位及恢复、双模板 `/home` 联邦豁免、对应单测及 CI 分片。排除 `/home` 技能、命令和 catalog 注册、验收钉、真实宿主写入、合并、B 方案、tag 与 Release。隔离证据与 HOME 位于 `$HOME/TEMP/v2.3.0-rc2-pr21/`（0700）。

## Book Gate Plan

| Gate | 触发与判据 | 阶段 | 状态 |
|---|---|---|---|
| DDD Boundary | 用户裁定解决宿主发现与授权边界，独立复核无冲突 | 需求确认前 | passed / confirmed |
| Legacy Change Safety | 原生定向 unittest 基线刻画现有行为 | 首次行为改动前 | passed / characterized (8/8) |
| Refactoring Pass | 复用原生解析与安全边界，将入口演进拆为可逆步骤 | 现有脚本首次改动前 | passed / proceed |
| DDIA Data Design | 明确指纹、私有 vault、持久回执、原缺失、部分失败、并发和 schema 兼容性 | 设计确认前 | passed / confirmed |
| Release Readiness | 本地 macOS 双分片、聚合、静态门禁与独立复核修复覆盖 | 本地验证后、推送前 | passed / ready（仅本地提交与推送） |

## 改前停点：所选宿主尚无原生配置目录

冻结 PRD §0.2 D6-A、§5.3 T2.0 与 §7 AC-06b 同时要求「必写所选平台原生路径」与「绝不新建未安装宿主目录」，但未定义所选宿主配置根缺失时的安装证据或优先级。Antigravity 明确覆盖 App 与 CLI，因此 `agy` 缺席不能判定 App 未安装，`agy --version` 成功也不能证明 App 或原生配置目录已初始化。这个判定还决定同一缺失配置根下的 Skill 写入是否获准，不只是告警文案。

在基线中，直调 `build_operations()` 无条件加入默认 Codex 规则，不需要 CLI 或既有 `$CODEX_HOME`；OMP 默认根缺失时跳过，但显式目录或 profile 例外（`onboard.py:441–456,6880–6905`）。Bash 和 PowerShell 都先做 setup/plan 预检，再验证或引导安装所选 CLI（`install.sh:1286–1299`、`install.ps1:1117–1129`）。直调和包装器不能用现有顺序推导同一个「已安装」定义。封存迁移另外对 OMP 首次落位补写规则（`sbtd_deployment.py:651–693`），不能把这份已有授权移作普通 setup 的授权。

**已裁定（见 `blocked → in-progress` 事件）：方案 A。** 所选宿主必须已有原生配置根；不按平台参数、yes、环境变量、CLI 或暂存目录推定根已初始化。Antigravity App-only 可通过既有原生根准入。方案 B 不实施。

### DDD Boundary Review

- `confirmed`：核心上下文为全局规则落位，决定目标、授权、预览与应用；支撑上下文为宿主发现和 Skill 路由；通用子域为文件保护与恢复。
- 通用语言：选中平台是用户意图；CLI 存在是可执行能力；原生配置根存在是路径事实。三者单独建模。只读发现不授予写入。原生根缺失时先提示初始化，不准建根。显式规则路径独占，不探测其他宿主或单凭路径授权写原生 Skill；项目专用不进入全局规则或 Skill 发现。
- 独立对照了冻结 PRD、旧预检与用户二次裁定。未完整调用 `grill-with-docs`：唯一歧义已由用户明确关闭。无待确认冲突；当前仓库无跟踪的 `GLOSSARY.md`。

### Legacy Change Safety Review

- `characterized`（正常模式）：隔离原生 unittest 8 项通过，零失败、零跳过，17.738 秒，退出码 0。原始日志与中文汇总：`legacy-baseline.{txt,md}`。
- 定向测试复现旧 Codex 默认落位、OMP 已有根和显式缺失目录行为、旧双写及 Bash/PowerShell 首次镜像。保留 project-only 零全局规则写入、既有项目范围保护及 CLI 安全预检；旧的默认跨宿主覆写是本 PR 要变更的行为，不当作保留项。
- 原生安装器测试使用隔离目录和 CLI 夹具，PowerShell 在 macOS 执行。没有运行真实宿主，无须先改生产代码增加测试接缝。

### Refactoring Review

- `proceed`（正常模式）：① 先统一平台与规则候选、授权及 root 检查；② 挂接现有文件保护能力，先覆盖规则写入与回滚，再收口 OMP 首装及封存消费者；③ 让 Bash、PowerShell 传递同一批准语义。每层有独立回归边界，能按层撤回；不重构遗留退役管线。
- 安全网：改前 8/8、T2.5 CLI 与回执红绿测试、既有安装器和封存契约测试。保留项目预检、用户字节保护、封存绑定和 MCP 单独授权。旧首装镜像不得再借 MCP 授权建根或推导其他平台授权。

### DDIA Data Design Review

- `confirmed`：宿主拥有生效规则；Onboard 只写获准目标；私有 vault 拥有原件、意图与结果。以 SHA-256 比较精确字节：同字节跳过，缺失或已知模板可按批准安装，自定义按选择与明确同步授权处理。路径保护独立于内容类别。
- 写前逐组件拒绝软链／重解析点，拒绝多链接目标；POSIX 0700 vault，Windows 受保护 ACL。先保存原件或明确原缺失状态和各目标意图，再比较现场并原子发布实体文件。保留逐文件结果；部分失败不是全组成功。未记录的完成不从字节相同推断；重复执行不会为同字节新增备份。
- 独立版本化回执不重解释旧 schema。仅在写入证明与现场一致时回滚；原缺失只撤本次写入文件；并发漂移、失败前未写入和未知状态保留备份与证据。合法原缺失指已有获准根中缺规则文件，不指缺宿主根。T2.5 验证多文件、漂移、部分失败、权限与链接。

## 验收场景

项目不落 `.feature`；以下以中文场景和 `Given / When / Then` 描述，由同名范围的原生 unittest 追溯。

- **已选根缺失**：Given 所选平台根缺失，且可有 CLI 或环境覆写；When plan、init/reset 或任一安装器运行；Then 报该根并指导初始化，保留所有规则与 Skill 目录现状。
- **Antigravity App-only**：Given `~/.gemini/config` 已存在且 `agy` 缺失；When 选 `agy` 或 `antigravity`；Then 只落到原生规则及 Skill 目录，不走 npm 或写 MCP；仅报告其他位置的遮蔽。
- **五端批准与显式目标**：Given 可用的已有根、同模板副本和用户自定义规则；When 预览或执行；Then 显示路径来源和加载告警，默认不写其他宿主自定义规则，跨端批准后才备份覆写，显式规则路径独占，项目专用不探测全局。
- **保全与恢复**：Given 有原件、原缺失文件或不安全路径；When 应用、遇到部分失败或回滚；Then 精确记录逐目标结果，保护链接和漂移，恢复仅覆盖有写入证据的未漂移目标。

### Release Readiness Review

- `ready`（仅本地提交与推送关卡）：`final-ci-5/` 双分片及聚合通过，1,166 个不同用例，1,122 通过、44 跳过、0 失败。`final-static-3/` 静态门禁通过。提交后以封存快照核对测试输入，不将未提交工作树的报告标成 PR HEAD CI。
- 前序只读复核四项已修复并有回归覆盖：① 写入前重查父目录与目标身份，并核对原生发布见证，拒绝备份后同字节替换及宿主授权失效；② 安装与回滚保留原权限，已有 `0o640` 用例；③ 回执与不确定结果共存时，CLI 拒绝回滚；④ 预检拒绝规则、Skill 根与 vault 重叠，并验证目标不变。
- 负载为小批文件的本地安装，不适用队列和容量告警。逐目标结果与私有回执用于诊断；仅可逆转有证明且未漂移的写入，部分失败保留原件与证据。磁盘落位不证明宿主加载。
- 未覆盖：Windows/Linux 原生 CI、真实宿主冒烟、新会话加载与 Reviewy + AGY 联合复审。只开 PR 待审，不合并，不执行 B 方案 `done`，不打 tag 或发布。

## 本地验收进度

- 红测：`tests-agy-global-agents/agy-missing-root-red.{txt,md}` 证明旧 `plan --platform agy` 错误返回成功且仍计划 Codex。
- `agy-sandbox-2/agy-smoke.{txt,md}`：隔离 Antigravity 8 项通过，覆盖直调、Bash 与 macOS PowerShell。未运行真实宿主。
- `affected-1/targeted.{txt,md}`：中间轮 473 项，104 个失败事件、10 个错误事件。正在补齐旧首装、MCP 和封存测试的原生根前置；此轮不作为通过证据。
- `static-2/`：源预检、Bash 语法及空白检查通过。全仓 Ruff 仍报告既有诊断；与同命令 `origin/main` 对照后未新增诊断（本轮 1,061 条，基线 1,083 条）。需基于最终输入复核。
- 隔离 runner 阻止写 `/tmp`、仓内和真实宿主目录。历史 Darwin 原生测试主动使用 `/tmp` 验证回退；本地分片将其回退位置映射到获准私有目录，不以此证明系统 `/tmp` 写入。
- `affected-2-v/targeted.{txt,md}` 474/474，`p1-codex-import/targeted.{txt,md}` 9/9；仅为既有定向证据，本轮未重跑这些探索性子集。
- `final-ci-1/` 因隔离入口的 `tests` 导入失败而未执行。`final-ci-2/` 因缺 `tomlkit` 和旧测试前置不齐中止。使用已有隔离 Python 3.12 环境，补齐安装夹具的原生配置根，并让两条规则守卫测试进入实际回执写入链。两条新增边界回归在 `final-failures-2/` 通过；写入守卫定向复跑 `final-failures-4/` 2/2 通过。
- `final-ci-3/`：macOS 计划 1,166 项，第一分片计划 556 项；在时限内中止，部分日志有 66 条 `ok`，未生成完整分片结果。分片 2 和聚合未执行，不计作最终全量通过。
- `final-static-2/`：安装器源检查、双模板字节预算（6,224 B、6,497 B）、32 个 PR Python 文件 Ruff `--select F`、全仓与 `origin/main` 对照（1,083 → 1,052 条，零新增）、Bash 语法和 `git diff --check origin/main` 通过；历史全规则诊断未清理。证据均仅为本地未提交工作树。
- `final-ci-5/`（隔离 macOS，Python 3.12.14）：复用分片 1/2 原件，556 项（552 通过、4 跳过）；仅补跑分片 2/2，610 项（570 通过、40 跳过）。原生 `--verify-reports` 确认两分片无重叠且覆盖全部 1,166 项。保留 `native-macos-2-interrupted.txt`；正式日志和同 stem 中文汇总为 `native-macos-{1,2}.{txt,md}` 与 `aggregate-macos.{txt,md}`，分片 JSON 在 `native/`。基底 `cf80e3a3e6ff13d33606922b89577c8c794a78c9`；来源为封存的未提交工作树，报告仅在本地保留。
- `final-static-3/`：`installer_source_check.py` 通过；全局／项目规则模板 6,224／6,497 B，均未超过 6,500 B；33 个 PR Python 文件 `ruff check --no-cache --select F` 零诊断，3 个新增 Python 文件默认规则零诊断；全仓默认规则相对 `origin/main` 从 1,083 条降至 1,052 条、零新增（既有诊断未清理）。`bash -n install.sh` 与 `git diff --check origin/main` 通过。该目录保留静态门禁、任务状态及进度核查的原生输出和同 stem 中文汇总。

## PR #243 联合复审修复

本轮继续 strict，保持方案 A 和 `checking`。需求已由复审清单及原生 CI 失败定位，不重开完整 `grill-with-docs`。复用现有目录绑定、原生权限证明和恢复回执；不变更回执 schema，不扩大封存迁移授权。

| 编号 | 修复与回归范围 |
|---|---|
| P0-1 | Windows 在 `plan` 拒绝无法安全重放的继承 ACL；非选中目标保留。测试使用私有 HOME，并把非私有继承负例加入 Windows 必跑集合。 |
| P0-2 | 在外部 Skill 暂存前绑定所选宿主目录，持有至内置 Skill 和规则写入结束。Windows followup 夹具按层级创建目录。 |
| P0-3 | 不完整安装包缺迁移依赖时保留脱敏 `blocked` JSON 与退出码 `2`。 |
| P0-4 | 更新反向规则校验的 `/home` 指纹，保留历史正文指纹。缺根早退保留退役诊断和相对 OMP 路径拒绝；补齐迁移夹具的原生配置根。 |
| P1-1 | `--yes`／`-Yes` 不等待跨宿主确认；由真实 Bash PTY 验证无输入即可完成，不写其他宿主自定义或缺失规则。 |
| P1-2 | Skill 根先取参数、再取环境、再取显式平台默认；仅未指定平台时查受信安装父目录。独立 cleanup 仍使用并封存原规则。 |
| P1-3 | 按路径交叠、物理目录及大小写折叠识别受保护目标与重复规则，拒绝 `MCP_CONFIG.JSON` 和 `gemini.md` 变体。 |
| P1-4 | 已安装非选中宿主缺规则时也须单独确认；真实 PTY 覆盖接受同步后创建缺失文件。 |
| P1-5 | 恢复已有 OMP 根上的安全用例：HOME 大小写别名、Codex 软链、父目录换绑、MCP 拒绝和 `PI_CONFIG_DIR` 隔离。 |
| P2-1 | Antigravity 显式规则路径不屏蔽高优先级 Skill 遮蔽告警。 |
| P2-2 | 已批准同步的范围贯穿 setup preflight、plan、写入和最终 check。 |
| P2-3 | 路径保留 `symlink/..` 供拒绝，回滚检查目录身份；Linux 缺失目标预检父目录 default ACL；保留不可读未选中根；语言工具只写既有活动 OMP 根；PowerShell 探测 Python 后再选择解释器。 |
| P2-4 | 同步五端方案 A 文档；在已安装副本测试 AGY 路由，覆盖无 CLI、无 `--no-mcp`、遮蔽、MCP 与软链接保护；历史规则分类不依赖浅克隆 tag。 |
| P3-1 | 缺安装命令时不输出 `None`；两套参数入口使用同一严格回滚语法；升级库存接受 `agy` 别名。 |
| P3-2 | 安装器校验规则写入模块及回滚依赖的 v7 契约；封存迁移明确拒绝跨宿主同步。 |

验收场景（中文正文、英文关键词）：Given 其他宿主已有原生根而规则缺失或自定义，When 用 `--yes` 运行，Then 不询问、不写该宿主；显式同步或单独交互批准后才写。Given 规则权限无法重放、受保护名称仅改变大小写，或原生父目录在安装时换绑，When 预览或写入，Then 在授权边界阻断并保留原件。对应 `test_onboard_agy_platform`、`test_onboard_global_agents` 和 `test_rc3_installer_boundaries`。

证据目录：`$HOME/TEMP/v2.3.0-rc2-pr21/review-fix-1/`。保留中间轮失败、原生结果与同 stem 中文汇总。三平台分片清单不等于三平台执行。本轮不重跑原全量分片、不操作真实宿主、不合并、不执行 B 方案 `done`，不打 tag 或发布；远端新 HEAD 的 CI 与联合复审须另行通过。

## 状态事件

| at | from | to | reason | evidence |
|---|---|---|---|---|
| 2026-12-12T19:35:07.045926+08:00 | planned | in-progress | OMP：开始 改前门禁与领域停点核对 | {"changed_files": ["ai/tasks/index.md"], "evidence_files": [], "sync_files": {"ai/tasks/index.md": {"mtime_ns": 1797075231805399034, "sha256": "ee3fc441ce44ef4153664536cb08feee555cdcd93bcc2c0a4f21d1a5381e1908", "size": 8184}}, "validation": ""} |
| 2026-12-12T19:38:06.799741+08:00 | in-progress | in-progress | OMP：完成 改前门禁与领域停点核对 | {"changed_files": [], "evidence_files": [], "sync_files": {"ai/tasks/index.md": {"mtime_ns": 1797075231805399034, "sha256": "ee3fc441ce44ef4153664536cb08feee555cdcd93bcc2c0a4f21d1a5381e1908", "size": 8184}}, "validation": "改前隔离 unittest 8/8；PRD 未定义所选宿主缺配置根时的建根授权。Legacy characterized，Refactoring 和 DDIA blocked，Release Readiness 未执行。证据 legacy-baseline.txt 与同 stem 中文汇总。"} |
| 2026-12-12T19:38:23.212377+08:00 | in-progress | blocked | OMP：D6-A 未定义所选平台原生配置根缺失时的首装授权或安装证据，待用户裁定。 | 冻结 PRD §0.2 D6-A、§5.3 T2.0、§7 AC-06b；旧直调与两包装器前置条件不同，Antigravity 同时覆盖 App 和 CLI。可选要求已有配置根或凭获准安装证据建根。改前 8 项通过，未改生产与测试代码。 |
| 2026-12-12T20:03:37.686898+08:00 | blocked | in-progress | OMP：按用户正式裁定的方案 A 解除原生配置根授权停点 | 用户本轮明确裁定：所选宿主的原生配置根必须已存在；缺失时 plan 报告，直调 init/reset、Bash、PowerShell 在任何全局写入前阻断并指导先初始化。Antigravity 原生根存在即允许 App-only；CLI、平台参数、yes、环境变量、暂存目录均不能代替既有根。显式规则路径独占且不授权原生 Skill 写入。 |
| 2026-12-12T20:15:53.325645+08:00 | in-progress | in-progress | OMP：开始 方案 A 改前复核与规格冻结 | {"changed_files": ["ai/tasks/index.md"], "evidence_files": [], "sync_files": {"ai/tasks/index.md": {"mtime_ns": 1797075231805399034, "sha256": "ee3fc441ce44ef4153664536cb08feee555cdcd93bcc2c0a4f21d1a5381e1908", "size": 8184}}, "validation": ""} |
| 2026-12-12T20:16:09.885435+08:00 | in-progress | in-progress | OMP：完成 方案 A 改前复核与规格冻结 | {"changed_files": ["ai/tasks/index.md"], "evidence_files": [], "sync_files": {"ai/tasks/index.md": {"mtime_ns": 1797075231805399034, "sha256": "ee3fc441ce44ef4153664536cb08feee555cdcd93bcc2c0a4f21d1a5381e1908", "size": 8184}}, "validation": "改前三门禁落盘：DDD confirmed、Refactoring proceed、DDIA confirmed；保留 Legacy 8/8。"} |
| 2026-12-12T20:16:26.501977+08:00 | in-progress | in-progress | OMP：开始 实现 PR-2.1 与隔离 T2.5 | {"changed_files": ["ai/tasks/index.md"], "evidence_files": [], "sync_files": {"ai/tasks/index.md": {"mtime_ns": 1797075231805399034, "sha256": "ee3fc441ce44ef4153664536cb08feee555cdcd93bcc2c0a4f21d1a5381e1908", "size": 8184}}, "validation": ""} |
| 2026-12-12T21:07:03.245386+08:00 | in-progress | in-progress | OMP：开始 阶段一：集中修复定向与部署回归 | {"changed_files": [], "evidence_files": [], "sync_files": {"ai/tasks/index.md": {"mtime_ns": 1797075231805399034, "sha256": "ee3fc441ce44ef4153664536cb08feee555cdcd93bcc2c0a4f21d1a5381e1908", "size": 8184}}, "validation": ""} |
| 2026-12-12T22:05:55.736894+08:00 | in-progress | in-progress | OMP：完成 阶段一：集中修复定向与部署回归 | {"changed_files": ["tests/test_onboard_global_agents.py"], "evidence_files": [], "sync_files": {"ai/tasks/index.md": {"mtime_ns": 1797075231805399034, "sha256": "ee3fc441ce44ef4153664536cb08feee555cdcd93bcc2c0a4f21d1a5381e1908", "size": 8184}, "tests/test_onboard_global_agents.py": {"mtime_ns": 1797084305469809778, "sha256": "5abfb0a9190dc82e55f923bdb4a616fe23b6a36fca8bac07df5f5a0cdacb469e", "size": 17846}}, "validation": "已有隔离证据：affected-2-v 474/474，p1-codex-import 9/9；本轮不重跑探索子集。"} |
| 2026-12-12T22:06:12.527768+08:00 | in-progress | in-progress | OMP：开始 PR-2.1 最终本地验证 | {"changed_files": ["tests/test_onboard_global_agents.py"], "evidence_files": [], "sync_files": {"ai/tasks/index.md": {"mtime_ns": 1797075231805399034, "sha256": "ee3fc441ce44ef4153664536cb08feee555cdcd93bcc2c0a4f21d1a5381e1908", "size": 8184}, "tests/test_onboard_global_agents.py": {"mtime_ns": 1797084305469809778, "sha256": "5abfb0a9190dc82e55f923bdb4a616fe23b6a36fca8bac07df5f5a0cdacb469e", "size": 17846}}, "validation": ""} |
| 2026-12-12T22:06:40.943321+08:00 | in-progress | in-progress | OMP：完成 PR-2.1 最终本地验证 | {"changed_files": [], "evidence_files": [], "sync_files": {"ai/tasks/index.md": {"mtime_ns": 1797075231805399034, "sha256": "ee3fc441ce44ef4153664536cb08feee555cdcd93bcc2c0a4f21d1a5381e1908", "size": 8184}, "tests/test_onboard_global_agents.py": {"mtime_ns": 1797084305469809778, "sha256": "5abfb0a9190dc82e55f923bdb4a616fe23b6a36fca8bac07df5f5a0cdacb469e", "size": 17846}}, "validation": "final-ci-1 启动前无法导入仓库 tests 包；未执行用例，保留失败日志。"} |
| 2026-12-12T22:06:57.606799+08:00 | in-progress | in-progress | OMP：开始 PR-2.1 最终本地验证复跑 | {"changed_files": [], "evidence_files": [], "sync_files": {"ai/tasks/index.md": {"mtime_ns": 1797075231805399034, "sha256": "ee3fc441ce44ef4153664536cb08feee555cdcd93bcc2c0a4f21d1a5381e1908", "size": 8184}, "tests/test_onboard_global_agents.py": {"mtime_ns": 1797084305469809778, "sha256": "5abfb0a9190dc82e55f923bdb4a616fe23b6a36fca8bac07df5f5a0cdacb469e", "size": 17846}}, "validation": ""} |
| 2026-12-12T22:21:00.556717+08:00 | in-progress | in-progress | OMP：完成 PR-2.1 最终本地验证复跑 | {"changed_files": ["ai/tasks/index.md", "tests/test_global_mcp_installation.py", "tests/test_onboard_global_agents.py"], "evidence_files": [], "sync_files": {"ai/tasks/index.md": {"mtime_ns": 1797075231805399034, "sha256": "ee3fc441ce44ef4153664536cb08feee555cdcd93bcc2c0a4f21d1a5381e1908", "size": 8184}, "tests/test_global_mcp_installation.py": {"mtime_ns": 1797085160903300860, "sha256": "94684c3a889bd835a2ed50e41829a74ee6600a064a604342a0306a5faca297da", "size": 195526}, "tests/test_onboard_global_agents.py": {"mtime_ns": 1797084711312418522, "sha256": "3ac8c424f83223616228dfde3405917cb8eb0d5c54c18747631c83e43703a1ba", "size": 17895}}, "validation": "最终静态检查通过；写入守卫定向 2/2。macOS 分片因执行窗口不足中止，未聚合；Release Readiness blocked，未提交或推送。"} |
| 2026-12-12T23:45:43.815576+08:00 | in-progress | in-progress | OMP：发现未记录的改动 | 文件内容变化：tests/test_global_mcp_installation.py；交人工判断，不自动改变状态或 reopen。 |
| 2026-12-12T23:47:37.877724+08:00 | in-progress | in-progress | OMP：开始 收口 PR-2.1 本地验收记录 | {"changed_files": ["ai/tasks/index.md", "ai/tasks/v2.3.0-rc.2-agy-and-global-agents/task.md"], "evidence_files": [], "sync_files": {"ai/tasks/index.md": {"mtime_ns": 1797075231805399034, "sha256": "ee3fc441ce44ef4153664536cb08feee555cdcd93bcc2c0a4f21d1a5381e1908", "size": 8184}, "tests/test_global_mcp_installation.py": {"mtime_ns": 1797086846074290290, "sha256": "f81d9534cb54ad8614bd542e66011ea74a740ba711ada203220f1ddc4d20b02a", "size": 196298}, "tests/test_onboard_global_agents.py": {"mtime_ns": 1797084711312418522, "sha256": "3ac8c424f83223616228dfde3405917cb8eb0d5c54c18747631c83e43703a1ba", "size": 17895}}, "validation": ""} |
| 2026-12-12T23:47:55.242727+08:00 | in-progress | in-progress | OMP：完成 收口 PR-2.1 本地验收记录 | {"changed_files": ["ai/tasks/index.md", "ai/tasks/v2.3.0-rc.2-agy-and-global-agents/task.md"], "evidence_files": [], "sync_files": {"ai/tasks/index.md": {"mtime_ns": 1797075231805399034, "sha256": "ee3fc441ce44ef4153664536cb08feee555cdcd93bcc2c0a4f21d1a5381e1908", "size": 8184}, "tests/test_global_mcp_installation.py": {"mtime_ns": 1797086846074290290, "sha256": "f81d9534cb54ad8614bd542e66011ea74a740ba711ada203220f1ddc4d20b02a", "size": 196298}, "tests/test_onboard_global_agents.py": {"mtime_ns": 1797084711312418522, "sha256": "3ac8c424f83223616228dfde3405917cb8eb0d5c54c18747631c83e43703a1ba", "size": 17895}}, "validation": "归并前序节点已记录的夹具调整。final-ci-5：macOS 556 与 610 项，1,122 通过、44 跳过、0 失败，聚合确认 1,166 项；final-static-3：静态门禁全过、全仓 Ruff 零新增。证据本地保留。"} |
| 2026-12-12T23:48:30.067002+08:00 | in-progress | checking | OMP：本地门禁通过，PR-2.1 转入审查 | 封存工作树基底 cf80e3a3e6ff13d33606922b89577c8c794a78c9；final-ci-5 双分片及聚合通过；final-static-3 静态门禁通过。仅提交、推送并申请审查；不合并、不完成 B 方案。 |
| 2026-12-13T00:02:03.308009+08:00 | checking | checking | OMP：开始 PR #243 CI 选择器修复 | {"changed_files": [], "evidence_files": [], "sync_files": {"ai/tasks/index.md": {"mtime_ns": 1797075231805399034, "sha256": "ee3fc441ce44ef4153664536cb08feee555cdcd93bcc2c0a4f21d1a5381e1908", "size": 8184}, "tests/test_global_mcp_installation.py": {"mtime_ns": 1797086846074290290, "sha256": "f81d9534cb54ad8614bd542e66011ea74a740ba711ada203220f1ddc4d20b02a", "size": 196298}, "tests/test_onboard_global_agents.py": {"mtime_ns": 1797084711312418522, "sha256": "3ac8c424f83223616228dfde3405917cb8eb0d5c54c18747631c83e43703a1ba", "size": 17895}}, "validation": "Legacy Change Safety characterized：原 CI 日志确认 Windows 清单引用已拆分的旧测试；仅改 Windows 必跑 ID，保留分片、权重及聚合机制。未触及生产代码、持久数据或部署。"} |
| 2026-12-13T00:02:20.926115+08:00 | checking | checking | OMP：完成 PR #243 CI 选择器修复 | {"changed_files": ["tests/run_ci.py"], "evidence_files": [], "sync_files": {"ai/tasks/index.md": {"mtime_ns": 1797075231805399034, "sha256": "ee3fc441ce44ef4153664536cb08feee555cdcd93bcc2c0a4f21d1a5381e1908", "size": 8184}, "tests/run_ci.py": {"mtime_ns": 1797091085409543274, "sha256": "13223c16190296e3f5f187e61a9233f2ff9ad209e8fdb8340512118ce6f14daa", "size": 61977}, "tests/test_global_mcp_installation.py": {"mtime_ns": 1797086846074290290, "sha256": "f81d9534cb54ad8614bd542e66011ea74a740ba711ada203220f1ddc4d20b02a", "size": 196298}, "tests/test_onboard_global_agents.py": {"mtime_ns": 1797084711312418522, "sha256": "3ac8c424f83223616228dfde3405917cb8eb0d5c54c18747631c83e43703a1ba", "size": 17895}}, "validation": "隔离选择及分片：Windows 914、macOS 1166、Linux 3260，全部 10 个 --list 与 API 一致；定向 unittest 49 项通过。完整 Ruff 仅保留既有诊断。报告仅存私有目录；保留 checking，不执行 B 方案。"} |
| 2026-12-13T00:45:38.953565+08:00 | checking | checking | OMP：开始 PR #243 联合复审修复 | {"changed_files": [], "evidence_files": [], "sync_files": {"ai/tasks/index.md": {"mtime_ns": 1797075231805399034, "sha256": "ee3fc441ce44ef4153664536cb08feee555cdcd93bcc2c0a4f21d1a5381e1908", "size": 8184}, "tests/run_ci.py": {"mtime_ns": 1797091085409543274, "sha256": "13223c16190296e3f5f187e61a9233f2ff9ad209e8fdb8340512118ce6f14daa", "size": 61977}, "tests/test_global_mcp_installation.py": {"mtime_ns": 1797086846074290290, "sha256": "f81d9534cb54ad8614bd542e66011ea74a740ba711ada203220f1ddc4d20b02a", "size": 196298}, "tests/test_onboard_global_agents.py": {"mtime_ns": 1797084711312418522, "sha256": "3ac8c424f83223616228dfde3405917cb8eb0d5c54c18747631c83e43703a1ba", "size": 17895}}, "validation": ""} |
| 2026-12-13T01:17:56.532008+08:00 | checking | checking | OMP：完成 PR #243 联合复审修复 | {"changed_files": ["CHANGELOG.md", "CHANGELOG.zh.md", "README.md", "README.zh.md", "ai/tasks/v2.3.0-rc.2-agy-and-global-agents/task.md", "docs/assets/onboard-init-projects.md", "docs/assets/onboard-skill-init.md", "docs/assets/onboard-skill-reset.md", "install.ps1", "install.sh", "installer_source_check.py", "prompts/automations/references/version-check-scope.md", "prompts/automations/sbtd-workflow-tools-version-check.md", "sbtd-workflow-onboard/REFERENCE.md", "sbtd-workflow-onboard/SKILL.md", "sbtd-workflow-onboard/scripts/onboard.py", "sbtd-workflow-onboard/scripts/onboard_arguments.py", "sbtd-workflow-onboard/scripts/onboard_contracts.py", "sbtd-workflow-onboard/scripts/sbtd_deployment.py", "sbtd-workflow-onboard/scripts/sbtd_global_agents.py", "sbtd-workflow-onboard/scripts/sbtd_language_tooling.py", "sbtd-workflow-onboard/scripts/sbtd_upgrade_inventory.py", "tests/fixtures/rc1-t14-agents-reverse.json", "tests/run_ci.py", "tests/test_findings_cli_regressions.py", "tests/test_onboard_agy_platform.py", "tests/test_onboard_arguments.py", "tests/test_onboard_global_agents.py", "tests/test_onboard_multi_projects.py", "tests/test_rc3_installer_boundaries.py", "tests/test_rc3_launcher_cutover.py", "tests/test_sbtd_followup_batch.py", "tests/test_sbtd_language_tooling.py", "tests/test_sbtd_migration_cleanup_drift.py", "tests/test_sbtd_successor_batch.py"], "evidence_files": [], "sync_files": {"CHANGELOG.md": {"mtime_ns": 1797094541837628395, "sha256": "ed83cfc79bb40f8bebed5f9d34bc88c1248b1f158e61dd67336cbdcbb7d5634e", "size": 224416}, "CHANGELOG.zh.md": {"mtime_ns": 1797094541840687445, "sha256": "fbcc13eede5478ffe8ebdc386dbde484e111170dbe71b0f6d0cd9e9924634570", "size": 184870}, "README.md": {"mtime_ns": 1797094541834877636, "sha256": "6aff251e1bf5753e9d1c54c84b3e1d6f031aa5d71b8cfe0f6ed114210c678a02", "size": 71572}, "README.zh.md": {"mtime_ns": 1797094541836182265, "sha256": "771069b6d9a9a32914c8befadcdb6c46816ff6ebc8fcf25a391fb6f058f97056", "size": 64707}, "ai/tasks/index.md": {"mtime_ns": 1797075231805399034, "sha256": "ee3fc441ce44ef4153664536cb08feee555cdcd93bcc2c0a4f21d1a5381e1908", "size": 8184}, "docs/assets/onboard-init-projects.md": {"mtime_ns": 1797094541834407843, "sha256": "f094cd395843cc3b6a63f5eb8f5460229526f20c1fa92c0cfa744a14fd30ab92", "size": 4746}, "docs/assets/onboard-skill-init.md": {"mtime_ns": 1797094541833262340, "sha256": "f286afac47f29d6465a65cc6ea89cd8a3ce9a5c486047ede6597dc6cbda2fc82", "size": 6969}, "docs/assets/onboard-skill-reset.md": {"mtime_ns": 1797094541833920050, "sha256": "dfae99dfcd6daeaf80819ba9544d83fba919aa9eb298825a649ff0ac0f1019cc", "size": 8586}, "install.ps1": {"mtime_ns": 1797094121362726190, "sha256": "a406d962b90f4b7fc3f47998eed8f439a021653c6a2b19e49594b52bdd2f898c", "size": 42550}, "install.sh": {"mtime_ns": 1797094121361227811, "sha256": "3f64650fefdf9418d9c21155b69a2b36ace9ccbabee32e58c784c60499bc3810", "size": 46676}, "installer_source_check.py": {"mtime_ns": 1797095087607005611, "sha256": "e881c072c2de2507a1f5991f770fe5f373b96b1e3197af8b90b333240aa5e03c", "size": 5641}, "prompts/automations/references/version-check-scope.md": {"mtime_ns": 1797094946464120672, "sha256": "e190ce190d2113c50222b07db34c0f13eb3c81efc95dae9bceb176c766357be8", "size": 9934}, "prompts/automations/sbtd-workflow-tools-version-check.md": {"mtime_ns": 1797094946464821132, "sha256": "ca30acf79666fd3a2fb2c8f84bbe911abc561e50d3c806bf5e9d22a064ca6498", "size": 13111}, "sbtd-workflow-onboard/REFERENCE.md": {"mtime_ns": 1797094541829794913, "sha256": "de3ec8b4f38d6bc597df4ff57c37d49efdf5b80fe5939789fd56b96b26851f04", "size": 209082}, "sbtd-workflow-onboard/SKILL.md": {"mtime_ns": 1797094780198691758, "sha256": "9a83d5be3e74c2f081ed52674bf06af7ca216cab2aebcc70700fca48d123ea73", "size": 8712}, "sbtd-workflow-onboard/scripts/onboard.py": {"mtime_ns": 1797094946435693137, "sha256": "0c4599d4f1bf96e686eb4206d1f9868a073398367985e6e26a510c25b5f8038a", "size": 349556}, "sbtd-workflow-onboard/scripts/onboard_arguments.py": {"mtime_ns": 1797094033383090150, "sha256": "5e2356347f6eed3cf9539d0798d2d63bfe541986a4c2d73c6ab755bc76935e08", "size": 36044}, "sbtd-workflow-onboard/scripts/onboard_contracts.py": {"mtime_ns": 1797094033351713475, "sha256": "cfaf1357b4516308cd39ab123cb7e52271443d172f406c9cb8a06240f4a33add", "size": 211380}, "sbtd-workflow-onboard/scripts/sbtd_deployment.py": {"mtime_ns": 1797094033388853833, "sha256": "6dcd0db1d5b067147515202147e7681b1f2902bcdfe7c897a14cc74535d10c07", "size": 135584}, "sbtd-workflow-onboard/scripts/sbtd_global_agents.py": {"mtime_ns": 1797095087604260145, "sha256": "9dc41ac1b3b516e8a1c05fb5e73ecec9ea7bec1eecf334e736423360cbb50b68", "size": 26676}, "sbtd-workflow-onboard/scripts/sbtd_language_tooling.py": {"mtime_ns": 1797095031493959181, "sha256": "2dd563876a494479d8aaa60a4a803fd8ab359090ebd4ed3c5ad7342854beed57", "size": 25999}, "sbtd-workflow-onboard/scripts/sbtd_upgrade_inventory.py": {"mtime_ns": 1797094033387108703, "sha256": "967861a9e149bc9e07a6607877af5c282672db023f5876c328558bbd7ed8fd86", "size": 75506}, "tests/fixtures/rc1-t14-agents-reverse.json": {"mtime_ns": 1797094375709913398, "sha256": "a5a71a7e4537d230dc76eba2225c530170653e47f47078d5f84d837aaf5674c9", "size": 24452}, "tests/run_ci.py": {"mtime_ns": 1797095031494832142, "sha256": "a6ff8b6b16c4700106a85551cec675ac25bcf702d3eafb57b069b2f46cfa7f6f", "size": 62626}, "tests/test_findings_cli_regressions.py": {"mtime_ns": 1797095031496244104, "sha256": "5ef0859ceb7c8799f1f734e81aee13efeafca7a36b70c11fcc489811c9fdafb2", "size": 6521}, "tests/test_global_mcp_installation.py": {"mtime_ns": 1797086846074290290, "sha256": "f81d9534cb54ad8614bd542e66011ea74a740ba711ada203220f1ddc4d20b02a", "size": 196298}, "tests/test_onboard_agy_platform.py": {"mtime_ns": 1797095087605231648, "sha256": "a9e0f5aa1da34195ed213b21f98e043f4ec0e66770850c6ad6e4726bf95ad529", "size": 29246}, "tests/test_onboard_arguments.py": {"mtime_ns": 1797094375725322318, "sha256": "ccde8b7f98b3f3a6e05cb7671823e98a8a6748ec39183db7b8a6d0e195187fb3", "size": 34808}, "tests/test_onboard_global_agents.py": {"mtime_ns": 1797095087605911150, "sha256": "4924606e98eb25566e2814da6d33a421050b55762301796ac91817de583bb9f2", "size": 20807}, "tests/test_onboard_multi_projects.py": {"mtime_ns": 1797095276059540502, "sha256": "27c5844c308ca36370b534fb6c770790a9ba9a9427d2fe6965c3cd66d5295fbd", "size": 88857}, "tests/test_rc3_installer_boundaries.py": {"mtime_ns": 1797094426503205622, "sha256": "ef03d2f1ec5bd0c07388fc3c50b5d753189617015d4dfd13262fe7d81e7ddcb2", "size": 53503}, "tests/test_rc3_launcher_cutover.py": {"mtime_ns": 1797094375711384402, "sha256": "906a2ea80be98f2640a9273d0948fb8366e68fe0308965e26c78af03d13c8896", "size": 31401}, "tests/test_sbtd_followup_batch.py": {"mtime_ns": 1797094375713536617, "sha256": "a4ef8300ab7f77a8c37439cb8b0a594216cdd3f3713b04e1eced88aff8c517ba", "size": 82893}, "tests/test_sbtd_language_tooling.py": {"mtime_ns": 1797094375724005522, "sha256": "62ccac50da2adf7ea12f041ccf33dc6b7afee8f03ed1675a6ef59443a6ad98d7", "size": 19195}, "tests/test_sbtd_migration_cleanup_drift.py": {"mtime_ns": 1797094375715261247, "sha256": "cb1874396e498502564c044f5944eac6c6b1f3dce357b1e5dbd78bbcf6c8233a", "size": 33425}, "tests/test_sbtd_successor_batch.py": {"mtime_ns": 1797094375716219458, "sha256": "98bd1d2dadcaad355629b86b96a1f850d31a8f1d2a1c9fa18755f90bc780839a", "size": 48451}}, "validation": "15 项修复完成。隔离 macOS 定向 unittest 554 项：550 通过、4 跳过、0 失败；10 个 --list 清单均无缺失或重复。安装器源校验、Bash 语法、规则模板、Ruff 与空白门禁通过。证据 review-fix-1/（counts-final、matrix-final、static-final、task-sync-final 及同 stem 中文汇总）。未运行本地全量；Windows/Linux 原生 CI 及新 HEAD 复审待远端。保持 checking，不合并、不执行 B 方案。"} |
