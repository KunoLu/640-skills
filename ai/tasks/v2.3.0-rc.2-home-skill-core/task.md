---
schema_version: 1
id: v2.3.0-rc.2-home-skill-core
workflow_mode: "strict"
mode_source: "user"
mode_note: "用户明确指定 strict；冻结 PRD v1.3 §8.3。"
status: "checking"
branch: feat/v2.3.0-rc2-home-skill-core
created_at: '2026-12-13T11:13:22.098687+08:00'
updated_at: "2026-12-13T13:50:30.776212+08:00"
completed_at: null
"sync_scope": ["ai/tasks/v2.3.0-rc.2-home-skill-core"]
"blocked_reason": null
---
# PR-2.2：Home Repo 核心与改前门禁

## 当前施工基线

- 用户裁定：按推荐执行（方案 A + 5 项推荐），保持 `strict`。本轮完成 PR-2.2 本地验证和提审准备，任务只到 `checking`。
- PRD v1.3，SHA-256 `d1840859da731b6bc4a473c1839ad5a7785c6aa47d4818f706eccd3bc076df79`。核对 §5.1–§5.3、§7 AC-07/08/09、§8.2–§8.4 及相关 D7、交接与宿主契约。仅 rc.3 `T3.0` 的双宿主目标和人工二次确认门变化，不在本轮执行。
- `home-repo-core/` 在 Onboard 包外，交付 T2.1、T2.2 和 T2.5 的 Home 核心测试。冻结 PRD 已两轮复审，新增边界已有裁定，不重复完整 `grill-with-docs`；规格用中文场景、英文 Gherkin 关键词，不新增 `.feature`。
- 用户已批准提交、推送 `feat/v2.3.0-rc2-home-skill-core` 并提 PR-2.2；由外层通过 GitHub MCP 创建，本轮不创建 PR。不动 T2.3/T2.4、安装接线、验收钉、真实宿主、外部镜像或单仓交接。不合并、不置 `done`、不打 tag、不发 Release。

### 独立 DDD Boundary Review — passed (`confirmed`)

- 独立审查 `BookBoundary` 核对 PRD、包边界、身份及交接所有者。 Home 根拥有成员事实；活动 checkout 与已登记主仓不同。显式选 Home、用户注册表和相同远端都不能授予成员或写权限。Core 在 Onboard 包外；不得导入单仓 TaskStore、DeveloperStore、HandoffStore。无适用 glossary，未新增。
- 外置 Git 探针显示 `git worktree list` 的首项可为管理目录，不能据此取主仓。无其他直接证据时，仅允许 `add` 明确登记外置主 checkout；linked worktree 另证双向绑定。本轮无剩余领域冲突。

### 独立 DDIA Data Design Review — passed (`confirmed`)

- 唯一成员真源 `manifest.json`；team 覆盖私有且必须先证明忽略性；注册表和派生视图不是授权源。计划绑定命令、目标、内容和前态；锁内重读，Home 锁在注册表锁前；稳定锁文件不能随 JSON 替换。读端从原子 manifest 构造上下文，不创建锁。
- 先保护 ignore 并核验所有私有暂存路径。实施审查确认：新 checkout 必须先创建成功，否则其空路径不能授予成员资格；然后依次发布本地覆盖、manifest、视图／软链及注册表。同目录单文件原子替换，不承诺跨文件、跨卷或断电回滚。未知版本、无归属内容及非空克隆目标均保留；中断后 `sync` 或 `setup` 重新预览，Home handoff 独占命名。
- 必验：真实 Git 探针与子仓字节、旧批准拒绝、竞争写入、隐私路径、部分发布恢复、外置/linked worktree 归属与并发 handoff。审查不冒充运行证据。

Legacy 保留原 9 项验证，施工后回归；Refactoring Pass 不适用，未修改既有生产实现。

### D7 原生 macOS 完整验证 — passed

- 同一份 22 路径完整补丁在四个独立 D7 源树运行 `python3 -B tests/run_ci.py --platform macos --shard N --shards 4 --output <report-dir>`。退出码均为 `0`。`--verify-reports` 退出 `0`：1196 个不同选例，并集完整且无重叠；1150 通过、46 原生跳过、0 失败或错误，其中 Home 核心 20/20 通过。总耗时 518 秒；跳过条件明细见原生报告。
- 原始工作树和四隔离源树的 porcelain、完整补丁在运行前后不变。补丁 SHA-256 `d44152354eedeae22d83b762de164524cc54b60ec9221c5cd36966aff71e37f1`；聚合标识 `local-dirty-d44152354eedeae2` 不是提交 SHA。证据为 `developer-local / dirty / local-only`，仅证明本机 macOS 范围。
- 原生证据 `$HOME/TEMP/v2.3.0-rc2-pr22/ci-macos-final-v3.txt`，同 stem 中文汇总 `ci-macos-final-v3.md`；raw SHA-256 `f0a020bd4d09830fd52c0464de369e9b7d392a1215e28bdffe1d937876491390`。沿用既有 Legacy、静态、ignore 红绿和 PTY 证据，不重复执行。

