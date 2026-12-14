---
schema_version: 1
id: v2.3.0-rc.2-release-acceptance
workflow_mode: strict
mode_source: user
mode_note: 用户明确指定 strict；仅汇总 T2.6、编制候选材料并推送任务分支。
status: "done"
branch: docs/v2.3.0-rc2-release-acceptance
created_at: '2026-12-14T19:45:03+08:00'
updated_at: "2026-12-14T22:06:36.477490+08:00"
completed_at: "2026-12-14T22:06:36.477490+08:00"
"sync_scope": ["ai/tasks/v2.3.0-rc.2-release-acceptance"]
"blocked_reason": null
---
# PR-2.4：v2.3.0-rc.2 验收汇总与候选发布文档（T2.6）

PRD v1.3 定稿 SHA-256：`d1840859da731b6bc4a473c1839ad5a7785c6aa47d4818f706eccd3bc076df79`。按 §8.3，PRD 已经两轮复审冻结，验收范围清楚。未完整调用 `grill-with-docs`，不触发 post-grill DDD。OMP 入口按后续已批准的方案 1A 和 [Home Repo 契约](../../../sbtd-workflow-onboard/templates/skills/home/references/home-repo-spec.md) 核验。

## Book Gate Plan

| 门禁 | 客观触发与通过条件 | 阶段 | 状态 |
|---|---|---|---|
| `book-ddd-distilled-modeling` | 无领域歧义，未执行完整 grill；不改术语或领域边界 | 范围确认 | `not-required` |
| `book-ddia-data-design` | 不改数据模型、持久化协议、迁移或恢复机制；任务记录使用既有契约 | 范围确认 | `not-required` |
| `book-legacy-change-safety` | 不改既有行为；#246 的历史修复证据只读引用 | 范围确认 | `not-required` |
| `book-refactoring-pass` | 不编辑生产代码或测试 | 范围确认 | `not-required` |
| `book-release-readiness` | 用户明确要求；分开判定候选文档提审与发布，缺实机或最终 CI 不放行 | 本地验证后；独立复核校验结论和发布边界 | `blocked`（实际发布）；仅候选文档可提审 |
| 独立只读复核 | 核对双语同义、证据归属、权限与发布边界、任务收尾限制；不替代正式 Reviewy | 本地验证后 | `passed`（候选文档） |

Strict 范围：沿用现有 Markdown 验收场景与契约测试；不新增 `.feature`，不改变运行行为，不引入新测试资产或执行 Web／移动 UI gate。历史全量与本轮定向验证分开，不重跑在线登录。

## 合入基线与 CI

