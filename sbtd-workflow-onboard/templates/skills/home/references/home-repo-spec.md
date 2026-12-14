# Home Repo 核心契约

本目录是 Onboard 全局安装载荷 `templates/skills/home/`，包含 PR-2.2 的核心与资产。显式调用方式见 [Home Skill](../SKILL.md)。脚本从安装目录定位，在用户当前工作目录执行：POSIX 用 `python3`，Windows 用 `py -3`（或可用的 `python`）运行 `scripts/home_repo.py`。Git 需支持 `rev-parse --path-format=absolute`。所有业务命令支持 `--json`，输出一个 UTF-8 JSON 文档。

### OMP 调用裁定

「方案 1A + 预留 `omp-command`」替代定稿 PRD v1.3（SHA-256 `d1840859da731b6bc4a473c1839ad5a7785c6aa47d4818f706eccd3bc076df79`）§2.4、§5.1–§5.3 与 AC-06 中的 OMP Markdown wrapper 要求。OMP 仅用原生 `/skill:home <args>`。隔离探针确认其注入 Skill 并保留引号；Markdown wrapper 无法保全路径与选项的边界。Onboard 不分发或写入这个 wrapper，不注册 `omp-command`；catalog schema 与校验保留该类型，不产生安装目标。其他宿主的显式入口不变。

## 工作区与命令

| 模式 | 共享位置 | 本机行为 |
|---|---|---|
| `nested`（默认） | `repos/<目录名>` | 直接使用工作区内的 Git 仓；目录名可不同于 alias |
| `symlink` | `repos/<alias>` | 建立指向已验证外部仓的目录软链；平台须允许创建软链 |
| `pointer-only` | 只列 alias | 不建软链；使用已登记的外部路径 |

`personal` 可在 manifest 持久记录外部路径。`team` 只在被忽略的 `.sbtd-home/local-overrides.json` 记录本机路径。共享仓名及提示使用不含路径标点的短文本；共享 origin 仅接受无凭据、无转义、无查询参数的网络 Git 定位符（或 `null`）。本地路径、`file://` 和不合规的共享输入直接拒绝，不改写成假脱敏文本。路径证明按物理文件身份，不以 Windows 拼写别名或远端等价关系授予成员资格。

| 命令 | 行为 |
|---|---|
| 无参数 | 只读识别 Home 根、成员、未纳管目录或歧义，并给下一步 |
| `setup` | `--path`、`--mode`、`--scope`；初始化 Home 侧文件和本机注册表；重跑同配置可补登记 |
| `add`（`link`、`clone`、`new`） | `<target> [--alias NAME] [--mode MODE] [--group NAME] [--hint TEXT] [--init]`；纳管已有 Git 仓或在批准的空工作区目标内克隆／新建 |
| `parent`（`parant`、`context`） | `--home NAME_OR_PATH` 可消歧；`--context` 给有界索引，`--peer ALIAS` 仅取指定项，均要求成员证明 |
| `status`（`list`、`doctor`） | 清单默认不查询 Git；`--git` 读取分支/工作树状态；`--doctor` 诊断 ignore、派生视图、失效链接与注册项、沙箱和 `GEMINI.md` 风险；`--doctor --fix` 只修 Home 受管内容 |
| `sync` | 补受管视图和可证明缺失的软链；`--clone-missing` 可向获批空目标补克隆 |
| `launch`（`env`） | `<agy\|antigravity\|codex\|kimi\|claude\|omp>`；`antigravity` 等同 `agy`，仅打印建议和参数，不启动任何宿主 |

新增外部 checkout 时用 `--destination` 指定空目录；纳管已有 checkout 不接受此参数。它不允许指向 Home 内部、其他 checkout 内部或软链。

`status --git` 的探针离线运行并关闭 optional locks。无法在不执行配置的外部过滤器、不获取缺失对象的前提下保持 Git 语义时，明确报告该成员 Git 状态不可用，而非报告干净。

