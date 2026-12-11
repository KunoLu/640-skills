# Stable External Skills

These snapshots pin the external Skills used by SBTD Onboard. `MANIFEST.json`
records upstream commits, reference tags, synchronization dates, licenses,
and tree digests before and after any replayable local overlay. `OVERLAYS.json`
declares the edits. Update snapshots only through reviewed stable promotion.

| Repository | License | Included notices |
|---|---|---|
| `mattpocock/skills` | MIT | `licenses/mattpocock-skills-LICENSE` |
| `pbakaus/impeccable` | Apache-2.0 | `licenses/impeccable-LICENSE`, `licenses/impeccable-NOTICE.md` |
| `shadcn-ui/ui` | MIT | `licenses/shadcn-ui-LICENSE.md` |
| `DietrichGebert/ponytail` | MIT | `licenses/ponytail-LICENSE` |
| `ayghri/i-have-adhd` | MIT | `licenses/i-have-adhd-LICENSE` |

## Impeccable local modifications — 2026-12-11

**Apache-2.0 §4(b):** SBTD modified `skills/impeccable/SKILL.md` to prioritize
the repository's existing design system and component library, and to require
Vision inspection of real rendered PNG screenshots or key frames. SBTD added
`skills/impeccable/agents/openai.yaml` to declare the Codex invocation policy.
Both files identify these changes in their headers. The upstream Apache license
and NOTICE are preserved separately. The upstream `reference/` and `scripts/`
trees are not modified by the overlay.
