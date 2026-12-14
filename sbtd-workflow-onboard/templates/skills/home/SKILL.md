---
name: home
description: "Manual-only (/home, $home, or /skill:home). Never auto-invoke. Manage an explicitly selected Home Repo workspace."
disable-model-invocation: true
---

# Home Repo

Run only after the user explicitly invokes Home using their host's entry point:

| Host | Explicit invocation |
| --- | --- |
| Oh My Pi (OMP) | `/skill:home <args>` (native Skill; no `/home` wrapper) |
| Codex CLI / App | `$home <args>` or select `home` from `/skills` |
| Antigravity App / `agy` CLI | `/home <args>` |
| Claude Code | `/home <args>` |
| Kimi Code CLI / Desktop | `/home <args>` or `/skill:home <args>` |

## Run from the user's current directory

Resolve `scripts/home_repo.py` relative to this installed Skill, not to the user's directory. Invoke it with `python3` on POSIX, or `py -3` on Windows (`python` if `py` is unavailable and `python` is Python 3). Pass the script's absolute path as one argument. Keep the working directory unchanged.

Preserve the user's argument boundaries, including quoted paths that look like options. Use structured argv where available; otherwise quote each argument for the active shell. Never paste the raw invocation into a shell or infer a missing path, option, or approval. Ask if the intended arguments are unclear.

- No arguments identifies the current directory. `parent`, `status` (without `--fix`), and `launch` are read-only. `launch` only prints host-specific access suggestions; it does not launch a host or grant access.
- Codex `workspace-write` limits external writes, not reads; OMP `--add-dir` adds context, not access control. AGY `--sandbox` confines terminal commands, not built-in file tools. See AC-07 for versions and `--add-dir` behavior.
- `setup`, `add`, `sync`, and `status --doctor --fix` can write. First run with `--json` and without `--confirm-plan`. A preview returns a nonzero exit and a `plan_id`; distinguish it from an error.
- Show the exact targets and changes. Wait for explicit approval, then rerun the same operation with `--confirm-plan` and that `plan_id`. If the plan changes, show the new preview and ask again. An invocation or alias alone grants no write permission.
- Never write to an existing child repository or its Git metadata. Clone or initialize only in the approved empty target. Read a child's `AGENTS.md` explicitly before entering or modifying it; directory access is not authorization.
- Keep team-local paths out of shared files. Do not change host configuration, task branch bindings, or developer identity to bypass a boundary.

Use [Home Repo contract](references/home-repo-spec.md) for options, modes, membership, sandbox limits, and recovery.
