---
schema_version: 1
id: v2.3.0-rc2-t26-defects
workflow_mode: strict
mode_source: user
mode_note: 用户明确选择 strict；基线 5e41dda359987d7b6f9b9958590408ae0605bcbf
status: "done"
branch: fix/v2.3.0-rc2-t26-defects
created_at: '2026-12-14T13:48:56.595204+08:00'
updated_at: "2026-12-14T19:03:20.502127+08:00"
completed_at: "2026-12-14T19:03:20.502127+08:00"
"sync_scope": ["ai/tasks/v2.3.0-rc2-t26-defects"]
"blocked_reason": null
---
# PR-2.4 前置修复：T2.6 的四项缺陷

用户已拍板四项验收与 #2 方案 A；未完整调用 grill-with-docs，无需重复澄清，不触发 post-grill DDD。按分支交付，验证完成只进 checking，不创建 PR、不合并、不发布。

## 范围与验收

1. 显式 `--global-agents-path` 不探测未选宿主；禁写的 Gemini 路径及链接继续拒绝。用单测和 macOS Seatbelt 验证。
2. 仅 Onboard 已部署包编码嵌套入口；各独立 Skill 恢复入口。保持 stable 镜像、源树入口路径和历史封存值。覆盖隔离安装、自举、旧副本无孤儿、Codex 原生唯一发现；迁移和回滚不得丢失原数据。
3. 原生 Python 3.9.6 通过根引导检查与 Bash dry-run。
4. `home launch antigravity --json` 与 `agy` 逐字节一致。AC-07 记录 Codex／OMP 已证实的边界，以及 `agy 1.5.30` 的既有在线实测：终端沙箱允许读写 Home 和 `--add-dir` 登记目录，拒绝未登记外部路径读写（`Operation not permitted`，退出码 `1`）；默认与 `--mode auto` 的内置文件工具均不受该终端沙箱约束。

正式验证限私有隔离目录，白名单环境、隔离 HOME/TMPDIR，不使用真实宿主配置。原生报告与同 stem 中文汇总不入 Git。

## Book Gate Plan

| 门禁 | 客观触发与通过条件 | 阶段 | 状态 |
|---|---|---|---|
| Legacy Change Safety | 已复现未选路径 `lstat`、裸包嵌套入口、3.9 `TypeError` 和别名拒绝；保留路径护栏、原生入口和已封存历史 | 改前 | passed (`characterized`) |
| DDIA Data Design | 同一来源区分物理前态、逻辑校验和目标形态；稳定清单原样，旧副本整树替换，原件留给回滚 | 改前 | passed (`confirmed`) |
| Refactoring Review | 仅在既有树扫描、候选发布和校验边界投影入口名；保留失败和回滚机制；不做无关重构 | 改前 | passed (`proceed`) |
| Release Readiness | 安装、升级与回滚；适用验证和独立复核后确认推送边界 | 验证后 | `passed (ready; push for review only)` |

## Release Readiness Review

- **Status: ready（仅推送分支提审）。** 放行 `fix/v2.3.0-rc2-t26-defects` 的提交和推送，以提交前任务契约通过为条件。保留 `checking`，不授权开 PR、合并、打 tag、部署或发布。
- **生产路径与影响面：** 显式 `--global-agents-path` 只检查选定规则，不探测未选 Gemini；受保护路径及链接仍拒绝。只有已部署 Onboard 包隐藏嵌套 Skill 入口；独立安装保持 `SKILL.md`，源树、stable 镜像和历史物理封存不变。原生 Python 3.9.6 支持根引导和 Bash dry-run，不扩大 Onboard 运行时兼容承诺。Home 的 `antigravity` 与 `agy` 使用相同的只读 `launch` 路径。
- **失败模式、安装与回滚：** 第三方原样复制的引导包在运行 `init` 前仍可能暴露嵌套入口。已批准的升级整树替换旧副本，核对封存与实际形态；篡改的投影和历史执行仍拒绝。按回执从私有 vault 恢复安装前原件；规则有独立回执，不把 `reset` 当作备份或回滚，不自动清理未知现场。通过 CLI 退出码、计划、拒绝原因及回执排查；不引入常驻进程、重试队列、服务容量或告警要求。
- **宿主边界：** 独立只读复核 `T26ReadOnlyReview` 无阻塞项。规则隔离不承诺检查未选宿主的同 inode 挂载别名；无显式平台时，仅能识别的可信安装父目录优先。`skills/list` 只证明隔离 Codex 可发现且 `home` 唯一，不证明已有会话重载或模型调用。AC-07 的 Codex 写入和 OMP 工作区上下文边界保留；`agy 1.5.30` 的既有在线实测只证明终端沙箱限制未登记路径的读写，默认和 `--mode auto` 的内置文件工具均不受其约束。本轮未重跑 AGY 在线会话。
- **验证：** 本机 macOS 原生四片 `attempt.rT5p0Ktu` 全部退出 0，`--verify-reports` 退出 0；1225 项去重、1179 通过、46 跳过、0 失败。保留 `attempt.dttyxU5H` 的一例超时及单跑 8.720 秒通过证据，另保留 `attempt.fl43SD3Y` 外部中断记录。两个回归修复的受影响模块为 60 通过、2 跳过、0 失败。四项定点实测均退出 0：Seatbelt 禁读 `.gemini` 对照下显式计划成功；隔离 `$CODEX_HOME` 零嵌套 `SKILL.md`、Codex `home` 唯一且自举重跑成功；系统 Python 3.9.6 引导和 Bash dry-run；两个 launch 别名 JSON 逐字节一致。`static-final` 的空白检查退出 0、Ruff 新增诊断 0；`typing-final` 退出 0、类型新增诊断 0。
- **证据与剩余边界：** 本地私有根 `$HOME/TEMP/v2.3.0-rc2-t26-fix/run.J1EZdx35/` 下保留 `ci-macos-final`、`seatbelt-final`、`skills-final`、`python39-final`、`alias-final`、`static-final`、`typing-final`、`regression-modules-final`、`review-final` 各自的 `.txt` 与同 stem 中文 `.md`。证据对应 `5e41dda359987d7b6f9b9958590408ae0605bcbf` 上的提交前工作树，不是远端 CI 证明。不跑 GitHub Actions 托管矩阵或浏览器／移动端门禁，不改真实宿主配置，不发布证据。

