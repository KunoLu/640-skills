---
name: sbtd-workflow-onboard
description: "Manual-only: check, install, reset or align SBTD workflow assets; run authorized migration, cleanup, recovery or Dashboard setup."
disable-model-invocation: true
---

# SBTD Workflow Onboard Skills

Invoke explicitly (for example, `/sbtd-workflow-onboard` or `$sbtd-workflow-onboard`, as supported by the host). A request to use one entry point never authorizes another operation or a wider set of targets.

Use `scripts/onboard.py` from this package. `catalog.json`, `catalog.schema.json`, `templates/`, and `assets/` are part of the same self-contained package. Do not add another discovery entry point or install the source repository’s root rules, documentation or history as templates.

## Select the entry point

| Request | Start here |
| --- | --- |
| Bootstrap Onboard only | [Official Skills CLI Bootstrap](REFERENCE.md#official-skills-cli-bootstrap) |
| Inspect or set up projects | `check-projects` / `init-projects`; [project checks](REFERENCE.md#project-checks) |
| Inspect or set up global workflow | `check`, `plan --action init` or `plan --action reset`; [setup modes](REFERENCE.md#two-execution-modes) |
| Align an existing installation | `upgrade --phase plan`; [upgrade alignment](REFERENCE.md#upgrade-alignment) |
| Migrate, verify, reconcile or recover a legacy batch | [migration runtime](REFERENCE.md#migration-runtime) |
| `sbtd cleanup` / `清理工作流` | Read-only detection first; [cleanup runtime](REFERENCE.md#cleanup-runtime) |
| `sbtd dashboard` / `sbtd ui` | Ask before starting or installing anything; [Dashboard launch](REFERENCE.md#dashboard-launch) |
| Manage external Skills | [required Skills, source policy and promotion](REFERENCE.md#required-global-skills) |

## Bootstrap the package

For a fresh stable bootstrap, use the published stable tag and the [complete npx skills add command](REFERENCE.md#official-skills-cli-bootstrap) with `--skill sbtd-workflow-onboard --global`. The package copy does not run Onboard, install Python requirements, write AGENTS, install other Skills, or initialize projects. Explicitly invoke the installed Skill afterward. From a source checkout, `install.sh` and `install.ps1` are the complete interactive entry points; read [their arguments](REFERENCE.md#public-interfaces).

## Plan and run setup

1. Confirm the platform (`codex`, `claude`, `kimi`, `oh-my-pi` / `omp`, `antigravity` / `agy`), setup mode, selected existing absolute project roots, and whether to write project AGENTS. Do not assume a mentioned path or cwd is a target. Without a project selection, an explicitly empty answer or normal `--yes` means global-only. Read the [project root contract](REFERENCE.md#project-root-contract).
2. If roots were selected, run `check-projects` with all of them and `--skip-project-agents` if applicable. Skip this command for global-only setup. Stop the batch for malformed state, unsafe paths, or protection conflicts. Preserve existing data and do not create a task, bootstrap, handoff or identity by default. Use [developer identity](REFERENCE.md#developer-identity-p1-19) only when separately requested with `--developer`.
3. Before any global repair or write, run the matching read-only `plan --action init` or `plan --action reset`. Stop if the selected host’s native configuration root is missing, even with a working CLI or an explicit rule file; ask the user to initialize it first. Antigravity App-only qualifies with an existing root. `--global-agents-path` selects the only rule file and disables other rule discovery. See [path resolution](REFERENCE.md#paths).
4. Apply only confirmed setup. Project-only skips global discovery and writes. Normal `init` skips valid Skill shells; `reset` reinstalls the required set. Get separate synchronization approval before creating missing rules or replacing custom rules on another host; `--yes` alone does not grant it. Keep the private rules receipt and originals for [rollback](REFERENCE.md#paths). Stop on unsafe overlap or unproved retirement; append only missing project `.gitignore` lines.
5. Retain separate consent for [OMP language tooling](REFERENCE.md#language-tooling-omp-lsp--ast-grep), [project Playwright](REFERENCE.md#playwright), [React Bits](REFERENCE.md#react-bits) and [generic MCP setup](REFERENCE.md#mcp-setup). Never print or persist credentials. Before normal or migration-context init read [Host Wiring and Deployment](REFERENCE.md#codex-and-omp-wiring-and-deployment). Ordinary `init` does not retire host entries. Proven retirement requires the displayed digest, `--yes`, and a private backup root; no graph, Graft installer or managed fence is created.
6. Run [verification](REFERENCE.md#verification) and report actual writes, skips and blocks. Read [Python commands](REFERENCE.md#shared-python-commands) and [reporting](REFERENCE.md#reporting) for JSON and per-project results.

## Keep global installation and invocation separate

Normal setup carries 15 bundled and 15 required external Skills. See [the installed set](REFERENCE.md#required-global-skills) for the six manual-only bundled Skills and the 9 + 6 automatic quota. `home` installs with the bundle but runs only on explicit invocation; on OMP use native `/skill:home <args>`, not a Markdown wrapper. See [Home Repo](REFERENCE.md#home-repo). Examples of required external entries with separate activation or provider boundaries:

- `i-have-adhd` is installed but never automatically activated.
- `ponytail-audit` is manual-only; a proven enabled official plugin blocks setup. Never change the plugin to bypass the [provider conflict](REFERENCE.md#ponytail-provider-boundary).

Default `auto` and `stable` install offline from the reviewed manifest and overlays. Only explicit `upstream` opts into upstream evaluation; failure does not fall back. Keep required dependencies, licenses, transaction outcomes and any failed recovery path. Retired Skills are only reported; use the separately confirmed [retirement flow](REFERENCE.md#retired-skills) to remove a proven copy.

Runtime workflow gates become active only after normal `init` / `reset` writes the global rules and installs the required set. Every completed external `grill-with-docs` session requires a separate `book-ddd-distilled-modeling` review in every mode. `strict` starts with a `Book Gate Plan`; follow the [full gate contract](REFERENCE.md#workflow-gate-activation). For existing task state read [state](templates/skills/sbtd-task/references/state.md); for libraries read [TaskStore](REFERENCE.md#task-state-library-p1-17) and [routing/handoff](REFERENCE.md#routing-and-handoff-helpers-p1-18). A package copy neither installs Python dependencies nor proves host loading.

## Existing environments

- **Upgrade:** collect only explicit Skills roots, AGENTS targets, host domains and optional shell profiles. Preview exact baseline and targets; seek consent for `apply --yes --confirm-plan`. Read-only `verify` is disk proof; `--probe --yes` requires separate permission. Keep linked Skills unless [precisely authorized for an isolated probe](REFERENCE.md#probe-skill-link-authorization). Recovery has its own reviewed plan; preserve the original private vault. Do not run a historical executor simply because its bytes match. Do not treat upgrade or probe as permission for cleanup, sync, hooks, plugins or runtime removal.
- **Migration:** use a private vault, immutable manifest and explicitly approved candidates. Preserve originals and receipt history. `verify` does not deploy or clean up; `reconcile` observes fresh `current-state` evidence without claiming historical execution. Exact-layout compatibility, generated ownership pins, signed mixed-rule approvals, deployment and retry are defined in the [migration runtime](REFERENCE.md#migration-runtime).
- **Cleanup:** after verified migration, display both batch-sealed and freshly planned candidates before requesting one confirmation. The trigger alone grants detection and planning only. Run approved batch cleanup first; if it changes overlapping originals, refresh the remaining list and use the current `plan_id`. Reuse approval only when the scope and effects are unchanged or bound receipts prove the only omissions; additions or altered effects require new consent. Unexplained drift or failed proof stops execution. Keep backups and distinguish batch recovery from standalone rollback; see the [cleanup runtime](REFERENCE.md#cleanup-runtime).

## Report evidence, not inference

Report per-project paths and status, `graftRetirement` separately from setup, and `retiredSkills` separately from removal. Preserve `requiredExternalInstall` and rollback details when applicable, even on failure. Keep disk alignment, protocol, actual host loading, deployment, cleanup and release conclusions separate; neither a valid plan nor a copied Skill proves a real-host or Windows run.