`parent` 依次查 `SBTD_HOME_REPO`、逻辑 `$PWD` 后物理 cwd 的祖先、用户注册表（`SBTD_HOME_REGISTRY` 优先，其后 POSIX `$XDG_CONFIG_HOME/sbtd-home/registry.json` 或 `~/.config/sbtd-home/registry.json`，Windows `%LOCALAPPDATA%\sbtd-home\registry.json`）。注册表中先选精确主仓成员；多个同优先级匹配需显式消歧，远端只提供低置信提示。每次跨仓上下文仍验证成员身份，并分别报告 `active_checkout`（路径/分支）与 `registered_main_path`。外置 `.git` 父目录不是身份证据；应显式登记工作树。linked worktree 需独立验证归属。

| 宿主 | 放行建议 | 子仓规则 |
|---|---|---|
| Codex | 启动期 `--add-dir`，无交互期提示 | 不从子仓跨 Git 根自动加载 Home |
| OMP | 启动期 `--add-dir`，无交互期提示 | 不自动挂父 Home |
| Kimi Code | `--work-dir` 配合启动期 `--add-dir`，无交互期提示 | 不自动挂父 Home |
| Antigravity | 启动期 `--add-dir`、交互期 `/add-dir`；App 可选多文件夹 Project | 根不会向下递归加载子仓；不生成 `GEMINI.md` |
| Claude Code | 启动期 `--add-dir`、交互期 `/add-dir` | `CLAUDE.md` 单行转发；放行不会自动加载子仓规则 |

所有宿主在进入或修改子仓前显式读取其 `AGENTS.md`。目录放行不是项目授权；Git common-dir 在沙箱外时需独立审查，不能靠放行工作树归推元数据可写。Orca 托管优先用 `nested` 或 `folder` workspace。全局规则、Home 协调索引、子仓项目规则分属三层；Home 不改子仓的 `.sbtd/developer`、任务绑定或 `.git/info/exclude`。总控任务留在 `<home>/ai/tasks/<slug>/task.md`；单仓任务和两种单仓交接仍按各自契约。

## 批准与恢复

写操作无批准时先列目标和变化。非 TTY、`--json`、EOF 和兼容别名不批准，预览非零退出。用户批准后用同一命令加 `--confirm-plan <plan_id>`；计划摘要绑定操作、目标、覆盖内容和已观察前态，锁内重新计算。TTY 可在展示同一预览后明确确认。变化后必须重新预览，不能把旧摘要当通用授权。

Home 锁 `.sbtd-home/.lock` 覆盖成员和派生写入；设置需要注册表时按 Home 后注册表取锁。注册表使用稳定的相邻锁文件，不锁会被替换的文件本身。先安装 ignore；创建新 checkout 必须成功后才能成为成员。私有覆盖及其暂存路径均经 ignore 核验，然后发布唯一成员真源 `manifest.json`。索引、链接、规则视图和注册表落后时，可重新预览 `sync`、`status --doctor --fix` 或 `setup`。未登记的克隆目录不自动删除，须重新核对再登记。每份文件同目录原子替换，不承诺跨文件、跨卷事务或断电回滚。锁协调本工具进程，不替代 Home 目录的用户权限隔离。未知格式、破损边界与用户自定义段落不覆写。读侧不补写、不创建锁、不读取派生视图来授权。

`sync --clone-missing` 先处理已登记目标的续接收据。即使 `.git` 已就位，仍须核对收据、目标身份和已发布条目，再凭新批准续接。校验完成后，保留私有收据直到空暂存目录已移除；任一步中断后均可按同样流程完成清理。未知、缺失或有变化的内容均保留，不重新克隆覆盖。Git 返回后，发布前重新验证实际成员路径的 ignore 保护和获批前态。多仓操作中，已成功的前序发布不回滚；不将新发现的变化纳入旧批准。

发现同一物理目标的中断收据时，不能按已有路径纳管，也不能借用别名、另一 Home 或重建软链认领。收据或其暂存异常时保留现场，不以 `.git` 已存在为完成证明。未登记 checkout 按原 `clone` 或 `add --init` 操作重新预览；已登记的补克隆可用 `sync --clone-missing`。仅原 Home、目标、操作与来源一致且现场可验证时，才允许新批准续接。相邻独立 checkout 不因共享远端或父目录而被阻断。

