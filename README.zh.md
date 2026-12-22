<div align="center">

# SBTD Workflow

**面向循证开发的 Agent 规则、Skills 与环境初始化工具。**

[![内置技能](https://img.shields.io/badge/bundled_skills-15-7c3aed?style=flat-square)](#skills) [![外部技能](https://img.shields.io/badge/external_skills-15-0d9488?style=flat-square)](#external-skills) [![许可证](https://img.shields.io/badge/license-Apache_2.0-blue?style=flat-square)](LICENSE)

[English](README.md) · **简体中文**

[安装](#install) · [使用与提示词](#usage) · [工作流](#workflow) · [技能目录](#skills) · [详细参考](#reference)

</div>

SBTD 将**规格、行为、测试与领域语言**连接起来。Coding Agent 负责执行，工作流负责把范围、授权和验证说清楚。

本仓库是**配置与 Skill 的摘录／同步源**，不是真实业务应用。Onboard 支持 Codex、Oh My Pi（OMP）、Antigravity、Claude Code 与 Kimi。安装器支持不代表各宿主以相同方式加载文件。

> **正式版：[v2.3.0](https://github.com/KunoLu/640-skills/releases/tag/v2.3.0)。** 目录包含 15 个内置和 15 个外部技能；其中 9 个内置、6 个外部可自动路由，合计 15 个。详见[中文变更日志](CHANGELOG.zh.md)或[英文版](CHANGELOG.md)。
>
> **从 v2.2.0 升级？** v2.3.0 将 [rc.3](https://github.com/KunoLu/640-skills/releases/tag/v2.3.0-rc.3) 晋升为正式版，不改变其运行时。请先查看明确的[升级计划](#onboard-prompts)，另行[预览受管技能退役](sbtd-workflow-onboard/REFERENCE.md#retired-skills)。发布不会更新或清理既有安装。

| [首次安装](#install) | [已经安装](#onboard-prompts) | [开始任务](#task-prompts) |
|---|---|---|
| 先安装 Onboard，再审阅初始化范围 | 检查、升级或追加项目 | 选择执行模式，复制任务提示词 |

<a id="install"></a>
## 安装：先让 Agent 帮你处理

### 1. 只安装 Onboard Skill

将下面的提示词交给 Coding Agent；需要时替换目标 Agent：

```text
请从 KunoLu/640-skills 的 v2.3.0 tag 只安装 sbtd-workflow-onboard，
目标是 Codex 用户级全局 Skills 目录，不是当前项目。
先解析并确认该 revision 存在；不得静默替换为 main 或 v1 包。
使用官方 skills CLI 复制整个目录，报告实际来源与目标路径。
暂不执行 init/reset、不安装其他工具，也不修改 AGENTS/MCP 配置。
```

偏好终端操作？在已有 Node/npm 的环境中，使用[官方 Skills CLI](https://github.com/vercel-labs/skills)：

```bash
npx --yes skills@latest add 'KunoLu/640-skills#v2.3.0' \
  --skill sbtd-workflow-onboard --global --agent codex --yes --copy
npx skills list --global --agent codex
```

此命令用于标签发布后的全新安装。如果 Codex 或 OMP 仍依赖已安装 Skill 中的 Graft 启动器，请保留原件，按 [Graft 退役说明](#graft-retirement)处理后再替换。

`skills@latest` 选择的是 CLI 版本，**不是 Skill 发布版本**。未固定 ref 的仓库源读取默认分支，而非最新 tag。用 `'KunoLu/640-skills#<reviewed-ref>'` 固定来源，用 `--skill sbtd-workflow-onboard` 选择技能。使用已存在的 v2 tag 或已审阅 commit，并遵循该 revision 的文档。**不要将历史 v1 包与下文 v2 初始化提示词混用**：旧版初始化可能安装或调用已退役的 Trellis／GitNexus 工作流。已有 v1 数据应使用下方迁移提示词，不用 init/reset 代替。

**安装入口 Skill 不等于完成初始化。** 这一步只复制自包含的 Onboard 包，不运行 `onboard.py`、不安装其他 Skills 或 Python 依赖、不配置 MCP，也不初始化项目。应定位实际安装目录，不猜测 HOME 下的路径。为 OMP 或其他宿主安装时，先确认 Skills CLI 支持的 Agent 标识和发现路径，不要假设它与 Onboard 的 platform 名称相同。

Onboard 安装时会让已安装 Onboard 包内的内置与 stable 技能入口不被宿主扫描，独立技能仍使用 `SKILL.md`。第三方工具原样复制的引导包在初始化前可能暴露嵌套入口；请从该副本运行 `init`，或通过已审阅的升级替换另一处旧安装。

### 2. 审阅计划，再初始化明确选择的项目

```text
请使用 sbtd-workflow-onboard 初始化 /abs/project-one,/abs/project-two。
目标平台是 codex；这些是我明确要初始化、且已存在的项目绝对路径，
两个项目都安装项目级 AGENTS.md。先检查已安装包所需的 Python 依赖，
输出 plan --json，列出全局 Skills、全局 AGENTS、宿主和 MCP 的实际目标。
安装缺失前置条件或应用计划前先询问。经我批准后执行 init，
逐项目报告实际写入、备份、跳过的检查与剩余操作。
```

OMP 选 `omp`，Antigravity 选 `agy`。多个项目路径用英文逗号分隔。正常初始化会把 bundled 与 required external Skills 安装到全局目录；可选工具仍须单独确认。

Onboard 的契约、状态与迁移校验需要 **Python 3.10+** 和声明依赖。审阅并授权依赖安装后，使用实际执行已安装副本的解释器运行：

```bash
python -m pip install -r /path/to/installed/sbtd-workflow-onboard/requirements.txt
```

> **先看清写入范围。** `init` 或 `reset` 前先启动或初始化所选宿主。即使 CLI 可用，Onboard 仍要求原生配置根已存在。Antigravity 只有 App、有 `~/.gemini/config/` 即可；默认 Skill 目标为 `~/.gemini/config/skills/`。Onboard 不经 npm 安装 `agy`，也不写它的 MCP 配置。需要零全局写入时用 project-only。

[五端全局规则计划（D6-A）](sbtd-workflow-onboard/REFERENCE.md#global-rules)列出原生目标、路径来源及可能的加载冲突，不为缺失宿主创建配置根。`--yes` 不弹出跨宿主同步确认，也不创建其他宿主缺失的规则或覆盖其自定义规则。须加 `--sync-detected-hosts`，或在交互运行中单独批准。显式选择平台时，Skill 目录依次取 `--global-skills-dir`、`$AGENT_SKILLS_DIR`、所选平台默认目录。

`--global-agents-path` 独占规则文件，不授权新的 Skill 目标。Onboard 跳过同字节文件，拒绝规则路径上的链接和无法安全重放的权限，并在私有 vault 保存原件。用回执和 `rollback-global-agents --receipt <path> --yes` 恢复有写入证明且未漂移的文件。

[Bootstrap 说明](sbtd-workflow-onboard/REFERENCE.md#official-skills-cli-bootstrap) · [初始化契约](sbtd-workflow-onboard/REFERENCE.md#two-execution-modes) · [路径解析](sbtd-workflow-onboard/REFERENCE.md#paths)

<a id="usage"></a>
## 使用说明：按目标复制提示词

以下是**发给 Agent 的自然语言请求**，不是新增的 CLI 命令。请替换方括号内容与 `/abs/...` 路径。Agent 应先读取本地事实，只询问缺失的选择或必要授权。

<a id="onboard-prompts"></a>
### 管理安装环境

| 目标 | 选择 | 含义 |
|---|---|---|
| 检查而不安装 | `check` / `plan` | 只读盘点和拟执行内容，不代表已完成初始化 |
| 首次完整初始化 | `init` | 安装缺失／无效 Skill；保留合法 Skill 壳，不保证其内容最新；不安装也不退役受管宿主条目 |
| 只追加项目 | `init-projects` | 项目 AGENTS／ignore 与适用本地资产；不做全局安装或用户级 MCP／hooks 写入 |
| 对齐已有环境 | `upgrade` | 固定基线的 plan/apply/verify，显式裁决漂移，保留备份与恢复入口 |
| 明确要求重装 | `reset` | **不备份**覆盖 bundled Skills，重装 required external Skills；不是带恢复保证的升级流程，也不是按名称删除全部匹配宿主条目的授权 |
| 迁移旧数据 | `migration` | 批准投影、保留原件和验证回执；部署另行授权；中断未保存的部署证据只按当前状态调和，绝不回填伪造 |
| 退役已检测旧资产 | `cleanup-legacy` | 展示实际候选，再单独确认执行 |
| 恢复已授权批次 | `recovery` | 根据可信批次证据计划并确认恢复，不是通用撤销命令 |

PowerShell 的 `-DryRun` 不是工作流预览。与 `-WorkflowMode` 同用时会在转发前拒绝；要审阅拟执行的操作，请使用对应工作流的 `--phase plan`。

<a id="graft-retirement"></a>
<details>
<summary><strong>旧项目：移除 Graft 是不兼容改动（breaking change）</strong></summary>

v2.2.0 从工作流移除了 Graft。没有 `install-graft`，也没有 `--graft-*`。替换 Onboard，包括 `npx skills add`，可能留下仍指向已删除启动器的 Codex 或 OMP 条目。宿主启动时可能告警。告警不致命，也不是删除该条目的同意。本节不宣称你的环境已升级或宿主已验收。

`check`、`plan` 和 `reset` 对选定配置域报告 `graftRetirement`。`status: dangling` 表示识别到的条目所引用的启动器已缺失，**不代表 Onboard 拥有条目**。只有绑定的写入回执与当前字节匹配，才是 `verification: proven`。归属未证实或已漂移的条目保留；若指向缺失或即将被替换的启动器，reset 和 upgrade 停止。退役已证明归属的条目仍须确认和私有备份。全局宿主变更影响使用该配置域的所有项目。

若 rc.2 原备份存于项目内，可用 [`backup_copies`](sbtd-workflow-onboard/REFERENCE.md#codex-and-omp-wiring-and-deployment) 绑定保管人选定的私有副本。副本必须匹配原回执。Windows 退役拒绝加密文件，以及普通备份无法恢复的附加数据流或扩展属性。

**同意 `reset` 不等于同意清理。** 用相同平台、项目根和选项执行 `plan --action reset`。退役还须提供已显示的 `--confirm-retirement` 摘要、`--yes` 及位于全部安装目标之外的既有私有 `--retirement-backup-root`。`--retirement-evidence` 描述符须在该 vault 内。替换既有启动器前，先选择受影响的 Codex 或 OMP 配置域。项目规则围栏归属已证实时，reset 只退役围栏，跳过模板覆盖。另一项写入会覆盖归属未证实的内容时，reset 停止；排除该目标后重新预览。

在同一次 reset 中退役时，还须审阅 `graftRetirement.extraDirectoryEffects`：它列出安装、替换和移除的目标及执行前状态。预览后出现或改变的外部 Skill 不受旧确认授权。

发布替换的外部 Skill 或移除旧别名前，reset 会再次检查所选宿主的注册。发现新增依赖即停止事务；回退不会覆盖新占用者。
预览与发布使用同一规则：所选注册实际执行的程序、脚本或加载器位于待替换目录时，拒绝替换。普通数据参数仅位于该目录内不构成依赖。请调整注册或排除该替换，再重新预览。
对于 npm/npx 注册，指定的脚本 shell、子解释器的入口和预加载文件都属于执行依赖。Bun 入口按实际 `--cwd` 解析。相对入口依赖无法确认的 workspace 目录时，改用绝对入口并重新预览；检查不会运行包管理器来发现 workspace。
直接 Node 入口、子解释器入口或包生命周期脚本无法确定时，reset 保留 Skill。检查会识别注册中显式 `env.NODE_OPTIONS` 和 npm `--node-options` 的预加载，不读取 dotenv 或操作人的环境。无事件名的 `npm run` 只列出脚本；实际执行事件时，如需证明 Skill 无关，请将注册改为可直接核对的入口。
Node 预加载包名无法静态定位时，可改用明确的文件路径。`--env-file` 和 `--env-file-if-exists` 可能配置启动行为，检查会保留 Skill，不打开文件。POSIX `export NODE_OPTIONS` 会影响后续命令；npm 安装生命周期不是只读查询。OMP 执行路径中的未决占位符也不按普通数据放行。
隐式本地目录（`npx ./tool`）与带包名的本地来源（`name@file:…`）都按 npm 启动目录解析。HTTPS 压缩包和 GitHub 来源（`owner/repo` 或 `github:owner/repo`）不需要本地 cwd；`./owner/repo` 仍是本地路径。Node ESM 预加载遵循文件 URL 转义；若 npm 版本对 `file:` 转义的解释不同，reset 保护两种可能指向的路径。

退役先于 Skill 安装执行。即使后续安装失败，也要保留 `retirementResult` 及其指向的私有计划、回执和备份。

多个配置域共用同一启动器时，分别退役各域的注册，并保留每个域的私有批准计划和完成回执。移除启动器前须绑定这些回执并复核受影响域。无法界定范围或核实当前状态时，保留启动器。选择 Codex 不授权搜索 OMP profile，反之亦然。

仅退役全局注册时无需项目根。保留正在使用的 rc.2 安装，将 `RC3_ONBOARD` 设为**另一份已审查的 rc.3 副本**中的 `scripts/onboard.py` 路径；rc.2 不识别 `--retirement-only`。将 `PLATFORM` 设为 `codex` 或 `omp`，指定该域的私有 `VAULT` 和 `EVIDENCE`。检查第一条命令列出的目标后，再将 `CONFIRMATION_ID` 设为其 `graftRetirement.confirmationId`：

```bash
python -B "${RC3_ONBOARD:?}" plan --action reset --retirement-only --platform "${PLATFORM:?}" \
  --retirement-backup-root "${VAULT:?}" --retirement-evidence "${EVIDENCE:?}" --json
python -B "${RC3_ONBOARD:?}" reset --retirement-only --platform "${PLATFORM:?}" \
  --retirement-backup-root "${VAULT:?}" --retirement-evidence "${EVIDENCE:?}" \
  --yes --confirm-retirement "${CONFIRMATION_ID:?}" --json
```

这一步保留启动器。保存每个域返回的 `retirementResult.plan_path` 和 `receipt_path`，供[最后单独确认替换](sbtd-workflow-onboard/REFERENCE.md#codex-and-omp-wiring-and-deployment)使用。

不要把上面的 `reset --retirement-only` 凭证交给已签名 rc.2 迁移的后续批次。OMP 后续批次只接受同一组项目的私有 **`cleanup-legacy` 计划及已完成的 apply 回执**；现场字节相同不能证明该转换。见[迁移命令与证据要求](sbtd-workflow-onboard/REFERENCE.md)。

为后续批次执行清理前，先检查保存的计划：每个受影响的注册都必须是独立的 `kind: graft-retire` 候选。若退役嵌在普通 MCP 清理候选内，停在 apply 之前；否则注册可能已被移除，后续批次却不能接受该回执。

根安装器不会自行同意退役。需要退役时，安装器停止并指向上述 plan/confirm 序列。`--no-mcp` 只跳过安装器的通用 MCP 菜单，不转发给 Onboard，也不是宿主接线。

普通 `init` 跳过有效的 Skill。如果选定的 Codex 或 OMP 注册仍依赖无效 Skill 内的程序、脚本或加载器，就保留该目录。已识别但原先就缺失的 rc.2 主启动器本身不阻断修复，也不授予退役权；同一注册的其他执行依赖仍须核对。仅作为数据参数的路径不算执行依赖。如果修复被阻断，请保留目录，更新注册后重新预览。

Windows 文件带有命名数据流时不作为退役候选：普通字节备份无法恢复该数据流。安装源版本过旧、不支持显式退役确认时，安装器在初始化之前拒绝执行。

使用 OMP MCP 菜单时，请选择支持现行目标检查的 Onboard 安装源。如果安装器拒绝旧源，或无法确认新建父目录的身份，请停止并重新选择安装源或目标，不要沿被拒绝的路径手工创建配置。
菜单准备更新期间，若其他程序保存了 `mcp.json`，安装器会拒绝基于旧内容的写入。先检查已保存的配置，再重新运行菜单。

执行安装或会写文件的工作流时，选择完整且兼容的 Onboard 包。仅替换入口脚本不会更新写入组件或探针适配器。旧源仍可能适用于只读检查。若 `init` 修复或 `reset` 无法确定会影响哪个已选 OMP 配置，保留注册，用明确的 agent 目录重新预览。选择观测域不等于授权退役。

在已安装的 Onboard 目录执行 plan 并检查 JSON。确认目标后，才将 `PLAN_PATH` 设为 `cleanup_legacy.plan_path`、`PLAN_ID` 设为顶层 `plan_id`。

```bash
python scripts/onboard.py cleanup-legacy --phase plan \
  --projects-root /abs/project --backup-root /abs/private-vault \
  --retirement-evidence /abs/private-vault/evidence.json --json
```

执行已批准的计划：

```bash
python scripts/onboard.py cleanup-legacy --phase apply \
  --plan "${PLAN_PATH:?}" --confirm-cleanup "${PLAN_ID:?}" --json
```

回退前先核对 apply 回执中**所有成功的变更**。若为混合清理，下列命令也会恢复符合条件的非 Graft 变更，并非只撤销 Graft 退役。只有同意整个恢复集合才继续。将 `RECEIPT_PATH` 设为所选 apply 返回的 `cleanup_legacy.receipt_path`：

```bash
python scripts/onboard.py cleanup-legacy --phase rollback --plan "${PLAN_PATH:?}" \
  --cleanup-receipt "${RECEIPT_PATH:?}" --confirm-cleanup "${PLAN_ID:?}" --json
```

`--retirement-evidence` 只在 plan 可选，且必须位于所选 vault 内。apply 重试还可传入此前的 `--cleanup-receipt`。rollback 只在当前字节和权限仍与记录的退役后状态一致时恢复该资源。没有 `restore-retirement` 命令。

如果预览无法确定注册对应的启动器是存在还是缺失，请保留该注册。归属回执匹配，不等于回退时能安全恢复注册。

使用 OMP 时，请核对每个选定会话实际使用的 agent 目录，包括项目 `.env.local` 的影响。启动器缺失不能证明应退役哪份注册。若 reset 无法确定受影响路径，保留文件，先消除配置歧义，再重新预览。

在 macOS 上，退役须使用不带扩展 ACL 的私有 vault。仅凭所有者权限位，不能证明回执或原件副本私密。私密性检查失败时，保留既有 vault，不要改权限强行继续。

在 Windows 上，退役须先以受限权限创建每个私有备份或日志文件，再写入内容。仅证明 vault 私密还不够：新文件不一定继承目录的访问规则。

回退会逐项核对注册退役前的启动器状态：当时存在的现在仍须存在；当时缺失的路径现在仍须空缺，不能借恢复注册启用后来出现的程序。状态不符时保留退役状态和私有凭证；回退不会重装启动器。

清理重试或回退须保留整条回执链。新回执标明前一次尝试，不靠完成时间区分先后。前驱缺失、记录分叉，或旧回执时间相同且无顺序证据时，不执行写入。

回退成功后保留回退回执。同一资源再次退役，须重新计划并确认新的计划 ID。未完成的回退或上次确认都不能授权再次写入。

即使私有计划来自 rc.2，也要用当前 Onboard 执行旧资产清理。根安装器不把清理写入转发给按名称认领注册的旧实现。

在 Windows 上，如果现有证据不足以回退本次选中的退役和普通清理两类操作，混合计划会在写入前停止。保留原文件；另选计划前请先阅读[限定范围的退役与单独清理](sbtd-workflow-onboard/REFERENCE.md#codex-and-omp-wiring-and-deployment)。

下列对象不自动删除：项目 `graft/` 与 `.graft`、用户遥测文件，以及全局 npm 包。报告列出已存在的项目目录和手工命令，其中包括 `npm uninstall -g @nanonets/graft`。由你决定。

升级计划包含同一份 `graftRetirement` 披露。用既有升级确认来确认那份已显示的计划。升级成功不是清理同意。升级没有 `--retirement-evidence` 参数。退役只通过升级 scope 里的 `retirement_evidence` 回执绑定声明，并使用普通的单一私有 `backup_root`。不要传递未注册的参数。通用 `upgrade verify --probe` 和安装器能力探针保留；它们不启动 Graft，也不是宿主验收。

升级若在发布 Skill 或 `AGENTS.md` 后、保存本次写入凭证前中断，即使内容相同也不能认领该写入或自动回退。保留现场、原计划、最近回执和私有备份目录。先做只读核验，按[升级恢复指引](sbtd-workflow-onboard/REFERENCE.md#upgrade-alignment)核实归属，再决定是否另行写入。

恢复时，如果同一步骤已有更新的尝试记录，旧意图不能授权写回缺失目标。请保留最近回执，不要删除它来强行重试。

仍含 `build-graft` 或 `configure-graft` 的密封迁移计划以 `unsupported-in-rc.3` 拒绝执行，须重新生成。历史 `migration verify` 要求签名将精确前驱绑定到当前执行后继，否则返回 `version-conflict`。它不重跑 smoke，也不启动 Graft。普通文件的字节和可信写后 POSIX 模式都匹配时可判 `verified`；已证明的不一致为 `drifted`。字节匹配但缺少权限证据为 `not-verified`。图树的内容和根目录模式都匹配，**不能证明子项权限**。其他资源继续核验，结果不授予写入权。新的部署和调和使用本地只读 `check-projects` 并复核密封目标；这不是业务 API、宿主或模型验收。

`migration --phase verify --post-write-attestation <private-file>` 只接受可信签发方针对该部署及资源的既有附证。签名绑定的写后模式、after 状态与 `observed_at` 必须对应原执行窗口；运行时沿革另行验签。操作人不得事后补签或传入自选信任公钥。rc.2 仅含字节的回执不能证明权限；字节匹配但缺可信权限证据时仍为 `not-verified`。任何核验结果都不授权写入。

新迁移的部署检查只核对一个选定项目、原 manifest 和成功的 apply 回执。单独确认清理之前，现场与记录匹配的 `.trellis` 是应保留的原件；普通 onboarding 仍会被该目录阻断，其他项目状态异常仍会阻断迁移检查。


结构检索使用实际源码、LSP 和契约。已有 `ast-grep` 或 `rg` 时可以使用。空结果或 exit 0 不证明无影响。

[宿主接线与退役边界](sbtd-workflow-onboard/REFERENCE.md#codex-and-omp-wiring-and-deployment)

</details>

[首次初始化提示词](#install)用于 bootstrap 之后的新 v2 环境。已有安装或 v1 项目使用下列对应提示词；执行前替换为精确的已审阅 v2 来源、项目根和配置域。

<details>
<summary><strong>再次执行 v2 init——不等于版本升级</strong></summary>

```text
请使用已审阅的 v2 sbtd-workflow-onboard，为平台 codex 和已有项目 /abs/project
制定 init 计划；我需要安装项目级 AGENTS.md。
先核对已安装包的 revision 和解释器依赖，再展示 plan --json，
列明全局 Skills/AGENTS/MCP 目标、项目写入及备份，等待我批准后才 init。
保留任务、身份、lessons 和旧数据。说明哪些合法 Skill 壳会被跳过，
不要把跳过说成内容已升级；如果需要版本对齐，停下来提出显式 upgrade 计划。
本次不授权 reset、迁移、旧资产删除或 hooks 启用。
```

</details>

<details>
<summary><strong>检查与 project-only 初始化提示词</strong></summary>

**检查已有环境：**

```text
请使用 sbtd-workflow-onboard 检查我的 codex 环境和 /abs/project。
本次只读：报告已安装 Skills、实际路径、项目冲突和缺失前置条件。
不要安装、reset、迁移、清理或修改任何配置。
```

**只追加项目，不改全局配置：**

```text
请使用 sbtd-workflow-onboard 的 init-projects 模式处理 /abs/project，平台 omp。
安装项目级 AGENTS.md。先执行 project-only 前置检查并展示本地写入范围，
等待我批准后再写入。不要安装或修改全局工具、Skills、AGENTS、MCP 或 hooks。
不要构建或删除历史项目目录。
```

</details>

<details>
<summary><strong>升级与 reset 提示词——两者不是同一操作</strong></summary>

**已有环境优先使用显式升级。**

```text
请使用 sbtd-workflow-onboard，为已有环境计划升级到已审阅的 Onboard 包基线。
先确认精确的全局 Skills 根、全局 AGENTS 目标、codex/omp 配置域、
需要处理的 shell profile，以及已有的私有备份 vault；只盘点该范围。
展示 upgrade --phase plan，并逐项说明定制内容的 replace/preserve 决定，
等待批准后才 apply。随后分别验证磁盘内容、运行时协议和真实宿主加载。
宿主 probe 另行询问；不要清理旧资产，也不要同步到其他环境。
```

隔离 probe 默认仍拒绝链接 Skill。需要保留链接时，先用 `upgrade --phase authorize-link` 明确批准其物理目标，再将生成的文档传给 `verify --probe --yes --link-authorization`。这只授权精确的本地目标访问及临时普通目录投影，不替换原链接、不跟随嵌套链接，也不证明现有会话已重载。命令及拒绝边界见[链接授权说明](sbtd-workflow-onboard/REFERENCE.md#probe-skill-link-authorization)。

**只应用已经审阅并批准的计划：**

```text
我确认[upgrade-plan 文件]中上一轮已展示的精确升级范围和 replace/preserve 决定。
请使用匹配的受信 v2 Onboard 执行器，复核来源、目标和私有 vault，
从该文件读取 plan_id，带实际所需确认执行 upgrade --phase apply，不让我手抄 hash。
保存实际回执和备份；如果范围或现场已变化，停下，不在旧授权下静默重新规划。
部分失败时报告已测得写入和续作路径。本次不授权宿主 probe、项目迁移、
清理或其他环境同步。
```

**核验已应用的升级，不启动宿主 probe：**

```text
请使用 upgrade --phase verify，消费[已批准计划]和[其实际 upgrade 回执]。
按精确基线核验安装包与选定资源，分别报告磁盘、运行时/协议、宿主加载和旧资产清理，
未执行层明确标 unverified。不要添加 --probe 或 --yes，不修复配置，也不删除备份。
```

**可选宿主及链接 Skill 验证——先确认范围：**

```text
请展示针对[upgrade 计划和回执]拟执行的宿主 probe，列明配置域、子进程、
临时投影及潜在副作用。该升级探测无需真实认证或模型请求，不读取或复制凭据文件；
等待我明确批准 probe。若遇到链接 Skill，先展示逻辑路径、物理目标、身份与内容范围，
只有我批准该目标后，才用 upgrade --phase authorize-link 保存精确授权。
随后按需要携带该授权运行 upgrade --phase verify --probe --yes。
保留原链接和无关配置；隔离宿主加载与现有会话重载分开报告。
无法证明隔离时标 blocked，不绕过；真实模型/行为 smoke另行确定范围和受控认证，
不包含在本升级 probe中。
```

**计划恢复本次升级，不混用迁移恢复：**

```text
请使用 recovery --phase plan，提供 --upgrade-plan [计划]和 --upgrade-receipt [回执]。
确认私有 vault 来源可信，核对当前漂移，展示精确恢复范围与限制，
只把恢复计划保存到已批准的私有位置。
另获恢复授权后才 recovery --phase apply，使用实际 --upgrade-recovery-plan，
从计划读取 recovery_id 供 --confirm-recovery 使用。
保留用户改动、备份和部分完成回执，不执行不受信历史代码。
```

这些提示词对应[实际 upgrade／recovery 命令](sbtd-workflow-onboard/REFERENCE.md#upgrade-alignment)。`verify` 成功不授权 cleanup；旧计划也不能授权已经变化的新包或新目标集合。

**只有明确要替换 Skill 内容时才使用 reset：**

```text
请用已审阅的 v2 包运行 `plan --action reset --platform codex --projects-root /abs/project`。
我需要重写项目级 AGENTS.md，但须先看计划并确认。普通 `plan` 预览的是 init，不是 reset。
核对包 revision 和解释器依赖；说明 bundled Skills 会无备份覆盖、
required external Skills 会重装。识别定制 Skill 内容；如果我需要保留，
停下来另行确认备份，或建议改用 upgrade。
列出所有全局/项目目标、AGENTS 备份和 MCP 影响，保留检测到的 React Bits tier/registry。
等待我批准后才 reset；保留任务、developer 身份、spec、lessons、handoff 和旧数据。
reset 不等于迁移、清理、全机升级，也不提供自动回滚保证。
```

</details>

<details>
<summary><strong>旧数据迁移、清理与恢复提示词</strong></summary>

**SBTD v1 项目迁移到 v2——包升级与数据迁移分开：**

```text
我的 /abs/project 正在使用 SBTD v1，希望迁移到[已审阅 v2 tag 或 commit]，
目标为[codex 和/或 omp，以及明确选定的配置域]。
先只读盘点：Onboard 版本、旧 Trellis/GitNexus 布局、项目分支、
定制规则、任务/spec/lessons、共享 HOME/Skills 的使用者和活动进程。
暂不运行 v1 init/reset、不复制凭据、不创建目录或修改配置。
分别制定 Onboard/Skills 包升级计划与项目数据迁移计划。
若旧执行器没有 v2 upgrade 入口，先展示如何准备已审阅的 v2 执行器、
保全既有安装，并单独请求该安装授权。
确认项目外私有 vault、保管人、保留原件、publication decisions、
已批准候选和恢复限制；展示真实 migration plan 后再请求 apply 授权。
获准 apply 后，部署另行确认；按绑定的 manifest 和回执部署新规则和 Skills，
再验证忽略条目、数据、真实宿主行为和恢复证据。
验证后才展示批次及新鲜 cleanup 候选，另行请求删除授权；未知内容和备份继续保留，
不承诺旧 Trellis 可写回退。每个未获授权的阶段都停下，不用 reset 代替升级或迁移。
```

**请求清理计划，而非立即删除：**

```text
对 /abs/project 执行 sbtd cleanup 规划。若有已验证批次，展示批次候选，
并实际运行新的 cleanup-legacy plan。逐项列出目标，说明全局 MCP 对其他项目
的共享影响，然后再请求执行确认。保留未知内容、CLI 包、全局数据和备份。
```

**恢复指定批次：**

```text
请使用 sbtd-workflow-onboard recovery 恢复[明确选择的迁移或升级批次]。
验证可信私有 vault 和绑定回执，展示 recovery --phase plan、当前漂移、
精确恢复范围及不可恢复项。等待我批准后才 apply；保留备份，
如实报告部分完成结果。
```

**调和中断未保存的部署证据：**

```text
请使用 sbtd-workflow-onboard migration --phase reconcile 处理[apply 已完成
但累计部署证据未及保存的批次]。绑定精确的 manifest 与完整成功 apply 回执，
证明历史证据路径真实缺失，把当前状态新鲜实测写入新私有路径上的
一份带类型标记的新证据文档。不得伪造缺失的历史回执，也不得声称原部署
已运行完成；--yes 由我显式确认，之后运行标准 verify。
```

迁移器接受已刻画的 Trellis **0.6.15／0.6.17 数据布局**，不接受任意旧版本。用户内容的 hash 声明不是删除授权；批准缺失、任务关系矛盾或宿主配置不明仍会阻断。确实没有宿主配置的项目可保留空平台列表，不伪造宿主文件。vendor 卸载运行时仍独立钉版。

旧模板登记 hash 过期时，只能用安装包内已审核的**精确路径／版本／内容钉**补足识别；迁移不刷新旧 hash 文件，也不在运行时下载模板。混合项目规则的 `AGENTS.md` 不是整份生成资产，其替换仍须已有签名批准，绑定实际前态和精确候选。识别成功不等于授权 apply 或清理。
迁移部署保留已批准的项目规则正文，仅解除维护暂停前缀。不追加受管图围栏，也不静默换回通用模板。仍含 `build-graft` 或 `configure-graft` 的密封计划在重新生成前 fail-closed。
OMP 部署也接受由绑定的成功迁移回执及完整原件证明的配置输入后态；未记录的漂移仍阻断，不豁免运行时版本检查，也不自动授权重试部署。

中断而未保存证据的部署只按**当前状态**调和，绝不回填：`migration --phase reconcile` 要求完整成功的 apply 回执、真实缺失的历史证据路径、全新不覆盖的输出路径以及显式 `--yes`。它重新验证签名运行时血统、保留原件与封存资源，然后写入一份显式标记 `kind: current-state`／`historical_execution: unknown` 的新证据文档——每项结果的 before 由保留原件证明，after 为本次新鲜实测，不伪造历史退出码、成功事实或旧时间戳。接受只表示当前后置条件成立，不代表原进程 exit0 或发生新的目标写入；随后的标准 `verify` 报告 `acceptance_basis: current-state`。这不授权任何安装、部署重试或清理，常规 deploy/retry/recovery 各门禁不变。

消费时重新核验所引用的 manifest／apply 是安全文件且摘要相符。观察者必须属于 manifest 同运行时或经签名批准的精确后继；反向或无关血统拒绝。历史观察者不要求等于当前消费者，累计重试不改写来源；这仍不证明未知历史执行，也不授权刷新旧证据。

现态验证不能证明是谁创建了文件。只有独立证据能将文件的创建或替换归于部署时，恢复才可逆转该写入；否则保留文件。其他已证明写入的资源仍可恢复。

新跨运行时观察在 `observer_lineage` 中保留原验签授权，后续配对文件轮换不会抹去历史观察者授权；消费者只信任已安装公钥，不接受证据自带密钥。旧无该证明的记录仍要求匹配的当前配对（同运行时除外），不补造已丢失的授权。计划／证据在接受输出前复核直接来源及 followup 祖先来源；cleanup/recovery 写前也须复核。晚期拒绝保留真实实测结果，但不宣称验收成功。

现态接受先完成语义／血统验证，再对实测对象和固定输入做最后的纯快照复核，包含 absent 资源；这不是跨进程原子快照，也不保证对象在检查后永不变化。

已与项目模板逐字对齐的规则可凭精确证据保持不动。只有文档的旧任务目录按历史文档归档，不伪造任务；历史任务分支保持原值，通过明确的延后恢复说明承接，不自动切分支或重绑定。

普通 RC 升级使用内容比较和原生回执，不要求新增本机沿革签名。一次 Onboard 替换后，已验证的原始迁移批次可绑定 `--upgrade-plan`、`--upgrade-receipt` 和完整旧包。若旧验证把该包列为保留资产，须预览其替换并另行确认转换。只有第 2 版清理回执可授权逆转此次非 Graft 清理写入；两版均不授权 followup，也不恢复旧部署。已证明无关的发现输入漂移可保留，其余保留资产、目标、profile、工具、vendor 足迹和来源仍须匹配。见[原生升级后的批次清理](sbtd-workflow-onboard/REFERENCE.md#upgrade-backed-batch-cleanup)。

在 Windows 上，若清理日志更新中断并留下原件，请保留原件和日志路径上现有的文件。不要删除其中任何一份来强制重试。

升级核验发现退役备份缺失或变化时，阻断受影响的资源。即使请求了 `--probe`，也不会启动宿主探针，但仍返回其他 Skill 和 AGENTS 的独立磁盘核验结果。这些观察结果不授权在缺少所需原件时继续 apply 或恢复。

在 Linux 上，rc.3 不签发 v2 目录清理确认。普通文件系统接口可能隐藏扩展属性，字节副本不能证明原件可完整恢复。请保留目录和私有凭证；该限制不改变 v1 清理。

Linux 独立退役也会保留带扩展 POSIX 访问 ACL 的注册文件。仅凭文件模式位不能保全指定用户或组的授权。这是逐文件检查，不禁止退役普通文件。

在 Windows 上，若无法证明文件或目录树的暂存内容在发布前始终私密，预览不签发确认，原件保留。不要为了让计划通过而删改原件权限。

在 macOS 上，若迁移检查不能证明 Git 临时索引私密，会在复制仓库元数据前停止。请使用原生访问权限合适的临时目录，不要放宽仓库或 vault 权限来强行通过。

历史核验重放保留的 `.gitignore` 规则、旧版厂商清理备份原件时，也须在写入前证明目标私密。仅凭 vault 私密，不能证明复用的备份目录或新打开的文件也私密。

在 macOS 上，备份核验期间若现场厂商目录树发生变化，或恢复暂存区不再私密，清理或恢复会停止。在 Linux 上，升级退役在最终移除或替换前仍要求已绑定的备份完整。请保留现场文件和原件，不要通过删除其中一份绕过拒绝。

Linux 独立清理还会在启动厂商卸载程序前复核私有备份和必须保留的注册。任一项无法核实时，不启动卸载程序。

在 Windows 上，直接清理移走目录后若无法核实整棵树，仅在保管凭据和备份仍有效时才将同一原树放回原名。不会覆盖新占用该名称的文件或目录；有冲突时保留原树供核对。
Windows 恢复还会持有已核验的备份文件及权限附证，直至发布改名完成。仅有暂存树不构成恢复授权。

受保护的包替换在候选目录准备完毕后，再核对独立备份和保管中的原树。复核失败不发布候选；原树无法核实时，留在保管位置供核对。
在 Windows 上，请保留定位记录旁的 `member-proof.json`。后续验收按撤回时的成员身份及 NTFS 变更时间核对原树。旧定位记录不能单独证明这段历史；不要从当前目录补造证明。
Windows 后续批次使用调和证据时，保管要求取决于记录中的观察者，不随当前核验程序的版本变化。只要保管目录存在，就仍须核验其中的证明。

[升级与恢复](sbtd-workflow-onboard/REFERENCE.md#upgrade-alignment) · [迁移](sbtd-workflow-onboard/REFERENCE.md#migration-runtime) · [清理](sbtd-workflow-onboard/REFERENCE.md#cleanup-runtime)

</details>

<a id="task-prompts"></a>
### 日常开发如何使用 SBTD

**普通任务从这里开始：**

```text
请在当前仓库使用 sbtd-task 的 default 模式完成[目标]。
先读取项目规则与相关 lessons，检查既有实现，做最小正确改动，
并实际运行、验证受影响路径。报告修改文件、真实验证结果、跳过项和剩余风险。
未经单独授权，不安装工具、不迁移数据、不部署，也不同步配置。
```

| 场景 | 建议提示词 |
|---|---|
| 小而边界明确的改动 | “使用 sbtd-task 的 **lite** 模式完成[改动]。保留共享短任务卡、验收清单和聚焦验证，不降低项目安全要求。” |
| 高风险或需要完整审计的交付 | “使用 sbtd-task 的 **strict** 模式完成[目标]。检出新分支，记录需求与验收，给出 Book Gate Plan，完成适用门禁和独立复核后报告证据。” |
| 需求尚不清晰 | “对[想法]使用 **grill-with-docs**。先读仓库事实，澄清决策并记录领域语言。完整访谈后调用 **book-ddd-distilled-modeling**，单独输出 DDD Boundary Review，通过后再设计或实现。” |
| 可复现故障 | “使用 **diagnosing-bugs** 分析[观察到的故障]。先建立可失败的反馈回路、定位根因，再按需使用 **tdd** 保留回归测试；同时验证修复与原有应保留行为。” |
| UI 与回归 | “使用 **impeccable**，优先遵循现有设计系统。存在 `components.json` 或请求显式提到 shadcn／`--preset` 时使用 **shadcn**。调用 **gherkin-bdd** 和 **project-validation**；只在输入可维护时沉淀 Playwright 资产。” |
| Mobile / Hybrid | “使用 **maestro-mobile-e2e** 验证[iOS/Android]上的[旅程]。生成 flow 前确认 BDD 来源、app、设备、后端、账号和 selector。执行适用 Maestro 验证，保留原生报告及中文汇总。” |
| 全仓审计 | 显式调用 `/ponytail-audit`（或 `$ponytail-audit`）进行只读全仓审计。 |
| 续作或交接 | “继续 SBTD 任务[task ID]。核对 root、branch 和有效 mode；保留原模式，多候选或冲突时询问。”／“为[task ID]准备 **sbtd-task** handoff，保留完成内容、证据、下一步与限制。” |
| 将行为读取到知识库 | “使用 **knowledge-base-integration**，读取[已配置产品／仓库]在[目标 ref]下的行为。解析精确 SHA，生成行为目录并报告缺失映射。**Mutation: none**；不改写 `.feature`，不发布 evidence。” |

需要工单产物？明确请求 **to-spec** 或 **to-tickets**，指定 tracker 并授权发布。它们不替代本地 task 状态；Onboard 也不会自动提供它们需要的 tracker 配置。

需要调整回复风格？`adhd mode` 显式启用 **i-have-adhd**。`normal mode` 退出该结构。RTK 可压缩普通终端输出，不改变执行模式。**输出风格不改变 default/lite/strict 的执行义务。**

<a id="workflow"></a>
## 工作流如何配合

SBTD 是本仓库对四种实践的组合称呼，不是新的运行时或框架：

| 实践 | 回答的问题 | 常见产物或方法 |
|---|---|---|
| **SDD** — Specification-Driven Development | 要做什么，为什么做？ | 需求、PRD／design、验收标准 |
| **BDD** — Behavior-Driven Development | 用户能观察到什么？ | 项目拥有的 Gherkin 场景与可追踪测试 |
| **TDD** — Test-Driven Development | 如何在正确边界证明改动？ | 在约定测试 seam 上执行红—绿—重构 |
| **DDD** — Domain-Driven Design | 哪些术语、规则和边界必须一致？ | 词汇表、context／ADR 决策、独立边界审核 |

```text
读取项目事实与 lessons，确定任务、分支、范围和模式
  → 按需澄清需求与领域语言
  → 完整执行了 grill-with-docs？独立 DDD Boundary Review 必须 confirmed
  → 固化可观察行为，完成设计与适用的开发前门禁
  → 按风险采用 TDD 实现，运行 smoke 并检查可读性
  → 项目原生验证，以及适用 Web／Mobile／证据检查
  → 命中条件时执行发布就绪审核，记录真实完成状态
```

### 选择执行模式

| 模式 | 适合 | 工作契约 |
|---|---|---|
| `default` | 普通任务 | 按需调查、实现与聚焦验证，只保留必要本地记录 |
| `lite` | 需要共享轨迹的有限范围任务 | 短清单和共享任务卡，不机械补齐全套文档 |
| `strict` | 明确要求严谨交付 | 完成适用 before-dev／check／finish 义务、Book Gate Plan 与必需证据 |

模式优先级是：**本次明确选择 → 同一任务有效记录 → 真正新任务默认 default**。建议换模式必须等待你决定；“继续”不会重置模式。所有模式都保留明确交付、项目规范和安全边界。每次完整执行 `grill-with-docs` 后，**三种模式均必须**进行独立 DDD 审核。

Strict 门禁由事实触发：领域歧义、持久／共享数据、不明确的既有行为、生产代码改动、生产运行时／部署变化等。不是每个任务都运行全部门禁；必需门禁不可用时是 **blocked**，不是通过。[Strict 契约](sbtd-workflow-onboard/templates/skills/sbtd-task/references/strict.md) · [方法路由](sbtd-workflow-onboard/templates/skills/sbtd-task/references/methods.md) · [工作路径图](docs/assets/sbtd-workflow-paths.md)

### 状态只保留一个事实源

- `task.md` 拥有 mode、status 与 events。普通 default 任务在 `.sbtd/tasks/<id>/`；lite／strict 或明确共享任务在 `ai/tasks/<id>/`。`.sbtd/active-task.json` 只是书签。
- `cancelled` 是取消终止，**不是成功完成**，`completed_at` 保持 null；不自动取消子任务，归档和显式重开保留取消历史。导入的 `blocked` 记录若无法证明原阶段，恢复必须明确选择。旧安装使用这些记录前，应成套更新任务运行库、schema 与 Skill references。
- 真实暂停／切换或手动请求时，handoff 写入受保护的 `docs/handoffs/`；它不覆盖任务事实。纯问答／只读任务不创建 task、身份或 handoff 文件。
- 私有 handoff 需要操作者 Git 与原生 Git 的结论一致。若仓库被重定向或使用另一个索引而无法核验，交接内容留在会话中；不要删除索引或修改忽略规则来强行保存。
- 真正要写长期 lesson 时才需要 developer 身份，普通工作不需要。本地合法 `.sbtd/developer` 优先；只有确实缺失且已验证为 linked worktree，才只读主 checkout 的身份。不得猜名字或覆盖异常身份。
  有界身份检查直接核实链接工作树的注册记录及指回该工作树的指针，不让 Git 重新发现现场仓库，也不创建临时仓库。原生 Git 必须位于两个工作树之外。布局或配置无法核实时，既不继承身份，也不准许在本地创建身份。

[任务状态](sbtd-workflow-onboard/templates/skills/sbtd-task/references/state.md) · [交接](sbtd-workflow-onboard/templates/skills/sbtd-task/references/handoff.md) · [Lessons](sbtd-workflow-onboard/templates/skills/lessons-record/SKILL.md)

<a id="skills"></a>
## 技能目录

**成套安装，按需使用。** 正常 Onboard `init`/`reset` 面向全局 Skills。仅 bootstrap 或 project-only 初始化，不会安装或激活完整全局工作流。成员以 [catalog](sbtd-workflow-onboard/catalog.json) 为准；点击 Skill 可查看完整说明与 references。

### 15 个 bundled Skills

六个内置技能须显式调用：`sbtd-workflow-onboard`、`knowledge-base-integration`、`web-ui-autotest-generator`、`maestro-mobile-e2e`、`seo-geo` 和 `home`。这些技能仍会安装。9 个内置加 6 个外部技能可自动路由。`init` 可能跳过合法旧技能壳；已有副本应通过经过审阅的升级对齐。

| Skill | 职责／使用时机 |
|---|---|
| [sbtd-workflow-onboard](sbtd-workflow-onboard/SKILL.md) | 检查、安装、初始化、升级、迁移与恢复明确选择的环境 |
| [sbtd-task](sbtd-workflow-onboard/templates/skills/sbtd-task/SKILL.md) | default／lite／strict 任务路由、状态管理与续接 |
| [gherkin-bdd](sbtd-workflow-onboard/templates/skills/gherkin-bdd/SKILL.md) | 固化可观察行为，区分可写 BDD sync 与只读 ingest |
| [project-validation](sbtd-workflow-onboard/templates/skills/project-validation/SKILL.md) | 选择原生检查、适用测试工具，约束证据与报告状态真实性 |
| [web-ui-autotest-generator](sbtd-workflow-onboard/templates/skills/web-ui-autotest-generator/SKILL.md) | 生成／审计可维护 Playwright 资产与 selector／coverage manifest |
| [maestro-mobile-e2e](sbtd-workflow-onboard/templates/skills/maestro-mobile-e2e/SKILL.md) | 从 BDD 派生 Mobile／Hybrid Maestro flow，核对真实设备前置条件 |
| [knowledge-base-integration](sbtd-workflow-onboard/templates/skills/knowledge-base-integration/SKILL.md) | 产品注册、Evidence Policy、Revision Set、只读 ingest 与分阶段 smoke |
| [lessons-record](sbtd-workflow-onboard/templates/skills/lessons-record/SKILL.md) | 核验作者身份，按 topic／index 所有权记录长期经验 |
| [book-ddd-distilled-modeling](sbtd-workflow-onboard/templates/skills/book-ddd-distilled-modeling/SKILL.md) | 审核领域语言与边界；完整 grill-with-docs 后强制调用 |
| [book-ddia-data-design](sbtd-workflow-onboard/templates/skills/book-ddia-data-design/SKILL.md) | 审核数据所有权、一致性、schema、cache、migration 与 recovery 设计 |
| [book-legacy-change-safety](sbtd-workflow-onboard/templates/skills/book-legacy-change-safety/SKILL.md) | 风险改动前刻画既有行为并建立安全网 |
| [book-refactoring-pass](sbtd-workflow-onboard/templates/skills/book-refactoring-pass/SKILL.md) | 生产代码编辑前，审核最小且安全的结构变化 |
| [book-release-readiness](sbtd-workflow-onboard/templates/skills/book-release-readiness/SKILL.md) | 必需验证后审核运行风险与回滚能力 |
| [seo-geo](sbtd-workflow-onboard/templates/skills/seo-geo/SKILL.md) | 公开 Web 资产的搜索／AI 可见性检查，不替代内部应用或 API 回归 |
| [home](sbtd-workflow-onboard/templates/skills/home/SKILL.md) | 管理显式选定的多仓工作区；写入前预览并审批 |

#### 调用 Home Repo

Home Repo 仅手动调用。OMP 用 `/skill:home <args>`，Codex 用 `$home <args>`（或在 `/skills` 选择 `home`），Antigravity、Claude Code 和 Kimi Code 用 `/home <args>`。Kimi Code 也支持 `/skill:home <args>`。安装不激活技能，也不创建 Home Repo。Home 先预览写入并等待显式批准，不修改既有子仓。

用户裁定 **方案 1A + 预留 `omp-command`** 取代 PRD v1.3（SHA-256 `d1840859da731b6bc4a473c1839ad5a7785c6aa47d4818f706eccd3bc076df79`）的 OMP Markdown wrapper 要求。OMP 原生调用保留带引号的参数边界。Onboard 不分发或写入 wrapper，不注册 `omp-command`，schema 保留该预留类型。见 [Home Repo 契约](sbtd-workflow-onboard/templates/skills/home/references/home-repo-spec.md)。

<a id="external-skills"></a>
### 15 个 required external Skills

维护中的目录有 6 个自动／模型可调用外部技能、9 个纯手动技能。`auto` 与 `stable` 从包内快照安装，不获取上游。只有显式指定 `upstream` 才获取上游评估。[Stable manifest](sbtd-workflow-onboard/assets/external-skills/stable/MANIFEST.json) 锁定精确提交、许可证和[可重放 Overlay](sbtd-workflow-onboard/REFERENCE.md#stable-mirror-replay) 前后的指纹。

独立安装在 `SBTD-NOTICES/` 中携带适用的许可证和通知，包括 Impeccable 的 iOS、Android 参考文档原作的 MIT 许可。最终镜像指纹不含安装时注入的通知。显式 `upstream` 安装时，如适用文件或仓库许可／通知变化，须重新核对归属。

外部技能安装报告清理未完成时，通过 `transaction.retainedPaths` 定位遗留的来源工作目录、暂存或备份目录。安装已经提交也可能因清理失败而非零退出；重试前请先核对回执。

| 分类 | Skills | 用途 |
|---|---|---|
| 澄清 | [grilling](sbtd-workflow-onboard/assets/external-skills/stable/skills/grilling/SKILL.md)、[grill-me](sbtd-workflow-onboard/assets/external-skills/stable/skills/grill-me/SKILL.md)、[grill-with-docs](sbtd-workflow-onboard/assets/external-skills/stable/skills/grill-with-docs/SKILL.md) | 压力测试决策；需要领域记录时使用 with-docs 版本 |
| 规格 | [to-spec](sbtd-workflow-onboard/assets/external-skills/stable/skills/to-spec/SKILL.md)、[to-tickets](sbtd-workflow-onboard/assets/external-skills/stable/skills/to-tickets/SKILL.md) | 将已达成共识的讨论转为 tracker 规格与带依赖的工作切片 |
| 设计 | [domain-modeling](sbtd-workflow-onboard/assets/external-skills/stable/skills/domain-modeling/SKILL.md)、[codebase-design](sbtd-workflow-onboard/assets/external-skills/stable/skills/codebase-design/SKILL.md) | 统一语言、context 决策、模块接口与测试 seam |
| 调试与测试 | [diagnosing-bugs](sbtd-workflow-onboard/assets/external-skills/stable/skills/diagnosing-bugs/SKILL.md)、[tdd](sbtd-workflow-onboard/assets/external-skills/stable/skills/tdd/SKILL.md) | 证据优先诊断与红—绿反馈回路 |
| UI | [impeccable](sbtd-workflow-onboard/assets/external-skills/stable/skills/impeccable/SKILL.md)、[shadcn](sbtd-workflow-onboard/assets/external-skills/stable/skills/shadcn/SKILL.md) | 视觉打磨与 shadcn/ui 专项实现 |
| 审计 | [ponytail-audit](sbtd-workflow-onboard/assets/external-skills/stable/skills/ponytail-audit/SKILL.md) | 纯手动、只读全仓审计 |
| Agent 协作 | [handoff](sbtd-workflow-onboard/assets/external-skills/stable/skills/handoff/SKILL.md)、[writing-for-agents](sbtd-workflow-onboard/assets/external-skills/stable/skills/writing-for-agents/SKILL.md) | 通用交接摘要与 Agent 文档写作；SBTD 状态仍由 sbtd-task 管理 |
| 回复结构 | [i-have-adhd](sbtd-workflow-onboard/assets/external-skills/stable/skills/i-have-adhd/SKILL.md) | 显式启用、会话级、行动优先的回复结构；安装不等于启用 |

Onboard 使用 **Ponytail skill-only provider**。官方 Ponytail plugin 已启用时属于冲突，不代表获准禁用它；plugin 管理及 `ponytail-gain`／`ponytail-help` 不归 Onboard 负责。[Provider 边界](sbtd-workflow-onboard/REFERENCE.md#ponytail-provider-boundary)

`ponytail`、`ponytail-review`、`ponytail-debt`、`ui-ux-pro-max` 与已审 Caveman 家族不安装。`check`、`plan`、`init`、`reset` 以及所选 upgrade 的 Skills 根只报告它们。移除须确认后的 `cleanup-legacy`。[退役技能](sbtd-workflow-onboard/REFERENCE.md#retired-skills)

<a id="verification"></a>
## 工具分工与验证边界

| 工具／层次 | 主责 | 不能证明 |
|---|---|---|
| 结构证据 | 实际源码、LSP 与契约；已有时使用 `ast-grep` 或 `rg` | 编译器语义、业务正确性，或用空结果／exit 0 证明无影响 |
| Chrome DevTools MCP | 浏览器运行时、console／network／performance 诊断 | 可重复 CI 回归 |
| Playwright MCP | 页面探索与 locator 辅助 | 项目 Playwright suite 已通过 |
| Playwright CLI | 项目级 Web 回归与 E2E | 只有 mock／contract 时的真实 full-stack 行为 |
| Maestro CLI / MCP | Mobile／Hybrid flow、设备与 flow 诊断、可选 Web smoke | Web 回归主责或缺失设备上的真实行为 |
| RTK | 普通终端输出压缩 | 测试执行、报告生成或工作流义务降低 |

只读已授权的单仓根。不上传代码、diff 或作者信息，不启用 LLM／cloud。受管宿主条目的退役是另一次确认操作，见[旧项目：移除 Graft](#graft-retirement)。

**只报告实际执行结果。** 报告型测试优先原生命令；保留失败轮次、命名后的 native／raw 报告及同 stem **中文**汇总。区分 `full-stack`、`contract-backed`、`mock-backed`／`app-mocked`、`backend-only`、`smoke-only` 和 `blocked`；报告已生成不等于测试通过。dirty 本地证据不代表精确 PR head 的 CI 证明。

非交互检查输出过长时，[有界验证输出](sbtd-workflow-onboard/templates/skills/project-validation/references/test-reports.md#bounded-terminal-output)在通过时仅显示短汇总，失败时显示摘录及私有完整日志路径。它不替代 runner 的正式报告。

**UI 视觉验收须看真图。** 查看真实渲染的 PNG 或截图，确认无裁切、断行或越界。源码或 DOM 检查不能单独通过视觉验收。

Agent 编写的执行汇总统一使用[固定中文报告模板](sbtd-workflow-onboard/templates/skills/project-validation/references/run-summary.zh-CN.md.template)：结论与统计、运行信息、命令、BDD／范围、逐例结果、失败与复跑、API URI 覆盖、产物与状态、限制。保留失败轮次及源码／部署边界；无法提供的字段必须写原因，不填造数值。覆盖率评分作为附录，不能替代执行结果。历史报告不改写；已有证据的重新排版须另存并标明预览，不代表新的测试运行。

| 资产 | 目标项目中的默认位置 |
|---|---|
| BDD 源 | 项目既有 `.feature` 约定；无约定时使用中文场景正文与英文结构关键词 |
| Playwright 测试 manifest | `tests/e2e/manifest/`，显式传路径，不使用生成器的根目录默认值 |
| Playwright 留存报告 | `tests/e2e/reports/html/` |
| API 报告 | `tests/api/reports/` |
| Maestro flow／报告 | `maestro/flow/`／`.maestro/reports/` |
| Unit 报告 | 优先项目约定；需要报告而无约定时用 `tests/unit/reports/` |
| SBTD 任务本地证据 | `ai/tasks/**/reports/`，忽略报告，任务正文仍可共享 |

知识库 P1.1 生成只读目录与 smoke bundle；远端 Evidence Store／PR Check 和发布仍属于 P2。BDD `sync` 是另一条可写工作流。[知识库说明](sbtd-workflow-onboard/templates/skills/knowledge-base-integration/SKILL.md) · [证据契约](sbtd-workflow-onboard/templates/skills/project-validation/SKILL.md)

<details>
<summary><strong>可选工具与常见误区</strong></summary>

- Playwright 是项目依赖。Java 17+ 与 Maestro、可选 MCP 和 RTK 遵守相应安装选择；Skill 存在不证明其 CLI／server 在当前会话可调用。
- ADHD 结构只能显式启用。RTK 只压缩终端输出。详见[表达规则](sbtd-workflow-onboard/templates/skills/sbtd-task/references/presentation.md)。
- React Bits 是可选项目增强，不是 shadcn 必装依赖。Free registry 必须明确；付费 tier 需要已有授权及本地 key 处理。密钥不得写入聊天、示例或报告。[React Bits 范围](sbtd-workflow-onboard/REFERENCE.md#react-bits)
- `init` 不等于内容对齐；`reset` 不等于带恢复保证的升级。升级验收分别报告磁盘、协议和真实宿主加载；保留定制差异不等于完全对齐。
- 旧 Trellis／GitNexus 是迁移输入，不是当前工作流。正常初始化不建立 Trellis，也不执行旧资产清理。清理须展示清单再确认；备份保留与销毁另有边界。

</details>

<a id="reference"></a>
## 详细参考与手动入口

| 需要了解 | 入口 |
|---|---|
| 完整 Onboard 命令、范围与排障 | [SKILL](sbtd-workflow-onboard/SKILL.md) · [REFERENCE](sbtd-workflow-onboard/REFERENCE.md) |
| Bootstrap／init／reset／project-only 流程图 | [Bootstrap](docs/assets/npx-skills-global-onboard-install.md) · [Init](docs/assets/onboard-skill-init.md) · [Reset](docs/assets/onboard-skill-reset.md) · [Project-only](docs/assets/onboard-init-projects.md) |
| 升级／迁移／清理／恢复 | [升级](sbtd-workflow-onboard/REFERENCE.md#upgrade-alignment) · [迁移与恢复](sbtd-workflow-onboard/REFERENCE.md#migration-runtime) · [清理](sbtd-workflow-onboard/REFERENCE.md#cleanup-runtime) |
| 全局／项目规则 | [全局模板](sbtd-workflow-onboard/templates/agents/AGENTS.global.md) · [项目模板](sbtd-workflow-onboard/templates/agents/AGENTS.project.md) |
| 发布历史／监控版本 | [中文变更日志](CHANGELOG.zh.md) · [English CHANGELOG](CHANGELOG.md) · [ENTRYPOINT](ENTRYPOINT.md) · [双语发布／标签模板](docs/release-notes-template.md) |

<details>
<summary><strong>Bootstrap 后手动执行，或从已克隆仓库启动</strong></summary>

将 `SBTD_ONBOARD_DIR` 设为**实际安装包目录**，并先准备所需依赖。首先审阅计划：

```bash
python "$SBTD_ONBOARD_DIR/scripts/onboard.py" plan \
  --platform codex --projects-root /abs/project-one,/abs/project-two --json
```

审阅并批准相同范围后，再执行：

```bash
python "$SBTD_ONBOARD_DIR/scripts/onboard.py" init \
  --platform codex --projects-root /abs/project-one,/abs/project-two --yes --json
```

已克隆仓库时，也可以启动完整交互式安装器：

```bash
bash install.sh
```

```powershell
pwsh -File .\install.ps1
```

Project-only 使用 `bash install.sh --platform codex --init-projects /abs/project`，或 `pwsh -File .\install.ps1 -Platform codex -InitProjects "C:\work\project"`；与普通 `--projects-root`／`--action` 选择互斥。根安装器正常 `init`／`reset` 带 `--yes`／`-Yes` 而没有项目路径时，表示 **global-only**，不隐式选择 cwd。确认参数只批准所选操作，不绕过冲突，也不授权迁移。

</details>

<a id="repository"></a>
## 仓库与维护

| 路径 | 职责 |
|---|---|
| `README.md`／`README.zh.md` | 英文与中文阅读入口；详细契约留在链接指向的源文件 |
| `sbtd-workflow-onboard/` | 自包含可安装 Skill：运行实现 `scripts/`、载荷 `templates/`、镜像 `assets/`、catalog 与参考说明 |
| `sbtd-workflow-onboard/templates/skills/home/` | 内置 [Home Repo 技能与 CLI 契约](sbtd-workflow-onboard/templates/skills/home/references/home-repo-spec.md)；仅限显式调用 |
| `sbtd-runtime/` | 可选的本地统计运行时与契约，含可运行的 Dashboard `serve`（[安装与使用](sbtd-runtime/docs/install-and-use.md)）。不随 Onboard 安装或复制；须安装文档所列依赖后，从仓库根目录手动启动 |
| `install.sh`／`install.ps1` | 根安装入口；source root 是 Onboard 目录 |
| `ENTRYPOINT.md` | 已追踪的版本监控基线与可恢复维护入口 |
| `docs/lessons.md` | 必读 lessons 短入口，按需读取 index／topic 详情 |
| `prompts/automations/sbtd-workflow-tools-version-check.md` | 版本化 automation prompt，不等于 live automation 已更新 |
| `prompts/automations/references/` | 版本检查每轮必读的权限范围与按主题加载的兼容性清单 |
| `.github/workflows/validation.yml` | 项目原生验证矩阵 |

本摘录仓根 `AGENTS.md` 是**可选、被忽略、仅本机保留**的规则，不是项目模板，也不是新 clone 的前置条件。根 `.gitignore` 与[目标项目模板](sbtd-workflow-onboard/templates/project/.gitignore)有意分开：

```gitignore
.DS_Store
/.sbtd
/docs/handoffs
/ai/tasks/**/reports
/graft
/.graft
__pycache__/
/.pytest_cache/
/.ruff_cache/
node_modules/
AGENTS.md
.chrome-devtools-mcp/
.playwright-mcp/
```

Ignore 不会脱敏、不取消已有 tracked 状态，也不授权删除。任务报告默认本地留存；发布证据必须先脱敏并单独确认目标位置。**本配置源仓不生成 `.feature` 文件**；持久行为规格使用 Markdown 与现有测试。

源文件变化时，同轮评估两种语言的 README、[英文 CHANGELOG](CHANGELOG.md)、[中文变更日志](CHANGELOG.zh.md)和[版本化 automation prompt](prompts/automations/sbtd-workflow-tools-version-check.md)。两份变更日志逐条对应，版本、日期、顺序、事实、URL、提交SHA和代码标识相同，仅正文语言不同；同步更新最上方未发布章节，保留已发布历史。普通改动**不**同步已安装副本或 live automation。仓库维护 `sync`／`同步` 需要明确授权；`update`／`更新` 推进监控基线并归档已分析更新。它们不是 Onboard upgrade，也不是 BDD sync。

仓库固定 `sync` 范围可以复制包含 Home 载荷的 Onboard 包，但不会单独安装或激活 `home`，不会写入 OMP 命令，也不证明宿主已加载。安装使用 Onboard 的正常 catalog 流程。

版本检查自动化采用精简主prompt、每轮权限清单及按需影响检查。先核对Orca分配的工作区并保护已有改动，区分证据不可用与“没有更新”，官方工具始终以 `ENTRYPOINT.md` 为固定基线。原始 tag 或包版本与比较版本分别记录。没有已确认的未发布CHANGELOG章节时，发布条目建议留在 `UPDATE.md` 或本轮输出，不由自动化猜下一tag。

DSH 使用仅 npm `dist-tags.latest` 通道（含 `-rc`）。OMP 或 DSH 有可分析新版本时，只通过公开远端只读核对 `KunoLu/sbtd-plugins` 的 4 个固定路径，不读本机兄弟仓。兼容提示不阻断 `640-skills`，也不改本仓宿主验收钉。修改这些源文件不会更新 live automation，后者仍须明确 `sync`。

原生全量命令仍为 `python -B -m unittest discover -s tests -p 'test_*.py'`。CI 自动发现完整 Linux 集合，按逐例实测耗时权重分为互不重叠的分片：无fixture的用例逐个分配，类级／模块级fixture保持同片，缺少权重的用例按中位数估算并在各分片清单中列出；Windows 将原生范围分片，消除 PowerShell／Unicode 选择器重叠；macOS 保留原生范围。既有检查名称聚合全部必需分片，任一失败、取消或缺失均不能通过。最低 TOML 编辑器检查使用不同依赖版本，仍独立保留，不当作重复。逐例耗时、skip 原因和中文结果摘要保存为 CI artifact。精确范围见 [workflow](.github/workflows/validation.yml) 与[运行器](tests/run_ci.py)。源码检查、安装副本检查、真实宿主加载与发布验收仍是不同层次的证据。

Linux CI 另用 Python 3.10 执行 Bash 安装器预检与隔离的 OMP 写入器，验证该版本的导入隔离和 UTF-8 输出。

不依赖完整清单的迁移边界测试仅缩小安装输入：仍保留完整 Onboard 启动器包、多个兄弟 Skill 和全部文件路由操作；完整清单生命周期与已安装副本测试继续作为独立锚点。每个阶段仍调用真实迁移／恢复 API 并重新执行安全校验；小型夹具不授权缓存通过结论、复用回执或省略漂移场景。总 runner 成本与并行墙钟等待分别比较。

Windows 必需原生检查（ACL、junction、Unicode、PowerShell 及已启用的大小写敏感路径）、Linux 大小写敏感检查以及 macOS 大小写别名和目录 ACL 检查必须实际通过；仅被选中不够，skip、子测试跳过或预期失败都会阻断必跑用例。

CI artifact 按原生运行 attempt 保留，不覆盖失败记录。部分重跑可沿用同一 SHA 已成功的分片；聚合取各分片最新报告，拒绝较新的失败或同 attempt 重复证据，并核对分片并集完整且不重叠。skip 总数按原生事件统计，包含被跳过的子场景，可能不同于父例状态计数；子测试跳过单独记录，不能覆盖失败。跨轮对照保留子场景身份与理由。

Windows 使用四台并行执行器：托管账户运行四个加权分片，第四台另用一次性普通用户运行一个短分片。普通用户分片执行原始 ACL 调和用例；聚合必须取得同一提交、零跳过的原生结果。Linux 使用三个分片。macOS 使用两个加权原生分片，各保留 40 分钟上限；`macos-bash-installer` 核验两片的合计覆盖范围。下载完整成功的原生报告集合后，可执行 `python -B tests/run_ci.py --platform windows --output <downloaded-reports> --refresh-weights` 刷新调度输入（Linux、macOS 分别使用 `linux`、`macos`）。刷新要求非空源码修订身份及无歧义、完整互斥的最新 attempt 集合；重复测量或非规范分片文件名会被拒绝。权重只影响分配，不决定是否执行用例；行／分支覆盖相同本身不足以删除行为或平台边界测试。

<a id="license"></a>
## 许可证与致谢

仓库原创与 bundled 原创内容使用 [Apache License 2.0](LICENSE)，包内分发 [Onboard LICENSE](sbtd-workflow-onboard/LICENSE) 与 [NOTICE](sbtd-workflow-onboard/NOTICE)。第三方镜像保留各自许可证和固定来源；衍生的 [seo-geo NOTICE](sbtd-workflow-onboard/templates/skills/seo-geo/NOTICE) 记录上游来源与本地修改范围。
