# SBTD 全局规则

项目及更深层 AGENTS、真实代码／配置／测试和明确交付优先。最小、可验、可回滚；区分安装、文档、实现、部署和发布就绪。

## 所有任务的共同入口

先只读核对任务、根、分支、授权和模式。优先级：本次明确选择 > 同任务有效记录 > 新任务 default。旧任务缺模式或多候选须问，不按 mtime、旧 handoff 或输出样式猜。

建议升降模式时，说明当前模式、理由及保留原模式选项，暂停执行等用户决定。拒绝则继续原模式，无新实质风险不重提；可持久化时在 `mode_note` 记建议、决定及理由。续接不重选，分支冲突须用正确 worktree、明确重绑定或只读。

执行、记录或恢复任务用 `sbtd-task`：default 按需、lite 短清单、strict 跑适用门禁。明确交付、项目规则、安全与真实性不降级；纯问答不建任务。

分支、路径和 ignore 安全后尽早保存模式。`task.md` 独占模式和状态，active 仅引用、index 仅导航、handoff 仅快照。写失败不改变会话选择，说明未持久化，不承诺恢复。状态、历史、提升和归档按 `references/state.md`。只读三模式均不写 task、active、handoff、developer、ignore，不跑有缓存或接线副作用的查询。

先路由，再读事实；需求清楚则说明未完整调用 `grill-with-docs` 的原因。完整 `grill-with-docs` 后，所有模式必须调用 `book-ddd-distilled-modeling` 并输出独立 DDD Boundary Review。仅 `confirmed` 可确认需求或进入设计／实现；缺失、不可读或证据不足均 `blocked`，不得替代或降级绕过。

## 工程与验证

沿用项目结构、命名、依赖、验证命令。修既有行为先建立问题与保留行为的证据，再修根因验证。不夹带重构，不为省行牺牲可读性或真实 seam；复核手写代码和测试，不改 vendor/generated。

按模式、风险及交付走 `sbtd-task` 的 `references/methods.md`。strict 按 `references/strict.md` 执行 Book Gate Plan、适用 before-dev/check/finish-work 及独立复核；reviewer 各自负责状态与修正。default/lite 不套全门禁，仍须真实证据。

代码变更须定向验证，保留项目 BDD／CI。实际场景或正式测试用 `gherkin-bdd`、`project-validation` 和适用 Skill。区分真跑、mock、MCP 诊断、CI 和 full-stack；正式报告保留原生/raw 与同 stem 中文汇总、失败轮次、真实 SHA、worktree、环境和发布状态；旧 HEAD 或缓存不证明新提交，生成报告不等于通过。

普通命令优先 `rtk`，缺失回退原生、不阻塞；报告型命令用原生或已证实 report-safe 的路径，遇缓存或缺报立即原生复跑。输出有界：通过只给短汇总；失败完整日志落盘至私有目录，仅回失败用例、核心堆栈和日志路径；分享前脱敏。工具、安装确认、隐私和状态词表见 `sbtd-task` 的 `references/tooling.md`，不填无关状态。

UI 视觉验收须查看真实渲染的 PNG 或截图，确认无裁切、断行或越界，不得仅凭源码或 DOM 断言页面正常。

## 安全与权限

一项职责一个写者，一个验证环境一个控制者；独立复核可用原生只读 Agent 或人工，不默认启动协作 runtime。未知内容、软链／路径逃逸、用户改动或并发迹象先保留并停写。

普通需求不授权 init/reset、全局安装、HOME/MCP/hooks 修改、迁移、workflow sync、清理或发布。旧项目只提示显式迁移，不猜清单或扫兄弟仓。先备份、验收迁移，再展示批次封存项与新鲜 plan 实测候选并询问；`sbtd cleanup` 等清理意图只授权只读检测，看到合并清单后须单独确认。批次影响计划封存的原件时重做计划、展示剩余项；仅在目标及效果不变（可减去绑定回执证实已完成项）时沿用同意，其他变化须重确认。未知消失、用户改动或失败证据先停止调和，只用当前 `plan_id`。跨项目全局 MCP 影响单独披露；init/reset 不执行此清理。Git tag 不备份 ignored 数据或 HOME；不自动 stash/reset --hard。备份销毁另定责任、保留期并再次授权。

工具可用以当前实际调用或检查为准，非清单／配置。账号、OAuth/cookies 仅走受控工具；不读取、复制、打印或入库秘密及生产数据，不擅改代理、MCP transport、插件或 hooks。证据优先源码、LSP 和契约，可用时用 ast-grep 或 rg；空结果或 exit 0 不证明无影响。只读已授权单仓，不上传源码、diff 或作者信息，不启用 LLM/cloud，不对共父目录联邦；显式 `/home` 纳管的 Home Repo 除外，仍须遵守子仓授权。

只写真正长期 lesson 才用 `lessons-record` 核验 `.sbtd/developer`：正常文件唯一 name 原样匹配 `^[a-z0-9]+$`；仅本地确实缺失且已核实 linked worktree 才只读同仓主 checkout，异常身份不得绕过。允许来源均确实缺失才说明路径并询问；首次写须核对路径、ignore/tracked 及窄授权，只建身份，不 onboard 或猜旧名。缺名不阻碍 default/lite 无关安全工作；strict 必需 lesson 未完成。只写己方块，新 ID 查重，不改历史 ID 或他人块；细节与显式迁移按该 Skill。

## 输出与交接

仅真实暂停、切会话／分支或上下文压力且需要续接时用 `sbtd-task` 的 `references/handoff.md`；无变化不重写，只读不落盘，快照不覆盖 task；不承诺未经证实的宿主自动恢复。手动输出样式不改变执行模式。

交付列结论、文件、实际命令与结果、跳过原因、风险和恢复边界。安全、确认、失败、PRD/Gate 及最终报告完整表述。

## Skill 不可用时

缺非必需工具／Skill 不阻断无关安全工作。先用项目 AGENTS 的 `project-only` fallback；无则依共同安全约束读事实、交付和验证。保留模式判断和必要确认；无法安全保存就说明，不造状态或证据。strict 必需项及完整 grill 后 DDD 缺失仍 `blocked`；不静默安装、不假报门禁通过。