显式 Home `/handoff` 路由调用 Python `write_handoff(home, task, session, content)`。它写 `<home>/.sbtd-home/handoffs/<YYYY_mm_dd>-<task>-<session>.md`；同名时保留全部交接，不静默覆盖。Git Home 验证实际 ignore 且未追踪；普通目录验静态保护并提示尚未初始化 Git。它不是第七个命令，不负责生成会话摘要或替代单仓交接。

## 验收场景

### AC-06 / AC-06b · 纯手动入口与安装生命周期

```gherkin
Scenario: 安装不等于激活
  Given 已选择隔离的宿主或显式技能目录
  When 用户运行全局 init
  Then 在选中目录完整安装 home，受管自动路由仍为 9 内置加 6 外部
  And 两份全局及项目 AGENTS 模板不为 Home 添加主动路由
  And OMP 只通过原生 /skill:home 调用，不创建命令文件

Scenario: 全局规则回滚不移除 Home 技能
  Given Antigravity 原生配置根已存在但未安装 CLI，也没有全局规则文件
  When 用户执行 App-only init 并用本次回执回滚规则
  Then 规则还原为缺失，Home 技能仍在唯一选中目标，未改 MCP

Scenario: 明确批准的升级可恢复既有 Home 技能
  Given 选中目录中已有同名 Home 技能和用户文件
  When 用户批准该目标的升级、再批准回执绑定的恢复
  Then 升级整树安装并在私有 vault 保留原件，恢复后旧文件逐字一致
```

追溯：`test_home_entry_is_manual_without_a_wrapper_or_agents_route`、`test_manual_locks_match_catalog_and_keep_exactly_fifteen_automatic_skills`、`test_init_installs_complete_bundled_trees_without_retired_skills`、`test_reset_overwrites_valid_bundled_and_external_skills`、`test_bash_omp_menu_respects_active_rules_root`、`test_app_only_existing_root_is_eligible_without_agy_cli`、`test_home_upgrade_backs_up_and_restores_an_approved_existing_skill`。安装和目录护栏用隔离原生测试；OMP 参数边界以 T2.3 实测为准。五端实际加载与放行仍由 T2.6 验证。

### AC-07 · 启动建议和子仓规则

```gherkin
Scenario: 外部子仓仅获得放行建议
  Given Home 登记了软链、外置指针或 linked worktree
  When 用户请求各宿主的 launch 建议
  Then 输出参数不启动宿主，且只有 Antigravity 和 Claude 获得交互期提示
  And Home 规则要求先读取子仓 AGENTS.md，并提示沙箱外 Git 元数据风险

Scenario: Antigravity 别名输出相同的只读建议
  Given 当前目录已登记为 Home
  When 用户分别请求 launch antigravity 和 launch agy 的 JSON 建议
  Then 两次命令均成功，且 JSON 逐字节一致
```

追溯：`test_launch_and_zero_write_git_probes`、`test_launch_antigravity_matches_agy`。

- Codex（`codex-cli 0.177.0`）：`workspace-write` 沙箱隔离工作区外的写入；`--add-dir` 可放行额外可写目录，不提供工作区外的读取隔离。
- OMP（`omp/19.4.11`）：在非交互原生工具路径中，`--add-dir` 只提供工作区上下文，不是文件系统访问控制边界。
- Antigravity（`agy 1.5.30`）：`agy --sandbox` 配合 `--add-dir` 只对终端命令（`run_command`）施加内核级文件系统沙箱。终端允许读写 Home 和 `--add-dir` 登记目录；读写未登记外部路径均被拒绝（`Operation not permitted`，退出码 `1`）。`agy -p --sandbox` 下，内置文件工具（`read_file` / `write_file`）不走终端沙箱；无论使用 `--mode auto` 还是默认模式，实测均允许读写未登记外部路径。因此不能把终端沙箱当作整场会话的文件访问边界。

