---
schema_version: 1
id: v2.3.0-rc.3-stress-and-downstream
workflow_mode: strict
mode_source: user
mode_note: 用户明确指定 strict；PR-3.2 汇总 T3.1/T3.2 实证并编制 v2.3.0-rc.3 候选材料，本地定向验证与内部只读预审后进入 checking 提审。
status: "done"
branch: docs/v2.3.0-rc3-stress-and-downstream
created_at: '2026-12-15T15:08:48.494128+08:00'
updated_at: "2026-12-15T17:03:01.522052+08:00"
completed_at: "2026-12-15T17:03:01.522052+08:00"
"sync_scope": ["ai/tasks/v2.3.0-rc.3-stress-and-downstream"]
"blocked_reason": null
---
# PR-3.2：v2.3.0-rc.3 下游预验、多仓压测与候选发布文档

## 范围与依据

- `prd_640_skills_v2.3.0.md` v1.4 定稿 SHA-256：`0aae8b8018461dd7731ebcc67020dc4e37eadddb5b92a3349e1fb2c560cae287`。按 §8.3，验收条件、D4-A 解耦和 Stage 2 范围已确定。未完整调用 `grill-with-docs`，不触发本任务的 post-grill DDD；下述黄金路径实际执行的复核属于测试证据。
- 本轮只维护任务目录、受管索引和两份 CHANGELOG 的 rc.3 未发布段。不改生产代码、测试、历史发布段、归档、下游仓或真实宿主配置。本阶段提交并推送候选文档分支至 `origin`，不建 PR、不合入、不打标、不发布。提交与推送由外层完成最终复验后执行。
- 候选产物：[下游迁移清单](downstream-migration-checklist.md)、[双语发布正文](candidate-notes.md)、[双语标注标签指针](candidate-tag.txt)。`v2.2.0` 仍是稳定版和默认安装目标。

## Book Gate Plan

| 门禁 | 客观触发与通过条件 | 阶段 | 当前状态 |
|---|---|---|---|
| `book-ddd-distilled-modeling` | 完整 grill 或存在待解领域歧义时，须在设计前取得独立 `confirmed`；本任务两项均不触发 | 范围确认 | `not-required` |
| `book-ddia-data-design` | 改持久化契约、迁移或恢复路径才需确认数据来源和一致性；本轮仅以既有 TaskStore 记账，未实施下游迁移 | 设计前 | `not-required` |
| `book-legacy-change-safety` | 既有行为变化前须有特征化；本轮无行为改动 | 改动前 | `not-required` |
| `book-refactoring-pass` | 改现有生产代码前须核对结构与保留行为；本轮无代码改动 | 实现前 | `not-required` |
| `book-release-readiness` | 用户明确要求评估候选与发布；发布必须具备正式审查、限定收尾、精确合入 CI 和独立授权 | 现有宿主证据与初步文档核验后评估；发布前重审 | `blocked`（实际打标／发布） |
| BDD / TDD / 可读性审核 | 沿用已有契约与历史场景；没有本仓行为、fixture 或测试改动，不新增 `.feature`、不做 red→green 或代码审查 | 范围确认 | `not-required` |
| 本地验证 / Testing-tool Gate | 核对任务结构、文档、证据边界和相关契约。无 Web／Mobile 改动，不重跑宿主或 UI gate | Stage 2 初检 → 提审前定向验证 | `passed`（本地定向 12 模块 266 项：262 通过、4 平台跳过、0 失败；TaskStore／Schema／diff／隐私与 19 份手册 SHA 全通过） |
| 独立只读预审 | 核对双语、证据归属、隐私和发布边界 | 定向验证后、进入 `checking` 前 | `passed`（P0: 0 / P1: 0 / P2: 3 均已收敛；不替代正式 Reviewy） |

## AC-10：双宿主升钉与精确主线 CI

