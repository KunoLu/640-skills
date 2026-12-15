## Release identity / 发布身份

- Annotated tag / 标注标签: `v2.3.0` (unpublished GA candidate; publish as Latest stable, not a prerelease / 未发布的 GA 候选；发布时标为 Latest 正式版，不标为 prerelease).
- Commit / 提交: `<FINAL_MAIN_40_CHAR_SHA>`.
- Exact-commit CI / 精确提交 CI: `<FINAL_MAIN_PUSH_CI_RUN_URL>`.
- Native scope verified / 原生范围核验: The [rc.3 release](https://github.com/KunoLu/640-skills/releases/tag/v2.3.0-rc.3) records the inherited host and CI evidence. At the rc.3 tag commit `8dc83349cc8ec8004e6b9c6bbaf422d569e9570f`, [main push CI #49513899088](https://github.com/KunoLu/640-skills/actions/runs/49513899088) passed 13/13 unaffected jobs. Hosted [`macos-shards (1)` #152435419097](https://github.com/KunoLu/640-skills/actions/runs/49513899088/job/152435419097) was cancelled after 15 minutes in the runner queue (`steps=0`), causing `macos-bash-installer` to fail. On the same SHA, isolated local macOS ran `compileall`, `/bin/bash -n install.sh`, both shards, and `--verify-reports`; all steps exited `0` (1,225 distinct tests, 0 failures). This does not verify the final GA commit. / [rc.3 发布记录](https://github.com/KunoLu/640-skills/releases/tag/v2.3.0-rc.3)保留了本版沿用的宿主和 CI 证据。rc.3 标签提交 `8dc83349cc8ec8004e6b9c6bbaf422d569e9570f` 的 [main 推送 CI #49513899088](https://github.com/KunoLu/640-skills/actions/runs/49513899088) 未受影响的 13/13 项作业全部通过。托管 [`macos-shards (1)` #152435419097](https://github.com/KunoLu/640-skills/actions/runs/49513899088/job/152435419097) 排队满 15 分钟被取消（`steps=0`），连带 `macos-bash-installer` 失败。同一 SHA 的本机隔离 macOS 补跑 `compileall`、`/bin/bash -n install.sh`、双分片与 `--verify-reports`，每步退出码均为 `0`（1,225 项不重叠用例，0 失败）。这不验证 GA 的最终提交。

## English

### Added

- Support Antigravity App and `agy` as first-class Onboard targets. With an existing native configuration root, install Skills in one location by default (`~/.gemini/config/skills/`). Report shadowing without writing other Skill directories, installing `agy` through npm, or changing its MCP settings.
- Place native global rules on Codex, OMP, Antigravity, Claude Code, and Kimi Code (D6-A). `--global-agents-path` selects only that rule file. Otherwise Onboard targets the selected host and previews other existing hosts. Non-interactive `--yes` does not authorize cross-host changes; use explicit `--sync-detected-hosts` or approve interactively. Onboard checks fingerprints and paths, keeps private backups, and supports rollback with the matching receipt.
- Bundle a manual-only Home Repo Skill for approved multi-repository workspaces. Invoke it with `/skill:home <args>` on OMP, `$home` on Codex, or `/home` on Antigravity. Installation alone does not activate it. Home management leaves existing child repositories unchanged.

### Changed

- Promote `v2.3.0-rc.3` to stable and point default installation guides at `v2.3.0`. Only release documentation changes relative to rc.3. The installer and runtime are unchanged, and runtime contract release markers stay at `v2.3.0-rc.3`.
- Reduce context load: shorten the global and project AGENTS templates without dropping safety gates, move detail from six long bundled Skill entries into references, and keep validation output bounded. Critical UI paths require inspection of rendered PNGs or captured frames; source and DOM checks do not substitute for that evidence.
- Sync the retained external Skills to the `2026-12-11` upstream baseline with pinned revisions and replayable overlays. The catalog contains 15 bundled and 15 external Skills. The automatic pool is 9 bundled plus 6 external Skills, 15 total.
- Raise the dual-host runtime acceptance pins to `codex@0.177.4` and `omp@19.6.1`. The [T3.0 evidence](https://github.com/KunoLu/640-skills/blob/v2.3.0-rc.3/ai/tasks/v2.3.0-rc.3-pin-upgrade/task.md) records isolated real read-only calls, then normalized version import, deduplication, replay, and capability classification. This evidence does not cover approval denial, MCP, failures, or interruptions.
- **Real-host scope:** OMP `19.6.1` passed the multi-repository golden path with real model turns. Codex `0.177.4` passed isolated runtime smoke and native macOS workspace access checks. Antigravity CLI `agy 1.5.30` passed signed-in CLI checks including explicit `/home` and terminal sandbox boundaries. No separate Antigravity App UI run was performed. Claude Code and Kimi Code passed CI contract tests and remain `pending-real-host-smoke`. See the [rc.2 host acceptance](https://github.com/KunoLu/640-skills/blob/v2.3.0-rc.2/ai/tasks/v2.3.0-rc.2-release-acceptance/task.md) and [rc.3 acceptance](https://github.com/KunoLu/640-skills/blob/v2.3.0-rc.3/ai/tasks/v2.3.0-rc.3-stress-and-downstream/task.md) for limits.
- Under D4-A, adaptation and release of [KunoLu/sbtd-plugins](https://github.com/KunoLu/sbtd-plugins) are separate and do not block `640-skills` GA. The [downstream checklist](https://github.com/KunoLu/640-skills/blob/v2.3.0-rc.3/ai/tasks/v2.3.0-rc.3-stress-and-downstream/downstream-migration-checklist.md) is a preflight, not downstream deployment evidence.

### Fixed

- Close downstream tracking of [impeccable#1408](https://github.com/pbakaus/impeccable/issues/1408). The synced baseline includes the [upstream fixes](https://github.com/pbakaus/impeccable/pull/1449) for live-poll guidance, stale comments, and Svelte reset scope. Upstream deliberately left the Windows `IMPECCABLE_DOWNLOAD_BASE` override unchanged; downloads remain checksum-verified.

### Removed

- **Upgrading from v2.2.0:** the default distribution drops `ui-ux-pro-max`, `ponytail`, `ponytail-review`, `ponytail-debt`, and the exact 14 `caveman`/`cavecrew` directories. It keeps `ponytail-audit` and `rtk`. Use the [managed retirement guide](https://github.com/KunoLu/640-skills/blob/v2.3.0-rc.3/sbtd-workflow-onboard/REFERENCE.md#retired-skills): preview `cleanup-legacy`, confirm the current plan, and keep the private backup and matching receipt for rollback. Custom, edited, unknown, or linked copies stay in place.

## 简体中文

### 新增

- 将 Antigravity App 与 `agy` 纳入 Onboard 一等平台。原生配置根已存在时，默认只在一处安装技能（`~/.gemini/config/skills/`）。只读提示遮蔽，不写其他技能目录，不经 npm 安装 `agy`，也不改其 MCP 配置。
- 为 Codex、OMP、Antigravity、Claude Code 和 Kimi Code 安全落位全局规则（D6-A）。`--global-agents-path` 独占规则文件；未指定时，Onboard 选择当前宿主的目标，并预览已存在的其他宿主。无交互 `--yes` 不授权跨宿主变更；须显式传 `--sync-detected-hosts` 或交互批准。Onboard 核验指纹与路径，保留私有备份，支持凭匹配回执回滚。
- 内置纯手动 Home Repo 技能，用于获批的多仓工作区。OMP 用 `/skill:home <args>`，Codex 用 `$home`，Antigravity 用 `/home`。安装不激活技能。Home 纳管不修改既有子仓。

### 变更

- 将 `v2.3.0-rc.3` 晋升为正式版，默认安装指引改用 `v2.3.0`。相对 rc.3 仅更新发布文档。安装器及运行时不变，运行时契约发行标记仍为 `v2.3.0-rc.3`。
- 缩减上下文：精简全局和项目 AGENTS 模板，保留安全门禁；将 6 个较长内置技能入口的细则下沉至引用文档，并限制验证输出。关键 UI 路径须查看渲染 PNG 或截取帧，源码和 DOM 检查不能代替阅图。
- 将保留的外部技能同步至 `2026-12-11` 上游基线，锁定修订并保留可重放 Overlay。目录包含 15 个内置和 15 个外部技能，自动路由池为 9 个内置加 6 个外部，合计 15 个。
- 将双宿主运行时验收钉升至 `codex@0.177.4` 和 `omp@19.6.1`。[T3.0 证据](https://github.com/KunoLu/640-skills/blob/v2.3.0-rc.3/ai/tasks/v2.3.0-rc.3-pin-upgrade/task.md)记录隔离真实只读调用，以及版本归一化导入、去重、重放和能力判定。不覆盖审批拒绝、MCP、失败或中断。
- **真机核验范围：**OMP `19.6.1` 通过真实模型回合跑通多仓黄金路径。Codex `0.177.4` 通过隔离运行时冒烟和 macOS 原生工作区访问核验。Antigravity CLI `agy 1.5.30` 通过已登录 CLI 核验，覆盖显式 `/home` 和终端沙箱边界。未单独实测 Antigravity App 界面。Claude Code、Kimi Code 通过 CI 契约测试，仍为 `pending-real-host-smoke`。边界见 [rc.2 宿主验收](https://github.com/KunoLu/640-skills/blob/v2.3.0-rc.2/ai/tasks/v2.3.0-rc.2-release-acceptance/task.md)和 [rc.3 验收](https://github.com/KunoLu/640-skills/blob/v2.3.0-rc.3/ai/tasks/v2.3.0-rc.3-stress-and-downstream/task.md)。
- 按 D4-A，[KunoLu/sbtd-plugins](https://github.com/KunoLu/sbtd-plugins) 的适配与发布独立进行，不阻断 `640-skills` GA。[下游清单](https://github.com/KunoLu/640-skills/blob/v2.3.0-rc.3/ai/tasks/v2.3.0-rc.3-stress-and-downstream/downstream-migration-checklist.md)只记录预验，不是下游部署证据。

### 修复

- 结项 [impeccable#1408](https://github.com/pbakaus/impeccable/issues/1408) 的下游跟踪。同步基线包含 live-poll 提示、过时注释及 Svelte 重置范围的[上游修复](https://github.com/pbakaus/impeccable/pull/1449)。上游有意保留 Windows 的 `IMPECCABLE_DOWNLOAD_BASE` 覆写行为，下载仍须通过校验和验证。

### 移除

- **从 v2.2.0 升级：**默认分发移除 `ui-ux-pro-max`、`ponytail`、`ponytail-review`、`ponytail-debt` 及精确匹配的 14 个 `caveman`/`cavecrew` 目录。保留 `ponytail-audit` 与 `rtk`。按[受管退役指引](https://github.com/KunoLu/640-skills/blob/v2.3.0-rc.3/sbtd-workflow-onboard/REFERENCE.md#retired-skills)预览 `cleanup-legacy`，确认当前计划，保留私有备份与匹配回执以供回滚。自装、已修改、归属不明或链接副本原样保留。

## Deployment boundary / 部署边界

Source publication does not install, sync, upgrade, migrate, or clean up existing hosts, and does not deploy downstream packages. Preview and separately approve any change to an existing installation. After PR-3.3 merges and release is separately authorized, verify the final 40-character `main` SHA and its successful exact-SHA `main` push CI. Fill the placeholders only in the final Release and annotated tag text; do not write them back to the repository drafts. Neither rc.3 nor PR branch results prove final `main`.

源码发布不会安装、同步、升级、迁移或清理既有宿主，也不部署下游包。变更任何既有安装前须预览并另行批准。PR-3.3 合入且发版另获授权后，核验最终 `main` 的 40 位 SHA 及同 SHA 的 `main` push CI 成功结果。仅在最终 Release 正文与标注标签注解填入对应值，不回写仓内草稿。rc.3 与 PR 分支结果均不代证最终 `main`。

Full comparison / 完整对比: https://github.com/KunoLu/640-skills/compare/v2.2.0...v2.3.0

GA promotion only / 仅正式晋升改动: https://github.com/KunoLu/640-skills/compare/v2.3.0-rc.3...v2.3.0

Both comparisons resolve after the GA tag is published. / 两条对比链接在 GA 标签发布后可用。
