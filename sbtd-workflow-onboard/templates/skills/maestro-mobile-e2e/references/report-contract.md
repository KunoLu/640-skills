# Maestro report contract

Read this file before a formal Maestro run, a report rename, evidence publication, a Cloud diagnosis, or a failure rerun. Flow layout stays in [flow assets](flow-assets.md).

## Visual evidence

Export a real rendered PNG or video key frame from each critical UI path on the target device or simulator. Open each image and inspect clipping, broken wrapping, and overflow. Record the screenshot path with its flow, device and state, or the actual cause when capture is impossible; do not mark missing visual evidence as passed. Do not substitute DOM or source code for visual inspection. A Cloud view hierarchy or command JSON is diagnostic only. Keep production screenshots and sensitive data out of the artifacts.

## Native report

Formal Mobile / Hybrid runs must not blindly use `rtk`. Prefer native `maestro test` for any run that writes `.xml`, `.html`, trace, artifact, or Markdown evidence. If `rtk` was used, verify the expected report exists, its mtime and size changed during this run, and its contents match the flow just executed. If the file is missing, stale, empty, mismatched, or `rtk` output suggests cache hit, replay, or a skipped write, rerun the same scope with native `maestro test`. The native result is authoritative.

Debugging and targeted reruns may use stdout only. Stdout-only runs never satisfy the final formal report gate. If a debugging rerun does produce a native report, preserve that timestamped snapshot before another Maestro command can overwrite it. Multiple local snapshots are allowed. The final result is still the last planned full rerun. If the last useful run was stdout-only and Mobile / Hybrid E2E remains in formal scope, rerun with a native reporter or mark `Final Test Report` and `Run Summary MD` `blocked`.

Use the project-required native reporter. Default to JUnit when CI needs machine-readable output. Use HTML only when the project or user asks for a human-readable local report. Prefer writing directly to the branch-and-timestamped file. If a wrapper can only emit into a fixed or runner-managed directory, use `.maestro/reports/.maestro-current/` as temporary output, then copy or rename to `maestro-report-{flow_name}-{branch_slug}-{timestamp}` before the next Maestro run. Do not treat `~/.maestro/tests`, `.maestro-current/`, or a fixed `report.xml` / `report.html` path as the formal preserved report.

If configuration forces multiple reporters, treat them as one report set from the same run and still write one Markdown summary. If the CLI never produces a native report because prerequisites are blocked, the runner crashes before reporting, or the only command was stdout-only, mark the report and summary `blocked`. Do not claim generation.

`flow_name` stays the flow file stem even when the flow comes from a BDD `.feature`. The Markdown summary records the source `.feature` path and scenario name. Obtain the raw branch from the current git branch or the project / CI branch ref. Use `detached-{short_sha}` for detached HEAD and `unknown-branch` when no git context exists. Preserve only letters, digits, `.`, `_`, and `-` in `branch_slug`. Replace `/`, spaces, and other characters with `_`.

```bash
mkdir -p .maestro/reports
flow=maestro/flow/login-success.yml
flow_name=$(basename "$flow" .yml)
raw_branch=${GITHUB_HEAD_REF:-${GITHUB_REF_NAME:-}}
if [ -z "$raw_branch" ]; then
  raw_branch=$(git branch --show-current 2>/dev/null || true)
fi
if [ -z "$raw_branch" ]; then
  short_sha=$(git rev-parse --short HEAD 2>/dev/null || true)
  if [ -n "$short_sha" ]; then
    raw_branch="detached-${short_sha}"
  else
    raw_branch="unknown-branch"
  fi
fi
branch_slug=$(printf "%s" "$raw_branch" | LC_ALL=C tr -cs 'A-Za-z0-9._-' '_' | sed 's/^_*//; s/_*$//')
branch_slug=${branch_slug:-unknown-branch}
stamp=$(date +%Y_%m_%d-%H_%M_%S)
maestro test --format junit --output ".maestro/reports/maestro-report-${flow_name}-${branch_slug}-${stamp}.xml" "$flow"
```

## Chinese summary and revision

The Markdown summary is Chinese. Status enums, commands, paths, case / flow names, raw errors, and technical identifiers may stay in English. Include platform scope, run mode, mock strategy, raw branch, `branch_slug`, executed flows, source `.feature` path and scenario name, final report path, total rounds, each round command, failed flow, failure classification, fix summary, changed files, targeted rerun, affected subset rerun, final full rerun, skipped items, and remaining risk.

When the report is PR or knowledge-base evidence, also include evidence source, repository key, raw source ref, full commit SHA, worktree state, source revision, trigger, environment alignment, publication status, and the evidence sidecar or envelope path in [validation-evidence-contract.md](../../project-validation/references/validation-evidence-contract.md). `branch_slug` is not revision identity. Do not include real accounts, secrets, PII, production data, full tokens, sensitive headers, or production screenshots. A retained diagnostic PNG stays local unless publication rules allow a redacted copy.

Load the installed [run-summary.zh-CN.md.template](../../project-validation/references/run-summary.zh-CN.md.template) before writing. Keep its fixed section order, fill it from the native artifact, and apply its generated-summary checks. Add a device or platform appendix when needed. A retained historical run may only be reformatted as a separate labeled preview. Never silently rewrite it or present it as a fresh run.

For PR or knowledge-base evidence, generate a same-report-stem `.evidence.json` or reference a cross-tool envelope. Generic report evidence may use the project-validation v1 schema. Scenario-backed execution evidence is valid only as v2. The Maestro JUnit testcase must carry an extractable `sbtd.sourceLocatorDigest` that equals the recomputed source locator, and the envelope must pass `scripts/validate_validation_evidence.py` from the installed `project-validation` Skill root, not this Maestro Skill directory. If the reporter cannot emit that property, keep the human-readable report and mark v2 scenario execution evidence `blocked`. Do not fabricate a link. A dirty developer worktree remains `local-only`. Knowledge-server runs require an exact revision set. Ordinary local diagnostics do not require an evidence sidecar.

## Cloud diagnostics

Retain `upload_id` and `project_id` from `run_on_cloud`. Poll `get_cloud_run_status` until the upload is terminal. When a failing or warned flow provides `run_id`, use `describe_cloud_run` for that run. Read default individual artifacts first. Request the complete archive only when a screenshot or failed-step view hierarchy is necessary, because archive URLs are short-lived. Record links as diagnostic evidence only. Download and open an actual PNG or key frame before judging clipping, wrapping, or overflow. If the frame cannot be retained, record the actual cause.

## Failure rerun

1. Classify the failure as app code, test code, BDD / spec, mock / contract drift, environment / account / data / device, flaky / timing, or out-of-scope.
2. If it is in scope and fixable, apply the smallest fix.
3. Rerun the failed flow first.
4. After it passes, rerun the affected platform subset.
5. Run the planned final full validation. Generate the named native report and Chinese summary from that attempt whenever Maestro produced a native report, even if the flow failed.
6. If fail-fast stopped on the first failure, do not assume later flows passed. Continue unrun flows or rerun the planned final validation.

Maestro runtime artifacts still default to `~/.maestro/tests` on macOS / Linux unless the command or project config overrides the output directory. That directory is not a repo asset. An iOS real-device failure still uses the lazy lesson index. Do not apply a driver patch before the failure matches.
