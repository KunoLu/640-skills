# Onboard Skill 执行 reset

`reset` 与 `init` 共用 Python 管线：plan → 所选项目只读状态／目标前置检查 → stable required external 安装 → 受管模板写入 → SBTD 复查。它不迁移或清理项目数据，也不卸载全局工具。


相对 `init` 的语义差：

- 用户明确要求重装／重置所选已有配置；版本对齐优先走有计划、备份与恢复证据的 `upgrade`，不是把 reset 当作升级器。
- React Bits：检测到既有 Free / Starter / Pro / Ultimate 时必须保留，不得默认改成免费版。
- 保留 containment、canonical 身份、事务 rollback 和用户确认；不调用 Trellis，不重建旧状态。

目标 Agent 平台仍是单数。Q4 项目 `AGENTS.md` 仍须单独确认。

执行前核对已审阅的 v2 包和真实目标，特别确认 bundled Skills 的无备份覆盖风险；需要保留定制内容时先另行授权备份或选择 upgrade。可复制的 reset 提示词见[中文 README](../../README.zh.md#onboard-prompts)和[英文 README](../../README.md#onboard-prompts)；v1 数据迁移不由 reset 执行。

无论使用根安装器还是直接运行 Skill，`check-projects` 通过后，都要先用所选平台、项目和 Skills 根运行只读 `plan --action reset`。退役或目录交叠检查未通过时，不修 CLI、不装 npm。若须分域退役，单独确认每个域并保存回执；随后用绑定回执的新预览重新进入正常检查流程。批准退役不等于批准最终 reset。

```mermaid
flowchart TD
  start[Agent 调用 sbtd-workflow-onboard 执行 reset] --> q[解析 Required Questions]
  q --> plat{目标 Agent 平台是否已给出且为单数?}
  plat -->|否或给了多个| askPlat[停下来问唯一平台]
  plat -->|是| q4{用户是否明确同意重写项目 AGENTS.md?}
  q4 -->|未表态| askAgents[停下来问 Q4]
  q4 -->|明确跳过| skipProjAgents[带 --skip-project-agents]
  q4 -->|明确安装或重置| wantProjAgents[计划备份后覆盖项目 AGENTS.md]
  askPlat --> stopAsk[等待用户]
  askAgents --> stopAsk
  skipProjAgents --> earlyCheck
  wantProjAgents --> earlyCheck[完整只读 check-projects, 尊重 AGENTS 选择]
  earlyCheck --> earlySafe{所有所选项目允许安装?}
  earlySafe -->|否| earlyBlock[停止本次 reset；保留现场及已有的退役证据]
  earlySafe -->|是| earlyPlan["安装器和直接 Skill 均先取同范围 plan --action reset；不修 CLI 或 npm"]
  earlyPlan --> earlyRetirement{退役与目录交叠预检允许继续？}
  earlyRetirement -->|否| sharedProof{"仅因共享启动器须分域退役，且各域归属可证明？"}
  sharedProof -->|否或证据不足| earlyBlock
  sharedProof -->|是，另行授权| needConfirm["从已审查的 rc.3 副本逐域预览和确认 retirement-only，保存各域计划与完成回执"]
  needConfirm --> bindPairs["固定原平台、项目与 Skills 根，逐域传 --retirement-binding PLAN RECEIPT，重新预览最终 reset"]
  bindPairs --> boundSafe{绑定后的范围与目录交叠检查通过？}
  boundSafe -->|否| earlyBlock
  boundSafe -->|是，保留这些绑定| preflight
  earlyRetirement -->|是| preflight[核对 MCP 写入范围并执行全局 check：runtime、tools、Skills]
  preflight --> cliGate["check-agent-cli --platform 唯一平台"]
  cliGate --> cliOk{该平台 version 命令通过?}
  cliOk -->|是| skipCli[already-installed: 不重装]
  cliOk -->|否| repairCli[只修复缺失或校验失败的 CLI]
  skipCli --> preserve
  repairCli --> preserve{React Bits 已检测到 tier?}
  preserve -->|是| keepTier[保留已检测 tier 和 registry]
  preserve -->|否或不适用| noRb[不询问也不安装 React Bits]
  keepTier --> plan
  noRb --> plan["用相同范围、最终选项和已有绑定再取 plan --action reset --json；不重复分域退役"]
  plan --> safeFinal{最终预览仍允许所示目标与效果？}
  safeFinal -->|否或范围变化| earlyBlock
  safeFinal -->|是| confirm{"已核对备份并批准最终 reset？有退役效果时须传最终 digest；仅撤回共享启动器时传原绑定"}
  confirm -->|否| abort[不执行最终 reset；不撤销此前单独确认的退役]
  confirm -->|是| stateCheck[检查所有所选项目状态及安装目标]
  stateCheck --> stateOk{允许写入?}
  stateOk -->|否| stateBlock[逐项目报告, Python 零安装写入]
  stateOk -->|是| provider{官方 Ponytail plugin 已启用?}
  provider -->|是| providerBlock["阻断: provider=conflict, 人工禁用或移除 plugin 后重跑"]
  provider -->|否或无法检测| identity{legacy Skill 身份冲突?}
  identity -->|是| failClosed[fail-closed: 原目录不动]
  identity -->|否| retirementWrite{本批有明确确认的退役写入？}
  retirementWrite -->|否| installExt
  retirementWrite -->|是| retireFirst[先执行退役并保存 retirementResult；受管围栏只做选择性编辑]
  retireFirst -->|失败或后态未知| stopWithReceipt[停止；保留私有计划、回执与备份]
  retireFirst -->|已成功| installExt[安装 required external Skills；若失败仍保留之前的退役回执]
  installExt --> migrate[只迁身份匹配的 legacy 目录]

  migrate --> writes[同一套 operations 回写]
  writes --> gAgents{全局 AGENTS 目标已存在?}
  gAgents -->|从未写过| copyGlobal[复制到解析后的 Codex 全局 AGENTS 路径]
  gAgents -->|已存在| bakGlobal[备份后覆盖当前模板]
  copyGlobal --> bundled[bundled Skills]
  bakGlobal --> bundled
  bundled --> bExist{bundled Skill 目录已存在?}
  bExist -->|从未安装| copyBundled[复制]
  bExist -->|已安装| owBundled[无备份整目录覆盖为当前模板]
  copyBundled --> gitignore[项目 gitignore]
  owBundled --> gitignore
  gitignore --> gi{项目 gitignore 行齐全?}
  gi -->|否| appendGi[只追加缺行]
  gi -->|是| skipGi[skipped-already-present]
  appendGi --> pAgents
  skipGi --> pAgents{本轮是否重写项目 AGENTS.md?}
  pAgents -->|否| done
  pAgents -->|是且不存在| copyProj[复制模板]
  pAgents -->|本批已退役此围栏| fenceOnly[跳过整文件模板覆盖；保留其余正文]
  pAgents -->|已存在，允许整文件安装| bakProj[备份后覆盖]
  copyProj --> done[只读复查 SBTD, 汇总覆盖项 / 跳过项 / 备份]
  bakProj --> done
  fenceOnly --> done
```

## 从未安装 vs 已安装后再 reset

| 对象 | 环境从未装过就直接 reset | 已装过再 reset |
|---|---|---|
| 行为本质 | 按 reset 的计划安装；不能用默认 init 的计划代替 | 按已确认的 reset 计划回写 |
| Agent CLI / npm | 缺失 Agent 按既有授权修复 | 已验证则不重装，不自动升级 |
| 受管宿主条目 | 不因 reset 预览而删除 | 已证明的退役还须已显示 digest、`--confirm-retirement`、`--yes` 和已有私有 `--retirement-backup-root`；`--no-mcp` 只跳过安装器通用 MCP 菜单，不转发给 Onboard |
| 历史项目目录 | 不构建、不删除 | 目录存在不证明宿主已接线 |
| 15 个 required external Skills | 从 stable 事务安装；官方 Ponytail plugin 启用时阻断 | **强制覆盖** 为当前 stable 快照 |
| 退役 Skill 目录 | 不安装 | 只读报告；移除另走已确认的 `cleanup-legacy` |
| bundled Skills | 复制 | **无备份覆盖** 为当前 Onboard 模板 |
| 全局 `AGENTS.md` | 复制 Codex 目标；omp 侧 `PI_CODING_AGENT_DIR` 非空时写 `<变量目录>/AGENTS.md`（相对值——含开头的 `~`——按进程当前目录解析，`~/x` 会在当前目录建名为 `~` 的目录；目录缺失时创建）；命名 profile（`OMP_PROFILE` 优先于 `PI_PROFILE`）生效时写 `profiles/<名>/agent/AGENTS.md` 并忽略该变量；否则在 `~/.omp` 已存在时另写 `~/.omp/agent/AGENTS.md`（`PI_CONFIG_DIR` 指定替换 `.omp` 的 home 下子目录名，绝对值也拼到 home 下） | **备份后覆盖**；未设变量且无命名 profile 时不创建缺失的 `~/.omp` |
| 项目 `AGENTS.md` | 仅 Q4 同意时复制 | 计划确认仅退役受管围栏时保留其余正文，不覆盖模板；其他获准的整文件安装才备份后覆盖 |
| `.gitignore` | 追加缺行 | 行齐全则 skip |
| task / identity / spec / lessons / handoff / 旧 `.trellis` | 不预建 | **不删除、不重建、不迁移**；异常或旧状态先报告 |
| React Bits | 不适用则不问 | **保留已检测 tier** |
| 全局工具卸载 | 不做 | 不做 |

若目标是「只改项目、不动全局」，应改用 `init-projects`，不要用 `reset`。
