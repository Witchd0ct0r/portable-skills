---
name: handoff
description: Use when the user says stop, break, wrap up, end the session, "give me a resume prompt", "save to handoff", or is about to run out of context and wants the next session to pick up cleanly.
---

# Handoff

Write a resume document so the next session starts with full context instead of the user
re-explaining. Handoffs are the continuity backbone across Claude Code sessions — read at
start (via `/boot`), written at stop.

**Core principle:** the next session should be able to continue from the handoff alone,
without the user re-deriving deploy topology, decisions, or where work stopped.

## Workflow

0. **Stop what you started.** Review this session's own actions for any dev/local server,
   watcher, or background process you started and haven't already stopped. Stop it now.
   Note in the handoff's "State" section either that it was stopped, or that none was
   running — don't leave this unstated.
1. **Locate the handoff dir.** Use the project's existing convention if present
   (`docs/handoffs/`, else `docs/superpowers/handoffs/`). Create `docs/handoffs/` if none.
2. **Name it** `YYYY-MM-DD-HHMM-<short-topic>.md` (matches the newest-file sort `/boot` uses).
3. **Write the sections below.** Fill from this session — do not invent. Link the plan/spec
   files by path, don't paste them.
4. **Report** the path back and confirm what the next session should start with.

## Template

```markdown
# Handoff — <topic> — YYYY-MM-DD HHMM

## State
One paragraph: what phase we're in, what just got done, what's verified vs unverified.

## Completed this session
- <thing> (commit / file / evidence)

## Next steps (in order)
1. <the very next action, concrete enough to start cold>

## Open items / blockers
- <blocker> — what's needed to unblock

## Key decisions & context
- <decision + why> — so it isn't relitigated
- Reusable deploy/env facts → put them in `docs/runbooks/` (durable), not here. Link them.

## Files that matter
- `path` — why it matters
```

## Quality checks

- **No server left running** — if this session started a dev/local process, it's stopped
  before the handoff is written, and the handoff says so either way.
- **Next-step is startable cold** — a fresh session could act on step 2 without asking.
- **Unverified work is labeled** — never write "done" for something not verified (evidence
  before assertions).
- **Env/deploy facts captured in `docs/runbooks/`** — recurring re-derivation (SSH users,
  hosts, keys, build/verify commands) belongs in the durable runbooks, not lost in a handoff.
- **No pasted plans** — link by path; keep the handoff scannable.

## Common mistakes

- Narrating the session instead of stating restartable next steps.
- Claiming completion for unverified changes.
- Omitting the deploy/config facts the user had to re-explain last time.
