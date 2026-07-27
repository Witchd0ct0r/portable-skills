---
name: boot
description: Boot a project by reading its newest handoff and summarizing current state, then wait for the next task.
---

# Boot

Boot a project by restoring context from its latest handoff. Do NOT start any work yet.

1. Locate the newest handoff:
   - If the user names a specific file, use it.
   - Else find the most recent file under `docs/handoffs/` (by filename date, then file
     modification time). Try `docs/handoffs/`, then `docs/superpowers/handoffs/`, then any
     `**/handoffs/*.md`.
   - If none exists, say so and ask where to pick up.
2. Read that handoff directly (skip any file-compression/summarization tooling unless the user
   has asked for it for this session).
3. Also read `CLAUDE.md` / `README.md` (or the equivalent project-instructions file for this
   agent) at the project root if present.
4. List `docs/runbooks/` if it exists — note which operational runbooks are available (deploy,
   environment, etc.) so they get reused instead of re-derived during the session.
4a. If `docs/handoffs/` exists but `docs/runbooks/` does not, offer once, as part of the
   report in step 5, to create it: "This project doesn't have `docs/runbooks/` yet — want
   to set it up?" On yes, create `docs/runbooks/README.md`:

   ```markdown
   # Runbooks

   Reusable operational knowledge for this project: deploy topology, host/SSH/env facts
   (where secrets live and how to use them — never the secrets themselves), build & verify
   commands, and recipes for recurring problems. Helper scripts go in `scripts/`.

   Before deriving how to do an operational task, check here first. After solving something
   reusable, record it here.
   ```
5. Report back, concisely:
   - **Handoff read:** path + date
   - **Where we left off:** current phase / last completed work
   - **Open items / next steps** the handoff lists
   - **Any blockers or warnings** flagged in it
6. STOP and wait for the user to describe today's task. Do not begin implementing.