| 切片 | 已合入 PR | main SHA | 范围 |
|---|---|---|---|
| PR-2.1 | [#243](https://github.com/KunoLu/640-skills/pull/243) | `149797d0f942646fa801647d2f884400a6a9ff71` | Antigravity 接入、D6-A 五端全局规则和显式 `/home` 联邦豁免 |
| PR-2.2 | [#244](https://github.com/KunoLu/640-skills/pull/244) | `4b560686eb1567426f96902de76272e5bd7cb830` | Home Repo 核心、契约与模板、三层寻址、锁与审批 |
| PR-2.3 | [#245](https://github.com/KunoLu/640-skills/pull/245) | `5e41dda359987d7b6f9b9958590408ae0605bcbf` | 纯手动 `home` 安装接线、方案 1A + 预留 `omp-command` |
| T2.6 前置修复 | [#246](https://github.com/KunoLu/640-skills/pull/246) | `219a3216c9fe30042b9161dd3d0d0ce60292bb69` | 四项缺陷修复与已观测的宿主访问边界 |

- [#246 终版 PR CI `49271604553`](https://github.com/KunoLu/640-skills/actions/runs/49271604553) 为 `completed/success`，Linux、macOS、Windows 共 15/15 作业通过，实际 `headSha=dec0955056b6ab22737006cebd6073c1bcc9c28f`。该提交与合入主线 `219a3216` 的 Git 树同为 `ec8945b7767c8f3d8b60d37c244384a4315058fe`，但 CI 不属于同一个 SHA 或事件。
- `2026-12-14T19:46:01+08:00` 实查 [main push CI `49277950729`](https://github.com/KunoLu/640-skills/actions/runs/49277950729)：`headBranch=main`，`headSha=219a3216c9fe30042b9161dd3d0d0ce60292bb69`，`status=queued`，无最终结论。当时返回的 12 个作业中 2 个 `success`，不是最终作业数或全通过。
- PR-2.4 合入后，实际候选提交和对应 CI 尚须补录；以上两个 run 都不是最终候选提交的 CI。

## AC-06、AC-06b、AC-07、AC-08、AC-09 证据矩阵

| 条件 | 修复前：`5e41dda359987d7b6f9b9958590408ae0605bcbf` 三端实测 | 修复后：#246 隔离定点复验与 `219a3216` 合入树 CI | 核验结论 |
|---|---|---|---|
| **AC-06**：原生发现、普通会话不误触发、显式入口 | **Codex `0.177.0`**：安装 15 个内置技能；原生发现两个启用的 `home`。普通请求输入未暴露给模型自动选用；指定路径能注入，纯文本 `$home` 未注入，认证失败，已认证显式执行未证。**OMP `19.4.11`**：唯一 `home`、`hide=true`，原生 `/skill:home <args>` 保留引号；已安装脚本独立执行成功，普通提示与显式展开为原生／回环证据，非真实模型。**agy `1.5.30`**：单落 `~/.gemini/config/skills/`，遮蔽告警只读，不走 npm、不改 MCP。登录态 ACP 不递归索引嵌套入口，唯一 `home`；常规和多仓提问未触发，显式 `/home status` 执行退出 0；同名 `/grill-me` 由系统命令优先。 | `skills-final`：已部署 Onboard 隐藏嵌套入口；独立安装保留；隔离 Codex `0.177.4` 原生发现唯一 `home`，没有模型回合。`python39-final`：系统 Python `3.9.6` 的根引导和 Bash dry-run 通过。安装、路由和遮蔽契约由 #246 CI 复验。 | 四项修复中的发现与引导分项通过；AGY 已有已认证 CLI 样本。未额外为 OMP／Codex 登录，真实模型普通／显式会话仍未验证。未独立实测 Antigravity App 界面。 |
| **AC-06b**：五端 D6-A 磁盘落位与会话加载 | **Codex**：实体规则、`CODEX_HOME` 来源、`AGENTS.override.md` 遮蔽与新会话来源、匹配回执恢复。**OMP**：实体落位、来源、保守 `--yes`、回执与渲染哨兵；显式目标仍受未选 Gemini 路径探测影响，未证真实模型遵循。**agy**：实体落位、只读重复告警、私有 vault 与回滚；隔离缺登录阶段未证加载，在线新会话哨兵对照补证。 | `seatbelt-final`：在未选 Gemini 元数据被拒时显式计划仍成功，7 个受保护目标仍拒绝且零写入。`test_onboard_global_agents.py` 等契约覆盖选定目标、来源、同字节跳过、确认与多文件回执恢复（含原缺失、部分失败、软链父目录防护）、未安装宿主不建根、`init-projects` 零全局触碰及只读告警。 | 修复与五端落位契约通过；证据分别证明磁盘／新会话指令加载，不等于五端已认证模型遵循。 |
| **AC-07**：子仓规则、只读 `launch` 与实际访问权限 | `nested` 分别有 Codex 原生沙箱脚本、OMP 原生工具回环和 AGY 夹具读写／规则证据。**Codex**：`workspace-write` 拒绝未授权外写，不隔离外读；额外可写根实测成功，真实 `--add-dir` 模型回合仍受认证阻塞。**OMP**：`--add-dir` 仅提供工作区上下文，实测原生工具仍可读未登记外部路径，不是文件访问控制。**agy**：在线终端沙箱允许 Home 和 `--add-dir` 登记的目录；未登记外部路径读、写均 `Operation not permitted`（退出 `1`）。默认和 `--mode auto` 的内置 `read_file`／`write_file` 均不走该终端沙箱；不能视为整场会话的访问边界。 | `alias-final`：`launch antigravity` 与 `launch agy` 的 JSON 逐字节一致。既有 CI 契约验证 `launch` 不启动、不写盘；五端都列启动期 `--add-dir`，并报告外部 Git common-dir 风险。仅 Antigravity 与 Claude Code 提示交互期 `/add-dir`。修复阶段没有在线重测。 | 宿主能力差异与别名修复已核验；不把原 PRD 对各端的外读拒绝概括为通过，也不把回环或原生脚本写成真实模型遵循。 |
| **AC-08**：寻址、锁、隐私与恢复 | AGY 隔离 Home 验证 `parent --context --peer` 与 `SBTD_HOME_REGISTRY` 覆写；OMP／Codex 的隔离外仓夹具验证启动建议读取登记路径。其余子项以自动化为准。 | `test_home_repo.py` 与 #246 CI 覆盖环境覆写、逻辑／物理祖先、注册表、nested／软链／pointer-only／linked worktree 归一化；精确路径先于 remote，多 Home 同优先级歧义阻断，成员归属先于 context／peer；分列 `active_checkout`／`registered_main_path`；team 隐藏绝对路径、Windows 路径别名、锁及并发交接不覆盖、中断可续接。 | 通过 CI 契约；不宣称跨端人工重跑全部组合。 |
| **AC-09**：双向 Git 零污染、合规与隔离 | 隔离 AGY Home 的子仓及其规则、Home 无 `GEMINI.md` 与标准 Markdown 链接有留证。OMP／Codex 检查 `launch` 前后 Home 与登记路径未被命令改写。 | `test_home_repo.py`、工作流契约和 #246 CI 覆盖 Home Git 不列子仓、私有 overrides、handoffs 或锁（非 Git Home 静态检查）；不写既有子仓或 `.git/info/exclude`；不生成 `GEMINI.md` 或使用 `@[label](path)`；检查 `LICENSE`／`NOTICE`、身份来源与子仓 `TaskStore` 分支绑定不受 Home 影响。 | 通过 CI 契约；未把静态资产核验当作宿主实测。 |

- **OMP 方案 1A + 预留 `omp-command`**：只用原生 `/skill:home <args>`，不分发或写入 Markdown wrapper、不注册 `omp-command`，只保留 schema 类型。本机本轮 `omp --version` 为 `omp/19.6.1`，不同于阶段一的 `omp/19.4.11`；仅查版本，未重跑宿主验收。`sbtd-runtime/contracts/capability-matrix.json` 验收钉不变。
- **Claude Code、Kimi Code：`pending-real-host-smoke`（分别适用）。** 本机未安装；五端 CI 契约全绿允许明确标注这一状态，不证明真实发现、规则加载或沙箱。
- **D6-A 目标**：Codex `$CODEX_HOME/AGENTS.md`、OMP `<active_omp_agent_dir>/AGENTS.md`、Antigravity `~/.gemini/config/AGENTS.md`、Claude `${CLAUDE_CONFIG_DIR:-~/.claude}/CLAUDE.md`、Kimi `$KIMI_CODE_HOME/AGENTS.md`。非交互 `--yes` 不隐式覆写其他宿主的自定义规则；跨宿主覆写须 `--sync-detected-hosts` 或交互确认。AGY 的技能遮蔽告警覆盖更高优先级的 `~/.gemini/antigravity-cli/skills/` 和 `~/.gemini/skills/`，不做跨目录双写。
- **证据级别**：阶段一是真实 CLI 与隔离环境，其中 AGY 在线补充实际完成 10 场新会话、22 次推理。OMP 回环是诊断，Codex 原生输入构建和沙箱不是认证模型链路。#246 的定点和 macOS 预提交报告对应修复工作树（1225 项去重，1179 通过、46 跳过）；原件不绑定 `219a3216`。该合入树对应的另行证据是同树 #246 的精确 PR-head CI。后续三个跨平台测试夹具的修正记录于 `ci-fix-linux-win`，不是新增宿主能力。

私有历史配对：`$HOME/TEMP/` 下 `v2.3.0-rc2-t26-codex/evidence/AC-06{,b}` 与 `AC-07`，`v2.3.0-rc2-t26-omp/run.QoQJ6DeC/{summary,ac06-omp,ac06b-omp,ac07-omp}`，`v2.3.0-rc2-t26-agy/{evidence/summary,evidence-live/summary-live}`，`v2.3.0-rc2-t26-fix/run.J1EZdx35/{summary-final,seatbelt-final,skills-final,python39-final,alias-final,ci-macos-final,ci-fix-linux-win}`（每个 stem 对应原生 `.txt` 与同名中文 `.md`）。原件只读，不进 Git。

## Release Readiness Review

- **Status: `blocked`（实际发布）。** #246 的隔离修复和精确 PR-head CI 通过。本轮的文档、工作流、TaskStore 和 Home Repo 定向检查已通过；仅允许把候选文档提交到分支提审，不授权开放 PR、部署或发布。
- **生产路径与受影响范围：** Antigravity 原生目录接入、五端全局规则及显式 Home Repo 的安装和恢复。主要失败模式是目标遮蔽、越过选定宿主改写、将目录提示误作权限边界，以及升级后错误加载嵌套技能。预览和显式批准、只读告警、匹配回执和真实访问边界披露是保护措施。
- **容量与可观测性：** 无新增常驻服务、队列、容量或重试门禁。使用原生退出码、计划中的目标和来源、遮蔽与冲突告警、私有原生日志及回执排查；不复制凭据或向 Git 公开原始日志。
- **部署与恢复：** 继续使用稳定 `v2.2.0` 安装指引。不自动写入现有宿主。另行授权变更前先预览；使用匹配回执及私有 vault 恢复，不把 `reset` 当备份，不自动清理未知文件。Home 中断只有原目标、来源、现场及新批准均可核对才续接。
- **必需验证与剩余风险：** OMP／Codex 已认证普通及显式会话仍缺证，AGY 已认证实测限 CLI，未形成独立 App 界面证据。不能把宿主的能力差异写成 PRD 的统一读取隔离已经满足。Claude Code、Kimi Code 的 `pending-real-host-smoke` 属于 PRD 允许的兼容端缺口，不适用于三主力端。基线 main push run 尚无最终结论；最终候选 main SHA 及对应 CI 未取得。无证据豁免，不推定发布批准。

**独立只读复核**：`RC2EvidenceReview` 核对证据版本、授权和发布区分，发现 AC-07 未准确写出五端启动参数及通用 Git common-dir 告警；已修正并经该复核者确认收敛。`RC2BilingualReview` 逐项核对双语正文、CHANGELOG、指针和索引，确认可提审、不可发布；提醒草拟期间不得宣称 `checking`。任务先保持 `in-progress`，本地验证和复核后凭状态事件进入 `checking`，不进入 `done`。两次复核均不重新执行宿主验收、查询 CI 或代替 Reviewy。

本轮配对原生输出与中文汇总、历史原件摘要校验及只读复核记录留在 `$HOME/TEMP/v2.3.0-rc2-pr24/`（`0700`），见 `pr24-validation.{txt,md}` 与 `pr24-review.{txt,md}`。

## 提审与发布边界

[双语候选正文](candidate-notes.md)与[标注标签候选指针](candidate-tag.txt)仅用于提审。`v2.2.0` 仍是最新稳定版；双语 CHANGELOG 的 rc.2 保留未发布。两份 README 已覆盖现有范围和稳定安装目标，不改；版本化 automation prompt 的监控范围与契约不变，不改；不接触 live automation。

本地验证和复核结束后，从 `in-progress` 进入 `checking` 提审；`completed_at` 仍为 null。以后取得 Reviewy `CLEAN` 与精确 PR HEAD 绿灯 CI，B 方案只变更 `task.md` 的 `status`／`updated_at`／`completed_at`，并追加单一事件，证据仅 `clean_sha`／`ci_run`。另核验收尾提交和 CI。合入后另核最终 40 位 main SHA 与其 CI，填入候选正文及标签指针。实际发布仍须满足三主力端硬门禁并另获批准。本轮不创建 PR、不合并、不打标、不发布。

## 状态事件

| at | from | to | reason | evidence |
|---|---|---|---|---|
| 2026-12-14T19:50:33.053659+08:00 | planned | in-progress | OMP：开始 PR-2.4 阶段二候选文档、隔离验证与独立复核 | {"changed_files": ["ai/tasks/index.md", "CHANGELOG.md", "CHANGELOG.zh.md"], "evidence_files": [], "sync_files": {"CHANGELOG.md": {"mtime_ns": 1797248974502942135, "sha256": "8428b77f7786321bc1811cf41f62d34b1456defed36361944f645f058c49d5ca", "size": 226531}, "CHANGELOG.zh.md": {"mtime_ns": 1797248974506246486, "sha256": "fa54fc52017cb11013cdeeb0047f45c4e80bc4e11ebcbc01b2c3c88523230694", "size": 186729}, "ai/tasks/index.md": {"mtime_ns": 1797248974502160255, "sha256": "76e0667e5ccb1db1ddc3346394dfef167467d23ae189c3344edfd2d95b4ed672", "size": 8458}, "ai/tasks/v2.3.0-rc.2-release-acceptance/candidate-notes.md": {"mtime_ns": 1797248947402075866, "sha256": "812a3f5e623037c21d3bc21eb13f521c2cc32413fc654c7edc301b5106c5c940", "size": 10791}, "ai/tasks/v2.3.0-rc.2-release-acceptance/candidate-tag.txt": {"mtime_ns": 1797248947426175042, "sha256": "b8d7d1127b35ba4f9614e7aebbe6399cb0e72babbde15624a07a485f6559aabe", "size": 349}}, "validation": "已核对干净 main、远端基线和冻结 PRD 指纹；仅文档，外部证据只读。"} |
| 2026-12-14T19:58:00.368945+08:00 | in-progress | in-progress | OMP：完成 PR-2.4 阶段二候选文档、隔离验证与独立复核 | {"changed_files": ["CHANGELOG.md", "CHANGELOG.zh.md", "ai/tasks/index.md", "ai/tasks/v2.3.0-rc.2-release-acceptance/candidate-notes.md", "ai/tasks/v2.3.0-rc.2-release-acceptance/candidate-tag.txt", "ai/tasks/v2.3.0-rc.2-release-acceptance/task.md"], "evidence_files": [], "sync_files": {"CHANGELOG.md": {"mtime_ns": 1797248974502942135, "sha256": "8428b77f7786321bc1811cf41f62d34b1456defed36361944f645f058c49d5ca", "size": 226531}, "CHANGELOG.zh.md": {"mtime_ns": 1797248974506246486, "sha256": "fa54fc52017cb11013cdeeb0047f45c4e80bc4e11ebcbc01b2c3c88523230694", "size": 186729}, "ai/tasks/index.md": {"mtime_ns": 1797248974502160255, "sha256": "76e0667e5ccb1db1ddc3346394dfef167467d23ae189c3344edfd2d95b4ed672", "size": 8458}, "ai/tasks/v2.3.0-rc.2-release-acceptance/candidate-notes.md": {"mtime_ns": 1797249246888379900, "sha256": "3045d3e758e64c2f52dc0fd412890f6df53401452f3d1d2747f4d6e04f3df2d0", "size": 11041}, "ai/tasks/v2.3.0-rc.2-release-acceptance/candidate-tag.txt": {"mtime_ns": 1797248947426175042, "sha256": "b8d7d1127b35ba4f9614e7aebbe6399cb0e72babbde15624a07a485f6559aabe", "size": 349}}, "validation": "本地计划范围首轮 88 通过、1 跳过、0 失败；独立证据复核确认 AC-07 文案修正，双语复核确认可提审；实际发布仍阻断。"} |
| 2026-12-14T19:58:34.559280+08:00 | in-progress | checking | OMP：进入 checking，仅提交并推送候选文档分支 | {"changed_files": ["CHANGELOG.md", "CHANGELOG.zh.md", "ai/tasks/index.md", "ai/tasks/v2.3.0-rc.2-release-acceptance/candidate-notes.md", "ai/tasks/v2.3.0-rc.2-release-acceptance/candidate-tag.txt", "ai/tasks/v2.3.0-rc.2-release-acceptance/task.md"], "evidence_files": [], "sync_files": {"CHANGELOG.md": {"mtime_ns": 1797248974502942135, "sha256": "8428b77f7786321bc1811cf41f62d34b1456defed36361944f645f058c49d5ca", "size": 226531}, "CHANGELOG.zh.md": {"mtime_ns": 1797248974506246486, "sha256": "fa54fc52017cb11013cdeeb0047f45c4e80bc4e11ebcbc01b2c3c88523230694", "size": 186729}, "ai/tasks/index.md": {"mtime_ns": 1797248974502160255, "sha256": "76e0667e5ccb1db1ddc3346394dfef167467d23ae189c3344edfd2d95b4ed672", "size": 8458}, "ai/tasks/v2.3.0-rc.2-release-acceptance/candidate-notes.md": {"mtime_ns": 1797249246888379900, "sha256": "3045d3e758e64c2f52dc0fd412890f6df53401452f3d1d2747f4d6e04f3df2d0", "size": 11041}, "ai/tasks/v2.3.0-rc.2-release-acceptance/candidate-tag.txt": {"mtime_ns": 1797248947426175042, "sha256": "b8d7d1127b35ba4f9614e7aebbe6399cb0e72babbde15624a07a485f6559aabe", "size": 349}}, "validation": "进入提审 checking；最终候选状态与 B 方案白名单另行本地复验，不是 Reviewy 或正式 PR CI。"} |
| 2026-12-14T22:06:36.477490+08:00 | checking | done | OMP：PR #247 Reviewy 裁决 CLEAN，CI Run 49282083357 15/15 通过，执行 B 方案单文件收尾 | {"clean_sha": "da7c43c606c7577d2138afe8ed006009d9492b03", "ci_run": "49282083357"} |