### AC-08 · 成员、隔离与恢复

```gherkin
Scenario: 只向证明归属的当前工作树开放上下文
  Given 两个克隆拥有相同远端，只有一个被登记，且它有 linked worktree
  When 用户按环境、祖先或注册表定位 Home 并请求 context 或 peer
  Then 精确成员优先于远端提示，别名不混淆活动和登记路径
  But 外置元数据缺少归属或多 Home 同优先级时，不返回未授权上下文

Scenario: 共享输入不能披露本机路径
  Given 用户正在维护 team Home
  When 用户登记本机路径形式的远端或含路径的提示
  Then 工具拒绝变更，不改写成模糊脱敏文本
  And 允许的团队外部工作树路径只保存在忽略的本机 overrides

Scenario: 共享 origin 按原值验证
  Given 用户正在维护 team Home
  When 已有 Git 仓的 origin 使用括号主机、会折叠成 ASCII 的 Unicode 字母，或不符合协议、凭据、端口、路径及空白规则
  Then CLI 和 team manifest schema 都拒绝原值，不静默裁剪、去括号或规范化后再做校验
  But 合规网络定位符保持原样，personal 仍可使用本机路径和 file:// 来源
  And 合规的混合大小写 ASCII 主机及带前导零的有效端口原样保存，只在比较远端时规范化

Scenario: 无 origin 的现有仓仍可登记
  Given 一个经过验证的 Git 仓没有配置 origin
  When 用户在 team 或 personal Home 批准按路径纳管
  Then manifest 记录 remote 为 null，并通过 Draft 2020-12 Schema 校验

Scenario: 竞争或中断后保留已提交成员
  Given 多个终端持有同一前态的不同计划
  When 它们并发审批写入，或在 manifest 发布后派生更新被中断
  Then 另一旧计划须重新预览，读取仍以 manifest 为准
  And 获准重试仅重建可确认的派生资产，保留自定义内容和独立交接单

Scenario: 克隆写盘中断后可重新预览
  Given 用户批准向缺失目标或已核对身份的空目录克隆本地 Git 来源
  When Git 已写盘而进程在 checkout 发布完成前退出
  Then 私有暂存不出现在 Home 的 Git 状态，半成品不成为成员
  And 缺失目标只公开完整 checkout；获批空目录仍保留原身份，续接须重新批准
  And 未知目录、替换后的目标和新出现的用户文件均不被覆盖

Scenario: 已登记目标的续接收据不因 Git 可识别而跳过
  Given 已登记 checkout 的 .git 已就位，清理收据前中断
  When 用户重新预览并批准 sync --clone-missing
  Then 仅在收据、目标身份和全部条目匹配时完成清理，即使空暂存目录已移除
  But 现场未知、缺失、被改动或在批准后变化时拒绝续接并保留原样
  And 无收据的正常有效 checkout 不被重写

Scenario: 不能用已有路径认领待续接 checkout
  Given 一个未登记的新 checkout 或一个已登记的补克隆在发布 Git 元数据后中断
  When 用户按路径、软链、别名或从另一 Home 尝试认领，或修复指向该目标的缺失软链
  Then 即使文件齐全也拒绝，保留待续接现场和已登记成员
  And 旧批准不接纳后来出现的收据
  But 原操作可在现场可验证时凭新批准续接，独立 checkout 仍可正常登记

Scenario: 收据最后清理中断仍需验证并重新批准
  Given 获批的 checkout 已校验并发布，清理在移除空暂存目录之前或之后中断
  When 用户重新预览原 clone、add --init 或 sync --clone-missing
  Then 只有收据及现场仍可核对才允许新批准；路径纳管和软链修复仍不得认领
  But 真正缺失收据、暂存非空或已更换，或 checkout 有变化时拒绝并保留现场
```

