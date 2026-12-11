---
name: handoff
description: "Manual-only (/handoff or $handoff). Never auto-invoke. Summarize a single-repository exploration for the next session."
argument-hint: "What will the next session be used for?"
disable-model-invocation: true
---

Use this Skill for temporary exploration in a single repository without an active SBTD task. For a registered single-repository SBTD task, use `sbtd_handoff.py` instead; it owns the resumable record in `docs/handoffs/`.

Save the temporary handoff to the OS temporary directory (`$TMPDIR` on Unix, `%TEMP%` on Windows), outside the workspace. Show a summary of at most 35 lines, including headings and blank lines. Use only the four sections below. Redact secrets and personal data. Link to existing evidence instead of copying it. Use the user's arguments to focus the next session.

## Current & Next SBTD Gate

Record the date, current gate, next gate, and any blocker. For exploration without a gate, say so. Recheck changing facts on resume.

## Goals

State the outcome and the next action.

## Verified Decisions

Record settled decisions and their evidence. Note unverified items explicitly and name any required next Skill here.

## Exact File Paths

List the handoff path and exact paths to evidence and instructions. Quote every literal import-like path in backticks, for example `@AGENTS.md`.