### Release Readiness Review — ready（仅 PR-2.2 推送提审）

- 只读复核范围为独立 CLI 与本地 Home 文件系统。核心不进 Onboard 安装包，无宿主入口；`launch` 只输出建议。已过的 BookBoundary、HomeWriteReview、真实 Git/PTY 与 D7 原生结果支持本轮提审，不等于可部署或可发布。
- 防护：审批绑定目标、操作和前态，在锁内重算；先核对 ignore 和成员路径再发布。子仓探针禁 optional locks；现有子仓与私有路径受独立验证。POSIX 锁等待和 Git 调用有时限；本地串行写入，无服务队列。
- 诊断与恢复：使用 `status --doctor` 和明确退出诊断；部分发布保留现场，以 manifest 为准重新预览 `sync` 或 `setup`。不承诺跨文件事务，不自动清理未登记 checkout。提审前不部署；若撤回则停止合入，不需回滚宿主配置或删除用户资产。
- 用户授权只覆盖推送与外层提审。最终 PR HEAD 的远端精确 CI、Windows/Linux 原生门禁、T2.3/T2.4 安装接线及 T2.6 真机宿主仍不由本轮证明；不作合并或发布判断。

### TaskSync — passed（本轮节点）

- 用已安装 `TaskStore` / `TaskSync` 按方法 A 对 `origin/main` 与记录分支核对。默认分支和提交前的记录分支尚无可比较的任务正文；未发现未记录差异，未推断任务被丢弃。保留旧事件。
- `ai/tasks/index.md` 中已有唯一导航链接，无需刷新。`task.md` 是唯一状态源，本轮目标 `checking`，`completed_at` 保持为空；不回填 PR 号、远端 CI 或合入信息。

## 历史：裁定前范围与停点

冻结 PRD v1.2，SHA-256 `06674092657052c04e5109d0a5fee2e5c41a47ed6b18d9467cdb439d26ea18c1`。核对 §0.2、§0.3、§1.3、§2.1、§2.3、§2.4、§5.1–§5.3、§7 AC-07/08/09、§8.2–§8.4。已在 `main` 核对干净工作树，由 `149797d0f942646fa801647d2f884400a6a9ff71` 拉出当前分支。按 §8.3，冻结 PRD 已两轮复审，不重复执行完整 `grill-with-docs`；只排查新边界并停下请用户裁定。

PR-2.2 的实施范围为 T2.1、T2.2 及 T2.5 的 `test_home_repo.py` 和分片注册。本次只准改前刻画与任务记录，不改生产代码、模板和测试。T2.3/T2.4、宿主落位与实测、提交、推送、开 PR、发版均不在本次授权内。

## Book Gate Plan

| Gate | 客观触发与进入判据 | 执行阶段 | 本轮状态 |
|---|---|---|---|
| DDD Boundary | 区分未交付核心、可安装 Skill、Home 成员身份与写入授权；用户裁定分阶段交付与未覆盖规则后复核 | 需求及 BDD 冻结前 | `blocked`；review：`needs-clarification` |
| Legacy Change Safety | 新目录影响发布中目录清单、整包复制及许可证；现有安全网须在精确 SHA 通过 | 首次行为改动前 | `passed`；review：`characterized`，9/9 |
| DDIA Data Design | 新持久 manifest、私有 overrides、用户注册表、并发写入及恢复；先明确一致性、权限与失败恢复 | 设计确认或实现前 | `blocked`；未确认读写及恢复契约，见下 |
| Refactoring Pass | 只有首次编辑既有生产代码才触发；独立核心方案不预设生产重构，无需为刻画插入 seam | 如裁定涉及既有发布代码，在首次编辑前 | 本轮 `not-required`；后续按裁定复评 |
| Release Readiness | 新 CLI 改变运行路径及文件系统写入；需要实际验证、独立审查、并发/越权负例与恢复边界 | 适用验证门禁之后、完成或发布前 | `planned`；本轮不运行 |

### Legacy Change Safety Review

- 状态 `characterized`，审查模式 `normal`。待变更行为：将独立 Home 核心最终交付为纯手动的第 15 个内置 Skill。现阶段不得把未完成的子目录当作可安装单元。
- 必须保留：既有 14 个 bundled entries（13 个子目录加 Onboard 本身）、catalog 与子目录一一对应、`SKILL.md` 名称一致、KunoLu 许可、退役不复活、双层手动锁及 9 内置 + 6 外部自动配额。`init` 与 `reset` 的既有整树复制和有效壳处理不变；用户原生配置根准入与 `init-projects` 零全局写入不变。
- 基线：`PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest -v`，`WorkflowContractTests` 5 项、`MultiProjectOnboardCommandTests` 4 项；9 通过、0 失败或跳过，3.209 秒，退出码 0。隔离 checkout 与当前分支同 SHA，运行前后干净，无 `__pycache__`。D7：`0700`，`env -i`，隔离 HOME/TMP/XDG，正常 `umask 0022`，不继承宿主、Orca 或注册表覆写。原生证据和完整命令在 `$HOME/TEMP/v2.3.0-rc2-pr22/legacy-baseline.txt`，同 stem 中文汇总 `.md`。仅开发本机证据。
- 安全网：复用上述未修改的测试，无需生产 seam。分阶段冲突由目录集合及加载器源码直接证明，未写入占位目录或改测试制造红测。裁定后先冻结可观察规格，按 T2.5 建真实 Git 和文件系统红绿测试。PR-2.3 再验证完整 Home 安装单元、OMP wrapper 和手动锁；真实宿主证据不能由基线代替。

