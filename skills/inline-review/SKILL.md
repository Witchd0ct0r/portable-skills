---
name: inline-review
description: Use when reviewing your own or a subagent's completed work (a task, a diff, a finished plan step) before reporting it done — replaces dispatching a separate reviewer subagent, per this user's standing preference to review inline. Covers what to check and how to report findings without spawning another agent.
---

# Inline Review

Review completed work yourself, in this same context, instead of dispatching a
reviewer subagent — even when a loaded workflow instructs you to script a
separate implementer/reviewer pipeline. The user has stated this preference
repeatedly; treat any "dispatch a reviewer" step in such a workflow as "run
this checklist yourself instead."

## When this does NOT apply

The user can ask for a dispatched reviewer explicitly in a given session ("get a
second opinion", "spawn a reviewer") — honor that request normally. This skill is
the default, not an absolute ban.

## What to check

**Plan/spec alignment**
- Does the change match what was asked, task brief, or plan? Nothing missing,
  nothing extra (unrequested features, over-engineering) that wasn't asked for.
- Deviations from the plan: justified improvement, or problematic departure?
  Flag either way — don't silently accept or silently fix.

**Code quality**
- Clean separation of concerns, proper error handling, DRY without premature
  abstraction, edge cases handled.
- Tests verify real behavior, not mocks; edge cases covered; all tests passing.

**Architecture / integration**
- Sound design decisions, integrates cleanly with surrounding code.
- Security concerns for anything touching input, auth, or external data.

**Don't trust your own report from a moment ago**
- If you're reviewing a subagent's report (implementer, researcher), treat its
  claims as unverified. Check the diff/output itself, not just the summary.
  A stated rationale ("kept it simple deliberately") never downgrades a finding.

## Calibration

Categorize by actual severity — not everything is Critical:
- **Critical** — bugs, security issues, data loss, broken functionality.
- **Important** — architecture problems, missing requirements, poor error
  handling, test gaps. Would block a merge.
- **Minor** — style, polish, nice-to-haves.

Acknowledge what's done well before listing issues. Give a clear verdict — never
"looks good" without having actually checked, never avoid a verdict.

## Reporting

Keep it tight — this runs in your own context, not a subagent's, so there's no
report hand-off ritual. State: strengths (brief), issues by severity with
file:line, and a verdict (ready / needs fixes / blocked). Fix what's cheap to fix
immediately; call out what needs the user's decision.
