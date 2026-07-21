---
name: retrospect
description: Use when the user asks to retrospect, review the development process, do a post-mortem, analyze recurring mistakes or repeated corrections across sessions, or turn past Claude Code work into permanent CLAUDE.md rules, hooks, skills, or memory.
---

# Retrospect

Turn past Claude Code sessions into permanent improvements. The point is **not** a
summary — it is to find what the user had to correct *repeatedly* and convert each
recurring correction into a durable fix (CLAUDE.md rule, hook, command, skill, or memory)
so it never has to be said again.

**Core principle:** every finding must be backed by transcript evidence (a count and a
verbatim quote), not intuition. If you can't quote it, don't claim it.

## Workflow

1. **Run the engine.** `scripts/mine_transcripts.py` reads `~/.claude/projects/*/*.jsonl`
   and emits JSON: per-project correction rate, quoted corrective turns, tool/skill/agent
   usage, and "no visible output" nudges. Auto-picks the top-N busiest projects.
   ```bash
   python scripts/mine_transcripts.py --top 7 > retro.json
   # scope to specific projects: --projects C--Private-BWE-weboldal C--Private-Loom
   ```
   Run `--help` for all flags. It is read-only and idempotent.

2. **Cluster the corrective turns into themes.** Read `corrective_turns` in the JSON.
   Group by what the user was actually re-steering (booting, a policy they keep disabling,
   a bug that survived commits, being asked to wait). Count occurrences per theme. This is
   the judgment step the script can't do.

3. **Find the root cause of each theme**, not the symptom. "Kept saying stop" → runs past
   checkpoints. "Kept disabling X" → a default-on policy that's usually unwanted.

4. **Map each theme to the cheapest durable mechanism** (see table). A config/CLAUDE.md
   edit that removes a whole class of corrections beats a behavioral reminder.

5. **Report** using the deliverable shape below. Rank findings by how many corrections
   each fix removes.

6. **Apply the safe changes; propose the rest.** Additive, local changes (new skill, new
   command, project memory) — do them. Edits to a **global/shared CLAUDE.md or settings**
   affect every project — propose a diff and get approval before writing.

   **Export prompt.** Immediately after creating or modifying a skill file (a `SKILL.md` or
   its supporting files), ask the user: "Export `<name>` to the portable-skills repo?" If yes:
   1. Convert it to the portable format: frontmatter reduced to exactly `name` + `description`
      (drop any Claude Code-only fields such as `allowed-tools`, `argument-hint`), and any
      hard-coded Claude Code tool names in the body (`Bash tool`, `Read tool`, `Skill tool`,
      etc.) reworded to describe the action generically (e.g. "use the Bash tool" → "run a
      shell command"). Keep domain concepts that are load-bearing to the skill's function
      (e.g. `CLAUDE.md` as a filename) as-is — genericizing those would make the skill wrong.
   2. Write the converted file(s) to `C:\private\refinement\skill_transfer\skills\<name>\`
      (this fixed absolute path, regardless of which project `retrospect` is running from).
   3. `git add` / commit inside that repo with a message describing what changed.
   4. `git push origin main`.
   If no, skip export and continue.

## Theme → mechanism

| Symptom in transcripts | Root cause | Durable fix |
|---|---|---|
| Same instruction re-typed every session | Manual ritual | Command or SessionStart hook |
| User keeps disabling a default | Default-on policy usually unwanted | Make opt-in in CLAUDE.md |
| Bug corrected across multiple commits | Fixing without reproduce/verify | Mandate systematic-debugging + verify |
| Same env/deploy facts re-derived | Not persisted | Project memory / project CLAUDE.md |
| Bare "stop" / picked unchosen option | Runs past checkpoint | Checkpoint rule in CLAUDE.md |
| "ask again / wait for me" | Advanced on assumed answers | Stop-after-questions rule |
| Harness "no visible output" nudges | Turn ended on tool calls | Always-end-with-text rule |

## Deliverable shape

- **Headline metric:** overall correction rate (from `totals`), as the KPI to drive down.
- **Recurring observations:** each with a count + one verbatim quote.
- **Root causes, ranked** by corrections removed.
- **Fix table:** finding → mechanism → corrections removed.
- **Applied vs proposed:** what you changed now, what needs approval.

## Quality checks

- Every finding cites a count and a real quote. No unquantified claims.
- Successes are captured too (high-usage skills that worked) — keep, don't just fix.
- Global CLAUDE.md / settings edits are proposed, never silently applied.
- Prefer one config change that kills a class of corrections over many soft reminders.

## Common mistakes

- **Summarizing instead of pattern-finding.** A recap of what happened is not a retrospective. Find the *repeats*.
- **Fixing symptoms.** "Add a reminder to not do X" when X keeps happening means the mechanism is wrong — change the default, not the reminder.
- **Silently editing shared config.** Global CLAUDE.md affects every project; propose first.
- **Skipping the script.** The counts anchor the analysis and prevent cherry-picking one loud session.
