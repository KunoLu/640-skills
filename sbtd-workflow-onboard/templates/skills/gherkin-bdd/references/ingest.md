# Knowledge Ingest Mode

Use this reference only after `SKILL.md` selects Knowledge Ingest. This mode builds a derived knowledge view from repository-owned `.feature` files without updating source specifications. It does not alter BDD Sync Mode.

Do not invoke `knowledge-base-integration` unless the user explicitly invoked that Skill. When the user has invoked it, follow that Skill's Commands and its runtime contract: [knowledge-base-integration](../../knowledge-base-integration/SKILL.md). That Skill owns registry validation, ref resolution, Revision Set creation, complete no-ID Gherkin catalog generation, static or manifest binding scan, conflict candidates, idempotency, and metrics. This Skill retains the BDD and source-of-truth rules. Native Git object reads and file reads stay available without that Skill.

## Rules

1. Read the requested repository paths, configured target refs, and feature roots. A target ref may be a branch, tag, or commit SHA. Prefer the knowledge-base or product registry configuration; otherwise require an explicit ref. Do not silently fall back from a missing configured ref to the current checkout or default branch.
2. Resolve every requested ref to an exact commit SHA before parsing. Record both the requested ref and the resolved SHA. The configured target branch, such as `staging`, identifies which revision is authoritative; the exact SHA identifies the immutable snapshot that was ingested.
3. Do not switch branches in a developer's active worktree. Read Git objects directly or use an isolated, disposable worktree or runtime directory when a checked-out tree is required.
4. Parse the repository-owned `.feature` files without writing to the source repository. Capture repository key, ref, resolved SHA, feature path, Gherkin language, Feature, Rule, Scenario / Scenario Outline, Examples, tags, and source line where available.
5. Do not require or add Feature IDs, Scenario IDs, ownership tags, new naming conventions, or a Gherkin runner. Existing `.feature` content and project conventions remain unchanged.
6. Use a composite source locator such as repository key + feature path + Feature / Rule / Scenario name + Examples fingerprint + resolved SHA. Treat it as an ingestion locator, not a new persistent identifier written back to `.feature`.
7. Treat the aggregated behavior catalog as a derived, rebuildable view. The `.feature` files on each configured target ref remain the behavior source of truth. Similar or conflicting behaviors across repositories are overlap or conflict candidates for human review; do not automatically merge, rewrite, move, or delete them.
8. Do not create, update, delete, rename, or reformat `.feature` files, tests, reports, manifests, or source code. `Mutation` must remain `none`. If the requested ref, repository, or feature root cannot be read, report `partial` or `blocked` rather than guessing.

## Output

- `Knowledge Ingest`: `run` / `partial` / `blocked`.
- For each repository: repository key or path, requested ref, resolved commit SHA, feature roots, parsed file / feature / scenario counts, and read status.
- Source locators for parsed behavior without requiring persistent Feature or Scenario IDs.
- Cross-repository overlap or conflict candidates, with evidence and confidence stated as candidates rather than source-of-truth changes.
- Missing refs, unreadable repositories, parser gaps, unsupported Gherkin constructs, and any resulting coverage limitation.
- `Mutation`: `none`.
