---
name: maestro-mobile-e2e
description: Use when generating or running Maestro Mobile/Hybrid E2E flows, deriving Maestro YAML from BDD `.feature` scenarios, configuring Maestro report paths, or debugging Maestro iOS real-device runs.
disable-model-invocation: true
---

# Maestro Mobile E2E

Invoke this Skill explicitly. Running existing native project tests does not require invoking it.

Use this Skill for Mobile / Hybrid E2E that uses Maestro. It does not replace `gherkin-bdd`, `project-validation`, task workflows, project tests, or human review. BDD `.feature` files are the behavior source of truth. YAML under `maestro/flow/` is the executable asset.

Examples and BDD mapping: [flow assets](references/flow-assets.md). Naming, `rtk`, revision and Cloud diagnostics: [report contract](references/report-contract.md).

## Workflow

1. Confirm Android, iOS, React Native, Flutter, Hybrid, mobile smoke, or a cross-device journey.
2. Read the BDD `.feature` first. If no scenario exists for the user-visible behavior, return to `gherkin-bdd` before generating flows.
3. Pass the mobile context gate. Missing required facts: do not write a fragile flow. Report `Maestro Flow Assets: blocked`.
4. Use Maestro for device journeys, native permissions, deep links, system UI, mobile navigation, or Hybrid flows that Web E2E cannot cover. Classify `full-stack`, `contract-backed`, `app-mocked`, `smoke-only`, or `blocked`.
5. Generate or update `maestro/flow/` using [flow assets](references/flow-assets.md).
6. Before a run, confirm Java 17+, Maestro CLI, device or simulator, app binary or installed app, bundle id / app id, test account, and environment.
7. A formal report run uses native `maestro test` unless the project proves `rtk` is no-cache and report-safe. Record that decision.
8. Run the smallest relevant flow first. Expand only after it is stable.
9. On an iOS real-device failure, lazily load [lessons index](references/lessons-index.md), then only the matching reference. Apply that fix, then rerun the smallest failing flow.
10. After fixes, run the planned final full validation. Write one named native report and one same-stem Chinese Markdown summary, including when the flow fails.
11. For Cloud, poll `get_cloud_run_status` until terminal before `describe_cloud_run`. Cloud artifacts do not replace the native report, same-stem summary, or final rerun status.

## Mobile context gate

Confirm platform (`ios` / `android` / `both` / `hybrid`), app artifact, app identity, target, backend dependency, launch control, accounts and data, selectors, and system capabilities. An app-mocked flow needs a contract, real sample, existing fixture, launch argument, or explicit user confirmation. Do not report it as full-stack E2E.

## Flow assets

Store `.yml` flows in `maestro/flow/`. Use English file names and Maestro `name` fields. Business flows use lower-kebab-case, such as `maestro/flow/login-success.yml`. Full regression uses `maestro/flow/smoke.yml`. Material platform splits use `maestro/flow/ios/` and `maestro/flow/android/`. Keep one flow per scenario unless the project already has a stronger layout. Trace the BDD path, scenario, platform, and run mode. Keep secrets out of flow files.

## Report gate

A planned run requests a native report with `--format` / `--output` or the project reporter, unless prerequisites block the runner. Write the named report and same-stem Chinese Markdown under `.maestro/reports/`:

```text
.maestro/reports/maestro-report-{flow_name}-{branch_slug}-{YYYY_mm_dd}-{HH_MM_SS}.xml
.maestro/reports/maestro-report-{flow_name}-{branch_slug}-{YYYY_mm_dd}-{HH_MM_SS}.html
.maestro/reports/maestro-report-{flow_name}-{branch_slug}-{YYYY_mm_dd}-{HH_MM_SS}.md
```

`flow_name` is the flow stem, including `smoke`. Local timestamp shape is `YYYY_mm_dd-HH_MM_SS`. `branch_slug` keeps letters, digits, `.`, `_`, and `-`. Record the raw branch and `branch_slug`. `branch_slug` is not revision identity. Stdout-only output never satisfies the final report gate. If Maestro produces no native report, mark `Final Test Report` and `Run Summary MD` `blocked`. Load the installed [run-summary.zh-CN.md.template](../project-validation/references/run-summary.zh-CN.md.template) before writing the summary. Do not treat `~/.maestro/tests` as the preserved report.

Scenario-backed execution evidence is valid only as v2: the Maestro JUnit testcase must carry an extractable `sbtd.sourceLocatorDigest` property that equals the recomputed source locator, and the envelope must pass `scripts/validate_validation_evidence.py` from the installed `project-validation` Skill root, not this Maestro Skill directory. If the reporter cannot emit that property, keep the human-readable report and mark v2 scenario execution evidence `blocked`. Do not fabricate a link. A dirty developer worktree remains `local-only`.

## Visual evidence

Export a real PNG or video key frame for each critical UI path. Open the image and inspect it for clipping, broken wrapping, and overflow. Record the screenshot path or the actual cause when capture is impossible; missing evidence does not pass. Do not substitute DOM or source code for visual inspection.

## Known issues

Known-issue references load lazily. Do not read them before a failure. Read [lessons index](references/lessons-index.md) only after setup, run, or device inspection fails. Load a referenced file only when tags, keywords, error text, platform, or version match.

## Output

Report `Maestro Flow Assets`, `Mobile Platform Scope`, `Mobile E2E Mode`, `Mock Strategy`, flow paths, source `.feature` paths and scenario names, CLI / Java / device status, commands, `rtk` (`used` / `skipped-for-report` / `fallback-native` / `not-available` / `not-needed`), report paths, `Run Summary MD`, `Evidence Source`, `Source Revision`, `Environment Alignment`, `Evidence Publication`, any evidence sidecar, rerun results, the runtime artifact location, the loaded known-issue reference, and remaining risk.
