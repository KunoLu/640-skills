# SBTD Workflow Onboard Reference

## Bundled Templates

- `templates/agents/AGENTS.global.md` → the approved [global rule targets for Codex, OMP, Antigravity, Claude Code, and Kimi Code](#global-rules). The selected host's native root must already exist; Onboard does not initialize it.
- `templates/agents/AGENTS.project.md` → each selected project root `AGENTS.md`
- `templates/project/.gitignore` → each selected project root `.gitignore`
- `templates/skills/**` → required global bundled Skills

`catalog.json` is the runtime source of truth for these paths, all bundled Skill ids, and every external Skill repository/subpath/alias. `catalog.schema.json` defines its Draft 2020-12 contract; `examples/catalog.minimal.json` is the minimal valid shape. The root installers require both catalog files, and `scripts/onboard.py` rejects duplicate ids, absolute or escaping paths, malformed HTTPS repository URLs, invalid kind/id/target-role combinations, wrong local source types, missing sources, and bundled Skill frontmatter identity mismatches before processing a command.

> **Delivery boundaries:** canonical payload is 15 bundled / 15 external Skills. Project setup uses SBTD checks without Trellis initialization. Host-entry retirement, task libraries, identity, migration and cleanup have separate contracts. Onboard can place rules and Skills for Antigravity App or CLI, but placement alone is not host-loading, deployment or release proof. Existing legacy data is preserved.

The P1-01 argument/codec modules and `onboard-contracts.schema.json` provide the exchange contracts. P1-12 exposes migration plan/apply/verify. Historical Codex/OMP deployment producers no longer emit Graft operations; a sealed plan that still contains them fails closed. Cleanup and recovery are implemented by their owning tasks. Contract validation checks declared structures and relationships; filesystem safety, authorization and actual operations remain stage-owned.

For validation, install the declared dependency with the interpreter that will load the installed Skill: `python -m pip install -r /path/to/installed/sbtd-workflow-onboard/requirements.txt`. A Skill directory copy does not perform this step. Imports remain lazy, missing dependencies fail closed, and availability must be checked from the installed copy rather than inferred from source-tree CI.

AGENTS files are backed up before overwrite. On `reset`, bundled Skill targets are overwritten without backup after their catalog sources pass the startup checks above. On `init`, a bundled Skill target that is already a valid Skill shell is skipped; missing or invalid shells are copied. After the canonical `sbtd-workflow-onboard` target validates, the legacy `kuno-workflow-onboard-skills` directory is removed without leaving an alias only when its own `SKILL.md` frontmatter confirms the legacy identity. An unrelated or mismatched legacy path blocks `init` / `reset` before target changes and remains untouched; deletion errors are returned as migration failures. Project `.gitignore` is updated in place by ensuring that the bundled block exists.


## 任务状态及时更新

每个工作流节点先核对 task.md，再进行实现、审查或提交；规则与库入口见 `templates/skills/sbtd-task/references/state.md`。检查只用 Git／本地文件，不调用平台工具，不接入 CI。跨 PR 的中间轮次只记进度，验收成立后进入 checking，CLEAN 后另作限定的 done 收尾。

### 状态同步验收场景

本配置源仓库沿用文档场景与 unittest，不新增 Gherkin runner。覆盖入口：`tests/test_sbtd_task_status_sync.py`。

- **Scenario: 旧格式只读不追溯** — Given 无基线，且每条事件行五列完整、`at` 为 `unknown` 或合法时间戳，但有行不符合当前事件 schema（例如状态名 `verifying`、`in_progress`），When 核对，Then 仅以 frontmatter status 判断并输出「旧格式事件，不追溯」，And 文件不变、不阻塞；空单元格、非法时间戳等其他无法解析的情况仍报普通解析错误。
- **Scenario: 惰性基线保护旧行** — Given 合法旧事件，When 首次追加新事件，Then 同次追加旧事件行数及 sha256 的基线，And 旧行逐字不变；基线后每行严格校验，包括回填历史 done；旧行哈希变化只记录差异，不自动 reopen。
- **Scenario: 三种核对各自判定** — Given lite／strict 的已跟踪 task，When 有远端，Then fetch 后按默认分支内容比较并核实记录分支；When 无远端，Then 只比较本地 HEAD／记录分支／工作区，不推断丢弃；其他 task 使用声明范围内文件与 sha256。
- **Scenario: 文件内容而非 mtime 决定差异** — Given 已登记完成文件及验收证据，When 新增、删除或修改文件，Then 按 sha256 报告真实差异，And ignored 证据仍覆盖，单纯 mtime 变化不报内容变化。
- **Scenario: 并发写入保全历史** — Given 两个写入者读取相同 task，When 同时追加事件，Then 不丢失已写事件，冲突方明确失败并重读，不覆盖胜者。
- **Scenario: 中途建立 Git 仓库** — Given branch 为 null 的本地／共享 task，When git init 后明确重绑定，Then 保留旧 sha256 证据；共享 lite／strict 被跟踪后切换 Git 核对，default 仍走文件核对。
- **Scenario: 新完成必须经过核验** — Given 新任务尚未 checking，When 请求 done，Then 拒绝且不改文件；历史直接 done 保留；CLEAN 收尾仅允许 status／completed_at／updated_at、一条 done 事件及 CLEAN SHA／CI run 证据，其他 diff 要整轮重审。

## Official Skills CLI Bootstrap

For a fresh stable installation, select the v2.3.0 tag once published. If an existing registration still uses the old launcher, keep that installation and follow [Host Wiring and Deployment](#codex-and-omp-wiring-and-deployment) from a separate reviewed copy first.

```bash
npx --yes skills@latest add \
  'KunoLu/640-skills#v2.3.0' \
  --skill sbtd-workflow-onboard \
  --global \
  --agent codex \
  --yes \
  --copy
```

Use an authenticated `git+ssh://` source for a private repository. The source must expose `sbtd-workflow-onboard/SKILL.md`; the official CLI recursively discovers that Skill and copies the complete directory, including `REFERENCE.md`, `agents/openai.yaml`, `catalog.json`, `catalog.schema.json`, `scripts/`, `templates/`, and `assets/`. The root `SKILL.md` is the only public discovery entry point; do not promote internal templates to the repository root.

The official CLI is a package bootstrap only. It does not run Onboard, install the catalog's bundled/external Skills, write AGENTS files, install Trellis/GitNexus, or initialize projects. After bootstrap, invoke the installed Skill and use its `scripts/onboard.py` interface. The repository root `install.sh` and `install.ps1` remain the complete interactive installation interfaces for a cloned checkout.

Installed `scripts/onboard.py` prefers `--global-skills-dir`, then `$AGENT_SKILLS_DIR`. With neither override, an explicit `--platform` selects its [native default](#paths). Without `--platform`, use the parent of a recognized installed Onboard Skill, then the Codex default. JSON `plan` and `check` report `globalSkillsDirSource`.

## Public Interfaces

### Bash

```bash
bash install.sh [options]
```

Important arguments:

- `--platform <codex|claude|kimi|oh-my-pi|omp|antigravity|agy>`
- `--projects-root <abs-path[,abs-path...]>`
- `--init-projects <abs-path[,abs-path...]>`
- `--action <init|reset>`
- `--source-root <path>`
- `--skip-project-agents`
- `--global-agents-path <path>`
- `--sync-detected-hosts`
- `--global-skills-dir <path>`
- `--no-mcp`, `--dry-run`, `--yes`, `--no-color`

The selected platform determines the native rule target unless `--global-agents-path` / `-GlobalAgentsPath` selects the only rules file. Both modes require an existing native configuration root. See [Paths](#paths) for the approval and rollback contract. Project-only mode does not inspect or write global rules.

### PowerShell

```powershell
.\install.ps1 [options]
```

PowerShell uses `-Platform`, `-ProjectsRoot`, `-InitProjects`, `-Action`, `-SourceRoot`, `-SkipProjectAgents`, `-GlobalAgentsPath`, `-SyncDetectedHosts`, `-GlobalSkillsDir`, `-NoMcp`, `-DryRun`, `-Yes`, and `-NoColor`. Trellis username/platform/skip options are removed in both installers and Python, without aliases.

`--yes` / `-Yes` answers yes/no prompts and skips final execution confirmation. It does not invent platform, action or React Bits text/selection answers, authorize migration, or override project-state conflicts.

`--project-root`, `-ProjectRoot`, `--skills-scope`, `-SkillsScope`, `--project-skills-dir`, and `-ProjectSkillsDir` are no longer public root-installer arguments.

## Project Root Contract

`--projects-root` / `-ProjectsRoot` accepts one or more existing absolute directories separated by English commas. `--init-projects` / `-InitProjects` accepts the same format and activates project-only mode.

Rules:

1. Relative paths are rejected.
2. Empty CSV elements are ignored.
3. Paths are resolved to canonical absolute paths.
4. Duplicates are processed once.
5. `projects-root` and `init-projects` are mutually exclusive.
6. `init-projects` cannot be combined with `action`.
7. Without `--yes` / `-Yes`, a normal root-installer run that receives neither project argument asks whether cwd is a project root, explains the absolute CSV format, and otherwise prompts for the list.
8. A blank interactive project list means global-only onboarding.
9. With `--yes` / `-Yes`, normal `init` / `reset` without `projects-root` is global-only. It does not infer a project from cwd or write project `AGENTS.md` or `.gitignore`. Explicit `projects-root` and `init-projects` selections are unchanged.

When the Onboard Skill receives multiple repository paths without an explicit statement that they should be initialized, it must ask the user to confirm that those paths are the intended project initialization roots.

## Two Execution Modes

### Normal init/reset

Normal onboarding:

1. Resolves the target Agent platform.
2. May inspect the target Agent CLI read-only before collecting the remaining inputs.
3. Resolves all project roots and AGENTS scope, then runs complete `check-projects` before any installation or configuration write.
4. Runs setup preflight before any global writes. A missing or linked native configuration root blocks setup. Preview global rules, Skill targets, and the selected domain's retirement plan before CLI or npm repair. A preview grants no removal rights.
5. Checks the generic MCP write scope and global tools, then repairs the selected CLI or runtime if needed. Project-only setup skips these global operations. Ordinary `init` does not retire registrations.
6. Preserves the existing optional RTK, Java, and Maestro decisions. It does not install, upgrade, or delete retired Skills.
7. `init` installs missing required external Skills and repairs invalid copies only when the selected registrations no longer need executables in the directory. A recognized historical primary already missing from the original does not itself prevent repair; other executable dependencies still count. `reset` force-reinstalls required external Skills from the current stable snapshot only after its own replacement gates pass.
8. Optionally configures selected generic user/global MCP servers. Ordinary `init` does not retire host entries. `reset` retires a proven entry only when the displayed digest, `--yes`, and an existing private `--retirement-backup-root` are all present. See [Host Wiring and Deployment](#codex-and-omp-wiring-and-deployment).
9. Checks project-only Playwright and React Bits conditions for every root.
10. Updates authorized rules under the private receipt contract below. For `init`, copies missing or invalid bundled Skills and skips valid Skill shells. For `reset`, overwrites bundled Skills without backup.
11. Inspects every selected project's minimal SBTD state and scaffold destinations before Python installation writes; conflicts stop the batch.
12. Writes project AGENTS and `.gitignore`, preserving optional task/identity/spec/lessons data, then reports SBTD checks again.


### Project-only init-projects

Project-only mode:


1. Resolves the selected Agent platform for the existing adapter context.
2. Skips target Agent CLI detection and installation.
3. Skips global installation and user configuration. It never installs a retired graph runtime or writes HOME telemetry.
4. Runs complete read-only `check-projects` with the actual `--skip-project-agents` scope before any optional project install.
5. Offers only applicable project-local Playwright or React Bits decisions.
6. Writes project AGENTS and `.gitignore`.
7. Requires no Trellis CLI, developer name or pre-existing task state.
8. Reports an explicitly present unfinished SBTD bootstrap task without creating one.
9. Does not build a project graph, write a managed fence, or inventory historical project trees. It leaves those trees untouched. Use `check` or `plan` to inspect retirement. No HOME, user-level MCP, or hook writes.

The project AGENTS provides the existing minimum routing/safety fallback; project-only mode does not install or claim activation of global Skills. Missing optional tools do not freeze unrelated safe default/lite work, and no missing reviewer may be reported as passed.

## Target Agent CLI Gate

| Platform | Command | Required global npm package |
|---|---|---|
| `codex` | `codex --version` | `@openai/codex@latest` |
| `claude` | `claude --version` | `@anthropic-ai/claude-code@latest` |
| `kimi` | `kimi --version` | `@moonshot-ai/kimi-code@latest` |
| `oh-my-pi` / `omp` | `omp --version` | `@oh-my-pi/pi-coding-agent@latest` |
| `antigravity` / `agy` | `agy --version` | None; [official manual install](https://antigravity.google/docs/install/?tab=cli). An initialized App-only root is sufficient. |

Shared commands:

```bash
python scripts/onboard.py check-agent-cli --platform codex
# Run only if the selected init/reset plan and retirement checks allow setup.
python scripts/onboard.py install-agent-cli --platform codex --yes
```

Normal onboarding may check the CLI version read-only before collecting the remaining inputs. Before any CLI or npm repair, run `check-projects` if projects were selected, then `plan --action init` or `plan --action reset` with the selected platform, roots and AGENTS scope. For global-only setup, skip `check-projects`, not `plan`. If the plan cannot prove retirement or directory overlap safe, stop before the install command above. Project-only initialization skips global repair. Oh My Pi is accepted only when `omp --version` succeeds.

## Optional structural search

Structural evidence prefers actual source, LSP, and contracts. Use `ast-grep` or `rg` when they are already available. Onboard does not install them and does not treat a missing optional search tool as a failed required check. An empty result or exit 0 does not prove no impact. Read only an authorized single repository root. Do not upload source, diffs, or author data, and do not enable LLM or cloud enrichment.

There is no `install-graft` command and no `--graft-*` flag. See [Host Wiring and Deployment](#codex-and-omp-wiring-and-deployment) for managed retirement. Antigravity setup does not offer automatic MCP configuration.

GitNexus installation and dedicated MCP suggestions are removed. Existing user GitNexus assets are removed only through the confirmed cleanup path (see [Cleanup runtime](#cleanup-runtime)); the npm package, the GitNexus CLI and `~/.gitnexus` global data always remain untouched.

RTK remains optional and retains its confirmation flow. Onboard verifies the binary with an isolated `gain` probe, because running it in an empty user HOME creates a history database. `verificationScope=isolated-probe` means actual user-history directory permissions and contents were not verified. Do not interpret probe success as a repair of the user's data directory. Double-evidence rule (2026-10-26 Windows migration, M06): when a wrapped command's result conflicts with the direct CLI result, do not install, repair, or remove anything on the wrapper's word; rerun the native command and treat the native result as the evidence.

## npm and nvm

Installing a missing selected Agent or an explicitly accepted npm-backed tool requires npm. A working local Agent is not blocked just because npm/latest lookup is absent. On macOS and Linux, prerequisite installation remains explicit:

Plain `check` is an inventory, not a selected npm install. Missing npm/Node/nvm are listed under `installationReport.conditionalRuntime` with `status=conditional`, not under its failure buckets or `missing.runtime`. Actual install handlers still validate their required runtimes and reject missing prerequisites before writes.

```bash
python scripts/onboard.py ensure-npm --yes
```

The command installs/loads nvm, installs the latest Node.js LTS, sets the default alias, switches to LTS, and verifies Node/npm.

Native Windows remains manual-required because the POSIX nvm-sh installer is not compatible. Use WSL, nvm-windows, nvs, or another approved Node.js installation, then rerun the installer.

Project-only mode never bootstraps npm. If a user chooses a project-local Playwright or React Bits action and npm/npx is unavailable, report that project action as blocked.

## Required Global Skills

The 15 bundled Skills are always global during normal init/reset:

1. `sbtd-workflow-onboard`
2. `sbtd-task`
3. `project-validation`
4. `web-ui-autotest-generator`
5. `gherkin-bdd`
6. `knowledge-base-integration`
7. `maestro-mobile-e2e`
8. `lessons-record`
9. `book-refactoring-pass`
10. `book-legacy-change-safety`
11. `book-ddd-distilled-modeling`
12. `book-ddia-data-design`
13. `book-release-readiness`
14. `seo-geo`
15. [`home`](templates/skills/home/SKILL.md)

Six bundled Skills are manual-only: `sbtd-workflow-onboard`, `knowledge-base-integration`, `web-ui-autotest-generator`, `maestro-mobile-e2e`, `seo-geo`, and `home`. Catalog `manualOnly` records policy; each shipped Skill implements it with `disable-model-invocation: true` and `policy.allow_implicit_invocation: false` in `agents/openai.yaml`. All six remain installed. The managed automatic pool is 9 bundled plus 6 external, exactly 15. Invoke a manual Skill explicitly with your host's supported syntax.

Copies, recursive verification and upgrade inventory cover entire bundled directories, including nested references, policy files and scripts; no per-file catalog registration is needed. `init` can skip a valid older Skill shell, so do not infer that it updated a policy file. Preview a supported upgrade for existing copies; disk alignment does not prove a running host session reloaded them.

### Bundled payload acceptance scenarios

- **Scenario: 新装完整技能目录** — Given 选定的隔离 Skills 根没有内置技能，When 执行正常 `init`，Then 15 个内置目录均安装，`REFERENCE.md`、`references/`、`agents/openai.yaml` 与 `scripts/` 文件原样复制。
- **Scenario: 子文件参与升级盘点** — Given 已安装目录与固定包一致，When 改变或移除引用、手动锁元数据或脚本，Then 升级盘点列出对应文件差异，不报告该技能对齐；盘点不自行写入。

The retired `trellis-workflow` and `trellis-channel` bundled Skills were removed from the catalog and the template tree in the same atomic change that added `sbtd-task` (source `templates/skills/sbtd-task`); no alias or compatibility copy is installed. User-global copies of the retired directories are deliberately left untouched by this change — their retirement cleanup is owned by the confirmed legacy cleanup path (see [Cleanup runtime](#cleanup-runtime)).

The Onboard rename is a bundled migration: normal `plan` reports any detected legacy target, and normal `init` / `reset` removes it only after the canonical `sbtd-workflow-onboard/SKILL.md` exists with matching frontmatter. Project-only `init-projects` never inspects or modifies global Skill directories.

Onboard publishes only its top-level `SKILL.md` in the installed Onboard package. Nested Skill entries, including the stable mirror, are stored as `SKILL.md.sbtd-template`; installing them as standalone Skills restores `SKILL.md`. The checkout and upstream mirror keep their original layout. Direct-copy bootstrap tools do not apply this projection; `init` from that installed copy seals the layout without changing Skill contents. To replace a separate older installation, use a reviewed upgrade and retain its receipt and private originals.

| Scenario | Given / When / Then |
|---|---|
| 已部署的 Onboard 不暴露内嵌入口 | Given 同一已审阅源码；When 全新安装、在引导副本上执行 init 或获批替换旧包；Then Onboard 包内只有顶层 `SKILL.md`，各独立 Skill 仍可发现，旧包嵌套入口无残留 |
| Python 3.9 引导 | Given macOS 系统 Python 3.9；When 运行 Bash 安装器 dry-run；Then 当前源码通过前置校验，且不执行安装写入 |

Trace: `test_init_installs_complete_bundled_trees_without_retired_skills`, `test_bootstrap_copy_can_initialize_and_publish_decoded_skills`, `test_package_upgrade_removes_every_legacy_nested_entry_and_recovers_original`, `test_system_python_accepts_current_installer_source`.

All 15 referenced external Skills are also required globally. Nine are manual-only; installation does not enable automatic invocation for them.

| Skill | Repository |
|---|---|
| `diagnosing-bugs`, `tdd`, `grill-me`, `grill-with-docs`, `grilling`, `domain-modeling`, `codebase-design`, `handoff`, `writing-for-agents`, `to-spec`, `to-tickets` | `https://github.com/mattpocock/skills.git` |
| `impeccable` | `https://github.com/pbakaus/impeccable.git` |
| `shadcn` | `https://github.com/shadcn-ui/ui.git`, subpath `skills/shadcn` |
| `ponytail-audit` | `https://github.com/DietrichGebert/ponytail.git`, subpath `skills/ponytail-audit` |
| `i-have-adhd` | `https://github.com/ayghri/i-have-adhd.git`, subpath `skills/i-have-adhd` |

### Home Repo

[`home`](templates/skills/home/SKILL.md) is installed as an entire global Skill directory, including the CLI, policy, schemas, templates, license and notice. Normal `init` preserves a valid installed shell; `reset` reinstalls it without a Skill backup. Use a reviewed upgrade and its receipt if recovery of a previous Skill is required. The global rules rollback is separate and does not roll back the Skill or any Home Repo data. No installer runs Home or initializes a workspace.

Use `/skill:home <args>` on OMP, `$home <args>` on Codex (or select `home` from `/skills`), and `/home <args>` on Antigravity, Claude Code, and Kimi Code. Kimi Code also supports `/skill:home <args>`. The [Home Repo contract](templates/skills/home/references/home-repo-spec.md) records the PRD v1.3 OMP override: no Markdown wrapper is shipped or written, and no `omp-command` is registered. The schema and validators reserve the type without creating an installation resource. No AGENTS template routes to Home automatically.

Repository maintenance `sync` does not activate `home` or install a separate command. Bundling the directory inside a synchronized Onboard package is not evidence that the selected host has installed or loaded the Skill.

### Ponytail Provider Boundary

`ponytail-audit` is the required, manual-only Ponytail Skill. Normal `init` and `reset` install or repair it from stable with the same transaction as every other required external Skill. Onboard never installs, enables, disables, trusts, or removes the official Ponytail plugin.

`check --json` reports `ponytailProvider` with `provider` (`onboard-stable` / `conflict` / `unknown`), `skillStatus` (`complete` / `missing` / `invalid`), `pluginStatus` (`installed-enabled` / `installed-disabled` / `missing` / `cli-unavailable`), per-platform detail, and `nextStep`. Detection is read-only: Codex uses `codex plugin list --json`; OMP uses `omp plugin list --json` only when `~/.omp` already exists, because merely starting an unconfigured OMP CLI may create that directory. A missing `~/.omp` reports OMP as `not-configured` without invoking the CLI. Codex matches only canonical `ponytail@ponytail` (or name `ponytail` with marketplace `ponytail`); OMP matches name `ponytail` only when its source / install spec normalizes to the official `github.com/DietrichGebert/ponytail` repository. Same-named third-party packages never count.

An enabled official plugin is `provider=conflict`: `check` exits non-zero and `init` / `reset` block before writing stable copies; the root installers stop with the same guidance. The remedy is manual — disable or remove the plugin with the platform's own CLI, then rerun. An installed-but-disabled plugin is reported without blocking. When any platform CLI cannot be queried or its output cannot be parsed (and no enabled plugin was proven on the other platform), `provider=unknown`: Onboard neither fabricates a clean state nor blocks on unproven conflict.

### Workflow Gate Activation

The runtime gate contracts become active only after normal `init` / `reset` successfully writes the global rules and installs the required bundled / external Skills. The public Skills CLI bootstrap and `init-projects` do not activate these runtime gates by themselves. Installed global `AGENTS.md`, project rules, bundled `sbtd-task`, and bundled reviewer Skills jointly own the execution contract.

The `Book Gate Plan` uses objective predicates and explicit lifecycle states and is produced up front by `strict` tasks. `default` / `lite` tasks select methods by actual risk and explicit deliverables and never fake a chosen method's evidence; project requirements remain binding. Every completed external `grill-with-docs` session invokes bundled `book-ddd-distilled-modeling` in all modes. For strict tasks, persisted/shared data, shared / persistent / cross-request / cross-process caches, async/cross-service flows, ownership, migrations, or recovery invoke `book-ddia-data-design`; existing-behavior bugs or uncertain existing code invoke `book-legacy-change-safety`; any existing-production-code edit invokes `book-refactoring-pass`; production-path runtime/deployment changes invoke `book-release-readiness` after all applicable testing-tool gates and project validation. Matched strict gates emit blocking visible statuses until passed; unmatched scenarios remain on demand.

Install every missing external Skill:

```bash
python scripts/onboard.py install-external-skills --all --scope global --source auto --yes
```

`--scope project` is rejected. Direct normal `init` and `reset` ensure every external Skill exists globally before template writes; the root installers perform the same guarantee before invoking the final mode.

Pass `--source stable` for offline snapshots or explicitly pass `--source upstream` to evaluate upstream. An upstream failure is not permission to fall back.

Migrate all recognized legacy mattpocock directories in a specific global Skill root:

```bash
python scripts/onboard.py migrate-external-skills \
  --scope global \
  --source auto \
  --global-skills-dir /path/to/global/skills \
  --yes
```

Source policies:

- `auto` (default): require and validate the reviewed vendored stable manifest, checksum, frontmatter, and complete Skill tree without accessing Git or the network.
- `upstream`: explicitly opt into cloning and validating the current upstream repository group; any acquisition or validation failure is fatal and does not fall back.
- `stable`: use the same deterministic vendored source as `auto`, while recording explicit stable-source intent in `requestedSource`.

Preparation and commit are separate phases. Every selected Skill is resolved, copied into target-filesystem staging, and verified before any canonical or legacy target changes. Manifest paths, configured upstream subpaths, and license paths must remain relative to and contained by their declared roots; absolute paths, `..` traversal, and symlink escapes are rejected. Commit moves existing targets into a temporary rollback directory, installs every staged canonical target, and only then removes legacy aliases.

No automatic source fallback occurs. Stable manifest, containment, checksum, license, or snapshot validation failures are fatal for `auto` and `stable`; upstream acquisition or validation failures are fatal for `upstream`. Target-side staging, permission, disk, commit, and rollback failures are always fatal. A local commit failure attempts to restore all prior targets; if any restore step fails, the transaction reports and retains the rollback directory path instead of deleting the only remaining backup copy.

For a standalone installation, `SBTD-NOTICES/` travels inside the selected Skill. Stable installs copy that repository's manifest-listed license and notice bytes; explicit upstream installs take those files from the acquired revision. Impeccable carries its Apache license and notice, alongside the supplemental MIT license for the originals behind `reference/{ios,android}.md`. A source already using the reserved directory is rejected rather than overwritten.

The final manifest digest verifies the mirror after overlays, before installation notices. Explicit upgrade compares the target with the complete standalone installation, including notices. An existing bare mirror is not silently adopted: review the reported drift and choose preserve or replace. Recovery restores the previous complete directory.

#### 许可随分发单元交付：验收场景

- **Scenario: 完整 Onboard 包** — Given 固定的 Impeccable 快照，When 安装完整 Onboard 包，Then 两份平台文档的原作及 MIT 全文可查阅，本地改动与上游 Apache 许可分别标注。
- **Scenario: 独立安装及重装** — Given 只选择一个 External Skill，When 安装或重装后单独分发该目录，Then 无需访问 Onboard 父目录即可读取该技能适用的版权、许可证和通知；不把其他技能的许可证当成该技能的许可。
- **Scenario: 升级与保留冲突** — Given 目标存在旧的独立安装或与受管内容冲突，When 运行显式升级，Then 获准替换的目标随新内容取得相应许可；选择保留的目标及其原有通知不变。
- **Scenario: 写入失败** — Given 目标已有内容与通知，When 安装事务在移动原目录后失败，Then 按既有恢复契约同时保全原内容和原通知，不留下新旧混合的安装单元。
- **Scenario: 只读来源** — Given 技能源根目录为 `0555`，When 独立安装或升级组装通知，Then 只临时开放私有暂存根的所有者写权限，恢复原模式，不改来源权限。
- **Scenario: POSIX 只读目录发布与替换** — Given Linux 或 macOS 上的普通用户拥有 `0555` 技能目录，When 首次发布只读候选或替换只读旧安装，Then 安装后的内容、通知和候选权限完整；批次后续失败时保全旧目录的字节和权限，不向正式目标加写权限。
- **Scenario: 直接调用安装事务时路径含链接** — Given 传入的目标或暂存路径含符号链接祖先，When 直接调用暂存或提交接口，Then 在创建目录或移动候选前拒绝；结果不因技能是否只读而变化。CLI 保留原有的路径解析约定。
- **Scenario: 私有暂存或旧安装内含只读子目录** — Given 准备中止、批次回滚或替换已完成，When 清理安装器创建的剩余候选或已核验的退役旧树，Then 可安全删除的 `0555` 子目录不导致误报；现场与既有证据不符或清理确实失败时，保留实际残件并报告路径，不处置唯一回滚副本。
- **Scenario: 显式上游归属变动** — Given 显式 `upstream` 获取带附加许可的技能，When 适用文档移动、替换或其仓库许可证／通知字节与已审基线不一致，Then 在替换目标前拒绝；仅不相关文件变动仍可安装。
- **Scenario: 恢复只读技能目录** — Given 现有安装和私有备份均匹配封存状态，When 确认恢复，Then 在暂存区校验完整候选后移开当前目录并换入原件；不对正式目标加写权限。换入失败且目标名仍空闲时归还原目录，未知占位则保留现场并报告。
- **Scenario: 换入时出现新占位** — Given 原目录已移开，When 目标名被另一个空目录占用，Then 排他改名拒绝覆盖，回执指出应保全的目录；不以预先检查代替改名时的排他约束。
- **Scenario: 恢复中断后重试** — Given 目标字节与原件相同，When 退役目录仍存在或 POSIX 根权限与恢复意图不符，Then 阻断续作，不报告 `reconciled`，不自动改权或清除未知目录。
- **Scenario: 撤销本批首次安装** — Given 升级前目标不存在且新装目录为只读，When 通过恢复计划撤销安装，Then 先校验并移开目录，再清理与封存状态一致的副本；不向正式目标加写权限。
- **Scenario: 安装器清理失败** — Given 安装或回退后暂存目录无法完整清理，When 查看命令退出码和回执，Then 命令不报全部成功，保留主操作错误，并明确报告仍需处理的实际路径。
- **Scenario: 可清理的只读来源** — Given 安装器新建的来源工作目录内有只读子树，When 所有者可以用标准库临时目录清理机制移除它，Then 已提交安装正常退出，不报告残留。此权限处理不适用于安装目标或回滚备份。
- **Scenario: 提交后来源清理失败** — Given 新技能已提交，When 来源工作目录清理失败，Then 保留各技能实际提交结果，命令非零退出并报告遗留路径，不误报为准备阶段失败。
- **Scenario: 首次恢复预检发现退役对象** — Given 恢复尚无步骤回执，When 预检发现退役对象，Then 停止写入目标，私有 vault 保存绑定本次计划和步骤的路径与状态；CLI 只返回证据 ID。相同观察复用同一文件，无法保存时不返回虚假 ID。

`init` / `reset --json` embed the required installation report under `requiredExternalInstall` in the single root document, including when installation fails before template writes. Per-Skill source metadata and `transaction` recovery fields remain available; the field is `null` when no required installation ran. Existing root plan fields and exit-code semantics are unchanged.

#### Stable mirror replay

`assets/external-skills/stable/MANIFEST.json` is the only lock. It pins each full commit and the date it was synced. `upstreamBaseTag` is a reference, not a claim that the tag resolves to the same commit. `upstreamTreeSha256` covers the pristine subtree; `treeSha256` covers the distributed tree. `overlayId` names the exact edits in `OVERLAYS.json`, or is `null` for an unmodified Skill.

- **Scenario: 锁定镜像可重放** — Given 锁定提交的原样目录、Manifest 和补丁声明，When 在暂存目录执行 `apply_external_overlays.py --apply`，Then 产物匹配最终树指纹，重复执行不改写。
- **Scenario: 拒绝漂移** — Given 原样树或最终树偏离锁定指纹，When 执行 `--apply`，Then 命令拒绝，并且不改写其他技能。`--check` 只读校验最终树和逆向重放。

Run `python scripts/apply_external_overlays.py --check` on the distributed tree. To reproduce it, stage the manifest, overlay declarations, manifest-listed license files and pristine subtrees at their `stablePath` values. Run `python scripts/apply_external_overlays.py --apply --stable-root <staging-root>`. Do not hand-edit mirrored files. Validate upstream repo-wide tests only in the full upstream checkout, not in a vendored subtree.

The declarations apply to stable mirrors, not explicit `--source upstream` evaluation. Use an isolated Skill root to evaluate raw upstream invocation policy.

Promote a reviewed repository revision explicitly:

```bash
python scripts/onboard.py promote-external-skills-stable \
  --repository <manifest-repository-id> \
  --revision <full-40-character-commit-sha> \
  --upstream-base-tag <reference-tag> \
  --stable-set <yyyy-mm-dd.index> \
  --yes
```

Promotion updates every managed Skill from that repository as one group, refreshes its license files and digests, validates the entire candidate stable set, and then swaps the stable directory transactionally. It never runs during normal `init`, `reset`, or external installation.
If upstream changed canonical names, repository layout, or license paths, first review and update the manifest/configured source contract in the same repository change; promotion intentionally refuses to guess a new subpath.

First-time registration of a repository that is not yet in the manifest uses catalog-driven selection:

```bash
python scripts/onboard.py promote-external-skills-stable \
  --repository <new-repository-id> \
  --repo <upstream-https-url> \
  --revision <full-40-character-commit-sha> \
  --upstream-base-tag <reference-tag> \
  --stable-set <yyyy-mm-dd.index> \
  --license <spdx-license-id> \
  --license-file "LICENSE=licenses/<new-repository-id>-LICENSE" \
  --yes
```

`--repo` must be a valid HTTPS URL and selects every catalog external entry whose `source.repo` matches it exactly; an empty selection is rejected. `--license` takes an SPDX id, and `--license-file` is repeatable with `SOURCE=STABLE_PATH` mappings. The current manifest is read in relaxed mode for this bootstrap, and catalog equality is enforced only after the candidate tree is fully assembled and validated. For an existing repository, `--repo` may only repeat the recorded URL and `--license` / `--license-file` are rejected, so promotion never silently rewrites repository metadata. Any validation failure leaves the live stable tree unchanged; if commit and rollback both fail, the single recovery directory is retained and reported.

Legacy aliases remain recognized for migration: `diagnose` → `diagnosing-bugs`, `write-a-skill` and `writing-great-skills` → `writing-for-agents`, `to-prd` → `to-spec`, and `to-issues` → `to-tickets`; removed `zoom-out` has no replacement. `migrate-external-skills` first validates every detected legacy target's directory and `SKILL.md` frontmatter identity. If any identity conflicts, it fail-closes before any canonical install, backup, or deletion. It then installs every required canonical replacement using the chosen source policy and shared transaction. When that transaction commits, its legacy predecessors and temporary rollback directory are deleted; the rollback directory is retained only for an incomplete restore. A legacy-only cleanup that needs no canonical install—because the canonical target is already valid or because the legacy target is `zoom-out`—copies the verified legacy directory into a persistent migration backup before removal. Normal `init` / `reset` retain legacy-only automatic migration so already canonical external Skills are not cloned twice during every run.

## Skills That Keep Their Existing Scope

- Retired Skill directories are not maintained here. See [Retired Skills](#retired-skills).
- React Bits Free/Starter/Pro/Ultimate: project-only and conditional.
- Project Playwright CLI / `@playwright/test`: project-only and conditional.

Java 17+ and Maestro CLI remain local development environment prerequisites, not project dependencies. They keep their existing conditional confirmation flow.

<a id="retired-skills"></a>

## Retired Skills

`check`, `plan`, `init`, `reset`, and each selected upgrade Skills root report `retiredSkills`. Those commands do not delete the directories. Removal uses the existing `cleanup-legacy --phase plan|apply|rollback` commands, a private vault, and confirmation of the current `plan_id`. See [Cleanup runtime](#cleanup-runtime).

The closed name set is exact. A missing name is omitted. A name outside the set is not opened and is not a row.

- Published external copies: `ui-ux-pro-max`, `ponytail`, `ponytail-review`, `ponytail-debt`. `ponytail-audit` stays required and is not in this set.
- Reviewed Caveman family, the same 14 directory names at each reviewed snapshot through `v5.1.0`: `cavecrew`, `caveman`, `caveman-commit`, `caveman-compress`, `caveman-discover`, `caveman-evidence-review`, `caveman-explore`, `caveman-help`, `caveman-learn`, `caveman-manage`, `caveman-optimize`, `caveman-review`, `caveman-setup`, `caveman-stats`.

`megacave`, `ultracave`, and every other name are outside the set.

```json
"retiredSkills": {
  "roots": ["<absolute skills root>"],
  "candidates": [{"kind": "skill-directory", "name": "<closed-set name>", "path": "<absolute path>"}],
  "blocked": [{"kind": "skill-directory", "name": "<closed-set name>", "path": "<absolute path>", "reason": "<non-empty>"}],
  "outsideClosedSet": "not-inspected"
}
```

A candidate is a direct child whose bytes match a reviewed published fingerprint, including `SBTD-NOTICES/` when that fingerprint includes notices. Regular Python bytecode files (`.pyc` and `.pyo`) and `__pycache__` directories containing only those files do not affect ownership. The full tree still must pass path and permission checks; its snapshot, backup, and rollback include the caches. A user-installed, edited, unknown, or symlinked copy of a closed-set name is `blocked` and kept. A symlink is not followed. An empty `__pycache__` or one containing user files also blocks cleanup. `init` and `reset` do not install or upgrade a retired name. They still install `ponytail-audit`.

An enabled official Ponytail plugin remains `ponytailProvider.provider=conflict` and still blocks `check`, `init`, and `reset` before any stable write. A retired `ponytail` directory does not clear that conflict. See [Ponytail Provider Boundary](#ponytail-provider-boundary).

The sealed cleanup plan keeps the same closed-set rows at `payload.shared.skills.candidates` and `payload.shared.skills.blocked`. It omits every name outside the set. `plan` does not mutate targets. `apply` requires `--confirm-cleanup` equal to the current `plan_id` and writes backups only inside the selected private vault before removal. `rollback` requires that plan and its matching apply receipt. Unconfirmed apply and unmatched rollback leave the Skills root unchanged.

If your own same-named Skill blocks the batch, locate it in `payload.shared.skills.blocked` in the private plan. Verify that it is yours, then use its original manager to relocate it or move the whole directory to a safe location outside the selected Skills root. Do not delete unknown content or remove files to make the fingerprint match. Run `cleanup-legacy --phase plan` again, review the remaining candidates, and confirm the fresh `plan_id` before applying. If the directory cannot be moved safely, leave the batch blocked.

场景（CLI 回归测试见 `PublishedSkillRetirementTests`）：

- Given 已发布的技能仅新增常规 Python 字节码缓存，When 预览、确认退役并凭回执回滚，Then 技能可退役，私有备份及恢复后的目录保留完整缓存字节。
- Given 同名技能为用户自装，或 `__pycache__` 为空、含用户文件或存在链接，When 预览或尝试执行该清理批次，Then 整批阻断，原目录保留；移开已确认归己的冲突后须生成并确认新计划。

On Windows, cleanup additionally proves that it can replay the tree's native permissions. A tree without that proof is preserved.
[Fingerprint provenance](assets/retired-skill-fingerprints.json) records the reviewed commits and tree hashes.

Selected upgrade reports `retiredSkills` only for Skills roots included in that upgrade scope. Other directories are not probed.

## Project Checks

Project-only status is available without global inspection:

```bash
python scripts/onboard.py check-projects \
  --projects-root /abs/project-one,/abs/project-two \
  --json
```

The result contains one entry per root:

- `projectRoot`
- `playwright`
- `reactBits`
- `sbtd`: the selected-state inspection with `status`, `reason`, `nextStep`, `validationScope`, `activeTask`, `bootstrapTask` and `legacyPresent`; a present bootstrap record appears under `sbtd.bootstrapTask.relativePath`
- `languages`: marker-and-source detection of the project's languages (Python, Rust, TypeScript, Go, Julia; the table in `scripts/sbtd_language_tooling.py` is extensible), each with its matched evidence and whether omp has a built-in language server for it

Removed `trellis.*` setup fields have no aliases.

Normal `check` includes the same entries under `projectChecks` while global runtime/tools/Skills remain at the top level.

### Language tooling (omp LSP / ast-grep)

`check` reports detected project languages, omp language server availability, and relevant `lsp.yml` or `config.yml` settings. Normal `init` can apply the displayed configuration edits only with `--language-tooling` and an existing OMP agent directory. It never installs language server binaries. Without consent it reports the impact of skipping. `init-projects` reports project languages without checking or writing global OMP configuration.

Two omp facts the guidance restates: omp resolves project roots from its launch directory, so starting it in a parent directory leaves Rust/TypeScript/Go projects in subdirectories without a language server; and a Git repository without `pyproject.toml` needs the global `lsp.yml` to add `.git` to pyright's `rootMarkers` before omp treats it as a Python project root.

#### Language tooling acceptance scenarios

This source repository keeps scenarios in documentation, not `.feature` files. Chinese scenario text uses English Gherkin keywords.

- **Scenario: 同意应用配置写入** — Given OMP 原生目录已存在且项目语言缺配置，When 以 `--language-tooling` 运行 `init`，Then 仅应用已展示的 `config.yml`／`lsp.yml` 修改，不自动安装语言服务器。覆盖：`test_init_step_with_flag_applies_config_writes`。
- **Scenario: 拒绝则跳过并说明影响** — Given 同上缺口，When 不带 `--language-tooling` 运行，Then 不写任何配置，报告 `needs-confirmation` 与每项 skip impact。覆盖：`test_init_step_without_flag_is_needs_confirmation_without_writes`、`test_refusal_writes_nothing_and_reports_impact`。
- **Scenario: 内置清单外语言走自定义条目** — Given 项目含 `.jl` 源码，When 检测与引导运行，Then 报告 omp 无内置 Julia 服务器并给出自定义 `lsp.yml` 条目；已存在覆盖该扩展名的条目时不再写入。覆盖：`test_julia_is_detected_as_custom_language`、`test_julia_without_custom_entry_needs_consent_write`、`test_julia_with_custom_entry_is_ready`。
- **Scenario: 畸形配置不被改写** — Given `config.yml` 或 `lsp.yml` 不是可读 YAML 映射，When 应用写入，Then 报 `failed` 且原字节保留。覆盖：`test_malformed_config_is_unreadable_and_never_written`、`test_malformed_lsp_fails_without_replacing_bytes`。

### Playwright

Playwright is applicable when the project already contains a Playwright dependency, config, script, or E2E directory. A generic `package.json` by itself is not enough to install Playwright automatically.

After confirmation:

```bash
python scripts/onboard.py install-playwright-cli \
  --project-root /one/project \
  --yes
```

This single-project argument belongs only to the project-local Playwright installer; the public root installer still uses plural `projects-root`.

### React Bits

React Bits tier selection is shown only when the root is a React project and contains `components.json`.

- Default: keep shadcn/ui only.
- Free: require an explicitly configured free registry item before running `npx shadcn@latest add <registry-item>` in that project.
- Paid: require an existing entitlement and readable `REACTBITS_LICENSE_KEY`; never print or persist it. When prerequisites pass, add `@reactbits-starter/skill` from the project root with `--path .agents/skills/react-bits-pro --overwrite --yes`, then require `.agents/skills/react-bits-pro/SKILL.md` to exist. An existing target is overwritten without a backup.
- Reset: preserve the detected tier and registry.

## Multi-Project SBTD Setup

`check` / `check-projects` inspect selected state and scaffold conflicts read-only; `plan` exposes the same result in `sbtdInit`. `check-projects --skip-project-agents` excludes that unselected write target without skipping ignore/state checks. Missing optional state is valid and does not prove installation or create files.

During a fresh migration deployment or reconciliation, the runner also passes `--migration-manifest` and `--migration-apply-receipt` to `check-projects` for **one** canonical project root. Only a complete bound apply receipt and a matching recorded `.trellis` tree distinguish a retained migration original from an unexplained legacy directory. The check still inspects task pointers, bootstrap state, project rules and conflicts. It does not run cleanup. Ordinary `check-projects` without those two inputs still reports `needs-user` for a retained legacy tree.

The inspector validates the current active pointer and its selected task, plus `ai/tasks/00-bootstrap-guidelines/task.md` when explicitly present. It uses the bundled task v1 schema, safe JSON-compatible YAML, duplicate/cycle/nonfinite rejection, real timestamp parsing, filesystem containment and pointer/record logical-ID agreement. It does not scan history, infer a newest task, modify state, validate full parent/event history, or authorize branch recovery.

An unfinished bootstrap record reports `bootstrap-required`; no bootstrap is created by installation. A done record reports recorded completion only. Legacy `.trellis` yields `needs-user` for explicit migration and stays untouched. Malformed state is `blocked`. Every root retains `status`, `reason` and `nextStep`.

Both root installers gate all global/optional project mutations on the complete selected-project preflight; Python repeats it before its own installation writes. Reject blocking state, nonregular selected AGENTS/ignore targets, a multiply-linked ignore file, or new rules hiding existing unconfirmed reserved data. All roots retain results and a conflict stops the batch; reset preserves optional data. Read-only Agent detection may precede this gate, but installation/MCP writes may not.

Aggregate priority is `failed > blocked > needs-user > bootstrap-required > success > skipped`; exit codes remain 5, 2, 2, 6, 0, 0 respectively. A read-only plan may successfully report a blocked proposed operation without executing it.

## Task State Library (P1-17)

`scripts/sbtd_task_document.py` and `scripts/sbtd_task_state.py` are a host-native Python library shipped with the installed Onboard Skill. They are not `onboard.py` subcommands and do not register a new global CLI, daemon, journal, or background service. Markdown structure recognition uses the declared dependency markdown-it-py>=4,<5 (CommonMark tokens, parse-only, no rendering, no network; Python >=3.10). When the installed helper copy or its declared dependencies (PyYAML, jsonschema, markdown-it-py) are missing, parsing and task-state writes stop explicitly; callers must report that persistence did not run rather than claiming it.

The task document owns mode, status, timestamps and the single `## 状态事件` table; `.sbtd/active-task.json` is only a bookmark. `TaskDocument.parse` / `updated` preserve frontmatter extensions, body and attachments that do not belong to the current operation.

`TaskStore(root, read_only=False)` public operations:

- `inspect(task_id=None)` — read-only; without an id it resolves the active bookmark and checks it against the logical record.
- `create(task_id, body=..., mode=None, mode_note=None, parent=None, shared=False, confirmed=False)`
- `select(task_id, confirmed=False)`
- `transition(task_id, status, reason=..., evidence=..., confirmed=False)`
- `set_mode(task_id, mode, note=..., confirmed=False)`
- `resume(task_id, reason=..., evidence=..., target=None, confirmed=False)`
- `reopen(task_id, reason=..., evidence=..., confirmed=False)`
- `protect_local_state(confirmed=False)` — first-time narrow protection appends only `/.sbtd/` to the project `.gitignore`.
- `promote(task_id, confirmed=False, retire_source=False, include_tasks=())`
- `archive(task_id, reason=..., evidence=..., confirmed=False, retire_source=False, include_tasks=())`
- `current_binding()` — read-only; the actual branch, `detached:<full-sha>`, or `None` for a proven non-Git root.
- `recovery_candidates(task_id=None)` — read-only; the explicit task, the valid active bookmark, or every recorded candidate, never an mtime pick.
- `rebind(task_id, expected_branch=..., reason=..., evidence=..., confirmed=False)` — the only write path that changes a branch binding; records a same-phase event with the old and new binding and never checks out, stashes, or resets blocked recovery history.

Unconfirmed `promote` / `archive` calls return read-only transfer previews. Other mutating calls, including `rebind` and `protect_local_state`, raise `TaskStateError` when confirmation is missing; they do not write. `promote` / `archive` return `TaskTransfer(status, task, source_path, target_path, files, retained_original, completed_steps)`. `protect_local_state` returns a boolean indicating whether protection was added. Failures report `reason`, `next_step` and actual `completed_steps`. Engineering boundaries:

- New tasks default to local `.sbtd/tasks/<id>/task.md`; lite/strict or explicit sharing uses `ai/tasks/<id>/task.md`. Mode and storage are orthogonal. Git projects bind the actual branch or `detached:<full-sha>`; non-Git projects record `branch=null`.
- `cancelled` is terminal but not a successful completion: `completed_at` remains null. Confirmed `transition(..., "cancelled", ...)` accepts planned/in-progress/checking/blocked, refuses a still-unfinished descendant and never cancels children implicitly; done must be explicitly reopened first. `reopen` preserves done/cancelled history, and `archive` accepts either terminal state. Cancelled archive periods use the latest proven cancellation event or `undated`; cancellation is never bootstrap success or an unfinished-work handoff reminder. The task runtime, schema and references must be updated together; an older reader rejecting the new status is not permission to relabel it done.
- Promotion/archive are two-phase: the first confirmed call prepares and verifies the complete target candidate, the effective active reference and the necessary shared index; `retire_source=True` requires an already prepared target plus a separate confirmation, then atomically moves the original directory into `.sbtd/task-originals/<generated>/task`. Originals are retained, never recursively deleted.
- Candidate copies live only in the protected `.sbtd/task-transfer-candidates/` area owned by the current operation and are cleaned up afterwards; they are not a second valid task record, and no journal service exists beside the task document.
- Other logical `task.md` records inside a task directory must each be authorized via `include_tasks`; path nesting is not ownership.
- Unknown or conflicting blocked history requires an explicit user phase choice; no ingress is fabricated and a blocked task never returns directly to done.
- Retries reconcile against recorded state and events instead of appending duplicate completion or release events.
- This task-state library does not itself perform host routing, identity creation or legacy migration. See the separate P1-18/P1-19 and migration sections for those operations; a task-state check is not release or real-host proof.

## Routing and Handoff Helpers (P1-18)

`scripts/sbtd_task_routing.py` and `scripts/sbtd_handoff.py` extend the same host-native library; they register no global CLI, daemon, journal, scheduler, or `onboard.py` subcommand and reuse the `TaskStore` parsing, protection checks and atomic writes instead of duplicating them.

`TaskRouter(store).route(RouteRequest(...))` maps only facts the host already made explicit to a deterministic `RouteDecision(status, mode, persisted, task, reason, candidates)`:

- `RouteRequest` carries `intent` (`new` / `continue` / `question`), optional `task_id`, `explicit_mode`, `read_only`, `confirmed`, `body`, `mode_note`, an optional `ModeRecommendation(mode, reason, risk_id)`, its `recommendation_response` (`accept` / `keep`) and the `refusal_reason`. The router never classifies natural language or infers intent.
- `continue` resolves exactly one task via `recovery_candidates` before any mode decision: multiple or missing candidates return `needs-task-choice` with the candidate IDs; an unresolved recorded mode returns `needs-mode-choice`; a branch mismatch returns `needs-branch-choice` (correct worktree, explicit `rebind`, or read-only). A task's valid record outranks any old handoff.
- A recommendation for a different mode first returns `needs-mode-decision` without writing or executing; `accept` applies the recommended mode, `keep` requires the user's refusal reason and records the refusal in a structured `mode_note` deduplicated by risk identity, so an unchanged risk is not re-prompted.
- Read-only requests, read-only stores and pure `question` intent return `ready` with the session-only choice and write nothing. A confirmed save that fails returns `persistence-failed`: the session choice stands, the old mode is not restored, and recovery is not claimed reliable. Without confirmation a changed choice returns `needs-persistence-confirmation`.
- A writable `new` request without a task ID returns `needs-task-choice` before asking to persist. Accepted recommendations retain their reason and risk identity in `mode_note`; ordinary free-text notes remain valid. Repeating an already persisted `(mode, user source, note)` choice returns `ready` without reconfirming or rewriting.

`HandoffStore(tasks)` persists continuation snapshots under the protected `docs/handoffs/` only:

- `HandoffPolicy(task_opt_out=False, session_opt_out=False)` carries two independently latched opt-outs; session opt-out is reported first and manual save bypasses neither read-only nor confirmation/redaction checks. `save(task_id, content=..., trigger=..., policy=..., confirmed=False, redaction_confirmed=False)` returns `HandoffResult(status, persisted, path=None, snapshot=None, reason=None)`. Statuses remain `suppressed`, `conversation-only`, `branch-conflict`, `unprotected`, `unchanged`, `pending-confirmation`, `needs-redaction` and `saved`; their full conditions are in `templates/skills/sbtd-task/references/handoff.md`. Deduplication compares only the latest snapshot for the task, excluding `created_at`; older matching history does not suppress a new context.
- `protect(confirmed=False)` returns True when it appends the root-anchored `/docs/handoffs/` rule and False when already protected; missing confirmation, read-only scope, tracked state, or hiding unknown existing data raises `TaskStateError`. Non-Git rules retain literal leading spaces and use the last exact relevant positive/negative rule; uncertain patterns do not prove protection. The helper never initializes Git or overwrites foreign files.
- New file names are `docs/handoffs/{YYYY_mm_dd}-<sha256>.md`, with a fixed-length lowercase SHA-256 digest of the UTF-8 full task ID. Existing reversible full-ID hex names stay readable without renaming. Filename ownership is checked against the full `task_id`; the filename alone is never authority. Snapshot fields remain `schema_version`, `task_id`, `task_path`, `task_status`, `workflow_mode`, `mode_source`, `mode_note`, `project_root`, `branch`, `head` (null for unborn HEAD / non-Git), `created_at`, `content`, `policy`, and `redaction`. Content requires `goal` / `next_action` / `limitations` strings and `decisions` / `completed` / `remaining` / `changed_files` / `verification` / `do_not_repeat` string lists, plus optional JSON-compatible `presentation`; unknown keys are rejected.
- `load(relative_path)` requires the closed schema version 1, a filename key matching the task ID's SHA-256 or legacy reversible hex, and the current `project_root`. Malformed, unowned or foreign files raise `TaskStateError`. Snapshots of any age can be explicitly loaded without changing the task. `reminders(now=None)` returns snapshots at most seven days old, latest per task, for matching root/branch and unfinished tasks; malformed or foreign files are skipped and each returned dict adds its `path`. No automatic session-start capability is claimed.

Whether the Agent truly recommends first and pauses, invokes grill/DDD, or executes a mode's full method remains owned by the Skill rules and real-host proof, not by these return values. Platform, host-wiring and migration acceptance require their own selected-version evidence. The library alone does not prove automatic session-start restoration.

## Developer Identity (P1-19)

`scripts/sbtd_identity.py` implements the lessons identity chain as a host-native library; it registers no global CLI, daemon, initializer, or identity database, and reuses `TaskStore` containment, protection and atomic writes instead of duplicating them.

`DeveloperStore(root, read_only=False)` operations, each returning a frozen `IdentityResult(status, name, source, path, first_write_eligible, topology, reason, needs_protection, completed_steps)` (exportable via `dataclasses.asdict`):

- `resolve()` — read-only. A valid local `.sbtd/developer` (UTF-8, one unambiguous `name=` line whose value matches `^[a-z0-9]+$` verbatim) returns `ready` with `source="local"` and no Git call. Only genuine local absence triggers topology verification. The default `operator` policy uses Git's real toplevel, absolute git-dir/common-dir and NUL-separated worktree registry. The `bounded` policy verifies the selected checkout directly from held metadata: a linked checkout must point to its registration under the main `.git/worktrees/`, and that registration must point back to the selected checkout and agree with the common directory. It does not run repository discovery against a live checkout or create a temporary repository. Unsupported layouts and unverifiable metadata return `blocked`, not permission to create an identity. On verified inheritance the result is `source="main-worktree"`; the identity is not copied. Abnormal identity files or unsafe identity parents are conflicts, never absence. A verified absent chain returns `needs-name` with `first_write_eligible=True`.
- `plan(name)` — read-only. The same existing identity returns `unchanged`; a different existing identity returns `conflict`; a verified missing target returns `planned`, with `needs_protection` reporting whether the narrow `/.sbtd/` ignore rule is still missing. It downloads nothing, writes nothing and creates no task or spec.
- `ensure(name, confirmed=False, protect=False)` — writes only from a `planned` result: without confirmation it returns `needs-confirmation`; when the required ignore rule is missing and `protect` was not explicitly allowed it returns `needs-protection` (the presence of a name never implies protection authorization). Creation rechecks the chain, writes only `name=<name>\n` non-overwriting, and re-reads before reporting `created`; a concurrent winner is preserved, a same-name retry is `unchanged`, and any failure returns `failed` with the honest `completed_steps`.

`onboard.py` consumes identity only through an explicit `--developer <name>` (validated by the same `validate_developer_name`, accepted at most once):

- `check` / `plan --developer` stay read-only and add a `developerPlan` object to the single JSON document: `requestedName`, aggregate `status`, `reason`, and a `projects` list whose entries carry `projectRoot`, `requestedName`, `status`, `name`, `source` (`local` / `main-worktree` / null), `target` (the `.sbtd/developer` path), `topology`, `needsProtection`, `reason` and `completedSteps`. A conflict, blocked or needs-* aggregate, or an empty project scope, exits 2 — the name is never defaulted to cwd or HOME.
- `init` / `reset` / `init-projects` apply the name only to the explicitly listed projects together with `--yes`; the full-batch identity plan is checked before any global or project mutation, so an existing conflict is refused before side effects rather than after another project was written. A `planned` entry that still needs protection goes through the existing confirmed scaffold ignore flow first, then `ensure(confirmed=True)` re-verifies; identity ensure never replaces the whole initialization flow nor rewrites `TaskStore` protection. A post-write identity failure exits nonzero with the single JSON document preserving partial results. A same-name inherited main identity is `unchanged` with no local copy.
  Only an original plan entry with `needsProtection=true` forwards protection authorization to `ensure(protect=True)` after the user confirms that listed initialization scope. This lets a verified non-Git project complete the existing narrow final-root-rule safeguard; an unplanned new protection need remains unauthorized. The helper never initializes Git or broadens the project list.
- Once identity initialization follows completed scaffold writes, JSON retains their actual `operationResults`. Identity failure also reports post-write `sbtdProjectSetup`, `developerPlan`, backups and unverified checks in that same document; it does not imply rollback. A project root becoming unavailable is a per-project `blocked` preflight or `failed` write result, preserving earlier projects' completed results instead of aborting with a traceback.
- Text-mode writes print the final developer result as well as preflight. Identity outcomes `conflict`, `blocked`, and `needs-*` exit 2; actual `failed` outcomes exit 5. Completed writes remain reported for either category.
- Without `--developer` nothing changes: no command creates, repairs or requires an identity, and `reset` preserves any existing file.

Ordinary resolve/plan/check/global installation never reads `.trellis/.developer`; authorized legacy identity migration remains separately gated and is not performed by this helper alone. The root installers forward the implemented public flags without adding a developer-specific option. Use the selected version's native-platform, integration and release evidence rather than inferring acceptance from the identity API.

## Migration Runtime

Use `migration --phase plan|apply|verify|reconcile|cleanup` for a migration batch, `recovery --phase plan|apply` for batch recovery, or `cleanup-legacy --phase plan|apply|rollback` for standalone cleanup. Batch cleanup requires its verified `verification_id`; recovery and standalone cleanup require their own sealed `plan_id`. A release tag is not deployment or cleanup consent.

### Authorized preparation and plan

- Resolve the actual selected project roots, whole shared HOME/host batch, custodian and private storage explicitly. Never infer authorization from a valid checksum or a sample label.
- Prepare an existing owner-private vault outside every selected project. Publication decisions and approved candidates must already exist inside that vault; plan never creates them. POSIX owner/mode and Windows ACL checks are separate; unproven privacy, links, aliases or unknown types block.
- `routing-approvals` is a separate private record for an already approved AGENTS.md candidate. The record must include an Ed25519 signature over its canonical `schema_version` and `items`. Apply and plan verify that signature with `assets/routing-approval.pub` from the installed package, resolved from the installed script path. The public key is not read from the manifest or from a caller path. Plan may sign an existing approval file only when given `--routing-approval-key`; that key must stay outside the vault and selected projects, its path is not sealed, and a key that does not match the installed public key is rejected before the signature is written. Apply does not read a private key. The caller must still pass `--routing-approvals`; its SHA must match the sealed record, and the operation set is rebuilt from that file. A caller who points that path at an attacker file fails signature verification before write. Without that file, apply requires explicit `--no-routing-approvals` and refuses pause-block append or management-block deletion on `AGENTS.md`. Omitting both is not "no approval".
- Characterized legacy **data** versions are Trellis `0.6.15` and `0.6.17`; unknown or unproven versions still reject, without editing the original stamp. This does not widen the separately pinned vendor-uninstall CLI version. Generated runtime files remain in the private-preserved legacy tree until later cleanup. Unknown ownership or customized/mixed shared configuration blocks for reconciliation; a mutable legacy hash alone cannot authorize deleting foreign entries. Old configuration pins are compatibility facts, not a latest-version update target.
- Gitignored paths under `.trellis` that sit outside the known layout are incidental. Plan does not require approval for them, but the directory snapshot still contains them, so later cleanup removes them together with the rest of `.trellis` through the vendor uninstall. `tasks`, `spec` and `lessons` stay in the approval closure even when gitignore matches them. A path outside that layout that git does not ignore stops the plan and is listed for an explicit decision; plan does not delete it.
- For the characterized 0.6.15 metadata shape only, hash entries under `.trellis/lessons/`, `.trellis/.runtime/` or `.trellis/.DS_Store` are recorded-byte claims, **not generated ownership**. Their original metadata and full inventory remain bound; they neither authorize individual removals nor exempt user content from publication/private-preservation approval. The existing 0.6.17 metadata restrictions, safe-path checks, generated-file drift checks and shared-configuration pins remain unchanged. A revalidation resolves version and metadata from the sealed inventory, including retained originals after legacy retirement.
- A stale generated-file digest may additionally match a reviewed official-template pin in the installed `assets/migration-legacy-ownership.json`, for that exact relative path and normalized content only. Each pin records its package version, source member/rendering and release integrity; it does not authorize a different path, extra user content or shared-config ownership. Runtime validation is offline, preserves the original `.version` / `.template-hashes.json`, and rechecks the same content policy against sealed/retained originals. Template release versions are distinct from the accepted legacy data layouts and vendor-uninstall CLI pin.
- Mixed project `AGENTS.md` is never included in that generated-file recognition. Only the existing signature-verified routing replacement, bound to the actual file before-state and exact private candidate, can supersede its stale whole-file template digest. Missing/invalid approval or drift still rejects. Preserve applicable project rules in the reviewed candidate; replacing retired tool routing is not permission to overwrite unrelated rules.
  Migration deployment must preserve the exact project-rule body from that verified approval. Remove only the exact native maintenance-pause prefix and its separator. Do not render a managed fence and do not replace the approved body with the generic project template. Provenance, preflight, retries, verification and recovery must agree. Merely starting with the pause text is not approval. Ordinary explicitly template-installing init and projects without an approved replacement retain their existing behavior; no-touch AGENTS remain untouched.
- Retained-original validation also preserves Git's ignore boundary: checksum-bound retained `.gitignore` rules cover recorded binary caches, unrecorded generated caches and ignored incidental paths; tracked files and required task/spec/lesson publication stay protected. An excluded ancestor directory cannot be re-included by a descendant negation, while a genuinely effective negation still rejects unapproved content. Missing Git/rule proof does not authorize a live-only ignore fallback, and coherently re-sealing a manifest does not prove foreign generated bytes.
  To preserve the entire Git hierarchy, retained checks may build an automatically removed owner-private temporary tree containing only ignore rules, using the real repository's Git metadata in read-only mode. They do not copy task payloads, initialize/register a Git repository/worktree, write the real index, or change the project or vault.
- A project with no proven legacy host may seal `platforms: []` only when the known project host roots are genuinely absent. Presence/type probes do not read an unowned host directory's contents. A newly appearing host root before apply rejects rather than reusing the old absence assumption. Empty platforms do not waive recorded root-marker operations, identity/protection operations or their approval gates; dropping a required marker operation from a re-sealed manifest still rejects. No platform files or registrations are synthesized.
- An already aligned root `AGENTS.md` may be retained without a replacement or signature only when it is byte-identical to the executing package's project template and is bound as unchanged evidence in the manifest. No AGENTS removal/copy operation is created. Every later phase revalidates that proof; a customized or drifted document is not covered by this exception, and old ownership metadata is never rewritten.
  This zero-write requirement also applies to declared deployment and successor/followup batches: preserve and re-prove the same target/current-template evidence and omit only the AGENTS configuration operation. Do not build a graph and do not append a historical fence. It does not exempt a later custom edit.
- Legacy files below `tasks/` that have no owning ancestor `task.json` are historical documents, not inferred tasks. Explicit file publications map them to `docs/legacy-archive/tasks/<the exact suffix below legacy tasks>`, preserving names as opaque history rather than claiming dates/status/identity. Every file needs exact source/candidate coverage and the existing privacy/link checks; actual task attachments cannot be diverted through this route.

#### Legacy compatibility acceptance

本仓库不生成 `.feature`；以下中文场景配合既有公开 API／CLI unittest 作为兼容性行为规格。`cancelled` 是取消终止，不是成功完成；只读 plan、真实确认、完整私有原件与当前状态绑定的门不因兼容输入扩大而省略。

| 场景 | Given / When / Then | 验证边界 |
|---|---|---|
| 取消不冒充完成 | Given 未终止任务及明确取消理由；When 用户确认取消；Then 状态为 cancelled、completed_at 为 null，取消事件只追加一次 | TaskStore lifecycle |
| 终止仍保护子任务 | Given 父任务有未终止子任务；When 取消或归档父任务；Then 拒绝，不静默取消子任务；已取消子任务不作为未完成工作 | TaskStore parent/child |
| 取消历史可归档与重开 | Given 已取消任务；When 显式归档或重开；Then 保留取消事件，重开回 planned；归档只用已证明取消时间或 undated，不借 completed_at 或目录名制造时间 | TaskStore archive/reopen |
| 导入真实状态 | Given 旧 cancelled 或 blocked 状态及其原件；When 校验投影；Then 保留原状态、未知模式和时间，不改成 done、不损失 sidecar／私有真值 | Legacy task projection |
| 未知阻塞历史不能自动恢复 | Given 旧记录仅证明当前 blocked；When 续作恢复；Then 必须明确选择恢复阶段，不发明进入 blocked 前的阶段；矛盾理由／时间仍拒绝 | Legacy projection + TaskStore |
| 无宿主不是未知宿主 | Given 已知旧数据但没有已配置平台，且相关宿主路径确实不存在；When 计划迁移；Then platforms 为空、不生成虚构宿主操作；存在未认领或异常宿主路径时仍拒绝 | Migration plan |
| 旧元数据不能认领用户内容 | Given 受支持旧版本的元数据提及 lessons／runtime／杂项；When 计划与复验；Then 原元数据保留，用户内容不变成受管生成文件，必要发布／保全覆盖仍需审批；逃逸路径、未知版本及不明共享配置拒绝 | Migration plan and operation validation |
| 兼容不等于授权 | Given 格式兼容但批准缺失、候选漂移或源改变；When plan/apply/recovery；Then 非零拒绝并保留原件，不用重试或版本兼容绕过 | Native CLI / migration lifecycle |
| 脱敏不能由派生字段反向泄露 | Given 理由或取消／暂停时间已按 JSON pointer 脱敏；When 校验 task.md；Then 理由使用固定脱敏说明、事件时间为 unknown、取消归档为 undated，拒绝原值回填；原件只留私有保全 | Legacy projection privacy regressions |
| 新一轮阻塞不继承已取消阶段 | Given blocked→cancelled→reopen；When 再进入工作阶段并阻塞／恢复；Then 恢复到本轮真实阶段，不复用上一轮 ingress | TaskStore repeated block lifecycle |
| 取消不能冒充恢复重试 | Given 最后事件是 blocked→cancelled；When 调用 resume；Then 拒绝且原件字节不变；只有 blocked→当前 planned/in-progress/checking 的真实恢复事件可幂等返回 | TaskStore resume |
| 已知时间矛盾不能被脱敏掩盖 | Given 已证明的取消／暂停时间早于已证明的创建时间；When 校验旧任务；Then 拒绝投影，不通过脱敏或改成 unknown 修复原始矛盾 | Legacy projection chronology |
| 精确官方模板不依赖过期登记 | Given 登记 hash 过期但实际内容命中同路径已审核发行钉；When plan 与原件复验；Then 接受识别且不改旧元数据；额外改字节、换路径或未知模板拒绝 | Public migration plan / revalidation |
| 混合规则只能明确批准替换 | Given AGENTS 含项目规则且登记 hash 过期；When 用户提交已有签名机制批准的精确前态和候选；Then 按批准替换识别，不把整份文档认领为生成资产；缺签名或任一漂移仍拒绝 | Signed routing approval / apply / recovery |
| 已对齐规则保持不动 | Given 项目 AGENTS 与执行包的项目模板逐字相同；When 计划与后续复验；Then 封存并验证 unchanged 证据，不签名、不覆盖；自定义或漂移内容仍拒绝 | Native plan / apply / replay |
| 仅文档历史不伪造任务 | Given 历史目录只有文档、无所属 task.json；When 明确批准逐文件归档；Then 保留源相对结构及完整内容，不补 task 身份／状态／日期，遗漏、重复或伪装真实任务附件仍拒绝 | Native publication / inventory |
| 历史分支交接不改现场 | Given 历史任务分支不同于迁移 checkout；When 导入真实交接；Then 保留旧分支、标明当前 HEAD 的迁移取证语义与后续明确恢复要求，不 checkout、不自动 rebind/select | Migration handoff / TaskStore |
| 批准正文跨部署保真 | Given 已验签的项目规则候选含项目专属约束；When apply后部署、重试或恢复；Then 正文除精确维护前缀外保留，不追加受管围栏；未批准文字不能借暂停前缀获得此例外 | Native migration deployment / retry / recovery |

#### Canonical legacy task candidates

The v2 candidate validator binds mapped state to the preserved `task.json`, rather than accepting prose as machine evidence. Unknown old fields stay in `legacy-task.json` (or the private original); they must not become current frontmatter extensions. Independently validated current fields are regenerated, not copied from coincidentally named old fields.

- Unproven mode is `workflow_mode: null`, `mode_source: migration-unknown`, and `mode_note: legacy Trellis task without mode proof`.
- A proven completed legacy task has one `unknown -> done` event. Its reason is exactly `legacy completion fact`, evidence exactly `legacy task.json status`, and time is the provable completion timestamp or `unknown`. Extra narrative belongs outside that authoritative event.
- A cancelled legacy task stays `cancelled`, keeps `completed_at: null`, and records exactly one `unknown -> cancelled` fact with reason `legacy cancellation fact` and evidence `legacy task.json status`. Only a valid full RFC3339 `cancelledAt` supplies an event time and archive quarter; a missing/date-only value gives an `unknown` event and `undated` archive, retaining the original day privately/in the sidecar. Do not derive a date from the archive folder or add a fabricated completion.
- A blocked legacy task stays `blocked`. Its `blocked_reason` comes from a nonblank source `blocked_reason` or `meta.suspension.reason`; conflicting or malformed declarations reject the projection. When neither was recorded, the canonical text is `legacy task.json status=blocked; reason not recorded`, describing missing evidence rather than inventing a cause. Exactly one `unknown -> blocked` fact uses reason `legacy blocked fact`, evidence `legacy task.json status` and the proven full `meta.suspension.since` timestamp or `unknown`. This first historical fact is not a normal blocked ingress; recovery still requires the user's explicit prior-phase choice. Archived blocked records remain rejected.
- Publication redaction applies to these newly derived optional details too: if a supplied blocker reason is covered by a redacted JSON pointer (including an ancestor or root-private snapshot), `blocked_reason` must be `legacy task.json status=blocked; reason redacted`, not the private value. Redacted `cancelledAt` / `meta.suspension.since` yields an `unknown` fact time; cancelled archive placement follows that published fact, hence `undated`. This does not relax source validation: malformed/conflicting reasons or a proven cancellation/suspension timestamp before proven creation still reject, even when hidden. Existing core identity/status/frontmatter provenance rules remain unchanged.
- A date-only `createdAt` remains an unknown instant, but is a recorded calendar-day boundary: a cancellation/suspension timestamp with an earlier recorded date is rejected for reconciliation. The same recorded day remains allowed; no midnight, timezone or creation instant is invented.
- The task body has exactly one top-level `sbtd-legacy-time-provenance` fenced JSON block. Include exactly the timestamp fields whose current frontmatter value is null, using the following fixed source/status values; omit a field when its timestamp is provable. These labels refer to preserved source facts, not public JSON pointers: they remain truthful when the shared sidecar is redacted or root-private.

```sbtd-legacy-time-provenance
{
  "created_at": {"source": "legacy task.json: createdAt (sidecar or private original)", "status": "unproven"},
  "updated_at": {"source": "legacy task.json: no recorded update time", "status": "unproven"},
  "completed_at": {"source": "legacy task.json: completedAt (sidecar or private original)", "status": "unproven"}
}
```

Candidates prepared under the earlier permissive grammar must be regenerated in the private preparation area and reapproved; do not rewrite an already sealed manifest or its approved bytes. Historical archive positions map to the proven quarter or `undated`; an ordinary completed task is not automatically archived. Local Markdown links/images must resolve to approved publication targets; escaping paths, local file URLs and unsafe schemes are rejected.

**Link-policy boundary:** reject any Windows drive prefix (`C:secret.md`, `C:/secret.md`, or `C:\secret.md`, including percent-encoded spellings) before treating a URI scheme as external. Ordinary project-relative links still need an approved target. Other protocols keep the existing markdown-it safety policy: this is not HTTPS-only and does not ban every data URI; HTTP, mailto and parser-approved image data URIs remain supported, while unsafe destinations remain rejected. Validation never fetches the link.

**Exit-policy boundary:** a rejected link remains a pre-publication `target-conflict` (the CLI reports blocked/2). This repair does not change execution-phase status aggregation, preservation failures or partial-receipt semantics. Any broader 2/3/5 reclassification must separately define preflight refusals versus failures after writes and update the matching status/retry contracts; it is not bundled with this path fix.

**Private continuation handoffs (PLAN-008):** the fixed legacy format is `.trellis/.runtime/sessions/*.json` with `current_task`; nonempty old `.current-task` path lines and unknown session shapes require reconciliation. Workspace journals remain complete private originals. If journals exist, every unfinished migrated task needs its own explicitly approved handoff; session-only context requires the referenced unfinished tasks. Multiple tasks are preserved separately, never auto-selected.

Prepare each reviewed, redacted summary in the private vault using the existing `HandoffStore` Markdown snapshot format. Its publication item uses `decision: redact`, `required: true`, binds every original journal/session file in `sources`, and targets `docs/handoffs/{YYYY_mm_dd}-<sha256-of-task-id>.md`. Match the migrated task's identity/path/state/mode/branch and the planned HEAD; supply a nonblank goal, remaining work and next action. Approval covers the exact candidate bytes and source snapshots. The planner generates neither summaries nor approvals. Raw journals, private hashes and session metadata remain in the private backup rather than shared task records.

Historical branch bindings may differ from the migration checkout only with explicit deferred-recovery provenance in the handoff. Preserve the source task's branch verbatim and bind the observed migration HEAD without claiming it is the old branch's HEAD. The handoff must make the mismatch and need for a later explicit recovery/rebinding decision clear; import does not check out a branch, activate a task, or relax normal TaskStore/HandoffStore write gates.

Plan is read-only. Apply uses existing ignore protection and copy operations; retry, verify, cleanup and recovery retain their bound-original and candidate checks. Missing approval, stale/foreign task references, unknown runtime content without a private-only decision, changed candidates or tracked handoff storage block. An explicit private-only item can skip one whole legacy task folder or preserve spec files without publication or a handoff; lessons still need a share/redact projection, and a missing or partial skip still blocks. A session pointer to that complete skip is allowed. Unknown, external, or partial-skip pointers still block. A handoff can be loaded through `HandoffStore` after apply, but does not set active-task or choose a mode for an unproven legacy task.

Command shapes below require actual authorized values in place of angle-bracket arguments:

```text
python <installed-onboard.py> migration --phase plan --projects-root <comma-separated-absolute-roots> --backup-root <external-private-vault> --custodian <actual-label> [--publication-decisions <private-file>] [--routing-approvals <private-file>] [--routing-approval-key <private-key-outside-vault>] [--successor-manifest <private-manifest-file> --successor-apply-receipt <complete-private-receipt> --deployment-mode init|init-projects] --json
python <installed-onboard.py> migration --phase apply --manifest <private-manifest-file> [--apply-receipt <prior-private-receipt>] (--routing-approvals <private-file> | --no-routing-approvals) --yes --json
python <installed-onboard.py> migration --phase verify --manifest <private-manifest-file> --apply-receipt <complete-private-receipt> --deployment-evidence <private-deployment-file> [--post-write-attestation <private-file>] [--previous-deployment-evidence <immediate-prior-private-receipt> ...] --json
python <installed-onboard.py> migration --phase reconcile --manifest <private-manifest-file> --apply-receipt <complete-private-receipt> --missing-deployment-evidence <absent-private-path> --deployment-evidence-out <new-private-path> --yes --json
python <installed-onboard.py> migration --phase cleanup --manifest <private-manifest-file> --apply-receipt <complete-private-receipt> --deployment-evidence <private-deployment-file> --verification <private-verification-file> [--cleanup-receipt <prior-private-cleanup-receipt>] --confirm-cleanup <current-verification-id> --json
python <installed-onboard.py> recovery --phase plan --manifest <private-manifest-file> [--apply-receipt <partial-apply-receipt>] [--deployment-evidence <partial-deployment-evidence>] [--cleanup-receipt <partial-cleanup-receipt>] [--projects-root <comma-separated-absolute-roots>] --json
python <installed-onboard.py> recovery --phase apply --plan <private-recovery-plan-file> [--recovery-receipt <prior-private-recovery-receipt>] --confirm-recovery <current-plan-id> --json
python <installed-onboard.py> cleanup-legacy --phase plan --projects-root <comma-separated-absolute-roots> --backup-root <existing-private-directory> [--global-skills-dir <skills-root>] [--retirement-evidence <descriptor-in-private-vault>] --json
python <installed-onboard.py> cleanup-legacy --phase apply --plan <private-cleanup-plan-file> [--cleanup-receipt <prior-private-cleanup-receipt>] --confirm-cleanup <current-plan-id> --json
python <installed-onboard.py> cleanup-legacy --phase rollback --plan <private-cleanup-plan-file> --cleanup-receipt <matching-private-apply-receipt> --confirm-cleanup <current-plan-id> --json
```

`--post-write-attestation` is verify-only. The detached private record has `schema_version: 1`, `purpose: post-write-mode`, `deployment_id` and `attestations`. Each `signed-attestation` entry binds the deployment and resource IDs, `after`, four octal mode digits and the issuer's signed `observed_at` within the original execution window. Verify uses the existing trusted issuer; this is not a timestamp service, a signer, a new trust key, or a substitute for the signed runtime hop. Do not mint permissions after the fact. Undated or untrusted observations do not establish the historical mode. Verification never rewrites the original receipt or grants cleanup, deployment or repair authority.

If the final deployment carried an earlier successful write, repeat `--previous-deployment-evidence` once per prior receipt, newest to oldest, back to the **first attempt**. The signed observation must match the actual write attempt; do not reissue it for a retry. Without the verified chain, that resource's mode remains unverified; independent drift and other resources are still reported. A first-attempt write needs no prior receipt.

Historical mode attestations apply only to POSIX mode bits. They do not establish Windows owner, group or DACL history. Native Windows ACL checks during a newly confirmed retirement are a separate contract.


Each command returns one envelope. Subsequent file arguments require the corresponding bare subobject: `response.migration.manifest`, `response.migration.apply_receipt`, `response.migration.verification`, `response.migration.cleanup_receipt`, `response.recovery.plan`, `response.recovery.receipt`, or `response.cleanup_legacy.plan` / `response.cleanup_legacy.receipt`; reconcile returns the bare `response.migration.deployment_evidence` document plus its absolute `deployment_evidence_path`; the whole response envelope is not a manifest/receipt/plan. Store output only in the authorized private location. Explicit caller-side saving does not make plan/verify writable.

A successor deployment batch repairs a completed batch whose sealed plan carries no deployment declaration: pass `--successor-manifest` and `--successor-apply-receipt` as a pair (no directory discovery; each stays in its own private directory — the manifest directory and the backup vault are separate private areas) together with an explicit `--deployment-mode`. The predecessor must have `deployment: null`, no successor binding of its own, and a fully successful apply receipt. The planner re-verifies the bound documents, the exact root set, vault and custodian, and re-measures every completed apply outcome and every carried cleanup target; any drift blocks instead of relaxing the pre-state. The sealed successor manifest carries only the pending legacy/skill retirements plus the deployment closure, inherits the predecessor retention verbatim, embeds the predecessor's succeeded apply results under `payload.successor` alongside `manifest_ref`/`apply_receipt_ref` content-hash references to the real predecessor files — those two files must not be moved or rewritten for the lifetime of the successor chain — and lets deployment `before_requirement` reference them across manifests. Every consumer (apply/deploy/verify/cleanup) re-loads the referenced predecessor documents and rejects altered embedded results, a reduced carried cleanup set, or drifted completed outcomes. Apply, verify, cleanup and recovery consume the chain through the ordinary bound documents with no new flags. Successor inputs are mutually exclusive with `--publication-decisions` and the routing-approval options.

### OMP follow-up deployment

Use a followup batch only after a Codex predecessor has completed apply, deployment, verified verification and cleanup. This is a separate path from a successor batch; successor-of-successor stays rejected. The predecessor may be an original or successor batch, not another followup. All five files must be supplied together; do not discover them by scanning directories:

```text
python <installed-onboard.py> migration --phase plan --projects-root <same-absolute-roots> --backup-root <same-private-vault> --custodian <same-label> --followup-manifest <predecessor-manifest> --followup-apply-receipt <predecessor-apply> --followup-deployment-evidence <predecessor-deployment> --followup-verification <predecessor-verified-record> --followup-cleanup-receipt <predecessor-cleanup> --deployment-mode init --deployment-platform omp --json
```

Followup inputs are plan-only, mutually exclusive with successor/publication/routing approval inputs, and reject hooks. The manifest seals five immutable file references and their IDs under `payload.followup`; preserve those files in their private locations for the entire followup lifetime. Every consumer rechecks their bindings, success states, retained backups and non-overwritten outcomes. Project roots, platforms, vault, custodian and retention are inherited; Git revision is observed again. Missing ignore protection blocks instead of adding a data-migration operation.

When a separately confirmed standalone retirement changed a registration after the signed predecessor completed, pass **both** `--followup-retirement-plan` and `--followup-retirement-receipt` to the followup plan. These are the private `cleanup-legacy` plan and its completed apply receipt, not the migration-batch `--followup-cleanup-receipt`. Supply the same explicitly selected predecessor manifest and deployment evidence bound by the retirement. Keep the referenced originals, journal and receipts in the selected private vault. The binding explains only the proven transition of that resource; missing, partial, rolled-back, unrelated or drifted evidence does not authorize continuation. It neither changes the historical D7 result nor authorizes a new write. Review and confirm the newly sealed deployment separately.

Before applying the standalone cleanup, check its saved candidates. Each proposed retirement must be a direct `kind: graft-retire` candidate for a predecessor target. A retirement embedded in an ordinary MCP cleanup candidate is not eligible. Stop before apply in that case: a completed mixed edit cannot later be converted into the direct retirement evidence required by followup.

Confirmed followup recovery holds that cleanup plan's rollback lock through the inverse writes and receipt save. A competing rollback is refused, not treated as fresh evidence.

Review the followup's declared project rules, global rules and Skills before authorizing deployment. It does not install OMP MCP servers. An older managed installation can be replaced only when its target and current state are proven by successful predecessor results. Foreign project rules remain untouched. The new batch seals concrete before-states, empty project sources and no apply or legacy-cleanup operations. Historical predecessor sources need not equal the new templates.

A sealed followup that still contains `build-graft` or `configure-graft` fails closed as `unsupported-in-rc.3` and must be regenerated. Do not execute it. Directory upgrades pass their verified retained backup to the existing replacement primitive so recovery can restore the older installation. Deployment evidence output cannot overlap predecessor/ancestor documents, source or stage backups, publication candidates, report artifacts or other sealed inputs; a new file inside a protected directory is also an overlap. A disjoint sibling evidence directory within the private vault remains allowed.

Save the manifest privately, explicitly apply it with `--no-routing-approvals`, then use the migration `init` context and verify its evidence. Recovery restores only this followup's proven writes to their before-states. It does not undo predecessor cleanup, reactivate Trellis, delete backups or establish host-session acceptance.

### Apply, retry and verification

Apply first checks the complete batch and current runtime/input bindings, retains full original bytes and empty directories, then installs only approved projections and required local protection. Legacy identity is explicitly extracted into a genuinely missing current identity; ordinary identity lookup is unchanged. Proven owned Codex and existing OMP global routers receive the maintenance pause, with one shared result and full declared dependent-project closure. An absent OMP root is not created. The existence check classifies only that root and does not walk its children. Every path component, including parents, is checked without following links. A link, file, or special entry on that path is rejected. Unrelated links inside the directory are not an existence failure and are not modified.

Successful or handled partial applies atomically save a new `apply-<apply_id>.json` beside the manifest before returning its copy. Retry must explicitly supply that receipt; completed unchanged resources and their original backups are preserved, only legal unfinished work resumes, and unattempted shared operations cannot be reported as observed. There is no implicit receipt discovery, cross-resource transaction, guessed rollback, or deletion of old data. If receipt persistence or preservation fails, stop and retain all private artifacts; do not retry from guessed state.

Verify requires successful apply, bound deployment evidence, and the private reports that support that deployment. It rechecks their digests, scope and provenance; it never deploys or reruns smoke. For a valid reconciliation, `verification.payload.acceptance_basis` is `current-state`. Ordinary executed evidence has no such marker. The check also revalidates originals, retained resources, approved publications, and cleanup candidates. A proven `after=absent` is not a missing published asset.

Bound rc.3 deployments require a `sbtd-onboard-cli-smoke-2` record and same-stem summary. The record binds the actual invocation, trusted interpreter image, runtime, manifest/apply IDs and raw SHA-256 digests, project revision, successful exit and a digest of its closed projection. Verification never executes or hashes an arbitrary executable path from a report. `sbtd-onboard-cli-smoke-1` is accepted only for unbound CLI checks. This is local deployment evidence, not business API acceptance. Published rc.2 native API envelopes retain their own non-mock runner, captured output, scope and integer exit checks. First-deployment reports must fall inside the attempt window; retry evidence must belong to the same bound apply epoch.

When a producer declares native API or auxiliary reports, verify those reports according to their declared roles. Auxiliary reports use native evidence v2 and a supported `junit-xml-v1` or `playwright-json-v1` report with a uniquely matched passing case carrying the source-locator digest. Source locators must match the enclosing repository, ref and commit; untyped reports fail closed. An auxiliary report cannot substitute for a declared genuine API call. The fresh rc.3 local `check-projects` smoke described above does **not** require a separate native API run. A state-consistent batch report may be shared by several projects; conflicting states or ancestor/descendant report paths remain invalid.

`tool_versions` binds installed migration source/assets, declared dependency versions and Python. A historical manifest may also record a graft pin. That field is not proof a process ran, and it does not make every rc.2 deployment verifiable without the old evidence. New plans do not select a Graft target. A consumer may accept one predecessor runtime only when its signed pairing verifies with `assets/runtime-lineage.pub`, the current `onboard` hash equals that successor, and the caller supplies the manifest's complete successful apply receipt. After callers validate the full evidence bindings, known deploy and cleanup outcomes supersede apply outcomes in that order; a bound recovery receipt then supplies the latest succeeded inverse state. Current targets must match that latest proven state and retained backups must still match. Unknown forward states are rejected, not replaced by an older apply state. A failed stage can have a known changed outcome: recognizing it does not permit ordinary partial-write retry; explicit recovery still requires its valid before backup and confirmed plan. An ordinary apply retry receives no later-stage evidence and still requires its own apply outcome.

A failed deployment may record the bytes found after an attempted write. That observation alone does not prove the deployment created those bytes. If publication was refused because somebody else created the file, leave it in place. Without positive publication evidence, preserve the failed receipt and originals for manual reconciliation; do not use the receipt to delete or replace the file.

The pairing file stays outside the runtime fingerprint; the public key and verification code stay inside it. An unlisted successor, bad signature, incomplete apply receipt or evidence mismatch remains fail-closed. This exception neither waives fresh-plan checks nor authorizes a new write. Consumer fixtures prove their stated boundaries, not real host deployment; Windows ACL execution and host deployment require their own environment proof. No valid hash or task status waives a missing required check.

### Current-state reconciliation of missing deployment evidence

Reconcile is the narrow repair for exactly one gap: apply completed successfully and the declared deployment resources were actually produced, but the cumulative deployment evidence was never saved (for example, the process was interrupted before its final evidence write). It never backfills or forges the missing historical receipt: it freshly observes the current state and saves one new, explicitly typed evidence document at a new path. If the historical evidence file exists, if the apply receipt is not complete and successful, or if any sealed input has drifted, reconcile rejects and the ordinary deploy/retry path remains the only route.

```text
python <installed-onboard.py> migration --phase reconcile --manifest <private-manifest-file> --apply-receipt <complete-private-receipt> --missing-deployment-evidence <absent-private-path> --deployment-evidence-out <new-private-path> --yes --json
```

- Consent is explicit: without `--yes`, reconcile blocks before any write. Both evidence paths must be absolute, physical and inside the original manifest's private directory; the missing path must genuinely not exist, and the output path must be new, non-overwriting and distinct from the missing path, the manifest, the apply receipt and every declared or protected resource. The missing historical path is never written.
- New evidence names also reserve case- and Unicode-equivalent spellings conservatively, even on case-sensitive filesystems; this publication guard does not change managed-resource identity. Originally absent backup slots must remain absent through the fresh checks and publication, and retry publication rechecks that the cited historical receipt has not appeared.
- Reconcile revalidates the exact original manifest and apply bytes (hash-bound), the sealed root/revision and closed declared resources, the installed policy and the signed runtime lineage, then re-derives every sealed deploy operation and re-measures current state. Every non-absent before-state must still match the deterministic original backup in the private vault; drift fails closed. It does not run a Graft CLI and does not accept caller-supplied old reports or resource results. A local deployment check, when the executing code performs one, is a trusted read-only `check-projects` plus a recheck of sealed targets. That check is not business API, host, or model acceptance. This section does not claim the check passed. Approved project-rule bodies, no-touch AGENTS and all apply/source backups keep their existing protections.
- Writes are limited to the fresh private evidence document at `--deployment-evidence-out`, and to a private local-check report only when that check actually runs and saves one. Reconcile never runs deployment execution, apply, cleanup or recovery paths and never changes task state; sealed manifest bytes, versions and runtime pins are never resealed or rewritten. A drifted or refused reconcile leaves no accepted evidence and does not create `api-report-graft-smoke-*`.
- The new document is ordinary `deployment_evidence` plus an explicit `payload.reconciliation` marker: `kind: current-state`, `historical_execution: unknown`, hash-bound references to the exact original manifest and apply bytes, the proven-absent missing-evidence path and the actual runtime versions. Its `started_at` / `finished_at` describe this observation window only — no historical exit code, success claim or old timestamp is invented. Each result's `before` is the sealed phase requirement proven by the retained original (or its planned absence); `after` is freshly measured current state. With the marker present, `succeeded` means the current postconditions were accepted, **not** that the original deployment process was observed to exit cleanly and **not** that any new target write occurred: current-state evidence is not prior process completion.
- Actual consumers recheck both cited source objects as safe files with matching digests; the pure JSON binder still reads no filesystem. The observer must match the manifest runtime or its signature-approved forward successor. New cross-runtime observations preserve the original signed object in `observer_lineage`, verified against the installed trusted public key even after the current pair file rotates. The evidence carries no trust key. Older records without this field retain only same-runtime or matching-current-pair acceptance; missing old authority is never reconstructed.
- The success envelope reports `phase=reconcile`, `status=reconciled`, a null `verification_id`, per-project reconciled status, and `migration.deployment_evidence` (bare document) with its absolute `deployment_evidence_path`; failure uses the existing sanitized blocked/failed envelope with an empty migration object. Reconciliation provenance is immutable through later cumulative retries — a retry cannot launder it back into executed origin — and later cleanup/recovery planning consumes genuine reconciled evidence coherently without re-demanding the old live after-states.
- Later verify, deployment retry, cleanup and recovery context checks also require the cited historical-evidence path to remain absent. If that file or any other object reappears there, the current-state proof is ambiguous and the consumer blocks; it never silently switches evidence or overwrites the reappeared object.
- Accepted plan/evidence outputs recheck direct and followup-ancestor provenance after processing; ordinary current receipts do not bypass a reconciled predecessor's source gate. Cleanup and recovery also recheck after preflight before resource writes. Late cleanup/recovery drift retains measured outcomes, completed recovery steps and protection references in non-success cumulative receipts. Deployment publication refusal retains `operationResults` and explicitly reports no usable receipt. Superseded historical target states are not replayed, and these checks do not promise a cross-process atomic snapshot.
- Current-state acceptance runs semantic/lineage checks before the final snapshot-only pass. Provenance validation supplies pinned references for a final refresh without re-parsing the ancestor chain; observed targets, originals, reports and source references are refreshed after expensive validation. Verify retains absent observations too and does not change previously failed/blocked outcomes into acceptance.
- Reconcile grants no installation, deployment-retry, cleanup or live-cutover authorization. Standard `verify` may accept the current state. Recovery cannot delete or overwrite a file solely because an observer found its bytes equal to the template. Without independent proof of the write, preserve the file and report that limit. This does not invalidate an independently proven write or waive any other recovery gate.

### Cleanup runtime

Batch `migration --phase cleanup` consumes its bound verification and confirmed `verification_id`. It never adds fresh targets to an immutable manifest. Standalone `cleanup-legacy --phase plan|apply|rollback` seals a fresh candidate set and requires confirmation of its `plan_id`. Rollback additionally requires the matching apply receipt. Neither ID establishes ownership on its own.

Retired Skill removal uses that same standalone command and private vault. The read-only report is [Retired Skills](#retired-skills). Batch cleanup does not add those names to an old manifest.

Batch cleanup does not redeploy. It may retain changed or absent deployment-discovery inputs only when a closed dependency check proves they do not influence cleanup: project-root identity, actual vendor footprints, all declared operation targets, ownership/source references and the backup scope remain protected. Both observations must be ordinary files or absent; new discovery paths, profile/tool binding changes, symlinks, unknown kinds and unproven dependencies still reject. Receipt-proven input changes keep their existing rules. Accepted unrelated observations are recorded as `deployment_only_inputs`, not as fresh deployment acceptance. Apply, deploy, reconcile, verify and recovery do not inherit this exception. Retained assets and root/branch/HEAD are rechecked at the last mutation gate and before acceptance publication.

After a verification whose `status` is `verified`, the Agent proactively offers cleanup: it displays the batch-sealed candidates from the verification's per-project `cleanup_candidates` and `shared_cleanup_candidates`, and runs `cleanup-legacy --phase plan` so the actual fresh candidate list is displayed as well — the combined confirmation happens only after both lists are shown, and items that were not detected are not listed. A user who declines is told that `sbtd cleanup`, `清理工作流` or the same explicit intent re-triggers the flow later. The trigger authorizes read-only detection and planning only; the explicit yes after the displayed scope authorizes execution, and one confirmation covers the displayed combined scope of batch-sealed and freshly planned candidates. Run the batch cleanup first; if it changed originals sealed by the fresh plan, regenerate that plan and display the remaining work. During the same confirmed cleanup run, the original consent also covers a plan that only removes overlap targets proven completed by the bound batch receipt, provided the remaining targets and effects are unchanged. This ordinary reduction needs no second yes; added targets or changed effects require renewed consent. Unexplained disappearance, user edits and conflicting/failed evidence still stop the flow for reconciliation. Use the current plan's id even when consent carries forward. The Agent reads `verification_id` / `plan_id` from the CLI JSON output itself; the user never pastes a hash. Normal `init` / `reset` never performs this cleanup. Entry selection is batch evidence first: only missing batch evidence falls back to a fresh plan for the retired `.trellis` / Skill targets as well, while stale, conflicting or failed batch evidence is preserved and resolved first — never used as a fallback reason to bypass a gate.

Detected candidate kinds:

- `trellis-uninstall` — a project `.trellis` directory. Removal actually runs the vendor `tl uninstall` with the project root as the working directory, driven by a dedicated adapter: plan-time preparation computes the complete vendor footprint, and before execution the footprint — `.trellis` plus the platform configuration and AGENTS entries the vendor uninstall may modify — is privately backed up. A missing CLI or a failed preparation blocks the target without executing; there is no engine direct-delete fallback and no `rm -rf`. An incomplete uninstall fails the resource and the receipt records per-resource measured after-states, so partial mutations are reported as measured evidence and must be reconciled before any retry — never claimed untouched. Batch cleanup removes its sealed `.trellis` targets through the same adapter and full-footprint backup with the existing before/after checks unchanged. A symlinked `.trellis` is blocked, not a candidate.
  Each prepared resource path must exactly match the checked project root joined with its strictly validated relative path, and execution compares the bound paths with the fresh planner replay. Resealing the descriptor does not authorize a decoy path: a mismatch is rejected as `invalid-document` before adapter backups or vendor execution. Backup, state rechecks and outcome measurement consume only bound paths. The persisted scope fingerprint shape and digest algorithm remain unchanged for valid existing plans.
  After batch guards finish, the adapter replays the vendor footprint and rechecks the exact targets and planned absences before launch. For Linux standalone cleanup, the launch guard rechecks retained registrations, backup-directory privacy, each verified original and the live targets. A failed check prevents the uninstall. The external process cannot lock out other project writers; keep the project quiescent for the uninstall.
- `skill-directory` — a global `trellis-workflow` or `trellis-channel` directory under the resolved global Skills root, proven by identity: a non-symlink directory whose regular `SKILL.md` frontmatter `name` exactly matches. Content drift across 1.0.x versions does not matter; there is no fixed checksum pin. A symlink, a missing or unreadable `SKILL.md`, or a mismatched `name` is blocked and preserved.
  A physical shared HOME root does not authorize every same-named directory beneath it. A standalone `shared_root` of kind `skills` binds its own `path`; when that root is absorbed into a broader record, the manifest retains its exact logical directory as `shared_root.skills_root`. Producers preserve this annotation through root merging, and consumers require the retired Skill to be its direct child. Missing logical scope for an absorbed retirement fails closed; it is not reconstructed from the current environment or from the target's basename.
  Fresh `cleanup-legacy` additionally recognizes the nine exact GitNexus Skill identities listed in [Upgrade Alignment](#upgrade-alignment). This does not widen immutable migration manifests or authorize prefix-based removal; the same direct-child, identity, backup and separate-confirmation checks apply.
- `directory-remove` — a project `.gitnexus/` directory; a symlink is blocked. This is project-local data only: the GitNexus npm package, its CLI and `~/.gitnexus` global data are never cleanup targets, and no CLI/npm uninstall is performed.
- `mcp-server-remove` — gitnexus server entries in an already existing host global configuration file. Only existing files are probed and nothing is created; the user home resolves from `HOME` or `USERPROFILE`:

  | host | probed existing paths | format |
  |---|---|---|
  | codex | `$CODEX_HOME/config.toml` and `~/.codex/config.toml` | TOML |
  | claude | `~/.claude.json`; `~/.claude/mcp.json`; `$CLAUDE_CONFIG_DIR/mcp.json` when set | JSON |
  | kimi | `~/.kimi-code/mcp.json`; `~/.kimi-code/config.toml`; `~/.kimi/mcp.json` | JSON / TOML |
  | omp | `~/.omp/agent/mcp.json`; `$PI_CODING_AGENT_DIR/mcp.json` when set; each existing `~/.omp/profiles/<profile>/agent/mcp.json`; the effective configuration resolved by the existing `active_omp_paths` resolver — relative `$PI_CONFIG_DIR` override with `OMP_PROFILE` taking precedence over `PI_PROFILE` | JSON |

  An entry identifies as gitnexus when its key is `gitnexus` / `gitnexus-mcp`, its command is a gitnexus binary, or its npx/node arguments name the gitnexus package. Removal deletes every detected gitnexus entry from `mcpServers` (JSON) or `[mcp_servers]` (TOML) and nothing else. JSON files are parsed strictly (duplicate keys rejected) and rewritten under the existing MCP write convention (normalized layout, UTF-8, trailing newline); TOML files go through a format-preserving tomlkit round-trip. Neighboring servers and all other content are preserved. An unparseable, symlinked or non-regular configuration is blocked and preserved. Spelling aliases of the same directory entry are probed once; distinct hardlink entries remain separate targets because atomic replacement changes only one entry. These files are shared by every project on the host: the displayed scope discloses that impact and the confirmation covers it.

  A GitNexus key or host label does not override contrary command evidence. If the registration would invoke a live or dangling legacy Graft launcher and no bound Graft write proves ownership, cleanup preserves it. A different host label for the same file does not change that rule.
- `marker-blocks` — a project `AGENTS.md` containing exactly one ordered pair of `<!-- TRELLIS:START -->` / `<!-- TRELLIS:END -->` (uppercase) and/or one ordered pair of `<!-- gitnexus:start -->` / `<!-- gitnexus:end -->` (lowercase), each recognized only as a top-level HTML comment block — a marker-looking line inside a code fence or inline context is ordinary content, not a marker. Removal deletes the paired blocks with their contents; every byte outside the spans, including historical `<!-- graft:start -->` / `<!-- graft:end -->` fences and project-owned content, is preserved. Marker cleanup does not retire those fences. Zero pairs is not a candidate; duplicated, interleaved, nested or unmatched markers are blocked and listed for manual resolution — the file is never guess-edited.

Fresh path contract:

```text
python <installed-onboard.py> cleanup-legacy --phase plan --projects-root <comma-separated-absolute-roots> --backup-root <existing-private-directory> [--global-skills-dir <skills-root>] [--retirement-evidence <descriptor-in-private-vault>] --json
python <installed-onboard.py> cleanup-legacy --phase apply --plan <private-cleanup-plan-file> [--cleanup-receipt <prior-private-cleanup-receipt>] --confirm-cleanup <current-plan-id> --json
python <installed-onboard.py> cleanup-legacy --phase rollback --plan <private-cleanup-plan-file> --cleanup-receipt <matching-private-apply-receipt> --confirm-cleanup <current-plan-id> --json
```

`plan` does not mutate cleanup targets: it detects every candidate kind above for the selected roots, the resolved global Skills root and the existing host MCP files, snapshots each before-state, seals the private backup root / home / Skills root and the prepared vendor-uninstall descriptor for each `.trellis` candidate, and saves `cleanup-legacy-plan-<plan_id>.json` inside the verified private backup root; the JSON envelope carries `cleanup_legacy.plan` and its private `plan_path`. The plan-time global Skills root follows the existing resolver precedence — explicit `--global-skills-dir`, then `$AGENT_SKILLS_DIR`, then the trusted installed Onboard parent directory, then the platform default — and is sealed into the plan; `apply` consumes only that sealed root, accepts no Skills-root option of its own, and is not redirected by a changed environment. This override exists only on `cleanup-legacy --phase plan`: migration phase arguments and `cleanup-legacy --phase apply` are unchanged. Both phases reject, before any target write, candidate paths that are equal to or nested inside one another — for example a selected project `.gitnexus` containing a selected retired Skill directory — leaving every original untouched rather than relying on execution order. A target whose vendor preparation fails is recorded as blocked, and any blocked item makes the plan result `blocked` (exit 2); with no candidates the result is `nothing-to-clean` (exit 0). `apply` requires `--confirm-cleanup` equal to the current sealed `plan_id` and the plan file still in its declared private backup root; a plan whose content no longer matches its `plan_id` is a binding violation and stays blocked. Apply refuses while any blocked item remains and re-validates the whole scope before writing: the home and selected Skill root must match the plan and every remaining candidate must retain its authorized identity and intended effect. A first execution requires the sealed before-state; a receipt retry may instead use an exactly matching after-state from a proven successful vendor transition bound to that plan's prepared resources. Original backups are immutable and reused for those transitioned candidates; remaining marker edits are rendered from the original bytes, not from the partly scrubbed file. Unexpected drift or unproven state still blocks. When a successful batch has changed fresh-plan originals, regenerate the fresh plan and use its new plan_id; this token refresh does not itself require a second user yes. Within the same confirmed flow, unchanged targets/effects or a receipt-proven completed-only reduction retain the original consent; added targets or changed effects require renewed consent, and unexplained changes require reconciliation. Every candidate original is privately backed up before execution begins, then each resource executes fail-stop and its after-state is verified against the intended goal: absent for removals, exact rendered bytes for file edits. A cumulative `cleanup-legacy-receipt-<receipt_id>.json` is saved atomically beside the plan; if saving fails after writes, the run reports failure and the private backup directory must be preserved. An explicit retry passes the prior `--cleanup-receipt` of the same plan; proven successes are not replayed. Failed/partial vendor work, forged transition evidence, user edits, or an unsuccessful resource's unexplained after-state block retry until reconciled. Exit codes: plan 0 planned / nothing-to-clean, 2 blocked; apply 0 cleaned, 2 blocked, 3 failed. Non-JSON output prints only the status; detailed references stay private.

`recovery` consumes migration-batch evidence only. To restore a supported standalone cleanup, use `cleanup-legacy --phase rollback` with that plan and its matching receipt. A loose backup without the required evidence is not automated restore authority; retain it for the custodian.

To restore a directory automatically, its receipt must also bind the original permissions of its descendants. `descendant_modes_digest_before` covers relative paths and modes; a Trellis vendor receipt binds prepared directories in `vendor_descendant_modes_before`. Matching file bytes and the directory's root mode are insufficient. Keep an older backup without this proof for manual reconciliation; do not infer original permissions from the backup as it exists today.

#### Upgrade-backed batch cleanup

Ordinary `upgrade` does not require a local lineage signature. For a completed, verified **original** migration batch whose canonical Onboard package was subsequently replaced once, cleanup accepts the optional pair `--upgrade-plan` / `--upgrade-receipt`. This narrow continuation uses the native replacement proof rather than inventing a new signature:

```text
python <installed-onboard.py> migration --phase cleanup --manifest <manifest> --apply-receipt <apply> --deployment-evidence <deployment> --verification <verified-record> --confirm-cleanup <verification_id> --upgrade-plan <private-vault>/upgrade-plan-<plan_id>.json --upgrade-receipt <private-vault>/upgrade-receipt-<receipt_id>.json --json
```

- Both inputs are required together and only on migration cleanup. Use the canonical, digest-named files saved by the native upgrade engine, with their exact canonical bytes; reformatting, partial receipts, wrong targets, wrong baselines and unbound originals reject.
- The approved, operator-controlled private vault must prove a complete isolated native upgrade with exactly one write: replacing the canonical installed Onboard package. Other resources must remain keep/preserve. The installed payload must still equal the recorded after-state; the original package must match both its full backup and payload before-state.
- Only the bound original package supplies the historical public key and existing pairing/observer proof. Its known file/interpreter/dependency fingerprint must reproduce the accepted historical runtime; unavailable or different environment evidence blocks. No arbitrary trust-key option, new private key or execution/import of backup code is permitted.
- The cleanup receipt records immutable `upgrade_context` provenance. Retry requires the same explicit upgrade evidence; new source drift fails before a write, and post-write drift produces a non-success receipt retaining measured outcomes. Sealed provenance validation does not resolve newly changed live aliases; runtime consumers recheck physical paths.
- This is one direct hop and cleanup-only. It cannot continue partial apply/deploy, reinstall the old package, or authorize a successor or followup. Version 1 cleanup receipts do not gain recovery authority.
- Private-vault control is the historical trust assumption, as in upgrade recovery; hashes do not resist a writer who can forge the whole vault. No stale/failed batch fallback, source resealing or signature bypass is introduced.

**If verification listed the installed Onboard package as a retained asset**, do not reuse the verification ID alone. Preview with the four original evidence inputs and both native upgrade inputs, omitting `--confirm-cleanup-transition`. A valid preview returns `migration.cleanup_transition`; it does not delete anything. Review the old package and its private original, the installed replacement, and the complete non-Graft cleanup set. Apply with the same inputs, `--confirm-cleanup VERIFICATION_ID` **and** `--confirm-cleanup-transition TRANSITION_ID`. A retry also takes `--cleanup-receipt` and the ID from its fresh preview. Any unrelated retained-asset drift still blocks cleanup.

The preview returns exit code 2 until confirmed. Inspect it in private storage. The previous package must match the original retained tree, and the installed package must match the exact upgrade outcome. Use `python -B` when invoking the installed CLI so incidental Python caches do not change the measured package. A retry must name the latest private `cleanup-<id>.json`; an interrupted or unverifiable checkpoint is not consent to repeat the write.

On Windows, an interrupted journal update can leave its original beside the journal. If this happens, stop and preserve both the retained original and anything now at the journal path. A missing journal name is not proof of a first run. Reconcile the evidence before attempting another write; do not delete or rename a file to force a retry.

Version 2 can carry separately sealed legacy Skill directory removals and the exact `.trellis` tree removal. A vendor-side effect such as pruning another directory has no independently bound migration resource to restore. If the preview reports such an effect, it supplies no transition ID: preserve the tree and private evidence. This does not change version 1 vendor behavior.

The transition preview binds permissions at cleanup time for the selected tree and its members. A file can have the old bytes but different access permissions since migration apply. Recovery uses the fresh private original from **this cleanup**, not the earlier apply backup. If the current account cannot prove it can restore the recorded permissions without elevation, preserve the live tree. Never grant the original tree's access rights to files in the private evidence store.

On Windows this path is limited to local NTFS trees whose entries and access descriptors can be reproduced by the current account. Case-sensitive directories, reparse points, extra hard links, named streams, extended attributes and unsupported descriptors are not eligible. The check does not elevate privileges or certify audit SACLs or timestamps. On POSIX, matching file modes alone do not establish ownership or the ability to restore an ACL-bearing tree.

For Windows file and tree retirement, a private backup directory alone is not proof of private staging. Preview refuses a target if restoring its original descriptor could make staged contents accessible before publication. This is not a ban on every shared metadata right: examining attributes is distinct from reading file contents. Preserve the original descriptor; do not request elevation or grant temporary rights.

On POSIX, keep a tree with an unmodelled extended attribute or macOS resource fork. A byte-only copy cannot restore it. Before removing any member of a v2 batch, the account must also be able to remove the contents of every selected directory, not just rename its root. A partial vendor removal with no per-member ownership proof is not permission to overwrite the remaining tree during recovery.

On macOS the preview may bind the observed `com.apple.provenance` digest without creating a probe. It does not write that system label or promise it can be reproduced. After confirmation, fresh copies and the target-volume rehearsal must receive the same label from the OS, for every affected member, before the first removal. A mismatch leaves the live trees intact.

**Linux v2 directory cleanup is refused in rc.3.** An empty `listxattr` result can omit attributes the caller cannot see, including `trusted.*`. The supported copy path cannot prove a restorable original. It preserves the directory, returns no transition ID, and does not invoke the vendor remover. Do not elevate privileges or alter mounts to bypass this refusal. Version 1 is unchanged.

Standalone retirement checks a different object: the individual Linux registration file. If its POSIX access ACL is extended, or cannot be checked safely, preserve the file and stop. Do not remove grants or elevate privileges to obtain a confirmation.

Only this transition emits the version 2 cleanup receipt. Its scoped recovery plan takes the original manifest, apply receipt and deployment evidence, the v2 `--cleanup-receipt`, `--verification`, `--cleanup-upgrade-plan` and `--cleanup-upgrade-receipt`. Review the saved recovery plan before `--confirm-recovery`. The inverse restores only proven non-Graft changes made by cleanup, not the old package, deployment, or registrations. Keep every private input. Do not edit an old verification or generate replacement signatures.

If a v2 receipt was saved but the journal did not advance, supply the exact saved receipt to the same command with the original confirmation. The command checks the recorded digest and live results under the same lock. It finishes the journal update without repeating cleanup or restoration. A missing receipt, an unbound older checkpoint, or a changed live result requires reconciliation; do not generate a replacement receipt.

For a partial cleanup receipt, an unknown outcome stays unknown. It makes no claim about the live target and authorizes neither cleanup retry nor restoration of that target. Finalizing the exact saved receipt allows a separately confirmed recovery of independently proven, non-overlapping removals.

If a v2 recovery step reports `disposal_error`, the directory was published but disposal of a retained object failed. Keep the receipt and retained paths for reconciliation. Retrying with that receipt must not run later steps or report the project as restored.


### Backup retention and manual destruction

Backups are retained independently of migration cleanup, managed host-entry retirement, task completion and recovery success. No phase in this Onboard runtime deletes original backups, approved candidates, manifests, stage receipts or registered copies, and no new disposal CLI, lifecycle file, journal, lock, scheduler or evidence index is added. A manifest records the non-sensitive custodian, the explicit external private `backup_root`, the managed backup inventory and the minimum retention requirement; the normal release path keeps backups through the P3 two-week observation and at least 14 days after formal release, whichever ends later, unless the project explicitly extends it or a stricter privacy/legal requirement forces a different preservation plan before migration proceeds.

Recovery is available only while the bound manifest, stage/recovery receipts, actual backups and registered copies still prove ownership, exact scope and current state. A legal partial apply/deploy/cleanup may be recovered only for the proven writes; missing, incomplete or conflicting evidence, unknown files, symlink escape, changed targets or resources in use are evidence-insufficient and stay blocked with zero deletion and no done claim. Recovery success restores only the bound managed data and configuration comparison state; it never invokes, reinstalls, or resumes the retired Trellis runtime, and restored files never imply that runtime is executable or writable — its `runtime_readiness` stays not-verified and must not be inferred from recovery success. Recovery success never authorizes backup destruction and does not end the maintenance window: maintenance does not end automatically before the bound deployment acceptance. A same-runtime partial receipt retry only resumes that batch's unfinished writes; it is distinct from the predecessor-acceptance path above, which separately requires the signed predecessor-successor pairing and the manifest's complete successful apply receipt. Live receipts prove only the actual live state they observed; fault injection, partial retry, and recovery resume must each be proven by fresh isolated tests, and neither kind of evidence substitutes for the other.

Manual destruction is a custodian operation outside cleanup. Both the normal-release branch and the explicit migration-abandonment / release-cancellation branch require unresolved migration/recovery issues to be closed, no operation using the backups, no audit retention requirement, and a separate destruction authorization. The normal branch also requires the completed release readiness decision and the retention window to have ended; the termination branch requires the recorded termination decision, accepted necessary recovery and an explicit custodian close-out of remaining rollback needs. If P2-01 has not completed and no manifest exists, the termination branch may only process preparation artifacts whose ownership is proven by private publication-decision candidates and preparation authorization or an existing migration report.

Before any deletion, the custodian or an explicitly authorized Agent must save and reread, in an existing private preparation record or migration report outside the deletion scope, the non-sensitive custodian label, candidate ownership, exact destruction scope, this independent authorization and the actual confirmation time. The record location must first be verified private, writable and able to retain the note in its existing format; closed publication-decision schemas are not extended arbitrarily. Any missing item, including confirmation time, or any save/reread failure is blocked, deletes nothing and is not done. Destruction then rechecks each unchanged listed object in the same controlled window, deletes only listed objects, records actual deleted/failed/remaining results in the same record, and leaves unresolved paths privately retained for review. Interruption or failure preserves real results; retry rechecks the remaining list and obtains confirmation again, never treating a later same-name file as the old backup.

<a id="codex-and-omp-wiring-and-deployment"></a>

## Host Wiring and Deployment

The sealed migration deployment contract does not install Graft, write a managed MCP entry, install hooks, or build a project graph. Replacing Onboard, including with `npx skills add`, can leave a dangling Codex or OMP entry naming `scripts/sbtd_graft_entry.py`. Deployment is separate from ordinary setup and remains limited to `--deployment-platform codex|omp`.

`check`, `plan`, and `reset` report `graftRetirement` only for the selected domain. `status: dangling` describes a recognized launcher that is absent; `verification` separately records ownership. Never retire an entry by name or by launcher absence. An unproven, drifted or unverified entry stays, and blocks reset or upgrade if its launcher is missing or about to be replaced. A proven entry needs confirmation and a private backup; a global change affects other projects using that host domain.

**Reset is not cleanup consent.** Preview with `plan --action reset` and the same platform, roots and options. A retirement write requires the displayed digest as `--confirm-retirement`, `--yes`, and an existing private `--retirement-backup-root` outside all installation targets. Supply the `--retirement-evidence` descriptor inside the vault. Select the affected host before replacing an old launcher. A proven project fence gets a selective retirement write instead of a whole-file template overwrite. Other overlapping writes stop the reset; exclude the target and preview again. Omitting `--action` previews `init` and authorizes no write.

With `--skip-project-agents`, a preserved rules file is not an install target. When ordinary setup is allowed to replace a selected hard-linked rules file, it replaces that directory entry, not the contents of the separately named hard link. A real legacy fence still requires retirement evidence; quoting marker text in documentation does not establish one.

**When domains share a live launcher, split retirement from installation.** In each known affected configuration domain, preview `plan --action reset --retirement-only` with that domain's `--platform`, private evidence and backup root. Run `reset --retirement-only` with the identical selection, `--yes`, and `--confirm-retirement` set to that preview's `graftRetirement.confirmationId`. The operation retires the displayed registrations or fences but leaves the Skill and launcher in place. Save `retirementResult.plan_path` and `retirementResult.receipt_path` for each domain.


For example, after separately retiring the Codex and OMP domains from a reviewed rc.3 copy, bind both receipts for final withdrawal:

```bash
# Use the absolute live Skills root, not the reviewed source checkout.
bindings=(--retirement-binding "${CODEX_PLAN:?}" "${CODEX_RECEIPT:?}"
          --retirement-binding "${OMP_PLAN:?}" "${OMP_RECEIPT:?}")
python -B scripts/onboard.py plan --action reset --platform codex --retirement-domain omp \
  --global-skills-dir "${INSTALLED_SKILLS:?}" --projects-root /abs/one "${bindings[@]}" --json
# Inspect the new preview and set RETIREMENT_ID to its graftRetirement.confirmationId.
python -B scripts/onboard.py reset --platform codex --retirement-domain omp \
  --global-skills-dir "${INSTALLED_SKILLS:?}" --projects-root /abs/one "${bindings[@]}" --confirm-retirement "${RETIREMENT_ID:?}" --yes --json
```

Use these bindings only for final withdrawal of a live launcher, not for a fence-only or already dangling registration. The preview never writes. `--yes` alone does not authorize retirement.

For the final replacement, repeat `--retirement-binding PLAN RECEIPT` once per affected domain on the preview and execution. `--retirement-domain codex|omp` explicitly selects a currently effective domain for observation; it does not approve deleting registrations there. Inspect `graftRetirement.launcherRetirements` and confirm the **new** preview ID. The check does not search other accounts or profiles. Missing proof, a rolled-back receipt, or a still-active dependency means the launcher stays.

`--retirement-evidence` points to a private JSON descriptor, not a directory to scan. Its envelope has exactly `schema_version: 1`, `payload`, and `descriptor_id`. The payload is `{"schema":"sbtd-retirement-evidence/1","items":[...]}`. Each item is one of `{"kind":"operation-results","path":"..."}`, `{"kind":"manifest-deployment","manifest":"...","deployment":"..."}`, or `{"kind":"upgrade-plan-apply","plan":"...","receipt":"..."}`. Replace each path with an absolute regular file inside the selected vault. Compute `descriptor_id` as SHA-256 of the payload's canonical UTF-8 JSON bytes (`canonical_json_bytes` in `onboard_contracts.py`). This digest detects changes; it does not prove who wrote a live entry. Never manufacture an old write receipt.

If an rc.2 receipt names a backup inside the project, do not put the vault there. A custodian may supply a private copy using the optional `backup_copies` object on that evidence item (also supported by upgrade scopes). Its key is the exact `backup_ref.path` spelling in the receipt; its value is the absolute canonical path of a private regular file in the selected vault. Verification reads the selected copy, not the historical project path, and checks its bytes against the receipt. The copy's permissions do not prove the historical target's permissions. This choice does not authorize scanning or moving project backups.

After a confirmed reset, keep `retirementResult.plan_path`, `retirementResult.receipt_path` and `retirementResult.retirement_plan_id` from the JSON result. They are the inputs to `cleanup-legacy --phase rollback`. The `graftRetirement.confirmationId` shown before reset binds installation and retirement together; it is **not** the rollback ID. This rollback restores eligible retired files, not the software installation.

`retirementResult.writes` is `true` for measured changes, `false` for measured no-write and `null` for unknown outcomes. An unchanged plan may reuse its byte-identical saved copy. After partial execution, use the original private plan and cumulative receipt for explicit `cleanup-legacy --phase apply` or conditional rollback. An intent plus matching current bytes alone does not prove the write happened; preserve the vault and reconcile an unknown result rather than rerunning ordinary reset.

The root installers check the selected source before `init`, `reset` and any forwarded workflow that can modify a target or save a plan. Use a current Onboard source for `cleanup-legacy`, including its plan phase: rc.2 writes the plan to a vault and its apply path lacks the current ownership checks. Let the current implementation validate compatible old evidence. Help, disk-only verification and a recovery preview that does not save output are not authorization to write. Historical verification is not current D7 evidence.

Run the root installers from their complete checkout: `installer_source_check.py` belongs to the installer, not to an alternate package chosen with `--source-root`.

If a write is refused because the package is mixed or obsolete, select a complete compatible source rather than copying a newer entrypoint into an old installation. Setup, standalone cleanup, migration (including reconcile), upgrade, and recovery require the components used by that route. `upgrade --phase verify --probe` may write and is not a disk-only check. `--no-mcp` does not waive setup's write checks.

Before optional CLI or MCP writes, the installers validate the required Skill payloads. They do not delete a retired Skill directory. A selected write that would overlap a closed-set name stops before that write; removal stays on confirmed `cleanup-legacy`. A Codex MCP menu write needs a supported TOML reader; an empty menu with no configuration to read does not. `--no-mcp` only skips that menu. Source compatibility does not authenticate the source or grant retirement consent.

Standalone cleanup:

```bash
python scripts/onboard.py cleanup-legacy --phase plan --projects-root /abs/project \
  --backup-root /abs/private-vault --retirement-evidence /abs/private-vault/evidence.json --json
# After review, set PLAN_PATH from cleanup_legacy.plan_path and PLAN_ID from plan_id.
python scripts/onboard.py cleanup-legacy --phase apply --plan "${PLAN_PATH:?}" \
  --confirm-cleanup "${PLAN_ID:?}" --json
# Only for rollback: set RECEIPT_PATH from the preceding apply's cleanup_legacy.receipt_path.
# Mixed cleanup: this restores all eligible changes in the receipt, not just Graft entries.
python scripts/onboard.py cleanup-legacy --phase rollback --plan "${PLAN_PATH:?}" \
  --cleanup-receipt "${RECEIPT_PATH:?}" --confirm-cleanup "${PLAN_ID:?}" --json
```

Rollback restores a retired resource only when the current bytes and permissions still match the recorded post-retirement state. There is no `restore-retirement` command. Project `graft/` and `.graft`, the user telemetry file, and the global npm package are not deleted. The report lists present project trees and manual commands, including `npm uninstall -g @nanonets/graft`.

A registry package name alone does not identify a file in the local Skill being replaced. A host probe has a different boundary: it must not launch the retired Graft package.

Before restoring anything and again before publishing a registration, rollback checks each recorded launcher's availability. A previously present launcher that disappeared blocks restoration. A previously absent launcher must still be absent: restoring a registration must not activate a program that arrived later. A write receipt does not authorize either change of state.

POSIX retirement binds the original numeric owner and group as well as the mode. If the invoking user cannot reproduce them on the staged file, the write stops. A private backup's owner or group does not prove the original's. An older retirement receipt lacking this evidence remains readable but does not authorize a new restore. This is not a guarantee about POSIX ACLs or cross-process compare-and-swap.
For a newly planned POSIX directory removal, the same rule applies to each descendant. The private plan binds the owner, group and mode for the directory and its members. If the restore cannot reproduce that metadata without elevation, preserve the directory instead of deleting it.

Starting rollback closes that execution to further apply. Keep the original apply `receipt_path` and the rollback's `rollback_intent_path`. On successful rollback, keep `rollback_receipt_path` and `rollback_receipt_id` as well. A subsequent identical retirement must use a fresh preview and confirmation bound to the completed rollback; an unfinished rollback does not authorize a new cycle. On Windows, do not automate restore from a legacy row lacking both original and post-state native permission evidence. A backup's inherited ACL or POSIX-style mode is not a substitute.

On Windows, a mixed `cleanup-legacy` batch cannot start when a pending ordinary cleanup would make rollback of the retirement batch unprovable. Nothing in that plan is implicitly skipped. If the project otherwise permits reset, preview `plan --action reset` with the selected domain and private evidence. Accept it only if **all** installation and retirement effects are wanted. A retained `.trellis` tree can itself block reset: do not delete the tree or bypass preflight to retire a registration. Leave the blocked files intact until the host owner has independently reviewed a reversible operation and its private backup. Any later `cleanup-legacy` requires a fresh plan and separate confirmation.

An upgrade plan includes `graftRetirement`. Confirm the displayed upgrade plan; upgrade success is not cleanup consent. Use scoped `retirement_evidence` with one private `backup_root`, not a `--retirement-evidence` flag. Shell profiles are not rewritten to place a removed command on `PATH`. Generic `upgrade verify --probe` stays and does not start Graft.

For a shared launcher, evidence of who wrote a registration does not prove another domain retired its registration. Supply the applicable completed transactions in `scope.retirement_bindings` as `[plan_path, receipt_path]` pairs. Upgrade binds them in `graftRetirement.launcher_bindings` and checks them again before removing the launcher. A receipt from another profile of the same host is not a substitute.

Upgrade holds only the native rollback locks for its bound, pending launcher withdrawals, in stable vault and scope order through withdrawal and receipt save. An unrelated plan's lock does not block it.

If an upgrade preflight returns `retained_evidence_id`, inspect `upgrade-preflight-<id>.json` in the plan's private backup root. Keep any retained original there; the public error does not disclose its path or authorize deletion.

Upgrade apply, retry and recovery share a writer lock for the same private plan through receipt publication. This is not a machine-wide lock. Do not start different plans that change the same targets concurrently. An existing lock is not stale just because it is old; keep the vault and establish which process owns it before attempting repair.

If recovery stops after staging, keep its private receipt and any retained originals. A matching file, matching permissions, or an absent destination is not proof that the interrupted attempt performed the restore or removal. Retry with the same approved plan and `--recovery-receipt`; if that attempt's publication cannot be verified, preserve the evidence for manual reconciliation.

When a replacement or v2 directory cleanup retains a whole withdrawn tree, keep that tree, the backup named in the receipt, and the private record that locates the tree. They serve different purposes. The locator describes intended custody; its existence does not prove the move completed. A retained tree is not a substitute input for automatic recovery. If the named backup or its permission evidence is missing, stop and reconcile the complete tree and its identity against the approved operation. Do not overwrite a new occupant or delete either copy to force a retry.

For a guarded package replacement, look beside the receipt's backup for `<backup-name>.withdrawn/binding.json`. On the same volume, its holder contains `original`; with an external vault, the locator identifies a private holder on the target volume. For direct v2 directory cleanup, check `original-custody.json` beside `original`. If canonical evidence is missing, the custodian must reconcile the locator, native identities, full contents and permission evidence before attempting the existing recovery procedure. An occupied or uncertain path is not permission to overwrite it. Repeated attempts are not a cleanup mechanism; disposition of retained data needs separate approval.

Windows guarded replacements store `member-proof.json` beside `binding.json`. It binds the locator to the withdrawn root's native change time and a digest of each relative member name, volume, file ID, type and native change time. The descendant digest must agree on both sides of withdrawal; the root change time is measured after its rename. Later acceptance compares against that recorded observation as well as checking the separate backup and private access. A missing or mismatched proof is not repaired from the current tree. Preserve both trees and the records for reconciliation; a successful public rename alone is not proof that all evidence was saved.

For a reconciled Windows followup, publication, cumulative receipt saves and later verification compare the manifest's runtime versions with the observer recorded in the reconciliation evidence. Switching verifiers does not change whether custody was required. If either custody holder exists, its proof must still pass the native checks.

If the backup vault is on another volume, the target-volume holder must not expose the old contents to version control. Where a checkout boundary prevents safe local placement, stop before withdrawal. Do not edit ignore rules or use Git administration directories to force the operation; choose a suitable private vault on the target volume and produce a fresh plan.

Upgrade retirement uses the [upgrade recovery](#upgrade-alignment) plan and its confirmed recovery apply, not a standalone cleanup receipt. To request an initial migration deployment, select `--deployment-mode init` (or `init-projects`) and `--deployment-platform codex` (or `omp`) during `migration --phase plan`. Review and save that manifest, then perform the approved migration apply. Invoke the matching sealed mode with the same project roots, its apply receipt and a new private evidence output:

```bash
# Set DEPLOYMENT_MODE to the manifest's deployment.mode: init or init-projects.
python -B scripts/onboard.py "${DEPLOYMENT_MODE:?}" --projects-root "${PROJECT_ROOTS:?}" \
  --migration-manifest "${MANIFEST_PATH:?}" --migration-apply-receipt "${APPLY_RECEIPT:?}" \
  --deployment-evidence-out "${NEW_PRIVATE_OUTPUT:?}" --yes --json
```

New migration plans do not emit `build-graft` or `configure-graft`; a sealed plan containing either must be regenerated (`unsupported-in-rc.3`). `--deployment-platform` stays `codex|omp`. Historical `migration verify` requires an installed signature linking the exact predecessor and successor; missing or mismatched lineage gives `version-conflict`. It does not start Graft, rerun smoke, or authorize writes. For an ordinary file, matching bytes and trusted post-write mode establish `verified`; a proven mismatch establishes `drifted`. Without permission evidence, matching bytes alone yield `not-verified`. An attestation for a graph root covers only that directory: even with a matching tree digest, it cannot verify descendant permissions. Other resource rows are evaluated independently. Fresh deploy and reconcile use read-only `check-projects` and refresh the sealed targets, not business API, real-host or model acceptance.

For OMP configuration inputs changed by an approved migration stage, accept only receipt-bound post-states with intact originals. Do not rewrite the manifest or restore retired inputs to bypass a drift rejection. On retry, pass `--previous-deployment-evidence` and a new `--deployment-evidence-out`. Ordinary init has no `deploymentEvidence` field.

Recorded backups stay private. Migration uses the manifest `backup_root`. Upgrade uses `payload.backup_root` and the receipt `backup_ref`. A newly created resource has no original to restore. Recovery of an authorized upgrade batch is a separate confirmation and is not a retirement undo command.

## MCP Setup

MCP configuration remains optional and interactive in normal mode. Project-only mode skips it.

Built-in choices:

- Chrome DevTools MCP: `npx -y chrome-devtools-mcp@latest`
- Playwright MCP: when the selected Playwright distribution exposes it, use its bundled `npx playwright mcp` entrypoint; otherwise configure a compatible dedicated Playwright MCP server.
- Maestro MCP: `maestro mcp` with `JAVA_HOME` and `PATH`
- Custom stdio MCP: user-provided command/args/env

The generic MCP menu does not install or retire managed host entries. Installing a selected generic server does not prove host trust or event execution. Retirement uses the separate confirmed sequence in [Host Wiring and Deployment](#codex-and-omp-wiring-and-deployment).

Fixed platform scopes for the generic MCP menu:

- Codex: user-level `codex mcp add` behavior.
- Claude Code: `claude mcp add --transport stdio --scope user ...`.
- Kimi Code: `kimi mcp add --transport stdio ...` with its default scope behavior.
- Oh My Pi: merge into `~/.omp/agent/mcp.json` only.

Do not write project-level Claude MCP entries or `<project-root>/.omp/mcp.json`. Do not expose secrets in logs or reports.

Maestro MCP is not a separate package. Java 17+ and Maestro CLI must pass first. Native Windows Java/Maestro automatic installation remains unavailable.

## Paths

### Global rules

| Selected platform | Rule file |
| --- | --- |
| Codex | `$CODEX_HOME/AGENTS.md` or `~/.codex/AGENTS.md` |
| OMP | `<active agent directory>/AGENTS.md`; normally `~/.omp/agent/AGENTS.md` |
| Antigravity | `~/.gemini/config/AGENTS.md` |
| Claude Code | `$CLAUDE_CONFIG_DIR/CLAUDE.md` or `~/.claude/CLAUDE.md` |
| Kimi Code | `$KIMI_CODE_HOME/AGENTS.md` or `~/.kimi-code/AGENTS.md` |

OMP uses `OMP_PROFILE` before `PI_PROFILE` for a named `profiles/<name>/agent`. Otherwise a non-empty `PI_CODING_AGENT_DIR` resolves relative to cwd (a leading `~` is literal). `PI_CONFIG_DIR` changes the directory under home containing the default agent or profiles. The resolved active directory must already exist.

`plan --json` and `check --json` disclose `globalAgents` targets, fingerprints, sources and loading warnings. Codex can shadow `AGENTS.md` with `AGENTS.override.md`; Antigravity can accumulate other `AGENTS.md` or `GEMINI.md` files. They are not rewritten. Verify actual loading in a new session.

An explicit `--global-agents-path` disables other rule discovery and never authorizes a Skill path. The explicit file's parent must already exist. Otherwise `--yes` writes the selected rules and may refresh byte-proven historical templates in existing roots. It never prompts to sync other hosts and preserves their missing or custom rules unless `--sync-detected-hosts` is supplied. An interactive run can approve that scope separately. Identical bytes require no write or backup. Onboard preserves rule paths with links or permissions it cannot safely replay; an unsafe selected target blocks setup.

**Scenario: 显式全局规则与未选宿主隔离** — Given 选定宿主配置根可访问，未选 Gemini 元数据不可访问；When 显式选择可访问的规则文件；Then 预览成功且不探测未选 Gemini。显式选择受保护文件或软链别名仍拒绝。未选 `--platform` 时，可信的运行中 Onboard 包父目录仍优先于默认 Skill 目录，不扫描其他宿主以寻找替代父目录。Trace: `test_explicit_codex_rules_never_inspect_gemini_metadata`, `test_explicit_path_rejects_gemini_through_home_and_target_aliases`, `test_agy_skills_land_only_in_the_native_config_dir`.

Writes retain originals in a private `~/.sbtd-global-agents/` vault (POSIX permissions or Windows ACL). Use `rollback-global-agents --receipt <path> --yes` after reviewing the `globalAgentsReceipt` reported by setup. Rollback restores only proven writes with unchanged bytes and identity, removes files created at originally absent destinations, and reports conflicts or incomplete evidence per file. Keep the receipt and all sibling evidence; rollback does not remove directories or change Skills or MCP.



Global Skills:

1. `--global-skills-dir`
2. `$AGENT_SKILLS_DIR`
3. With `--platform`: Antigravity (`agy`) uses `~/.gemini/config/skills/`; Claude uses `${CLAUDE_CONFIG_DIR:-~/.claude}/skills/`; OMP and Kimi use `~/.agents/skills/`; Codex uses `${CODEX_HOME:-~/.codex}/skills/`.
4. Without `--platform`: the recognized installed Onboard Skill's parent, otherwise the Codex default. Standalone legacy cleanup keeps this resolution order and seals the chosen directory into its plan.

Antigravity reports same-name candidates under `~/.gemini/antigravity-cli/skills/` and `~/.gemini/skills/`, including when `--global-agents-path` is explicit. Onboard does not write those shadowing copies.

Project paths, repeated for every selected root:

- `<project-root>/AGENTS.md`
- `<project-root>/.gitignore`
- optional `.sbtd/active-task.json` and its selected task (read-only)
- optional `ai/tasks/00-bootstrap-guidelines/task.md` (read-only)
- conditional project Playwright dependencies/configuration
- conditional React Bits Skill/registry

Generic bundled/external workflow Skills are never installed under `<project-root>/.agent/skills` by this onboard flow.

## Dashboard launch

Explicitly invoke the `sbtd-workflow-onboard` Skill before requesting `sbtd dashboard` or `sbtd ui`. Ask whether the user wants to open the SBTD Workflow statistics page on this machine. The keywords alone do not authorize dependency installation, `serve`, or opening a browser. If the user declines, they can ask again in the explicitly invoked Skill.

After explicit consent, locate the source checkout and read the `R2.0a: serve` section of `sbtd-runtime/docs/install-and-use.md`. Onboard installs no `sbtd-runtime/` sibling, so stop and explain if the checkout is unavailable. Explain dependency installation before running the documented commands from its root:

```bash
python3 -m pip install -r sbtd-runtime/requirements-serve.txt
PYTHONPATH=sbtd-runtime python3 -m serve
```

Keep `serve` in the foreground. Use only documented options; Ctrl-C exits. Exit 2 for an existing instance means no browser was reopened or ticket reissued. Ask the user to stop the original and restart; do not silently stop it. `--no-open` or failed browser open writes `$SBTD_RUNTIME_HOME/pairing-ticket`; report the location only. Never read or print the ticket.


## Shared Python Commands

```bash
python scripts/onboard.py check --projects-root /abs/one,/abs/two
python scripts/onboard.py check-projects --projects-root /abs/one,/abs/two
python scripts/onboard.py plan --platform codex --projects-root /abs/one,/abs/two --json
python scripts/onboard.py init --platform codex --projects-root /abs/one,/abs/two --yes
python scripts/onboard.py plan --action reset --platform codex --projects-root /abs/one,/abs/two --json
python scripts/onboard.py reset --platform codex --projects-root /abs/one,/abs/two --yes
python scripts/onboard.py init-projects --platform codex --projects-root /abs/one,/abs/two --yes
```

`--json` emits one stdout JSON document; diagnostics use stderr. Write modes merge plan and results, including `sbtdInit`, `sbtdProjectSetup`, `backups` and `unverifiedChecks` as applicable. Project checks expose `sbtd`, not `trellis`. Removed setup fields have no aliases. Bootstrap/invalid-state results are nonzero; argparse syntax errors retain stderr and exit 2.

Global-only onboarding is still supported by omitting `--projects-root` and explicitly skipping project AGENTS when using the Python command directly:

```bash
python scripts/onboard.py init --platform codex --skip-project-agents --yes
```

## Reporting

Normal `check`, `init`, and `reset` report global runtime/tools/Skills plus a `projectChecks` entry for each selected root. `check-projects` and `init-projects` report only project-local checks and writes. Aggregate SBTD status priority is `failed`, `blocked`, `needs-user`, `bootstrap-required`, `success`, `skipped`. Keep each root’s path, status, reason and next step separate. Blocking preflight stops the whole installation batch.

Every external Skill install result reports `requestedSource`, `sourceUsed`, `sourceRevision`, `stableSet`, `fallbackReason`, and the transaction result where applicable. `init` / `reset --json` emit one document: `requiredExternalInstall` contains the full result (including `transaction.rollbackPath` and `rollbackErrors` on failed recovery) or `null` when unnecessary. Retain it on early failure. `retiredSkills` is a report, not removal consent. Read-only RTK authenticity verification uses private probe HOME/cwd (`verificationScope=isolated-probe`); it neither creates nor reads the user’s history database.

## Verification

After writes:

1. Verify every copied AGENTS file against its source template.
2. Verify every bundled global Skill directory recursively.
3. Verify the project `.gitignore` block exists in every selected root.
4. Report per-root SBTD state/bootstrap results without claiming task recovery or acceptance proof.
5. Report per-root Playwright and React Bits decisions without claiming optional installation succeeded unless the command and post-check pass.
6. Rerun the target Agent CLI and global preflight after normal onboarding.
7. Rerun only `check-projects` after project-only onboarding.

Network, permissions, missing dependencies, unsupported platform execution, malformed state, legacy migration requirements and bootstrap-required results remain explicit; no skipped check is a pass.

## Upgrade Alignment

跨平台基线按原始文件字节与相对 POSIX 字符串顺序计算。仓库根 `.gitattributes` 对整个 `sbtd-workflow-onboard/**` 禁用 checkout 文本转换，既保留二进制，也保留上游合法 CRLF；运行时不归一化内容来制造 pin 匹配。Stable promotion 必须从保留上游提交原始字节的 checkout 取证，不能把本地自动换行转换后的内容当作上游原样镜像。2026-10-28 决策（2026-10-26 Windows 迁移 M02 复核）：不引入摘要期 LF/CRLF 归一化，跨平台可移植性完全由上述 raw-byte + `.gitattributes` 契约承担，回归测试见 `tests/test_onboard_external_skills.py` 的 `StableSetCheckoutPortabilityTests`。

Windows 工具检测契约（同次迁移 M03/M04/M05 的固化）：`.CMD`/`.BAT` shim 一律经 `subprocess_command()` 转为 `cmd.exe /d /s /c` 执行；检测类子进程文本输出统一 `errors="replace"` 容错解码，但该容错不适用于必须字节精确的协议、签名或机器数据解析；Java 检测经 `java_binary_path()` 同时接受 `bin/java.exe` 与 `bin/java`。跨平台 CLI gate 至少覆盖 `.exe`、`.cmd`、`.bat`、含空格路径与非 UTF-8 输出。

`upgrade` 对显式范围进行内容对齐，不改变 `init` 跳过合法 Skill 壳、`reset` 重装和 `migration` 迁移数据的既有含义。基线来自执行中的完整 Onboard 包：catalog、模板、固定 stable 内容及来源；绝对安装路径或文件时间不是版本。不能证明历史版本时报告 `unknown-drift`，不凭名称或版本字符串猜测。升级不再安装或接线 Graft。已显示的计划包含 `graftRetirement`；已证明条目随该计划确认，不通过重建图或 hook 完成。升级成功不是清理同意。升级没有 `--retirement-evidence`。退役只写在 scope 的 `retirement_evidence` 回执绑定里，并使用单一私有 `backup_root`。

### 范围与授权

准备 version-1 scope JSON。下例只选择 Skills 与全局规则；路径须替换为真实、明确授权的绝对路径：

```json
{
  "schema_version": 1,
  "skills_roots": ["/abs/selected/skills"],
  "agents_targets": ["/abs/selected/config/AGENTS.md"],
  "hosts": [],
  "shell_profiles": [],
  "decisions": {}
}
```

一个宿主域以 `id`、`platform`、`config_home`、`config`、`skills_roots`、`runtime`（绝对 `python`／`node`／`cli`）和 `project_roots` 描述。宿主 Skills 根也必须在顶层选择。普通 Codex 与 Orca 账户使用各自的配置域，不自动扫描账号或认证目录。Codex／OMP 的已显示升级计划包含 `graftRetirement`；其他平台不新增宿主接线。选中已有项目用于验证，不等于初始化项目或退役授权。可选 `retirement_evidence` 是有限的显式回执绑定列表，不是目录扫描，也不是普通 plan 的单个描述符文件。

`oh-my-pi` 在计划封存前统一为 `omp`，后续应用／验证使用同一平台标识。Codex 的 `config` 必须是所选 `config_home` 下的 `config.toml`；不能对宿主不加载的其他 TOML 文件报告对齐。

同一物理 Skills 根的路径拼写别名只产生一个写入集合；目标与决定键同步绑定到选定拼写。不把大小写敏感卷上的真实不同目录合并，也不通过再次跟随 symlink／junction 来归一化用户路径。

可选 `executable` 是选定宿主 CLI 的绝对路径。`onboard_root` 标识所选安装包，不是新 MCP 接线目标。升级不安装 MCP 启动器，不把继承连接的存在当作受管写入证明。已有配置只有满足退役凭证、范围及单独披露要求时才进入退役候选。

`PI_CODING_AGENT_DIR` 使用相对路径时，不同项目的 OMP 会话可能选中不同的注册文件。若不能证明选定会话使用同一目标，reset 不确认退役，升级探针也不启动宿主。请核对会话使用的绝对目录后重新预览；不要以启动 Onboard 的工作目录代替项目目录。

可选 shell profile 仍校验 `path`、`shell`（`bash`／`zsh`／`powershell`）及绝对 `bin` 的输入。升级不改写其内容，不追加 PATH，也不执行 profile 进行验证。宿主协议与 Skills 探针使用独立的显式授权。

`decisions` 以计划中的绝对目标路径为键，值为 `replace` 或 `preserve`。缺失受管资产进入安装；当前内容跳过；未知内容必须选择后重新计划，先展示额外文件及替换影响。身份不符、不安全路径或候选重叠不能靠 `replace` 放行。保留差异属于例外，不是完全对齐。个人 Skills、闭集外目录、插件、hooks、账号与凭据不在默认升级范围。闭集内退役目录只进入 `retiredSkills` 报告，upgrade apply 不删除它们。

缺失的宿主 MCP 配置或 shell profile 不会因列入 scope 而被创建。已完成退役的缺失配置，只有与原确认计划、写入回执及当前状态均匹配时才可恢复。

### 计划、应用与分层验收

备份根必须是已有私有目录，与安装包及所有目标互不嵌套。默认计划仅 stdout；`--output` 只创建指定私有 vault 内的新计划，不覆盖现存文件。

POSIX 使用当前用户所有权及私有权限证明；Windows 必须有可验证的私有 DACL，`chmod(0700)` 不等于 Windows 隐私证明。已有 vault 只校验、不自动修权限；执行器仅对本次新建的子目录使用既有跨平台私有目录初始化器。准备根目录时须由操作人确认，不能把 plan 变成隐式 ACL 修复。

Windows 退役另有目标文件的权限门禁，与 vault 的私密性分开：计划只披露访问权限摘要，私有原件保存恢复所需的原生描述符。写入或回退不得只比较 `st_mode`，也不得先公开替换文件再修 ACL。不能在发布前证明能保留原件权限，就停止该次退役；不申请管理员权限。此规则不为旧版回执补造 D7 写后权限证据。

替换既有 Windows 文件时，执行器持有已验证原件的排他句柄，将其暂存，再只向空出的目标名发布候选文件。这不是无间隙替换。若其他写入者已重新创建同名文件，不覆盖新文件，也不以回退为由删除它；保留原件、私有备份和回执，交由操作人核对。

```bash
python scripts/onboard.py upgrade --phase plan \
  --scope /abs/scope.json --backup-root /abs/private/vault \
  --output /abs/private/vault/upgrade-plan.json --json
```

展示完整计划并确认后，从返回的 `plan.plan_id` 读取 ID（不要让用户手抄 hash）。修改 scope 决策或目标后必须重新生成计划并重新展示。

```bash
python scripts/onboard.py upgrade --phase apply \
  --plan /abs/private/vault/upgrade-plan.json \
  --confirm-plan <plan_id> --yes --json

python scripts/onboard.py upgrade --phase verify \
  --plan /abs/private/vault/upgrade-plan.json \
  --receipt /abs/private/vault/upgrade-receipt-<id>.json --json
```

apply 重新推导范围并校验源、完整前态与私有备份路径，先保存原件，再逐资源写入和测量；写入意图与累计回执供中断后调和。重试必须传入对应 `--receipt`；用户新增或未知后态停止，不通过重新规划丢弃失败事实。Onboard 自身更新由校验后的独立包副本执行，不在被覆盖目录中混合导入新旧模块。跨资源不承诺原子提交；失败报告与原件均保留。

部分升级重试须显式提交同一计划最近保存的累计 `--receipt`；缺失或落后的回执不授权继续写入。只读核验仍可对照已持久化的较新结果。选中 OMP agent 的 `mcp.json` 与同目录 `.mcp.json` 都要检查；发现后者可能启动旧服务并不赋予改写它的权限。仅用于展示的历史目录提示变化不改变已确认的写入效果。

**普通 Skill／AGENTS 在发布后中断：** 如果最近累计回执中的资源仍为 `pending`，即使现场字节符合计划，也要有绑定此次写入及现场对象的持久发布凭证才能自动调和。若凭证尚未保存，重试会返回 `state-conflict`；恢复计划会把无法归属的步骤标为 `unattributed-outcome`，不自动覆盖或移除现场。保留安装目标、原计划、最近的累计回执和完整私有备份目录。用上述只读 `verify` 核对现场，与操作者核实修改来源，再决定是否另行授权处理。不要补造凭证、删除回执或用 `reset` 强行续作。

只读 verify 检查计划内资源；默认不启动宿主，也不自动修复。另行确认 `--probe --yes` 才能检查所选 Codex／OMP 的协议和 Skills。各层证据不可替代：

| 检查 | 证据 | 限制 |
|---|---|---|
| 资源 | 磁盘实际内容与封存状态匹配 | 不是宿主重载证明 |
| 宿主 | 在隔离环境通过实际宿主协议读取所选 Skills | 不证明业务 API、模型或已有会话的状态 |
| 退役 | `graftRetirement` 单独列出归属、当前状态和已确认的处理范围 | 不按名称或升级成功认领旧条目 |

`aligned` 仅表示内容对齐；host 未验证必须继续显示未验证。`preserve` 导致 `exceptions`，必需资源不同导致 `drift`；两者非零退出。缺依赖、身份冲突、缺确认或不安全路径为 blocked，执行失败和部分失败保留实际结果。不能把该阶段退出 0 改写成“整机已经与全新安装完全一致”。

逐域保留 `blocked`、`drift` 和未验证等状态。缺失主动配置文件不代表所有继承来源均为空；不将宿主探针未检查的运行时或历史入口标成通过。Codex RPC 的数值 ID 不接受 Boolean，合法且等值的 JSON Number 表示仍匹配。OMP 的字符串 ID 必须精确匹配。

写后发生回执持久化或隔离执行器失败时，CLI 返回 `status=failed`、exit 3，并携带绑定本批的 `batch`：计划／恢复 ID、`backup_root`、可取得的最后持久 `checkpoint`（或 `null`）及实测／`unknown` 的 `mutation`。旧 checkpoint 不是本次成功证明；证据再次读取失败也不得把已有写入改报为普通写前 blocked。保留这些恢复入口和原件，先核对实际状态，再按同一批次的续作／恢复规则处理。

恢复 Skill 或 AGENTS 文件时，只有旧检查点可使用未记录 `attempt_id` 的旧恢复意图。如果最新步骤已记录 `attempt_id`，且现场目标已不存在，旧意图不能证明是这次尝试移走了目标。缺少本次发布凭证时，保留空位、原件和私有证据，先人工核对；不要删除较新的回执来强制重试。

当前 `--probe` 的宿主测试不读取认证或发起模型请求，使用临时 HOME 和所选受管配置投影。它证明真实宿主能加载该投影，不证明所有原宿主继承配置或已有连接已切换。原配置域／既有会话是否重载必须另有实际证据；普通 `check` 的 `contentAlignment.scope=skills-only` 只检查所选 Skills 根，不包括全局 AGENTS 或 MCP。

升级／恢复的计划与执行使用当前 `sys.executable -I -B` 和净化环境检查声明 Python 依赖。依赖仅在父进程 user-site 可见时，在目标及 vault 写入前以 `isolated-dependencies-unavailable` 受控拒绝；执行入口先校验封存ID确认，再检查当前解释器，不能沿用计划时另一环境的证明。须由操作人准备隔离可用的解释器依赖，不注入 user-site、取消隔离或自动安装。

OMP 的隔离探针将明确选择且经过授权的 Skills 复制到临时 agent 目录，用 `get_available_commands` 核对实际发现结果；它不查询项目图、加载用户 MCP 或证明模型工具调用。RPC 写入与读取共用期限，探针负责回收自有进程及管道。

<a id="probe-skill-link-authorization"></a>
#### 隔离 probe 的精确 Skill 链接授权

默认继续拒绝 Skills 根内的符号链接，不读取未批准的链接目标。授权只适用于本次隔离宿主投影：原链接保留，明确批准的物理目录复制为临时环境中的普通目录；安装、迁移、清理与通用 nofollow 策略不变。授权不允许缩减 expected Skills，不替代真实宿主 Skill／MCP 注册检查，也不证明 `live_reload`。

只在已展示并批准的宿主与 Skills 根范围内，为具体链接准备授权。下列 `--target-path` 是**允许读取该物理目录内容**的明确输入；不是安装或宿主启动授权。目录必须使用不经过链接／reparse point 的物理绝对路径，不能用通用 `resolve()` 放宽用户路径。

```bash
python scripts/onboard.py upgrade --phase authorize-link \
  --plan /abs/private/vault/upgrade-plan.json \
  --host omp-default \
  --skill-path /abs/skills/example-skill \
  --target-path /abs/physical/example-skill \
  --output /abs/private/vault/example-skill-authorization.json --json
```

本阶段不启动宿主、不修改原链接；默认只向 stdout 返回授权，`--output` 仅在原计划的私有 vault 中新建文件，拒绝覆盖。`--host` 必须是计划封存的宿主 ID，`--skill-path` 必须是其所选 Skills 根的直接子链接；目标 `SKILL.md` 的身份须匹配该 Skill。原始链接文本、链接对象身份、目标目录身份与完整内容摘要共同绑定到原 `plan_id`；授权摘要不是签名，不要求普通用户创建密钥对，授权文件必须由操作者控制。

准备授权时先比较链接文本的纯路径拼写与明确批准的物理目标；不匹配即拒绝，不先探查原链接目标的元数据，避免未经批准的 UNC／网络路径访问。拼写相同只是预检，不产生权限证明；随后仍沿原始文本逐组件执行 nofollow 检查，保留 `..` 前的隐藏链接拒绝。

读取并确认授权记录后，在原 verify 命令上追加 `--probe --yes --link-authorization`。多个授权路径使用逗号分隔；参数仅用于 probe，缺少 probe 或不匹配原计划／宿主均拒绝：

```bash
python scripts/onboard.py upgrade --phase verify \
  --plan /abs/private/vault/upgrade-plan.json \
  --receipt /abs/private/vault/upgrade-receipt.json \
  --probe --yes \
  --link-authorization /abs/private/vault/example-skill-authorization.json --json
```

授权只在当前对象和摘要仍匹配时有效；链接即使以相同文本重新创建，或目录以相同内容替换，也必须重新审查。无法证明对象身份、嵌套链接、特殊文件、错误 Skill 身份及复制漂移均停止。过期记录不自动刷新；重新批准时使用新的输出文件，旧证据保持不变。磁盘、runtime、host 与 `live_reload` 继续分别报告，物化成功本身不等于宿主加载成功。

对象绑定包含 `device`、`inode` 和纳秒级 `ctime_ns`，不把被文件系统复用的 inode 号码独自当作原对象证明。授权文档应原样消费，不经会截断大整数精度的工具重写。

多个宿主可以共享同一 Skills 根，但每个宿主须各自准备授权并在同次 verify 中提供；仅拒绝同一宿主与逻辑路径的重复授权，不把一个宿主的授权借给另一个宿主。相对链接中的 `..` 逐级按 nofollow 证明；Windows 普通盘符／UNC 与对应 `\\?\` 拼写只用于等价比较，仍保留原始链接文本和对象身份。未知设备命名空间、尾点／尾空格歧义保持拒绝。

`SKILL.md` 身份与封存快照中的同一文件摘要绑定，私有副本再次验证身份，已授权 Skill 不能从 expected 集合静默消失。上述检查使用既有基于路径的快照／复制原语，不是跨进程原子文件系统事务，也不保证其他进程在检查完成后不再修改对象；操作者须控制授权文件和输入目录。

持久行为规格沿用本仓 Markdown 约定，中文场景与 English Given／When／Then；自动化映射为 `tests/test_sbtd_probe_links.py` 及既有 `tests/test_sbtd_upgrade_hosts.py`：

| 场景 | Given / When / Then |
|---|---|
| 未授权目标不访问 | Given 所选根含链接且未提供对应授权；When 请求隔离 probe；Then 拒绝该投影，不跟随链接读取目标，不改原链接 |
| 精确批准只物化投影 | Given 批准绑定原计划、宿主、逻辑路径、原始链接文本、物理目录及身份／摘要；When 所有绑定仍匹配；Then 在隔离目录复制普通 Skill 目录，并完整核对宿主实际加载 |
| 共享根按宿主授权 | Given 两个宿主共享同一个链接 Skill；When 分别提供绑定各宿主的有效授权；Then 两个宿主均可验证，授权不跨宿主借用，同宿主重复仍拒绝 |
| 授权与现场不符 | Given 授权属于其他计划／宿主或链接／目标已替换；When 消费授权；Then 拒绝，不自动刷新批准或改写旧计划／回执 |
| 不安全嵌套仍拒绝 | Given 批准的目录含嵌套链接、特殊文件或不安全路径；When 准备或消费授权；Then 拒绝，不递归扩大访问范围 |
| 身份与封存内容一致 | Given Skill 身份已检查；When SKILL.md 在封存前删除或替换；Then 不签发与该身份不符的授权，私有副本也不能省略已授权 Skill |
| Windows 原生链接文本 | Given readlink 返回合法扩展盘符或 UNC 拼写；When 批准相同物理目录；Then 在 nofollow 和对象身份均匹配后接受，原始文本不改；未知设备路径仍拒绝 |
| 复制漂移不接受 | Given 复制前后链接、目标身份或内容出现变化；When 完成投影检查；Then 不启动宿主或不发布成功结果，保留原链接与原件 |

Bash 入口为 `bash install.sh upgrade ...`，PowerShell 为 `./install.ps1 -WorkflowMode upgrade ...`；工作流参数直接转发，不运行普通 onboarding。恢复也由两入口转发。

PowerShell 的 `-DryRun` 只适用于普通安装。与 `-WorkflowMode` 同时使用时，安装器会在转发前拒绝。预览请使用工作流自己的 `--phase plan`；`-GlobalSkillsDir` 只可转发给 `cleanup-legacy`。

### 独立恢复与旧资产退出

```bash
python scripts/onboard.py recovery --phase plan \
  --upgrade-plan /abs/private/vault/upgrade-plan.json \
  --upgrade-receipt /abs/private/vault/upgrade-receipt-<id>.json \
  --output /abs/private/vault/recovery-plan.json --json

python scripts/onboard.py recovery --phase apply \
  --upgrade-recovery-plan /abs/private/vault/recovery-plan.json \
  --confirm-recovery <recovery_id> --json
```

恢复只针对本批实际写过的资源，绑定当前实测后态及原件。展示恢复清单后另行确认；后态漂移时保留用户内容并阻断。不自动删除备份，也不承诺恢复旧运行时可用。恢复重试使用返回的累计 `--recovery-receipt`。升级恢复参数不能与 migration 恢复参数混用。

已确认的 restore 意图之后，目标 `absent` 是既有恢复续作窗口，不要求额外“删除完成”checkpoint；这不是覆盖未知非空内容的授权。当前内容与可接受续作状态不符时仍停止，保留备份和冲突内容。

目录恢复按步骤身份选择同父退役路径。该处有残件时，无论目标已恢复到原件字节或已不存在，都停止并报告；保留现场供人工核对。POSIX 目录恢复还要核对备份根模式，不能仅凭内容摘要完成续作。
恢复预检因退役对象而阻断时，错误中的 `retained_evidence_id` 对应本计划私有备份根下的 `recovery-preflight-<id>.json`。文件包含 `plan_id`、`recovery_id`、`step_id` 和 `retained_refs`，不是恢复成功回执，也不授权删除。保留私有文件；无需把路径或内容贴到公开报告。

**历史信任边界：** 操作人明确选择且独占管理的已有私有 vault 是受信历史来源。摘要和相互引用验证一致性，不是签名认证；不能防御有 vault 写权限的人整组一致伪造计划、回执、意图与 checkpoint。不得从未知来源接收整套 vault 并据此自动删除文件。来源或控制权存疑时停止恢复，人工核对原件及操作记录。本流程不创建独立签名密钥或后台信任服务。

执行始终绑定当前受信 Onboard 包；包内容在独立升级后变化时，旧计划可能返回 `source-stale`，不会自动信任并执行 vault 内历史代码。保留旧失败证据，使用可信原包核对或重新规划。生成缓存不改变载荷对齐，但恢复仍保护完整当前内容；新增缓存不自动归本批所有。恢复资源后保留空父目录，避免把并发创建的用户目录误删。

源包与安装目标具有包含关系本身不构成全面禁令，仍按内容、目标冲突与分阶段执行边界判断。嵌套安装后，原 bootstrap 可能因自身树内容改变而变成 `source-stale`；应从本次安装的**同基线规范 Onboard 副本**继续重试／恢复，而不是据此执行 vault 内历史代码或放宽基线校验。

九个退役 GitNexus Skills 纳入现有独立 `cleanup-legacy` 身份检测：`gitnexus-cli`、`gitnexus-debugging`、`gitnexus-exploring`、`gitnexus-guide`、`gitnexus-impact-analysis`、`gitnexus-pdg-query`、`gitnexus-pr-review`、`gitnexus-refactoring`、`gitnexus-taint-analysis`。仅在所选根的直接子目录且自身 `SKILL.md` 名称相符时成为候选。没有前缀删除，不卸载 CLI，不删除 `~/.gitnexus`、未选项目索引、历史运行时或备份；清理计划、独立确认和完整原件保护沿用 Cleanup Runtime。

### 升级行为验收场景

本仓库以 Markdown 场景映射现有 unittest，不生成 `.feature`。场景正文中文，结构关键词英文。

| Scenario | Given / When / Then |
|---|---|
| U01 只读完整盘点 | Given 空选定目录；When plan；Then 返回完整 catalog 载荷与摘要，目标和 vault 无新增 |
| U02 合法旧壳不冒充当前 | Given 名称合法但正文或辅助文件不同；When plan；Then 报告缺失、不同、额外文件和未知漂移 |
| U03 升级收敛 | Given 明确替换差异；When apply 后 verify；Then 受管载荷与同基线全新安装等价，原件保留 |
| U04 定制保留 | Given preserve 决定；When verify；Then 报告例外而非完全对齐 |
| U05 多域隔离 | Given 多域与共享根；When apply；Then 共享资源只写一次，未选域不变 |
| U06 前态变化拒绝 | Given 计划后源或目标改变；When apply；Then 不覆盖并报告冲突 |
| U07 重复执行 | Given 上次已完成且后态未变；When 重试或重新计划；Then 不重复改写与制造备份 |
| U08 故障恢复 | Given 部分失败或写后中断；When 续作或确认恢复；Then 记录真实后态且保护原件和用户新增 |
| U09 自升级隔离 | Given 当前包属于更新集合；When apply；Then 独立已校验包执行，载荷不混版 |
| U10 混合配置保护 | Given 其他 MCP 与注释；When 退役已确认条目；Then 保留无关内容，未知归属不授权写入 |
| U11 分层验收 | Given 文件对齐但未有真实宿主证据；When verify；Then disk 与 host 分开，host 不冒报通过 |
| U12 退役身份 | Given 精确旧名及同名异身份目录；When cleanup；Then 仅获批且身份通过者可退出，冲突保留 |
| U13 PATH 与 MCP 分离 | Given 所选 profile；When 确认升级；Then 不插入 PATH 块、不创建 MCP 注册 |
| U14 路径安全 | Given 中文/空格路径或 symlink/junction/重叠目标；When plan/apply；Then 合法路径正确处理，越界拒绝 |
| U15 脱敏输出 | Given 配置含私密字段；When 计划、验证或错误；Then 不打印原始配置或凭据 |
| U16 输入与编码边界 | Given UTF-16 profile 或非规范宿主配置目标；When plan／apply；Then 保留 profile 原字节，不用未证实目标执行写入 |
| U17 真实探测证据 | Given 选定的 Skills 与支持的宿主；When 显式 probe；Then 区分实际发现与预期；OMP 使用 `get_available_commands` 返回的结构化项目，RPC 有共同期限 |
| U18 物理路径边界 | Given 物理路径别名、大小写敏感目录或父目录中的无关链接；When plan／apply；Then 同一资源只绑定一次，不合并不同目录，不递归读取无关兄弟，根路径包含判断正确 |
| U19 状态与失败入口 | Given 写后证据失败、平台别名或混合域状态；When CLI 返回／verify；Then 保留绑定批次的 checkpoint 与实测／unknown，平台统一，blocked 不被 drift 掩盖，合法无关 MCP 与非法配置区分 |
| U20 冲突目标别名 | Given 同一既有定制 AGENTS 的不同大小写物理别名分别声明 replace／preserve；When plan／apply；Then 写入前拒绝重叠，原文件及 vault 不变 |
| U21 决定与依赖别名 | Given 已选配置／profile／Onboard 子目录的真实别名或继承输入别名；When 绑定决定／预检；Then 合法决定绑定封存目标，依赖写入冲突在任意目标修改前拒绝 |
| U22 协议边界 | Given data-only method 回复、缺失／不支持 MCP 协商版本或异常关闭；When probe；Then 不报告 verified；支持的协商版本可正常使用，缺失宿主方法脱敏报告 unsupported |
| U23 Profile 兼容性 | Given BOM、Unicode 路径或登录守卫；When upgrade／probe；Then 不执行、不改写已有 profile，不新建缺失的 profile |
| U24 受控 CLI 拒绝 | Given 未授权 probe 或无法展开的用户目录；When CLI；Then 返回满足 failureDocument 的脱敏拒绝，前者不读取 plan |
| U25 写入归属保护 | Given intent 后明确记录未写入且用户内容恰等于 desired；When retry／用旧 checkpoint recovery；Then 不认领或删除用户内容；有 intent 的未知现场阻断恢复，不静默空恢复成功 |
| U26 宿主配置隔离 | Given 真实项目存在未选 Codex MCP／配置；When 授权隔离 probe；Then 不加载项目配置，只验证选定的宿主协议和 Skills |
| U27 缺失 Unicode 别名 | Given APFS 下缺失目标的 NFC／NFD 等价拼写及 preserve；When plan／apply；Then 目标写入前拒绝重叠，不改变 preserve 现场 |
| U28 配置与安装目录重叠 | Given 宿主配置位于待替换的 Skill 内；When 预检；Then 在替换前拒绝，保留配置 |
| U29 既有 Profile 与路径编码 | Given 非空 BOMless PowerShell profile 或 Unicode 路径；When verify／probe；Then profile 字节保持，协议按实际编码处理 |
| U30 有效域与状态汇总 | Given OMP有效继承旧入口、非文件配置或不支持的host RPC；When verify；Then legacy按有效选定来源报告，非文件unknown，unsupported不降为unverified |
| U31 封存范围稳定 | Given 缺失Skills根与AGENTS路径是大小写／规范化别名；When plan；Then 写前拒绝范围重叠，合法范围在创建目录后仍可重试／恢复 |
| U32 隔离依赖一致 | Given 仅父解释器user-site可见的依赖或执行解释器不同于计划时；When plan／apply；Then 在目标和vault写入前确认当前隔离解释器可用性，否则受控拒绝并引导准备依赖 |
| U33 POSIX 换行保全 | Given 带 CRLF 注释的 Bash/zsh profile；When upgrade／probe；Then 不写 PATH，不加载 profile，原字节不变 |
| U34 Shell 入口边界 | Given 非 ASCII 的 npm shim 或 shell 包装器；When probe；Then 不执行未知包装器，不将文本匹配作为宿主通过 |
| U35 RPC类型与版本 | Given Boolean ID或MCP缺失／错误jsonrpc版本；When probe；Then 不获得verified，合法Number ID与Codex兼容保持 |
| U36 未发现不等于不存在 | Given OMP 的有效注册来源未能确认；When verify；Then 报告未验证，不把无证据当作没有旧注册，也不通过读取或执行 shell profile 推断 PATH |
| 启动器状态未证实 | Given 注册归属已证实，但不能确定启动器存在还是缺失；When 预览退役；Then 保留注册，不给出该项的删除确认 |
| 已完成清理后的历史验证 | Given 有受信的 rc.2 部署沿革和完整私有原件，但现场已无 `.trellis`；When 执行历史 verify；Then 分别报告候选缺失和其他资源的核验结果，不把缺失当作已授权清理的证明 |
| 组合 reset 与并发回退 | Given 同一次 reset 已退役注册、尚未撤回启动器；When 另一进程请求回退；Then 不允许它在启动器撤回前恢复注册 |
| 旧失败记录的恢复 | Given rc.2 升级失败记录声称发生写入，但缺少可归属的发布证据；When 恢复时发现同字节文件；Then 保留现场文件，不将其认作本次写入 |
| 旧调和记录及其重试 | Given rc.2 的 `reconciled` 或 `skipped-complete` 记录只有匹配字节，没有可归属的发布证明；When 请求回退该项；Then 保留现场，不用状态名称代替发布证明 |
| OMP 会话退役范围 | Given 选定会话的相对 agent 目录或项目 dotenv 使注册目标不明；When reset 将替换目录或退役已缺失的启动器注册；Then 不按启动 Onboard 的目录猜测目标，不改注册或受影响的 Skill |
| OMP 空白目录覆盖 | Given 独立退役的 agent 目录覆盖值仅含空白；When 根据会话配置确定目标；Then 按未设置该变量处理，其余归属和确认要求不变 |
| Windows 私有证据 | Given 私有 vault 的访问规则不向文件继承；When 退役创建备份或日志；Then 新文件本身必须先具备可验证的私有权限，否则不写入原件或日志内容 |
| 目录恢复发布 | Given 前驱已在预检通过后变化；When 恢复准备发布新目录或替换目录；Then 在发布前重新核验，不能证明前驱状态时不发布 |
| 退役目录回滚 | Given 已确认的 cleanup-legacy apply 已把闭集候选备份到私有 vault；When rollback 使用同一 plan 与匹配 receipt；Then 原件字节回到原路径，闭集外目录保持不动 |
| 安装器只读预检 | Given Python 从项目目录启动；When 根安装器加载预检；Then 只从受信的解释器和包路径导入，在修复 CLI 前展示退役计划 |
| 首次 OMP 菜单 | Given 正常初始化时尚无 OMP 根；When 操作者确认菜单首次创建该根；Then 在已核对的目标补齐规则镜像，不覆盖其他人已写入的规则 |
| 独立清理的会话范围 | Given OMP 会话可能将相对覆盖值解析到不同路径；When 预览或消费清理计划；Then 未证明范围前不签发或消费退役确认 |
| Windows v2 转换日志 | Given 私有父目录的权限不向子项继承；When 创建、更新或消费日志；Then 先证明日志本身私密，不能用父目录权限代替 |
| 只读 Git 盘点 | Given 选定工作树使用 split index；When 绑定的部署、调和或核验读取跟踪状态；Then 不修改真实索引或共享索引的时间戳，Windows 临时副本写入前须私密 |
| 部分部署与调和 | Given 一项部署失败但其他项目已写入；When 发布回执；Then 只认领有证据的成功项及共享依赖，不以局部成功替代完整的调和或验证 |
| 存档观察 | Given 旧项目绑定空平台列表但后来出现新宿主目录；When 只读 D7 核验；Then 不将新目录纳入旧范围，继续独立资源的核验，不授权新部署 |
| Windows 转换日志的并发修改 | Given 已有私有日志即将更新；When 现场已变化或目标名被其他写入者占用；Then 不覆盖新内容，保留可核对的原件，不宣称更新成功 |
| 部分部署的批准候选 | Given 批次中有失败项目且其独立批准文件已漂移；When 为成功项目发布回执；Then 仍验证全批结构，仅复核成功项目及其依赖的实时证据；共享或成功项的证据不符仍阻断 |
| 第 2 版清理结果范围 | Given 回执列出不属于已确认转换的资源；When 校验成功或未解决的结果；Then 以受控契约错误拒绝，不把该资源纳入恢复或排除项 |
| 确认后的首次 OMP 镜像 | Given 计划绑定了首次镜像且经批准的安装先创建其父目录；When 菜单提交；Then 重新核对已批准目标并保留镜像决定，不覆盖新出现的用户规则 |
| 显式 OMP 域 | Given 所选自定义域不依赖默认 `.omp`；When 验证继承或探测；Then 只检查所选域及其实际依赖，不因无关默认目录阻断 |
| 退役的本地输入 | Given 选定 OMP 项目可能从 dotenv 加载不同注册或命令无法识别；When 预览和应用；Then 不使用未证明的输入授权写入，无关清理仍独立判断 |
| 普通 Skill 的执行入口 | Given 待替换 Skill 不含旧启动器；When npm 入口无法确定，或 Node 的本地文件 URL、npm 本地包指向该 Skill；Then 预览拒绝，撤回后才出现同一注册也须归还原件；普通尾随数据不阻断 |
| workspace 与探针的包身份 | Given npm 在已知目录启动并选择 workspace；When 本地目录包与待替换树无交集；Then 不将包来源按 workspace 解析，无法确定的相对子入口仍阻断；探针只按完整 registry 包身份识别 `@nanonets/graft`，不误拦其他命名空间的同名包 |
| npm 子入口与来源分类 | Given 普通 Skill 被 npm 子解释器、显式 `--node-options` 预加载或带包名的本地目录引用；When 预览或撤回后复查；Then 保留该 Skill，不能证明子入口时也不发布；远程 tarball 不需要本地 cwd，独立检查子命令；带空格的 registry 版本范围不改变探针判断的包身份 |
| 直接 Node 与生命周期 | Given 直接 Node 入口、注册 `env.NODE_OPTIONS` 或 npm 生命周期依赖待替换 Skill，或其执行入口无法证明；When 预览或撤回后复查；Then 保留原件，不披露环境值，不执行注册脚本；非执行查询不因脚本数据阻断 |
| 隐式本地包与 GitHub 来源 | Given `npx ./tool` 未封存调用 cwd 或有明确的目录依赖；When reset；Then 与相同 `file:` 来源使用同一保护；GitHub `owner/repo` 与 `github:owner/repo` 不要求本地 cwd，但继续核对子命令；`./owner/repo` 不按远程处理 |
| 不透明的 Node 启动依赖 | Given 注册使用裸模块预加载、Node 环境文件、后续命令继承的 `NODE_OPTIONS` 或未展开的 OMP 执行路径；When 预览或撤回后复查；Then 无法证明无关就保留原件，不读取 dotenv、不披露选项内容，不把尾随数据当作入口 |
| 安装生命周期与探针 cwd | Given npm 安装可能执行脚本，或宿主通过 argv／环境指定相对执行路径；When reset 或探针检查；Then 区分脚本执行与只读查询，按实际提供方的有效 cwd 比对两种路径，不能证明基准目录时不使用验证器的 cwd |
| 修复既有 Skill | Given 无效的 Skill 目录内仍有选定宿主使用的脚本；When `init` 预览或即将发布修复；Then 保留原件与注册；有效目录继续跳过，新目录可创建，无关的数据参数不阻断 |
| 空范围显式探针 | Given 已选 Codex 或 OMP 但未提供可核验的项目根；When 请求 `upgrade verify --probe`；Then 不启动宿主，返回阻断及原因；不带探针的磁盘核验不变 |
| 探针账户选择 | Given Codex 注册明确指定 HOME，或 OMP 的绝对 agent 目录拼写近似标准 profile；When 解析启动路径；Then 使用能证明的账户、覆盖目录和提供方 cwd，不读取其他账户或以大小写折叠证明身份 |
| 条件链后的环境清除 | Given POSIX 条件链可能更改 `NODE_OPTIONS`；When 链结束后无条件清除该变量；Then 后续独立命令不继承已清除的值；仅在条件分支中清除仍不能证明无依赖 |
| 清理准备的残留物 | Given Windows v2 清理在删除前演练或制作私有原件时失败；When 返回失败收据；Then 记录本次实际保留的路径供人工核对，不把半成品当作可恢复备份 |
| 部署 smoke 的处置失败 | Given `check-projects` 子进程已结束但临时目录未成功处置；When 返回部署诊断；Then 区分运行与清理阶段，不签发成功证据 |
| 退役备份的独立核验 | Given 一项退役的原件缺失或漂移；When upgrade 只读核验；Then 将该项报告为阻断，继续观察无关资源，apply 和恢复的原件要求不变 |
| 最终调和核对 | Given 最终扫描后前驱验证或清理回执已变化；When 调和发布证据；Then 锁内重新核对前驱，不发布成功回执 |
| 项目保护写入范围 | Given 项目计划不需要新增保护；When 验证仅项目操作；Then 接受合法零写入，拒绝额外的 `.gitignore` 写入 |
| 免写入模板的部分部署 | Given 只有失败项目依赖的免写入模板发生漂移；When 为独立成功项目发布回执；Then 不回读无关模板，成功项目的目标、模板和共享证据仍须匹配 |
| 探针与磁盘结果分离 | Given 已绑定的退役备份缺失或漂移；When 请求 `upgrade verify --probe`；Then 不启动探针，报告阻断原因并保留其他独立磁盘结果，不增加恢复权 |
| Darwin 临时 Git 元数据 | Given 迁移盘点或绑定 smoke 需要独立索引；When 在临时目录打开复制目标；Then 先用原生 ACL 证明目录和打开的目标私密，再写入数据；不能证明则拒绝，不修改真实索引 |
| Windows v2 厂商清理原件 | Given 本次转换已绑定 `.trellis` 的私有原件；When 准备厂商清理；Then 不向未经逐项权限证明的副本写入原件内容；依据不足时不调用卸载，v1 规则不变 |
| Darwin 历史 ignore 重放 | Given 历史验证需要用 Git 重放原始规则；When 临时位置位于某个选中 checkout 内，或临时目录链、打开的目标文件不能证明私密；Then 不在那里写入规则内容，不改工作树；只在已证明安全的位置重放 |
| Darwin 旧版厂商备份 | Given 厂商清理需要备份原件；When 新建或复用备份目录并复制文件；Then 在写入内容前核验 vault 至目标的目录和打开文件的原生 ACL；不能证明私密时保留原件，不启动卸载 |
| 厂商清理末次现场检查 | Given 已完成备份且仍在验证备份树；When 现场 `.trellis` 增加不属于原件的内容；Then 保留现场，拒绝启动卸载 |
| Darwin v2 非厂商原件与恢复 | Given 转换包含普通 Skill 树；When 复制原件、恢复权限或发布；Then 在写入前证明目标私密，在放宽暂存内容权限及发布前复核外层目录；不确定时拒绝 |
| handoff 规则重放 | Given 需重现历史 ignore 规则；When 选择临时区并写入规则；Then 临时区不在选定工作树内，规则写入前核验目录链及目标文件 |
| Windows handoff 重放 | Given 选定工作树含嵌套 ignore 规则或 split index；When 核验 handoff；Then 仅在选定工作树及 Git 管理目录外的私有临时区重放规则，保留嵌套优先级，不改写现场索引；无法证明子目录私密时，在写入规则前拒绝 |
| 安装器目标与启动依赖 | Given 配置被重定向到未经确认的路径，或相对启动入口缺少可证明的会话目录；When 写入 MCP 或撤回启动器；Then 分别拒绝未绑定目标、保留未决依赖，不把普通数据参数识别为启动入口 |
| 直接绑定 smoke 拒绝 | Given 所选根不符合绑定范围；When 运行只读检查；Then 在读取可选项目元数据前拒绝，不在阻断报告中返回脚本文本 |
| Linux 最终备份复核 | Given 退役计划已确认但所绑定的原件在执行期间丢失或漂移；When 即将移除或替换现场文件；Then 不执行该变更，不报告其成功 |
| OMP 安装源与目标身份 | Given 菜单将调用旧写入器，或新建父目录的身份无法确认；When 安装器准备写入可选配置；Then 拒绝写入，不接管同名目录；兼容源与已绑定目标仍可使用 |
| 厂商卸载授权与现场 | Given Windows 正在核验原件，或 macOS 正在重算厂商计划；When 现场或批准范围发生变化；Then 不启动卸载，保留现场及备份 |
| macOS 独立清理与后续恢复 | Given 需备份非厂商原件或从原件恢复文件、目录；When 私有目录链或目标文件权限无法证明；Then 不写入原件内容，不发布恢复结果 |
| handoff 的 Git 保护依据 | Given 工作树的大小写设置与暂存卷不同，或仅用户级规则忽略 handoff；When 验证私有交接路径；Then 按目标工作树及其自身规则判断，不将环境级忽略当作发布许可 |
| Windows checkpoint | Given 候选 checkpoint 的权限或已发布路径发生变化；When 准备替换或释放上一份记录；Then 停止并保全已验证的记录，不把发生漂移的候选作为可信回执 |
| 后续部署的原包 | Given 旧 Onboard 已绑定到备份；When 撤回原包或处置已保全的原包前备份不再可验证；Then 恢复或保留原包，不声称替换成功 |
| Windows 部署备份目录 | Given 需要保全现有部署目标；When 创建缺失的备份子目录或复用已有目录；Then 新目录在创建时即设置私有 DACL，已有目录只验证、不改权限；无法证明私密时不写备份或撤回现场 |
| Windows 原包备份副本 | Given 升级或部署需要保全现有包；When 在 vault 创建目录树副本；Then 备份根、嵌套目录和新文件都在创建时取得私有权限，文件在写入内容前通过校验；不修改现场包、已撤回原件或既有副本的权限来使校验通过 |
| 原生退役的最后凭据 | Given 独立退役意图、升级原件或所需 Windows 权限副本不再完整；When 操作即将发布或处置最后原件；Then 停止并保全可恢复对象，不为未完成的写入签发成功回执 |
| 显式观测域与 reset | Given 操作者明确选择一个配置域但没有可撤回的启动器或回执；When reset 的写入覆盖该域；Then 拒绝覆盖，不把观测授权扩大为写授权 |
| Windows OMP 探测副本 | Given 启动隔离探测需复制 Skill；When 不能证明实际目标目录链和已打开目标文件的 DACL；Then 拒绝复制内容，不启动此次探测 |
| handoff 与继承的大小写设置 | Given 仓库自身不能确定 Git 的有效大小写设置；When 核验私有 handoff；Then 不依赖用户排除文件，不把只在一种可能设置下成立的规则当作保护 |
| 部署与升级的原包 | Given 替换 Onboard 或含启动器的 Skill 需要完整原包；When 备份在撤回后或处理后续成员时失去可用性；Then 不得丢失最后一份完整可核验的原包，不凭部分树声明可恢复 |
| 独立退役与完成见证 | Given 注册即将撤回或替换；When 持久意图、原件或完成记录不能绑定；Then 保全原件以及已经测得的真实见证，不把未完成的操作写成成功 |
| 主平台域与显式域 | Given `init` 修复或 `reset` 的写入可能覆盖已选域中的有效注册；When 预览或即将写入；Then 重新核验相关域，拒绝覆盖，未选域不获写授权 |
| 升级源与首次 OMP 安装 | Given 旧流程源仅支持只读检查，或首次安装已绑定的父目录发生变化；When 请求升级写入或继续安装 Skill 与规则；Then 不向旧引擎或替代目录写入，独立的只读检查不因此获得写权限 |
| 厂商卸载最后一次核验 | Given Windows 正在核验现场，或 Linux 独立清理正在核验备份；When 保留资产的授权或现场文件发生变化；Then 不启动厂商卸载，保留变化后的现场及原件 |
| Darwin 升级及 v2 目录清理 | Given 即将发布退役编辑或移除文件、目录；When 备份及必要原生权限证明无法覆盖最终变更；Then 不丢弃仍可恢复的原件，不为未完成的变更签发成功回执 |

### 退役技能清理场景

本仓库以 Markdown 场景映射可观察行为，不生成 `.feature`。场景正文中文，结构关键词英文。字段名与 [Retired Skills](#retired-skills) 一致。

| Scenario | Given / When / Then |
|---|---|
| 只读报告 | Given 选定 Skills 根上有指纹匹配的闭集目录，以及闭集外目录；When `check`、`plan`、`init`、`reset` 或所选 upgrade Skills 根返回 JSON；Then 该根给出 `retiredSkills.candidates` 与 `retiredSkills.blocked`，`outsideClosedSet` 为 `not-inspected`，不逐条列出闭集外目录，且这些命令不删除目录 |
| 用户自装与改动副本 | Given 闭集名称存在，但字节不是已发布安装指纹；When 上述命令或 `cleanup-legacy --phase plan`；Then 该项只进入 `blocked`，`reason` 含 `fingerprint`，磁盘不变 |
| 符号链接 | Given 闭集名称本身或其内部路径是 symlink；When plan；Then 该项 `blocked`，`reason` 含 `link`，不跟随链接 |
| 未确认不写入 | Given plan 只有候选、没有 blocked；When apply 未带当前 `plan_id`；Then 目标与 vault 均无新写入 |
| 确认后私有备份再删除 | Given 操作者确认当前 `plan_id`；When `cleanup-legacy --phase apply --plan <vault-plan> --confirm-cleanup <plan_id>`；Then 私有 vault 先保存原件，再移除候选；闭集外目录保持原样 |
| 匹配回执才回滚 | Given apply receipt 与该 plan 匹配；When `cleanup-legacy --phase rollback` 确认同一 `plan_id`；Then 原件字节回到原路径。无匹配回执时不恢复 |
| 闭集外不探测 | Given Skills 根还有 `megacave`、`ultracave` 或其他未知目录；When 任一上述报告或 cleanup-legacy plan；Then 这些名称不是单独一行，只由 `outsideClosedSet: not-inspected` 总述，并保持原样 |
| Provider 冲突仍守 audit | Given 官方 Ponytail plugin 已启用；When `check`、`init` 或 `reset`；Then `ponytailProvider.provider` 为 `conflict`，写入 stable 副本前阻断。退役的 `ponytail` 目录不解除冲突，也不代替 `ponytail-audit` |
| 不补装退役名称 | Given 闭集名称缺失；When `init` 或 `reset`；Then 不安装这些名称，仍按既有事务安装 `ponytail-audit` |
