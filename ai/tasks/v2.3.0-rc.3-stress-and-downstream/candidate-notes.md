## Release identity / 发布身份

- Annotated tag / 标注标签: `v2.3.0-rc.3` (unpublished candidate; mark as a prerelease if published after approval / 未发布候选；获批发布时标为 prerelease)。`v2.2.0` remains the stable release / `v2.2.0` 仍是稳定版。
- Commit / 提交: Code baseline / 代码基线 `a3c8a06f3493e571c834bf8edc016eb8fe44a8a9`. Candidate commit: pending final 40-character `main` SHA after PR-3.2 merges. / 候选提交：待 PR-3.2 合入后补录最终 `main` 的 40 位 SHA。
- Exact-commit CI / 精确提交 CI: [Baseline `main` push run #49467580321](https://github.com/KunoLu/640-skills/actions/runs/49467580321), `completed/success`, 15/15 on Linux, macOS, and Windows at the code baseline. Verify and record the exact final `main` run after PR-3.2 merges; the baseline run does not prove it. / 此轮基线 `main` 推送 CI 在上述代码基线为 `completed/success`，Linux、macOS、Windows 共 15/15。PR-3.2 合入后核验并补录最终 `main` 的精确 CI；本轮基线 CI 不代证。
- Native scope verified / 原生范围核验: T3.2 covers the Home Repo golden path, host-specific access checks, and worktree and lock stress on the code baseline. See the [acceptance record once tagged](https://github.com/KunoLu/640-skills/blob/v2.3.0-rc.3/ai/tasks/v2.3.0-rc.3-stress-and-downstream/task.md) for exact scope and evidence. / T3.2 在代码基线覆盖 Home Repo 黄金路径、各宿主访问边界、多 worktree 与锁压测。打标后可查看[验收记录](https://github.com/KunoLu/640-skills/blob/v2.3.0-rc.3/ai/tasks/v2.3.0-rc.3-stress-and-downstream/task.md)中的精确范围与证据。

## English

### Added

- PR-3.2 T3.1: Record an executable [downstream migration checklist](https://github.com/KunoLu/640-skills/blob/v2.3.0-rc.3/ai/tasks/v2.3.0-rc.3-stress-and-downstream/downstream-migration-checklist.md) (link resolves after tagging). The read-only audit identified four `omp-sbtd` projection or schema blockers and compared all 19 `dsh-sbtd` manuals (10 changed, 9 unchanged). Under D4-A, a separate `sbtd-plugins` PR owns migration and certification; neither blocks `640-skills` GA.
- PR-3.2 T3.2: Record four-surface integration evidence for OMP, Codex, AGY, and Orca. The real OMP golden path covered registering two repositories, a separate domain review, private handoff, and bounded cross-repository context. Real desktop (`1280×900`) and mobile (`390×844`) PNGs from the static billing sample passed visual inspection. The mobile capture exposed cropping in the first attempt; capture at a true 390-pixel viewport passed. Multi-worktree tests checked lock contention and no Git changes in either direction. This does not validate a live billing API.

### Changed

- [PR-3.1 #248](https://github.com/KunoLu/640-skills/pull/248): Require `codex@0.177.4` and `omp@19.6.1` in the runtime acceptance gate. Both passed separate isolated read-only smoke and version replay. Approval denial, MCP, failures, and interruptions are outside that evidence; older smoke records remain in history.
- [PR-3.1 #248](https://github.com/KunoLu/640-skills/pull/248): Accept `--host-version` in the OMP import CLI. Verify the requested version against the session before opening the event store. Imports without the flag retain their previous behavior.
- [PR-3.1 #248](https://github.com/KunoLu/640-skills/pull/248): Align the four top-level runtime contracts with `v2.3.0-rc.3` and rebuild the Dashboard for panel manifest `1.1.1`. Event and API schemas and the export operation release marker are unchanged.

### Five-host verification and Orca workspace coverage

- **OMP `19.6.1`:** Real model turns completed the golden path. Logs recorded 128 `openai-codex/gpt-6.2-sol` calls (17 for T3.1 and 111 for T3.2), with no advisor, review, subagent, or automatic title calls. The run reused host authentication without copying credentials or changing host config. Real PNGs were inspected at both viewports, and `run_validation.py` bounded terminal output. `--add-dir` supplies workspace context, not an OS sandbox.
- **Codex `0.177.4`:** Native macOS Seatbelt `workspace-write` let registered repositories, linked worktrees, and symlink entry paths read and write after configuring `sandbox_workspace_write.writable_roots`. Outside reads exited `0`; outside writes failed with `Operation not permitted`, exit `1`. Standalone `codex sandbox` did not apply top-level `--add-dir`. T3.2 did not sign in or invoke a model.
- **Antigravity CLI `agy 1.5.30`:** Three signed-in `agy --sandbox` sessions made six `Gemini 4 Carbon (Low)` `streamGenerateContent` calls and no other model calls. Unregistered external terminal reads and writes failed with `Operation not permitted`, exit `1`. In both default mode and `--mode auto`, built-in `read_file` and `write_file` remained outside that terminal sandbox. `launch agy` and `launch antigravity` matched byte for byte, and no `GEMINI.md` was generated. No separate App UI run.
- **Claude Code and Kimi Code:** Each passed CI contracts and remains `pending-real-host-smoke`. Neither was installed or smoke-tested locally.
- **Orca `1.4.309` (workspace tooling):** 23/23 checks passed. Coverage included linked-worktree `--git-common-dir` normalization, external `.git` warnings for OMP, Codex, and AGY, a non-Git folder workspace, and no Git changes in either direction. Tests exercised 16 concurrent handoff writers, an explicit lock, six concurrent `add` processes, and four Homes sharing `registry.json`. Orca CLI inspection was read-only; the real Orca database was not modified.

## 简体中文

### 新增

- PR-3.2 T3.1：记录可执行的[下游迁移清单](https://github.com/KunoLu/640-skills/blob/v2.3.0-rc.3/ai/tasks/v2.3.0-rc.3-stress-and-downstream/downstream-migration-checklist.md)（打标后链接可用）。只读预验定位 `omp-sbtd` 四项投影或 Schema 阻断，并对比全部 19 份 `dsh-sbtd` 手册（10 变、9 不变）。按 D4-A，迁移与认证由独立 `sbtd-plugins` PR 承担，均不阻断 `640-skills` GA。
- PR-3.2 T3.2：记录 OMP、Codex、AGY、Orca 四端联测证据。OMP 真实黄金路径覆盖两仓登记、独立领域复核、私有交接和有界跨仓上下文。静态计费样例的桌面（`1280×900`）与移动（`390×844`）真实 PNG 通过目视验货。移动首轮抓图检出裁切，改用真实 390 像素视口后通过。多 worktree 验证覆盖锁竞争与双向 Git 零改动。不代证实时计费 API。

### 变更

- [PR-3.1 #248](https://github.com/KunoLu/640-skills/pull/248)：运行时验收门禁要求 `codex@0.177.4` 和 `omp@19.6.1` 双端通过。双端已分别通过隔离只读冒烟与版本重放，不覆盖审批拒绝、MCP、失败或中断；旧冒烟证据保留在历史中。
- [PR-3.1 #248](https://github.com/KunoLu/640-skills/pull/248)：OMP 导入 CLI 接受 `--host-version`。打开事件库前核对参数与会话版本。不传该参数时保留既有导入行为。
- [PR-3.1 #248](https://github.com/KunoLu/640-skills/pull/248)：四份运行时顶层契约对齐 `v2.3.0-rc.3`，Dashboard 随面板清单 `1.1.1` 重建。事件和 API schema 及导出操作的发行标记不变。

### 五宿主验证与 Orca 工作区覆盖

- **OMP `19.6.1`：** 真实模型跑通黄金路径。日志记录 `openai-codex/gpt-6.2-sol` 128 次（T3.1 17 次，T3.2 111 次），无 advisor、review、subagent 或自动标题调用。复用宿主认证态，不复制凭据，不改宿主配置。双视口打开真实 PNG 验货，`run_validation.py` 限制终端输出。`--add-dir` 提供工作区上下文，不是 OS 沙箱。
- **Codex `0.177.4`：** 原生 macOS Seatbelt `workspace-write` 经 `sandbox_workspace_write.writable_roots` 放行登记仓、linked worktree 和软链入口读写。外读 exit `0`；外写报 `Operation not permitted`，exit `1`。独立 `codex sandbox` 不应用顶层 `--add-dir`。T3.2 未登录或调用模型。
- **Antigravity CLI `agy 1.5.30`：** 3 个已登录 `agy --sandbox` 会话有 6 次 `Gemini 4 Carbon (Low)` `streamGenerateContent` 调用，无其他模型调用。终端读写未登记外部路径均报 `Operation not permitted`，exit `1`。默认模式与 `--mode auto` 的内置 `read_file`、`write_file` 均不受终端沙箱约束。`launch agy` 与 `launch antigravity` 逐字节一致，未生成 `GEMINI.md`。未单独实测 App 界面。
- **Claude Code 与 Kimi Code：** 两端分别通过 CI 契约并保持 `pending-real-host-smoke`。本机均未安装或执行宿主冒烟。
- **Orca `1.4.309`（工作区工具）：** 23/23 通过。覆盖 linked worktree 的 `--git-common-dir` 归一化、OMP、Codex、AGY 的外部 `.git` 告警、非 Git folder workspace 和双向 Git 零改动。验证 16 个并发交接写入者、显式锁、6 个并发 `add` 进程和 4 个 Home 共享 `registry.json`。Orca CLI 只读检查，未修改真实 Orca 数据库。

## Deployment boundary / 部署边界

This unpublished candidate does not install, sync, upgrade, migrate, or clean up existing hosts or publish downstream packages. Preview and separately approve any change to an existing installation. `v2.2.0` remains the default installation target. PR-3.2 must first receive Reviewy `CLEAN` and green CI for the exact PR HEAD. Then complete the Option B closeout in `task.md` alone. Before merging, have Reviewy verify the limited diff and require green CI for the closeout commit. After merging, verify the final 40-character `main` SHA and its green `main` push CI. Use that SHA to generate the final GitHub Release notes and annotated tag message without editing the verified drafts. Any further repository change requires a new target SHA and CI for that exact SHA. Tagging and release require separate explicit user approval.

本未发布候选不会安装、同步、升级、迁移或清理既有宿主，也不发布下游包。变更既有安装前须预览并另获批准。`v2.2.0` 仍是默认安装目标。PR-3.2 须先获得 Reviewy `CLEAN`，且精确 PR HEAD 的 CI 全绿。再按 B 方案仅收尾 `task.md`，由 Reviewy 复核限定 diff，且收尾提交 CI 全绿后才可合入。合入后核验最终 40 位 `main` SHA 与对应的 `main` push CI 全绿。据此生成最终 GitHub Release 正文与标注标签注解，不回写已核验的草稿。另有仓内改动须重新绑定目标 SHA 和精确 CI。打标和发布须另获用户明确批准。

Full comparison / 完整对比: https://github.com/KunoLu/640-skills/compare/v2.3.0-rc.2...v2.3.0-rc.3

Cumulative comparison from stable / 相对稳定版的累计对比: https://github.com/KunoLu/640-skills/compare/v2.2.0...v2.3.0-rc.3

Both comparisons resolve after `v2.3.0-rc.3` is tagged. / 两条对比链接在 `v2.3.0-rc.3` 打标后可用。
