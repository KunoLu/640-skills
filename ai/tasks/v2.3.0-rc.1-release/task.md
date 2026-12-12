---
schema_version: 1
id: v2.3.0-rc.1-release
workflow_mode: default
mode_source: user
mode_note: 用户明确指定 default；PRD v1.2 §8.3 将 PR-1.4 定为发版文档与验收留证。
status: "done"
branch: docs/v2.3.0-rc1-release
created_at: '2026-12-12T16:37:24.243383+08:00'
updated_at: "2026-12-12T18:04:52.381808+08:00"
completed_at: "2026-12-12T18:04:52.381808+08:00"
"sync_scope": ["ai/tasks/v2.3.0-rc.1-release"]
---
# PR-1.4：v2.3.0-rc.1 候选发布（T1.6）

未完整调用 `grill-with-docs`：PRD v1.2 已经两轮复审并由用户拍板，§4.2、§7 和 §8.3 已明确本次范围及验收边界。

定稿 SHA-256：`06674092657052c04e5109d0a5fee2e5c41a47ed6b18d9467cdb439d26ea18c1`。本任务按 §8.3 使用用户明确指定的 `default`，仅整理候选、核验验收证据并开 PR。

## 合入基线与 CI

| 切片 | 合入 PR | main 提交 | 已合入范围 |
|---|---|---|---|
| PR-1.1 | [#239](https://github.com/KunoLu/640-skills/pull/239) | `6edf1145c31d765cbfc522368b28b4244e81f8b0` | T1.1–T1.3：外部镜像、Overlay、受管退役与监控清理 |
| PR-1.2 | [#240](https://github.com/KunoLu/640-skills/pull/240) | `c36f184dfdccdcfec655aab299aa8a1f75773465` | T1.4–T1.5：AGENTS、内置技能手动锁与瘦身、真图与有界输出契约 |
| PR-1.3 | [#241](https://github.com/KunoLu/640-skills/pull/241) | `c87b4a8fb9fba1e9b8cf7fc1a25a1d9b51173813` | T1.5b：OMP `19.4.11+` 扩展开关与静态发现保护 |

直接核对 GitHub [main CI `48947347643`](https://github.com/KunoLu/640-skills/actions/runs/48947347643)：`push`、`headBranch=main`、`headSha=c87b4a8fb9fba1e9b8cf7fc1a25a1d9b51173813`，15/15 作业为 `success`。这是 Linux、macOS、Windows 的合入代码证据，不是本 PR 或最终打标提交的 CI。

## AC-01–AC-05

| 条件 | 实证 | 结论 |
|---|---|---|
| AC-01：四范式及内置技能无缺失 | `sbtd-workflow-onboard/SKILL.md` 与 `sbtd-workflow-onboard/templates/skills/` 保留 1 + 13 个内置；`tests/test_workflow_contracts.py` 覆盖 5 个 `book-*`、DDD/SDD/BDD/TDD 路由和 `sbtd-task/references/task-data.schema.json` 扩展字段。#239、#240 与主线 CI；隔离安装原生发现全部 14 个。 | 仓内契约与安装发现通过 |
| AC-02：AGENTS 契约无损瘦身 | #240 两份 `sbtd-workflow-onboard/templates/agents/AGENTS.*.md`：全局 6,153 字节、项目 6,500 字节。相对 #240 父提交保留 6/5 个 H1/H2 原文及顺序；`tests/test_workflow_contracts.py` 保护模式升降暂停、只读零副作用、完整 grill 后独立 DDD、project-only fallback 与 `TaskStore.current_binding()`。未运行下游 `omp-sbtd` 消费者。 | 仓内契约通过 |
| AC-03：外部同步、配额与退役 | #239 的 `sbtd-workflow-onboard/assets/external-skills/stable/{MANIFEST.json,OVERLAYS.json,THIRD_PARTY_NOTICES.md}` 记录 `2026-12-11` 精确 revision、`upstreamBaseTag`（含 `shadcn@4.24.1`）、原样/最终树指纹、Impeccable Apache-2.0 §4(b) 声明及 `shadcn` 原有 `user-invocable: false`。`catalog.schema.json`、`scripts/onboard.py` 和 `scripts/sbtd_upgrade_inventory.py` 消费同一配置契约。`ENTRYPOINT.md`、版本化 `prompts/automations/` 已移除 Caveman 监控，RTK 保留。 | CI 契约、隔离安装、模型可见清单和受管退役取证通过；已认证的显式调用和常规交谈不误触发仍未覆盖 |
| AC-04：依赖链与术语表 | #239、#240 的安装态 `grill-with-docs/SKILL.md` 引用 `grilling`、`domain-modeling`、`GLOSSARY.md`、`book-ddd-distilled-modeling`；`scripts/onboard.py` 的 `MATTPOCOCK_REQUIRED_DEPENDENCIES`、安装态 `tdd/SKILL.md` 保留 `tdd → codebase-design`。`omp render-system` 确认三个原语均在真实 OMP 的模型可见清单、纯手动技能不在清单中。 | 依赖契约与原生提示渲染通过；真实写 `GLOSSARY.md`、独立 DDD 接续及常规编码不误触发仍待已认证验收 |
| AC-05：视觉验收、拆分与有界输出 | #239、#240 的 `impeccable/SKILL.md`、`web-ui-autotest-generator/SKILL.md` 与 `maestro-mobile-e2e/SKILL.md` 要求查看真图；六个入口 `project-validation`、`web-ui-autotest-generator`、Onboard、`seo-geo`、`gherkin-bdd`、`maestro-mobile-e2e` 的细则移至 `references/` 或 Onboard `REFERENCE.md`。`tests/test_project_validation_bounded_output.py` 与契约检查覆盖短成功汇总、私有完整日志、失败摘录和保留退出码。 | CI 契约通过；真实多仓 PNG 压测归 rc.3 AC-11，本轮不执行 |

T1.5b：`sbtd-workflow-onboard/scripts/sbtd_omp_sources.py` 与 `sbtd_upgrade_hosts.py` 区分缺失继承、非空禁用叠加、显式 `[]` 重置和 `enabledExtensions` 局部重开。`tests/test_sbtd_omp_sources.py` 与 `tests/test_sbtd_upgrade_hosts.py` 覆盖单层非空白校验、上层不能掩盖下层坏值、静态分析拒绝动态来源。`sbtd-runtime/contracts/capability-matrix.json` 验收钉未改。

## 隔离宿主取证（AC-03 / AC-04）

- 本机 `omp/19.4.11` 加仓内 `onboard.py plan --action init` / `init --platform oh-my-pi --yes --json`。全部写入目标在 D7 隔离根内。外部 stable 安装事务为 `committed`，共 15 个；`omp skill list --json` 从 `agents:user` 发现 29 个受管技能。`omp render-system --no-project --no-rules` 的模型可见列表严格为 9 内置 + 6 外部；其余 5 内置 + 9 外部 `hide=true`，并核对已安装 frontmatter、catalog `manualOnly` 与 `agents/openai.yaml` 的 `allow_implicit_invocation: false`。
- `assets/retired-skill-fingerprints.json` 限定 4 个旧外部技能及精确 14 个 Caveman 名称。用真实 Onboard CLI 演练 `retiredSkills` 预览与清理：具 `SBTD-NOTICES/` 的 `ponytail-debt` 与 `caveman-evidence-review` 为正例。未确认执行退出 2；绑定新鲜 `plan_id` 后退出 0，核对私有备份字节与回执，凭匹配回执回滚成功。自装同名、修改过的发布副本、归属不明的闭集名、symlink 全部阻断并原样保留；`megacave`、`ultracave`、其他闭集外目录未列为目标、未删除。
- 隔离未引入任何模型凭据。原生 RPC `get_commands` 启动退出 1（无可用模型），没有执行模型对话。提示渲染和依赖契约不等于显式调用成功，也不证明常规编码会话中不误触发。
- 复现原生发现：在本机按 D7 新建独立 HOME 和空 Git 工作区。在 `env -i` 下显式设置 `PATH`、`REPO`（源码仓绝对路径）、隔离 `HOME`、`TMPDIR`、XDG 目录、`PI_CODING_AGENT_DIR` 和 `CODEX_HOME`（指向隔离根下的 `codex` 目录）。在空 Git 工作区运行 `python3 -B "$REPO/sbtd-workflow-onboard/scripts/onboard.py" plan --action init --platform oh-my-pi --global-skills-dir "$HOME/.agents/skills" --global-agents-path "$CODEX_HOME/AGENTS.md" --json`，核对目标后运行 `python3 -B "$REPO/sbtd-workflow-onboard/scripts/onboard.py" init --platform oh-my-pi --global-skills-dir "$HOME/.agents/skills" --global-agents-path "$CODEX_HOME/AGENTS.md" --yes --json`。再运行 `omp skill list --json` 和 `omp render-system --no-project --no-rules`，核对模型可见清单。
- 后续已认证验收另行授权，只在独立配置域用 `omp login` 官方流程，不复制既有凭据。进空测试仓运行 `omp --session-dir "$TMPDIR/omp-sessions" --approval-mode always-ask`，显式输入 `/skill:grill-with-docs`；留存实际多轮委派、`GLOSSARY.md` 写入和独立 DDD 结论。另开一轮普通编码会话核对没有调用纯手动技能；以真实会话事件和文件变化取证，不用模型自报代替。

私有证据：`$HOME/TEMP/v2.3.0-rc1-pr14/pr14-isolated-omp.{txt,md}` 与 `pr14-validation.{txt,md}`。原生日志、隔离配置和回执不进入 Git。

## 提审与发布边界

[双语正文](candidate-notes.md)及[标签指针](candidate-tag.txt)只作候选。双语 CHANGELOG 保留未发布标记。两份 README、Onboard `SKILL.md`／`REFERENCE.md`、`docs/assets/` 与版本化 automation prompt 已核对；19 个外部技能是对 `v2.2.0` 稳定标签的描述，不改稳定安装指引。

提审保持 `checking`、`completed_at: null`。Reviewy `CLEAN` 与精确 PR HEAD CI 齐备后，B 方案仅改本 `task.md` 的状态、时间并追加 `clean_sha`／`ci_run` 收尾事件；限定 diff 及收尾提交 CI 另验。本次不合并、不打 tag、不创建 Release、不触碰 rc.2／rc.3 范围。最终打标 SHA 与其 CI 须在 PR-1.4 合入后填实，并另行授权发布。

## 状态事件

| at | from | to | reason | evidence |
|---|---|---|---|---|
| 2026-12-12T16:39:42.237672+08:00 | planned | in-progress | OpenBot：开始 PR-1.4 隔离取证与候选文档 | {"changed_files": [], "evidence_files": [], "sync_files": {}, "validation": "PRD 指纹、远端 main SHA 及 CI 15/15 已核对。"} |
| 2026-12-12T16:47:45.276561+08:00 | in-progress | in-progress | OpenBot：完成 PR-1.4 隔离取证与候选文档 | {"changed_files": ["CHANGELOG.md", "CHANGELOG.zh.md", "ai/tasks/index.md", "ai/tasks/v2.3.0-rc.1-release/candidate-notes.md", "ai/tasks/v2.3.0-rc.1-release/candidate-tag.txt"], "evidence_files": [], "sync_files": {"CHANGELOG.md": {"mtime_ns": 1797064871640212743, "sha256": "fb3fd260e213b622bd95101e943402f9482681090fa1dccd4b1178827d709ccf", "size": 223554}, "CHANGELOG.zh.md": {"mtime_ns": 1797064871645734544, "sha256": "0c9275f2014f785cec63fa73e1ba163d2d293d3089b895eb95f435be202f4512", "size": 184178}, "ai/tasks/index.md": {"mtime_ns": 1797064644287455195, "sha256": "b09a0c7acd840a64057e81a97c7bbb01b7e0f7bb04c912df795d0b3657b6fd10", "size": 8103}, "ai/tasks/v2.3.0-rc.1-release/candidate-notes.md": {"mtime_ns": 1797065140675419553, "sha256": "3944ac59224f49fd13784e9a2b09bdbed67843ca2fc883f12689a409f0523671", "size": 7621}, "ai/tasks/v2.3.0-rc.1-release/candidate-tag.txt": {"mtime_ns": 1797064929764376840, "sha256": "f650a169cd43f8c51e017b23bdf879bc5743d834a855c8f7429fc001b71b98f3", "size": 317}}, "validation": "三笔合入及主线 CI 15/15 已核对。隔离安装 29 个，原生可见 15 个，退役确认／备份／回执／回滚及保留负例通过。AC-03／04 已认证对话未覆盖。双语候选齐备，等待提审前定向检查。"} |
| 2026-12-12T16:48:19.705627+08:00 | in-progress | checking | OpenBot：冻结候选，进入 PR-1.4 提审检查 | 仅文档与任务元数据；定向检查后推送提审。等 Reviewy CLEAN 与精确 PR HEAD CI 后单文件 B 方案收尾；不授权发布。 |
| 2026-12-12T16:51:43.805534+08:00 | checking | checking | OpenBot：完成 提审检查发现的双语条目修正 | {"changed_files": ["ai/tasks/v2.3.0-rc.1-release/candidate-notes.md"], "evidence_files": [], "sync_files": {"CHANGELOG.md": {"mtime_ns": 1797064871640212743, "sha256": "fb3fd260e213b622bd95101e943402f9482681090fa1dccd4b1178827d709ccf", "size": 223554}, "CHANGELOG.zh.md": {"mtime_ns": 1797064871645734544, "sha256": "0c9275f2014f785cec63fa73e1ba163d2d293d3089b895eb95f435be202f4512", "size": 184178}, "ai/tasks/index.md": {"mtime_ns": 1797064644287455195, "sha256": "b09a0c7acd840a64057e81a97c7bbb01b7e0f7bb04c912df795d0b3657b6fd10", "size": 8103}, "ai/tasks/v2.3.0-rc.1-release/candidate-notes.md": {"mtime_ns": 1797065459757008843, "sha256": "0f17a9675bbcc760a649e34db597cc48328810a43898907d92cc6cf333743ba9", "size": 7850}, "ai/tasks/v2.3.0-rc.1-release/candidate-tag.txt": {"mtime_ns": 1797064929764376840, "sha256": "f650a169cd43f8c51e017b23bdf879bc5743d834a855c8f7429fc001b71b98f3", "size": 317}}, "validation": "首轮原生 unittest 96 项、1 跳过，无失败。候选结构校验检出中文少一条，已补齐 AGENTS／Playwright 对应项；下一步复跑。"} |
| 2026-12-12T17:13:05.249843+08:00 | checking | checking | OMP：开始 修正 PR #242 的两项 Reviewy P2 | {"changed_files": [], "evidence_files": [], "sync_files": {"CHANGELOG.md": {"mtime_ns": 1797064871640212743, "sha256": "fb3fd260e213b622bd95101e943402f9482681090fa1dccd4b1178827d709ccf", "size": 223554}, "CHANGELOG.zh.md": {"mtime_ns": 1797064871645734544, "sha256": "0c9275f2014f785cec63fa73e1ba163d2d293d3089b895eb95f435be202f4512", "size": 184178}, "ai/tasks/index.md": {"mtime_ns": 1797064644287455195, "sha256": "b09a0c7acd840a64057e81a97c7bbb01b7e0f7bb04c912df795d0b3657b6fd10", "size": 8103}, "ai/tasks/v2.3.0-rc.1-release/candidate-notes.md": {"mtime_ns": 1797065459757008843, "sha256": "0f17a9675bbcc760a649e34db597cc48328810a43898907d92cc6cf333743ba9", "size": 7850}, "ai/tasks/v2.3.0-rc.1-release/candidate-tag.txt": {"mtime_ns": 1797064929764376840, "sha256": "f650a169cd43f8c51e017b23bdf879bc5743d834a855c8f7429fc001b71b98f3", "size": 317}}, "validation": "已核对候选模板、隔离探针和任务分支；本轮仅改候选说明与任务记录，保持 checking。"} |
| 2026-12-12T17:13:58.788545+08:00 | checking | checking | OMP：完成 修正 PR #242 的两项 Reviewy P2 | {"changed_files": ["ai/tasks/v2.3.0-rc.1-release/candidate-notes.md", "ai/tasks/v2.3.0-rc.1-release/task.md"], "evidence_files": [], "sync_files": {"CHANGELOG.md": {"mtime_ns": 1797064871640212743, "sha256": "fb3fd260e213b622bd95101e943402f9482681090fa1dccd4b1178827d709ccf", "size": 223554}, "CHANGELOG.zh.md": {"mtime_ns": 1797064871645734544, "sha256": "0c9275f2014f785cec63fa73e1ba163d2d293d3089b895eb95f435be202f4512", "size": 184178}, "ai/tasks/index.md": {"mtime_ns": 1797064644287455195, "sha256": "b09a0c7acd840a64057e81a97c7bbb01b7e0f7bb04c912df795d0b3657b6fd10", "size": 8103}, "ai/tasks/v2.3.0-rc.1-release/candidate-notes.md": {"mtime_ns": 1797066803025583316, "sha256": "3e1af02b8a8b1257a056039f4a85e07c83e70596e7679d10880e043af5bde49e", "size": 8016}, "ai/tasks/v2.3.0-rc.1-release/candidate-tag.txt": {"mtime_ns": 1797064929764376840, "sha256": "f650a169cd43f8c51e017b23bdf879bc5743d834a855c8f7429fc001b71b98f3", "size": 317}}, "validation": "候选字段及双语链接按发布模板和指定标签修正；plan／init 的隔离路径与探针记录对齐。刷新文件指纹；正式本地校验另存原生报告。"} |
| 2026-12-12T18:04:52.381808+08:00 | checking | done | OMP：PR #242 Reviewy CLEAN 且 CI Run 48956809586 15/15 success，执行 B 方案单文件收尾 | {"clean_sha": "0298022e5d2ca3365c6863301550f305f0f95c73", "ci_run": "48956809586"} |