## 状态事件

| at | from | to | reason | evidence |
|---|---|---|---|---|
| 2026-12-14T13:49:15.298696+08:00 | planned | in-progress | OMP：开始 刻画既有行为与评审部署契约 | {"changed_files": [], "evidence_files": [], "sync_files": {}, "validation": ""} |
| 2026-12-14T14:36:04.314049+08:00 | in-progress | in-progress | OMP：完成 刻画既有行为与评审部署契约 | {"changed_files": [], "evidence_files": [], "sync_files": {}, "validation": "上一轮四项刻画保留。当前单测复现两个子用例：夹具未透传 layout；修正后 edit/add 保留测试通过。"} |
| 2026-12-14T14:36:22.335031+08:00 | in-progress | in-progress | OMP：开始 原生验收与独立复核 | {"changed_files": [], "evidence_files": [], "sync_files": {}, "validation": ""} |
| 2026-12-14T16:08:43.610040+08:00 | in-progress | in-progress | OMP：完成 原生验收与独立复核 | {"changed_files": ["ai/tasks/v2.3.0-rc2-t26-defects/task.md", "ai/tasks/index.md"], "evidence_files": [], "sync_files": {"ai/tasks/index.md": {"mtime_ns": 1797227336651658549, "sha256": "fbf06261774d3be84dd4cbed583cd10bea608541a93ea854201adef104b93647", "size": 8383}}, "validation": "attempt.rT5p0Ktu 四片与报告校验均退出 0；1225 项去重，1179 通过、46 跳过。四项定点、模块回归、静态与类型增量检查通过；T26ReadOnlyReview 无阻塞项。"} |
| 2026-12-14T16:09:17.642375+08:00 | in-progress | checking | OMP：通过 Release Readiness，仅推送提审，不结项 | ci-macos-final.{txt,md}、review-final.{txt,md} 与正文配对证据；提交前运行任务契约 |
| 2026-12-14T16:51:50.073682+08:00 | checking | checking | OMP：开始 修复 PR #246 的 Linux/Windows CI 夹具回归 | {"changed_files": [], "evidence_files": [], "sync_files": {"ai/tasks/index.md": {"mtime_ns": 1797227336651658549, "sha256": "fbf06261774d3be84dd4cbed583cd10bea608541a93ea854201adef104b93647", "size": 8383}}, "validation": "CI run #49242324360；两项在隔离大小写敏感 APFS 上红灯复现。"} |
| 2026-12-14T17:40:28.097355+08:00 | checking | checking | OMP：完成 修复 PR #246 的 Linux/Windows CI 夹具回归 | {"changed_files": ["tests/test_sbtd_codex_deployment_plan.py", "tests/test_sbtd_omp_reconciliation.py", "tests/test_sbtd_upgrade_inventory.py"], "evidence_files": [], "sync_files": {"ai/tasks/index.md": {"mtime_ns": 1797227336651658549, "sha256": "fbf06261774d3be84dd4cbed583cd10bea608541a93ea854201adef104b93647", "size": 8383}, "tests/test_sbtd_codex_deployment_plan.py": {"mtime_ns": 1797238549623609352, "sha256": "b8cc5eecc0d09c1511646e6cc0ae6b1d6b177048c0b7797d7e20e028d7aa037d", "size": 9042}, "tests/test_sbtd_omp_reconciliation.py": {"mtime_ns": 1797238334143070939, "sha256": "a726524708899fbf44858a9b27532785778da1e8683c9a06049f350c096a5fd3", "size": 15967}, "tests/test_sbtd_upgrade_inventory.py": {"mtime_ns": 1797238334141235224, "sha256": "b1460de87e7c89383b743cdeaca401bea538667d933b576f646a2df77cd022c4", "size": 117837}}, "validation": "三处夹具修复：升级清单用已部署副本并核对 sibling 全树；OMP 历史清单移除 projection 并核对 batch.base 全树；Codex 用非 Graft AGENTS.md 断言部署集合 semantic-violation。大小写敏感 APFS 基线失败、修复后 15 通过（指定用例实际 ok，未跳过）。隔离 umask 022 下升级引擎 88 通过、1 项原生 Windows 跳过、0 失败；Codex 3 通过、OMP 9 通过、升级清单 113 通过及 6 项跳过。工作流契约 46 通过、git diff --check 退出 0、Ruff 三文件零新增诊断；保留 umask 077 历史失败；无 TEMP 稀疏镜像挂载。提交前本地证据：$HOME/TEMP/v2.3.0-rc2-t26-fix/run.J1EZdx35/ci-fix-linux-win.{txt,md}；新提交的 Linux/Windows CI 尚未验证。"} |
| 2026-12-14T19:03:20.502127+08:00 | checking | done | OMP：PR #246 Reviewy 裁决 CLEAN，CI Run 49256855623 15/15 通过，执行 B 方案单文件收尾 | {"clean_sha": "4c890fdb6921f7a27cde71d04c386f8c71682db9", "ci_run": "49256855623"} |
