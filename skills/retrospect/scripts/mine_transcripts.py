#!/usr/bin/env python3
"""Mine Claude Code transcripts for process-retrospective signals.

Deterministic part of the `retrospect` skill: reads ~/.claude/projects/*/*.jsonl,
quantifies correction rate, extracts corrective/frustration user turns, and counts
tool/skill/agent usage plus harness "no visible output" nudges.

Output is JSON on stdout (machine-readable) plus a human summary on stderr.
Exit 0 = ran and found transcripts; 3 = no transcripts matched; 2 = bad args.
Idempotent and read-only — never writes to the project transcripts.
"""
import argparse, json, os, re, glob, sys, collections, statistics

# transcripts contain non-ASCII (Hungarian, box-drawing); force UTF-8 on Windows consoles
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except Exception:
        pass

CORRECT = re.compile(
    r"\b(no+|nope|stop|wait|actually|don'?t|do not|again|still|why (did|are|is|would)|"
    r"i (said|told|asked)|you (didn'?t|forgot|missed|broke|keep|removed|deleted)|"
    r"that'?s (wrong|not)|not what|revert|undo|instead|as i said|like i said|"
    r"you were supposed|not again|this is wrong)\b", re.I)
FRUST = re.compile(r"(!!+|\?\?+|ffs|come on|seriously|for f|jesus|omg|ugh|wtf|stop doing|how many times)", re.I)
SILENT = re.compile(r"no visible output", re.I)
SYNTH_MARKERS = ("<command-name>", "<local-command", "<system-reminder", "Caveat:",
                 "<command-message", "[Request interrupted", "<bash-",
                 "This session is being continued", "hookSpecificOutput",
                 "<user-memory", "<EXTREMELY_IMPORTANT", "<SUBAGENT",
                 "<task-notification>")

def texts_from(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for p in content:
            if isinstance(p, dict):
                if p.get("type") == "text":
                    out.append(p.get("text", ""))
                elif p.get("type") == "tool_result":
                    return None  # tool result, not a human prompt
            elif isinstance(p, str):
                out.append(p)
        return "\n".join(out)
    return None

def is_synthetic(t):
    if not t:
        return True
    return any(m in t for m in SYNTH_MARKERS)

def pick_projects(root, requested, top):
    all_dirs = [d for d in glob.glob(os.path.join(root, "*")) if os.path.isdir(d)]
    if requested:
        want = set(requested)
        return [d for d in all_dirs if os.path.basename(d) in want]
    # rank by transcript line volume, take top N
    ranked = []
    for d in all_dirs:
        n = sum(sum(1 for _ in open(f, encoding="utf-8", errors="replace"))
                for f in glob.glob(os.path.join(d, "*.jsonl")))
        ranked.append((n, d))
    ranked.sort(reverse=True)
    return [d for _, d in ranked[:top]]

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", default=os.path.expanduser(r"~/.claude/projects"),
                    help="projects root (default ~/.claude/projects)")
    ap.add_argument("--projects", nargs="*", default=None,
                    help="explicit project dir names; omit to auto-pick top-N by volume")
    ap.add_argument("--top", type=int, default=7, help="how many projects when auto-picking")
    ap.add_argument("--max-quote", type=int, default=280, help="max chars per quoted turn")
    ap.add_argument("--quotes", type=int, default=200, help="max corrective turns to emit")
    args = ap.parse_args()

    projects = pick_projects(args.root, args.projects, args.top)
    if not projects:
        print(json.dumps({"error": "no matching projects", "root": args.root}))
        return 3

    per_project = {}
    quotes, tools = [], collections.Counter()
    skills, agents = collections.Counter(), collections.Counter()
    lens = []
    silent_total = 0

    for d in projects:
        proj = os.path.basename(d)
        nu = nc = nf = na = 0
        for f in glob.glob(os.path.join(d, "*.jsonl")):
            for line in open(f, encoding="utf-8", errors="replace"):
                line = line.strip()
                if not line:
                    continue
                try:
                    o = json.loads(line)
                except Exception:
                    continue
                msg = o.get("message") or {}
                role = msg.get("role")
                content = msg.get("content")
                if o.get("type") == "user" and role == "user":
                    txt = texts_from(content)
                    if SILENT.search(txt or ""):
                        silent_total += 1
                        continue
                    if txt is None or is_synthetic(txt):
                        continue
                    nu += 1
                    lens.append(len(txt))
                    hit, fr = CORRECT.search(txt), FRUST.search(txt)
                    if hit:
                        nc += 1
                    if fr:
                        nf += 1
                    if (hit or fr) and len(txt) < 600 and len(quotes) < args.quotes:
                        quotes.append({"project": proj,
                                       "text": txt.strip().replace("\n", " ")[:args.max_quote]})
                elif o.get("type") == "assistant" and role == "assistant":
                    na += 1
                    if isinstance(content, list):
                        for p in content:
                            if isinstance(p, dict) and p.get("type") == "tool_use":
                                name = p.get("name", "")
                                tools[name] += 1
                                inp = p.get("input") or {}
                                if name == "Skill":
                                    skills[inp.get("skill", "?")] += 1
                                if name in ("Task", "Agent"):
                                    agents[inp.get("subagent_type", "?")] += 1
        rate = round(100 * nc / nu, 1) if nu else 0.0
        per_project[proj] = {"user_turns": nu, "corrections": nc,
                             "correction_rate_pct": rate, "frustration": nf,
                             "assistant_turns": na}

    tot_u = sum(p["user_turns"] for p in per_project.values())
    tot_c = sum(p["corrections"] for p in per_project.values())
    result = {
        "projects_analyzed": [os.path.basename(d) for d in projects],
        "totals": {
            "user_turns": tot_u, "corrections": tot_c,
            "correction_rate_pct": round(100 * tot_c / tot_u, 1) if tot_u else 0.0,
            "frustration": sum(p["frustration"] for p in per_project.values()),
            "assistant_turns": sum(p["assistant_turns"] for p in per_project.values()),
            "silent_output_nudges": silent_total,
            "median_prompt_len": int(statistics.median(lens)) if lens else 0,
        },
        "per_project": per_project,
        "top_tools": tools.most_common(20),
        "skill_invocations": skills.most_common(30),
        "subagents": agents.most_common(20),
        "corrective_turns": quotes,
    }
    print(json.dumps(result, indent=2, ensure_ascii=False))
    t = result["totals"]
    print(f"[retrospect] {len(projects)} projects | correction rate "
          f"{t['correction_rate_pct']}% ({tot_c}/{tot_u}) | "
          f"{t['silent_output_nudges']} silent-turn nudges | "
          f"{len(quotes)} corrective turns captured", file=sys.stderr)
    return 0

if __name__ == "__main__":
    sys.exit(main())