- PR-3.1 [#248](https://github.com/KunoLu/640-skills/pull/248) 于 `2026-12-15T13:01:05+08:00` 压缩合入 `main`：`a3c8a06f3493e571c834bf8edc016eb8fe44a8a9`。`codex@0.177.4` 和 `omp@19.6.1` 双端隔离只读冒烟与版本导入／重放通过，不覆盖审批拒绝、MCP、失败或中断全矩阵。详见[升钉任务](../v2.3.0-rc.3-pin-upgrade/task.md)。
- [精确 `main` push CI #49467580321](https://github.com/KunoLu/640-skills/actions/runs/49467580321)：`headSha=a3c8a06f3493e571c834bf8edc016eb8fe44a8a9`，`status: completed`，`conclusion: success`，Linux／macOS／Windows 共 15/15。运行窗口 `2026-12-15T05:01:07Z`–`2026-12-15T05:42:18Z`（UTC+8 `13:01:07`–`13:42:18`）。该 CI 不属于尚未合入的 PR-3.2 或最终发布提交。
- 上一候选 `v2.3.0-rc.2`：提交 `b88ed3831ed199ff9fe1cf0cd495f92eb5e39e26`，标注标签对象 `b3cfd61cb0499be96d49b019a834b022401b3cd6`。稳定 `v2.2.0`：提交 `170dc77a44b4064defbe1d220d65bec926960d26`。

## AC-11：T3.1 下游预验与 T3.2 四端多仓联测

**T3.1：只读预验通过。** 以 `KunoLu/sbtd-plugins` `origin/main` `be099ddb5d0a8bb7e18fe736eb4c0f2eb6fa72ce` 为基线。`omp-sbtd` 六项核查、四项同步前置阻断与 `dsh-sbtd` 的 10 变／9 不变见[迁移清单](downstream-migration-checklist.md)。D4-A 规定下游独立提 PR，不阻断 `640-skills` GA。预验不是下游实现、兼容认证或发布。

**T3.2：在 `a3c8a06f3493e571c834bf8edc016eb8fe44a8a9` 的隔离夹具与各自原生范围内通过。** 不把原生探针、登录模型回合、CI 契约和 App 验证混为一谈。

| 宿主／工作区 | 观测结果 | 验证边界 |
|---|---|---|
| OMP `19.6.1` | 已登录真实模型跑通六步黄金路径。`openai-codex/gpt-6.2-sol` 共 128 次（T3.1 17、T3.2 111），advisor／review／subagent／自动标题均 0。桌面与移动真 PNG 实查，`run_validation.py` 正负例输出有界。 | 复用宿主认证态，不复制凭据，真实宿主配置哈希未变。T3.2 的会话、daemon、技能和工作区隔离；T3.1 使用宿主默认会话位置。`--add-dir` 是工作区上下文，不是 OS 沙箱；有无该参数均实测可读未登记目录。 |
| Codex `0.177.4` | 原生 CLI 与 macOS Seatbelt `workspace-write`。登记仓、linked worktree、软链入口经 `sandbox_workspace_write.writable_roots` 放行；未登记目录外写 exit `1`（`Operation not permitted`），外读 exit `0`。 | 独立 `codex sandbox` 不应用顶层 `--add-dir`；`codex exec` 仅做 argv 解析对照。T3.2 隔离环境未登录，模型调用为 0，未验证模型触发与遵循规则。AC-10 的已认证只读 smoke 是另一轮。 |
| Antigravity CLI `agy 1.5.30` | 3 个已登录 `agy --sandbox` 会话，6 次 `Gemini 4 Carbon (Low)` `streamGenerateContent`，其他模型调用 0。已登记路径终端读写通过；未登记路径终端读与写均 exit `1`（`Operation not permitted`）。`launch agy` 与 `launch antigravity` 的 JSON、文本逐字节一致；生成 `GEMINI.md` 为 0。 | 默认和 `--mode auto` 的内置 `read_file`／`write_file` 不经过终端沙箱，实测仍可读写未登记路径。不能视为会话级访问控制；无独立 App UI 实测。 |
| Orca `1.4.309` | 23/23 PASS：多 worktree 的 `--git-common-dir` 归一化、OMP／Codex／AGY 外部 `.git` common-dir 告警、非 Git folder workspace 和双向 Git 零污染。16 进程并发 `write_handoff` 无覆盖、显式锁互斥；6 进程并发 `add` 为 1 胜／5 拒；4 个 Home 并发写 `registry.json` 为 1 胜／3 拒，数据完整、锁释放。 | 受限只读 Orca CLI 与隔离布局实测；未注册临时目录或写入真实 Orca 数据库。拒绝的 `add` 重新预览并确认后成功，不复用失效 plan。 |
| Claude Code、Kimi Code | 两端已通过 CI 契约。 | 本机均未安装，分别保持 `pending-real-host-smoke`。 |

OMP 黄金路径覆盖：(1) `nested` Home 预览／确认并登记前后端两子仓，登记不改子仓；(2) 真实 grill 后的独立 DDD 首轮 `blocked`，修正 ADR 的静态快照边界后复审 `confirmed`；(3) 19 行四段式私有交接，Git 忽略；(4) 新会话从前端子仓取得有界 peer 索引并显式读取子仓规则；(5) 前端夹具跑通 spec／BDD／TDD、实图与验证，6 项 `node --test` 通过；(6) `symlink` 模式下只读 `launch omp` 和真实访问边界对照。黄金路径的夹具静态快照通过，不证明实时计费接口可上线。

### 真图 PNG 验收与工程观察

以下 PNG 来自同一隔离 `billing-web` 静态样例的本机 Chrome CDP 渲染。历史 OMP 回合和主控曾打开实图；本回合只读打开两个原件复核像素、尺寸和哈希，未重跑渲染。对比度为目视结论，不是量化无障碍认证。路径均相对私有证据根 `$HOME/TEMP/v2.3.0-rc3-t32-multirepo/`。

| 视口 | 私有证据路径 | 大小 | SHA-256 | 像素视觉验货 |
|---|---|---:|---|---|
| 桌面 `1280×900` | `omp-golden/evidence/screenshots/billing-web-desktop-1280x900.png` | 57,268 B | `fe473d9342dd3976925d21daf723ef6e058ddc4a1cadf6025c582e255c083485` | PASS：顶部两端对齐，三列指标卡等高，`Warning`、88% 进度、80% 阈值、账单日期及单价均完整清晰。无截断、错位或溢出。 |
| 移动 `390×844` | `omp-golden/evidence/screenshots/billing-web-mobile-390x844.png` | 51,191 B | `59cd7ed6281c3d693b62ce0f0a08065883d96904415ef5dbbea18943802e447b` | PASS：方案卡独占一行，席位与配额并排，警示自然换行，徽章与图标未挤压，目视清晰；原生探针 `innerW === scrollW === 390`。 |

- macOS 无头 Chrome 的 `--window-size=390,844` 首轮按约 500px 排版后裁切，实图检出右侧裁字。改用 CDP `Emulation.setDeviceMetricsOverride` 与 `Page.captureScreenshot` 取得真 390px 视口。
- 隔离 HOME 的默认 profile／Crashpad 阻塞导致导航超时，首轮未声称通过。主控改用独立 `--user-data-dir` 渲染，真实 OMP 回合再打开 PNG 验货。
- 隔离前端夹具缺 `/.sbtd/` 保护时 TaskStore 拒写；仅在获准补上夹具规则后落盘。`run_validation.py` 正例 exit `0`，仅 1 行 `Validation passed.`；负例 exit `1`，120 行噪声内收为 10 行终端摘要，完整 133 行保留在 `0600` 日志。
- Orca 验证脚本初轮为动态模块加载问题，次轮将先前 `setup`／`add` 保留的锁文件误判为 `launch` 写入。改比运行前后全树与注册表快照后，完整复跑 23/23；两轮均不是 Home Repo 缺陷。

### 私有配对证据

以下是 `developer-local`／`local-only` 原件，绑定只读 `main` 代码基线与各隔离环境，不是本候选分支 CI。配对均为 `0600`、UTF-8／LF；PNG 亦为 `0600`。只保留脱敏定位和摘要，不复制原件或凭据，不入 Git。路径均相对上述私有证据根。

| 配对 stem（`.txt` / `.md`） | 原生字节 / SHA-256 | 中文汇总字节 / SHA-256 |
|---|---|---|
| `t31-downstream/t31-downstream-audit` | 617,524 / `1607532596c06b530cc10e95fec9dce8d0b2dbe3d1c059048f528c3a31237827` | 17,147 / `caef26613efab3658c20b670f93ffe7d8d204a070e9742b9f2fc417d7a919c31` |
| `omp-golden/omp-golden-e2e` | 19,651 / `79cc6acc6297ee01a80c480d6a5dd457b68925c866fec30f2f7468dcd8f220c2` | 11,402 / `c03e4c2354e3be1d6d76224f70f764c9787a000badb8889177de63403642696e` |
| `codex-symlink/evidence/t32-codex-symlink` | 102,956 / `030f74751b4a4e7fff8bc61f28742767052e813948915bc5c564a0c4545c5a86` | 8,736 / `08f8d5fc693215e12b1c0df355b1ece70f11737ad5c77e41555dfc2a34d32417` |
| `agy-sandbox/evidence/t32-agy-sandbox` | 32,519 / `a59b355d3f78225ac9b40ef647fa8beea1f4a495be9b40cc6951441b7216d982` | 9,393 / `3bd3827506a2fdb32ae71306c2e6f027a288fc832de01ed883b4f22d6ea1d321` |
| `orca-worktree/evidence/t32-orca-worktree` | 94,143 / `2e63788f654b28d8a106369fccfbbf0d777d8fe84e9133137813de90cee727a4` | 7,100 / `d600f131792a83e7ecd6236a1b7d022e2fe31730779ca119209b3e7743215cf0` |

## Release Readiness Review

- **Status: `blocked`（实际打标／发布）。** PR-3.2 候选文档已完成本地定向验证与内部只读预审，现进入 `checking` 提交推送提审；实际打标与发布仍 `blocked`。
- **生产路径与受影响范围：** `#248` 已合入的 OMP／Codex 版本验收、会话导入和重放，以及候选涉及的 Home Repo 宿主工作区、规则和交接。Orca 是工作区工具，不是五宿主规则矩阵的替代端。D4-A 下游同步另开 PR。
- **失败模式与保护：** 版本不符应在开库前拒绝；不把上下文参数或终端沙箱当作全会话访问控制。绑定计划、私有交接、锁内验证与旧计划拒绝保护多仓写入；留存初轮失败，不隐去工具边界。
- **容量、背压与限制：** 无新增服务、队列或重试策略。16／6／4 组并发只证明本地观测的互斥、冲突拒绝与完整性，不是生产吞吐保证；冲突后以新预览和新批准恢复。
- **可观测性、告警与处置：** 使用导入回执、原生退出码、`status --doctor` 外部 common-dir 告警、私有配对日志与精确 SHA CI 排查。真实宿主权限或告警不符时停止批准和写入，先核对实际执行工具、有效工作区和对应证据。无新增常驻监控。
- **部署、迁移与回滚：** `v2.2.0` 保持稳定安装目标。Stage 2 不部署、不安装、不迁移、不清理。只需撤回候选文档即可回退本轮，不涉及数据回填；如另行获准变更宿主，先预览并保留匹配回执及私有备份。不要用 `reset` 或 Git tag 代替备份。下游失败不回退 `640-skills` GA，不改真实 Orca 数据库。
- **必需验证与发布顺序：** 已有 AC-10 精确基线 CI 和 AC-11 原生证据，均不能替代最终提交门禁。本地定向验证与内部只读预审通过后进入 `checking`。PR-3.2 取得 Reviewy `CLEAN` 和精确 PR HEAD 绿灯 CI 后，按 B 方案仅在 `task.md` 更改 `status`／`updated_at`／`completed_at` 并追加一条 done 事件（证据仅 `clean_sha`／`ci_run`）。由 Reviewy 复核限定 diff，收尾提交 CI 全绿后才可合入。合入后核验最终 40 位 `main` SHA 与精确 `main` push CI 全绿，据此生成最终 GitHub Release 正文与标注标签注解（不回写已核验提交内的草稿文件；如另有仓内改动须重新绑定目标 SHA 与精确 CI），并另获用户明确批准才可打标、发布。
- **剩余风险与责任：** Codex T3.2 无认证模型证据、AGY 无独立 App UI、Orca 无真实注册写入；Claude Code 与 Kimi Code 保持 `pending-real-host-smoke`。不把这些未执行范围改写成通过，不推定用户接受额外风险或批准发布。

### 本地定向校验与内部只读预审

- **本地定向验证：** `PYTHONPATH=tests:. python3 -B -m unittest -v` 覆盖 `test_workflow_contracts.py`、8 个 `test_sbtd_task_*.py`、`test_home_repo.py`、`test_onboard_global_agents.py`、`test_onboard_agy_platform.py`。按各模块有效结果合计 12 模块 266 项：262 通过、4 项平台专属跳过、0 失败。首轮未带 `PYTHONPATH=tests:.`，`test_onboard_global_agents.py` 因相对导入报错；补环境变量复跑该模块 18/18 OK（含 1 项 Linux ACL 跳过）。首轮记录原样保留。
- **结构与隐私：** `TaskStore.inspect`、`Draft202012Validator(FormatChecker())`、`git diff --check`、7 文件与完整 diff 的隐私扫描（0 命中），以及 19 份 `dsh-sbtd` 手册 SHA-256 逐项核验，全部通过。此为本地证据，不替代精确 PR HEAD CI。
- **独立只读内部预审：** 独立 `omp` 只读会话，工具仅限 `read,grep,find,glob`；`openai-codex/gpt-6.2-sol` 7 次调用。裁决为 P0: 0 / P1: 0 / P2: 3。三项 P2 均已收敛：`candidate-notes.md` 双语强度与部署门禁顺序、`downstream-migration-checklist.md` 发版后认证拆段、`task.md` 合入后生成 Release 正文而非回写草稿。该预审不替代正式 Reviewy。
- **私密证据：** 配对路径为 `$HOME/TEMP/v2.3.0-rc3-t32-multirepo/pr32-validation/pr32-{validation,review}.{txt,md}`（`0600`，UTF-8/LF，不入 Git）。本轮只核到 `pr32-validation.txt` 原始日志及其权限和编码；其余三份配对文件尚未在指定目录核到，留待外层最终复验。

`README.md` 与 `README.zh.md` 的安装目标、工作流和导航不变；版本化 automation prompt 的监控范围与验证规则不变，均无需更新。不调用 live automation。

## 状态事件

| at | from | to | reason | evidence |
|---|---|---|---|---|
| 2026-12-15T15:12:47.671777+08:00 | planned | in-progress | OMP：开始 PR-3.2 Stage 2 候选文档落盘 | {"changed_files": [], "evidence_files": [], "sync_files": {"ai/tasks/v2.3.0-rc.3-stress-and-downstream/candidate-notes.md": {"mtime_ns": 1797318693933648829, "sha256": "d512221a0ae110373f2895ce67592ade1d2cdd03da0c4eb8f2e0016e17ef5527", "size": 10150}, "ai/tasks/v2.3.0-rc.3-stress-and-downstream/candidate-tag.txt": {"mtime_ns": 1797318693901187623, "sha256": "a8f60449f255462a1d5cd3ed6df3e74eb841641695e3494d8c26b00064b465ee", "size": 348}, "ai/tasks/v2.3.0-rc.3-stress-and-downstream/downstream-migration-checklist.md": {"mtime_ns": 1797318626954045692, "sha256": "b757a9dd550ad41e6da83634fc4243972e70aa9c620385c1acaeee4722322601", "size": 11859}}, "validation": "已核对分支与作用域、代码基线、五组证据配对和双视口 PNG；TaskStore 已创建 planned 任务。"} |
| 2026-12-15T15:13:07.495018+08:00 | in-progress | in-progress | OMP：完成 PR-3.2 Stage 2 候选文档落盘 | {"changed_files": ["ai/tasks/index.md", "ai/tasks/v2.3.0-rc.3-stress-and-downstream/task.md", "ai/tasks/v2.3.0-rc.3-stress-and-downstream/downstream-migration-checklist.md", "ai/tasks/v2.3.0-rc.3-stress-and-downstream/candidate-notes.md", "ai/tasks/v2.3.0-rc.3-stress-and-downstream/candidate-tag.txt", "CHANGELOG.md", "CHANGELOG.zh.md"], "evidence_files": [], "sync_files": {"CHANGELOG.md": {"mtime_ns": 1797318711011513365, "sha256": "c6c75582681753d0446d53530c721cff5f1d4ad8604a9f6e54a7bd7c7faa45b3", "size": 228073}, "CHANGELOG.zh.md": {"mtime_ns": 1797318711015889793, "sha256": "1523852851c3ea183113ced73ff6339515411b329b60a0dbb845793fe2f78a66", "size": 188002}, "ai/tasks/index.md": {"mtime_ns": 1797318711010331446, "sha256": "4008e7513ba20b131391aa2125740894cba49020a7df52fd3073bf774b0d1877", "size": 8600}, "ai/tasks/v2.3.0-rc.3-stress-and-downstream/candidate-notes.md": {"mtime_ns": 1797318693933648829, "sha256": "d512221a0ae110373f2895ce67592ade1d2cdd03da0c4eb8f2e0016e17ef5527", "size": 10150}, "ai/tasks/v2.3.0-rc.3-stress-and-downstream/candidate-tag.txt": {"mtime_ns": 1797318693901187623, "sha256": "a8f60449f255462a1d5cd3ed6df3e74eb841641695e3494d8c26b00064b465ee", "size": 348}, "ai/tasks/v2.3.0-rc.3-stress-and-downstream/downstream-migration-checklist.md": {"mtime_ns": 1797318626954045692, "sha256": "b757a9dd550ad41e6da83634fc4243972e70aa9c620385c1acaeee4722322601", "size": 11859}}, "validation": "已按基线和留存证据整理七份文档；私有原件的字节、权限、SHA-256，及双视口 PNG 的尺寸和目视结果已核对。外层定向验证与独立只读预审未执行。"} |
| 2026-12-15T15:27:15.987062+08:00 | in-progress | checking | OMP：完成 PR-3.2 Stage 2 三项 P2 收尾修订，进入 checking 提审 | {"changed_files": ["ai/tasks/index.md", "ai/tasks/v2.3.0-rc.3-stress-and-downstream/task.md", "ai/tasks/v2.3.0-rc.3-stress-and-downstream/downstream-migration-checklist.md", "ai/tasks/v2.3.0-rc.3-stress-and-downstream/candidate-notes.md", "ai/tasks/v2.3.0-rc.3-stress-and-downstream/candidate-tag.txt", "CHANGELOG.md", "CHANGELOG.zh.md"], "evidence_files": [], "sync_files": {"CHANGELOG.md": {"mtime_ns": 1797318711011513365, "sha256": "c6c75582681753d0446d53530c721cff5f1d4ad8604a9f6e54a7bd7c7faa45b3", "size": 228073}, "CHANGELOG.zh.md": {"mtime_ns": 1797318711015889793, "sha256": "1523852851c3ea183113ced73ff6339515411b329b60a0dbb845793fe2f78a66", "size": 188002}, "ai/tasks/index.md": {"mtime_ns": 1797318711010331446, "sha256": "4008e7513ba20b131391aa2125740894cba49020a7df52fd3073bf774b0d1877", "size": 8600}, "ai/tasks/v2.3.0-rc.3-stress-and-downstream/candidate-notes.md": {"mtime_ns": 1797319587173359113, "sha256": "71613b05d4711333f008888750bebcbbb89d9f9a4fac6a2d17f8da2870888064", "size": 10828}, "ai/tasks/v2.3.0-rc.3-stress-and-downstream/candidate-tag.txt": {"mtime_ns": 1797318693901187623, "sha256": "a8f60449f255462a1d5cd3ed6df3e74eb841641695e3494d8c26b00064b465ee", "size": 348}, "ai/tasks/v2.3.0-rc.3-stress-and-downstream/downstream-migration-checklist.md": {"mtime_ns": 1797319587174547450, "sha256": "e8290b55167d7511d0f8820053c4682f908f817d35c37d6e8d08027de57dd490", "size": 12078}}, "validation": "本地定向 12 模块 266 项：262 通过、4 平台跳过、0 失败；TaskStore／Schema／diff／隐私与 19 份手册 SHA-256 通过。独立只读内部预审 P0: 0 / P1: 0 / P2: 3，三项 P2 已修订，不替代正式 Reviewy。外层完成最终复验后提交推送。"} |
| 2026-12-15T17:03:01.522052+08:00 | checking | done | OMP：PR #249 的 Reviewy 独立审查裁决为 CLEAN（P0: 0 / P1: 0 / P2: 0 / P3: 0），远端 CI run #49488949382（https://github.com/KunoLu/640-skills/actions/runs/49488949382，attempt 2；首轮 windows-shards (2) 托管 runner 失联后经用户重跑通过）15/15 全绿；执行 B 方案单文件收尾（实际打标 v2.3.0-rc.3 与发布仍维持 blocked，须待合入后 main CI 全绿并另获用户批准）。 | {"clean_sha": "02596ed4ab3009e5d491a7e9415aff5562786635", "ci_run": "49488949382"} |