追溯：`test_parent_levels_and_linked_checkout`、`test_remote_hints_ambiguity_and_explicit_membership`、`test_separate_git_dir_requires_proof`、`test_team_payload_rejects_local_paths`、`test_team_origin_agrees_with_schema`、`test_concurrent_writers_reject_stale_plan`、`test_interrupted_publication_recovers_views`、`test_interrupted_checkout_is_not_an_enrolled_member`、`test_checkout_publication_never_overwrites_a_concurrent_target`、`test_handoff_privacy_and_concurrency`、`test_portable_paths_and_encoding`。

本轮补充追溯：`test_sync_recovers_post_git_publication_receipts`、`test_personal_origin_keeps_valid_local_paths_and_rejects_raw_controls`。

第三轮追溯：`test_add_refuses_to_claim_interrupted_nested_checkout`、`test_pending_external_checkout_is_not_claimed_by_another_home`、`test_pending_init_invalidates_existing_checkout_approval`、`test_receipt_appearing_during_apply_preserves_claim_and_checkout`、`test_remote_hints_ambiguity_and_explicit_membership`。

第四轮追溯：`test_receipt_cleanup_interruption_requires_verified_reapproval`、`test_originless_git_checkout_writes_schema_valid_manifest`、`test_aborted_clone_removes_readonly_staging_but_keeps_user_files`。

### AC-09 · 写入审批、视图与 Git 零污染

```gherkin
Scenario: 预览不会改变目标或任何子仓
  Given 用户使用 JSON、无输入或兼容别名请求写动作
  When 未提供批准，或复用另一个目标的批准
  Then 仅返回预览或拒绝，不写任何目标
  And 写入批准后也不修改既有子仓或其 Git 元数据

Scenario: 忽略例外不能让新成员出现在 Home 的 Git 状态
  Given Home 的 Git 忽略规则保护工作区，但单独放行一个成员目录或软链
  When 用户批准登记该成员
  Then 拒绝创建或登记该成员，不写入团队私有路径

Scenario: 实际克隆暂存目录不得被 Home 的 Git 枚举
  Given 最终目录被忽略，但 Git 规则单独放行实际克隆暂存目录
  When 用户批准克隆
  Then 在 Git 写入前拒绝，不登记成员，不影响原有文件

Scenario: Git 克隆返回后仍需以获批前态发布
  Given 用户批准克隆，且实际暂存路径和最终成员路径均被忽略
  When Git 写入暂存期间，成员被重新纳入 Git、私有路径被追踪或获批前态发生变化
  Then 不发布该 checkout，不覆盖用户改动或已追踪文件，并要求重新预览
  But 同一计划内较早完成的 checkout 不会让后续正常发布失效

Scenario: Git Home 的锁从首次创建起即被忽略
  Given 用户预览首次 setup，且尚未创建 Home 锁
  When 注册表锁失败、进程中断、其他写入改变原计划或 Git 规则取消锁保护
  Then 原有内容保留，Git 状态从不列出 Home 锁
  And 继续需要新预览，不以旧批准覆盖并发变化

Scenario: Home 索引在十一仓时折叠
  Given Home 有十个成员，规则另有用户自定义段落
  When 第十一个成员获准登记
  Then 顶层索引折叠到相对分组链接，保留自定义段落
  And Git 不列出已忽略的私有路径，不生成 GEMINI.md
```

追溯：`test_preview_requires_bound_approval`、`test_launch_and_zero_write_git_probes`、`test_home_git_privacy_and_fold`、`test_assets_and_schema_contracts`、`test_unsafe_targets_preserve_originals`、`test_clone_missing_and_approved_empty_targets`、`test_unignored_workspace_members_refuse_publication`、`test_clone_staging_must_be_ignored_before_git_writes`、`test_first_git_setup_protects_lock_before_registry_failure`、`test_first_git_setup_refuses_unignored_lock`、`test_first_git_setup_preserves_concurrent_ignore_change`、`test_first_git_setup_rechecks_approval_after_ignore_publication`。

本轮补充追溯：`test_clone_rechecks_home_before_publication`、`test_sync_clone_rechecks_allow_earlier_jobs`。