## 实查消费者

范围：当前单仓精确提交。追踪目录的直接枚举、catalog 间接加载、整包递归复制/封存、测试夹具及验证文档；未扫描真实宿主或下游仓。

| 消费者 | 现行行为与对 PR-2.2 的影响 |
|---|---|
| `tests/test_workflow_contracts.py:360–380,419–471,694–845` | 全模板树递归扫退休词。许可枚举实际子目录（仅排除 `seo-geo`），要求根仓 LICENSE 字节、精确 KunoLu NOTICE，且两文件被 Git 跟踪。`719–741` 固定已发 14 项；`798` 要求 `SKILL.md`；`799–806` 严格比较实际子目录和 catalog（排除 `source: "."`）。`811–845` 固定既有手动集并检查双锁与 15 自动总额。无 catalog 的 `home/` 确定触发集合冲突；先注册则触发固定集合及必备入口校验。 |
| `catalog.json:24–39`、`catalog.schema.json`、`scripts/onboard_contracts.py`、`scripts/onboard.py:165–249,2162,2676–2739,2810–2815,6842–6905` | schema/共享校验已预留 `omp-command`，不等于已有 wrapper 操作。`load_catalog()` 校验注册源存在性、边界和 bundled frontmatter 名称；计划、检查、Skill 遮蔽告警和单装走 `SKILL_SOURCES`/`BUNDLED_SKILLS`，不遍历兄弟目录。但 Onboard 自身 `source: "."`，`copytree` 会将未注册的 `home/` 一并塞入 Onboard 安装包；独立不注册不代表未分发。 |
| `scripts/sbtd_upgrade_inventory.py:456–543,761–829,1388–1429` | 独立加载器拒绝注册源缺正规 `SKILL.md` 或名字不符。独立升级写集由 catalog 推导，不枚举未注册 Skill；Onboard 自项递归扫描整个正式包，未注册内容仍改变树指纹、文件数与 baseline ID。封存部署 `scripts/sbtd_deployment.py:732–744` 复用 `build_operations`；迁移/封存的固定消费包括现有 task schema 和验证器（`scripts/sbtd_migration.py:84–169`、`scripts/sbtd_project.py:88–95`），未发现另一个要求 Home core 先注册的入口。 |
| 根 `install.sh:279–325,342,1417`、`install.ps1:251–299,327,886–896,1231`、`installer_source_check.py:52–128` | 两包装器仅预检 `templates/skills` 根与包哨兵，再走 Python 源/写入契约预检及 Onboard 计划/安装。不靠扫描子目录选择 Skill，也不直接装 Home。包装器预检不抵消整包复制与 catalog 门禁。 |
| `tests/test_onboard_multi_projects.py:69–99,158–184,1504–1670` | 测试复制完整源包，验证非法源、`init`/`reset`、14 内置/15 外部和每个 catalog 安装目录的相对文件集与字节。`source: "."` 会验证并保留完整 Onboard 包；它不阻止未注册 Home 被当作包内被动内容复制。 |
| `tests/test_sbtd_upgrade_inventory.py:192–257,2357–2386`；`tests/test_sbtd_followup_batch.py:1480–1489`、`tests/test_sbtd_migration_rc3_deploy.py:1428–1443,1919`、`tests/test_sbtd_migration_rc3_graft.py:761,1023,1134` | 升级库存从 catalog 构造夹具，既有测试固定手动集及当前无 OMP wrapper；小包夹具只主动复制规则模板。Followup/迁移按 `SKILL_SOURCES` 装夹具或封存全包，并保留既有路径契约。PR-2.3 注册时要核对应有的新目标和夹具，不是 PR-2.2 早注册理由。 |
| `tests/compare_rc3_write_captures.py:279–386,474–510,770–842,945–955`、`tests/test_rc3_host_capture_comparison.py:225–281,410–445` | 历史 POSIX `v2.2.0-rc.2 → rc.3` 写入取证，不是本次定向门禁。独立枚举完整包，复制后逐路径较验，允许绑定到源的包字节差异；重置替换集从 catalog 导出。升级比较严格保留 catalog 结构，不能把新的独立 Skill 或写集当作无差别。不要为未来 Home 放宽历史比较或声称脚本已跑。 |
| 固定路径、CI 和版本检查 | `tests/test_p1_15_host_mode_smoke.py` 与 `tests/test_project_validation_bounded_output.py` 读取指定已发 Skill；`tests/test_findings_cli_regressions.py`、`tests/test_install_sh_agent_cli_flow.py` 只创建模板根夹具；`.github/workflows/validation.yml` 经 `tests/run_ci.py` 驱动现有 unittest。`prompts/automations/references/version-check-scope.md:21,53` 纳入模板，`version-check-impact.md:26` 固定现行 14/15。该文档门禁与双语 README 的当前技能清单应在注册的 PR 处理，不假改历史发布数字。 |

