<div align="center">

# SBTD Workflow

**Reusable agent rules, skills and onboarding for evidence-driven development.**

[![Bundled skills](https://img.shields.io/badge/bundled_skills-15-7c3aed?style=flat-square)](#skills) [![External skills](https://img.shields.io/badge/external_skills-15-0d9488?style=flat-square)](#external-skills) [![License](https://img.shields.io/badge/license-Apache_2.0-blue?style=flat-square)](LICENSE)

**English** · [简体中文](README.zh.md)

[Install](#install) · [Usage & prompts](#usage) · [Workflow](#workflow) · [Skills](#skills) · [Reference](#reference)

</div>

SBTD connects **specifications, behavior, tests and domain language**. Your coding agent does the work; the workflow makes scope, permissions and verification explicit.

This repository is a **configuration and Skill source**, not a business application. Onboard supports Codex, Oh My Pi (OMP), Antigravity, Claude Code, and Kimi. Installer support does not prove that each host loads the files in the same way.

> **Stable release: [v2.3.0](https://github.com/KunoLu/640-skills/releases/tag/v2.3.0).** The catalog has 15 bundled and 15 external Skills; 9 bundled and 6 external can route automatically (15 total). See the [English CHANGELOG](CHANGELOG.md) or [简体中文](CHANGELOG.zh.md).
>
> **Upgrading from v2.2.0?** v2.3.0 promotes [rc.3](https://github.com/KunoLu/640-skills/releases/tag/v2.3.0-rc.3) without changing its runtime. Use an explicit [upgrade plan](#onboard-prompts) and separately [preview managed Skill retirement](sbtd-workflow-onboard/REFERENCE.md#retired-skills). Publication does not update or clean up existing installations.

| [New installation](#install) | [Already installed](#onboard-prompts) | [Start a task](#task-prompts) |
|---|---|---|
| Bootstrap Onboard, then review setup | Check, upgrade or initialize another project | Choose a mode and copy a task prompt |

<a id="install"></a>
## Install: start with your agent

### 1. Install the Onboard Skill only

Paste this into your coding agent; replace the target agent if needed:

```text
Install only sbtd-workflow-onboard from the KunoLu/640-skills v2.3.0 tag
into my user-level global Skills directory for Codex, not this project.
First resolve that revision and verify it exists; do not silently substitute main or a v1 package.
Use the official skills CLI and copy the full directory. Show the resolved source and target.
Do not run init/reset, install other tools, or change AGENTS/MCP configuration yet.
```

Prefer the terminal? With Node/npm available, use the [official Skills CLI](https://github.com/vercel-labs/skills):

```bash
npx --yes skills@latest add 'KunoLu/640-skills#v2.3.0' \
  --skill sbtd-workflow-onboard --global --agent codex --yes --copy
npx skills list --global --agent codex
```

Use this command for a fresh installation after the tag is published. If Codex or OMP still relies on a Graft launcher from an installed Skill, keep that copy and follow [Graft retirement](#graft-retirement) before replacing it.

`skills@latest` selects the CLI version, **not a Skill release**. An unpinned repository source reads the default branch, not the latest tag. Pin the source with `'KunoLu/640-skills#<reviewed-ref>'` and select `--skill sbtd-workflow-onboard`. Use an existing v2 tag or reviewed commit, and follow that revision's documentation. **Do not combine a historical v1 package with the v2 setup prompts below**: its initialization may install or invoke the retired Trellis/GitNexus workflow. For v1 data, use the migration prompt below instead of init/reset.

**Bootstrap is not setup.** It copies the self-contained Onboard package; it does not execute `onboard.py`, install the remaining Skills or Python dependencies, configure MCP, or initialize projects. Find the actual installed directory rather than assuming a HOME path. For OMP or another host, confirm its supported Skills CLI agent identifier and discovery path instead of assuming Onboard's platform name is the same identifier.

Onboard-managed setup stores bundled and stable Skill entries under non-discoverable names inside the installed Onboard package. Standalone Skills still use `SKILL.md`. A raw third-party bootstrap copy can expose nested entries before setup; run `init` from that copy, or use a reviewed upgrade to replace a separate older installation.

### 2. Review and initialize selected projects

```text
Use sbtd-workflow-onboard to initialize /abs/project-one,/abs/project-two.
Target platform: codex. These are the existing absolute project roots I want initialized;
install project AGENTS.md in both. First check the installed package's Python dependencies
and show plan --json, including global Skills, global AGENTS and host/MCP targets.
Ask before installing missing prerequisites or applying the plan. After I approve,
run init and report each project's writes, backups, skipped checks and remaining actions.
```

Select `omp` for OMP or `agy` for Antigravity. Separate project roots with commas. Normal setup installs bundled and required external Skills globally; optional tools still need separate approval.

Onboard needs **Python 3.10+** and its declared dependencies for contract/state/migration validation. After reviewing and authorizing dependency installation, run this with the interpreter that will execute the installed copy:

```bash
python -m pip install -r /path/to/installed/sbtd-workflow-onboard/requirements.txt
```

> **Check the write scope.** Start or initialize the selected host before `init` or `reset`. Onboard requires its existing native configuration directory even if the CLI works. Antigravity App-only qualifies with `~/.gemini/config/`; its default Skills destination is `~/.gemini/config/skills/`. Onboard does not install `agy` through npm or write its MCP settings. Use project-only setup to avoid global writes.

The [five-host global rules plan (D6-A)](sbtd-workflow-onboard/REFERENCE.md#global-rules) shows native destinations, path sources, and possible loading conflicts. It does not create configuration roots for absent hosts. `--yes` does not prompt, create missing rules, or replace custom rules on other hosts. Use `--sync-detected-hosts` or approve that scope separately in an interactive run. Skill destinations follow `--global-skills-dir`, then `$AGENT_SKILLS_DIR`, then the selected platform default when a platform is explicit.

`--global-agents-path` selects the only global rules file and does not grant new Skill destinations. Onboard skips identical files, refuses links and permissions it cannot safely replay, and backs up originals in a private vault. Use the reported receipt with `rollback-global-agents --receipt <path> --yes` to restore proven, unchanged writes.

[Bootstrap guide](sbtd-workflow-onboard/REFERENCE.md#official-skills-cli-bootstrap) · [Setup contract](sbtd-workflow-onboard/REFERENCE.md#two-execution-modes) · [Path resolution](sbtd-workflow-onboard/REFERENCE.md#paths)

<a id="usage"></a>
## Usage: copy a prompt for your goal

These are **natural-language requests to your agent**, not new CLI commands. Replace bracketed inputs and `/abs/...` paths. The agent should read local facts first and ask only for missing choices or required authorization.

<a id="onboard-prompts"></a>
### Manage an installation

| Goal | Choose | What it means |
|---|---|---|
| Inspect without installing | `check` / `plan` | Read-only inventory and proposed work; not proof that setup ran |
| First full setup | `init` | Install missing/invalid Skills; preserve valid Skill shells, not necessarily current content; does not install or retire managed host entries |
| Add a project only | `init-projects` | Project AGENTS/ignore and applicable local assets; no global installation or user MCP/hooks |
| Align an existing environment | `upgrade` | Fixed-baseline plan/apply/verify, explicit drift decisions, backups and recovery |
| Deliberately reinstall | `reset` | Overwrite bundled Skills **without backup**, reinstall required externals; not an upgrade recovery protocol, and not permission to delete every matching host entry |
| Move legacy data | `migration` | Approved projections, retained originals and verified receipts; separate deployment authorization; interrupted deployment evidence is reconciled from current state, never backfilled |
| Retire detected legacy assets | `cleanup-legacy` | Display actual candidates, then obtain separate execution consent |
| Restore an authorized batch | `recovery` | Plan and confirm restoration from trusted batch evidence; not a general undo command |

PowerShell `-DryRun` is an installer option, not a preview of a forwarded workflow. `-WorkflowMode` rejects it before dispatch; use the workflow's `--phase plan` to review its proposed effects.

<a id="graft-retirement"></a>
<details>
<summary><strong>Existing projects: removing Graft is a breaking change</strong></summary>

v2.2.0 removed Graft from the workflow. There is no `install-graft` command and no `--graft-*` flag. Replacing Onboard, including with `npx skills add`, can leave a Codex or OMP entry that still names the removed launcher. Host startup may warn. The warning is not fatal, and it is not consent to delete the entry. This section does not claim that your environment has been upgraded or that a host accepted the change.

`check`, `plan`, and `reset` report `graftRetirement` for the selected domain. `status: dangling` means the recognized entry's launcher is missing, **not** that Onboard owns the entry. `verification: proven` requires a bound write receipt and matching live bytes. Unproven or drifted entries stay. If one points to a missing launcher or one about to be replaced, reset and upgrade stop. Retiring a proven entry requires confirmation and a private backup. Global host changes affect every project using that domain.

For an rc.2 backup originally stored in a project, bind a custodian-selected private copy using [`backup_copies`](sbtd-workflow-onboard/REFERENCE.md#codex-and-omp-wiring-and-deployment). The copy must match the original receipt. Windows retirement refuses encrypted files or additional streams or extended attributes that an ordinary backup cannot restore.

**Reset is not cleanup consent.** Preview with `plan --action reset` and the same platform, roots and options. Retirement also requires the displayed `--confirm-retirement` digest, `--yes`, and an existing private `--retirement-backup-root` outside installation targets. Supply the `--retirement-evidence` descriptor from inside that vault. Select the affected Codex or OMP domain before replacing an existing launcher. For a proven project rules fence, reset retires only the fence and skips the template overwrite. If another write would overwrite unproven content, reset stops; exclude the target and preview again.

For a combined reset and retirement, review `graftRetirement.extraDirectoryEffects` too. It lists installation, replacement and removal targets with their pre-reset states. If an external Skill appears or changes after preview, the old confirmation no longer authorizes reset.

Before publishing a replacement external Skill or dropping its old alias, reset rechecks the selected host registrations. A new dependency stops the transaction; rollback does not overwrite an occupied name.
Preview and publication use the same rule: a selected registration that executes a program, script or loader inside the directory prevents its replacement. An ordinary data argument under that directory does not. Update the registration or exclude the replacement before previewing again.
For npm/npx registrations, the selected script shell and a child interpreter's entrypoint or preload count as execution dependencies. Bun entrypoints use its effective `--cwd`. If a relative entry needs a workspace directory the check cannot establish, use an absolute entrypoint and preview again; the check does not run the package manager to discover workspaces.
Reset keeps the Skill when a direct Node entrypoint, a child interpreter, or a package lifecycle script cannot be resolved. It checks preloads in explicit registration `env.NODE_OPTIONS` and npm `--node-options` without reading dotenv or the operator’s environment. `npm run` without an event only lists scripts; for an active event, use a directly observable entrypoint if you need reset to prove the Skill is unrelated.
Use an explicit file path for a Node preload when its package name cannot be resolved statically. `--env-file` and `--env-file-if-exists` can configure startup, so the check keeps the Skill rather than opening the file. POSIX `export NODE_OPTIONS` affects later commands; npm installation lifecycles are not read-only queries. An unresolved OMP placeholder in an executable is not ordinary data.
Implicit local directories (`npx ./tool`) and named local packages (`name@file:…`) use npm’s invocation cwd. HTTPS tarballs and GitHub sources (`owner/repo` or `github:owner/repo`) need no local cwd; `./owner/repo` is local. Node ESM preloads use file URL escaping. For npm `file:` specs, reset protects both interpretations when npm versions differ on escaping.

Retirement runs before Skill installation. Keep `retirementResult` and its private plan, receipt and backups even if a later installation step fails.

If multiple configuration domains use the same launcher, retire their registrations separately. Keep each domain's private approved plan and completion receipt. Before removing the launcher, bind those receipts and recheck the affected domains. If their scope or current state is unclear, leave the launcher in place. Selecting Codex does not authorize discovery of OMP profiles, or vice versa.

For a global registration, no project root is needed. Leave the live rc.2 installation in place. Set `RC3_ONBOARD` to `scripts/onboard.py` in a **separate, reviewed rc.3 copy**; rc.2 does not understand `--retirement-only`. Set `PLATFORM` to `codex` or `omp` and supply that domain's private `VAULT` and `EVIDENCE`. Review the first command's targets before setting `CONFIRMATION_ID` to its `graftRetirement.confirmationId`:

```bash
python -B "${RC3_ONBOARD:?}" plan --action reset --retirement-only --platform "${PLATFORM:?}" \
  --retirement-backup-root "${VAULT:?}" --retirement-evidence "${EVIDENCE:?}" --json
python -B "${RC3_ONBOARD:?}" reset --retirement-only --platform "${PLATFORM:?}" \
  --retirement-backup-root "${VAULT:?}" --retirement-evidence "${EVIDENCE:?}" \
  --yes --confirm-retirement "${CONFIRMATION_ID:?}" --json
```

This leaves the launcher installed. Save `retirementResult.plan_path` and `receipt_path` from each domain for the [separate final replacement](sbtd-workflow-onboard/REFERENCE.md#codex-and-omp-wiring-and-deployment).

Do not use the `reset --retirement-only` pair above for a signed rc.2 migration followup. The OMP followup accepts the private **`cleanup-legacy` plan and completed apply receipt** for the same project set; current bytes alone do not prove that transition. See the [migration command and evidence requirements](sbtd-workflow-onboard/REFERENCE.md).

Before applying cleanup for a followup, inspect the saved plan: each affected registration must be a direct `kind: graft-retire` candidate. If an ordinary MCP cleanup candidate embeds the retirement instead, stop before apply. It can remove the registration without producing a receipt the followup accepts.

Root installers never approve retirement by themselves. When retirement is required, they stop and direct you to this plan/confirm sequence. `--no-mcp` only skips the installer's generic MCP menu. It is not forwarded to Onboard and it is not host wiring.

Ordinary `init` skips valid Skills. It will not replace an invalid Skill if a selected Codex or OMP registration still needs a program, script or loader inside it. A recognized rc.2 primary launcher that was already absent does not itself block repair or authorize retirement; other executable dependencies in that registration still count. A data argument alone is not an execution dependency. If repair is blocked, keep the directory, update the registration and preview again.

On Windows, a file with a named data stream is not a retirement candidate: the ordinary byte backup cannot restore that stream. A source that is too old to support explicit retirement confirmation is refused before onboarding.

For the OMP MCP menu, use an Onboard source that supports the current destination checks. If the installer refuses an older source or cannot bind a newly created parent directory, stop and reselect the source or destination. Do not create the configuration by following the refused path.
If another editor saves `mcp.json` while the menu prepares an update, the installer refuses the stale update. Review the saved file before running the menu again.

For setup or a workflow that writes files, select a complete, compatible Onboard package. Replacing only its entrypoint does not update its writers or probe adapter. An older source may still qualify for read-only inspection. If `init` repair or `reset` cannot establish which selected OMP configuration it would affect, keep the registration and preview with an unambiguous agent directory. Selecting a domain for observation does not authorize retirement.

From the installed Onboard directory, run the plan and inspect its JSON. Only after approving its targets, set `PLAN_PATH` to `cleanup_legacy.plan_path` and `PLAN_ID` to the top-level `plan_id`.

```bash
python scripts/onboard.py cleanup-legacy --phase plan \
  --projects-root /abs/project --backup-root /abs/private-vault \
  --retirement-evidence /abs/private-vault/evidence.json --json
```

Apply the approved plan:

```bash
python scripts/onboard.py cleanup-legacy --phase apply \
  --plan "${PLAN_PATH:?}" --confirm-cleanup "${PLAN_ID:?}" --json
```

Before rollback, review **all successful changes** in the apply receipt. In a mixed cleanup this command also restores eligible non-Graft changes; it is not a Graft-only undo. Continue only if you approve that full restore set. Set `RECEIPT_PATH` to `cleanup_legacy.receipt_path` from the selected apply:

```bash
python scripts/onboard.py cleanup-legacy --phase rollback --plan "${PLAN_PATH:?}" \
  --cleanup-receipt "${RECEIPT_PATH:?}" --confirm-cleanup "${PLAN_ID:?}" --json
```

`--retirement-evidence` is optional on plan and must stay inside the selected vault. Apply may also pass the previous `--cleanup-receipt` for a retry. Rollback restores a retired resource only when the current bytes and permissions still match the recorded post-retirement state. There is no `restore-retirement` command.

If the preview cannot determine whether a registration's launcher is present or absent, keep the registration. A matching ownership receipt alone does not establish that rollback can restore it safely.

For OMP, check the effective agent directory for each selected session, including project `.env.local` settings. A missing launcher does not prove which registration to retire. If reset cannot establish the affected paths, keep the files and preview again with an unambiguous configuration.

On macOS, use a private retirement vault without an extended ACL. Owner-only mode bits alone do not prove that the evidence or original copies are private. If the privacy check fails, preserve the existing vault; do not change its permissions to force retirement.

On Windows, retirement must create each private backup or journal file with restricted access before writing any contents. A private vault alone is not enough: its access rules might not be inherited by new files.

Rollback checks each registration's recorded launcher state. If a launcher was present, it must still be present. If it was missing, the path must still be vacant: rollback must not enable a newly arrived program. On a mismatch, leave the registration retired and keep the private evidence. Rollback does not reinstall the launcher.

For a cleanup retry or rollback, keep the whole receipt chain. New receipts identify the previous attempt; equal finish times do not determine their order. A missing predecessor, a fork, or a tie between old receipts with no recorded order blocks the write.

After a successful rollback, retain the rollback receipt. Start a new plan and confirm its new ID before retiring the same resource again. An unfinished rollback or an old confirmation does not authorize another write.

Use a current Onboard installation for legacy cleanup, even when the private plan came from rc.2. A root installer will not forward a cleanup write to an older implementation that checks registrations by name.

Windows blocks a mixed cleanup before writing if the selected retirement and ordinary cleanup cannot both be rolled back from the available evidence. Keep the original files; see [scoped retirement and separate cleanup](sbtd-workflow-onboard/REFERENCE.md#codex-and-omp-wiring-and-deployment) before choosing a different plan.

These are not deleted: project `graft/` and `.graft`, the user telemetry file, and the global npm package. The report lists present project trees and manual commands, including `npm uninstall -g @nanonets/graft`. You decide.

An upgrade plan includes the same `graftRetirement` disclosure. Confirm that displayed plan with the existing upgrade confirmation. Upgrade success is not cleanup consent. Upgrade has no `--retirement-evidence` flag. Declare retirement only as scoped `retirement_evidence` receipt bindings in the upgrade scope, together with the normal single private `backup_root`. Do not pass an unregistered flag. Generic `upgrade verify --probe` and the installer capability probe stay; they do not start Graft and are not host acceptance.

If an upgrade stopped after publishing a Skill or `AGENTS.md` but before saving proof of that write, matching bytes alone do not authorize retry or rollback. Keep the target, original plan, latest receipt and private backup vault. Use read-only verification and the [upgrade recovery instructions](sbtd-workflow-onboard/REFERENCE.md#upgrade-alignment) before deciding on any further write.

During recovery, an older intent cannot authorize restoring a missing target after a newer attempt has been recorded for that step. Keep the latest receipt; do not remove it to force a retry.

A sealed migration plan containing `build-graft` or `configure-graft` fails closed as `unsupported-in-rc.3`; regenerate it. Historical `migration verify` requires a signature linking the exact predecessor to the executing successor (`version-conflict` otherwise). It neither reruns smoke nor starts Graft. For a regular file, matching recorded bytes and a trusted post-write POSIX mode can establish `verified`; a proven mismatch is `drifted`. Matching bytes without permission evidence are `not-verified`. Matching a graph tree’s bytes and root mode does **not** prove descendant permissions. Verification continues for independent resources and grants no write authority. Fresh deployment and reconciliation use local read-only `check-projects` and recheck sealed targets; this is not business API, host, or model acceptance.

`migration --phase verify --post-write-attestation <private-file>` accepts only existing evidence from the trusted issuer for that deployment and resource. The signed post-write mode, after-state and `observed_at` must describe the original execution window. Runtime lineage is a separate check. An operator must not create a post-hoc signature or supply a new trust key. An rc.2 byte-only receipt cannot prove permissions; matching bytes without trusted permission evidence remain `not-verified`. No verification verdict authorizes a write.

Fresh migration smoke checks one selected project against its manifest and successful apply receipt. A matching `.trellis` tree is expected until separately confirmed cleanup. The same tree still blocks ordinary onboarding; unrelated project-state errors still block migration smoke.


Structural search uses actual source, LSP, and contracts. Use `ast-grep` or `rg` when they are already available. An empty result or exit 0 does not prove no impact.

[Host wiring and retirement boundaries](sbtd-workflow-onboard/REFERENCE.md#codex-and-omp-wiring-and-deployment)

</details>

The [first-time initialization prompt](#install) covers a new v2 installation after bootstrap. Use the following prompts for an existing installation or a v1 project; substitute the exact reviewed v2 source, project roots and configuration domains before execution.

<details>
<summary><strong>Run v2 init again — not a version upgrade</strong></summary>

```text
Use the reviewed v2 sbtd-workflow-onboard package to plan init for platform codex
and the existing project /abs/project. I want project AGENTS.md installed.
Inspect the installed package revision and interpreter dependencies first.
Show plan --json, exact global Skills/AGENTS/MCP targets and project writes/backups;
wait for my approval before init. Preserve tasks, identity, lessons and legacy data.
Explain which valid Skill shells init will skip; do not claim their contents were upgraded.
If version alignment is needed, stop and propose an explicit upgrade plan instead.
Do not reset, migrate, remove legacy assets or enable hooks under this request.
```

</details>

<details>
<summary><strong>Inspection and project-only setup prompts</strong></summary>

**Inspect the existing environment:**

```text
Use sbtd-workflow-onboard to check my codex environment and /abs/project.
This is read-only: report installed Skills, resolved paths, project conflicts,
and missing prerequisites. Do not install, reset, migrate, clean up or change configuration.
```

**Add a project without changing global configuration:**

```text
Use sbtd-workflow-onboard in init-projects mode for /abs/project, platform omp.
Install project AGENTS.md. First run project-only preflight and show the local write scope;
wait for approval before writing. Do not install or modify global tools, Skills,
AGENTS, MCP or hooks. Do not build or delete historical project trees.
```

</details>

<details>
<summary><strong>Upgrade and reset prompts — different operations</strong></summary>

**Recommended for an existing environment: explicit upgrade.**

```text
Use sbtd-workflow-onboard to plan an upgrade to the reviewed Onboard package baseline.
First confirm the exact global Skills root, global AGENTS targets, codex/omp configuration
homes, any shell profiles, and an existing private backup vault. Inventory only that scope.
Show upgrade --phase plan and all replace/preserve decisions for custom content; wait for
approval before apply. Then verify disk content separately from protocol and real host loading.
Ask separately before host probes. Do not clean up old assets or sync other environments.
```

An isolated probe still rejects linked Skills by default. To retain a link, explicitly approve its physical target with `upgrade --phase authorize-link`, then pass the resulting document to `verify --probe --yes --link-authorization`. This grants only exact local target access and a temporary plain-directory projection; it does not replace the original link, follow nested links or prove a live session reload. See the [authorization commands and refusal boundaries](sbtd-workflow-onboard/REFERENCE.md#probe-skill-link-authorization).

**Apply only the plan you have reviewed and approved:**

```text
I approve the exact upgrade scope and replace/preserve decisions already shown in
[upgrade-plan file]. Use the matching trusted v2 Onboard executor and recheck the source,
targets and private vault. Read plan_id from that file and run upgrade --phase apply
with the required confirmation; do not ask me to transcribe hashes.
Save the actual receipt and backups. If scope or state has changed, stop rather than silently
replanning under this approval. On partial failure, report measured writes and the retry path.
Do not probe hosts, migrate projects, clean up or sync other environments.
```

**Verify the applied upgrade without starting host probes:**

```text
Use upgrade --phase verify with [the approved plan] and [its actual upgrade receipt].
Verify the installed package and selected resources against that exact baseline.
Report disk, runtime/protocol, host loading and legacy cleanup separately; mark unexecuted
layers unverified. Do not add --probe or --yes, repair configuration, or delete backups.
```

**Optional host and linked-Skill verification — approve the scope first:**

```text
Show the exact host probes proposed for [upgrade plan and receipt], including configuration
domains, subprocesses, temporary projections and potential side effects. These upgrade probes
need no real authentication or model request; do not read or copy credential files.
Wait for my explicit probe approval.
For a linked Skill, show its logical path, physical target, identity and content boundary.
Only after I approve that target, use upgrade --phase authorize-link and preserve its output.
Then run upgrade --phase verify --probe --yes with that authorization where required.
Keep the original link and unrelated configuration; report isolated host loading separately
from any live session reload. Unproven isolation is blocked, not bypassed; real model/behavior
smoke requires its own scope and controlled authentication, outside this upgrade probe.
```

**Plan recovery of this upgrade, not a migration rollback:**

```text
Use recovery --phase plan with --upgrade-plan [plan] and --upgrade-receipt [receipt].
Confirm the private vault is trusted, inspect current drift and show the exact restoration
scope and limits. Save the recovery plan only to the approved private location.
Wait for separate recovery approval before recovery --phase apply; use the actual
--upgrade-recovery-plan and read its recovery_id for --confirm-recovery.
Preserve user changes, backups and partial receipts; do not execute untrusted historical code.
```

These prompts map to the [implemented upgrade and recovery commands](sbtd-workflow-onboard/REFERENCE.md#upgrade-alignment). A successful `verify` does not grant cleanup permission; an old plan does not authorize a newly changed package or target set.

**Use reset only when you intend to replace Skill content:**

```text
Preview the reviewed v2 package with `plan --action reset --platform codex --projects-root /abs/project`.
I want project AGENTS.md rewritten, subject to the displayed plan. Plain `plan` previews init, not reset.
Verify the package revision and interpreter dependencies. Explain that bundled Skills
will be overwritten without backup and required external Skills reinstalled.
Identify custom Skill content; if I need it preserved, stop for a separately approved backup
or propose upgrade instead. Show all global/project targets, AGENTS backups and MCP impact;
preserve detected React Bits tier/registry. Wait for approval before reset.
Preserve tasks, developer identity, specs, lessons, handoffs and legacy data.
Reset is not migration, cleanup, a full-machine upgrade, or an automatic rollback guarantee.
```

</details>

<details>
<summary><strong>Legacy migration, cleanup and recovery prompts</strong></summary>

**Migrate an SBTD v1 project to v2 — package upgrade and data migration are separate:**

```text
I use SBTD v1 in /abs/project and want to move to [reviewed v2 tag or commit]
for [codex and/or omp, with the exact selected configuration domains].
Start read-only: identify the installed Onboard version, old Trellis/GitNexus layout,
project branch, custom rules, tasks/specs/lessons, shared HOME/Skills users and active processes.
Do not run v1 init/reset, copy credentials, create directories or modify configuration yet.
Separate the plan for upgrading the Onboard/Skills package from the project-data migration.
If the old executor lacks the v2 upgrade entry point, show how to prepare the reviewed v2
executor and preserve the existing installation; request that installation approval separately.
Agree an external private vault, custodian, retained originals, publication decisions,
approved candidates and recovery limits. Show the real migration plan before requesting apply.
After authorized apply, request deployment approval separately; consume the bound
manifest/receipts for the new rules and Skills. Verify the ignore entries, data, host behavior and recovery evidence.
Only after verification, display batch and fresh cleanup candidates and request deletion
approval separately. Keep unknown content and backups; do not promise writable Trellis rollback.
Stop at each unapproved phase. Do not use reset as a substitute for upgrade or migration.
```

**Request cleanup planning, not immediate deletion:**

```text
sbtd cleanup for /abs/project. Show verified batch candidates if available and run a fresh
cleanup-legacy plan. List every target and disclose shared global MCP impact before asking
for execution consent. Preserve unknown content, CLI packages, global data and backups.
```

**Recover a specific batch:**

```text
Use sbtd-workflow-onboard recovery for [the explicitly selected migration or upgrade batch].
Verify the trusted private vault and bound receipts. Show recovery --phase plan,
current drift, exact restoration scope and what cannot be restored. Wait for my approval
before apply; retain backups and report partial results honestly.
```

**Reconcile interrupted deployment evidence:**

```text
Use sbtd-workflow-onboard migration --phase reconcile for [the batch whose apply completed
but whose cumulative deployment evidence was never saved]. Bind the exact manifest and
complete apply receipt, prove the historical evidence path genuinely absent, and freshly
observe current state into one new typed evidence document at a new private path.
Do not forge the missing receipt or claim the original deployment ran to completion;
I confirm --yes explicitly and run the standard verify afterwards.
```

The migration planner accepts characterized Trellis **0.6.15 / 0.6.17 data layouts**, not arbitrary old versions. Hash claims on user content are not deletion authority; missing approvals, contradictory task relationships and unknown host configuration still block. A genuinely host-free project can retain an empty platform list without inventing host files. Vendor-uninstall runtime support remains separately pinned.

Stale recorded template hashes may be reconciled only against the installed package's reviewed **exact path/version/content pins**; migration neither refreshes the old hash file nor fetches templates at runtime. Mixed project `AGENTS.md` content is not generated-file ownership: replacing it still requires the existing signed approval, bound to the actual before-state and exact candidate. Recognition is not authorization to apply or clean up.
Migration deployment retains the approved project-rule body and removes only the maintenance pause. It does not add a managed graph fence and does not silently swap that body for the generic template. A sealed plan that still contains `build-graft` or `configure-graft` fails closed until regenerated.
OMP deployment also recognizes configuration-input changes already proved by bound successful migration receipts and intact originals. Unrecorded drift still blocks; this does not waive runtime-version checks or authorize a deployment retry.

An interrupted deployment whose evidence was never saved is reconciled from **current state**, not backfilled: `migration --phase reconcile` requires the complete successful apply receipt, a genuinely absent historical evidence path, a new non-overwriting output path and explicit `--yes`. It revalidates the signed runtime lineage, retained originals and sealed resources, then writes one new evidence document explicitly typed `kind: current-state` / `historical_execution: unknown` — each result pairs a before-state proven by the retained original with a freshly measured after-state, and no historical exit code, success claim or timestamp is invented. Acceptance means the current postconditions hold, not that the original process exited cleanly or wrote new targets; the subsequent standard `verify` reports `acceptance_basis: current-state`. This authorizes no install, deployment retry or cleanup, and the regular deploy/retry/recovery gates are unchanged.

Consumers recheck that the cited manifest/apply objects are safe files with the recorded digests. The observer must match the manifest runtime or its exact signature-approved successor; reverse or unrelated lineage is rejected. Historical observers need not match the current consumer, and cumulative retries never rewrite their provenance. This does not authenticate historical execution or authorize refreshing old evidence.

Current-state verification does not prove who created a file. Recovery preserves an observed file unless independent evidence ties its creation or replacement to deployment. Other resources with proven writes remain eligible for recovery.

New cross-runtime observations retain the verified signed authorization in `observer_lineage`, so later pair-file rotation does not erase historical observer authority. Consumers verify it with the installed trusted key, never a key supplied by the evidence. Legacy records without this proof still require the matching current pair (unless observer and manifest runtimes match); lost authority is not invented. Accepted plans and evidence recheck direct and followup-ancestor provenance at output; cleanup and recovery also recheck before writes. Post-write refusals preserve measured results without claiming successful acceptance.

Current-state acceptance completes semantic/lineage validation before its final snapshot-only pass over observed artifacts and pinned inputs. That pass includes absent resources; it is not an atomic cross-process snapshot and does not promise objects can never change afterward.

Already aligned project rules can remain untouched under exact-template evidence. Document-only legacy task folders are archived as documents, not fabricated tasks; historical task branches remain historical, with explicit deferred recovery instead of an automatic checkout or rebinding.

Ordinary RC upgrades use content comparison and native receipts, not a new local lineage signature. After one Onboard replacement, a verified original migration can bind `--upgrade-plan`, `--upgrade-receipt` and the intact old package. If the old verification listed that package as retained, preview its replacement and confirm the transition separately. Only a version 2 cleanup receipt can authorize the inverse of those non-Graft cleanup writes. Neither version authorizes a followup or restores the old deployment. Proven unrelated discovery-input drift may remain untouched; unrelated retained assets, targets, profiles, tools, vendor footprints and provenance must still match. See [upgrade-backed batch cleanup](sbtd-workflow-onboard/REFERENCE.md#upgrade-backed-batch-cleanup).

If a Windows cleanup journal update stops with a retained original, keep that original and the file now at the journal path, if any. Do not force a retry by removing either file.

During upgrade verification, a missing or changed retirement backup blocks that resource. If you requested `--probe`, the host probe is refused, but independent Skill and AGENTS disk results remain available. Those observations do not authorize apply or recovery without the required originals.

On Linux, rc.3 does not issue a v2 directory-cleanup confirmation. The ordinary filesystem API can hide extended attributes, so a byte copy cannot prove the original is restorable. Keep the directory and private evidence. This restriction does not change v1 cleanup.

Standalone retirement on Linux also leaves registration files with an extended POSIX access ACL untouched. Their mode bits alone cannot preserve named grants. This is a file check, not a ban on retiring ordinary files.

On Windows, preview withholds confirmation if staged file or tree contents could become readable outside the private staging boundary before publication. The original remains in place. Do not change its permissions to make the plan pass.

If a macOS migration check cannot prove its temporary Git index private, it stops before copying repository metadata. Use scratch storage with appropriate native access controls; do not loosen the repository or vault permissions to force the check.

The same rule applies when historical verification replays retained `.gitignore` rules and when legacy vendor cleanup backs up originals. A private vault alone does not prove a reused backup directory or a newly opened file is private.

On macOS, a cleanup also stops if the live vendor tree changes during backup verification or its restoration staging area no longer provides privacy. On Linux, upgrade retirement requires the confirmed backup to remain intact at the final removal or replacement. Preserve the live files and the original; do not work around a refusal by deleting either one.

Linux standalone cleanup also checks private backups and retained registrations immediately before starting the vendor uninstaller. If either can no longer be verified, the uninstaller does not run.

On Windows, if direct cleanup cannot verify a tree immediately after moving it, it returns that exact tree to its original name only while custody and backup evidence remain valid. It never overwrites a new occupant; a conflict leaves the original in custody for reconciliation.
Windows recovery also keeps the verified backup files and their permission evidence open through publication. A staged tree alone does not authorize restoration.

Guarded package replacement rechecks its separate backup and the original in custody after preparing the candidate for publication. If a check fails, no candidate is published. An unverified original stays in custody for reconciliation.
On Windows, keep `member-proof.json` beside the custody locator. Later acceptance checks the original members against the identities and NTFS change times observed at withdrawal. An old locator alone cannot prove this history; do not regenerate the proof from today's tree.
For reconciled Windows followups, custody requirements follow the recorded observer, not the version running verification today. Any custody holder that is present must still pass validation.

[Upgrade & recovery](sbtd-workflow-onboard/REFERENCE.md#upgrade-alignment) · [Migration](sbtd-workflow-onboard/REFERENCE.md#migration-runtime) · [Cleanup](sbtd-workflow-onboard/REFERENCE.md#cleanup-runtime)

</details>

<a id="task-prompts"></a>
### Use SBTD in daily development

**Start here for ordinary work:**

```text
Use sbtd-task in default mode for [goal] in this repository.
Read the project rules and relevant lessons, inspect the existing implementation,
make the smallest correct change, and exercise the changed path.
Report changed files, actual verification, skipped checks and remaining risks.
Do not install tools, migrate data, deploy or sync configuration without separate authorization.
```

| Situation | Recommended prompt |
|---|---|
| Small, bounded change | “Use sbtd-task in **lite** mode for [change]. Keep a shared short task card, acceptance checklist and focused verification; preserve all project safety requirements.” |
| High-risk or audited delivery | “Use sbtd-task in **strict** mode for [goal]. Create a new branch, record requirements and acceptance, produce the Book Gate Plan, complete applicable gates and independent review, then report evidence.” |
| Unclear requirements | “Use **grill-with-docs** for [idea]. Read repository facts first, clarify decisions and record domain language. After the full interview, run **book-ddd-distilled-modeling** and show the independent DDD Boundary Review before design or implementation.” |
| Reproducible bug | “Use **diagnosing-bugs** for [observed failure]. Establish a failing feedback loop, identify the cause, then use **tdd** for a regression test where appropriate. Verify the preserved behavior as well as the fix.” |
| UI and regression | “Use **impeccable**, following the existing design system. Use **shadcn** if `components.json` exists or the request names shadcn or `--preset`. Use **gherkin-bdd** and **project-validation**; persist Playwright assets only when inputs are maintainable.” |
| Mobile / Hybrid | “Use **maestro-mobile-e2e** for [journey] on [iOS/Android]. Confirm the BDD source, app, device, backend, accounts and selectors before creating flows. Run the applicable Maestro validation and retain native reports plus Chinese summaries.” |
| Whole-repository audit | Explicitly invoke `/ponytail-audit` (or `$ponytail-audit`) for a read-only audit. |
| Resume or hand off | “Continue SBTD task [task ID]. Check its root, branch and effective mode; preserve that mode and ask if candidates conflict.” / “Prepare an **sbtd-task** handoff for [task ID], preserving completed work, evidence, next action and limitations.” |
| Read behavior into a knowledge base | “Use **knowledge-base-integration** to read [configured product/repositories] at [target ref]. Resolve exact SHAs, produce the behavior catalog, and report missing mappings. **Mutation: none**; do not rewrite `.feature` or publish evidence.” |

Want tracker deliverables? Explicitly request **to-spec** or **to-tickets**, identify the tracker and authorize publication. These are not substitutes for local task state, and their tracker setup is not automatically supplied by Onboard.

Want a different reply style? `adhd mode` opts into **i-have-adhd**. `normal mode` exits it. RTK may compress ordinary terminal output and does not change execution mode. **Reply style never changes default/lite/strict execution requirements.**

<a id="workflow"></a>
## How the workflow fits together

SBTD is this repository's combination of four practices, not a new runtime or framework:

| Practice | Question it answers | Typical artifact or method |
|---|---|---|
| **SDD** — Specification-Driven Development | What are we building, and why? | Requirements, PRD/design, acceptance criteria |
| **BDD** — Behavior-Driven Development | What can a user observe? | Project-owned Gherkin scenarios and traceable tests |
| **TDD** — Test-Driven Development | How do we prove a change at the right boundary? | Red–green–refactor at agreed test seams |
| **DDD** — Domain-Driven Design | Which terms, rules and boundaries must agree? | Glossary, context/ADR decisions, independent boundary review |

```text
Read project facts and lessons → resolve task, branch, scope and mode
  → clarify requirements / domain language as needed
  → full grill-with-docs? Independent DDD Boundary Review must be confirmed
  → specify observable behavior → design and applicable pre-development gates
  → implement with risk-appropriate TDD → smoke and readability review
  → project-native validation + applicable Web / Mobile / evidence checks
  → release-readiness review when triggered → record actual completion
```

### Choose an execution mode

| Mode | Use it for | Working contract |
|---|---|---|
| `default` | Ordinary tasks | On-demand investigation, implementation and focused validation; only needed local records |
| `lite` | Bounded tasks needing a shared trail | Short checklist and shared task card, not a mandatory full document pack |
| `strict` | Explicitly rigorous delivery | Applicable before-dev/check/finish obligations, Book Gate Plan and required evidence |

Mode precedence is **your current explicit choice → the same task's valid record → default for a genuinely new task**. A suggested change waits for your decision; continuing a task does not reset its mode. All modes preserve explicit deliverables, project rules and safety. Every completed full `grill-with-docs` requires the independent DDD review in **all three modes**.

Strict gates are triggered by facts: domain ambiguity, persistent/shared data, uncertain legacy behavior, existing production-code edits, or production runtime/deployment changes. Not every gate runs on every task; a required but unavailable gate is **blocked**, not passed. [Strict contract](sbtd-workflow-onboard/templates/skills/sbtd-task/references/strict.md) · [Method routing](sbtd-workflow-onboard/templates/skills/sbtd-task/references/methods.md) · [Workflow paths](docs/assets/sbtd-workflow-paths.md)

### State without a second source of truth

- `task.md` owns mode, status and events. Ordinary default tasks use `.sbtd/tasks/<id>/`; lite/strict or explicitly shared tasks use `ai/tasks/<id>/`. `.sbtd/active-task.json` is only a bookmark.
- `cancelled` is a terminal cancellation, **not successful completion**: `completed_at` stays null. Cancellation never cascades to children; archive and explicit reopen preserve its history. Imported `blocked` records with an unknown prior phase require an explicit recovery choice. Update the task runtime, schema and Skill references together before using these records with older installations.
- Handoffs live under protected `docs/handoffs/` on a real pause/switch or explicit request; they never override the task. Pure Q&A/read-only work creates no task, identity or handoff files.
- A private handoff needs agreement between the operator and native Git views. If a redirected repository or separately named index prevents verification, leave the handoff in the conversation; do not delete the index or change ignore rules to force a save.
- Developer identity is needed for a durable lesson write, not ordinary work. A valid local `.sbtd/developer` wins; only genuine absence in a verified linked worktree allows reading the main checkout's identity. Never guess names or replace a malformed identity.
  Bounded identity checks verify a linked checkout from its registration and the matching pointer back to that checkout. They do not ask Git to discover the live repository or create a temporary one. Native Git must be outside both worktrees. An unverified layout or configuration blocks inheritance and local identity creation.

[Task state](sbtd-workflow-onboard/templates/skills/sbtd-task/references/state.md) · [Handoffs](sbtd-workflow-onboard/templates/skills/sbtd-task/references/handoff.md) · [Lessons](sbtd-workflow-onboard/templates/skills/lessons-record/SKILL.md)

<a id="skills"></a>
## Skill catalog

**Installed together, used when relevant.** Normal Onboard `init`/`reset` targets global Skills. Bootstrap alone and project-only initialization do not install or activate the complete global workflow. The [catalog](sbtd-workflow-onboard/catalog.json) owns membership; click a Skill for its full instructions and references.

### 15 bundled Skills

Six bundled Skills require explicit invocation: `sbtd-workflow-onboard`, `knowledge-base-integration`, `web-ui-autotest-generator`, `maestro-mobile-e2e`, `seo-geo`, and `home`. They remain installed. Nine bundled plus six external Skills are eligible for automatic routing. `init` can skip an older valid Skill shell; use a reviewed upgrade to align existing copies.

| Skill | Job / when to use it |
|---|---|
| [sbtd-workflow-onboard](sbtd-workflow-onboard/SKILL.md) | Check, install, initialize, upgrade, migrate and recover explicitly selected environments |
| [sbtd-task](sbtd-workflow-onboard/templates/skills/sbtd-task/SKILL.md) | Route work through default/lite/strict; manage task state and continuation |
| [gherkin-bdd](sbtd-workflow-onboard/templates/skills/gherkin-bdd/SKILL.md) | Author observable behavior; distinguish writable BDD sync from read-only ingest |
| [project-validation](sbtd-workflow-onboard/templates/skills/project-validation/SKILL.md) | Select native checks, applicable testing tools and truthful evidence/report status |
| [web-ui-autotest-generator](sbtd-workflow-onboard/templates/skills/web-ui-autotest-generator/SKILL.md) | Generate/audit maintainable Playwright assets and selector/coverage manifests |
| [maestro-mobile-e2e](sbtd-workflow-onboard/templates/skills/maestro-mobile-e2e/SKILL.md) | Derive Mobile/Hybrid Maestro flows from BDD and verify real device prerequisites |
| [knowledge-base-integration](sbtd-workflow-onboard/templates/skills/knowledge-base-integration/SKILL.md) | Product registry, Evidence Policy, Revision Sets, read-only ingest and staged smoke |
| [lessons-record](sbtd-workflow-onboard/templates/skills/lessons-record/SKILL.md) | Record durable lessons with validated author identity and topic/index ownership |
| [book-ddd-distilled-modeling](sbtd-workflow-onboard/templates/skills/book-ddd-distilled-modeling/SKILL.md) | Review domain language and boundaries; mandatory after every full grill-with-docs |
| [book-ddia-data-design](sbtd-workflow-onboard/templates/skills/book-ddia-data-design/SKILL.md) | Review data ownership, consistency, schema, cache, migration and recovery design |
| [book-legacy-change-safety](sbtd-workflow-onboard/templates/skills/book-legacy-change-safety/SKILL.md) | Characterize existing behavior and establish a safety net before risky changes |
| [book-refactoring-pass](sbtd-workflow-onboard/templates/skills/book-refactoring-pass/SKILL.md) | Review the smallest safe structure change before production-code edits |
| [book-release-readiness](sbtd-workflow-onboard/templates/skills/book-release-readiness/SKILL.md) | Review operational risk and rollback after required validation |
| [seo-geo](sbtd-workflow-onboard/templates/skills/seo-geo/SKILL.md) | Audit search/AI visibility for public web surfaces, not internal apps or API regression |
| [home](sbtd-workflow-onboard/templates/skills/home/SKILL.md) | Manage an explicitly selected multi-repo workspace; preview and approve writes |

#### Invoke Home Repo

Home Repo is manual-only. Use OMP `/skill:home <args>`, Codex `$home <args>` (or select `home` from `/skills`), or `/home <args>` on Antigravity, Claude Code and Kimi Code. Kimi Code also supports `/skill:home <args>`. Installation does not activate the Skill or create a Home Repo. Home previews writes for explicit approval and leaves existing child repositories untouched.

The user-selected **Option 1A + reserved `omp-command`** overrides the OMP Markdown wrapper requirement in PRD v1.3 (SHA-256 `d1840859da731b6bc4a473c1839ad5a7785c6aa47d4818f706eccd3bc076df79`). Native OMP invocation preserves quoted argument boundaries. Onboard ships and writes no wrapper, registers no `omp-command`, and retains schema support for the reserved type. See the [Home Repo contract](sbtd-workflow-onboard/templates/skills/home/references/home-repo-spec.md).

<a id="external-skills"></a>
### 15 required external Skills

The maintained catalog has six automatic/model-callable external Skills and nine manual-only Skills. `auto` and `stable` install the bundled snapshots without fetching upstream. Only explicit `upstream` opts into upstream evaluation. The [stable manifest](sbtd-workflow-onboard/assets/external-skills/stable/MANIFEST.json) pins exact revisions, licenses, and digests before and after [replayable overlays](sbtd-workflow-onboard/REFERENCE.md#stable-mirror-replay).

Standalone installs ship applicable licenses and notices in `SBTD-NOTICES/`, including the MIT license behind Impeccable's iOS and Android references. The final mirror digest does not include these installation-time notices. Explicit `upstream` requires a new attribution review when its covered files or repository license/notice change.

If an external install reports incomplete cleanup, use `transaction.retainedPaths` to locate remaining source workspaces, staging or backup directories. A committed installation can still exit nonzero for cleanup; inspect its receipt before retrying.

| Area | Skills | Purpose |
|---|---|---|
| Clarification | [grilling](sbtd-workflow-onboard/assets/external-skills/stable/skills/grilling/SKILL.md), [grill-me](sbtd-workflow-onboard/assets/external-skills/stable/skills/grill-me/SKILL.md), [grill-with-docs](sbtd-workflow-onboard/assets/external-skills/stable/skills/grill-with-docs/SKILL.md) | Stress-test decisions; use the documented variant for domain records |
| Specifications | [to-spec](sbtd-workflow-onboard/assets/external-skills/stable/skills/to-spec/SKILL.md), [to-tickets](sbtd-workflow-onboard/assets/external-skills/stable/skills/to-tickets/SKILL.md) | Turn agreed discussions into tracker specs and dependency-aware work slices |
| Design | [domain-modeling](sbtd-workflow-onboard/assets/external-skills/stable/skills/domain-modeling/SKILL.md), [codebase-design](sbtd-workflow-onboard/assets/external-skills/stable/skills/codebase-design/SKILL.md) | Shared language, context decisions, module interfaces and test seams |
| Debug & test | [diagnosing-bugs](sbtd-workflow-onboard/assets/external-skills/stable/skills/diagnosing-bugs/SKILL.md), [tdd](sbtd-workflow-onboard/assets/external-skills/stable/skills/tdd/SKILL.md) | Evidence-first diagnosis and red–green feedback loops |
| UI | [impeccable](sbtd-workflow-onboard/assets/external-skills/stable/skills/impeccable/SKILL.md), [shadcn](sbtd-workflow-onboard/assets/external-skills/stable/skills/shadcn/SKILL.md) | Visual refinement and shadcn/ui-specific implementation |
| Audit | [ponytail-audit](sbtd-workflow-onboard/assets/external-skills/stable/skills/ponytail-audit/SKILL.md) | Manual-only, read-only whole-repository audit |
| Agent collaboration | [handoff](sbtd-workflow-onboard/assets/external-skills/stable/skills/handoff/SKILL.md), [writing-for-agents](sbtd-workflow-onboard/assets/external-skills/stable/skills/writing-for-agents/SKILL.md) | General handoff prose and agent-facing documentation; SBTD state remains owned by sbtd-task |
| Reply structure | [i-have-adhd](sbtd-workflow-onboard/assets/external-skills/stable/skills/i-have-adhd/SKILL.md) | Opt-in, session-level, action-first replies; installation does not activate it |

Onboard uses the **Ponytail skill-only provider**. An enabled official Ponytail plugin is a conflict, not permission to disable it; plugin management and `ponytail-gain`/`ponytail-help` are outside Onboard. [Provider boundary](sbtd-workflow-onboard/REFERENCE.md#ponytail-provider-boundary)

Retired `ponytail`, `ponytail-review`, `ponytail-debt`, `ui-ux-pro-max`, and the reviewed Caveman family are not installed. `check`, `plan`, `init`, `reset`, and a selected upgrade Skills root only report them. Removal uses confirmed `cleanup-legacy`. [Retired Skills](sbtd-workflow-onboard/REFERENCE.md#retired-skills)

<a id="verification"></a>
## Tools and verification boundaries

| Tool / layer | Owns | Does not prove |
|---|---|---|
| Structural evidence | Actual source, LSP, and contracts; `ast-grep` or `rg` when already available | Compiler semantics, business correctness, or no impact from an empty result or exit 0 |
| Chrome DevTools MCP | Browser runtime, console/network/performance diagnosis | Repeatable CI regression |
| Playwright MCP | Page exploration and locator assistance | A passing project Playwright suite |
| Playwright CLI | Project-local Web regression and E2E | Full-stack behavior when only mocks/contracts are available |
| Maestro CLI / MCP | Mobile/Hybrid flows; device/flow diagnostics; optional Web smoke | Primary Web regression or unavailable real-device behavior |
| RTK | Ordinary terminal-output compression | Test execution, reports or reduced workflow obligations |

Read only an authorized single repository root. Do not upload source, diffs, or author data, and do not enable LLM or cloud enrichment. Managed host-entry retirement is a separate confirmed operation: see [Existing projects: removing Graft](#graft-retirement).

**Report what actually ran.** Native commands are preferred for report-producing tests. Keep failed runs, named native/raw reports and same-stem **Chinese** summaries. Distinguish `full-stack`, `contract-backed`, `mock-backed`/`app-mocked`, `backend-only`, `smoke-only` and `blocked`; a generated report is not a passing test. Dirty local evidence is not exact PR-head CI proof.

For noisy non-interactive checks, [bounded validation output](sbtd-workflow-onboard/templates/skills/project-validation/references/test-reports.md#bounded-terminal-output) shows a short success summary or failure excerpts and a private full-log path. It does not replace the runner’s formal report.

**Review the real render for UI acceptance.** Inspect a PNG or screenshot for clipping, broken wrapping, and overflow. Source and DOM checks alone cannot pass visual acceptance.

Agent-authored execution summaries use the [fixed Chinese report template](sbtd-workflow-onboard/templates/skills/project-validation/references/run-summary.zh-CN.md.template): conclusion/counts, run metadata, commands, BDD/scope, case results, failures/reruns, API URI coverage, artifacts/status, and limitations. Preserve failed rounds and source/deployment boundaries; unsupported fields need an explicit reason, not fabricated values. Coverage scoring is an appendix, not a substitute for execution results. Historical reports remain unchanged; reformatting retained evidence is a separately labeled preview, not a new test run.

| Asset | Default location in a target project |
|---|---|
| BDD source | Existing project `.feature` convention; Chinese scenario text + English keywords when no convention exists |
| Playwright test manifests | `tests/e2e/manifest/` — pass explicit paths, not root-level generator defaults |
| Playwright retained reports | `tests/e2e/reports/html/` |
| API reports | `tests/api/reports/` |
| Maestro flows / reports | `maestro/flow/` / `.maestro/reports/` |
| Unit reports | Project convention; otherwise `tests/unit/reports/` when required |
| SBTD task-local evidence | `ai/tasks/**/reports/` — ignored; task documents remain shareable |

Knowledge-base P1.1 produces read-only catalogs and smoke bundles; remote Evidence Store/PR Checks and publication remain P2 scope. BDD `sync` is a separate writable workflow. [Knowledge-base guide](sbtd-workflow-onboard/templates/skills/knowledge-base-integration/SKILL.md) · [Evidence contract](sbtd-workflow-onboard/templates/skills/project-validation/SKILL.md)

<details>
<summary><strong>Optional tools and common pitfalls</strong></summary>

- Playwright is project-local. Java 17+ and Maestro, optional MCPs, and RTK require their applicable setup choices; an installed Skill does not prove its CLI/server is callable.
- ADHD structure is explicit opt-in only. RTK compresses terminal output only. See [presentation rules](sbtd-workflow-onboard/templates/skills/sbtd-task/references/presentation.md).
- React Bits is an optional project enhancement, not a shadcn dependency. Free registries must be known; paid tiers require an existing entitlement and local key handling. Never put keys in chat, examples or reports. [React Bits scope](sbtd-workflow-onboard/REFERENCE.md#react-bits)
- `init` is not content alignment; `reset` is not safe upgrade recovery. Upgrade verification separates disk, protocol and actual host loading; a preserved customization is not full alignment.
- Legacy Trellis/GitNexus is migration input, not the current workflow. Normal setup does not initialize Trellis or perform legacy cleanup. Cleanup requires a displayed list and consent; backups have a separate retention/destruction boundary.

</details>

<a id="reference"></a>
## Reference and manual entrypoints

| Need | Read |
|---|---|
| Full Onboard commands, scope and troubleshooting | [SKILL](sbtd-workflow-onboard/SKILL.md) · [REFERENCE](sbtd-workflow-onboard/REFERENCE.md) |
| Bootstrap / init / reset / project-only flowcharts | [Bootstrap](docs/assets/npx-skills-global-onboard-install.md) · [Init](docs/assets/onboard-skill-init.md) · [Reset](docs/assets/onboard-skill-reset.md) · [Project-only](docs/assets/onboard-init-projects.md) |
| Upgrade / migration / cleanup / recovery | [Upgrade](sbtd-workflow-onboard/REFERENCE.md#upgrade-alignment) · [Migration & recovery](sbtd-workflow-onboard/REFERENCE.md#migration-runtime) · [Cleanup](sbtd-workflow-onboard/REFERENCE.md#cleanup-runtime) |
| Global / project rules | [Global template](sbtd-workflow-onboard/templates/agents/AGENTS.global.md) · [Project template](sbtd-workflow-onboard/templates/agents/AGENTS.project.md) |
| Release history / monitored versions | [English CHANGELOG](CHANGELOG.md) · [中文变更日志](CHANGELOG.zh.md) · [ENTRYPOINT](ENTRYPOINT.md) · [Bilingual release/tag template](docs/release-notes-template.md) |

<details>
<summary><strong>Manual setup after bootstrap, or from a cloned checkout</strong></summary>

Set `SBTD_ONBOARD_DIR` to the **actual installed package directory**, with dependencies prepared. First inspect:

```bash
python "$SBTD_ONBOARD_DIR/scripts/onboard.py" plan \
  --platform codex --projects-root /abs/project-one,/abs/project-two --json
```

Only after reviewing and approving that same scope:

```bash
python "$SBTD_ONBOARD_DIR/scripts/onboard.py" init \
  --platform codex --projects-root /abs/project-one,/abs/project-two --yes --json
```

A cloned checkout also provides complete interactive installers:

```bash
bash install.sh
```

```powershell
pwsh -File .\install.ps1
```

For project-only setup, use `bash install.sh --platform codex --init-projects /abs/project` or `pwsh -File .\install.ps1 -Platform codex -InitProjects "C:\work\project"`. This is mutually exclusive with ordinary `--projects-root`/`--action` selections. Normal root-installer `init`/`reset` with `--yes`/`-Yes` and no project roots is **global-only**, not an implicit selection of cwd. Confirmation flags approve selected operations; they do not bypass conflicts or authorize migration.

</details>

<a id="repository"></a>
## Repository and maintenance

| Path | Role |
|---|---|
| `README.md` / `README.zh.md` | English and Chinese reader entrypoints; detailed contracts stay in linked sources |
| `sbtd-workflow-onboard/` | Self-contained installable Skill: runtime `scripts/`, payload `templates/`, mirrored `assets/`, catalog and reference |
| `sbtd-workflow-onboard/templates/skills/home/` | Bundled [Home Repo Skill and CLI contract](sbtd-workflow-onboard/templates/skills/home/references/home-repo-spec.md); explicit invocation only |
| `sbtd-runtime/` | Optional local statistics runtime and contracts, including a runnable Dashboard `serve` ([installation and use](sbtd-runtime/docs/install-and-use.md)). Not installed or copied by Onboard; start it manually from the repository root after installing the documented dependencies |
| `install.sh` / `install.ps1` | Root installation interfaces; source root is the Onboard directory |
| `ENTRYPOINT.md` | Tracked monitoring baseline and recoverable maintenance entrypoint |
| `docs/lessons.md` | Required short lessons entry; index/topic detail is loaded only when relevant |
| `prompts/automations/sbtd-workflow-tools-version-check.md` | Versioned automation prompt, not a live automation update |
| `prompts/automations/references/` | Mandatory version-check scope policy and topic-routed compatibility checks |
| `.github/workflows/validation.yml` | Project-native validation matrix |

This source repository's root `AGENTS.md` is **optional, ignored and local-only**; it is not the project template or a fresh-clone prerequisite. Its root `.gitignore` is intentionally separate from the [target-project template](sbtd-workflow-onboard/templates/project/.gitignore):

```gitignore
.DS_Store
/.sbtd
/docs/handoffs
/ai/tasks/**/reports
/graft
/.graft
__pycache__/
/.pytest_cache/
/.ruff_cache/
node_modules/
AGENTS.md
.chrome-devtools-mcp/
.playwright-mcp/
```

Ignore rules do not sanitize secrets, untrack existing files or authorize deletion. Task reports are local by default; publishing evidence requires redaction and a separately approved destination. **This template-source repository does not create `.feature` files**; its durable behavioral specifications use Markdown and existing tests.

For source changes, assess both language READMEs, [English CHANGELOG](CHANGELOG.md), [Chinese CHANGELOG](CHANGELOG.zh.md) and the [versioned automation prompt](prompts/automations/sbtd-workflow-tools-version-check.md). The changelogs must match entry for entry: same versions, dates, order, facts, URLs, commit SHAs and code identifiers; only prose language differs. Update the top unpublished section in both, and preserve published history. Ordinary edits do **not** sync installed copies or live automation. Repository-maintenance `sync` requires explicit authorization; `update` advances the monitored baselines and archives the analyzed update. These are not Onboard upgrade commands or BDD sync requests.

The fixed repository `sync` scope may copy the Onboard package containing the Home payload. It does not separately install or activate `home`, write an OMP command, or prove that a host loaded the Skill. Use the normal catalog-based Onboard setup for installation.

The version-check automation uses a short main prompt, a per-run scope policy and an on-demand impact checklist. It validates the assigned Orca workspace, protects existing changes, distinguishes unavailable evidence from “no update”, and keeps `ENTRYPOINT.md` as the fixed baseline for official tool releases. Original tags or package versions are retained separately from comparison versions. When no confirmed unpublished CHANGELOG section exists, release-note proposals stay in `UPDATE.md` or the run output; the automation does not invent the next tag.

DSH uses the npm-only `dist-tags.latest` channel (including `-rc`). When OMP or DSH has an analyzable new version, compatibility notes use read-only access to four fixed paths in the public `KunoLu/sbtd-plugins` repository, never a local sibling checkout. These notes do not block `640-skills` or change its host acceptance pins. Updating these source files does not update the live automation; that remains an explicit `sync` operation.

The native full-suite command remains `python -B -m unittest discover -s tests -p 'test_*.py'`. CI discovers that complete Linux set and partitions it into disjoint shards weighted by measured per-case seconds, splitting fixture-free cases individually and keeping class/module fixtures together (cases without a recorded weight are estimated at the median and listed in each shard inventory); Windows partitions its native scope without repeating overlapping PowerShell/Unicode selectors. macOS keeps its native scope. The existing check names aggregate all required shards; any failed, cancelled or missing shard blocks success. The minimum supported TOML-editor run remains a separate dependency variant, not a duplicate. Per-case timings, skip reasons and Chinese result summaries are retained as CI artifacts. Consult the [workflow](.github/workflows/validation.yml) and [runner](tests/run_ci.py) for exact scope. Source checks, installed-copy checks, real host loading and release acceptance remain separate evidence.

Linux CI also runs the Bash installer preflight and isolated OMP writer on Python 3.10 to check import isolation and UTF-8 output on that interpreter.

Catalog-independent migration boundary tests narrow only their installation inputs: they retain the complete Onboard launcher package, multiple sibling Skills and all file-routing operations. Full-catalog lifecycle and installed-copy tests remain separate anchors. Every stage still runs the real migration/recovery APIs and fresh safety checks; smaller fixtures do not authorize cached verdicts, reused receipts or omitted drift cases. Compare total runner cost separately from parallel wall-clock time.

Required native Windows checks (including ACLs, junctions, Unicode, PowerShell and enabled case-sensitive paths), Linux case-sensitive checks, and macOS case-alias and directory-ACL checks must pass, not merely be selected. A skip, skipped subtest or expected failure blocks a required case.

CI artifacts retain each native run attempt without overwriting failures. Partial retries may reuse successful shards from the same SHA; aggregation selects each shard's newest report, rejects newer failures or ambiguous duplicates, and proves that the union covers the complete scope exactly once. Skip totals count native events, including skipped subtests; parent-case status counts can differ. A skipped subtest is recorded separately and cannot overwrite a failure. Preserve subtest identities and reasons when comparing runs.

Windows uses four parallel workers: four weighted shards under the hosted account and one short standard-user shard on the fourth worker. The latter runs the original ACL reconciliation test as a disposable non-administrator; the aggregate requires its same-revision, zero-skip native result. Linux uses three shards. On macOS, two weighted native shards each retain the 40-minute limit; `macos-bash-installer` verifies their combined coverage. After downloading a complete successful native report set, refresh scheduling inputs with `python -B tests/run_ci.py --platform windows --output <downloaded-reports> --refresh-weights` (use `linux` or `macos` for those platforms). Refresh requires a nonempty source revision and an unambiguous, complete, disjoint latest-attempt set; duplicate measurements or noncanonical shard filenames are rejected. Weights only change allocation, never test selection. Equal line/branch coverage alone does not justify removing a behavioral or platform boundary test.

<a id="license"></a>
## License and credits

Original repository and bundled original content use [Apache License 2.0](LICENSE), with [Onboard LICENSE](sbtd-workflow-onboard/LICENSE) and [NOTICE](sbtd-workflow-onboard/NOTICE) shipped in the package. Third-party mirrors retain their own licenses and pinned provenance; the adapted [seo-geo NOTICE](sbtd-workflow-onboard/templates/skills/seo-geo/NOTICE) records its upstream source and local changes.
