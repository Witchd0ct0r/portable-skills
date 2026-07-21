# Portable Skills

A personal library of portable agent skills — reusable instruction sets that work as either
a Claude Code skill or plain instructions handed to any other agentic tool (e.g. a
Qwen-backed agentic CLI run through PowerShell/ollama).

## What's a "skill" here

Each skill is a folder under `skills/<name>/` containing a `SKILL.md`: a short YAML
frontmatter block (`name`, `description`) followed by Markdown instructions. The format has
no Claude Code-specific fields (no `allowed-tools`, no `argument-hint`) and avoids hard-coding
Claude Code's own tool names in the instructions, so the same file can be handed to a different
agent and still make sense.

## Using a skill with Claude Code

Copy the skill's folder into `~/.claude/skills/` (personal, all projects) or a project's
`.claude/skills/` (project-scoped), then invoke it normally — Claude Code discovers skills by
their `SKILL.md` frontmatter.

## Using a skill with Qwen / other agentic CLIs

There's no assumed auto-discovery mechanism on that side. Point the tool at the `SKILL.md`
file directly, or paste its contents into the session as instructions/context, and follow the
workflow it describes.

## Skills in this repo

- **retrospect** — mine past Claude Code sessions for recurring corrections and turn them into
  durable fixes (CLAUDE.md rules, skills, commands, memory). Its engine script
  (`scripts/mine_transcripts.py`) reads Claude Code's own transcript files
  (`~/.claude/projects/*/*.jsonl`) — that part is Claude Code-specific by nature; the rest of
  the skill (clustering, root-causing, reporting) is general.
- **boot** — read a project's newest handoff doc and summarize where things left off before
  starting new work.
- **handoff** — write a resume document at the end of a session so the next one can continue
  without the user re-explaining state.

## License

MIT — see `LICENSE`.