## DDD Boundary Review

- 状态 `needs-clarification`。可安装 Skill 是通过 catalog 和 `SKILL.md` 证明身份的发布单元，不等同于有代码和资产的未分发核心。Home 根是共享编排所有者；纳管主仓是 manifest 的成员，`active_checkout` 是当前工作树，两者不等同。注册表是本机找 Home 的索引，不授权写子仓。远端相同不是磁盘成员身份证明。
- 核心子域：Home 纳管、寻址与写入授权。支撑子域：发布套件、宿主手动入口、本机路径/注册表。通用子域：Git 探针、文件锁、原子替换。项目未发现跟踪的 `GLOSSARY.md`；不新建术语文件。没有重做完整 grill；只给出冻结范围之外的裁定点。
- 不变量：两个编排层均保留各自任务和交接真源；子仓规则显式读取，不碰子仓、其 Git 元数据、身份或任务分支绑定。`launch` 仅输出建议，不启动宿主。`team` 共享输出与本机覆盖分离。已有 AGENTS 联邦豁免不授予任何新写入。

## 额外 T2.1/T2.2 边界

除发布路径冲突外，发现以下真实边界或未定义接口。不是 `/home` 实现失败；本轮没有实现。

| 边界 | 证据与建议裁定 |
|---|---|
| 非裸仓的 Git 元数据可外置（§5.2 C / AC-08） | 隔离原生 `git init --separate-git-dir` 实测：工作树 `workspaces/child`，绝对 common-dir `git-admin/store`，`--is-bare-repository=false`；其父目录 `git-admin` 并非主仓。建议保留指定探针，但只有另有所有权证据才把 common-dir 父目录当作主仓；不能证明时保守拒绝该布局的关联上下文或提示显式登记，不把猜测换成远端授权。 |
| `status --git` 与子仓零写入（§5.2 B / AC-09） | 隔离仓中只使文件 stat 过期，普通 `git status --porcelain=v1` 改写 index 字节；`git --no-optional-locks status --porcelain=v1` 不改。建议将禁用 optional locks、子仓及外置 Git 元数据前后字节不变作为验收；不能以 `git status` 输出干净当作零写入证据。这是实现护栏，不需放宽 PRD。 |
| `team` 共享字段与成员证明（§5.2 C–E / AC-08、09） | 只限制 `local_path` 不足：Git `origin` 可是绝对本地路径或 `file://` 地址，`hint` 等自由文本也可含路径；低置信 remote 命中不能证明登记主仓。建议 `remote` 仅作无权限定位提示；即使指定 `--home`，也须独立证明成员身份才返回 `--context`/`--peer`。共享字段拒绝本机路径，不用不透明的字符串替换制造“脱敏”；本机绝对路径只进忽略的 overrides。需明确可接受的团队 remote/提示字段输入。 |
| 非 TTY 的明确批准（§5.2 B / AC-07、09） | PRD 要求预览及批准，也要求 `--json`，未指定非 TTY 如何表达有效同意，也未规定别名是否继承变更权限。建议无批准即输出可读/结构化预览并非零退出；EOF、`--json` 或别名均不表示同意。若准许自动化写入，先裁定显式批准如何绑定目标、计划与操作；不照搬 Onboard `--yes` 的不同授权语义。 |
| 文件组一致性与 `/handoff` 写入所有者（§2.3、§5.2 D、T2.2 / AC-08、09） | 每文件 `os.replace` 加写锁不等于崩溃后整组原子，也不保护不参与锁的读者。需裁定读者观测及中断恢复（建议 manifest 权威、读者只读协调或拒绝未完成快照，派生视图可识别、可重建；不得默认承诺多文件事务）。现有外部 `/handoff` 明确只处理单仓临时探索，`HandoffStore` 只负责单仓记录。PRD 把 Home handoff 并发验收挂到 T2.2，但没指定 `/handoff` 如何调用六命令之外的 Home 写入接口。建议明确由 Home 核心拥有经显式调用的写入接口，路由归后续授权的集成；不改外部镜像、不触碰单仓交接、不偷偷加第七个公开 `/home` 子命令。 |

原 PRD 已覆盖三模式、三层查找顺序与多 Home 歧义、阈值 `> 10`、`SBTD_HOME_REGISTRY` 优先级、跨平台锁、`AGENTS.md`/单行 `CLAUDE.md`、相对链接及禁 `GEMINI.md`。这些不是新冲突。AC-07 真实宿主证据、T2.3 OMP 实测和 T2.6 的五端放行保持原归属。未发现其他 T2.1 文件与既有生产接口的直接硬冲突。

