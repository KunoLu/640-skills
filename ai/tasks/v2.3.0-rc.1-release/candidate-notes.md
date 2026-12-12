## Release identity / 发布身份

- Annotated tag / 标注标签: `v2.3.0-rc.1` (unpublished candidate / 未发布候选)
- Commit / 提交: Code baseline / 代码基线 `c87b4a8fb9fba1e9b8cf7fc1a25a1d9b51173813`. Fill in the final 40-character `main` SHA after `PR-1.4` merges. / `PR-1.4` 合入后填入最终 `main` 的 40 位 SHA。
- Exact-commit CI / 精确提交 CI: [Baseline `main` run `48947347643`](https://github.com/KunoLu/640-skills/actions/runs/48947347643), 15/15 jobs passed. Verify and record CI for the final SHA after `PR-1.4` merges; the baseline run does not cover that SHA. / 基线 `main` CI 15/15 作业通过。`PR-1.4` 合入后核验并补录最终 SHA 的 CI；基线 run 不覆盖该 SHA。
- Native scope verified / 原生范围核验: Baseline CI covers Linux, macOS and Windows. Local validation covers isolated `omp/19.4.11` discovery, not authenticated model conversations. See the [acceptance record](https://github.com/KunoLu/640-skills/blob/v2.3.0-rc.1/ai/tasks/v2.3.0-rc.1-release/task.md). / 基线 CI 覆盖 Linux、macOS 与 Windows。本地验证覆盖隔离 `omp/19.4.11` 发现，不含已认证模型对话。详见[验收记录](https://github.com/KunoLu/640-skills/blob/v2.3.0-rc.1/ai/tasks/v2.3.0-rc.1-release/task.md)。

## English

### Added

- Add an explicit, reversible retirement workflow. `check`, `plan`, `init`, `reset`, and selected upgrade roots report `retiredSkills` but do not remove them. Confirm a fresh `cleanup-legacy` plan to back up fingerprint-matched copies in a private vault before removal. Restore with the matching receipt. Same-named custom, edited, unknown, or linked copies are preserved. Ordinary Python bytecode does not disqualify a proven copy and is included in backup and restore. Empty or user-populated caches block the batch.
- Add bounded `project-validation` output: a one-line success summary or short failure excerpts with a private full UTF-8/LF log. Preserve the runner's exit status and keep native reports separate.

### Changed

- Pin 15 retained external Skills to upstream commits as of `2026-12-11`. Record reference tags and verify pristine and distributed trees through replayable overlays. Keep licenses and notices, including Impeccable's Apache-2.0 modification notices and the applicable MIT attribution for its mobile references.
- Keep all 14 bundled Skills. Make five bundled and nine external Skills manual-only; nine bundled and six external Skills remain eligible for automatic routing or model invocation. `init` still skips valid existing Skill shells and does not realign their invocation policy.
- Keep `grilling`, `domain-modeling`, and `codebase-design` callable by the model. `/grill-with-docs` delegates to the first two, records agreed terms in `GLOSSARY.md`, then requires a separate `book-ddd-distilled-modeling` review. `tdd` retains `codebase-design` as a dependency. The standalone `/handoff` uses a four-part summary of at most 35 lines and remains separate from SBTD task handoffs.
- Prefer the existing design system with Impeccable. Use `shadcn` only when `components.json` exists or the request names `shadcn` or `--preset`; retain upstream `user-invocable: false`. Impeccable, Web UI test generation, and Maestro mobile E2E require inspecting a real PNG, screenshot, or captured frame for visual acceptance; record the artifact path or the reason capture was blocked. Source and DOM checks alone do not qualify.
- Shorten the Chinese AGENTS templates without changing their headings or safety gates. Move detailed guidance out of six Skill entry files into their references. Playwright report templates separate current HTML output from named snapshots so reruns do not overwrite retained reports.

### Fixed

- Fix Onboard and upgrade probes for OMP `19.4.11+`. Missing switches inherit; non-empty `disabledExtensions` add to prior disables; explicit `disabledExtensions: []` resets them; `enabledExtensions` can re-enable selected extensions. Reject malformed native switch lists and refuse dynamic or unsupported sources in static discovery instead of guessing provider state. This does not change the runtime acceptance pins.

### Removed

- Stop installing `ponytail`, `ponytail-review`, `ponytail-debt`, `ui-ux-pro-max`, and the reviewed 14-directory Caveman family. Remove Caveman routing and version monitoring. Keep manual-only `ponytail-audit` and opt-in `i-have-adhd`. RTK remains available independently. Existing retired copies are not removed automatically.

## 简体中文

### 新增

- 新增显式、可回滚的受管退役流程。`check`、`plan`、`init`、`reset` 和所选升级根只报告 `retiredSkills`，不删除。确认新鲜的 `cleanup-legacy` 计划后，先把指纹匹配的副本备份至私有 vault，再移除。使用匹配回执可恢复。同名自装、已改动、未知归属或含链接的副本保留。普通 Python 字节码不影响已证实副本的归属，备份和恢复均包含其字节。缓存目录为空或含用户文件时阻断整批。
- 新增 `project-validation` 有界输出：通过只显示一行；失败显示短摘录，并保留私有完整 UTF-8/LF 日志。保留子进程退出状态，原生报告独立归档。

### 变更

- 将 15 个保留的外部技能锁定至 `2026-12-11` 上游提交。记录参考标签，并通过可重放 Overlay 校验原样树和分发树。保留许可证及通知，包括 Impeccable 的 Apache-2.0 修改声明及移动端参考文档适用的 MIT 署名。
- 保留全部 14 个内置技能。5 个内置与 9 个外部技能改为纯手动；9 个内置与 6 个外部技能仍可自动路由或由模型调用。`init` 仍跳过已有合法技能壳，不会重新对齐其调用策略。
- 保留 `grilling`、`domain-modeling` 和 `codebase-design` 的模型调用能力。`/grill-with-docs` 委派前两者，将已达成一致的术语写入 `GLOSSARY.md`，再由 `book-ddd-distilled-modeling` 独立复核。`tdd` 保留对 `codebase-design` 的依赖。独立 `/handoff` 使用最多 35 行的四段摘要，与 SBTD 任务交接分开。
- 使用 Impeccable 时优先遵守现有设计系统。仅当存在 `components.json` 或请求提及 `shadcn` 或 `--preset` 时使用 `shadcn`，保留上游 `user-invocable: false`。Impeccable、Web UI 测试生成与 Maestro 移动端 E2E 的视觉验收须查看真实 PNG、截图或截取帧，并记录产物路径或截图受阻原因。源码和 DOM 检查不能单独通过。
- 精简两份中文 AGENTS 模板，不改标题或安全门禁。将六个技能入口的详细指引下沉到各自引用文档。Playwright 报告模板分离当前 HTML 输出与具名快照，复跑不覆盖保留报告。

### 修复

- 修复 OMP `19.4.11+` 的 Onboard 与 upgrade 探针。开关键缺失时继承；非空 `disabledExtensions` 叠加此前的禁用项；显式 `disabledExtensions: []` 重置禁用项；`enabledExtensions` 可局部重开扩展。拒绝格式错误的原生开关列表；静态发现拒绝动态或不支持的配置源，不猜测提供方状态。本次不改运行时验收钉。

### 移除

- 不再安装 `ponytail`、`ponytail-review`、`ponytail-debt`、`ui-ux-pro-max` 和已审阅的 14 目录 Caveman 家族。移除 Caveman 路由及版本监控。保留纯手动的 `ponytail-audit` 和显式启用的 `i-have-adhd`。RTK 仍独立可用。不会自动移除既有退役副本。

## Deployment boundary / 部署边界

This prerelease does not automatically install, sync, migrate, upgrade, or clean up any existing host. Preview and separately authorize changes to an existing installation. `v2.2.0` remains the latest stable release and the default installation target.

本预发布不会自动安装、同步、迁移、升级或清理任何既有宿主。改变既有安装前须先预览并单独授权。`v2.2.0` 仍是最新稳定版和默认安装目标。

Full comparison / 完整对比: https://github.com/KunoLu/640-skills/compare/v2.2.0...v2.3.0-rc.1
