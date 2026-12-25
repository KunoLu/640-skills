# 变更日志

本文件按 Git tag 记录用户可见变更，最新版本位于最上方。未发布章节在创建对应 tag 后补充发布日期。

[English](CHANGELOG.md) · 简体中文

中英文变更日志逐版本、逐条目保持一致，仅语言不同；版本号、日期、链接、提交SHA和代码标识保持一致。未发布内容在两份文件中同步维护，历史事实不因翻译改写。

## v2.3.1（未发布）

### 移除

- 退役仓内 Orca 定时版本检查资产（`ENTRYPOINT.md`、`prompts/automations/`、顶层 `archive/` 中的历史 `UPDATED-*.md` 归档及双语 README 的配套监控维护说明）。工具版本日常跟踪迁出本仓库。移除两份孤立短桩 PRD（`SBTD_Runtime_API_and_Local_Dashboard_PRD_v0.1.md`、`sbtd-workflow-v2-entrypoint-monitoring.md`），将两份 KPi 历史同步文档移至 `docs/archive/`。Onboard 与运行时仍能识别 Orca 托管的 `CODEX_HOME` 与工作区。

### 修复

- 将 `sbtd-runtime/dashboard` 的构建依赖 `vite` 钉版升级至 `6.4.6`，传递依赖 `semver` 升级至 `6.3.2`，以通过 `npm audit --audit-level=high` 门禁。用 Node `22.20.0` 重建后，`static/` 产物字节与 ADR 0002 体积预算均保持不变。([PR #252](https://github.com/KunoLu/640-skills/pull/252))
- 补充回归契约，确保 `dsh` 不纳入 640-skills 平台枚举、参数归一化与 `catalog.json`。([PR #251](https://github.com/KunoLu/640-skills/pull/251))

## v2.3.0（2026-12-15）

### 变更

- 将 [v2.3.0-rc.3](https://github.com/KunoLu/640-skills/releases/tag/v2.3.0-rc.3) 晋升为正式版，安装指南改用 `v2.3.0`。相对 rc.3 仅更新发布文档；安装器、运行时和运行时契约发行标记均不变。运行时契约发行标记仍为 `v2.3.0-rc.3`。
- **从 v2.2.0 升级：**15 个保留的外部技能锁定到 `2026-12-11` 基线。目录包含 15 个内置和 15 个外部技能，其中 9 个内置、6 个外部可自动路由，合计 15 个。先[预览受管退役](sbtd-workflow-onboard/REFERENCE.md#retired-skills)：`ui-ux-pro-max`、`ponytail`、`ponytail-review`、`ponytail-debt`，以及精确匹配的 14 个 `caveman`/`cavecrew` 目录。`cleanup-legacy` 仅在显式确认并私有备份后移除核验通过的副本，可凭匹配回执回滚。保留 `ponytail-audit` 与 `rtk`。
- Antigravity App 与 `agy` CLI 成为 Onboard 一等平台。D6-A 新增五端全局规则安全落位。Home Repo 仅手动调用：OMP 用 `/skill:home <args>`，Codex 用 `$home`，Antigravity 用 `/home`。
- 运行时验收钉为 `codex@0.177.4` 与 `omp@19.6.1`。OMP `19.6.1`、Codex `0.177.4` 与 Antigravity CLI `agy 1.5.30` 均在各自记录范围内通过真机核验，未单独实测 Antigravity App 界面。Claude Code 与 Kimi Code 的 CI 契约已通过，仍为 `pending-real-host-smoke`。

### 修复

- 结项 [impeccable#1408](https://github.com/pbakaus/impeccable/issues/1408) 的下游跟踪。同步基线包含上游对 live-poll 提示、过时注释和 Svelte 会话重置范围的修复。上游有意保留 Windows 的 `IMPECCABLE_DOWNLOAD_BASE` 覆写行为，下载仍须通过校验和验证。

按 D4-A，[KunoLu/sbtd-plugins](https://github.com/KunoLu/sbtd-plugins) 的适配与发布独立进行，不阻断本次 GA。源码发布不会安装、同步、升级、迁移或清理既有宿主。下方 rc.1 至 rc.3 各节记录累计变化。

## v2.3.0-rc.3（2026-12-15）

本预发布更新了两端运行时验收钉并记录多仓验收证据。rc.3 发布时未标记为 Latest；当时 `v2.2.0` 仍是最新正式版。Claude Code 与 Kimi Code 的 CI 契约已通过，当时仍为 `pending-real-host-smoke`。按 D4-A，`sbtd-plugins` 迁移不阻断 `640-skills` GA。宿主边界与发布门禁见[候选验收记录](ai/tasks/v2.3.0-rc.3-stress-and-downstream/task.md)。

标注标签对象 `ca337e76db0a4dbdc534fafb142bbacd22b4298c` 指向 [PR #249](https://github.com/KunoLu/640-skills/pull/249) 合入的 `8dc83349cc8ec8004e6b9c6bbaf422d569e9570f`。该提交的 [main 推送 CI #49513899088](https://github.com/KunoLu/640-skills/actions/runs/49513899088) 未受影响的 13/13 项作业全部通过。托管 [`macos-shards (1)` #152435419097](https://github.com/KunoLu/640-skills/actions/runs/49513899088/job/152435419097) 排队满 15 分钟被 GitHub 取消（`steps=0`），连带下游 `macos-bash-installer` 失败。在同一精确 SHA 的本机隔离 macOS 环境补跑 `compileall`、`/bin/bash -n install.sh`、macOS 分片 1 和 2 及 `--verify-reports`，每步退出码均为 `0`，共 1,225 项不重叠用例、0 失败。

### 新增

- 记录 T3.1 下游预验与迁移清单：`omp-sbtd` 四项投影或 Schema 阻断，以及 19 份 `dsh-sbtd` 手册对比（10 变、9 不变）。未运行下游迁移。
- 记录 T3.2 多仓黄金路径、桌面和移动真图 PNG 视觉验货、多 worktree 锁竞争验收。披露 OMP、Codex 与 AGY 的访问限制，以及 Orca 的只读检查边界。

### 变更

- 运行时验收门禁要求 `codex@0.177.4` 和 `omp@19.6.1` 双端通过。双端已通过隔离只读冒烟与版本重放；证据不覆盖审批拒绝、MCP、失败或中断。旧冒烟记录保留在历史中。
- OMP 导入 CLI 接受 `--host-version`。打开事件库前核对参数与会话版本；不传该参数时保留既有导入行为。
- 四份运行时顶层契约对齐 `v2.3.0-rc.3`，Dashboard 随面板清单 `1.1.1` 重建。事件和 API schema、导出操作的发行标记均不变。

## v2.3.0-rc.2（2026-12-15）

本预发布新增了 Antigravity 接入、五端全局规则与纯手动 Home Repo 技能。没有改变运行时验收钉，也未自动更新既有宿主。Claude Code 与 Kimi Code 的 CI 契约已通过，当时仍为 `pending-real-host-smoke`。已验证的宿主边界见[候选验收记录](ai/tasks/v2.3.0-rc.2-release-acceptance/task.md)。标注标签对象 `b3cfd61cb0499be96d49b019a834b022401b3cd6` 指向 `b88ed3831ed199ff9fe1cf0cd495f92eb5e39e26`。

### 新增

- 支持原生配置根已存在的 Antigravity（`agy`），包括仅安装 App 的环境。Skill 单目录落位，只读提示潜在遮蔽，不写 MCP 配置，不经 npm 安装 CLI。
- 预览五端全局规则目标。要求已有原生配置根，保护未获授权的自定义规则，并支持凭私有多文件回执回滚。对显式 `/home` 纳管的工作区豁免单仓联邦禁令，不绕过授权。
- 将 `home` 纳入全局纯手动技能，支持只读 Git 寻址、绑定计划审批、私有团队路径与交接。它是第 15 个内置技能；自动路由仍为 9 个内置加 6 个外部。
- 对 PRD v1.3（SHA-256 `d1840859da731b6bc4a473c1839ad5a7785c6aa47d4818f706eccd3bc076df79`）采用方案 1A + 预留 `omp-command`：OMP 使用原生 `/skill:home <args>` 保留引号。不分发或写入 Markdown wrapper，不注册 `omp-command`，保留 schema 预留类型。

### 修复

- `--yes` 不询问或隐式批准跨宿主同步；交互询问包含其他宿主缺失的规则。Skill 目录覆写优先于所选平台默认路径。写入前拒绝不安全路径或无法重放的规则权限。
- Home Repo 可在 `.git` 已就位后继续完成经验证的中断 checkout。获批续接前不得按路径纳管或重建其软链。发布克隆前重新核对批准与 Git 忽略保护。按 manifest schema 的定位符规则验证 team origin 原值，不改写。
- checkout 最后清理中断后仍可核验并续接。Windows 可清理废弃私有暂存中的只读 Git 文件；两种 Home scope 均允许无 origin 的仓库记录 `remote: null`。
- 显式 `--global-agents-path` 将检查限制在选定规则范围内，不探测受保护的 Gemini 目标。
- 隐藏已部署 Onboard 包内的嵌套技能入口，独立安装时恢复标准文件名，并在获批升级时移除旧嵌套入口。
- 让 Shell 安装器引导兼容 macOS 系统 Python 3.9。Home 的只读 `launch` 接受 `antigravity` 作为 `agy` 的别名。记录 Codex 与 OMP 已验证的访问边界。`agy 1.5.30` 的 `--sandbox` 拒绝终端读写未登记的外部路径，但不限制默认或 `--mode auto` 会话通过内置文件工具访问。

## v2.3.0-rc.1（2026-12-12）

本预发布的标注标签对象 `bb4a1f01c3ccf24f37a2e2292cd13daa3a70a09f` 指向 `cf80e3a3e6ff13d33606922b89577c8c794a78c9`。

### 变更

- 将 15 个保留的外部技能锁定至 `2026-12-11` 上游提交。通过可重放 Overlay 校验原样树和分发树，将 9 个技能锁定为纯手动调用，并为 Impeccable 加入渲染证据要求。
- 停止在 ENTRYPOINT 与版本检查自动化中监控 Caveman。保留 RTK 和 `ponytail-audit`。将退役的 `ponytail`、`ponytail-review`、`ponytail-debt`、`ui-ux-pro-max` 和精确匹配的 Caveman 家族报告为 `retiredSkills`。仅经确认的 `cleanup-legacy` 可以移除验证通过的副本，且先在私有 vault 备份。可凭回执回滚。
- 允许已验证的退役技能含 Python 字节码，备份和回滚仍保留这些字节。遇到空缓存目录、含用户文件的缓存目录或自装同名技能时，阻断整批并保留原件；提示如何移开自装副本并重新规划。
- 精简两份中文 AGENTS 模板，保留标题和安全门禁。移除退役技能路由，UI 视觉验收须查看真实渲染的 PNG 或截图。
- 保留全部 14 个内置技能，将六个入口的细则下沉至引用文档。Onboard、知识库集成、Web UI 生成、Maestro 移动端 E2E 和 SEO/GEO 改为纯手动；自动路由仍为 9 个内置加 6 个外部技能。
- Web 与移动端关键路径须查看真实 PNG 或截取帧进行视觉验收。记录图片路径或截图受阻原因；DOM 与源码检查不能替代阅图。
- 为 `project-validation` 增加有界输出运行器：通过只显示一行短汇总；失败显示摘录并在私有目录保留完整 UTF-8/LF 日志。原生报告独立保留。

### 修复

- 修复 OMP `19.4.11+` 的 Onboard 与 upgrade 探针：原生扩展开关键缺失时继承；非空 `disabledExtensions` 叠加此前的禁用项；显式 `disabledExtensions: []` 重置禁用项；`enabledExtensions` 可局部重开扩展。每个原生开关都必须是由非空白字符串组成的单层列表。静态发现拒绝动态或不支持的扩展配置，不猜测哪些提供方已启用。([#241](https://github.com/KunoLu/640-skills/pull/241), `T1.5b`)


## v2.2.0（2026-12-11）

### 变更

- 将 [v2.2.0-rc.3](https://github.com/KunoLu/640-skills/releases/tag/v2.2.0-rc.3) 晋升为正式版，安装指南改用 `v2.2.0`。相对 rc.3 仅更新发布文档；安装器、运行时及运行时契约标识均不变。
- **从 v2.1.0 升级：**工作流不再分发 Graft 启动器，也不再配置 Graft MCP 服务和 hooks。保留仍被注册引用的安装，替换前先[预览退役](README.zh.md#graft-retirement)。源码发布不会迁移既有宿主。下方 rc.1 至 rc.3 各节记录完整累计变化。

## v2.2.0-rc.3（2026-12-10）

本预发布版涵盖所交付工作流的 Graft 退役。[PR #234](https://github.com/KunoLu/640-skills/pull/234) 合入 `12500b0e096d451491fc4dfd1037aace8b288a48`，该提交的 [main CI](https://github.com/KunoLu/640-skills/actions/runs/48532489809) 共 15 项作业全部通过。此前的[宿主基线](ai/tasks/v2.2.0-rc.3-host-baseline/task.md)不等于提供 Antigravity CLI 适配器，也不证明现有宿主已升级。
rc.3 发布时未标记为 Latest；当时的最新正式版仍是 [v2.1.0](https://github.com/KunoLu/640-skills/releases/tag/v2.1.0)。该发布未执行安装、同步、迁移、注册退役或备份处置。

### 变更

- 普通 `init` 修复无效 Skill 时保留选定宿主注册依赖的脚本。POSIX 条件链结束后无条件执行 `unset NODE_OPTIONS`，不再阻断无关目录替换。
- 显式升级探针缺少宿主协议和加载证据时不能报告对齐。Codex 使用所选账户和注册声明的 HOME；即使目录名像 profile，OMP 也采用已核实的 agent 目录覆盖。
- Windows 清理准备失败会标明保留对象，不把半成品当作备份。部署 smoke 分开报告临时目录清理失败和 `check-projects` 启动失败。
- reset 和宿主探针区分 npm/npx 选项、子命令及其数据参数；核对脚本 shell 与解释器入口，不再用错误目录解析 workspace 或 Bun 的相对入口。
- npm 子入口或显式 `--node-options` 预加载无法确定或依赖普通 Skill 时，reset 保留该 Skill。带包名的本地来源相对于 npm 启动目录解析，远程压缩包无需本地 cwd。宿主探针按完整 scoped 包名匹配，版本范围含空格时也如此。
- 直接 Node 注册和 npm 生命周期脚本在预览与发布时同样保护普通 Skill。reset 检查显式声明的 `NODE_OPTIONS` 而不披露其内容，并区分隐式本地目录包与 GitHub 简写。
- 退役检查保护 Node 裸模块预加载、环境文件启动、导出的 `NODE_OPTIONS`、npm 安装生命周期和无法展开的 OMP 执行路径。宿主探针对参数及环境声明中的相对执行路径按实际提供方的工作目录进行核验。
- `macos-bash-installer` CI 检查改为核验两个加权原生测试分片，不再要求整个套件在单个 40 分钟窗口内完成。两个分片都须通过，且须不重不漏地覆盖原范围。
- 恢复区分目标发布与保留对象处置：处置失败不能在重试后变成恢复成功。升级核验也区分文件或 Skill 内容匹配与处置完成；即使字节相同，无法确定归属的写入仍阻断恢复。
- 安装器预检涵盖所选路径间接调用的写入组件。PowerShell 直调可转发工作流参数，前置检查阻断时不再继续可选安装。
- Windows CI 使用临时普通用户验证受权限限制的调和流程。原用例必须同时证明目录不可列举、按已知路径仍能发布证据；管理员身份运行或跳过用例均不能放行。
- macOS CI 要求实际执行 Claude 路径大小写别名与原生目录 ACL 回归用例。跳过的子测试不再覆盖已记录的失败，也不能作为必跑原生用例通过。
- 有界身份检查现在直接从已固定的元数据核实链接工作树的注册关系，不再让 Git 重新发现现场仓库。布局不受支持或配置无法核实时，既不继承身份，也不创建本地身份；普通 Git 查询不变。
- 版本检查自动化不再监控 Graft。删除 `ENTRYPOINT.md` 监控表和版本汇总中的 Graft 行、已发布 pin 同步例外，以及 Graft 专属的范围与影响检查。`update` 不再有跳过 Graft 的分支，自动化也不再查询 `nanonets/graft` 或 `@nanonets/graft`。本条不改变已发布工作流中固定的 Graft 运行时。
- **不兼容变更：**移除 Graft 安装器、启动器、MCP 接线和 hooks。既有 Codex／OMP 配置仍可能引用已移除的启动器。项目 `graft/` 和 `.graft` 继续忽略；不自动删除项目数据、遥测文件或全局 npm 包。
- 用 `graftRetirement` 检查选定配置域。优先在明确确认的 reset 或 upgrade 计划中退役已证明归属的条目。若 Onboard 已被替换，使用 `cleanup-legacy` 重新生成计划。归属不明且指向缺失或即将被替换的启动器时，阻断 reset 和 upgrade。全局变更可能影响其他项目。仅凭私有备份与匹配回执恢复，见[退役与回退](sbtd-workflow-onboard/REFERENCE.md#codex-and-omp-wiring-and-deployment)。
- 移除共享启动器须分别提供各已知依赖域的退役证据。一个宿主的回执不能替代另一配置域的确认。
- Windows 退役保留字节和原生访问权限。加密、命名数据流、扩展属性或不支持的权限描述符导致无法完整恢复时，在备份或替换前停止。私有备份不继承目标权限。若 rc.2 原件保存在项目内，保管人可将私有副本显式绑定到回执记录的原路径与校验和。
- 安装器在改动文件前拒绝不具备退役规划能力的旧安装源。普通 `init` 修复无效 Skill 时，若会移除选定注册仍需的可执行依赖，则保留目录。已识别但原先就缺失的主启动器本身不阻断修复，也不授予退役权。仅凭现场字节相同，不得删除文件，也不能认定已中断的写入成功。
- 根安装器在安装、清理、迁移、升级或恢复写入前拒绝混装或过时的写入组件。检查涵盖 OMP 使用的权限模块，以及迁移中保管原件、写入 smoke 报告的组件。仅有兼容入口不够，历史只读检查仍可使用。
- Bash 和 PowerShell 的 OMP 安装流程使用隔离的 Python UTF-8 模式执行 MCP 写入，支持 Python 3.10。配置落盘后，重定向输出可正常报告非 ASCII 的服务器名和路径。
- 回退作用于所选回执中全部符合条件的恢复项，包含混合清理中的非 Graft 变更。回退成功后原确认失效，再次退役须重新计划并确认。仅含宿主的升级范围可核验所选宿主状态，不宣称执行了写入。
- 退役注册前须确定启动器状态。回退会复核每个启动器原先存在或缺失的状态，不会启用后来占据空路径的程序。兼容的 rc.2 清理重试可完成原已批准的工作，但不因此获得回退权限。
- Windows 混合执行旧资产清理与退役时，若无法完整回退两类操作，将在任何写入前停止。目标文件身份改变会使退役确认失效，即使替换后的字节和权限相同。
- 组合 reset 的确认绑定已展示的外部 Skill 动作和写入前内容。可选配置变更与外部迁移在写入前核对已知的依赖和目标冲突。
- OMP reset 撤回已有外部 Skill 或 Caveman Skill 后，重新核对启动配置；没有后继的旧名称也须复查。若新出现的 dotenv 文件使选定范围无法确认，受影响的事务停止并尝试恢复原件。
- 外部 Skill 安装若在首次撤回或发布目标前失败，回执报告 `aborted-before-commit`，不再误报回滚。若遗留私有文件，回执列出其路径。
- 基于已签名历史的 OMP 后续批次可通过 `--followup-retirement-plan` 和 `--followup-retirement-receipt` 绑定另行确认的注册退役。两项凭据只证明这次状态转换，不授权后续写入。
- 当原清单要求保留的 Onboard 包已被一次原生升级替换时，历史清理可显式绑定该升级。第 2 版回执如实记录这次转换，不声称包内容未变；须另行预览并确认。其他保留资产及第 1 版回执仍按原契约校验。
- 第 2 版恢复绑定清理前刚测得的权限及对应的本次原件。较早迁移备份即使内容相同，也不能证明当时的权限。
- Linux 的第 2 版目录清理保留原目录，不发确认 ID：当前备份不能证明保全了不可见的文件系统元数据。第 1 版不变。
- Linux 独立退役拒绝修改带扩展 POSIX 访问 ACL 的注册文件，避免丢失指定用户或组的授权。macOS 原生 CI 时限调整为 40 分钟，必跑范围包含原生 ACL 检查。
- 仍包含退役操作的迁移计划须重新生成。历史 `verify` 要求签名将精确前驱绑定到当前执行后继，否则返回 `version-conflict`。按资源报告字节或可信权限漂移，不重跑 smoke，也不授权写入。仅凭字节相同不能证明权限未变。
- 迁移验证产物已验证时，摘要仍可保守报告 `not-verified`。任何项目摘要为 `not-verified` 时，总体验证结果不能报告 `verified`。
- 新部署和现态调和执行本地只读 `check-projects` 并复核封存的写入目标。迁移等待单独清理时，此检查只认可原 manifest 和成功 apply 回执绑定到选定项目的 `.trellis` 原件。它不证明业务 API、宿主或模型验收通过。
- 恢复不再仅因现态调和发现匹配字节就删除或覆盖文件。无独立写入证明则保留该文件，不影响其他已证明的写入。
- Windows 退役预览除核对原访问权限能否恢复外，还须证明暂存内容直到发布时都保持私密，否则不签发确认。
- 在 macOS 上，独立退役先核对原生 ACL，再信任凭证或复制原件。旧升级的失败记录不能仅凭内容匹配，就授权回退后来替换的对象。
- 即使启动器缺失，OMP reset 也要检查选定会话。独立退役时，仅含空白的 agent 目录覆盖值按未设置处理。
- Windows 退役在首次写入前保护每个私有备份和日志文件。升级恢复不把字节匹配或重试标签当作发布证明。目录恢复在发布前重新核对前驱；Caveman 回退时，若保留原件的内容已变，则保留现场。
- 安装器先检查退役范围，再修复 CLI。为已签名迁移的后续批次清理时，须在执行前核对候选；嵌在普通 MCP 清理候选内的退役不能提供所需的独立退役回执。
- Linux CI 增加 Python 3.10 下的 Bash 安装器预检。Windows 私密性检查覆盖第 2 版转换日志、绑定 Git 临时索引和两种 smoke 报告。
- 在 Windows 上，部署 smoke 在启动 `check-projects` 前创建并核验自己的私有临时 HOME，不再依赖该目录从证据 vault 继承合适的 DACL。
- 在 Windows 上，新部署的包目录为当前用户设置受保护、可继承的权限。后续部署可核验这些包，无需改动既有安装的权限。
- Windows 转换日志更新时保留并发写入。部分部署可为成功项目发布回执，不因无关失败项目的批准文件变化而阻断。第 2 版清理回执不得包含已确认转换范围之外的资源。
- OMP 初始化自身创建父目录时，仍保留已确认的首次规则镜像。探测选定的自定义 OMP 配置域不再依赖无关的默认目录。
- 退役不会漏掉 NTFS 上仅大小写不同的目标。无法确定 OMP 项目配置或启动器命令时，不据此授权修改注册或撤回启动器。macOS 升级退役先核验备份私密性，再复制注册内容。
- 部分部署回执核对成功项目及其依赖的 OMP 输入。调和在最终扫描后复核前驱回执。只读升级核验无法验证某项退役备份时，仍继续核验独立资源。
- 仅项目迁移在不需要保护时拒绝写入 `.gitignore`。部分部署回执不再依赖仅失败项目使用的免写入模板。升级探针被拒时仍返回独立磁盘结果；无关默认 OMP 目录不可读时，不再阻断有效的显式配置域。
- 在 macOS 上，绑定的 Git 检查在复制元数据前核验临时目录和已打开目标文件的原生 ACL。在 Windows 上，v2 厂商清理不再把 `.trellis` 内容复制到未证明私密的第二棵目录树；v1 行为不变。
- 在 macOS 上，历史核验先检查原生 ACL，再向选中 checkout 之外的临时区写入保留的 ignore 规则。旧版厂商清理在复制原件内容前核验备份目录和已打开的文件，不沿用早先对 vault 的检查结果。
- macOS 清理在备份扫描后复核现场厂商文件。第 2 版清理在复制非厂商原件前证明私密性；恢复在重放访问权限及发布前复核暂存区。handoff 重放 ignore 规则前也须检查临时区私密性。
- OMP 安装拒绝未绑定的 MCP 重定向。无法在所选会话中解析相对可执行文件或脚本时，不撤回启动器。直接绑定的 smoke 命令先拒绝范围外项目，不读取其可选元数据。
- Linux 升级退役在最终移除或替换现场注册前，重新核对已绑定的原件备份。
- Windows 的 handoff 核验可在私有临时目录中重放嵌套 ignore 规则，不改动工作树或 split index。无法证明临时目录归属或权限时仍拒绝继续。
- OMP MCP 菜单要求兼容的写入器，拒绝身份未绑定的新父目录。即使没有退役回执，reset 也保护显式选择的观测域。handoff 按目标工作树的忽略规则验证，不依赖用户级 Git 排除项。
- OMP 菜单保留渲染期间对既有 `mcp.json` 的原地编辑；根安装器拒绝使用不复核内容的旧写入包。
- 修复内置 Skill 时，若暂存期间有嵌套文件发生变化，安装器会在移动原目录前停止。reset 仍在检查完整原包之后核对所选注册。
- 若内置 Skill 在撤回时仍有用户编辑，发布前失败会把原目录连同这些编辑归还到空出的安装名；新占用者不会被覆盖。
- 普通 reset 暂时移开 Skill 链接后，会在发布前再次核对所选注册。若新注册依赖原链接，reset 会恢复链接，但不会覆盖新占用者，也不会改动链接指向的目录。
- 普通 reset 替换内置 Skill 目录时，也会在发布前复查所选注册。新增依赖会保留原目录，不相关注册不会阻止发布。
- Caveman 家族替换会持有所选退役锁直至发布或回退完成。reset 在替换成员或移除没有后继的成员前复查注册依赖。
- reset 在发布必需外部 Skill、处置已撤回的别名前复查所选注册。拒绝时保留既有回退行为与保管路径报告。
- Windows 后续批次核验包保管证据时，与调和发布使用同一份观察者记录；切换核验程序版本不再改变保管目录缺失时的判定。备份必须属于回执指定的部署批次和资源，历史回执也不例外。
- 后续部署可复查位于另一 Windows 盘符的已记录 OMP agent 目录。名为 `profiles/default` 或 `profiles/Work` 的目录不会被误认为 OMP 命名 profile。
- OMP 首装支持符号链接形式的 Codex 规则文件，以及已批准 Skills 祖先目录的大小写或 Unicode 别名。别名必须指向同一目录；目录被替换仍会阻断安装。
- Codex 退役检查使用所选账户的主目录解析 shell 注册和项目 hook。升级不能用调用方的主目录为另一账户的自定义配置提供证明。
- 普通部署中所有项目都失败时，失败回执仍记录已观测的写入及其备份引用。保留记录不要求失败项目通过 smoke 检查；manifest 或 apply 输入发生变化时，仍拒绝发布回执。
- PowerShell 工作流转发在调用 Onboard 前拒绝显式传入的安装器专属参数，包括 `-DryRun`；`cleanup-legacy` 仍支持指定 Skills 目录。
- 退役与宿主探测不再放行无法静态核实的 JavaScript 内联执行；判定注册无关前也会检查预加载和加载器路径。
- 退役和宿主探测检查 `npm exec` 的包与脚本操作数，即使全局 npm 选项出现在子命令之前。
- reset 预览现在会在撤回前报告普通 Skill 目录内的程序、脚本与加载器依赖，与发布时采用同一规则。普通数据参数不会阻止替换。
- 升级中断后，如待确认的 Skill 或 AGENTS 写入缺少发布凭证，错误会说明需要保全的现场和证据。重试与恢复仍不会仅凭内容相同认领写入。
- 若已记录新的恢复尝试，旧恢复意图不再授权写回缺失目标；真正的旧检查点仍可按原规则续作。
- 在 Git 工作树中保存私有交接前，操作者 Git 和绑定的原生 Git 都须确认目录已被忽略且未被跟踪。仅一方确认不能授权写入。
- Git 路径仅大小写相同时，不再据此认定 Windows 上的可执行文件相同。文件身份不同或无法证明时，两种大小写模式都必须保护交接文件。
- 厂商清理在启动卸载前复核现场和授权。macOS 独立清理和后续恢复在复制原件前证明目标私密；Windows OMP 探测同样在写入 Skill 内容前验证目标。
- 退役、checkpoint 替换和后续部署在最终变更时若不能验证必需的备份、权限记录或持久意图，会保全可恢复的原件。
- Windows 部署创建备份子目录时显式设置私有权限，不依赖权限继承。已有目录必须通过归属和访问检查，部署不会修改其权限。
- 会写文件的升级命令要求兼容的写入引擎。首次 OMP 安装必须沿用已批准的目录。所选观测域中的注册可以阻止 `init` 修复或 `reset` 覆盖文件，但不授予退役权限。
- handoff 保护须考虑继承的 Git 大小写设置。Windows 厂商清理在扫描现场后复核保留资产的授权。Linux 独立清理在启动厂商卸载程序前复核保留注册、私有备份和现场目标。
- 包替换和直接 v2 目录清理保全完整撤回原件，不把首次删除文件前的一次备份检查当作后续保全依据。保留目录及私有证据以供调和；定位记录不授予恢复或删除权限。
- Windows 直接清理在移动后核查失败时，尝试将同一原树放回，不覆盖已占用的名称。无法安全放回时，报告保留原树的位置。
- Windows 整树恢复在暂存树最终扫描后仍固定已核验的规范备份和权限附证，直至无覆盖发布完成。
- 受保护的包替换在发布前置检查和暂存准备结束后，再核对独立备份、撤回原树和定位记录；通过后才发布替代包并记录见证。
- Windows 受保护的包替换会保存私有成员证明，用于后续验收。相同的包摘要或只记录根目录身份的旧定位记录，不能替代撤回时的成员身份和原生变更时间。
- Windows 包替换为新备份副本中的目录和文件显式设置私有权限。已有副本未通过访问检查时，不改权限，也不直接复用。

## v2.2.0-rc.2（2026-11-25）

### 变更

- 术语以项目指定的术语表为准，默认使用项目根目录的 `GLOSSARY.md`。应用从旧 `CONTEXT.md` 提取的术语前，须展示精确差异并取得明确批准。不得自动迁移或覆盖旧文件。
- 普通 `init` 和默认 `check`/`plan` 不再为 Codex／OMP 创建、更新或移除全局 Graft MCP 定义，与 runtime 是否已验证可用无关。显式项目根仍维护项目本地围栏／图；图存在不证明宿主已接线。`reset`、`init-projects`、migration-context `init` 及显式 `--graft-hooks` / `--graft-retire-legacy` 保持既有契约和校验。普通路径不改动既有全局 Graft MCP/hook 配置，也不宣称完成整机退役。
- 将宿主验收固定为 `codex@0.171.0` + `omp@19.1.0`，要求两个宿主均通过，不再采用历史单宿主兜底。两者于 2026-11-23 完成 Air 隔离工具调用、入库与重复导入基础冒烟；旧云端记录保留于 `smoke_history`。仅版本匹配、旧报告和 parser fixture 均不是通过证据。本基线不证明完整审批／MCP／失败／中断矩阵或发布就绪，不升级既有安装，也不改变原 Astra 会话。
- 补充旧项目移除 Graft 的不兼容影响、移除前的归属核验及不覆盖后续编辑的接线恢复步骤。不自动更改宿主配置。

### 修复

- 两个根安装器现按所选动作生成确认前计划。`plan --action reset` 显示 reset 计划写入的全局 Graft MCP 目标；普通 `plan` 仍预览 init，不授权写入。
- 即使跳过 Graft 接线，安装 JSON 仍保留实际文件操作结果。两端根安装器在可选安装前检查所选来源是否支持按动作预览，预检不再隐式从调用者工作目录导入模块。
- 将四个 Linux 验证作业固定到提供 Python `3.12.10` 制品的 `ubuntu-24.04`，避免 `ubuntu-latest` 转向 Ubuntu 26.04 后的环境准备失败；Python／Node 版本、action SHA、原生平台覆盖、测试分片及报告失败门禁均保持不变。
- 在 Codex 导入边界规范化官方 `codex-cli` 版本标识，让存储事件、回执与能力 pin 使用同一版本表示；新增 CLI→入库／重放→能力判断回归，保留旧版／未知版／预发布版拒绝，并在重导入冲突时保全既有 raw-version 观察，不静默迁移。
- 随包交付 Phosphor 元数据及 Impeccable 平台参考文档原作的 MIT 全文。独立安装外部技能和显式升级均随技能交付适用的许可证和通知；来源 pin 与回退边界不变。
- 组装通知时保留只读来源模式；显式上游安装在替换受影响的两个技能前，按已审基线校验适用文件和仓库归属声明。
- 恢复已存在的只读技能目录时，先校验私有备份，再受保护地换入原件，不先删除正式目录。换入失败时保全原安装，或报告需处理的保全路径。
- 目录换入不覆盖意外占位，恢复重试核对退役路径及目录权限。撤销本批首次安装的只读目录时不放宽正式目标权限；安装器清理失败会报告遗留的暂存目录或备份目录。
- 来源工作目录清理失败时保留外部技能安装的实际结果；恢复预检返回私有 vault 中保全对象证据的内容摘要引用，不暴露对象路径，也不再因跨进程而丢失引用。
- 安装器自建来源工作目录中的只读内容可清理时，不再误报安装失败；确实无法清理时仍保留遗留路径及实际事务结果。
- Linux 可发布和替换只读外部技能目录，不向正式安装添加写权限。迁移运行模块不完整时重新返回结构化 `blocked` 回执，而非启动异常堆栈。
- 清理私有暂存与已核验退役技能目录中的只读子目录。直接调用暂存和提交接口时，在改动目标前拒绝含链接的路径；CLI 路径解析不变。macOS 原生 CI 增加外部安装器回归覆盖。
- OMP 无法判断目标会话租约或返回不完整的租约信息时，导入器在打开事件库前拒绝读取。
- OMP 会话含匹配的明确拒绝决议时，将用户拒绝与普通工具失败分开记录，不改写已有事件。


## v2.2.0-rc.1（2026-11-13）

预发布版 [v2.2.0-rc.1](https://github.com/KunoLu/640-skills/releases/tag/v2.2.0-rc.1) 已发布（未标记为 Latest，v2.1.0 仍为最新正式版）。annotated tag（tag 对象 `a918087fab900d32286874f713bb825408d74f45`）指向 `7f21401ae6c56acd5846ae6ae922111aba3af932`；该精确提交的[三平台 main CI](https://github.com/KunoLu/640-skills/actions/runs/43444776201)只跑一次，按作业名 13 个 job 全部成功，于 2026-11-13T22:54:30+08:00 跑完。

### 变更

- 将宿主验收门禁从 `codex@0.167.1` + `omp@18.18.8` 换为 `codex@0.167.1` + `omp@18.19.0`（codex 针不变）；omp 18.19.0 于 2026-11-12 通过真实冒烟（来源：云主机实测）。omp 18.18.8 冒烟记录移入 `smoke_history`，与既有 omp 18.11.1、codex 0.163.0 记录并列保留；ADR 0001 §8 决策与已发布变更日志条目不改写，旧版本标为 unsupported；固定一对版本、parser fixture 不算证据、至少一个宿主通过的兜底完成门规则不变。
- 受管 Graft pin 从 `@nanonets/graft@0.28.0` 晋升到 `@nanonets/graft@0.29.0`；Graft 仍标记为已弃用但继续支持。tarball URL 与 registry 核对的 integrity（`sha512-dYZA/fAI6f2uCt4OZiyAtDZ2itvD4cP1SkMwLwIa51LdEcHyPmeGwH/pbWE4qS2BfG/TqEbT6piHc+kcai/i4g==`，已对 npm registry 实测复核 0.29.0）随版本同步，`onboard_contracts.py` 的 `GRAFT_BUILD_POLICY_SHA256` 摘要随 `graft-build-policy.json` 资产变化更新。0.28.0 构建的代码图与 wiring stamp 会被拒绝：受管启动器要求 stamp 版本与 pin 完全一致，且 0.29.0 的 extract-cache 与 fingerprint sidecar 以自身包版本为键。本次升级后，须对每个已接线项目重跑受管项目设置（`init`/`init-projects`）重建图，再使用 MCP 或 hook。Codex hook 桥接合同不变——真实 0.29.0 包仍提供 `dist/claude/hooks.js` 并导出 `main(event)`，四个受管事件（`session-start`、`prompt`、`post-edit`、`stop`）均在。
- 受管 Graft 启动器对 MCP、hook、analyze 子进程新增 `TRAIL_CLOUD=0`、`GRAFT_NO_BROWSER=1`、`GRAFT_NO_RENAME_NOTICE=1`；既有 `DO_NOT_TRACK=1`/`DNT=1` 遥测关闭保持不变，不改动 Codex 全局配置。其中 `GRAFT_NO_RENAME_NOTICE=1` 经伪终端开/关对照真跑验证到会关掉被 pin 包的每日改名提示与每周升级建议；`TRAIL_CLOUD=0` 与 `GRAFT_NO_BROWSER=1` 在真跑中未能触发对应提示，开关有没有用没验证到——启动器的 analyze 只走只读命令，不经过登录和浏览器那条路。
- 修正 REFERENCE 中「根安装器转发 `--graft-hooks`」的说法：`install.sh` 在 `init`/`reset` 主流程对未识别参数直接报错，`install.ps1` 的 param 块无此参数；两个安装器仅在透传工作流模式（`migration`、`recovery`、`cleanup-legacy`、`upgrade`）转发剩余参数，其中只有 `migration` 注册该开关。迁移计划之外的用法，改为直接向已安装的 `onboard.py` 传 `--graft-hooks`。
- 新增 omp 语言工具检测与引导：`check`/`check-projects` 按标记文件与源码扩展名检测每个所选项目的语言（Python、Rust、TypeScript、Go、Julia；`scripts/sbtd_language_tooling.py` 的检测表可扩展）并给出命中证据，`check` 以 `languageTooling` 报告 omp 语言服务器与 `astGrep` 可用性。`init`/`init-projects` 只有在单独的 `--language-tooling` 同意下才写入展示的配置项（`~/.omp/agent/config.yml` 的 `astGrep.enabled`，以及为 omp 无内置服务器的语言如 Julia 在 `~/.omp/agent/lsp.yml` 追加自定义条目）；不带该开关则报告 `needs-confirmation` 与逐项跳过影响，不写任何内容。语言服务器二进制不由本流程代装，引导文案列出安装命令，并写明 omp 按启动目录解析项目根、pyright 需 `.git` rootMarker 两个注意事项。
- 用 16 个真实会话文件（2751 行，2026-11-13 核对）验证 omp 18.19.0 会话格式：所有跳过行都属于已知且有意跳过的类型（title、model_change、thinking_level_change、custom、custom_message、user 消息），928 对 toolCall/toolResult 全部正常映射、无解析失败，适配器解析逻辑不变。`omp_adapter.py` 模块 docstring、`docs/host-adapters.md` 与 `spec/r1.2b-host-adapter-scenarios.md` 补记 18.19.0 形状与逐类型跳过原因，`tests/test_omp_adapter.py` 新增脱敏最小 18.19.0 夹具与 6 项回归测试。
- omp 全局 `AGENTS.md` 目标改为遵守 `PI_CODING_AGENT_DIR`，语义与 omp 18.19.0 解析 agent 目录一致（已对真实宿主复核）：变量非空时，`check` 报告、`init`/`reset` 写入、迁移 `omp-global` 路由与 graft 部署计划统一使用 `<变量目录>/AGENTS.md`——相对值按进程当前目录解析，开头的 `~` 不展开，与宿主的 `path.resolve` 一致，`~/x` 指向（写入时会创建）当前目录下名为 `~` 的目录——目录缺失时创建。命名 profile（`OMP_PROFILE` 优先于 `PI_PROFILE`）生效时目标为 `profiles/<名>/agent/AGENTS.md` 并忽略该变量；仅变量未设或为空字符串时回退 `~/.omp/agent/AGENTS.md`（纯空白值对宿主是真实目录名），保持「默认根缺失则跳过且不创建」的既有规则。`PI_CONFIG_DIR` 指定替换 `.omp` 的 home 下子目录名；宿主按 `path.join(home, 值)` 拼接，绝对值也拼到 home 下，`..` 段可越出 home——解析器两者都跟随。解析集中在新函数 `active_omp_agent_dir`（`sbtd_omp_sources.py`），与 `active_omp_paths` 共用 config 根与 profile 规则；所有读写位置（`onboard.py` 的 check 报告与操作计划、`sbtd_migration_plan.py` 的路由审批与目标组装、`sbtd_graft_deployment.py` 的模板目标与 shared-root 判断）都走它。MCP 侧解析保留既有展开 `~` 的行为，`sbtd_language_tooling.py` 的 `config.yml`/`lsp.yml` 路径仍写死默认根，两处差异作为观察记入任务文件。


## v2.1.0（2026-11-12）

正式版 [v2.1.0](https://github.com/KunoLu/640-skills/releases/tag/v2.1.0) 已发布，并标记为 Latest。annotated tag（tag 对象 `7390b47ba44b1d8cb138e6b82769aeb9f3a0ac2d`）指向 `3c835303c23d59d3157ca84121a92f1bd87d4997`；该精确提交的[三平台 main CI](https://github.com/KunoLu/640-skills/actions/runs/43178920438)只跑一次，按作业名 13 个 job 全部成功，于 2026-11-12T16:10:33+08:00 跑完。

### 变更

- 在 rc.5 基础上把发布身份对齐 v2.1.0 正式版：README 横幅与安装 tag、契约发布标记（`sbtd-runtime/contracts/openapi.yaml` 的 `info.x-sbtd-release` 与四个导出 operation 的 `x-sbtd-release`，以及 `sbtd-runtime/contracts/capability-matrix.json`、`sbtd-runtime/contracts/metrics-catalog.json`、`sbtd-runtime/contracts/panel-manifest.json` 的 `release`）、OpenAPI info 摘要与 `sbtd-runtime/contracts/data-dictionary.md` 标题均改为 `v2.1.0`。字段和状态码不变；`manifest_version` 仍为 `1.1.0`，`info.version` 仍为 `1.0.0`。相关测试钉同步：collection refresh 断言改为该字段不存在，面板清单内容哈希钉更新。

### 已知上游问题

- 上游 `impeccable` skill（pin 在 `c1e0e5492fbb`）有 4 个已知问题，已作为 [pbakaus/impeccable#1408](https://github.com/pbakaus/impeccable/issues/1408) 报告上游。保持上游副本原样，不重打本地补丁：
  1. `scripts/live-browser.js:8025,10617,11208` 仍提示用户运行 `live-poll.mjs`；期望方向：改为指向 `impeccable live-poll`，与编译引擎 CLI 一致。
  2. `scripts/live-browser.js:106,119,125,157,215,1731` 的注释仍指向已删除的 vocabulary/ui-surfaces/live-server/live-accept/insert-ui 模块；期望方向：更新为维护 compiled engine 的描述，而非已删除的源码。
  3. `scripts/live-browser.js:6465` 的 `resetSvelteComponentSession` 不带 id 调用 `clearHandled()`，无 id 路径会移除整个 handled key；期望方向：只清理当前会话的 handled 记录，保留其他会话历史。
  4. `scripts/impeccable.cmd:128,155,163,194` 把 `IMPECCABLE_DOWNLOAD_BASE` 直接展开进传给 curl 的 URL，缺少原先 delayed-expansion 的 URL 字符校验；期望方向：在使用该覆盖前校验可接受的 URL 字符。下载产物仍经校验和验证；未声称存在利用或校验和绕过。
  上述位置来自对 pin 副本的既有静态源码审查记录，不是新的 Windows 或完整浏览器复现。我们 v1.0.15 的本地修复曾覆盖相同方向；rc.3 #197 将整份 skill 换成上游副本后去掉了这些补丁。独立评审评估这 4 项均为低风险、不阻塞。

### 候选边界与已知限制

- graft 仍为可选，pin 保持 `0.28.0`；本发布不改 graft 版本、pin 或安装器。
- 以下为 rc.2/rc.3 延续项，不是 rc.5 或本发布新欠：R2.2 保持 `in-progress`、`completed_at: null`；macOS／Windows 原生性能、Mac JPEG／PDF 字节数、百万事件／1 万任务／10 万步骤及百万 CSV、完整四格式容量／平台资源上限／最大长图 CSV 规模、R2.2 收尾仍未验证；浅色主题导出仍无 CI 覆盖。rc.3–rc.5 未改变的 rc.2 实现限制同样延续：审计分页前全量 replay／排序、CSV 完整缓冲、证据仅到 11,500 事件而非百万级验收、Windows ACL 缺本机验证、`query.executed` 不持久化、查询桶限制 (1)–(5)；完整清单见 rc.2 **候选边界与已知限制**小节。


## v2.1.0-rc.5（2026-11-12）

预发布版 [v2.1.0-rc.5](https://github.com/KunoLu/640-skills/releases/tag/v2.1.0-rc.5) 已发布（未标记为 Latest，v2.0.2 仍为最新正式版）。annotated tag（tag 对象 `328b875a8af6eee2cf03c250b4ac17208e6f6531`）指向 `c4227666e2127eca70af591f2e83ad35d7d8bcb6`；该精确提交的[三平台 main CI](https://github.com/KunoLu/640-skills/actions/runs/43073411484)只跑一次，按作业名 13 个 job 全部成功，于 2026-11-12T02:12:14+08:00 跑完。

### 新增

- ADR 0001 追加 §9，OpenAPI 新增契约先行的 `POST /api/v1/session/re-pair-ticket`：过期后恢复窗口 ≤60 秒（不含恰好 +60 秒端点），绑定原配对会话；一个过期凭证只换一次票，票有效期 ≤30 秒且单次使用。主要错误响应为 `401 unauthorized`、`403 forbidden`、`429 RE_PAIR_RATE_LIMITED`。契约先行，后续已由 #212 实现并接入 serve。

- 实现 Dashboard 已认证请求 401 后自动重新配对：每条人工配对链只签发、交换一张进程内恢复票，同标签页合流，原快照／导出操作有限重放，失败后提示人工配对步骤。全部 pair／取票响应均发送 `Cache-Control: no-store`，包括中间件拒绝；补充边界、并发、导出和响应头回归测试。OpenAPI 仅将取票 operation 的实现标记和 pair 的 no-store 状态说明改为已实现，接口、字段和状态码不变。

### 变更

- ADR 0003 追加 §6：确定完整快照内存上限 8 份、LRU 逐出且磁盘文件不删、启动只建轻量索引、缓存未命中按原安全检查重载；24h 过期、分页、404/410、pin 与 507 语义不变。本条记录文档先行（文档 PR 为 #211），后续已由 #213 实现。

- 实现 ADR 0003 §6 的完整快照内存上限 8 份与 LRU 逐出：只断开内存引用，不删除磁盘文件；启动只建轻量索引，缓存未命中按原安全检查重载。24h 过期、分页、404/410、pin 与 507 语义保持不变。

- 将宿主验收门禁从 `codex@0.163.0` + `omp@18.11.1` 换为 `codex@0.167.1` + `omp@18.18.8`，两个新宿主均通过真实冒烟（来源：云主机实测）。历史证据保留于 `smoke_history`，ADR Q6 原决策不改写，旧版本标为 unsupported；固定一对版本、parser fixture 不算证据、至少一个宿主通过的兜底完成门规则不变。

- 将外部 Skills stable 集从 `2026-10-28.1` 刷新到 `2026-11-11.1`，锁定各仓库主线 HEAD，而非 Release：`mattpocock-skills` → `4ae2317ddb22`、`impeccable` → `c1e0e5492fbb`、`ui-ux-pro-max-skill` → `6ae86f61f520`、`shadcn-ui` → `dd41d19e2f80`、`ponytail` → `96608e078b2d`、`i-have-adhd` → `1ecea1993b7f`（不变）。上游许可证未变；19 个 Skill 全量通过 manifest 摘要校验，strict-stable 隔离安装 19/19 提交。

- 清理 rc.5 最终文档：README 发布身份和安装 tag 对齐最新正式版 v2.0.2，更正 ADR、OpenAPI 描述及未发布条目的过时实现状态，将 REFERENCE 标题澄清为“Global Tools and Optional Graft”，graft pin 不变。rc.3 #197 已去掉 v1.0.15 本地补丁：#197 将 impeccable 整份换成上游副本，因而去掉了这些本地补丁；现按授权投票结果保持上游原样、不重打补丁。

### 修复

- 修复 probe-link materialize 授权测试因重建 symlink 可能复用 inode 而偶发失败：先 rename 退役旧链接，再创建新链接；断言与正式代码不变。([#143](https://github.com/KunoLu/640-skills/issues/143), [#208](https://github.com/KunoLu/640-skills/pull/208))


## v2.1.0-rc.4（2026-11-05）

预发布版 [v2.1.0-rc.4](https://github.com/KunoLu/640-skills/releases/tag/v2.1.0-rc.4) 已发布（未标记为 Latest，v2.0.2 仍为最新正式版）。annotated tag（tag 对象 `d5bb5b77864229da802421fc771779c81b9b2d37`）指向 `de23e61d448bd6ce106dee4ee2ce532de674ac98`；该精确提交的[三平台 main CI](https://github.com/KunoLu/640-skills/actions/runs/41999955020) 通过，13 个作业全部成功。

### 新增

- omp 宿主适配器 CLI 新增会话 lease 守卫：读取文件名携带会话 id（`<时间戳>Z_<uuid>.jsonl`）的会话文件前，`omp_adapter.py` 先探测 `omp session lease --json -- <id>`；id 在 held 列表（运行中 omp 持有、可能正在写）即以 exit 2 + JSON error 拒绝读取；探测失败（CLI 不可用、超时、非零退出、输出不可解析）失败关闭；文件名不含会话 id 的外来文件（pack／复制）不适用；`--no-lease-check` 显式跳过。该守卫是即时建议性信号，不改变重复 ingest 的幂等去重语义。新增 `SessionLeaseTests` 覆盖持有／未持有／探测失败／跳过 flag／外来文件名路径，R1.2b 场景文档新增四条 lease 场景。

### 变更

- Dashboard 直播页与导出产物按 omp stats 视觉语言做首轮完全对齐：面板圆角 16px → 12px，KPI 面板改为带发丝竖分隔的单条横带，表头降为 11px 加 0.04em 字距，步骤时间线的状态值改为色相染色 pill，每个面板标题前增加状态圆点并移除右上角重复的 panel-id 文案（标题保留，detail 切换不变），Live 徽章圆点增加全页唯一动效脉冲（`prefers-reduced-motion` 下禁用），加载中面板显示安静骨架条，控件与分段组共用 150ms ease-out 过渡，主题切换改为绘制的 SVG 图标按钮并保留双语无障碍名。导出 `_CSS` 切换到直播页同组 token 色板（深色 `#000000`/`#09090a`、浅色 `#f2f2f3`/`#ffffff`）、12px 圆角、更紧表格密度与导出 KPI 横带。单页布局、双语词典与四种导出格式不变。零复制边界（D17）保持：全部取值为自定 token，未复制 OMP 代码或资源。

- 全量工具版本评审后刷新 ENTRYPOINT 监控基线：Codex `v0.162.1` → `v0.166.0`、OMP `v18.11.0` → `v18.16.0`、Maestro `cli-2.11.0` → `cli-2.12.1`（§0 监控表与 §10 汇总同步），与本机实装及上游 stable 一致；Caveman `v4.0.1`、Playwright `v1.64.1` 与 Graft `v0.28.0` 工作流 pin 经核实为当前（上游 Graft `0.28.1` 按 pin 策略仅评估）。Skill 模板、REFERENCE 与版本检查 automation prompt 中无残留过期版本引用；capability-matrix 冻结 pin（`codex@0.163.0`／`omp@18.11.1`）属 ADR 0001 验收门禁而非版本现值，保持不变。外部 Skills stable 集（`2026-10-28.1`）有三个上游仓库 HEAD 已移动（mattpocock/skills、impeccable、ui-ux-pro-max-skill）；stable 晋升是独立评审流程，不夹带进本次变更。

- 受管 Caveman pin 从 `v2.6.0`（`b82c0ad`）晋升到 `v4.0.1`（`d262ab3`）：`CAVEMAN_PINNED_REF`、`CAVEMAN_PINNED_REVISION`、`CAVEMAN_CORE_SKILL_SHA256` 与 reviewed family 摘要成套更新，`v2.6.0`／`v2.5.0` 身份保留为已知旧载荷，仍按备份后替换升级。审核证据：v4.0.1 核心 `caveman` Skill 是单一默认语气（旧 lite/full/ultra/wenyan 强度级别移入独立的 `ultracave`／`megacave` Skill，二者保持用户管理，不在受管 `caveman*`／`cavecrew*` 载荷范围内）；Onboard 安装路径仍克隆 pinned revision 且只复制 family Skill 目录，上游安装器新增的 hooks/settings 代码不进入受管路径。sbtd-task 表达规则删除对已退役强度级别的引用：手动 `/caveman` 跟随外部 Skill 默认语气，`/caveman ultra`／`/caveman wenyan` 作为可选伴随 Skill 的别名；auto-lite 改为 caveman 语气的内联轻量子集，不再引用「lite 级别」。双 README 的 `/caveman lite` 表述更正为 `/caveman`。ENTRYPOINT 的 Caveman 行不变：它只监控上游 `v*` tag，从不驱动 pin。


## v2.1.0-rc.3（2026-10-29）

预发布版 [v2.1.0-rc.3](https://github.com/KunoLu/640-skills/releases/tag/v2.1.0-rc.3) 已发布（未标记为 Latest，v2.0.2 仍为最新正式版）。annotated tag（tag 对象 `1715486dfb6da359d6ec6646e923a70795e4a8fd`）指向 `ce37b6d5d7487109a92856c7a2c41a8f86efdfba`，该精确提交的[三平台 main CI](https://github.com/KunoLu/640-skills/actions/runs/40868198008)在 attempt 1 通过，按作业名 13 个 job 全部成功（`dashboard-artifacts`、`linux-full`、`linux-shards (1)`、`linux-shards (2)`、`linux-shards (3)`、`macos-bash-installer`、`runtime-e2e-macos`、`runtime-e2e-windows`、`windows-powershell-installer`、`windows-shards (1)`、`windows-shards (2)`、`windows-shards (3)`、`windows-shards (4)`）；各平台测试计数未采集（unknown）。源码预发布不执行本机安装、workflow sync、项目迁移、现有宿主重载或备份处置；`sbtd-runtime/` 仍为可选且观察默认关闭，serve 与 Dashboard 只通过显式前台命令启动，不启动后台采集器。

### 新增

- 新增 Dashboard 双语 UI：顶栏语言切换（默认英语，可切中文，本地持久化），控件、面板框、表格与反馈文案经零依赖词典覆盖，中文文案与此前界面逐字节一致。导出产物跟随新的可选 `presentation_state.locale`（`en`/`zh`）；无 locale 的旧快照保持中文渲染逐字节不变，CSV 内容不随 locale 变化。review 修复将 Live 徽章文案纳入双语词典，非字符串 locale 回落中文，capability 错误按当前语言渲染且切换语言不重新请求 capabilities，并将上述中文兼容性的测试扩展到多行文案。([#200](https://github.com/KunoLu/640-skills/pull/200), [#201](https://github.com/KunoLu/640-skills/pull/201))

### 变更

- 将 Dashboard 对齐 omp stats 视觉语言：发丝透明边框卡片、16px 圆角、更强的页面/卡片分层（亮 `#f2f2f3`/`#ffffff`、暗 `#000000`/`#09090a`）、omp 风格顶栏（brand、Live 徽章、时间分段、导出组、主题与语言切换），概览面板改为 KPI 条。直播页取消 1,440px 上限，panel 在任意分辨率铺满无留宽；导出产物保持固定文档宽度。([#200](https://github.com/KunoLu/640-skills/pull/200))
- 调整 Dashboard Live 徽章：通过 `toLocaleTimeString` 与 `hourCycle: "h23"` 显示浏览器本地时间，避免 en-US 午夜显示 24:xx，不再截取 UTC `as_of` 原文。panel header 标题居左，右侧将透明 ghost 明细按钮与 panel-id 成组。manifest 将 `component-usage` 的 order 从 8 调到 7、`gate-matrix` 从 7 调到 8，使半宽 `blockers` 与 `component-usage` 同排；#202 将 `manifest_version` 由 `1.0.0` 升到 `1.1.0`，数据字段不变，并同步更新测试 hash pin（`EXPECTED_MANIFEST_SHA256`）、`EXPECTED_MANIFEST_VERSION`、`PANEL_IDS` 顺序与 PRD v0.2 panel 表顺序。默认 panel 顺序同样作用于导出。明细表格采用发丝行线与行 hover 反馈。([#202](https://github.com/KunoLu/640-skills/pull/202))
- 受管 Graft pin 从 `@nanonets/graft@0.22.0` 晋升到 `@nanonets/graft@0.28.0`。上游已更名 Trail-code，但同一构建双发包（`@trailhq/trail-code` 与 `@nanonets/graft`），`graft` 命令不变；pin 保持 tarball URL 与 registry 核对的 integrity，构图策略摘要随固定资产同步更新。离线 code map 用法不变：受管 build 仍写 `graft/`，`DO_NOT_TRACK` 下遥测与更新检查保持关闭，六个 MCP 工具名与受管分析动词经实测一致。ENTRYPOINT 的 Graft 行按规则留给发布后版本检查同步。([#198](https://github.com/KunoLu/640-skills/pull/198))
- 将外部 Skills stable 集刷新到 `2026-10-28.1`：mattpocock/skills（`59db609`）、impeccable（`3e3a917`）、ui-ux-pro-max-skill（`28b3b8d`）、shadcn-ui（`96da9cc`）、ponytail（`09c434a`）与 i-have-adhd（`1ecea19`）固定到各自 2026-10-28 主线 revision；上游许可证均未变。19 个 Skill 全量通过 manifest 摘要校验，strict-stable 隔离安装 19/19 提交。([#197](https://github.com/KunoLu/640-skills/pull/197))

### 修复

- 修复 Onboard 的 Windows 工具检测：npm 类 `.CMD`/`.BAT` 全局 launcher 经 `subprocess_command()` 通过 `cmd.exe /d /s /c` 执行，不再因非 PE 可执行文件而失败；检测类子进程输出以 `errors="replace"` 容错本地代码页；Java 检测经 `java_binary_path()` 接受 `bin/java.exe`，已安装的 shim 类 CLI 与 JDK 不再被误判为缺失。stable 摘要契约保持 raw-byte（不做换行归一化），checkout 可移植性仍由 `.gitattributes` 钉住，并新增 19 个 Skill 全量 manifest 摘要回归测试防漂移。原生 CI scope 纳入 Windows 平台回归测试，真实 `cmd.exe` shim 用例在 Windows runner 上执行。加固两个回归守卫：属性检查按 last-match-wins 解析，拒绝后置 payload 规则重新开启 text 转换；真实 shim 用例列入 Windows 必需原生集，选中但未执行不能通过。([#196](https://github.com/KunoLu/640-skills/pull/196), [#199](https://github.com/KunoLu/640-skills/pull/199))

### 候选边界与已知限制

- 本 PR 不升版本元数据：`sbtd-runtime/contracts/openapi.yaml` 的 `info.x-sbtd-release` 与 info summary 仍为 `v2.1.0-rc.1`，导出 operation 的 `x-sbtd-release` 仍为 `v2.1.0-rc.2`；`sbtd-runtime/contracts/capability-matrix.json` 和 `sbtd-runtime/contracts/metrics-catalog.json` 的 `release` 仍为 `v2.1.0-rc.1`。`sbtd-runtime/contracts/panel-manifest.json` 的 `release` 仍为 `v2.1.0-rc.2`；#202 已将 `manifest_version` 从 rc.2 时的 `1.0.0` 升为 `1.1.0`。
- `sbtd-runtime/` 仍为可选，观察默认关闭，项目注册与观察开启均为显式动作。Serve 与 Dashboard 仍须通过显式前台命令启动、只绑定 `127.0.0.1`、Ctrl-C 退出；不启动后台采集器或定时器。快照仍落盘；源码发布不执行本机安装、workflow sync、项目迁移、宿主重载或备份处置。rc.3 唯一相关 serve 改动是 `presentation_state` 接受可选 `locale`。([#200](https://github.com/KunoLu/640-skills/pull/200))
- R2.2 保持 `in-progress`、`completed_at: null`。仓库内没有新证据关闭 rc.2 待验证项：macOS／Windows 原生性能、Mac JPEG／PDF 字节数、百万事件／1 万任务／10 万步骤及百万 CSV、完整四格式容量／平台资源上限／最大长图 CSV 规模、R2.2 收尾。这些项目仍未验证，浅色主题导出仍无 CI 覆盖。仓库外是否存在额外结果为未知。
- rc.2 的实现限制原样延续：审计分页前全量 replay／排序、CSV 完整缓冲、证据仅到 11,500 事件而非百万级验收、Windows ACL 缺本机验证、`query.executed` 不持久化；查询桶限制 (1)–(5)；401 不自动重新配对（导出轮询停止并提示重启 serve 后手动配对，主快照轮询继续）；快照内存淘汰未实现；以及缓存／offload 注意事项。rc.3 未改变相关机制，完整遗留限制与证据边界见下方 rc.2 **候选边界与已知限制**小节。


## v2.1.0-rc.2（2026-10-28）

预发布版 [v2.1.0-rc.2](https://github.com/KunoLu/640-skills/releases/tag/v2.1.0-rc.2) 已发布（未标记为 Latest，v2.0.2 仍为最新正式版）。annotated tag（tag 对象 `77a7cce8176a28e1868e2bac9f7c0b9f2d896702`）指向 `e45565aa940f41bb42c3a62d00921b505f2caa30`，该精确提交的[三平台 main CI](https://github.com/KunoLu/640-skills/actions/runs/40602350203)在 attempt 1 通过，按作业名 13 个 job 全部成功（`dashboard-artifacts`、`linux-full`、`linux-shards (1)`、`linux-shards (2)`、`linux-shards (3)`、`macos-bash-installer`、`runtime-e2e-macos`、`runtime-e2e-windows`、`windows-powershell-installer`、`windows-shards (1)`、`windows-shards (2)`、`windows-shards (3)`、`windows-shards (4)`）；各平台测试计数未采集（unknown）。源码预发布不执行本机安装、workflow sync、项目迁移、现有宿主重载或备份处置；`sbtd-runtime/` 仍为可选且观察默认关闭，serve 与 Dashboard 只通过显式前台命令启动，不启动后台采集器。

### 新增

- 新增本地 Dashboard：由 manifest 派生 Panel 与 ReportDocument，支持深浅主题、预置／自定义时间范围、维度筛选、数据质量状态及同页任务／事件明细。整份快照轮询只在加载完成后替换当前视图。显式前台 `serve` 命令提供本地 HTTP、单实例锁、一次性 ticket 配对、Bearer 认证与 Host／Origin 检查。([#142](https://github.com/KunoLu/640-skills/pull/142), [#144](https://github.com/KunoLu/640-skills/pull/144), [#146](https://github.com/KunoLu/640-skills/pull/146))
- 将不可变 ReportSnapshot 落盘至 `snapshots/`，保留期为 24h，支持原子发布、校验和／版本验证、启动清扫与 pin 保护。有效快照在 serve 重启后仍可用；查询结果提供 `expires_at`。([#147](https://github.com/KunoLu/640-skills/pull/147))
- 新增离线单文件 HTML 与完整筛选范围 CSV 导出作业，支持快照 pin、安全脱敏输出、产物／manifest 原子发布、下载与重启时校验和验证、取消及 ready 后保留 24h。HTML 无外部资源并渲染全部 13 个 Panel；CSV 保持 schema `1.1`，不受预览行数限制。([#151](https://github.com/KunoLu/640-skills/pull/151))
- 新增可选的隔离 JPEG／PDF renderer。缺少渲染依赖时，图像／PDF 在创建作业前以 `503 EXPORT_RENDERER_UNAVAILABLE` 拒绝，不影响 HTML／CSV。JPEG 尺寸预检返回 `422 EXPORT_IMAGE_SIZE_LIMIT` 或 `EXPORT_SCALE_DOWNGRADED:1x`；异步失败使用 `EXPORT_RENDER_TIMEOUT` 或 `EXPORT_RENDER_FAILED`，非失败作业保持 `error=null`。([#155](https://github.com/KunoLu/640-skills/pull/155))
- 启用 Dashboard 导出菜单：针对当前页面显示的 `snapshot_id` 创建、轮询、取消和下载，页面刷新不改变在途导出固定的快照。导出接收页面七字段 `presentation_state`，包括主题与展开明细；JPEG／PDF 控件按能力显示不可用原因和降级警告。401 会停止轮询并提示重启 serve、手动重新配对。([#186](https://github.com/KunoLu/640-skills/pull/186))
- 新增 `snapshots/` 与 `exports/` 共享磁盘准入，默认 2,000,000,000 字节，通过 `SBTD_RUNTIME_DISK_QUOTA_BYTES` 配置。新建前先清扫过期且无引用的文件与可识别的遗留临时文件，用量达到 80% 时记录日志预警，仅在清扫后用量高于上限时返回 `507 DISK_QUOTA_EXCEEDED` 及 `used_bytes`／`quota_bytes`。未知或损坏文件保留并计量，不淘汰未过期快照；不预留输出大小，已准入工作可能暂时超限。([#162](https://github.com/KunoLu/640-skills/pull/162))
- 新增 Git 与纯文件项目的工作流任务状态节点核对、过期内容／并发写入保护、旧事件历史惰性基线及完成前先进入 checking 的规则。发现不一致时记录事实，不静默重开任务；缺少远端任务证据时保留不可考状态。([#169](https://github.com/KunoLu/640-skills/pull/169))
- 新增 Host／Origin 拒绝与 ticket 不入日志的安全证据、Dashboard 产物逐字节重建检查，以及原生 `runtime-e2e-macos`／`runtime-e2e-windows` CI 作业，覆盖前台 serve、配对、四格式导出、Panel／数值对账与 renderer CJK 字形。CI runner 证据与以下群内记录分开：用户 2026-10-27 群内确认（核验清单 v3 第 1–7 步：暗/浅主题，HTML/JPEG/PDF/CSV），Lord 记录（注：分钟不可考。）；据 Lord 群内记录，这七步在 MacBook Air 上全部通过。字体／长页／分页视觉属于第 1–7 步范围，用户 2026-10-27 群内确认已覆盖，Lord 记录；该记录已写入仓内 R2.2 task.md（追加节 `R2.2 D9 群内确认记录（rc.2 tag 回填 PR 追加）`）。([#142](https://github.com/KunoLu/640-skills/pull/142), [#163](https://github.com/KunoLu/640-skills/pull/163), [#164](https://github.com/KunoLu/640-skills/pull/164))

### 变更

- 补全导出创建／状态契约：必填快照与格式、可选展示状态、携带 `export_id` 的 `202` 响应、JPEG／PDF 格式、尺寸／依赖／失败响应及共享配额拒绝。幂等受理重放优先于新请求准入检查；统计查询声明同一配额错误体。([#148](https://github.com/KunoLu/640-skills/pull/148), [#153](https://github.com/KunoLu/640-skills/pull/153), [#154](https://github.com/KunoLu/640-skills/pull/154), [#158](https://github.com/KunoLu/640-skills/pull/158), [#159](https://github.com/KunoLu/640-skills/pull/159), [#165](https://github.com/KunoLu/640-skills/pull/165))
- 将快照／数据集／导出错误声明及需认证操作的 401 响应与运行时行为对齐。通用错误使用 `DetailError`；下载 409 使用 `ExportNotReady`，表示作业存在但未就绪，不承诺重试一定成功。框架 404／405 与通用 500 不在该 JSON 错误体保证之内。([#149](https://github.com/KunoLu/640-skills/pull/149), [#150](https://github.com/KunoLu/640-skills/pull/150), [#152](https://github.com/KunoLu/640-skills/pull/152), [#188](https://github.com/KunoLu/640-skills/pull/188))
- 更正已提供 HTTP 路由操作的契约实现元数据与已实现的统计 507 映射。info 级 `contract-only` 表示契约来源，不表示没有已实现路由；`scope_checks` 记录 serve 不签发、不存储、不校验 scope，`x-sbtd-scopes` 仍为声明性字段。([#166](https://github.com/KunoLu/640-skills/pull/166), [#182](https://github.com/KunoLu/640-skills/pull/182), [#183](https://github.com/KunoLu/640-skills/pull/183))
- 快照清扫只读取已过期且未 pin 的候选；统计／快照工作与 JSON 序列化移至线程池，共用 `asyncio.Semaphore(4)`。以打开的文件描述符取得的 `(st_dev, st_ino, st_size, st_mtime_ns, st_ctime_ns)` 缓存成功校验，身份变化时重新验证。不新增内存淘汰，也不据此宣称生产吞吐收益。([#190](https://github.com/KunoLu/640-skills/pull/190))
- Dashboard 预置查询终点按固定 300 秒 UTC epoch 桶向上取整；预置起点随终点移动，`All` 保持 epoch 起点，恰在桶边界时不前进，自定义范围仍精确。区间保持 `[from,to)`。其余条件不变且没有新数据时，桶内 `query_hash` 稳定；复用仍要求数据一致、有效且未过期，新增事件可生成新快照。终点最多晚于当前时间 5 分钟，滚动窗口最旧的最多 5 分钟数据被排除，正常持续轮询并复用时水位显示最多滞后 5 分钟。([#191](https://github.com/KunoLu/640-skills/pull/191))
- 将导出隐私文档与既有行为对齐：task 行保留、聚合按全部事件计算；`privacy.exportable` 为 false 或 `privacy.classification` 不是 `local-metadata` 时，屏蔽事件明细及以其为依据的 run／step 派生行。四种格式的导出数据族计数与 `WITHHELD_NON_EXPORTABLE:<n>` 均反映实际明细输出。([#175](https://github.com/KunoLu/640-skills/pull/175), [#176](https://github.com/KunoLu/640-skills/pull/176), [#181](https://github.com/KunoLu/640-skills/pull/181))
- 对齐工作流规格与分发指引中的状态节点核对、旧格式事件判定、时间戳校验和完成证据措辞。旧历史不改写；区分 `check_finish_commit` 要求的 JSON 证据与现行手写完成记录使用的文字证据。([#168](https://github.com/KunoLu/640-skills/pull/168), [#170](https://github.com/KunoLu/640-skills/pull/170), [#179](https://github.com/KunoLu/640-skills/pull/179), [#185](https://github.com/KunoLu/640-skills/pull/185), [#187](https://github.com/KunoLu/640-skills/pull/187))
- `sbtd dashboard`／`sbtd ui` 先询问明确许可，再安装依赖或以前台方式启动；关键词本身不等于同意。README 现区分可运行的可选 runtime 与 Onboard，后者不安装或复制 runtime。([#189](https://github.com/KunoLu/640-skills/pull/189))
- 增加有界性能／容量测量，保留未满足或未测量结果，不将小夹具外推至目标规模。共享配额默认值不变；已测 HTML／CSV 容量不是四格式或 Mac 容量结论。([#174](https://github.com/KunoLu/640-skills/pull/174))
- 在任务／PRD／ADR 文档中汇总计划、配额／清扫与幂等决定、合并记录、模型计数更正及证据归属，不把记录完成等同于发布就绪。([#141](https://github.com/KunoLu/640-skills/pull/141), [#145](https://github.com/KunoLu/640-skills/pull/145), [#156](https://github.com/KunoLu/640-skills/pull/156), [#157](https://github.com/KunoLu/640-skills/pull/157), [#161](https://github.com/KunoLu/640-skills/pull/161), [#173](https://github.com/KunoLu/640-skills/pull/173), [#177](https://github.com/KunoLu/640-skills/pull/177), [#180](https://github.com/KunoLu/640-skills/pull/180), [#184](https://github.com/KunoLu/640-skills/pull/184))

### 修复

- 幂等重放在 renderer、快照、配额和图像尺寸准入检查之前返回原导出受理结果与警告，访问与请求校验仍最先执行。重放不创建新作业或文件；新请求保持 `503 → 404 → 410 → 507 → 422` 顺序。([#160](https://github.com/KunoLu/640-skills/pull/160), [#162](https://github.com/KunoLu/640-skills/pull/162))
- 将统计查询新建快照被配额拒绝的异常映射为已声明的 `507 DISK_QUOTA_EXCEEDED` 错误体，不再泄漏为未捕获的 500；无效 scope 仍为 400，有效快照复用即使用量超限也仍为 200。([#167](https://github.com/KunoLu/640-skills/pull/167))
- 接受完整的旧格式事件行，不再阻塞任务 catalog；按 frontmatter 状态判断并提示旧格式，不改写文件。空单元格与非法时间戳仍报错，当前格式及基线后事件仍严格校验。([#172](https://github.com/KunoLu/640-skills/pull/172))
- 修复任务同步并发测试自身的写入竞态：先等待两个子进程结束，再补记未成功 writer 的事件；生产锁语义不变，不增加重试循环。([#171](https://github.com/KunoLu/640-skills/pull/171))
- `runtime_perf.py --events` 默认改为 `10_000`；请求规模小于 `1_000_000` 时，在 CLI、raw JSON 与中文摘要标为未达 1M 档；显式百万规模的报告输出不变。([#178](https://github.com/KunoLu/640-skills/pull/178))
- 修复跨平台验证暴露的原生执行路径，包括 Windows serve 退出／锁释放、可移植私有文件写入、时区数据和 Darwin renderer 进程清理。快照身份检查不再混用路径与描述符的 ctime 语义；身份未变化不等于能检测所有原地改写。([#164](https://github.com/KunoLu/640-skills/pull/164), [#190](https://github.com/KunoLu/640-skills/pull/190))

### 候选边界与已知限制

- 版本元数据有意仍为 `v2.1.0-rc.1`：`sbtd-runtime/contracts/openapi.yaml` 的 `info.x-sbtd-release` 与 info summary 保留该版本，`sbtd-runtime/contracts/capability-matrix.json` 和 `sbtd-runtime/contracts/metrics-catalog.json` 的 `release` 也不变。PR #192 不升版。
- `sbtd-runtime/` 仍为可选，观察默认关闭，项目注册与观察开启均为显式动作。Serve 与 Dashboard 只通过显式前台命令启动、只绑定 `127.0.0.1`、Ctrl-C 退出；不启动后台采集器或定时器。与 rc.1 不同，快照现已落盘。源码发布不执行本机安装、workflow sync、项目迁移、宿主重载或备份处置。([#144](https://github.com/KunoLu/640-skills/pull/144), [#147](https://github.com/KunoLu/640-skills/pull/147), [#189](https://github.com/KunoLu/640-skills/pull/189))
- R2.2 保持 `in-progress`、`completed_at: null`。D9 有以下群内记录：用户 2026-10-27 群内确认（核验清单 v3 第 1–7 步：暗/浅主题，HTML/JPEG/PDF/CSV），Lord 记录（注：分钟不可考。）；据 Lord 群内记录，这七步在 MacBook Air 上全部通过。字体／长页／分页视觉属于第 1–7 步范围，用户 2026-10-27 群内确认已覆盖，Lord 记录；该记录已写入仓内 R2.2 task.md（追加节 `R2.2 D9 群内确认记录（rc.2 tag 回填 PR 追加）`）。以下项目仍为 **pending，未验证**：macOS 实机性能；Mac 上 JPEG／PDF 字节数；原生 Windows 性能；百万事件／1 万任务／10 万步骤及百万 CSV；完整四格式容量／平台资源上限／最大长图 CSV 规模；R2.2 收尾。Mac 视觉相关项中仅 Mac 上 JPEG／PDF 字节数仍未验证，核验清单 v3 本身不含字节检查。浅色导出仍无 CI 覆盖；据 Lord 群内记录，用户群内确认的清单包含浅主题，该记录已写入仓内 R2.2 task.md。([#174](https://github.com/KunoLu/640-skills/pull/174), [#186](https://github.com/KunoLu/640-skills/pull/186))
- 审计分页仍先全量 replay 与排序，CSV 仍完整缓冲生成而非流式。性能运行只达到 11,500 个事件，未达到百万事件目标，未满足的结果原样保留；小规模结果不证明 AC-62 通过。Windows ACL 缺少本机验证，`query.executed` 事件不持久化。([#174](https://github.com/KunoLu/640-skills/pull/174))
- 查询桶限制 (1)：指纹覆盖全库事件。事件持续到达时，单页固定 scope、每 30 秒轮询的快照上界仍为 2880／天，不包含额外手动请求或多页。降幅不可考；无新数据时 288／天的目标来源不可考，不是硬上限。([#191](https://github.com/KunoLu/640-skills/pull/191))
- 查询桶限制 (2)：30 秒轮询仍照常发送请求，不保证每轮得到不同 `snapshot_id`，也不承诺快照数量或性能收益。([#191](https://github.com/KunoLu/640-skills/pull/191))
- 查询桶限制 (3)：后端不拒绝取整后晚于 `as_of` 的终点，因此终点可能超过快照的观察时刻。([#191](https://github.com/KunoLu/640-skills/pull/191))
- 查询桶限制 (4)：复用快照时，响应 `meta.as_of` 可能不同于 `snapshot.as_of`；更频繁复用使该差异更常见。([#191](https://github.com/KunoLu/640-skills/pull/191))
- 查询桶限制 (5)：只取整前端预置，不自动取整 API 调用，分桶变更不改 OpenAPI。这五条查询桶限制来自 PR #191 的编号列表，不是沿袭 rc.1 的限制列表。([#191](https://github.com/KunoLu/640-skills/pull/191))
- 延后项：401 重新配对未实现。401 时导出轮询停止，Dashboard 提示用户重启 serve 后重新配对；页面每 30 秒的主快照轮询不因此停止。([#186](https://github.com/KunoLu/640-skills/pull/186), [#190](https://github.com/KunoLu/640-skills/pull/190))
- 延后项：快照内存淘汰未实现。启动仍装载全部快照；磁盘清扫与文件校验缓存不提供内存淘汰策略。([#147](https://github.com/KunoLu/640-skills/pull/147), [#190](https://github.com/KunoLu/640-skills/pull/190))
- 另有缓存／线程池限制：全部身份字段未变的原地改写可能被接受；取消时信号量可能释放而工作线程仍运行；库调用方修改 `create_or_reuse` 返回对象可能影响后续缓存读取。`load_dataset` 移入 handler 异常边界后，其 `QueryScopeError`／`DiskQuotaExceeded` 条件性地由 500 改为 400／507，但未发现正常加载路径可触发，也无该异常场景实测证据。这些是已记录限制，不是吞吐验证或 Windows 缓存失效的全面保证。([#190](https://github.com/KunoLu/640-skills/pull/190))

## v2.1.0-rc.1（2026-10-17）

预发布版 [v2.1.0-rc.1](https://github.com/KunoLu/640-skills/releases/tag/v2.1.0-rc.1) 已发布（未标记为 Latest，v2.0.2 仍为最新正式版）。annotated tag 指向 `ba2e0cd7fa73e3ac3bd66d199a9d9e100add1718`，该精确提交的[三平台 main CI](https://github.com/KunoLu/640-skills/actions/runs/39011914305)在 attempt 1 通过，十个 job 全部成功（Linux 2349、macOS 687、Windows 505 个不重复测试）。源码预发布不执行本机安装、workflow sync、项目迁移、现有宿主重载或备份处置；`sbtd-runtime/` 仍为可选且默认关闭，不启动 HTTP 服务、Dashboard 或后台采集器。

### 新增

- 新增可选的 `sbtd-runtime/`，作为 `v2.1.0-rc.1` 的 R1.0 契约：数据字典、事件 JSON Schema、指标目录、loopback OpenAPI 草案、capability pin，以及用 golden dataset 检查名词、分母和去重。核心指标覆盖任务状态、执行轮次、步骤、Skill／Tool 调用、Gate、测试证据和采集健康。§8.2 其余指标保留在目录中并标 `unsupported`，不返回 0。token／费用是条件性字段：来源提供则保留，缺失可见且不填 0。capability matrix 同时固定 ADR 0001 的兜底完成门：至少一个门禁宿主在真实 smoke 采到 Skill 或 Tool 调用事件才通过；两宿主均 unsupported 时 R1 不通过并回到用户决策，不得放行。OpenAPI 草案中每个 `/api/v1/exports*` operation 标注 `v2.1.0-rc.2` 且非 rc.1 阻塞交付，所有 operation 引用同一个 403 响应组件覆盖 Host／Origin 与 CSRF 拒绝。不包含 Starlette／uvicorn 服务、事件库或采集器。
- 新增 R1.1 runtime facade：`sbtd-runtime/facade.py`。它包装 TaskStore、TaskRouter、HandoffStore 和 DeveloperStore，不移动这些 helper，并把项目显式注册到 `SBTD_RUNTIME_HOME/registry.json`。`observation.enabled` 关闭时，已注册调用的项目文件副作用与旧 helper 相同，且不写审计库。开启观察时 `audit_status=gap`，仍不创建 `audit.db`。未注册根、相邻目录、symlink 根和完全只读调用会被拒绝。本阶段没有 HTTP 服务、事件库或宿主适配器。
- 新增 R1.2a 本地事件库：`sbtd-runtime/event_store.py`。观察已开启且调用方确认后，原始事件写入 `SBTD_RUNTIME_HOME/audit.db`（一个 SQLite 文件，WAL），未提交批次先落盘到 `spool/`。去重使用 R1.0 键：同键且规范化内容相同只确认，内容不同则冲突且不覆盖先接受的事件。重放、乱序、spool 尾部截断、崩溃恢复和部分提交都有测试。损坏的数据库被拒绝，不会被换成空库。观察关闭、不可读、未确认、只读和 symlink 运行时目录不创建 `audit.db`，也不写 spool。Facade 的任务写入仍不自动产生事件。没有历史导入，也没有 HTTP API。
- 新增 R1.2b 宿主来源适配器（`sbtd-runtime/`）。`omp_adapter.py` 把 omp 会话 JSONL（toolCall／toolResult 记录、`skill://` 读取）翻译成 `invocation.started`、`invocation.finished` 和 `skill.loaded` 事件；`codex_adapter.py` 翻译 `codex exec --json` 流（command_execution、mcp_tool_call、web_search、collab_tool_call、file_change 项），因该流不带时间戳，`occurred_at` 保持 null。`extensions.py` 把扩展值规范化到只含标量、最多 8 键的契约，并记录文档化丢弃策略（嵌套对象压平成 `a.b`；数组、超长字符串、非有限数值和 #132 秘密键丢弃；超过 8 键先保留声明的 priority 再按字母序，被丢键全部点名进回执）。`host_adapter.py` 产出结构化 ingest 回执，回执不是宿主能力证明。capability matrix 记录 `omp@18.11.1` 真实 smoke 为 pass；`codex@0.163.0` 在真实宿主调用后标为 unsupported：运行到达 ChatGPT 后端但在 `chatgpt.com/backend-api` 收到 Cloudflare HTTP 403，流在任何工具调用前以 `turn.failed: workspace routing discovery failed` 结束，未产生结构化事件（`events_emitted=0`）；证据在 `/workspace/codex-notes/r1.2b-smoke/`。
- 新增 R1.2c 历史导入：`sbtd-runtime/history_import.py`。`build_scan_plan` 只记录调用方点名的项目根和来源，`approve_scan_plan` 是独立的显式动作；未批准的计划不会调用 `EventStore.append`。越界路径和符号链接在任何读取之前被拒绝。task.md 状态表复用既有 `TaskDocument` 解析：能证明的时间原样保留，`unknown` 或无法证明的时间记为 null 的 `occurred_at`（绝不从 frontmatter `created_at` 伪造），`recorded_at` 只表示本次导入观察到的时间，`done → planned` 记为 `task.reopened`，task.md 字节永不改写。验证 envelope 复用 `validate_v2` 和 JUnit／Playwright 解析器：只有校验器接受、`e2eMode` 直接映射到 `narrow`／`full-stack`／`contract-backed`、且解析出的用例有通过且无失败时才记 `validation.result=passed`；仅凭 HTML 标题不产生通过。报告绑定放在 `validation`、`external_refs` 和 `correlation`——事件 schema 没有 artifact 对象，也不新造。同一计划重复导入只确认；观察开关关闭时不创建 `audit.db` 或 spool。
- 新增 R1.3 统计 API 库（`sbtd-runtime/`）。`stats_query.py` 校验 QueryScope（无效时间／维度／指标 id 一律拒绝，绝不静默默认），提供指标目录，并通过 `contract_eval.evaluate` 回答 query 与 timeseries，不复制分母规则；窗口处处半开 `[from, to)`（含每个 timeseries 桶），东京／UTC／DST 三种写法的同一窗口结果一致。`report_snapshot.py` 按查询哈希与接收水位冻结不可变 ReportSnapshot：query、timeseries、dataset 各页与 CSV 共享同一 snapshot_id，cursor 绑定所属快照，迟到事件生成新 id，过期快照报 gone 而不回收旧 id。`csv_export.py` 按 PRD §13.8 固定列序列化完整筛选数据集：UTF-8 BOM、公式注入转义（`csv-text-escape-v1`）、null 留空不填 0；分页 limit 永不截断文件。`history_read.py` 经 `EventStore.replay()` 提供任务历史与事件列表，不改变 append／dedup。缺失 token／费用保持 null，0 个可判定样本的比率保持 `no-decidable-sample`，不是 0 也不是 100%。OpenAPI 将 R1.3 操作标记为 `library`；`/api/v1/exports*` 保持 `v2.1.0-rc.2`。不含 HTTP 服务、Dashboard、JPEG、PDF。
- 新增 `v2.1.0-rc.1` 的 R1.4 验收收口（安全、审计边界、版本兼容）。`sbtd-runtime/spec/r1.4-acceptance-scenarios.md` 把验收场景钉到可执行测试；`sbtd-runtime/tests/test_r1_acceptance.py` 与 CI 包装 `tests/test_sbtd_runtime_r1_acceptance.py` 锁定版本针（事件 schema 1.0、QueryScope `schema_version` "1.0"、CSV `export_schema_version` 1.1 且 `reasoning_tokens` 为最后一列）、未知未来 schema 版本的如实拒绝、无远程业务控制操作，以及经由既有 EventStore 表面的薄审计边界／去重冒烟。`sbtd-runtime/docs/install-and-use.md` 覆盖可选启用、项目授权、观察关闭、升级注意与卸载／数据保留；`sbtd-runtime/docs/r1.4-acceptance-report.md` 把 §20.1 交付物与 §16.1／§16.2 验收矩阵映射到测试名、命令与结果，并明确把 Dashboard、JPEG／PDF、HTTP 导出作业、落盘快照保留和 CORS 推迟到 R2。不新增产品 API、不起服务、不建落盘快照存储；`/api/v1/exports*` 保持 `v2.1.0-rc.2`。
- 在 `docs/release-notes-template.md` 增加仓库内双语发布／annotated-tag 说明模板（源自 v2.0.2 Release 正文与 `bilingual-release-notes` skill）；并在 README 参考表中链接。

### 变更

- CSV 导出在固定列末尾追加 `reasoning_tokens`（PRD §13.8、导出下载的 OpenAPI `x-sbtd-csv-columns`、`csv_export.COLUMNS`）；既有列顺序不变。它是 `output_tokens` 的子集，不再加到 output 上；宿主未报告时单元格留空（null），绝不填 0。因追加该列，`export_schema_version` 现为 `1.1`（OpenAPI `x-sbtd-csv-schema-version`）。
- ADR 0001 Q6 宿主表改为通过条件。门禁宿主在真实 smoke 中没有结构化 Skill／Tool 调用时，只将该宿主标为 `unsupported`；另一宿主和指标类别保持不变。
- Runtime API／Local Dashboard PRD 修订为 v0.2，事件扩展改为只含标量；ADR 0001 记录 R1.0 运行时决策。

### 修复

- 事件库扩展名在大小写不敏感、并规范化 `-`、`_` 和驼峰之后，按敏感词的后缀或段子串拒绝。`github_token`、`x-api-key`、`X-Api-Key`、`authToken` 和 `client_secret` 在写入 spool 前被拒绝。`token_count`、`input_tokens` 和 `tokens` 仍入库。已接受的旧事件不回写。
- 敏感键扫描保持递归作为纵深防御，但扩展值只接受标量：嵌套对象和数组被事件 schema 拒绝且不入库。嵌套的 `github_token`、列表元素里的 `x-api-key` 或嵌套的 `input_tokens`/`max_tokens` 都在写入 spool 前以 `schema-rejected` 整条拒绝。`cookies` 和 `set_cookies` 被拒绝。已接受的旧事件不回写。

## v2.0.2（2026-10-16）

正式版 [v2.0.2 Release](https://github.com/KunoLu/640-skills/releases/tag/v2.0.2) 已发布。annotated tag 指向 `1d82494d74f6df9bca7dccef2da409f87091883e`，该精确提交的[三平台 main CI](https://github.com/KunoLu/640-skills/actions/runs/38758808131)在 attempt 2 通过，首次 macOS job 因未能分配 hosted runner 而未执行。源码发布不执行本机安装、workflow sync、项目迁移或备份处置。

### 变更

- 受管 Graft pin 从 `@nanonets/graft@0.21.1` 晋升到 `@nanonets/graft@0.22.0`。npm bin 现为 `dist/bin/graft.js`；registry `gitHead` 缺失，因此 pin 只保留 tarball URL 与 integrity，不再保存 git SHA。`openai` 与 `@anthropic-ai/sdk` 随包提供但不默认启用。受管安装仍须显式确认，拒绝 shell shim，并保持遥测关闭。旧 stamp 与旧 MCP 绑定在新 pin 下拒绝，须受管重建图并重部署。
- 生成的绑定继续使用包内 canonical `dist/cli.js`。受管子进程清除继承的 `TRAIL_*`、固定 Graft 品牌、禁用 Trail fetch／自动切换，并在启动及每次 MCP 请求前校验新增消费的项目 `.trail` 树；拒绝链接或特殊文件笔记，避免读取选定仓库之外的内容。构图策略摘要随固定资产同步更新。

### 修复

- 受管目录删除已失败时若释放本次操作的删除holder也失败，两个错误均保留可见：holder被保留时以携带 `retained_refs` 的 `RetainedObjectError` 报告，并以原始错误为其原因链；其他释放失败仅作为附注附加到原始错误，仍抛出原始错误。释放仍只对同一空holder使用 `rmdir`，不引入递归删除。

## v2.0.1（2026-10-14）

正式版 [v2.0.1 Release](https://github.com/KunoLu/640-skills/releases/tag/v2.0.1) 已发布。annotated tag 指向 `0aec5d3c9493a2010ad2a52b4894ccf7e0869224`，该精确提交的[三平台 main CI](https://github.com/KunoLu/640-skills/actions/runs/38572152150)通过。源码发布不执行本机安装、workflow sync、项目迁移或备份处置。

### 变更

- Windows私有目录ACL证明改为进程内调用Win32安全API，不再每次校验和创建都启动PowerShell。判定不变或更严格：属主必须是当前用户，每条ACE必须是授予当前用户、SYSTEM或Administrators的允许项，junction、未知ACE类型或任何API错误一律失败关闭。原PowerShell证明保留在测试中作为差分对照。不引入ACL缓存、超时放宽或检查缩减。
- CI分片按原生逐例实测秒数拆分无fixture的用例，类级和模块级fixture保留在同一分片，列出缺少权重的用例，Windows改为4个分片。`tests/run_ci.py --refresh-weights` 从同一修订的成功分片报告重建权重。每个发现的用例仍恰好执行一次。

### 修复

- 减少受管目录删除及升级恢复中重复创建私有holder的开销。文件按父目录分组并复用本次操作的空holder，每次捕获仍新鲜校验私有权限、对象身份、安全路径和内容；不引入跨调用ACL缓存、未知内容递归删除、超时放宽或备份处置。
- 通过唯一的 `project-validation` 模板固定 Agent 编写的中文 Markdown 执行汇总，分开呈现运行信息、命令、范围、结果表、失败轮次／复跑、产物和限制；Web UI 覆盖率评估作为附录，不改写历史报告，不把排版当作测试或发布证据。

## v2.0.0（2026-10-14）

正式版 [v2.0.0 Release](https://github.com/KunoLu/640-skills/releases/tag/v2.0.0) 已发布。annotated tag 指向 `8f6c46993e7546b68f949bd52ede806d9b1afa61`，该精确提交的[三平台 main CI](https://github.com/KunoLu/640-skills/actions/runs/38500935539)通过。本版累计包含 rc.1—rc.4 及下方基础能力；已发布 RC 章节保留原历史验证边界。源码发布不执行本机安装、workflow sync、项目迁移或备份处置。

### 正式版累计范围与验收边界

- 包含 RC 阶段的现态调和 `migration --phase reconcile`、跨运行时来源证明、精确 Skill 链接探测授权、旧批次 cleanup 的依赖分层和一次原生升级续接；具体兼容／拒绝边界见对应 RC 章节，不将版本号或内容摘要当授权。
- 当前主线为 Codex／OMP、default/lite/strict、单一任务状态事实源和每个有效宿主域一条通用 Graft MCP；Graft固定0.21.1，14 bundled／19 required external Skills，旧工具仅作为明确迁移输入或保留材料。
- P3观察与问题复跑已完成，模式建议／拒绝场景含受控真实宿主补证；计量有完整用量与明确tokenizer基准，但不宣称跨模式节省比例、全部常驻仅2k或五个独立自然业务样本。
- 受管数据／配置恢复、真实宿主接受和备份保留分别验收；不承诺旧Trellis可写回退。历史环境按已确认范围精准清理或原位保留，不把发布当作本机升级、sync、生产部署或备份销毁许可。
- 双语README改为引用发布tag和CHANGELOG，不再维护易过期的单个RC横幅；Onboard入口区分实现能力、版本证据与实际部署授权。
- 补齐双语v2 bootstrap/首次及重复init、明确reset、v1→v2包升级与数据迁移、upgrade分阶段及独立恢复的可复制提示词；统一现行初始化资产文档和工作路径图，移除旧Trellis/GitNexus任务路由。host smoke说明改为受控认证，明确旧复制凭据live入口不可用于当前真实认证验证，保留历史执行器/证据而不宣称已修改其代码。
- 变更日志分为英文`CHANGELOG.md`与中文`CHANGELOG.zh.md`，版本、条目、链接、代码标识及证据边界逐项对应；中文原发布历史保留，同步更新双语入口和版本化维护规则。

### 新增

- 新增显式 `upgrade --phase plan|apply|verify` 与升级专用 `recovery` 输入：按所选 Skills 根、全局规则、宿主配置域及 shell profile 生成固定载荷基线、完整差异和可确认计划；合法旧 Skill 壳不再被内容验收视为同版。未知定制须明确替换或保留，身份／路径冲突拒绝，原有 init/reset/migration 语义保持。
- 升级采用独立校验执行副本、完整原件、逐资源写入意图和累计实测回执；恢复独立确认，拒绝用户漂移，不自动销毁备份。MCP 指向选定的已安装 Onboard，而非仓库源码或暂存执行器。共享 Skills 根去重，OMP 有效继承来源封存；同批相互改写的继承依赖在写入前拒绝，按 provider 完成后重新规划 consumer。
- 内容、运行时协议、隔离真实 Codex／OMP 加载及历史清理分别报告；隔离 host probe 明确不证明原 GUI 或既有会话重载。显式 shell probe 实际解析所选 profile 并验证 Graft 命令解析。Bash／PowerShell 根安装器均转发升级与恢复，默认只读计划与验收不运行 host probe。
- 新鲜 `cleanup-legacy` 增加九个 GitNexus Skills 的闭集身份检测，仍先备份、展示清单并独立确认；不扩展不可变历史迁移清单，不使用前缀删除，不卸载 CLI 或删除全局数据、旧运行时及备份。
- 固定载荷摘要统一按相对 POSIX 路径字符串排序；整个自包含 Onboard 包及 canonical 根 LICENSE 在 Git checkout 中保留原始字节，避免 Windows 路径排序及自动换行转换破坏 stable pin。Windows 私有 vault 子目录与宿主探测夹具通过既有 DACL 初始化器创建，保留已有目录只验证、不自动修权限的边界；Git Bash 使用 `/c/...` PATH 别名并绑定独立的 shell 可执行目标，不混同 `graft.exe` 与 `graft.ps1`。
- 迁移后旧资产清理扩展（`sbtd-cleanup-expansion`）：migration verify 为 verified 后由 Skill 路由层主动询问是否清理——展示批次封存候选并实际运行 `cleanup-legacy --phase plan`，两份实际清单都展示后才请求合并确认，确认后执行；批次清理先执行，若改变新鲜计划封存的原件则重新生成并展示剩余清单；同一已确认流程内，仅减少由绑定回执证明已完成的项且其余目标/效果不变时沿用原同意，新增目标或改变效果才重新确认，未知消失、用户改动或失败证据仍停止调和，执行使用当前 plan_id；拒绝时告知后续可用「sbtd cleanup」「清理工作流」或同向意图再次触发；提示只授权只读检测/计划，看到清单后的明确同意才授权执行，`verification_id`/`plan_id` 由 Agent 从 CLI JSON 自取。清理候选新增项目 `.gitnexus/`、codex/claude/kimi/omp 四个 host 已配置路径中的 gitnexus MCP 条目（只删识别为 gitnexus 的键/表，邻居保留；全局配置影响其他项目须披露确认）与项目 `AGENTS.md` 精确成对的 `<!-- TRELLIS:START/END -->`、`<!-- gitnexus:start/end -->` 标记块（仅识别顶层 HTML 注释块，块外内容与 graft 围栏逐字节保留，零对非候选，残缺/重复/交错 blocked 待人工裁决）。新增 `cleanup-legacy --phase plan|apply` 新鲜检测路径：只读检测并封存私有 plan（含完整 vendor 足迹准备描述），以 `plan_id` 确认执行；执行前私有备份全部候选原件及完整 vendor 足迹，fail-stop、逐项校验目标后态、累计回执原子保存、同 plan 重试不重放已成功资源、部分结果调和前阻断重试；批次 manifest 不可变、永不新增目标类型，批次证据缺失才走新鲜兜底，陈旧/冲突/失败的批次证据不作为绕过门禁的兜底理由。GitNexus npm 包、CLI 与 `~/.gitnexus` 全局数据不动；正常 init/reset 不执行清理；两安装器直通 `cleanup-legacy`。
- P1-23 增加清理闭合后的 OMP follow-up 部署批次：五个 `--followup-*` 参数绑定完整 Codex 前批的 manifest/apply/deployment/verification/cleanup，要求显式 `init`/`omp`，不接受 hooks 或递归 followup。旧 successor 拒绝规则不变；完整部署集合可在受管前态证明下升级，空 apply 不重复迁移，恢复只撤销本批写入，前批备份继续保护。实际 HOME 接线与 host 验收仍需独立授权。
- P1-21加入后继部署批次：迁移plan新增`--successor-manifest`/`--successor-apply-receipt`成对输入（要求显式`--deployment-mode`，与publication/routing批准输入互斥），修复「plan密封漏deployment声明即永久无法部署」的一次性批次缺口。后继plan绑定`deployment`为null且apply完整成功的前批，重新实测每个前批apply后态与承接cleanup前态（任一漂移blocked），封存仅含未完成cleanup与部署闭包的successor manifest；manifest payload新增`successor`绑定（前批manifest_id/apply_id、全部succeeded apply结果嵌入，及钉住真实前批文件的`manifest_ref`/`apply_receipt_ref`内容哈希引用，链期内两文件不得移动或改写），retention逐字段继承前批。部署`before_requirement`的phase-after可跨manifest引用前批同资源结果，deploy/verify/cleanup/recovery以「嵌入结果∪本批回执」叠层解析期望前态，且每次消费都重载真实前批复验嵌入结果、承接集合与未覆盖后态。无前批绑定的manifest行为不变；未执行live部署。
- P1-01增加内部Onboard参数与交换契约层，覆盖严格JSON、批准快照、私有／共享操作、阶段收据、deployment evidence及恢复数据和envelope；它不注册尚未实现的公开迁移／恢复命令。jsonschema按Onboard requirements显式准备并惰性加载，目录复制不代表依赖已安装，缺失时校验fail-closed。
- P1-02加入只读SBTD最小状态检查与按需bootstrap：未onboard项目不因缺少task／身份而失败；已有指针与选中任务按schema、日期和物理路径检查，异常不重建。PyYAML显式纳入安装依赖。
- P1-03加入固定版本Graft本地检测和显式确认的全局安装入口；检查与npm/latest可达性分离，受管子进程DNT与dotenv/LLM环境隔离，安装后验证native启动及telemetry持久关闭，不提前激活host/MCP或迁移。
- P1-17加入Onboard内任务状态Python库：`scripts/sbtd_task_document.py`负责task.md解析与候选更新，保留未属本操作的frontmatter扩展／正文并维护唯一状态事件表；`scripts/sbtd_task_state.py`提供`TaskStore`的create／inspect／select／transition／set_mode／resume／reopen／protect_local_state／promote／archive，由host-native调用，不注册新全局CLI、daemon、journal或`onboard.py`子命令。Markdown结构识别使用新增声明依赖markdown-it-py>=4,<5的CommonMark token（parse-only、不渲染、不联网，Python>=3.10与既有语法下限一致），缺失时明确停止写入而不是退回手写扫描。提升／归档两阶段：先准备并验证目标候选、active引用与必要共享index，单独确认后原目录原子退役进`.sbtd/task-originals/`保留且不递归删除；候选复制只用受保护临时区并由本次操作清理，目录内附带逻辑任务须`include_tasks`逐个显式授权。非Git项目branch为null，首次窄保护只追加`/.sbtd/`；部分失败如实返回`completed_steps`，重试不重复追加事件，未知blocked历史必须用户选择恢复相位。不代表Windows、host路由、身份建立、真实迁移、全量验证或发布已通过。
- P1-18加入确定性路由与受保护交接库：`scripts/sbtd_task_routing.py`的`TaskRouter`把host已明确的意图（new/continue/question）、显式mode、推荐回应（accept/keep）与只读/确认标记转成确定性`RouteDecision`（ready、needs-task-choice、needs-mode-choice、needs-mode-decision、needs-branch-choice、needs-persistence-confirmation、persistence-failed、blocked），不做自然语言意图分类；续作先唯一确定task再定mode，推荐必须先返回待决定，拒绝以结构化mode_note按风险标识去重保存，保存失败保持会话内选择并如实标记未持久化。`TaskStore`新增公开的current_binding、recovery_candidates与rebind：跨分支不匹配要求正确worktree、明确rebind（expected_branch/reason/evidence/confirmed，只更新绑定与事件，不checkout、不stash、不重置blocked恢复历史）或只读选择。`scripts/sbtd_handoff.py`的`HandoffStore`只在真实pause/context-switch/branch-switch/context-pressure/manual触发，计数或checking不触发；task/session退出独立锁存且手动请求不清除；`save`结果状态为saved/suppressed/conversation-only/branch-conflict/unprotected/unchanged/pending-confirmation/needs-redaction，写入前核对`docs/handoffs/`窄保护与tracked状态并要求显式redaction_confirmed；文件名取完整逻辑任务ID UTF-8字节的小写hex（大小写不敏感文件系统上仍无冲突且可逆），同任务同内容快照（仅created_at除外）不重写、跨日不单独触发；主动提醒只取7天内按任务去重、root/分支匹配且未完成任务的快照，旧快照可显式手动恢复但绝不改写task；分支不匹配拒绝写入，handoff不是mode/status事实源。不代表Windows、host接线、自动SessionStart恢复、真实迁移、全量验证或发布已通过。
- P1-19加入按需developer身份库与显式CLI消费：`scripts/sbtd_identity.py`的`DeveloperStore(root, read_only=False)`提供只读`resolve()`／`plan(name)`与确认门控的`ensure(name, confirmed=False, protect=False)`，统一返回冻结`IdentityResult`（status／name／source／path／first_write_eligible／topology／reason／needs_protection／completed_steps，可`dataclasses.asdict`导出），不注册新全局CLI、daemon、initializer或身份数据库。本地`.sbtd/developer`合法值（单条`name=`、`^[a-z0-9]+$`原样匹配）直接胜出且不再查Git；仅本地确实缺失后才核验真实Git根、git-dir/common-dir与NUL分隔worktree registry，已验证linked worktree只读同仓主checkout当前身份且不复制回本地；现存异常（重复声明、非法值、错误类型、symlink、不可读或父路径不安全）是conflict而非缺失，Git未知或不可用是blocked而非非Git证明。名字校验复用单一`validate_developer_name`，不trim、不小写化、不从Git／OS／环境／历史目录猜作者；普通resolve/plan不读旧`.trellis/.developer`。首次建立只允许正常缺失目标：窄`/.sbtd/`ignore保护与名字授权分开确认，仅写`name=<name>\n`并回读验证，同名幂等、异名conflict、并发胜者不覆盖、失败如实返回completed_steps。`onboard.py`仅经显式`--developer <name>`消费：`check`／`plan`只读并在单JSON中展示`developerPlan`（requestedName、聚合status／reason及逐项目projectRoot／status／name／source／target／topology／needsProtection／completedSteps），conflict／blocked／needs-*或无项目范围时exit 2、绝不默认cwd或HOME；`init`／`reset`／`init-projects`要求`--developer`与`--yes`同现，在任何全局或项目写入之前完成全批次身份preflight，冲突先于副作用拒绝，写入后身份失败exit 5且保留部分结果。无`--developer`行为完全不变，reset不覆盖既有身份。根安装器本次不加flag（全量转发归P1-07／P1-08）；旧身份真实迁移仍是独立P1-12门。不代表Windows、真实host、全量验证、真实迁移或发布已通过。
- P1-12公开`migration --phase plan|apply|verify`：只读计划绑定已批准的私有候选；确认apply完整保留原件、发布投影、暂停受管旧路由并保存不可变累计回执；verify只读消费实际资源和部署报告。新增闭集旧身份提取、完整平面目录摘要、来源／暂存区先验证后发布、按真实已观察共享结果保存部分失败及显式重试。旧任务数字无损校验，直接share逐字保留；标准旧生成树与现存Codex/OMP全局路由均入清单，混合共享配置不因可变旧hash匹配而被整文件删除。部署producer、cleanup和recovery不在本项注册，合成部署证据不代表真实host通过。
- P1-04加入Codex项目接线与独立opt-in hooks：固定本地Node/Graft、按仓根MCP、模板后marker、保留foreign配置，不自动启用或信任host hooks；受管入口使用临时HOME并拒绝不安全自维护状态。迁移plan声明窄部署闭包，init/init-projects消费完整上下文并保存实际累计资源／原件／smoke证据，部分失败不丢弃此前写入；不新增migration阶段，也不提前提供cleanup/recovery。
- P1-05加入 OMP 接线与闭集图分析：完整部署按 active profile／`PI_CODING_AGENT_DIR` 写入 user MCP JSON，读取的 OMP、Codex、Claude来源及provider gate以只读快照绑定；等价继承按完整连接字段匹配且不制造空配置，disabled、managed前缀冲突、server/extension denylist、动态或漂移拒绝。manifest显式封存 deployment mode/platform/inputs，迁移支持 `--deployment-platform codex|omp`；OMP不声明Codex hooks。受管 `analyze` 仅映射 ask/map/skeleton/callers/check/grep/blast 的固定安全参数，不允许任意native argv、workspace、deep、LLM命名或export。
- P1-06加入多项目／worktree隔离守卫：普通Codex／OMP接线在固定runtime验证和任何root-scoped probe前拒绝嵌套或相互包含的已选仓根；多个显式根分别构建图并以各自`cwd`／`--root`写入MCP binding，父目录和未选sibling不写入。linked worktree不同branch可分别接线；仍不支持父目录联邦。
- P1-07在Bash安装器中完整转发Codex／OMP Graft接线、独立`--graft-hooks`、迁移deployment封存输入与显式developer参数；project-only继续保持不写HOME、用户级MCP或hooks，未知参数仍严格拒绝。
- P1-08在PowerShell安装器中提供对等转发与恢复参数，覆盖`--yes`／help和迁移deployment／developer输入；严格参数绑定继续拒绝已退役Trellis选项，不把内部project-only模式写入公开Action。
- P1-14新增仓库级 GitHub Actions `validation` 工作流：`actions/checkout` / `actions/setup-python` 按 commit SHA 固定并指定 Python `3.12.10`，PR 事件显式 checkout PR head SHA；Linux 运行全量 unittest/contract 与语法检查，macOS 运行 Bash installer／多项目／workflow contracts，Windows 运行 PowerShell installer／workflow contracts 并在 pwsh 可用时运行 `-k powershell` 真实安装器子集，三个 job 均断言 checkout 运行后干净。新增 `sbtd_backup_retention` 授权记录 helper：仅对删除范围外的既有私有准备记录或迁移报告读-改-写-回读，写入 custodian、候选归属、精确范围、本次独立授权和实际确认时间，逐项缺失、目标不存在、封闭 publication-decisions 任意加字段、写入失败或回读不一致均 blocked、零删除、不得 done；禁止新建处置文件，不注册处置 CLI，也不替代 P3-04 人工规程。CI 通过不代表真实 host、完整 Windows 原生或发布完成。
- P1-15 增加 Codex/OMP 三模式 host smoke 入口：默认 CI 跳过真实会话；`SBTD_P115_HOST=1` 才跑六个 host×mode 组合。另含 Gate 分层、跨会话 task 恢复与保存失败格；入口文件规模只作观察，不把字数换算成 AC-20 token 通过。

### 变更

- Graft MCP 改为每个有效 Codex／OMP 配置域一条全局 `sbtd-graft`，不固定 cwd／项目 root；全局安装可不选项目，项目初始化只维护本地图与 stamp，后续追加不增加连接。launcher 按实际启动 cwd 锁定最近真实 Git 仓／worktree，支持子目录；无项目、HOME、未初始化嵌套仓、旧 stamp、越界数据和不可信 Git PATH 明确拒绝，保留 pin、DNT、环境隔离与每请求校验。
- 旧固定项目 MCP 仅经 `--graft-retire-legacy` 明确切换；不同旧运行时须提供快照绑定的私有 `--graft-legacy-bindings` 契约。Bash／PowerShell 对等转发，保留原配置备份与无关 MCP；历史回执不改写，project-only 与历史密封部署拒绝混入本次退役。源码能力不代表 live 切换、TEMP 清理或备份销毁已执行。

- 迁移 cleanup 的 `.trellis` 删除统一改为在项目根实际执行 vendor `tl uninstall`，由专用适配器驱动（新封存与已封存批次一致，前后态校验不变）：计划时封存完整 vendor 足迹（含可能改写的平台配置/AGENTS），执行前私有备份全部足迹；CLI 缺失或准备失败 blocked 不执行，不完整卸载 failed 并按实测逐项记录 after 状态——vendor 失败可能部分改写，保留私有备份与实测证据、调和后才可重试，不回退引擎直删，不用 `rm -rf`。
- 退役 `trellis-workflow`/`trellis-channel` 全局目录的清理识别从固定版本校验值钉改为身份识别（非 symlink 目录 + 自身 `SKILL.md` frontmatter `name` 精确匹配），任意 1.0.x 内容漂移均可识别；symlink、SKILL.md 缺失/不可读或身份不匹配仍 blocked 保留。
- 受管 Graft pin 从 `@nanonets/graft@0.18.0` 晋升到 `0.21.1`：registry gitHead `375a37e0b6a21d28f12fce2d220d692726bb0730`，tarball integrity 与官方发布包一致。守门启动器、DNT、stamp 精确版本和 fail-closed 不变。旧 stamp 与旧 MCP 绑定在新 pin 下拒绝，须受管重建图并重部署。不改默认守门形态，不新增裸形态开关。
- 项目 `.gitignore` 模板忽略 `.impeccable/config.local.json`。该文件是 Impeccable 每人本机覆盖，含 hook consent；共享的 `.impeccable/config.json` 与 `.impeccable/design.json` 仍可追踪。安装器忽略探针同步检查这一路径。
- 配置源仓根 `.gitignore` 从七行改为九行，在 `AGENTS.md` 后增加 `.chrome-devtools-mcp/` 与 `.playwright-mcp/`。两条目录规则在本仓工作树匹配同名本机 MCP 日志目录（也匹配嵌套目录），不复制业务项目模板，也不改历史 lesson。
- GitHub Actions `linux-full` 的 `timeout-minutes` 从 20 提到 40；macOS 保持20。Windows 升级／恢复含真实私有目录 ACL 与双根安装回归，40分钟窗口已超时，扩大到90分钟并开启逐项 unittest 输出，保留完整验证范围。

### 修复

- 修复 OMP 继承等价配置无需新建文件时的部署回执校验：仅允许已绑定 OMP 的 `graft-omp-mcp` 保持前后均不存在；Codex MCP、hooks、项目 AGENTS 的缺失及已有文件消失仍拒绝。

- 迁移兼容已刻画的 Trellis 0.6.15／0.6.17 数据；0.6.15 中 lessons／runtime／杂项 hash 只作字节声明，不认领为生成资产、不豁免内容审批。未知版本、路径逃逸、生成文件漂移及共享配置归属冲突继续拒绝，不扩展 vendor 卸载 CLI 支持范围。
- 无已配置宿主的旧项目可生成空 platforms，但已有或计划后新增的未知宿主路径仍阻断；不递归读取外部宿主树，不因空操作绕过根规则 marker 的完整性检查。版本与 ownership 从封存清单／保留原件复验，保持恢复边界。
- 取消关闭旧阻塞恢复阶段；重开后新一轮阻塞只恢复本轮阶段。归档及原件退役检查目录外的逻辑子任务，未终止子任务仍阻断。
- 旧任务脱敏同时约束新增派生字段：已隐藏的阻塞理由不回填共享 frontmatter，已隐藏的取消／暂停时间不泄露到事件或归档季度；已证明时间早于创建时间仍拒绝，不以脱敏掩盖矛盾。
- `resume` 不再把 blocked→cancelled 当作恢复重试成功；取消态必须显式重开。旧创建日期只有日精度时，拒绝取消／暂停落在更早记录日期，同日仍保留时间未知，不补造午夜。
- 迁移识别补充受信安装包内精确官方模板路径／版本／内容依据，兼容已审核的旧登记 hash 与实际官方文件不一致；不刷新原元数据、不联网下载、不放宽共享配置、数据版本或 vendor 卸载 pin。
- 混合项目 `AGENTS.md` 的既有签名候选批准可绑定实际前态，不再被更旧整文件模板摘要抢先拒绝；缺批准、签名不符、内容漂移与原件复验继续 fail-closed，项目规则不变成生成文件所有权。
- 原件退役后的复验继续使用 checksum 绑定的 retained ignore 规则，覆盖已登记／未登记缓存及 incidental 文件；区分排除父目录与仅排除文件，保留有效否定规则，缺少 Git 证据时拒绝降级。重封 manifest 不再替代生成内容的字节归属证明。
- 迁移承接已逐字对齐的项目 AGENTS：封存 unchanged 前态与执行模板依据，不签名、不重复覆盖，漂移仍拒绝；不把混合规则加入生成文件钉。
- 仅文档历史目录可按精确源路径审批归档，不补造 task.json、身份、状态或日期；完整覆盖、内容／链接及真实任务归属检查保留。
- 历史任务分支与迁移 checkout 不同时保留真实绑定，通过明确的迁移取证与延后恢复说明导入交接；不自动 checkout、rebind 或选择活跃任务。
- 修复迁移部署将已批准项目规则正文重置为通用模板的问题：只解除精确维护暂停前缀并更新受管 Graft 段，批准来源、重试、验证和恢复保持一致；普通 init 的显式模板替换与已对齐 AGENTS no-touch 不变。
- 修复 OMP 迁移 apply 按计划移除旧宿主配置后，部署仍要求迁移前输入字节而误报漂移的问题：后续消费仅接受绑定成功回执、连续前后态及完整原件证明的变化；新增／缺失输入路径、未批准修改、部分结果与原件漂移继续拒绝，不放宽运行时签名续接门。
- 本仓及项目模板加入 `/ai/tasks/**/reports`，保护普通任务、嵌套子任务和季度／undated归档任务的原始报告与汇总，并覆盖同名文件／symlink；共享任务正文与业务报告源码保持可追踪。安装器补充真实 Git 保护检查，重新包含任务报告时返回冲突；保留原件，不自动取消追踪、搬迁其他测试报告或同步本机配置。

- 缺失 Skills 根的大小写／规范化别名重叠在封存前拒绝，避免创建目录后计划范围失效；升级／恢复的计划与执行均先校验当前 Python 的隔离依赖，仅 user-site 可见时受控拒绝，不取消 `-I` 或自动安装。
- Bash／zsh 新 PATH 块使用 LF，保留原 CRLF 和 PATH 末项；Windows POSIX 别名按完整所选目录检测旧 PATH，不误报同前缀或子目录。PowerShell 非 ASCII npm shim 按实际引擎编码限制证明，避免旧 ANSI 解码下误报 CLI matched。
- RPC ID 按 JSON 类型匹配，Boolean 不冒充 Number；直接 MCP 验证 JSON-RPC 2.0 envelope，保留 Codex 无版本回显兼容。OMP 来源未完成发现／分析且无旧入口证据时报告 unknown，不误报不存在。
- 恢复重试尊重明确未写入回执，旧 pending checkpoint 不得把用户同字节文件认领为本批；无法归属的 intent 现场保留为 blocked，不再报告空恢复完成。
- Codex 隔离验收不信任真实项目配置层，防止启动未选项目 MCP；Darwin 缺失 Unicode 等价目标及 Shell 命令与写集的依赖冲突写前拒绝，host-home 别名不改写已明确选中目标的决定。
- 既有 BOMless PowerShell profile 以 ASCII-only 表达式写入 Unicode PATH、不转码无关字节；探针固定 UTF-8 输出，按实际 LF 协议分割；npm shim 允许语言中的字面标点，动态展开仍拒绝。
- OMP legacy 报告纳入有效启用继承来源，不扫描未选 provider；非文件配置为 unknown，不支持的 RPC 状态保留到宿主和域汇总。
- 升级目标重叠与继承依赖预检识别物理路径别名，拒绝通过另一拼写覆盖 preserve 原件；Windows 大小写敏感目录不再被字符串折叠去重、误判包含或共享错误载荷摘要。已选配置／profile／Onboard 子目录的合法别名绑定封存目标。
- 封存 blocked 的 MCP／shell 决定先于宿主语义比较，磁盘后来匹配不能补足授权；probe 未确认的拒绝补齐 schema 引导字段，无法展开的 home 路径返回受控 JSON。
- Profile 重写识别并保留首行 UTF-8 BOM，新建空 PowerShell profile 使用 UTF-8 BOM 兼容 Windows PowerShell 5.1 Unicode 路径；Bash／zsh 登录 profile 按登录模式隔离探测，rc 文件保持非登录模式。
- MCP／Codex method 回复不再接受 data 冒充 result；MCP 检查初始化协商版本及正常收尾，缺失／不支持版本、非零或强制退出不得报告 verified；宿主缺少方法按结构化错误码脱敏报告 unsupported。
- 升级写后持久化／执行器失败不再冒充普通写前拒绝：返回 failed／exit 3、绑定批次的 checkpoint 与备份入口，并区分实测后态和 unknown；证据读取再次失败仍保留恢复上下文。
- 升级父目录预检改为逐组件 no-follow 检查，不递归扫描无关兄弟内容；修正文件系统根包含判断，按物理身份合并 Skills 根及已存在子目录的拼写别名，并绑定决定键，保留大小写敏感卷上的不同目录。
- 宿主对齐只接受 Codex 实际 `config.toml` 入口；统一 `oh-my-pi`／`omp`，blocked 不再被 drift 掩盖，合法无关 MCP 与非法配置分别报告 legacy none／unknown。
- Shell profile 拒绝 UTF-16 混写及不可表达的 PATH 项；Bash／zsh 按交互条件探测，PowerShell 检查真实命令优先级并兼容区分大小写的 PATH 环境。受支持 npm shim 仅按受限字面相对路径证明 CLI 指向，不执行任意包装器，也不冒充 Node 解释器证明。
- OMP 加载以成功 RPC 响应中的结构化工具注册表为据，不再将 prompt 中的 URI 当可调用证据；RPC 写入与读取共享期限，健康 EOF 与阻塞子进程的管道收尾分别处理。
- Codex MCP 候选兼容合法 TOML 中分散的 `mcp_servers` 表及 server 子表，不再把解析器的分散表代理误判为非法配置；最低 tomlkit 提高至已修复完整片段删除的 0.13.2，退役后复核序列化结果，避免返回残留旧项的半切换候选。无关设置、注释及幂等性保留，顶层 inline table 和未证明归属的旧条目仍拒绝。
- Windows MCP 根证明直接选择外部 PATH 目录中的原生 `git.exe`，拒绝批处理包装器及解析后非 `.exe` 目标，避免 CMD 参数解释和 cwd 隐式遮蔽；POSIX 同样使用明确目录内的 Git 候选，保留物理路径边界。
- Git 根证明在 Windows 显式按 UTF-8 解码路径输出，修复非 UTF-8 默认代码页下合法中文／重音字符仓库被误拒绝的问题；POSIX 保留原解码约定，各平台的输出解码失败均转为受控 `root-unsafe`，不放宽仓库边界检查。
- OMP 全局 MCP ownership/state 校验同时要求 launcher 与 CLI 路径为绝对路径；同名相对路径不能通过受管记录证明，合法全局配置与历史回执格式不变。
- README 两个入口补齐同作用域 plan／init 成对切换命令；版本化自动巡检统一为每个有效 host 配置域一条全局 MCP、逐项目本地图，不再把历史逐仓绑定当当前安装要求。
- 根安装器普通 `init`／`reset` 带 `--yes`／`-Yes` 而未指定项目参数时改为 global-only，不再自动把 cwd 纳入项目写入范围；显式项目参数、project-only 和未启用自动确认的交互选择保持不变。

- 图目录守卫在 Windows 使用 `os.stat(..., follow_symlinks=False)` 获取真实硬链接数，避免 `DirEntry.stat()` 的 `st_nlink=0` 哨兵导致普通文件被误拒绝；单链接、symlink、reparse 与 special-file 安全限制不变，原生启动回归同时覆盖合法图和真实硬链接拒绝。

- vendor 卸载拒绝将封存资源 `path` 替换为受检项目 `root/relative` 之外的诱饵；严格校验相对路径，并与 fresh planner 的实际路径核对，备份、前态复验和结果测量只消费已绑定路径。重算摘要不能绕过此门；正常旧计划的持久 scope fingerprint 形状及摘要算法不变。
- 清理复核修复：实际 Skills 根即使被更宽的共享 HOME 根覆盖也保留独立逻辑绑定，退役目标始终必须是该 Skills 根的直接子目录，防止同名但未选中的用户目录进入清理。
- vendor 卸载在备份结束、启动命令前重新验证计划中原先缺失的受管路径仍不存在；备份期间出现的文件保留并阻断卸载，不能让 vendor 在没有备份的情况下删除。
- 新鲜清理重试继承已成功 vendor 操作的逐路径 after-state 与原件备份，允许后续未改动失败项修复后继续；伪造、漂移或失败/部分成功的 vendor 结果仍阻断。批次已完成授权项导致剩余清单缩小时不重复确认，新增目标或改变效果仍须确认。
- 清理第二轮复核修复：`cleanup-legacy --phase plan` 接受可选 `--global-skills-dir`，Skills 根解析沿用既有优先级（显式参数 > `AGENT_SKILLS_DIR` > 受信已安装 Onboard 父目录 > 平台默认）并把选定根封存进计划；apply 只消费封存根，不接受重新指定根，也不被环境变化重定向；migration 各阶段与 `cleanup-legacy --phase apply` 参数不变。
- OMP 的 gitnexus MCP 检测新增现有 `active_omp_paths` 解析的有效配置：相对 `PI_CONFIG_DIR` 覆盖与 `OMP_PROFILE` 优先于 `PI_PROFILE` 的有效 profile；同一目录项的路径拼写别名去重，不合并不同硬链接目录项，默认位置仍按原规则保护。
- 清理 plan 与 apply 在任何目标写入前拒绝相等或互为祖先/后代的候选路径（如被选中的 `.gitnexus` 内含同被选中的退役 Skill 目录），不靠执行顺序掩盖冲突，父目录与其他候选原文保留。
- P1-24 follow-up 前态闸改为按受管节校验 configure-graft 结果，不再要求整文件相等：宿主可在受管 MCP／hooks／AGENTS 围栏外追加；section 目标把当前快照写入返回映射，图目录仍钉死历史 after。python／node／cli 只核对 argv 形状与跨条目一致（同形状路径对调仍通过）。未知 selector 与受管节漂移 fail-closed 为 `state-conflict`。不代表 live HOME 接线或 P2-07 已授权。
- P1-23将契约路径包含判断的祖先身份复用为同一次调用内的`samestat`，不再在嵌套比较中反复`samefile`/`stat`同一文件；新增文件从独立到硬链接再分离的重检回归，符号链接和大小写语义不变，且无跨调用缓存。
- P1-22修复部署共享根检查被根内无关符号链接阻断：迁移部署执行不再对共享根做全树快照来判断存在性，改为逐组件拒绝符号链接的轻量 lstat 检查；共享根本身是链接、文件或特殊项仍 fail-closed，缺失根仍以 0700 创建，目标资源的漂移核对不变。此前用户 home 根里任何无关 symlink（如 hooks/plugins 指向其他配置目录）都会让每条共享部署操作以泛化的 precondition 错误阻断。
- P2-05修复 migration cleanup 消费 failed verification 时删除先于回执成功门：cleanup 现在在任何删除之前拒绝 status 非 verified 的验证文档（`unverified-input`，exit 2，零删除）。此前首次 cleanup（无续作回执）会先执行资源删除，回执封存阶段才命中 verified 绑定门，导致删除已发生而 cleanup receipt 无法保存；带既有 cleanup receipt 的续作路径原本就在初始绑定拒绝，行为不变。verify 为 failed 状态封存验证文档的能力不变。
- 迁移 plan 判断 OMP 家目录是否存在时不再整树扫描。路径上每一级，包括父目录，都按 no-follow 拒绝符号链接；子目录里的无关符号链接不再阻断存在性检查。根本身是链接、文件或特殊项仍拒绝，不存在不创建，也不改共享路由文件。
- 迁移 apply 的路由批准只认调用方传入的 `--routing-approvals` 文件，不认重封 manifest 里的路径。该文件 SHA 必须等于 sealed 记录，操作从这份文件重建；路径也不能落在 evidence/apply 写入根里。没有这份文件时，必须显式传 `--no-routing-approvals`，并且不得对 `AGENTS.md` 追加暂停块或删除管理块。批准文件还必须带安装包 `assets/routing-approval.pub` 验得过的 Ed25519 签名。公钥不从 manifest 或调用方路径读取。调用方把批准路径指到攻击者文件时，签名对不上就拒绝。plan 只有显式 `--routing-approval-key` 才签名，且私钥路径不进 manifest。仓库不保存对应私钥。未写 live。
- 同一实现生成的迁移 apply，带回执重试时不再先用 live 当前字节对照批准前快照。已成功且 live 仍等于回执 `after` 的路由替换会跳过，不写第二次；live 被改后仍是 `retry-conflict`。首次 apply 仍对照批准前快照。旧 manifest 默认仍因 `runtime_versions` 不一致报 `version-conflict`。只有签名配对里的前驱，且当前 `onboard` 哈希等于该配对的后继，并传入完整成功回执、live 仍等于回执 `after`、非空备份仍匹配时，版本门才放行。配对文件不进运行时指纹，验签公钥 `assets/runtime-lineage.pub` 进入指纹。未列出的后继、坏签名、部分回执或漂移不放行。不使用路由批准私钥。
- 签名血统下的恢复续作不再在看恢复回执之前要求每个目标仍等于 apply 回执 `after`。已完成逆向步骤按绑定恢复回执的最新成功状态判断；未恢复资源按已绑定的最新正向阶段后态核对，没有后续阶段时才使用 apply `after`。未列出后继和坏签名仍拒绝。配对用内存独立密钥重签，私钥不落盘，不读取路由批准私钥；不授权 live 回滚。
- 同一资源的 cleanup、deploy、apply 逆向步骤都成功后，续作不再拿每个历史 `after` 去比当前文件。只校验计划顺序里该资源最后一次已成功步骤的当前态。更早的成功 `after` 只是中间态。只 mock 文档加载和绑定门的测试只证明预检选择，不是完整证据链。批准路由替换加 `init-projects` 部署会让同一 `AGENTS.md` 资源同时有 apply 和 deploy。该链经真实 plan、apply、部署证据、`plan_recovery` 和两次 `apply_recovery`，不 mock 绑定、上下文或累计校验；续作是 `already-complete`，文件未改。未执行 live 回滚，不标 done。
- 修复签名前驱 manifest 的 apply／deploy 同资源链在部署后被早先 apply 后态错误阻断的问题。上下文先验证阶段绑定，再按 apply→deploy→cleanup 的已知实际后态及成功逆向状态判断；未知状态不回退。失败但已知变更的部署仍禁止普通续写，只能在保留备份和明确恢复计划下逆向恢复。缺失阶段、错误 apply 绑定、漂移、未知后态或损坏／缺失备份仍拒绝；新增前驱重叠部署与真实写后故障恢复回归。
- 迁移血统回归不再把本机运维配对误当所有 CI 解释器的固定指纹：删除源码字符串／固定前驱／本机后继相等的偶然实现断言，前驱恢复场景使用独立签名夹具绑定执行环境的实际指纹。真实安装配对仍由授权环境只读核验，生产版本门不放宽，不以跳过测试处理跨平台差异。
- 迁移 plan 不再把 `.trellis` 下被 Git 忽略、且不在已知布局里的杂项当成未分类阻断。这些文件仍留在目录快照里，后续整目录 cleanup 会一起删掉。`tasks`、`spec`、`lessons` 即使被 ignore，也仍要走批准，避免漏掉被忽略的 `task.json`。未被忽略的未知文件会汇总后停下，不自动删除。

- 将完整 findings 台账归档为 `docs/archive/sbtd-workflow-v2-findings.md` 的问题／状态表和完整字段表：保留 199 项问题、22 条策略与审查记录、全部原级别与历史；用户确认的 16 项闭环后为 195 fixed、4 dismissed，移除旧 `findings.log` 并更新文档入口。
- 补充 Linux 大小写敏感路径与原生 Windows 私有目录 ACL 的明确 CI 步骤，保留 Windows junction 拒绝测试；平台条件 skip 不作为该平台验证通过。
- 原生 Windows ACL 补测发现新建私有目录仍可能保留显式非受信规则；改为仅对本次创建的目录构造干净 DACL、设置当前 owner。已有目录仍只校验、不自动修改权限；测试覆盖权限变宽后的拒绝与内容保全。
- 修复延期项中的遥测并发覆盖风险：不存在时原子创建，已关闭配置只读；需要修改的已有配置明确阻断，保留所有未知字段，不以本进程锁冒充跨进程CAS。
- 迁移未完成workspace/session上下文要求绑定已批准的私有handoff；复用既有摘要格式、保护规则及复制／恢复链，不自动选任务或生成批准。辅助报告补类型化内容及来源校验，仍不能替代真实API smoke。
- 补齐迁移 Markdown 链接/图片的 Windows 盘符相对路径拒绝：`C:secret.md` 不再被误当外部 scheme 放行，含编码形式同样校验；保留既有协议安全策略和退出码分类，不混入 HTTPS-only 或禁止全部 data URI 的策略变更。
- 全量复核 `findings.log` 后修正现存任务状态、迁移、Graft 接线及 CLI 报告缺陷；逐项保留原严重级别和历史，并记录本轮核验依据，不将历史已修复项重复计为新修复。
- 任务路由在持久化前先选择新任务 ID，保存已接受推荐的理由和风险，相同已持久化选择不再重复确认；handoff 仅与最新快照去重，新名称使用定长任务 ID 摘要，旧 hex 名称仍可读取。
- 安装器源完整性检查补齐状态模块；仅 telemetry 变更使用对应确认文案。迁移模块缺失返回脱敏 blocked JSON，文本 plan/check 展示 Graft 阻断原因，身份初始化展示实际写后结果，接线 blocked 保留退出码 2。
- PowerShell 使用严格参数绑定拒绝已移除参数，内部 project-only 执行模式不再写入公开 `Action` 的受限取值；真实解释器回归覆盖成功与拒绝路径。
- PowerShell workflow forwarding 把 Windows 拆开的 `--source-root=D:` / `--source-root=D` 与后续 `\\path` 重新拼成完整路径，避免 `D:\\...` 被解析成盘符 `D`。
- 两安装器在全局/可选项目安装和 MCP 写入之前执行完整项目前置检查，避免最终拒绝 scaffold 冲突时已经产生副作用；`check-projects` 同步支持实际 `--skip-project-agents` 检查范围。
- RTK真实性检查改在私有probe HOME/cwd执行，避免只读check创建用户history.db；报告明确隔离验证范围，不把结果当作用户历史目录权限证明。
- 显式developer初始化保留脚手架实际写入结果，身份阶段失败仍返回完整单份JSON；项目根中途消失按项目报告blocked/failed，保留此前成功结果，不冒称批次回滚。
- P1-04补救按每个MCP请求重新验证当前图，防止Stop／部署替换后被长连接绕过启动守卫读取；生成Python命令先隔离启动环境，旧未隔离hook不再被默认为foreign。失效仓根不影响无关hook事件，native提前退出和host慢读不再导致解释器崩溃或截断已接收响应。

### 文档
- 将 README 改为默认英文 `README.md` 与头部互链的 `README.zh.md`，参考 Jev Skills 的导航、技能目录和 Agent 提示词结构；前置安装、升级、项目初始化及三模式任务示例，覆盖全部 14 bundled／19 external Skills，并链接既有详细契约。
- 删除独立 `README.html`，将现行维护规则、版本化 automation prompt 与阅读入口切换为双语 Markdown；保留历史发布／任务／lesson 证据，不改变安装运行时或同步 live automation。
- 精简本仓 `docs/lessons.md`，保留阅读协议、topic 路由与少量带详情链接的高频提醒；索引仅负责检索，完整 lesson 与作者块保持原文。移除入口中过时的根 `.gitignore` 五行摘要，改为引用现行规则；同步两份 README 与版本化 automation prompt 的导航、历史边界及 lessons 只读范围，不同步 live automation。
- 升级参考与 README 两入口明确四项保留契约：缺失 host 仍安装，受支持的嵌套安装由同基线已安装副本续作，restore intent 后 absent 保持续作窗口，OMP 隔离探测仍限 user-wide。版本化巡检提示同步这些边界，不改 live automation。
- 主 PRD 补充 P3-05 验证环境与旧 Graft 接线退役任务，覆盖临时运行时、隔离 HOME 与受管旧 MCP 绑定；正式发布前完成运行依赖退役或必要保留交接，备份销毁仍归 P3-04。明确方案确认不等于替代已部署，不授权清空 TEMP 或整个宿主账户目录。
- 新增 `docs/assets/codex-omp-host-mode-smoke.md`：整理 P1-15 Codex/OMP host smoke 的复用验证口径（opt-in、skip≠绿、读事件与助手回复、persist 信号、AC-20 不再复测六格）。
- `ENTRYPOINT.md` 当前 canonical Skill 改为 `writing-for-agents`。`writing-great-skills` 只保留为迁移别名，不再作为当前安装名。


- 交付 P0-03 任务数据契约与声明式 schema，明确本地／共享任务的唯一事实源、active 引用、父子关系、状态历史及跨文件恢复边界；这是实施前协议资产，不代表 Onboard 已提供 v2 任务读写或迁移能力。
- 准备 P0-04 `sbtd-task` 公共／lite 入口及 strict、状态、handoff 按需 references；候选使用非 discovery 文件名，正式入口与 catalog 在 P0-07 原子切换，不提前宣称已安装或激活。
- 明确完整 `grill-with-docs` 后三模式共同执行具名 DDD reviewer 门禁：必须有独立可见通过结果，缺失不可用时阻断相关确认／设计；普通无关工具降级不受影响，不以 default/lite 替代检查绕过。
- 准备 P0-05 全局／项目公共路由和无全局 Skill 的安全 fallback；方法、工具与输出模式协议按需加载，输出压缩不改变执行模式。AGENTS 与 sbtd-task/catalog 在 P0-07 同批激活，避免先发布悬空调用。
- 准备 P0-06 lessons 身份与历史保留规则：本地新身份优先、仅缺失时读取主 checkout、首次写入窄授权、异常不绕过、ID／marker不改名；旧身份仅用于显式迁移。完整Skill候选与新路由在P0-07同批替换，不提前创建身份或迁移数据。
- P1-17同步实际入口文档：README两份入口、Onboard `SKILL.md`／`REFERENCE.md`、bundled `sbtd-task`的`SKILL.md`与`references/state.md`记录任务状态helper的真实调用形态与工程边界；版本化automation prompt把两个新脚本纳入只读评估范围，不同步live automation或真实HOME。
- P1-18同步实际入口文档：README两份入口、Onboard `SKILL.md`／`REFERENCE.md`、bundled `sbtd-task`的`SKILL.md`与`references/state.md`、`references/handoff.md`记录路由／重绑定／handoff helper的真实调用形态与工程边界；版本化automation prompt把`sbtd_task_routing.py`、`sbtd_handoff.py`纳入只读评估范围，不同步live automation或真实HOME。
- P1-19同步实际入口文档：README两份入口、Onboard `SKILL.md`／`REFERENCE.md`与bundled `lessons-record`的`SKILL.md`／`references/identity-migration.md`记录`DeveloperStore`只读链／plan／ensure与显式`--developer`入口的真实边界；版本化automation prompt把`sbtd_identity.py`纳入只读评估范围，不同步live automation或真实HOME。
- P1-11同步README两份入口、Onboard `SKILL.md`／`REFERENCE.md`、版本化automation prompt与CHANGELOG：当前主线改为`Codex / OMP + sbtd-task + Graft + Chrome DevTools MCP + Playwright + Maestro`，版本检查专用规则从Trellis监控改为Graft固定pin/source、native lifecycle、telemetry、MCP/hooks与平台接线核验；REFERENCE补充备份保留／人工授权销毁规程与恢复可用／证据不足边界，明确cleanup、恢复成功、任务完成均不删除备份，pre-manifest终止分支删除前须先保存并回读custodian、候选归属、精确范围、本次独立授权和实际确认时间，缺任一项或保存/回读失败均blocked、零删除、不得done。旧Trellis／GitNexus仅保留迁移与历史边界，不同步live automation或真实HOME。
- P1-12同步README两份入口、Onboard使用说明、身份迁移指针及版本化automation只读范围；明确私有子对象文件输入、同一apply批次内累计报告时间窗、已证明不存在的退役资源不属于保留资产，以及不改原生报告schema的无分支ref表示。声明tomlkit依赖及已安装副本的准备边界；不触碰真实HOME或live automation。
- P2-03 同步 README 两份入口、Onboard `REFERENCE.md` 与版本化 automation prompt 的恢复保证边界：恢复成功只表示绑定范围内受管数据／配置按回执 reconcile，不承诺已退役 Trellis 运行时可执行或可写，不调用、重装或恢复旧运行时，旧运行时 `runtime_readiness` 保持未验证；同一运行时部分回执重试与签名前驱—后继配对加完整成功回执的前驱接受是两条不同路径；live 回执证明实际状态，故障／部分重试／恢复续作由独立隔离测试分别证明，二者互不替代，文档不声称新证明已通过；部署接受前维护不自动结束，备份保留不变。不同步 live automation 或真实 HOME。

### 变更

- 迁移 plan 接受显式 `private-only` 跳过整个旧任务目录，或私有保全 spec 文件；不生成任务投影、不要求 handoff。session 指针只对完整跳过放行，未知、外部或部分跳过仍拒绝。lessons 仍必须 share/redact。缺批准或部分跳过仍然 blocked。不写死任务名，也不授权 apply。README 两份入口和版本化 automation prompt 同步该例外；live automation 不在本轮同步。
- P0-07将完整sbtd-task、全局／项目规则及lessons-record候选移入正式安装源，catalog由15个bundled调整为14个，19个required external保持；删除两旧Trellis Skill源目录，不保留alias或包内旧入口副本。
- 项目setup停止安装／调用Trellis，Python与两安装器移除旧username／platform／skip参数，结果使用`sbtdInit`／`sbtdProjectSetup`。安装前检查全部所选项目，保全既有task、identity、spec、lessons及旧数据；不默认生成bootstrap或完整目录树。
- 旧bootstrap提示改为保全数据并请求显式迁移，不再调用已退役Skill；README、Onboard说明和版本化automation prompt区分已切换payload与尚待P1完成的v2生命周期，本项不执行真实HOME部署或旧数据清理。
- P0-08项目ignore模板保留56条通用规则、移除14条旧Trellis/GitNexus规则并新增`/.sbtd`、`/docs/handoffs`、`/graft`、`/.graft`；安装器语义探针与模板同批对齐。共享任务／规范／lessons和manifest保持可追踪，旧项目规则仍仅追加不自动清理，不改源仓根ignore。
- P1-09完成bundled旧路由清理与模式分层：templates移除identity-migration reference外显Trellis/GitNexus/`$trellis-check`/Channel preflight与trellis匹配，book-*与BDD改为strict强制、default/lite按风险或项目规则明确交付；保留退役Skill仅作历史边界，不恢复旧路由。
- P1-10将ENTRYPOINT版本监控与可恢复sync source切到`Codex / OMP + sbtd-task + Graft`：新增Graft `v0.18.0`固定监控行，Trellis/GitNexus不再保留当前监控或使用要点；README、Onboard文档和版本化prompt的当前主线同步更新，旧内容仅保留迁移边界。
- 共享规则验收覆盖公开固定分支，避免精确忽略旧lessons入口、context ADR、undated归档、平台flow、React Bits、任务附属产物、UI上下文、测试源码或Git控制文件时误报通过；继续保留用户规则并报告来源，不恢复旧平台生成集成的无条件探针。
- P0-09将配置源仓根ignore独立切换为七行，保护`.sbtd`、handoff和Graft本地产物，保持根AGENTS本地化与ENTRYPOINT可追踪；切换前核对旧工具残留及Git索引，不复制业务项目模板，不执行真实数据迁移或全局同步。现行维护入口同步，历史lesson原文保留。

### 验证

- 原生 Windows 的 session-root MCP 回归使用带超时的后台管道读取，替代仅能处理 Windows socket 的 `select.select`；保留协议响应与项目隔离断言，不因测试辅助错误放宽生产根解析守卫。
- Windows CI 先执行原生 PowerShell Unicode profile／命令解析定点检查，再运行完整升级／恢复套件；PowerShell 隔离探针保留 Windows 的 PATHEXT 扩展名解析，不预置受管 bin 或绕过真实命令优先级。

- 增加任务 schema 的模式来源、阻塞原因、完成时间、入阻塞、路径形状、版本类型和日期边界回归；区分历史元数据事件与新入阻塞，显式配置日期断言，避免把可选格式检查缺失当成通过。
- 增加完整sbtd-task安装回归，核对references/schema/许可证及两旧目录在fresh安装中的缺席；保留存续公共文档合同、实际provider与Git marker检查，任务schema测试改读正式源。原生catalog smoke逐字验证已审查载荷到正式源及安装副本，不把安装层通过扩大为完整v2或host通过。
- 项目ignore增加真实CLI＋Git红绿验证、根级普通文件／symlink保护、同名业务子目录不误伤及共享路径冲突来源检查；原有NUL解析、环境秘密、追加幂等和未验证状态边界继续保留。
- P1-14增加 producer→verify→cleanup→recovery 集成回归：完整链恢复旧树且 cleanup/recovery 均保留原始备份；部分 cleanup 可从累计收据续作，缺 cleanup 证据的 recovery plan 为 blocked、零删除且不生成收据。新增 CI 工作流契约测试固定 clean SHA 验证命令。


## v2.0.0-rc.4（2026-10-12）

tag 已创建并推送，指向 PR #117 的实际合并提交 `34767ae497b29e30c1b96c41f83a99de9ce0aff8`；该 SHA 的完整三平台 [main CI](https://github.com/KunoLu/640-skills/actions/runs/38235028075) 全绿。正式版仍未发布；源码发布与本机／项目升级分别验收。

### 修复

- 将旧批次清理的当前依赖与历史部署发现输入分开：只有可证明不影响清理工具、作用域、所有权、实际 vendor footprint 或保留资产的配置变化才可继续退出；部署与现态验收仍保留原有漂移拒绝，不恢复用户配置、不改写旧 manifest。
- 清理首写前及回执发布前重新核对保留资产、项目根／分支／HEAD 和证据；晚期漂移保留已测得的删除结果与原件引用，不误报成功，也不因升级证据出现新 alias 而丢失失败回执。

### 新增

- `migration --phase cleanup` 可成对接收 `--upgrade-plan`／`--upgrade-receipt`，以一次完整原生 Onboard 替换的实际前后态和原件承接旧批次历史信任；不新增本机签名，不执行备份中的代码，不接受任意公钥或多跳续接。
- 升级续接证据只适用于已完成、已验收原始批次的清理，不授权 apply／deploy／recovery 或后继 followup；旧证据、失败记录与备份继续保留。

## v2.0.0-rc.3（2026-10-12）

tag 已在 `main` 创建并推送，指向 PR #115 的实际合并提交 `6c6e6637c00dc3ad7b0e9e6fcbeef6b4333ebb6f`；该 SHA 的完整三平台 [main CI](https://github.com/KunoLu/640-skills/actions/runs/38195096435) 全绿。正式版 v2.0.0 仍未发布。Onboard 分发载荷与 rc.2 相同，本次优化测试与取证，不包含本机／其他项目安装或真实宿主验收。

### 验证

- 调和与 followup 的目录无关边界测试使用较小安装目标集合，减少无关 Skill 目标触发的成对路径校验。仍调用真实清单选择，保留完整 Onboard 启动器包、两个兄弟 Skill 和全部非目录路由；完整清单生命周期、目录升级与已安装副本锚点不变。
- 不修改生产校验算法，不缓存安全结论，不复用路径绑定回执；每例的 HOME、vault、证据及漂移子场景保持独立，真实迁移／恢复阶段不省略。
- 同一 runner 内三组完整 Linux 配对，在候选承担全部共享准备／上传开销、原生 Linux 聚合及时间戳余量的保守口径下，中位成本由 39.48 分钟降至 30.61 分钟，下降 22.46%；三轮分别下降 15.15%、22.46%、27.06%，保留波动，不将分摊口径冒充独立作业耗时。
- 同一生产源码树的全量父解释器覆盖集合完全保持：17,403 个已执行行、7,682 个已执行分支；每轮 2,081 例及全部原生 skip／子场景身份与理由一致。隔离 CLI 继续由真实黑盒案例补证，不将父进程覆盖扩大为子进程或真实宿主验收。
- 实际发布 main CI 完整等待 17 分 33 秒，全部 runner 累计 67.95 分钟；两轮 PR CI 与该 main CI 的等待中位数为 19 分 32 秒，低于 25 分钟。原生 Linux 2,081 例／48 个 skip 事件、Windows 474／32、macOS 658／20；必需原生项全部实际通过。

### 文档

- 明确原生 skip 事件与父测试状态的统计边界，保留被跳过子场景的身份和理由，避免聚合摘要低报。

## v2.0.0-rc.2（2026-10-11）

tag 已创建并推送，指向 PR #113 的实际合并提交 `aabd23652a80b5ff3d04093189597b5e6aa75381`；该 SHA 的优化后三平台 [main CI](https://github.com/KunoLu/640-skills/actions/runs/38146905062) 全绿。正式版 v2.0.0 仍未发布，本机安装、签名及真实宿主验收不包含在本次源码发布中。

### 修复

- 隔离宿主 probe 增加精确 Skill 链接目标授权：`upgrade --phase authorize-link` 绑定原计划、宿主、链接与目标身份和内容摘要；verify 仅在明确 probe 批准后，将匹配目标安全物化为临时普通目录。原链接保留，未授权访问、嵌套链接、特殊文件、错误身份及复制漂移仍拒绝；不改变安装／迁移／清理链接政策。
- 对象身份同时封存纳秒级 ctime，拒绝 inode 号码被重用后的链接替换；不以相同链接文本或相同内容替代对象版本证明。
- 目标拼写不符时在元数据探查前拒绝；授权准备与消费都保留原始路径的完整 nofollow 证明，不因规范化比较而访问未批准的网络目标。

### 文档

- 补充两阶段授权命令、失效重审条件和持久行为场景；隔离物化、真实宿主加载与 `live_reload` 继续分别报告。同步双语 README、Onboard 使用入口与版本化 automation prompt，不操作本机安装或 live automation。

### 验证

- Linux 全量集合按模块分片，Windows 原生集合去除重叠选择器后分片；保持 macOS 原生范围、最低 TOML 编辑器变体及既有必需检查名称。聚合门拒绝失败、取消或未完成的分片；新测试仍由全量发现自动纳入。各原生分片在封存测试输入前完成 Python 字节码准备，聚合解释器同样固定版本。
- 路径选择回归保留真实公共升级 API、隔离执行器及两个可运行候选，使用小型临时测试载荷减少无关整包成本；真实完整包的已安装副本重试／恢复仍独立保留。同一失败边界用例的两阶段共享只读 bootstrap，目标和 vault 继续隔离。
- CI 保存逐例结果、耗时、skip 原因与中文摘要。只取消同一 PR 已被新提交替代的运行，不取消不同 main 提交的发布验证。
- 必需原生边界区分 pass 与 skip／预期失败；Windows 权限、路径与 Shell 及 Linux 大小写敏感检查未实际通过时，分片与聚合门不接受成功结论。
- 发布提交的完整 CI 等待为 21.97 分钟，较旧 main 同口径的 45.83 分钟降低 52.07%；总 runner 时间为 84.80 分钟，高于该旧样本的 80.23 分钟，成本下降未形成稳定证明。保留基线波动和新增覆盖，不把并行当作成本保证。
- 测试优化在相同旧生产源码上的已覆盖行／分支集合逐项不变（18,141 行、7,923 分支）；该覆盖只统计父解释器，隔离 CLI 子进程由真实黑盒回归补证。

## v2.0.0-rc.1（2026-10-11）

本候选包含下方 `v2.0.0` 草案的累计能力及本节变化；正式版草案继续保留，不代表稳定版已发布。tag 已创建并推送，指向 `c8a9b65ed7691622ae5aafbf1b3618084c807b47`；该实际发布提交的三平台 CI 均通过。发布日期为本机日期，源码／安装／原生检查与真实宿主验收仍分别报告。

### 新增

- 新增 `migration --phase reconcile`：在 apply 完整成功、部署证据缺失时，显式确认后直接验收当前配置、图和保留原件，不回滚、不重部署、不补造历史回执；只生成新鲜私有报告和全新现态证据，拒绝路径冲突、资源漂移、原件缺失或检查失败。
- 现态证据保留 `current-state`／`historical_execution: unknown` 来源及原输入哈希，标准 verify 明确报告 `acceptance_basis: current-state`；重试和后继消费保留来源及历史缺失路径保护，原有验签、安装、清理与恢复授权边界不变。
- 任务状态新增 `cancelled` 取消终止态：不冒充 done、completed_at 保持 null、不级联取消子任务；归档、显式重开及 handoff 提醒按终止语义处理，历史事件保留。
- 旧任务投影保留 cancelled／blocked 真值：只使用可证明的取消／暂停时间和理由，缺失事实保持未知，不伪造完成或恢复阶段；取消记录与历史阻塞快照要求配套的新任务 schema／运行库。

### 修复

- 现态证据发布前再次核对全部部署目标及新鲜报告引用，拒绝完整上下文验证期间发生的资源漂移、报告修改或删除，保留现场且不签发过期成功证据。
- 修复现态证据来源路径仅核对记录摘要的缺口：实际消费重新验证 manifest／apply 引用对象的安全路径、类型与内容摘要，拒绝不存在、异内容或链接替换；纯 JSON 契约保持无磁盘读取。
- 修复观察者 Onboard 指纹仅检查格式的缺口：只接受 manifest 同运行时或经签名批准的精确前驱→后继观察者，拒绝反向／无关配对和无效授权；历史后继消费不强制观察者等于当前运行时，累计来源不改写。
- 跨运行时现态观察内嵌原始验签授权 `observer_lineage`，后续配对从 A→B 轮换到 B→C 时仍可证明历史 A/B 观察者；只用已安装受信公钥验证，不接受证据自带信任根。旧无内嵌证明的记录仅按同运行时或仍可验证的当前配对消费，授权缺失时失败关闭。
- verify 在返回前、cleanup 在首次副作用前及回执保存前重新核对来源。晚期漂移发生在真实清理之后时，保留实测操作及原件引用并保存非成功累计回执，不丢弃结果或误报清理完成。
- 现态观察区分 OMP 原件的 file／absent：存在但零字节的 MCP JSON 按 `invalid-json` 拒绝，不能借现场已生成文件的非空大小绕过原输入校验；真正 absent 的写入与继承无写分支保持有效。
- 补齐恢复首写／回执发布、恢复计划、现态证据及 followup 计划的最终来源门；晚期恢复失败保留真实完成步骤和保护原件。间接依赖现态证据的 followup 同样复核一层祖先，不能因当前回执没有来源标记而绕过；部署发布失败保留实测 `operationResults`，不伪称存在可用回执。
- 将现态语义／来源链验证与最终快照复核分开：在较重验证之后刷新目标、原件、报告与已绑定来源，不在快照后重新解析祖先；verify 的现态接受同时覆盖真实观测到的 absent 资源，既有失败／阻塞结果不改判。快照复核不等于跨进程事务。
- 原生累计部署重试也在来源校验之后刷新成功目标、保留原件、报告和固定来源；晚期漂移返回失败并保留 `operationResults`，不发布过期累计证据。无现态来源的普通部署路径保持不变。
- 最终现态输入快照包含 `agents_no_touch` 的目标与模板引用，覆盖因无写承诺而不进入部署操作列表的 AGENTS；晚期漂移不得被累计重试或现态观察接受。
- AGENTS 标记移除后的重试按封存原始状态判别 no-touch，不把合法迁移后态误判为计划时已对齐；真正的 no-touch 保护不因伪造移除操作而绕过。

### 验证

- Linux 全量 CI 窗口从 40 分钟调至 60 分钟：实际运行已输出 2009 项无失败结果，但作业在 40 分钟上限被取消，后续兼容检查尚未完成；保留全量与后续检查，不以取消作业冒报通过。

### 候选边界与已知限制

- 代码提交、三平台 CI、安装载荷、原生工具检查、真实宿主加载与业务端到端验收分别报告；本机或历史 dirty 证据不冒充当前候选 SHA。完整宿主方法矩阵与 token 收益仍保留既有 partial／measured-not-met 边界，P3 观察和正式发布验收不因 RC 准备完成而关闭。
- 新安装／新计划使用所选包的运行时；旧 manifest 跨运行时续接仍需精确签名配对及完整证据。操作者的本机信任根覆盖不属于通用发布载荷，不将本机签名包或私有迁移报告复制回仓库。
- 原两项来源元数据 P2 及终审发现的历史授权保留／消费末端漂移问题均在根 `findings.log` 保留发现、修复状态与回归记录。被引用原输入须继续可安全读取且摘要匹配；新内嵌授权字段需要匹配的生产者／消费者。内容摘要仍不等于来源身份认证，现态验收仍不证明未知历史执行。
- 大批次校验可能长时间没有最终 JSON 输出；本机 994 项 apply 结果的样本中，reconcile 约 139 分钟、verify 约 110 分钟。这是特定环境实测，不是性能保证或瓶颈归因；应保留原生输出与最终退出码，避免超时后重复启动同一操作。
- RC 不授权真实安装、workflow sync、迁移／恢复、清理或备份处置。现态验收不补造历史执行记录，备份继续保留。

## v1.0.15（2026-09-16）

### 新增

- 新增第 19 个 required external Skill `i-have-adhd`：catalog 注册 `skill:i-have-adhd`（`ayghri/i-have-adhd`，subpath `skills/i-have-adhd`），经 `promote-external-skills-stable` 以 pin commit（`4092de07…`，MIT）冻存进 stable set；`init` / `reset` 从 stable 镜像离线自动安装 / 重装，`check` 报告缺失并提示 `install-external-skills` 修复（不阻断退出码）；安装完整 i-have-adhd Skill 目录（SKILL.md + agent metadata），不安装上游 plugin / hook / extension。全局 AGENTS 模板含使用规则（显式启用、`normal mode` 与 caveman 同时退出、输出契约保护区优先、时间估计服从 harness、错误原因 evidence-first）。此前的 opt-in 交互 Skill 方案与 `install-i-have-adhd` 子命令已按决策整体移除。
- `caveman` 增加钉版 workflow Skill payload 维护：缺失仍保持 opt-in，已安装 payload 按 v2.6.0 基线判定 `current` / `outdated` / `unknown-drift` / `abnormal`；已知较老副本备份后升级，可替换的非 symlink 异常副本修复（symlink fail-closed 报告），更新或自定义副本只报告不覆盖。替换 / 备份范围只含 `caveman`、`caveman-*`、`cavecrew`、`cavecrew-*`，更宽的 `caveman*` / `cavecrew*` 前缀仅用于 symlink 侦测；不触碰 hooks、statusline、plugin、extension；监控仅跟踪 `v*` installer / skill tag，基线升级需人工评审后同步 ref、revision、hash 与测试。
- 将 stable set 全量刷新到 2026-09-14.6：mattpocock/skills、impeccable、ui-ux-pro-max-skill、shadcn-ui、ponytail 与 i-have-adhd 均固定到当日 main revision；其中 impeccable 自 4.1.2 整体替换为 4.3.1，原脚本树由统一 `impeccable` CLI 启动器（随 `VERSION` 发布，按需下载或使用缓存 engine）取代，浏览器侧 `live-browser*.js` 保留；promotion 同步更新目录树 digest、LICENSE / NOTICE 与第三方归属。

### 修复

- 修复 `init` / `reset --json` 的嵌套安装报告丢失：安装事务与展示分离，父流程在单份根 JSON 的 `requiredExternalInstall` 中保留来源、transaction 状态、`rollbackPath` 与恢复错误；失败提前返回也不丢弃恢复信息，原退出码不变。
- Caveman symlink fail-closed 补全：`caveman/SKILL.md`、任意 `caveman*` / `cavecrew*` 前缀兄弟条目（含 `caveman.local` 这类非 `-` 分隔名、含 dangling）为 symlink 时统一判 `abnormal`，异常 core 内任意深度的嵌套 symlink 同样阻断修复；symlink 侦测用前缀匹配，替换 / 备份范围仍只限 `caveman` / `caveman-*` / `cavecrew` / `cavecrew-*`；staging 目录、staged 读取与源扫描阶段的文件系统错误也返回结构化 `failed`，`plan` 输出 `plannedAction: blocked` 与 `blockedReason`，`init` / `reset` / 显式 `install-caveman --yes` 均拒绝替换且不 clone；人类可读 `check` 现渲染 maintenance 状态、pinned ref、planned action 与 blocked reason。备份决策以 clone 后重算的 family 为准：clone 期间出现的已知旧版或可修复副本同样先备份再替换。
- `check` / preflight 的修复提示（`install-external-skills`、`install-caveman`、`ensure-npm`、`install-java`）改为通过 `onboard_command()` 生成已安装脚本的绝对路径命令，POSIX 用 `shlex.join` 使空格、`$`、反引号、glob 等元字符保持字面量；Windows 仅支持 PowerShell：普通参数不加引号，仅含特殊字符的参数用单引号包裹（`'` 翻倍），需要引用 argv[0] 时才以 `&` 调用，并在提示前标注 “Run in PowerShell:”，不承诺 cmd.exe；此前的 `python scripts/onboard.py …` 相对路径只能在 Skill 目录内执行。
- Caveman 版本识别增加完整受管 family 的目录集合与内容指纹校验：已知核心配自定义 sibling、部分安装或混合版本均停止覆盖；异常核心不能授权覆盖未知 companion，非 symlink 异常核心仅在不存在未知 companion 时可修复，任意顶层或嵌套 symlink 均保持 fail-closed 报告。staged source 校验完整 pin，下载后、替换前重新检查本地漂移，保留原备份 / 回滚机制与可选维护边界。
- 修复 Caveman 版本识别的 partial family 漏判：core `caveman/` 缺失但 companion 命中已知 family 时，不再判为普通缺失安装（`missing` 仅保留给完全无 family 内容的布局），统一归入 `unknown-drift` 并进入 `attention-required`，只报告不覆盖；新增回归测试覆盖该布局。
- 修复 impeccable stable 副本内 5 组问题（按用户决定在本仓直接修复，与 pinned 上游形成有意差异，建议上游修复后重新 pin）：`live-browser.js` 三处用户可见 `live-poll.mjs` 文案改为 `impeccable live-poll`，五处指向已删除模块的维护注释改为引用 compiled engine；Svelte 会话 reset 只清理当前会话的 handled 记录，不再清空全部历史；`impeccable.cmd` 在 delayed-expansion 子例程内校验 `IMPECCABLE_DOWNLOAD_BASE`（仅放行 URL 字符），并为 `.part` / `.sha256` 暂存文件加入进程唯一后缀。MANIFEST 的 impeccable `treeSha256` 同步重算。
- Caveman 文本 `plan`、显式安装及 `init` / `reset` 维护报告展示拒绝原因、备份路径和恢复错误，不再只给出笼统失败状态。

### 变更

- 将 `AGENTS.project.md` 标题从「Codex 项目级规则」改为「项目级规则」，避免把项目级模板误绑到 Codex host。
- `sync` / `同步` 的 required external Skill 安装步骤扩展到 `i-have-adhd`：sync 在复制 Onboard 后用已同步 `onboard.py install-external-skills --skills ponytail,ponytail-review,ponytail-audit,ponytail-debt,i-have-adhd` 从 stable mirror 安装并校验 5 个 `SKILL.md`；`i-have-adhd` stable 路径同样不得作为同步表 `cp` / `rsync` 行。README 两份文件与版本化 automation prompt 同步更新。
- 对齐 GitNexus 可迁移索引存储、content retention 隐藏正文及 `gitnexus embeddings` 原地补向量边界。外部存储通过 `gitnexus status --repo <registered-target> --json` 的 `storagePath`（或带 `--repo` 的文本 `Index storage`）确认；该命令不证明工作树新鲜度。工作树 CLI `status --json` 使用 `up-to-date` / `stale`，与 MCP 的 `current` / `behind` / `diverged` / `unknown` 分开判断，不能因健康状态不是字面 `current` 而反复重建。
- 项目 `.gitignore` 模板增加 `/AGENTS.md.*`，忽略 Onboard backup-then-overwrite 留在仓库根的 `AGENTS.md.YYYY-MM-DD-N` 备份；活的 `AGENTS.md` 与共享 `.agents/skills/**`（含 React Bits）仍默认可追踪，未重新加入会覆盖该目录的 `.agents/`。

### 文档

- `README.md` / `README.html` 的项目 `.gitignore` 示例同步 `/AGENTS.md.*`。
- README 两份入口明确 Caveman 替换白名单与更宽的 symlink 侦测范围，并补充完整 family 身份和 JSON 恢复结果契约；版本化 automation prompt 将 family 指纹纳入人工 pin 评审边界，不同步 live automation。
- 修正恢复与验证 lessons：私有目录保存完整文件快照，备用 patch 包含 staged + unstaged 并另存未追踪文件；恢复不改用户索引。管道示例立即保存并返回 runner 退出码，而不是只打印状态。

### 验证

- 契约测试确认模板含 `/AGENTS.md.*`、不含 `.agents/`，并用 `git check-ignore` 证明根备份被忽略、`.agents/skills/**` 仍可追踪。
- 契约测试锁定 catalog 条目、stable manifest 仓库 / Skill 条目、冻存字节 SHA-256 == 已评审基线（`3170b16a…`）、LICENSE 存在与 `REFERENCED_SKILLS` 成员；`python -m unittest discover -s tests` 全量通过；隔离目录 `install-external-skills --skills i-have-adhd --source auto` 离线安装冒烟通过。
- Caveman 维护回归套件覆盖 family 指纹识别与 fail-closed 边界：嵌套 symlink（含异常 core 组合）、未知 companion、post-clone 漂移复查、备份 / 回滚恢复、以及 `run(init)` 与显式 `install-caveman` 从缺失状态的 JSON 派发路径（升级成功且保留备份）；i-have-adhd 套件覆盖缺失 / 部分安装的自动重装与 stable 镜像 checksum 拒绝。

## v1.0.14（2026-09-08）

### 修复

- 修正 `lessons-record` 把新 ID 格式写成仓库内全局唯一的声明：该格式只保证新 ID 之间互不相同，与保留的既有 ID 共用命名空间；写入前必须搜索 ID 及其派生锚点，命中则换 slug。可选 `merge=union` 只覆盖 index / topic / archive，刻意排除会被裁剪改写的 `.trellis/spec/lessons.md`。契约测试堵住分隔名解析顺序可被颠倒仍绿、owner 只作为 ID 子串命中、以及本仓库 post-cutover 记录落在标记块外等空转路径。

### 变更

- 对齐 Codex 内置 planning / `update_plan` 默认关闭：只有当前会话工具列表明确暴露时才可使用，不得静默写入 `tools.update_plan.enabled`。
- 对齐 Codex MCP 服务器名允许 package-style（`:`, `@`, `/`, `.`）；不要把这类名称当成非法并改写配置，也不要静默写入各 MCP tool 的 `output_token_limit`。
- 对齐 GitNexus 的 watch 命令边界：`gitnexus watch` 是保留入口，只说明 `analyze --watch` 与 `gitnexus auto-sync` 的分工且不启动任一者；不要默认启动长期 watcher，索引刷新仍用一次性 `gitnexus analyze`。
- 仓库内新增 OMP 版本监控，infra 优化。
- `lessons-record` 改为按 lessons 分隔名分片写入：分隔名只取当前仓库 `.trellis/.developer` 的 `name=`（必须匹配 `^[a-z0-9]+$`，读到不合规值同样停下询问而非改写），linked worktree 回读主 checkout，读不到则停下询问；追加内容包进 `<!-- lessons:<name>:start -->` / `<!-- lessons:<name>:end -->`，只写自己的块，显著减少多人 PR 合并时的 lessons 冲突；lesson ID 同步改为 `LESSON-YYYYMMDD-<name>-<slug>`，分隔名原样入 ID，避免两人同日同 slug 撞 ID。

## v1.0.13（2026-09-01）

### 修复

- `check --json` 在用户尚无 `~/.omp` 时不再执行 `omp plugin list`，避免只读检查创建 `.omp`；已配置 OMP 时仍完整检测官方 Ponytail plugin 冲突。
- 项目 `.gitignore` 增量合并后使用原生 `git check-ignore` 验证 Trellis 必须追踪 / 必须忽略路径；既有 `.trellis/` 等宽泛父目录排除会给出具体来源行并阻断，而非文本齐全却语义失效的假绿。探针按 NUL 分隔字段读取 git 给出的判定模式，`!.en[v:]` 这类含冒号模式的反向包含不会被反读成“已忽略”。
- `init` / `reset` / `init-projects` 等写入模式的 `--json` 现在只向 stdout 输出单个 JSON 文档。此前会先输出计划文档、再输出 Trellis 报告文档，并夹杂 `Backups:`、`Verification passed.` 等散文，`json.loads` 在每次成功运行上都会失败；计划字段仍留在根层，`mode` 与 `plan` / `check` 位置一致。
- 项目 `.gitignore` 模板补上裸 `.env`。此前只忽略 `.env.local` 和 `.env.*.local`，最常见的 `.env` 反而可被提交。
- External Skill 目录校验和不再把本地生成的 `__pycache__`、`*.pyc` 和工具缓存计入指纹。此前在仓库根运行一次 pytest 会在受管 stable 快照内写入字节码缓存，使后续安装与 promotion 报告校验和不匹配；干净快照的既有 pin 不受影响。
- book 门禁路由行补回被改写丢掉的触发词。`book-ddia-data-design` 的三处路由此前都漏掉规范中的 API 所有权，`book-release-readiness` 把「deployment / rollout / migration / runtime 运维行为」压缩成只剩 deployment，Trellis fallback 还把 background job 写成 job；只命中被丢掉那一段的改动会静默跳过强制 reviewer。全局路由表、project-only fallback 与 Trellis fallback 现在逐条覆盖各 `book-*/SKILL.md` 自己列出的触发词。
- `onboard.py` 每次 `run()` 开始时重置 `UNVERIFIED_CHECKS`。此前该模块级列表跨调用累积，同进程内连续运行多个模式时，后一次会报告自己从未跳过的检查。
- External Skill 目录的拷贝、指纹与比对现在对 `*.pyc` / `*.pyo` 采用一致的排除语义：只排除文件，不排除同名目录。此前名为 `pkg.pyc` 的目录会被拷贝阶段整棵丢弃，其中的文件却仍计入 `treeSha256`，导致拷贝结果与校验和互相矛盾。

### 变更

- 对齐 GitNexus 升级后必须用 CLI 重新 analyze 的索引语义。MCP repository allowlist 未覆盖时 GitNexus MCP 对该仓库不可用，不得当作 MCP 可读；fail-closed 只读不走 MCP 写入；二者均不阻止 CLI 刷新。同时对齐已移除的非功能 group matching 旋钮、`--self-commit` 与 Codex plugin marketplace 不能替代全局 `gitnexus-mcp` 的使用边界。
- 对齐 Codex 可选 MCP 启动宽限期、项目级 plugin catalog 合并，以及 extension 可在模型前检查或替换 MCP tool result 的可用性判断。
- `AGENTS.project.md` 收敛为 project-only fallback、项目路径和硬性边界，删除全局工具 / reviewer 状态的重复副本；正常 `init` / `reset` 与 project-only 的激活边界现在明确区分。
- book-derived 门禁改为单一事实源：全局 AGENTS 维护客观触发与 Gate lifecycle，各 `book-*/SKILL.md` 独占 reviewer 状态、输出 schema、修正回路和 stop condition；Trellis 负责编排，并保留全局路由不可见时可自举的最小 objective-trigger fallback。
- 精简项目 `.gitignore` 中已被 `.trellis/*` 覆盖的运行时重复行，并移除同样冗余的 `.trellis/workspace` 条目；目录 / symlink 语义改由无尾随斜杠的 `.trellis/*` 本身提供，workspace 目录、workspace 内容与顶级 workspace symlink 的忽略结果不变。报告目录仍保持本地忽略，不要求提交 Git。
- 项目 `.gitignore` 的 `output/` 收窄为 `/output/`，只忽略仓库根的构建输出目录；同名嵌套源码目录（例如 `src/output/`）不再被连带忽略。

### 验证

- 新增 `git check-ignore` 语义探针测试、`check --json` 不创建 `~/.omp` 的回归测试，以及 External Skill 目录指纹忽略字节码 / 工具缓存的回归测试；契约测试同步断言 book 门禁的单一事实源归属，并按各 `book-*/SKILL.md` 的规范 bullet 数量逐 token 校验三处路由行的触发词覆盖，新增规范触发词时未同步路由会直接失败。每个 token 只在承载该 gate 谓词的那一行内计命中，因此 `API`、`queue`、`migration` 这类短词不会被文件其他位置的无关提及满足；此前按 bullet 取单个代表短语的写法漏检 `queue / event / stream / job`、`ETL / analytics` 与 `data pipeline`，删掉这三段不会失败。
- 新增含冒号反向包含模式（`!.en[v:]`）必须判定为“未忽略”的回归测试，以及 `init-projects --json` 成功路径解析为单个 JSON 文档的回归测试；两者均以重新引入原缺陷的方式确认会失败。
- 收紧既有断言的判定力：宽泛父目录排除的失败信息按 `文件:行号:模式` 断言具体来源记录，不再用 `.trellis/` 子串（模板自身追加的反向包含行同样含该子串，会放过丢失来源的信息）；`git` 完全不在 PATH 时的降级单独覆盖，与既有 exit 128 桩分属 `run_project_command` 的两条分支；External Skill 缓存回归测试改为枚举全部 6 项排除（`__pycache__`、`.pytest_cache`、`.ruff_cache`、`.mypy_cache`、`*.pyc`、`*.pyo`）并断言拷贝与指纹丢弃同一集合，同时覆盖名为 `pkg.pyc` 的目录必须保留——该拷贝 / 指纹一致性此前无回归测试；reviewer `Status:` 枚举归属改为按成员集合精确比对并禁止委托文档出现任何枚举形声明，此前的子串断言在枚举新增状态或委托文档抄录截断前缀时均不会失败。
- book 门禁 lifecycle 的跨文档断言拆为逐文档独立子测试。此前全部集中在一条断言链上，首个失败即中止，一份文档漂移会掩盖同批其余文档的状态；现在每份文档、每项主题单独判定并单独报告。

## v1.0.12（2026-08-28）

### 变更

- 对齐 Trellis 的空 jsonl 启动门禁：sub-agent-dispatch 平台上 `task.py validate` 对零条 curated 的 `implement.jsonl` / `check.jsonl` 失败，`task.py start` 默认拒绝，只有用户明确要求空上下文启动时才使用 `--allow-empty-context`。
- 对齐 Trellis 的路径变更与整仓移除命令：`task.py rename`、`trellis ablate` / `trellis restore` 纳入 filesystem-safety 与用户确认边界；`[workflow-state:task_error]` 时先修复现有 `task.json`，不得另建任务。
- 对齐 Trellis 的 OMP `prompt_injection.skip_keyword`：生成的 OMP extension 与 Python per-turn hook 使用同一配置关键词跳过当轮 workflow-state 注入，跳过不等于关闭 Trellis 规则。

## v1.0.11（2026-08-27）

### 修复

- `init` / `reset` / `init-projects` 不再把空平台列表交给 `trellis init --yes`（Trellis 会因此默认安装 Claude 和 Cursor）。`--platform codex|claude|kimi` 在未给 `--trellis-platform` 时作为默认 Trellis flag；显式 `--trellis-platform` 覆盖该默认。`oh-my-pi` 仍必须显式给出 `omp` 和/或 `pi`。
- `plan --json` 增加 `trellisInit`，写出将要执行的完整 `trellis init` 命令。
- Trellis 平台 allowlist 对齐 CLI 0.6.15：补上 `kimi`、`grok`、`snow`、`dsh`。

### 验证

- 新增 `test_init_projects_defaults_codex_from_agent_platform`、`test_init_projects_rejects_empty_trellis_flags`、`test_plan_json_includes_resolved_trellis_init_command` 与版本化 `TRELLIS_INIT_PLATFORMS` 契约测试；不解析本机 `trellis init --help`。


## v1.0.10（2026-08-27）


### 变更

- `init` 对已合法的 bundled / required external Skill 壳（普通目录、普通 `SKILL.md`、frontmatter `name` 匹配）跳过，不再无备份覆盖。
- `init` 安装缺失 required external Skill 时不再经 dependency closure 覆盖已合法依赖；公开 `install-external-skills --skills` 仍展开依赖。
- `reset` 仍无备份覆盖全部 bundled Skills，并从当前 stable snapshot 强制重装全部 required external Skills。
- `plan --json` 对 Skill 目录操作输出 `plannedActionOnInit` / `plannedActionOnReset`。
- 全局和项目 `AGENTS.md` 仍备份后覆盖；项目 `.gitignore` 仍只追加模板缺行；`init-projects` 仍不写全局 Skills。

### 验证

- 新增 / 强化 `test_init_skips_valid_bundled_and_external_skill_shells`、`test_reset_overwrites_valid_bundled_and_external_skills` 与 `plan` 的 Skill 写入动作断言。



## v1.0.9（2026-08-27）

### 变更

- `sync` / `同步` 在复制 Onboard 后必须用已同步 `onboard.py install-external-skills --skills ponytail,ponytail-review,ponytail-audit,ponytail-debt --scope global --source auto` 从 stable mirror 安装 required Ponytail Skills，并校验 4 个 `SKILL.md`；不得把 `assets/external-skills/stable/skills/ponytail*` 加为同步表拷贝行。
- 正常 `init` / `reset` 与本仓库 `sync`：若用户主目录已存在 `.omp`（POSIX `~/.omp`，Windows `%USERPROFILE%\.omp`），把同一 `AGENTS.global.md` 备份后覆盖写入 `~/.omp/agent/AGENTS.md`；目录不存在则跳过且不创建 `.omp`。`--global-agents-path` 只覆盖 Codex 目标。
- `--global-agents-path` 指向 `~/.omp/agent/AGENTS.md` 时，`init` / `reset` 只保留一条写入操作，避免对同一文件做两次备份移动。
- External Skills stable set 升级为 `2026-08-27.1`：通过 `promote-external-skills-stable` 从上游 HEAD 刷新 mattpocock/skills、impeccable、ui-ux-pro-max-skill、shadcn-ui 与 ponytail 五个 repository 的原样快照、tree digest 和许可证文件。
- `init` / `reset` 对解析后相同路径的 `file` 操作只保留一条并只备份一次，覆盖 `--global-agents-path` 与项目 `AGENTS.md` 撞上 OMP/Codex 目标的情况。版本检查 prompt 的 OMP AGENTS 校验不再依赖被忽略的根 `AGENTS.md`。

### 验证

- 全量 Python unittest `180` 项全部通过（`python3 -m unittest discover -p 'test_*.py'`，97.278s）：`test_workflow_contracts` 37、`test_onboard_multi_projects` 34、`test_onboard_ponytail_integration` 29、`test_onboard_external_skills` 24、`test_install_sh_agent_cli_flow` 24、`test_knowledge_base_p1` 18、`test_validation_evidence_v2` 9、`test_onboard_agent_cli` 5。
- 本轮新增 OMP AGENTS 路径覆盖已包含在上述 `test_onboard_multi_projects` / `test_workflow_contracts` 中：无 `.omp` 跳过、存在则覆盖写入、`--global-agents-path` 同目标去重、项目根撞 OMP agent 目录只写一次并只备份一次、Windows `USERPROFILE` stub、fresh-clone prompt 不依赖根 `AGENTS.md`。


## v1.0.8（2026-08-26）

### 新增

- Ponytail 4 个核心 Skills（`ponytail`、`ponytail-review`、`ponytail-audit`、`ponytail-debt`）作为 required external Skills 接入：正常 `check` / `init` / `reset` 检查全部 18 个 required external Skills，缺失或损坏时不询问、直接从 vendored stable set 补装或修复，失败即阻断；stable set 升级为 `2026-08-26.1`，固定 Ponytail `v4.9.0` 上游 commit、MIT license、tree SHA-256 与第三方声明。
- `promote-external-skills-stable` 支持首次注册 manifest 中尚不存在的新 repository：新增 `--repo`、`--license` 与可重复 `--license-file SOURCE=STABLE_PATH`，从 catalog 选择与 `--repo` 精确匹配的 external entries 生成 candidate tree；既有 repository 只允许 `--repo` 一致性复核并拒绝 license 参数，杜绝静默改写元数据。
- `check --json` 新增 `ponytailProvider` 只读检测：Codex / OMP 官方 Ponytail plugin 已启用时报告 `provider=conflict`，`check` 失败且 `init` / `reset` 在写 stable copies 前阻断，根安装器同样停止；plugin 已安装但禁用只报告不阻断，CLI 不可用报告 `unknown`。Onboard 不执行任何 plugin 安装、启用、禁用、信任或卸载。
- 全局 `AGENTS.md` 模板新增 `Code Readability` canonical 规则：正确性、安全、运行时特性、明确需求和项目约定优先，可读性与可维护性高于源码行数、文件数和最小 diff；`AGENTS.project.md` 增加最小 fallback，`trellis-workflow` 明确 ponytail → 定点 smoke → ponytail-review → Code Readability Review → 最终 `project-validation` 的主动调用顺序。

### 变更

- 将全局 `AGENTS.md` 模板的 `Code Readability` 章节改为中文标题「代码可读性」，正文与英文版语义对齐；check summary 仍使用 `Code Readability Review` 协议字段。

### 验证

- 全量 Python unittest 160 项全部通过，其中 Ponytail 集成测试 18 项覆盖 catalog/stable manifest、promotion 首次注册与拒绝路径、provider 检测矩阵和 workflow 文档契约。
- 隔离 HOME smoke 8 个场景全部通过：Ponytail 缺失 / 完整 / 部分缺失 / 损坏修复、官方 plugin enabled 冲突阻断（check 与 init 均失败且零写入）、plugin disabled 放行、CLI 不可用报告 `unknown`、reset 前后 Ponytail config 文件字节一致。

## v1.0.7（2026-08-20）

### 新增

- 为 scenario-backed 验证证据新增 `validation-evidence.v2.schema.json`、确定性语义 validator 和仓库级共享 fixtures（`tests/fixtures/validation-evidence/`）。v1 继续服务通用 / 历史 report evidence；BDD 可追溯性必须从 SHA-verified JUnit XML 或 Playwright JSON 中提取唯一 passed case，并要求 case 内 `sbtd.sourceLocatorDigest` 等于重算 locator。

### 变更

- 对齐 Trellis stable 更新后的 hook 生效边界：升级并运行 `trellis update` 后，如更新涉及 SessionStart、PreToolUse 或其他 hook 配置，现要求先重启对应 Agent host / IDE，再验证新会话身份或 hook 行为，避免将既有进程的旧配置误判为更新已生效。
- 对齐 Trellis 的 active-task pointer containment：`task.py start` / `set-*` / subtask 与平台读取器不得跟随解析到项目外的任务路径；升级后不要假设 `trellis update` 会改写既有 session pointer，越权 pointer 按无任务处理。

### 修复

- 将 mattpocock/skills stable 镜像提升到 `v1.2.3`，使 `diagnosing-bugs` 的命令、输出和捕获产物先脱敏，并采用跨 Agent harness 的 subagent 表述。
- 恢复 v1 报告 checksum / digest 一致性门，并写明 v1 Schema 只校验 digest 形状；补齐 locator 规范化：`ensure_ascii=False`、`./` 段丢弃、commit trim/lower、空 optional→`null`；把 stale-commit 收窄为 declared-SHA 一致性；统一 evidence schema / validator 路径到 `project-validation` Skill root；保留 untrusted environment 拒绝条件；把 v2 fixtures 移出 bundled Skill 树，避免 `init` / `reset` 整目录安装把 JUnit / HTML 样例写入项目。
- 修复 `writing-great-skills` 上游删除后的 reset 迁移：其自身及更早的 `write-a-skill` 目录现在都会在 `writing-for-agents` 完整校验并提交后删除；迁移失败保持 fail-closed 和 rollback 语义。
- 修复 `init` / `reset` 在发现 mattpocock legacy 目录身份冲突时仍会先安装 external Skills 并写入全局 / 项目文件的问题：现在在 bundled rename 检查之后、任何写入之前做 identity preflight，冲突时 fail-closed 并保留原目录。

### 变更

- `grilling` 改为 design tree / frontier 的分轮澄清；每轮只提出前置条件已满足的问题，环境事实可并行调查，用户决策仍需等待用户回答。
- 新增 `migrate-external-skills` 全局命令：先对所有受管 mattpocock legacy 目录做 frontmatter identity preflight，再安装 canonical replacement，并迁移或删除 `diagnose`、`write-a-skill`、`writing-great-skills`、`to-prd`、`to-issues` 和 `zoom-out`。

## v1.0.6（2026-08-03）

### 修复

- 修复项目 `.gitignore` 模板误忽略项目 `AGENTS.md`、`CLAUDE.md`、共享 `.agents/skills/**` 和 Trellis 生成的 `.claude/**` 平台集成：这些受管控制文件与生成资产现在默认可追踪，只保留 `.claude/projects/`、`.claude/worktrees/`、`.claude/settings.local.json`、`.omp/plugins/` 等明确的本地运行态忽略项。
- 修复根安装器目标平台参数容易被误解为全局规则平台选择器的问题：`--platform` / `-Platform` 只选择 Agent CLI 与 MCP adapter；默认全局 AGENTS 仍使用 Codex 路径，只有显式 global AGENTS path 才覆盖，project-only 不写全局 AGENTS。
- 修复版本检查自动化的写权限范围：安装器、Onboard 实现、catalog、项目 `.gitignore` 模板与契约测试只可读取、评估或验证；无人值守运行不得修改这些实现和测试资产。

### 迁移

- `init` / `reset` 不会自动删除旧模板已经写入项目 `.gitignore` 的 `.claude/`、`CLAUDE.md`、`.agents/` 或 `/AGENTS.md`；既有项目需要在确认追踪边界后手工移除这些旧行，并用 `git check-ignore` 复核。

### 变更

- External Skill 安装改为 stable-first：默认 `auto` 与显式 `stable` 都从 Onboard 内经过 review、精确 revision 和 checksum 固定的 stable set 离线安装；只有显式 `--source upstream` 才直接获取当前上游，失败时不自动回退。
- 将 14 个受管 external Skills 提升到 stable set `2026-08-03.1`：固定 promotion 时的 mattpocock/skills、impeccable、ui-ux-pro-max-skill 与 shadcn-ui 上游 revision；通过 promotion 流程刷新 tree digest 和许可证文件。
- 项目模板选择以无尾随斜杠的 `.trellis/workspace` 忽略目录或顶级 symlink 及其所有内容，包括 workspace `index.md`、开发者 journal 与 trace；这有意不同于上游 Trellis 默认会 stage workspace 内容的策略。
- 对齐 Trellis 的 Codex hook 上下文恢复路径：bundled `trellis-workflow` 现在要求升级后保留单一 context prelude，并在注入标记不完整时依赖受管的 saved `SubagentStart` 恢复，而非手工粘贴任务数据或放宽注入上限。
- 明确 Trellis 的平台调度边界：共享 `.trellis/**` 只定义 workflow gate，不标识运行平台；当前 host 与 `.codex/**` 或 `.omp/**` 生成资产决定执行机制，二者共存时不得由静态审查强行选择。`codex.dispatch_mode`、Inline 与其 fail-closed fallback 仅属于 Codex；当前 OMP host 使用 OMP `task` worker 和 agent 定义。Channel 保持显式确认的持久协作 runtime；同一变更职责只能有一个写入执行者，用户请求的独立只读复核可以并行。
- 版本检查新增 stable-tag 配置、workflow、migration manifest 与平台集成的强制证据门；Trellis v0.6.10 的 `SubagentStart` 修复不再被误述为首次启用 Codex subagent。
- 移除 `sync` / `update` 流程禁止 Agent 提交和推送的限制；在用户明确指示时，Agent 可以提交并推送已验证的仓库变更。
- `grill-with-docs` 状态透明度不再无条件制造重复确认门：仍必须说明调用状态与原因，但只有调用与跳过存在会改变需求、领域边界或实现决策的实质权衡时才询问用户。
- 版本检查自动化的允许扫描、影响分析和验证范围扩展到根安装器、项目 `.gitignore` 模板与契约测试，并明确无人值守任务不得通过交互提问升级为 `update`、`sync`、commit 或 push。

### 文档

- 新增 OMP SBTD 上游提升 PRD 与运行手册，区分 `640-skills` 已提交上游、KPi Kit / Plugin 集成、npm 发布、用户安装和新 Session 生效等状态，并固定 Plan / Apply、证据与回滚边界。

### 验证

- 完整 Python 契约测试增至 121 项并全部通过；额外以默认 `auto` 实际安装全部 14 个 external Skills，确认统一使用 stable set、无需 fallback 且目标 `SKILL.md` 全部存在。

## v1.0.5（2026-07-28）

### 修复

- 修复手动 `update` / `更新` 将归档文件名后缀字面写为 `index` 的规则错误；归档现在按日期使用从 `1` 开始、当日递增的正整数序号，并已更正 2026-07-24 与 2026-07-25 的归档文件名。
- 修复 Onboard 将 Oh My Pi 与 Pi 混为 Trellis 初始化平台的缺口：`omp` 现在作为独立受支持 flag 透传为 `trellis init --omp`，并明确禁止替换为 `--pi`；`pi` 保持独立语义。

### 许可

- 为 bundled `web-ui-autotest-generator` 增加 `NOTICE`，声明 `Copyright 2026 KunoLu` 和 Apache License 2.0 适用边界；独立安装和本地同步后的 Skill 现在随目录分发完整许可与版权声明。

### 变更

- 对齐 Trellis 的 Pi shared-skills 迁移边界：当项目仍有 legacy `.pi/skills/` 时，bundled `trellis-workflow` 现在要求使用 `trellis update --migrate` 完成受管重命名，避免手工移动造成双重发现或破坏迁移安全检查。
- 对齐 Maestro MCP 的 Cloud 诊断能力：全局规则模板和 `maestro-mobile-e2e` 现在明确在 Cloud upload 终态后可读取 per-flow run 的状态与 artifacts；README 两种格式同步说明该能力只用于诊断，不替代 Maestro CLI 的正式 E2E 执行与报告。
- 对齐 Trellis 的受管更新边界：bundled `trellis-workflow` 和 `trellis-channel` 现在明确子代理上下文注入的默认字节上限、单次跳过关键词、受限的 linked-worktree 信任目录，以及 Codex 子代理模型设置在更新后的保留与复核要求，避免通过无限上下文或宽泛路径信任绕过安全边界。
- 更新 Playwright MCP 的 Onboard 安装引导：当所选 Playwright 发行版提供内置 MCP server 时优先使用 `npx playwright mcp`，否则继续要求选择兼容的专用 server；保留 MCP 可见性确认与项目级 Playwright CLI 不可替代的边界。

## v1.0.4（2026-07-19）

### 修复

- 修复根 Bash 与 PowerShell 安装器中 `--yes` / `-Yes` 仍会询问 `Install project AGENTS.md...` 等 yes/no 问题的语义缺口；两个入口现在统一对全部 yes/no 提示回答 Yes 并跳过最终确认，同时保留无默认值的选择和文本输入。

## v1.0.3（2026-07-19）

### 修复

- 锁定 bundled `web-ui-autotest-generator` 在仓库本地 sync 允许列表中的完整 source / target 映射，并让版本检查 automation 同时校验 bundled Skill 同步覆盖和最新 `CHANGELOG.md` 维护契约。
- 修复根 `install.sh` 在逐项目检查触发 React Bits 选择时误从项目清单 process substitution 读取输入、继而无限输出 `Invalid choice.` 的问题；交互提示现在固定读取脚本启动时保留的原始 stdin，并在输入流关闭时明确失败退出。
- 修复付费 React Bits Skill 被 shadcn CLI 写到项目根 `SKILL.md` 的问题；Bash 与 PowerShell 安装器现在固定写入 `.agents/skills/react-bits-pro/SKILL.md`，已有目标直接覆盖且不留备份，并校验目标实际生成。
- 修复项目 `.gitignore` 只按完整模板块判断、导致部分已有规则被整段重复追加的问题；现在按精确非空行求差集，只追加缺失内容，重复执行保持幂等。
- 将 Bash 与 PowerShell 安装器的启动标识升级为带前置空行的 91 列 `KUNO` / `Tips` 双栏欢迎面板，集中展示 `--platform`、`--projects-root`、`--init-projects`、`--action` 和 `--dry-run`；默认 TTY 延续紫色渐变，显式禁色或非 TTY 使用相同布局的无色版本。同时修复 Bash 将内部 `NO_COLOR=0` 状态误判为外部禁色请求、导致交互终端始终退化为无颜色字符画的问题。
- 修复审核发现的安装器兼容性与契约缺口：Bash 仅在参数解析后初始化交互输入 fd，closed stdin 的 `--help` / 非交互项目模式不再输出 `Bad file descriptor`；PowerShell 脚本恢复 UTF-8 BOM；React Bits 检查提示与自动化版本文件 allowlist 也与实际覆盖、版本基线和输出路径保持一致。
- 修复 UTF-8 BOM `.gitignore` 的逐行比较：比较时忽略首行 BOM、写回时保留原始字节前缀，完整模板第二次执行不再误追加首条规则。

## v1.0.2（2026-07-18）

### 许可

- 新增根目录 `LICENSE`，本仓库原创内容采用 Apache License 2.0。
- 确认 bundled `web-ui-autotest-generator` 为个人独立实现；将其目录内的 MIT License 替换为与仓库根一致的 Apache License 2.0，保证独立安装时许可文本随 Skill 一起分发。
- 为自包含 `sbtd-workflow-onboard` 的原创内容增加与仓库根完全一致的 Apache License 2.0 `LICENSE`，并增加 `Copyright 2026 KunoLu` 的 `NOTICE`，确保公开安装和本地同步后的独立 Skill 保留许可与版权声明。
- 为 `templates/skills/` 下除已单独许可的 `web-ui-autotest-generator` 和第三方衍生的 `seo-geo` 外的其余 bundled Skill 原创内容增加相同 `LICENSE` 和 `NOTICE`；既有第三方来源说明继续保留，不修改任何 `SKILL.md`、脚本、references、assets 或运行逻辑。
- 完成 bundled `seo-geo` 的来源和许可证核验：增加 Apache License 2.0 `LICENSE`，在 `NOTICE` 中固定 ReScienceLab/opc-skills 上游 source、revision 和本地修改范围，并将 `Copyright 2026 KunoLu` 严格限定于 frontmatter 适配、尾随空白清理和 bundled packaging。

### 变更

- 将 bundled `lessons-record`、`project-validation`、`trellis-channel` 和 `trellis-workflow` Skill 的中文说明逐句等义翻译为英文，保持触发条件、执行顺序、门禁、状态值和安全边界不变。
- 将 `web-ui-autotest-generator` 从受管 external stable 镜像迁移为 `sbtd-workflow-onboard/templates/skills/` 下的 bundled Skill，保持原 `SKILL.md`、脚本、references、assets 和功能逻辑不变；从 external stable manifest / notice 移除对应条目，将 bundled 目录的许可统一为 Apache License 2.0，将原中文 `README.md` 原样改名为 `README.zh-CN.md`，并新增逐句等义的英文 `README.md`。
- 为 bundled `web-ui-autotest-generator` 的 frontmatter `description` 补充与现有中文语义对应的英文触发词，覆盖 frontend / backend、pages、routes、components、APIs、user flows、Playwright UI tests、Chinese test reports 和跨页面覆盖检查。
- 修正长任务中 `caveman auto-lite` 达到阈值后仍可能不启动的问题：由全局 AGENTS 模板统一自动生命周期，增加单调 eligibility latch、消息级保护区、仅新主要目标重置、配置缺失默认 auto 和 compaction / handoff 状态连续性；external `caveman` Skill 保持上游原样。
- 强制每次完整执行 `grill-with-docs` 后立即调用 bundled `book-ddd-distilled-modeling` 做独立边界二次审核；`grill-with-docs` 内嵌的 external `domain-modeling` dependency 不再视为替代，必须向用户输出 `DDD Boundary Review`，未达到 `confirmed` 不得进入需求确认、PRD、design、Trellis task 或实现。
- 为其余 4 个 bundled `book-*` Skill 增加客观开发触发门禁和完整状态机：`Book Gate Plan` 使用 planned / running / passed / blocked / not-required，legacy 与 refactoring 通过受控 safety-seam-only 回路避免死锁，DDIA 只强制 shared / persistent / cross-request / cross-process cache，Release Readiness 位于所有适用测试工具 Gate 和项目验证之后并区分必需验证与可选检查；未命中场景仍保持按需调用。

## v1.0.1（2026-07-18）

### 修复

- 删除仓库根目录下指向不存在 `.agents/skills/sbtd-workflow-onboard` 的 `.claude/skills/sbtd-workflow-onboard` broken symlink，避免 Claude Code 误判项目级 Skill 来源。
- 保持根 `sbtd-workflow-onboard/` 为唯一公开 discovery entrypoint，不再提交由本地 Agent 安装器生成的项目级 alias。

### 文档

- README 同时提供默认分支最新内容和指定 Git tag 两种安装命令。
- 明确 `skills@latest` 固定的是 npm 上的 Skills CLI 版本通道；未带 `#ref` 的仓库 URL 安装默认分支 `main` 的最新 commit，而不是最新 tag。
- 明确正式 tag 保持不可变，修复通过新的 patch tag 发布。
- 新增根 `CHANGELOG.md`，从 `v1.0.0` 起按 tag、中文、倒序维护发布记录。

### 验证

- 增加仓库契约检查，禁止重新提交 `.claude` 项目级 Skill alias。
- 增加 README 最新版本 / 指定 tag 安装示例和 CHANGELOG 顺序检查。

## v1.0.0（2026-07-18）

### 新增

- 将 Onboard 能力收敛为根目录自包含 `sbtd-workflow-onboard` Skill，提供唯一 `SKILL.md` discovery entrypoint。
- 新增机器可读 `catalog.json`、Draft 2020-12 Schema、bundled Skill 模板和带来源校验的 external Skill stable fallback。
- 支持一个或多个项目路径的 `plan`、`init`、`reset` 和 project-only `init-projects` 流程。
- 支持通过官方 `npx skills add --global` bootstrap Onboard Skill，再由 Agent 执行完整初始化或重置。
- 纳入 Knowledge Base P1.1、Playwright / Maestro 验证契约、分层 lessons 和 SEO/GEO 等可选专项 Skill。

### 变更

- 仓库由旧 `kuno-workflow-onboard-skills` 布局迁移到 `sbtd-workflow-onboard`，canonical Skill 安装成功后按身份校验删除 legacy Onboard 目录。
- external Skill canonical 名称迁移为 `to-spec` / `to-tickets`，旧 `to-prd` / `to-issues` 仅作为迁移输入并在成功安装后删除。
- 根 `AGENTS.md` 和 `ENTRYPOINT.md` 保持 Git 追踪，分别作为仓库规则和版本监控的可恢复基线。
- 普通仓库维护、显式 `sync` 和手动 `update` 职责分离；只有 `sync` 按差异发布版本化 prompt 到 Orca live automation。
- 扩展 README 的全局安装、多项目、project-only、回滚、安全边界和响应式 HTML 说明。
- 将 Knowledge Base 集成方案移动到 `docs/prd/`，并归档 Codex `v0.144.5` 更新报告。

### 验证

- 增加 catalog、安装事务、legacy migration、多项目初始化、Agent CLI、Knowledge Base 和仓库工作流契约测试。
- 发布前全量 Python 测试共 88 项通过，并完成 README HTML 桌面端和移动端 Chromium smoke 验证。