### DDIA Data Design Review

- 状态 `blocked`，不是设计已确认。已明确的所有权：共享 manifest 是成员事实源，私有 overrides 存本机路径，用户 registry 是可修复索引，Home AGENTS 锚点与 groups 是派生视图。读接口与写入批准独立，无异步服务。
- 待决：Home 与 registry 的锁顺序、读侧快照可见性、部分失败重试/恢复、Home handoff 接口与隐私保护。单文件原子发布不能假称组事务；不能在失败后覆盖原用户内容或损坏未知 schema 版本。具体 schema/迁移、补建和恢复契约待裁定后再冻结，本轮不写设计或新代码。
- 后续测试：原生并发和中断重试、只读探针、同远端不同 clone、非裸外置 git-dir、non-TTY 拒绝、`team` POSIX/Windows/UNC 泄漏负例，及非 Git Home 的静态 ignore。按 §7 AC-07/08/09 追溯 T2.5，真实宿主另验。仓库禁止 `.feature`；后续使用 `home-repo-spec.md` 中中文场景和英文 Given/When/Then 关键词，不把冻结前候选当成已验收行为。

## 候选方案（待用户裁定）

| 方案 | PR-2.2 与 PR-2.3 边界 | 收益与代价 |
|---|---|---|
| **A（推荐）** | 用户批准将 PR-2.2 核心与资产暂放在 Onboard 安装包之外的 `home-repo-core/`，由 T2.5 直接按真实路径验证，含同等 LICENSE/NOTICE 验证。PR-2.3 一次移动到 `templates/skills/home/` 并连同真实入口、wrapper、catalog、安装与受影响测试完成注册；删掉暂存路径，不留 alias。 | 两 PR 可各自验证和合入，现有 14 项、整包边界与 15 自动配额的断言在 PR-2.2 原样保留；代价是一次可审计的移动及测试路径切换。需要批准变更 §5.1 的中间落位，不改最终路径或两 PR 职责。 |
| **B** | 保留定稿目录。PR-2.2 只作可独立审阅的堆叠变更，不单独进入 `main`；PR-2.3 完成 T2.3/T2.4 后形成单一可合入单元。只有完成全部必要门禁的组合可以进 `main`。 | 避免暂存目录与路径切换；要改 §8.3 的串行合入及独立 CI/完成边界。不能把 PR-2.2 的缺入口中间态标成 CI 通过或 `done`。 |

不采纳：提前注册、复制占位 `SKILL.md`、豁免 `home/`、用 ignore 隐藏、弱化已发 14 项护栏。待用户裁定 A/B 与上述权限和数据问题，再用 TaskStore 恢复 `in-progress`，复核 DDD/DDIA 后写代码。暂不改双语 README、版本化 automation prompt（含其 references）和双语 CHANGELOG：本轮只新增任务元数据，未变更工作流、安装、发布资产或验证契约。不触碰 live automation。

## 状态事件

