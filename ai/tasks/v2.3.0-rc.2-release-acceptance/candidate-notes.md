## Release identity / 发布身份

- Annotated tag / 标注标签: `v2.3.0-rc.2` (unpublished prerelease candidate; no tag or Release yet / 未发布的预发布候选；尚无标签或 Release)。
- Commit / 提交: Code baseline / 代码基线 `219a3216c9fe30042b9161dd3d0d0ce60292bb69`. Replace the pending candidate SHA with the final 40-character `main` SHA after `PR-2.4` merges. / `PR-2.4` 合入后，用最终 `main` 的 40 位 SHA 替换候选提交占位。
- Exact-commit CI / 精确提交 CI: [Baseline `main` push run `49277950729`](https://github.com/KunoLu/640-skills/actions/runs/49277950729), checked at `2026-12-14T19:46:01+08:00`: `queued`, no final conclusion. [PR `#246` final run `49271604553`](https://github.com/KunoLu/640-skills/actions/runs/49271604553) passed 15/15 jobs on Linux, macOS, and Windows at `dec0955056b6ab22737006cebd6073c1bcc9c28f`, which has the same tree as the code baseline. After `PR-2.4` merges, verify and fill in CI for the final SHA; neither run proves it. / 基线 `main` 推送 CI 于 `2026-12-14T19:46:01+08:00` 实查为 `queued`，无最终结论。PR `#246` 的终版 CI 在 `dec0955056b6ab22737006cebd6073c1bcc9c28f` 上通过 Linux、macOS、Windows 的 15/15 个作业，与代码基线同树。`PR-2.4` 合入后核验并补录最终 SHA 的 CI；上述两轮均不证明该 SHA。
- Native scope verified / 原生范围核验: Stage-one native evidence is from `5e41dda359987d7b6f9b9958590408ae0605bcbf`. Later isolated probes cover the four fixes, not another round of signed-in host testing. See the acceptance record [in the release tree once tagged](https://github.com/KunoLu/640-skills/blob/v2.3.0-rc.2/ai/tasks/v2.3.0-rc.2-release-acceptance/task.md). / 阶段一宿主原生证据来自 `5e41dda359987d7b6f9b9958590408ae0605bcbf`。后续隔离探针覆盖四项修复，并未再跑已登录宿主验收。打标后可查看[发布树中的验收记录](https://github.com/KunoLu/640-skills/blob/v2.3.0-rc.2/ai/tasks/v2.3.0-rc.2-release-acceptance/task.md)。

## English

### Added

- [PR-2.1 #243](https://github.com/KunoLu/640-skills/pull/243): Support Antigravity App and `agy` CLI setup when the native configuration root already exists. Install Skills only under `~/.gemini/config/skills/` by default, report shadowing without writing to other Skill directories, and neither install `agy` through npm nor update MCP configuration.
- [PR-2.1 #243](https://github.com/KunoLu/640-skills/pull/243): Add D6-A previews for native global rules on Codex, OMP, Antigravity, Claude Code, and Kimi Code. Keep `--global-agents-path` exclusive. Non-interactive `--yes` does not approve other hosts' custom rules; cross-host overwrites require explicit approval. Keep backups private and support rollback by matching receipt. Do not create roots for absent hosts.
- [PR-2.2 #244](https://github.com/KunoLu/640-skills/pull/244) and [PR-2.3 #245](https://github.com/KunoLu/640-skills/pull/245): Bundle the manual-only Home Repo Skill. Support `nested`, `symlink`, and `pointer-only` workspaces, verified Git discovery, plan-bound writes, and private local paths and handoffs for team workspaces. Keep existing child repositories untouched by Home management. Explicitly managed Home Repos are exempt from the single-repository federation restriction, not from authorization. The automatic pool remains 9 bundled and 6 external Skills.

### Changed

- [PR-2.3 #245](https://github.com/KunoLu/640-skills/pull/245): Adopt Option 1A + reserved `omp-command`. Use native `/skill:home <args>` on OMP to preserve quoting. Do not ship or write a Markdown wrapper or register `omp-command`; keep its schema type reserved. Codex retains `$home`; Antigravity retains `/home`.

### Fixed

- [#246](https://github.com/KunoLu/640-skills/pull/246): Stop probing unselected Gemini paths when `--global-agents-path` is explicit; protected targets still fail closed.
- [#246](https://github.com/KunoLu/640-skills/pull/246): Hide nested Skill entries in deployed Onboard packages, keep standalone entries discoverable, and retire stale nested entries on approved upgrades. Isolated `codex-cli 0.177.4` discovered exactly one `home`; this does not prove model invocation.
- [#246](https://github.com/KunoLu/640-skills/pull/246): Restore compatibility with macOS system Python `3.9.6` for the root bootstrap and Bash dry-run, not the entire Onboard runtime.
- [#246](https://github.com/KunoLu/640-skills/pull/246): Accept `antigravity` as a read-only `launch` alias for `agy`; both return byte-identical JSON in the isolated check.

### Host verification and limits

- **Codex (`codex-cli 0.177.0`):** Native installation, rule and override loading, and sandbox checks ran. `workspace-write` blocks unauthorized writes, not reads outside the workspace. `--add-dir` adds writable roots. Stage-one discovery found duplicate entries before the fix; authenticated ordinary and explicit `$home` model turns were not verified. No extra isolated sign-in was performed.
- **OMP (`omp/19.4.11`):** Native discovery hid `home` from automatic selection; explicit expansion preserved quoting. Loopback diagnostics are not authenticated model tests. `--add-dir` supplies workspace context, not file access control. The current `omp --version` is `omp/19.6.1`; this is a version check, not another host smoke. No extra isolated sign-in was performed.
- **Antigravity (`agy 1.5.30`):** Offline and signed-in CLI checks covered ordinary prompts without Home activation, explicit `/home status`, global rule loading, and the built-in `/grill-me` taking precedence over the same-named Skill. App-only installation is covered by contract tests, not a separate App UI run. With `--sandbox`, terminal commands could read and write registered roots; both reads and writes to unregistered external paths failed with exit `1`. Built-in file tools were not subject to that terminal sandbox in either default mode or `--mode auto`. Do not treat it as a session-wide file boundary.
- **Claude Code and Kimi Code:** Both are `pending-real-host-smoke`. Both passed CI contract checks, but neither host was installed locally or smoke-tested. Runtime acceptance pins are unchanged.

## 简体中文

### 新增

- [PR-2.1 #243](https://github.com/KunoLu/640-skills/pull/243)：支持原生配置根已存在的 Antigravity App 与 `agy` CLI 安装。Skill 默认只落 `~/.gemini/config/skills/`，只读提示遮蔽，不写其他 Skill 目录，不经 npm 安装 `agy`，也不改 MCP 配置。
- [PR-2.1 #243](https://github.com/KunoLu/640-skills/pull/243)：为 Codex、OMP、Antigravity、Claude Code 和 Kimi Code 新增 D6-A 原生全局规则预览。`--global-agents-path` 独占目标。无交互的 `--yes` 不批准修改其他宿主的自定义规则；跨宿主覆写须显式授权。备份私有，可凭匹配回执回滚。不为缺失宿主创建配置根。
- [PR-2.2 #244](https://github.com/KunoLu/640-skills/pull/244) 与 [PR-2.3 #245](https://github.com/KunoLu/640-skills/pull/245)：内置纯手动 Home Repo 技能。支持 `nested`、`symlink` 和 `pointer-only` 工作区、经验证的 Git 寻址、绑定计划的写入批准，以及团队工作区私有本机路径和交接。Home 纳管不修改既有子仓。显式纳管的 Home Repo 豁免单仓联邦限制，但不豁免授权。自动路由池仍为 9 个内置加 6 个外部技能。

### 变更

- [PR-2.3 #245](https://github.com/KunoLu/640-skills/pull/245)：采用方案 1A + 预留 `omp-command`。OMP 使用原生 `/skill:home <args>` 保留引号。不分发或写入 Markdown wrapper，不注册 `omp-command`，仅在 schema 中保留该类型。Codex 继续用 `$home`，Antigravity 继续用 `/home`。

### 修复

- [#246](https://github.com/KunoLu/640-skills/pull/246)：显式指定 `--global-agents-path` 时不再探测未选中的 Gemini 路径；受保护目标仍拒绝。
- [#246](https://github.com/KunoLu/640-skills/pull/246)：隐藏已部署 Onboard 包内的嵌套技能入口，独立安装入口仍可发现，并在获批升级时移除旧嵌套入口。隔离 `codex-cli 0.177.4` 只发现一个 `home`；不证明模型调用。
- [#246](https://github.com/KunoLu/640-skills/pull/246)：恢复根引导与 Bash dry-run 对 macOS 系统 Python `3.9.6` 的兼容，不扩大到整个 Onboard 运行时。
- [#246](https://github.com/KunoLu/640-skills/pull/246)：只读 `launch` 接受 `antigravity` 作为 `agy` 的别名；隔离检查中两者返回逐字节相同的 JSON。

### 宿主验证与限制

- **Codex（`codex-cli 0.177.0`）：** 实测原生安装、规则和覆盖规则加载、沙箱。`workspace-write` 阻止未经授权的写入，不阻止工作区外读取。`--add-dir` 增加可写根。阶段一在修复前发现重复入口；未验证已认证模型普通会话或显式 `$home` 回合。未额外进行隔离登录。
- **OMP（`omp/19.4.11`）：** 原生发现不将 `home` 暴露给自动选择，显式展开保留引号。回环诊断不是已认证模型测试。`--add-dir` 提供工作区上下文，不是文件访问控制。本机当前 `omp --version` 为 `omp/19.6.1`，仅为版本核对，非新一轮宿主冒烟。未额外进行隔离登录。
- **Antigravity（`agy 1.5.30`）：** 离线及已登录 CLI 检查覆盖普通提示不触发 Home、显式 `/home status`、全局规则加载，以及内置 `/grill-me` 优先于同名技能。仅安装 App 的情况由契约测试覆盖，未独立实测 App 界面。使用 `--sandbox` 时，终端可读写登记根；未登记外部路径读、写均以退出码 `1` 失败。默认模式和 `--mode auto` 的内置文件工具均不受该终端沙箱约束。不要把它视为整场会话的文件边界。
- **Claude Code 与 Kimi Code：** 两者均为 `pending-real-host-smoke`。两者的 CI 契约通过，但本机均未安装，也未做真实宿主冒烟。运行时验收钉不变。

## Deployment boundary / 部署边界

This unpublished candidate does not install, sync, migrate, upgrade, or clean up existing hosts. Preview and separately approve changes to existing installations. `v2.2.0` remains the latest stable release and default installation target. Do not publish based on these candidate notes: verify the final CI, close the required real-host gates, and obtain separate release approval first.

本未发布候选不会安装、同步、迁移、升级或清理既有宿主。变更既有安装前须先预览并单独批准。`v2.2.0` 仍是最新稳定版和默认安装目标。不得仅凭候选说明发布：须先核验最终 CI、关闭必需的真实宿主门禁并另获发布批准。

Full comparison / 完整对比: https://github.com/KunoLu/640-skills/compare/v2.3.0-rc.1...v2.3.0-rc.2

Cumulative comparison from stable / 相对稳定版的累计对比: https://github.com/KunoLu/640-skills/compare/v2.2.0...v2.3.0-rc.2

Both comparisons with `v2.3.0-rc.2` resolve after the tag is published. / 含 `v2.3.0-rc.2` 的两条对比链接在标签发布后可解析。
