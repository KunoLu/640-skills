# Onboard Skill 执行 init

普通 `init`，不是 `--init-projects`。只选一个平台：`codex`、`claude`、`kimi`、`oh-my-pi`（`omp`）或 `antigravity`（`agy`）。方案 A 要求所选平台的原生配置根已存在；缺根先启动或初始化宿主，不由 Onboard 建根。Antigravity 仅装 App 也可以，不经 npm 安装 `agy`，不写其 MCP。

`plan --json` 包含安装 operations、路径来源和只读 `sbtdInit` 检查；不执行 CLI 安装或创建可选状态。先核对已选择的 v2 tag/commit 与安装副本，版本状态以[中文变更日志](../../CHANGELOG.zh.md)及其[英文对应版](../../CHANGELOG.md)为准；可复制的首次及重复 init 提示词见[中文 README](../../README.zh.md#onboard-prompts)和[英文 README](../../README.md#onboard-prompts)。

Required Question 4「要不要安装项目 `AGENTS.md`」必须单独确认。「逐项目汇总 AGENTS」只是汇报，不是同意写入。

初始 Agent version 查询可只读提前。安装器和直接使用 Skill 都须先完成 `check-projects`，再用相同范围预览 `plan --action init`。退役范围或目录交叠检查阻断时，不修复 CLI 或 npm，不写 MCP 或安装可选工具。预览不是退役授权。

```mermaid
flowchart TD
  start[Agent 调用 sbtd-workflow-onboard 执行 init] --> q[解析 Required Questions]
  q --> plat{目标 Agent 平台是否已给出且为单数?}
  plat -->|否或给了多个| askPlat[停下来问唯一平台]
  plat -->|是| q4{用户是否明确同意安装项目 AGENTS.md?}
  q4 -->|未表态| askAgents[停下来问 Q4]
  q4 -->|明确跳过| skipProjAgents[带 --skip-project-agents]
  q4 -->|明确安装| wantProjAgents[计划写入项目 AGENTS.md]
  askPlat --> stopAsk[等待用户]
  askAgents --> stopAsk
  skipProjAgents --> earlyCheck
  wantProjAgents --> earlyCheck[完整只读 check-projects, 尊重 AGENTS 选择]
  earlyCheck --> earlySafe{所有所选项目允许安装?}
  earlySafe -->|否| earlyBlock[报告逐项目冲突, 不执行任何安装或配置写入]
  earlySafe -->|是| earlyPlan["展示所选平台和项目的只读计划：plan --action init"]
  earlyPlan --> retirementGate{原生配置根已存在，退役与目录交叠检查通过？}
  retirementGate -->|否| earlyBlock
  retirementGate -->|是| preflight[检查 MCP 写入范围、本地工具与 Skills]
  preflight --> cliGate
  cliGate["check-agent-cli --platform 唯一平台"] --> cliOk{该平台 version 命令通过?}
  cliOk -->|Antigravity CLI 缺失| manualAgy[显示手动安装提示；已有 App 原生根可继续]
  cliOk -->|是| skipCli[already-installed: 不重装]
  cliOk -->|其他平台 CLI 未通过| npmForCli{npm 可用?}
  npmForCli -->|否| ensureNpm[ensure-npm 后再装 Agent CLI]
  npmForCli -->|是| installCli[按平台安装官方全局包并复验]
  skipCli --> plan
  manualAgy --> plan
  ensureNpm --> installCli
  installCli --> plan["按最终选项再次展示 init 计划，等待确认"]
  plan --> confirm{确认执行 init --yes?}
  confirm -->|否| abort[不执行后续 init 写入]
  confirm -->|是| stateCheck[Python 检查所有所选项目状态及安装目标]
  stateCheck --> stateOk{状态及目标允许写入?}
  stateOk -->|否| stateBlock[逐项目报告原因与下一步, Python 零安装写入]
  stateOk -->|是| provider{官方 Ponytail plugin 已启用?}
  provider -->|是| providerBlock["阻断: provider=conflict, 人工禁用或移除 plugin 后重跑"]
  provider -->|否或无法检测| identity{legacy Skill 身份冲突?}
  identity -->|是| failClosed[fail-closed: 不改任何目标]
  identity -->|否| extMiss{缺失或无效的 required external Skills?}
  extMiss -->|有| installExt[只安装缺失项, 不询问]
  extMiss -->|无| skipExt[已合法: 不重装]
  installExt --> writes[按 operations 写入]
  skipExt --> writes

  writes --> gAgents{获准的全局规则目标}
  gAgents -->|文件缺失| copyGlobal[写入获准路径]
  gAgents -->|已有且需要更新| bakGlobal[先备份再覆盖]
  gAgents -->|同字节或未获准写入| bundled
  copyGlobal --> bundled[bundled Skills]
  bakGlobal --> bundled
  bundled --> bExist{bundled Skill 壳合法?}
  bExist -->|缺失或身份无效| copyBundled[复制到本次解析的全局 Skills 根]
  bExist -->|已合法| skipBundled[跳过, 不覆盖]
  copyBundled --> gitignore[项目 gitignore]
  skipBundled --> gitignore

  gitignore --> gi{项目 gitignore 已含模板全部非空行?}
  gi -->|从未安装或有缺行| appendGi[只追加缺行]
  gi -->|已安装且行齐全| skipGi[skipped-already-present]
  appendGi --> pAgents
  skipGi --> pAgents{本轮是否写入项目 AGENTS.md?}
  pAgents -->|否| done
  pAgents -->|是且文件不存在| copyProj[复制项目模板]
  pAgents -->|是且文件已存在| bakProj[备份后覆盖]
  copyProj --> done[复查并逐项目汇总 AGENTS / gitignore / SBTD]
  bakProj --> done
```

## 从未安装 vs 已安装后再 init

| 对象 | 从未安装 | 已安装后再 init |
|---|---|---|
| 唯一平台 Agent CLI | 校验失败才安装官方全局包；Antigravity 仅提示手动安装 | version 通过则 `already-installed`，不升级 |
| npm / node | 仅缺失的已选 Agent 或明确接受的工具安装需要时处理 | 可用本地工具不因缺 npm 被重装 |
| 历史宿主条目 | 不安装、不退役 | 只读报告不是删除同意；确认序列见 README 的退役说明 |
| rtk / Java / Maestro | 询问后才装 | 已验证则跳过 |
| 15 个 required external Skills | 安装缺失或身份无效项；官方 Ponytail plugin 启用时阻断 | 已合法则跳过 |
| 退役 Skill 目录 | 不安装 | 只读报告；移除另走已确认的 `cleanup-legacy` |
| 15 个 bundled Skills | 复制到解析后的全局 Skills 根 | 合法壳跳过；缺失或身份无效才复制 |
| 全局规则 | 原生根缺失则拒绝；已有根时按[五端规则落点](../../sbtd-workflow-onboard/REFERENCE.md#global-rules)写入获准的缺失文件 | 同字节跳过，更新前备份；其他宿主的缺失或自定义文件须另行批准。`--yes` 不询问、不代为批准 |
| 项目 `AGENTS.md` | 仅当 Q4 同意时复制 | 同意写入则备份后覆盖 |
| 项目 `.gitignore` | 追加模板缺行 | 行齐全则 skip |
| task / developer / spec / lessons / bootstrap | 不预建；无状态正常 | 只读检查选中状态，保留数据；旧 `.trellis` 请求显式迁移 |
| MCP | 交互配置；提示词没提则不要静默写 | 已有配置不自动改 |
| Playwright / React Bits | 仅项目适用时询问 | 仍是条件项，不是全量重装 |

`onboard.py init` 不安装也不退役受管宿主条目。project-only 不进行全局安装。已有旧工具配置保留，不借本项清理；合法 Skill 壳被 init 跳过不代表内容已升级，版本对齐另走[upgrade](../../sbtd-workflow-onboard/REFERENCE.md#upgrade-alignment)。