| at | from | to | reason | evidence |
|---|---|---|---|---|
| 2026-12-13T11:14:11.995322+08:00 | planned | in-progress | OMP：开始 改前门禁与领域停点核对 | {"changed_files": ["ai/tasks/index.md"], "evidence_files": [], "sync_files": {"ai/tasks/index.md": {"mtime_ns": 1797131602143585154, "sha256": "da64a73c11ac42a12c540b379a3d06b0f75e68ba0f085bfefb703744b10f0bdb", "size": 8253}}, "validation": ""} |
| 2026-12-13T11:18:29.352614+08:00 | in-progress | in-progress | OMP：完成 改前门禁与领域停点核对 | {"changed_files": ["ai/tasks/index.md", "ai/tasks/v2.3.0-rc.2-home-skill-core/task.md"], "evidence_files": [], "sync_files": {"ai/tasks/index.md": {"mtime_ns": 1797131602143585154, "sha256": "da64a73c11ac42a12c540b379a3d06b0f75e68ba0f085bfefb703744b10f0bdb", "size": 8253}}, "validation": "冻结 PRD SHA-256 对齐；原生隔离 unittest 9/9，退出码 0；Legacy characterized。定向 Git 探针复现外置 common-dir 与 status 索引刷新。确认 canonical 目录、catalog 和正式入口不能分阶段落位，发现额外领域边界待裁定。证据 $HOME/TEMP/v2.3.0-rc2-pr22/legacy-baseline.{txt,md}；原生 SHA-256 fbfbb0a509d176d123ebdcf2fd7870297560024ee885d253ad9f0e26b1debe7c"} |
| 2026-12-13T11:18:46.014335+08:00 | in-progress | blocked | OMP：T2.1/T2.2 的 canonical Home 目录与 catalog/入口一一对应；T2.3/T2.4 归 PR-2.3，等待用户裁定分阶段落位和剩余领域边界。 | 冻结 PRD §5.1、§5.3、§8.3 对照 tests/test_workflow_contracts.py:719–741,798–806；改前 9 项通过；已记录 A/B、成员证明、non-TTY、并发/交接问题；未改生产、模板或测试。 |
| 2026-12-13T11:30:22.572823+08:00 | blocked | in-progress | OMP：用户正式裁定按推荐执行（方案 A + 5 项推荐），解除领域停点。 | PRD v1.3 SHA-256 d1840859da731b6bc4a473c1839ad5a7785c6aa47d4818f706eccd3bc076df79；仅 rc.3 T3.0 目标升钉与二次确认门变化。PR-2.2 分阶段落位 home-repo-core/；五项：外置 Git 所有权、Git status 零写、team 防泄漏及成员证明、绑定计划确认、manifest 恢复及 Home handoff。 |
| 2026-12-13T11:31:12.981527+08:00 | in-progress | in-progress | OMP：开始 方案 A + 5 项裁定的独立 Book Gate 复核 | {"changed_files": [], "evidence_files": [], "sync_files": {"ai/tasks/index.md": {"mtime_ns": 1797131602143585154, "sha256": "da64a73c11ac42a12c540b379a3d06b0f75e68ba0f085bfefb703744b10f0bdb", "size": 8253}}, "validation": ""} |
| 2026-12-13T12:36:03.615546+08:00 | in-progress | in-progress | OMP：完成 方案 A + 5 项裁定的独立 Book Gate 复核 | {"changed_files": [], "evidence_files": [], "sync_files": {"ai/tasks/index.md": {"mtime_ns": 1797131602143585154, "sha256": "da64a73c11ac42a12c540b379a3d06b0f75e68ba0f085bfefb703744b10f0bdb", "size": 8253}}, "validation": "沿用已落盘的独立 BookBoundary DDD confirmed 与 DDIA confirmed；Legacy 已刻画，Refactoring Pass 不触发。审批范围及 PRD v1.3 文件 SHA-256 已核对。"} |
| 2026-12-13T12:38:13.170542+08:00 | in-progress | in-progress | OMP：开始 PR-2.2 恢复收尾：候选范围复核、D7 原生验证及提审准备 | {"changed_files": [".gitattributes", "CHANGELOG.md", "CHANGELOG.zh.md", "README.md", "README.zh.md", "ai/tasks/index.md", "ai/tasks/v2.3.0-rc.2-home-skill-core/task.md", "home-repo-core/LICENSE", "home-repo-core/NOTICE", "home-repo-core/assets/templates/AGENTS.home.md.template", "home-repo-core/assets/templates/CLAUDE.home.md.template", "home-repo-core/assets/templates/repo-group.md.template", "home-repo-core/references/home-repo-spec.md", "home-repo-core/references/local-overrides.schema.json", "home-repo-core/references/manifest.schema.json", "home-repo-core/scripts/home_repo.py", "prompts/automations/references/version-check-impact.md", "prompts/automations/references/version-check-scope.md", "prompts/automations/sbtd-workflow-tools-version-check.md", "tests/run_ci.py", "tests/test_ci_selection.py", "tests/test_home_repo.py"], "evidence_files": [], "sync_files": {".gitattributes": {"mtime_ns": 1797133825089105023, "sha256": "f23110e8d225fc61b9158e0d3be694b4f2a8d41338f8957be6738b6199cec51a", "size": 663}, "CHANGELOG.md": {"mtime_ns": 1797133825092149444, "sha256": "d809e3683d5662e9952f514373d9763fa36258284d094fe8df7eed9cef58089f", "size": 224579}, "CHANGELOG.zh.md": {"mtime_ns": 1797133825095263449, "sha256": "649dadb74a7e668ee215d87fb205186fea6e06755aee288f64a8172779787611", "size": 185009}, "README.md": {"mtime_ns": 1797133825089518690, "sha256": "7c8e232263bf1d1b32c26093301145bce7981792a5b016e7f48fc20321d82bea", "size": 71773}, "README.zh.md": {"mtime_ns": 1797133825090706942, "sha256": "9d03a4d8cddc9025e10ed37d11a76527d92aaee0e9888383290ae0a1fe7cc4f5", "size": 64891}, "ai/tasks/index.md": {"mtime_ns": 1797131602143585154, "sha256": "da64a73c11ac42a12c540b379a3d06b0f75e68ba0f085bfefb703744b10f0bdb", "size": 8253}, "home-repo-core/LICENSE": {"mtime_ns": 1797133278878321000, "sha256": "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30", "size": 11358}, "home-repo-core/NOTICE": {"mtime_ns": 1797133278880515000, "sha256": "8eba762aba6bfaea156420944c443c487ed36ea2471099f42dd834121f9545e4", "size": 720}, "home-repo-core/assets/templates/AGENTS.home.md.template": {"mtime_ns": 1797133278895725130, "sha256": "ad0a9520f7743e046a95aa7b45371dd74926a2a95c8cfe4f44076f72b5af0f63", "size": 401}, "home-repo-core/assets/templates/CLAUDE.home.md.template": {"mtime_ns": 1797133278895817714, "sha256": "336cc4fbf19beaada7ccf9986414fa91851a8d7a07dfb3ccbe800a69eed0ab49", "size": 11}, "home-repo-core/assets/templates/repo-group.md.template": {"mtime_ns": 1797134276222696878, "sha256": "d5778f0c63d8621e8d8e2399c639c502b4d6d75d34dcf1b882e4f7824637c912", "size": 91}, "home-repo-core/references/home-repo-spec.md": {"mtime_ns": 1797134394836205614, "sha256": "bc9940e8f89cec0b07132d728a534d4265f575b062c28ccef044d3822f07f1f9", "size": 8998}, "home-repo-core/references/local-overrides.schema.json": {"mtime_ns": 1797134394835898363, "sha256": "b496e77013a404002a0fefde3b7a0cbd1e4f8a3745f6ddec570deebaa6699386", "size": 763}, "home-repo-core/references/manifest.schema.json": {"mtime_ns": 1797134766778622097, "sha256": "6cb80765b853678bc70cd82c5ace4adea8a8d8591dd0f4a9ae3615fe9c21931b", "size": 3494}, "home-repo-core/scripts/home_repo.py": {"mtime_ns": 1797134921465635090, "sha256": "b0e5e23c62f494772507b8c74c216113079e452af024a65ac9ca1d2469ce6fa3", "size": 65847}, "prompts/automations/references/version-check-impact.md": {"mtime_ns": 1797133825099336371, "sha256": "b3de23a8591b043129de736138ec8d66ac6361b3f5a5cad5e9104256500a97b6", "size": 39422}, "prompts/automations/references/version-check-scope.md": {"mtime_ns": 1797133825098764537, "sha256": "124d880482fcf1779a25b54819c28bf879c2245f0ccaeca9085c6e83ad6e75b1", "size": 10118}, "prompts/automations/sbtd-workflow-tools-version-check.md": {"mtime_ns": 1797133825098114953, "sha256": "8bf81b46208c2921543b69360c56d816ea245a7982279e9de8f7610e4c2d37c7", "size": 13204}, "tests/run_ci.py": {"mtime_ns": 1797134303694826804, "sha256": "5b3e35e42bb7a1cf2534e5b5be6661d8bff462c9c3b57f267fd4827e88d82759", "size": 63074}, "tests/test_ci_selection.py": {"mtime_ns": 1797134139978951102, "sha256": "f3ece9b9add9fc67c1239b2d40ed9d540a750e258eeba5954e1e39bf73ea7fdc", "size": 20243}, "tests/test_home_repo.py": {"mtime_ns": 1797134766778962806, "sha256": "86e95d1bb2ec57206453d2a054852d644ea8eb2e1aa0e9c56a9243ae253ffa1d", "size": 28878}}, "validation": ""} |
| 2026-12-13T13:49:13.252644+08:00 | in-progress | in-progress | OMP：完成 PR-2.2 恢复收尾：候选范围复核、D7 原生验证及提审准备 | {"changed_files": [".gitattributes", "CHANGELOG.md", "CHANGELOG.zh.md", "README.md", "README.zh.md", "ai/tasks/index.md", "ai/tasks/v2.3.0-rc.2-home-skill-core/task.md", "home-repo-core/LICENSE", "home-repo-core/NOTICE", "home-repo-core/assets/templates/AGENTS.home.md.template", "home-repo-core/assets/templates/CLAUDE.home.md.template", "home-repo-core/assets/templates/repo-group.md.template", "home-repo-core/references/home-repo-spec.md", "home-repo-core/references/local-overrides.schema.json", "home-repo-core/references/manifest.schema.json", "home-repo-core/scripts/home_repo.py", "prompts/automations/references/version-check-impact.md", "prompts/automations/references/version-check-scope.md", "prompts/automations/sbtd-workflow-tools-version-check.md", "tests/run_ci.py", "tests/test_ci_selection.py", "tests/test_home_repo.py"], "evidence_files": [], "sync_files": {".gitattributes": {"mtime_ns": 1797133825089105023, "sha256": "f23110e8d225fc61b9158e0d3be694b4f2a8d41338f8957be6738b6199cec51a", "size": 663}, "CHANGELOG.md": {"mtime_ns": 1797133825092149444, "sha256": "d809e3683d5662e9952f514373d9763fa36258284d094fe8df7eed9cef58089f", "size": 224579}, "CHANGELOG.zh.md": {"mtime_ns": 1797133825095263449, "sha256": "649dadb74a7e668ee215d87fb205186fea6e06755aee288f64a8172779787611", "size": 185009}, "README.md": {"mtime_ns": 1797133825089518690, "sha256": "7c8e232263bf1d1b32c26093301145bce7981792a5b016e7f48fc20321d82bea", "size": 71773}, "README.zh.md": {"mtime_ns": 1797133825090706942, "sha256": "9d03a4d8cddc9025e10ed37d11a76527d92aaee0e9888383290ae0a1fe7cc4f5", "size": 64891}, "ai/tasks/index.md": {"mtime_ns": 1797131602143585154, "sha256": "da64a73c11ac42a12c540b379a3d06b0f75e68ba0f085bfefb703744b10f0bdb", "size": 8253}, "home-repo-core/LICENSE": {"mtime_ns": 1797133278878321000, "sha256": "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30", "size": 11358}, "home-repo-core/NOTICE": {"mtime_ns": 1797133278880515000, "sha256": "8eba762aba6bfaea156420944c443c487ed36ea2471099f42dd834121f9545e4", "size": 720}, "home-repo-core/assets/templates/AGENTS.home.md.template": {"mtime_ns": 1797133278895725130, "sha256": "ad0a9520f7743e046a95aa7b45371dd74926a2a95c8cfe4f44076f72b5af0f63", "size": 401}, "home-repo-core/assets/templates/CLAUDE.home.md.template": {"mtime_ns": 1797133278895817714, "sha256": "336cc4fbf19beaada7ccf9986414fa91851a8d7a07dfb3ccbe800a69eed0ab49", "size": 11}, "home-repo-core/assets/templates/repo-group.md.template": {"mtime_ns": 1797134276222696878, "sha256": "d5778f0c63d8621e8d8e2399c639c502b4d6d75d34dcf1b882e4f7824637c912", "size": 91}, "home-repo-core/references/home-repo-spec.md": {"mtime_ns": 1797137508908353799, "sha256": "411b53f6d84f38a2bc0ed45133d739fa5946c515914e916b7f52ff1fbe6a08b4", "size": 9322}, "home-repo-core/references/local-overrides.schema.json": {"mtime_ns": 1797134394835898363, "sha256": "b496e77013a404002a0fefde3b7a0cbd1e4f8a3745f6ddec570deebaa6699386", "size": 763}, "home-repo-core/references/manifest.schema.json": {"mtime_ns": 1797134766778622097, "sha256": "6cb80765b853678bc70cd82c5ace4adea8a8d8591dd0f4a9ae3615fe9c21931b", "size": 3494}, "home-repo-core/scripts/home_repo.py": {"mtime_ns": 1797137526658648787, "sha256": "106e9feb5dc9009d868d4eded69d9bc8ab144d06e9c2afd4528d2e5e89e0efa9", "size": 66607}, "prompts/automations/references/version-check-impact.md": {"mtime_ns": 1797133825099336371, "sha256": "b3de23a8591b043129de736138ec8d66ac6361b3f5a5cad5e9104256500a97b6", "size": 39422}, "prompts/automations/references/version-check-scope.md": {"mtime_ns": 1797133825098764537, "sha256": "124d880482fcf1779a25b54819c28bf879c2245f0ccaeca9085c6e83ad6e75b1", "size": 10118}, "prompts/automations/sbtd-workflow-tools-version-check.md": {"mtime_ns": 1797133825098114953, "sha256": "8bf81b46208c2921543b69360c56d816ea245a7982279e9de8f7610e4c2d37c7", "size": 13204}, "tests/run_ci.py": {"mtime_ns": 1797134303694826804, "sha256": "5b3e35e42bb7a1cf2534e5b5be6661d8bff462c9c3b57f267fd4827e88d82759", "size": 63074}, "tests/test_ci_selection.py": {"mtime_ns": 1797134139978951102, "sha256": "f3ece9b9add9fc67c1239b2d40ed9d540a750e258eeba5954e1e39bf73ea7fdc", "size": 20243}, "tests/test_home_repo.py": {"mtime_ns": 1797137482248562353, "sha256": "900dc0707467dc67db50c65641072659a1965c12aaa104a1f4d0b83220ec9dc0", "size": 29882}}, "validation": "D7 原生 macOS 四片及并集验证退出 0，1196 项（1150 通过、46 跳过、0 失败或错误）；原生及中文证据 $HOME/TEMP/v2.3.0-rc2-pr22/ci-macos-final-v3.{txt,md}；raw SHA-256 f0a020bd4d09830fd52c0464de369e9b7d392a1215e28bdffe1d937876491390。独立 Release Readiness 只读复核 ready（限 PR-2.2 提审）；TaskSync A 已核对，无未记录差异、未判定丢弃；补丁证据仅 developer-local / dirty / local-only。"} |
| 2026-12-13T13:50:30.776212+08:00 | in-progress | checking | OMP：PR-2.2 提审检查；用户授权推送，由外层开 PR，不合并或发布 | D7 原生 macOS 四片及并集验证退出 0，1196 项（1150 通过、46 跳过、0 失败或错误）；原生及中文证据 $HOME/TEMP/v2.3.0-rc2-pr22/ci-macos-final-v3.{txt,md}；raw SHA-256 f0a020bd4d09830fd52c0464de369e9b7d392a1215e28bdffe1d937876491390。独立 Release Readiness 只读复核 ready（限 PR-2.2 提审）；TaskSync A 已核对，无未记录差异、未判定丢弃；补丁证据仅 developer-local / dirty / local-only。 |
