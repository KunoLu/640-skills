---
name: project-validation
description: Use after code changes to choose and run validation commands for Node, JavaScript, TypeScript, Python, Go, Dart, Java, Kotlin, C++, Swift, or Objective-C projects. Prefer project-defined commands and report skipped checks and risks.
---

# Project Validation Skill

## Select and run checks

1. Read the changed behavior, project configuration, CI commands and existing tests. Prefer project-native lint, typecheck, build and tests; do not bypass configuration or change lock files to run them. If the project defines none, use [language-specific candidates](references/language-commands.md). Run the smallest useful scope first.
2. For user-visible behavior or a persistent BDD spec change, check scenario coverage, language and traceability using the [BDD gate](references/testing-gates.md#bdd--gherkin-validation-supplement). Return missing scenarios or disagreements to `gherkin-bdd`. Do not add a new runner merely for this gate.
3. For API, Web, Mobile or Hybrid changes, decide the applicable [testing-tool gates](references/testing-gates.md#web--mobile-testing-tool-gate), the contract and environment scope, and the mock strategy. Keep diagnostics (Chrome DevTools MCP, Playwright MCP, Maestro MCP) separate from repeatable native runs. A mock, contract or smoke run is not `full-stack`. For specialized asset generation, ask the user to invoke `web-ui-autotest-generator` or `maestro-mobile-e2e` explicitly; the locks do not block running existing project tests.
4. For services, jobs, integrations or deployment, determine whether `book-release-readiness` applies after the applicable testing-tool gates and project validation. If verification exposes unresolved consistency, replay, migration or cross-service data risks, return to `book-ddia-data-design` before finishing.

## Keep terminal output bounded

Prefer `rtk` for ordinary non-reporting checks. For any command that must write current-run reports, run the native command, or a proven no-cache/report-safe path. If using a wrapper, verify the expected files were freshly written and match this run. If freshness or run identity is unproven, rerun natively. Report `rtk` as `used`, `skipped-for-report`, `fallback-native`, `not-available` or `not-needed`, with the reason.

When a non-interactive native command emits a long transcript, use [the bounded runner](scripts/run_validation.py). Run from the target project with a private log directory that already exists. For example, replace the installed script and log paths with actual paths:

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -B /path/to/project-validation/scripts/run_validation.py --log-dir /path/to/private/logs -- python3 -B -m unittest
```

Pass: one short summary, no full stdout/stderr in context. Failure: preserve all stdout/stderr in a new UTF-8/LF log and return only bounded failed cases, core stack excerpts and the log path, with the exit status. Do not paste the entire log back into context. See [output limits and runner contract](references/test-reports.md#bounded-terminal-output).

## Preserve formal reports and close the rerun loop

- Select the reporter before executing. Retain the original named native/raw report and same-stem Chinese Markdown summary, even on failure. Load the [fixed summary template](references/run-summary.zh-CN.md.template) before writing. Keep snapshots outside runner-managed output; a diagnostic failure log or a coverage appendix cannot replace a formal report.
- Read [formal reports and rerun closure](references/test-reports.md) for exact paths, stems, required fields, privacy and checks. Classify failures, rerun the failing cases after a fix, then the affected subset, then the planned final scope. Do not call a targeted pass a final pass.
- For PR or knowledge-base evidence, bind repository key, original ref, full SHA, worktree state, environment, trigger and time. Keep developer-local, CI and knowledge-server evidence separate. Dirty worktrees prove only local results, not the PR head. Read the [evidence gate](references/testing-gates.md#validation-evidence-sources-and-version-contract) and [version contract](references/validation-evidence-contract.md). Scenario-backed execution requires SHA-verified native testcase evidence and v2 semantic validation, not just an HTML/TXT report or a v1 sidecar.
- Generic evidence may use v1; co-membership is not BDD traceability. Use [validation-evidence.v2.schema.json](references/validation-evidence.v2.schema.json) and [validate_validation_evidence.py](scripts/validate_validation_evidence.py) for scenario-backed evidence.

Report commands, scope, results and exit status; report paths, failed rounds, reruns, skips, blockers and residual risks. Keep `Final Test Report`, `Run Summary MD`, and `Final Full Rerun` separate: generated means present, not passed. Use only relevant statuses defined by the references; document missing capabilities instead of claiming an unrun check passed.
