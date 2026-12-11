---
name: gherkin-bdd
description: Use when adding, changing, reviewing, testing, synchronizing, or read-only ingesting user-visible behavior with BDD, Gherkin, Given/When/Then scenarios, .feature files, acceptance criteria, knowledge catalogs, or bug-fix behavior specs.
---

# Gherkin BDD

Use this Skill for user-visible behavior. In strict tasks, new or changed behavior that a user, administrator, API client, CLI user, integration system, exported file consumer, notification recipient, or permission/error-state observer can see must have a persistent BDD scenario before implementation is completed. In default/lite tasks, apply this Skill when user-visible behavior, project rules, risk, or explicit delivery requirements call for persistent behavior evidence.

BDD does not replace PRD, DDD, TDD, project validation, or task workflows. It turns confirmed acceptance behavior into executable examples. The persistent `.feature` file is the behavior source of truth. Align PRD and `.feature` before tests and code when they disagree.

## Scope

Use this Skill for BDD, Gherkin, Given/When/Then, `.feature` files, acceptance criteria, behavior specs, user-visible UI, API, CLI, export, notification, permission, error, or integration changes, user-visible bug fixes, and read-only catalogs of repository-owned `.feature` files.

Skip BDD only when the change is not user-visible, such as internal refactoring, dependency or tool configuration, purely mechanical formatting, or visual or text-only polish that does not change behavior or meaning. When skipping after code changes, report the reason.

## Mode precedence

Apply the first match. Do not mix modes.

1. `sync` or `同步` selects BDD Sync Mode, even when the request also asks to read. Follow [BDD Sync](references/sync.md).
2. Knowledge Ingest applies only to explicit read-only intent (`read` / `读取`) with no `sync` / `同步` and no mutation intent (`add / change / update / delete` or `写入 / 新增 / 修改 / 更新 / 删除`). A read-then-mutate request stays in the normal workflow. Follow [Knowledge Ingest](references/ingest.md). Do not invoke `knowledge-base-integration` unless the user explicitly invoked that Skill. Native Git and file reads stay available.
3. Otherwise use the workflow below. Strict requires the persistent scenario before implementation completes. default/lite writes that scenario only when user-visible behavior, project rules, risk, or explicit delivery requirements call for persistent behavior evidence.

## Language decision

Before creating or rewriting a `.feature` file, decide and report the scenario text language and the Gherkin keyword language:

1. Inspect existing `.feature` files, BDD runner configuration, and project-level BDD rules.
2. If matching files exist, follow the nearest bounded context or feature area.
3. If none exist and the user did not request another language, use Simplified Chinese scenario text, English Gherkin keywords, and omit `# language: zh-CN`.
4. Report both languages before writing or patching the file.

Do not infer English scenario text from English keywords, PRDs, identifiers, package names, or product names. Keyword, glossary, and first-file rules are in [language](references/language.md).

## Workflow

1. Decide whether the change is user-visible and whether BDD is the selected behavior-evidence method. Completion: the mode, and any skip reason, is explicit.
2. Read existing `.feature` files and project vocabulary. Run the language decision and report both languages.
3. If domain terms or boundaries are unclear, follow the project's clarification and `book-ddd-distilled-modeling` rules before finalizing scenarios.
4. Create or update the persistent `.feature` file before implementation, unless the project explicitly uses another persistent spec location. Use [scenarios](references/scenarios.md) for location, shape, split-repository evidence, and backfill. Classify an incomplete chain before confirming a scenario.
5. Derive tests from scenarios. Use the project Gherkin runner when one exists. Otherwise trace each test by name, comment, file layout, or project convention. If new Mobile or Hybrid device flows need `maestro-mobile-e2e`, ask the user to invoke it explicitly.
6. For new behavior or a selected bug fix, run the derived test first and confirm the intended failure before implementation when the project supports a red run.
7. Implement the smallest change that makes the scenario-backed tests pass.
8. Confirm that PRD, `.feature`, tests, code, and any contract or mock assumptions agree.

Tag a scenario that cannot be automated `@todo`, or the project marker, and add an adjacent blocker comment with temporary manual verification instructions. Do not drop it.

## Output

Report files created, updated, deleted, unchanged, or proposed for deletion; the language decision; the evidence class when relevant; scenarios added, changed, removed, or `@todo`; how each scenario traces to a test; whether each derived test is `full-stack`, `contract-backed`, `mock-backed`, `app-mocked`, `smoke-only`, or `blocked`; `Mock Strategy` when the real chain cannot run; any skip reason; and conflicts among PRD, `.feature`, tests, and code. Sync and ingest reports follow their references.
