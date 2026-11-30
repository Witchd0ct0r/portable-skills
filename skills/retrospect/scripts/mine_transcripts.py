#!/usr/bin/env python3
"""Mine Claude Code transcripts for process-retrospective signals.

Deterministic, read-only, stdlib-only half of the `retrospect` skill. Two modes:

  EXTRACT (default)
    Reads ~/.claude/projects/*/*.jsonl and emits JSON containing coverage (scope, UTC
    window, evidence level, retention, warnings), CANDIDATE user turns with context, an
    AUDIT SAMPLE of random non-candidate turns, pasted-only turns (listed, never
    classified), and per-action exposure counts. The script never decides what is a
    correction: Claude labels every candidate and audit item (see SKILL.md).

  SUMMARIZE  (--summarize labels.json --from extract.json)
    Validates the labels and reports candidate-detected vs audit-discovered corrections,
    episodes, themes, approval types, recall status (audit cohorts are pooled only when the
    detector and the eligible population are unchanged) and descriptive, non-causal,
    unranked exposure rates. With a fix log it also screens each implemented fix.

  FIX LOG  (--fix-add / --fix-list / --fix-retire / --fix-update, --fixlog PATH)
    A minimal JSON file of fixes that were actually applied. A baseline is only ever derived
    from a real summarize output (--baseline-from) and never typed in; evaluation uses only
    data after the fix date, only when the period is comparable (same detector, label method,
    scope and opportunity definition), and judges the 95% interval of the DIFFERENCE between
    the two rates. Persistent records keep redacted excerpts and source references, never
    exact quotes. No database.

All dates and months are UTC. Scope: --scope all (default) | top | --projects A B.
Window: --since/--until (inclusive) or --period previous-month|last-30-days|last-90-days.

Exit codes: 0 ok; 2 bad args; 3 no transcripts matched; 4 label validation failed.
Never writes to the transcript directory.
"""
import argparse, collections, datetime, glob, hashlib, json, math, os, re, secrets, sys

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except Exception:
        pass

TZ_NOTE = "UTC"

# --------------------------------------------------------------------------
# Harness filtering
# --------------------------------------------------------------------------
WRAPPER_TAGS = ("system-reminder", "ide_opened_file", "ide_selection", "browser_instruction",
                "local-command-caveat", "local-command-stdout", "local-command-stderr",
                "task-notification", "user-memory", "EXTREMELY_IMPORTANT", "EXTREMELY-IMPORTANT",
                "SUBAGENT-STOP", "bash-input", "bash-stdout", "bash-stderr")
WRAPPER_RE = re.compile(r"<(%s)\b[^>]*>.*?</\1\b[^>]*>" % "|".join(map(re.escape, WRAPPER_TAGS)),
                        re.S | re.I)
PASTE_RE = re.compile(r'<pasted_content id="([^"]+)">(.*?)</pasted_content id="\1">', re.S)
PASTE_PLACEHOLDER = re.compile(r"\[pasted#\d+: \d+ chars\]")
SLASH_RE = re.compile(r"<command-name>")
SILENT_RE = re.compile(r"no visible output", re.I)
META_PREFIXES = (
    ("Base directory for this skill", "skill_expansion"),
    ("Your response above was stopped by a safety classifier", "classifier_stop"),
    ("This session is being continued", "compact_summary"),
    ("[Request interrupted", "interrupt"),
    ("[Image: source:", "attachment_note"),
    ("Caveat:", "local_command"),
)

# --------------------------------------------------------------------------
# Tiered heuristics. A match makes a turn a CANDIDATE only.
# --------------------------------------------------------------------------
STRONG = [re.compile(p, re.I) for p in (
    r"\bi (?:already |explicitly |clearly |just |also )?(?:said|told you|asked|mentioned|specified|explained|wrote|stated)\b",
    r"\byou (?:didn'?t|did not|forgot|missed|ignored|broke|overwrote|keep|kept|never|failed|skipped|misread|misunderstood)\b",
    r"\b(?:that'?s|this is|it'?s|that is) (?:still )?(?:wrong|incorrect|not (?:what|right|correct|how|working))\b",
    r"\bnot what i (?:asked|wanted|meant|said|expected)\b",
    r"\b(?:revert|undo|roll ?back)\b (?:that|this|it|the|your|all)\b",
    r"\b(?:as|like) i (?:said|told|asked|mentioned)\b",
    r"\bhow many times\b", r"\bnot again\b", r"\byou were supposed\b",
)]
CONTEXTUAL = [re.compile(p, re.I) for p in (
    r"^\W*(?:no+|nope|wrong|wait|stop|hold on|hang on)\b",
    r"\bwhy (?:did|do|would|are|were|is|isn'?t|didn'?t) (?:you|it|the|this|that)\b",
    r"\byou (?:removed|deleted|changed|added|used|touched|renamed|moved)\b",
    r"\bstill (?:not|wrong|broken|doesn'?t|isn'?t|no|the same|fails|failing|shows|showing|missing|there|happening)\b",
    r"\b(?:don'?t|do not|never|stop) (?:do|use|touch|change|add|remove|delete|make|create|run|write|edit|modify|call|ask|dispatch)\b",
    r"\b(?:wanted|meant|expected|asked for)\b.{0,40}\bnot\b",
    r"\b(?:this|that|it) (?:is not|isn'?t|was not|wasn'?t)\b",
    r"(?:!!+|\?\?+|\bffs\b|\bwtf\b|\bugh\b|\bseriously\b|come on)",
)]
REVISION = re.compile(
    r"^\W*(?:(?:can|could) you |please |also |and )*"
    r"(?:move|change|make|remove|delete|fix|rename|swap|replace|put|add|undo)\b", re.I)
WEAK = re.compile(r"\b(?:again|still|actually|instead|no|nope|wait|stop|don'?t|do not|wrong)\b", re.I)
WEAK_MAX_LEN = 200
POSITIVE = re.compile(
    r"^\W*(?:approved?|yes|yep|yeah|ok(?:ay)?|good|great|perfect|nice|thanks?|thank you|lgtm|"
    r"looks good|all (?:good|looks good)|go ahead|go for it|do it|proceed|sounds good|correct|"
    r"exactly|reads right|that works)\b", re.I)
POSITIVE_MAX_LEN = 160
# Imperative authorization: "merge", "push and release", "commence stage 1", "stage 0 approved".
# A candidate only; labelled go_ahead (or neutral). It can never be deliverable acceptance.
AUTH = re.compile(
    r"^\W*(?:(?:ok(?:ay)?|yes|and|then|now|please|lets?|let'?s|go and|go)[, ]+)*"
    r"(?:merge|push|release|publish|deploy|ship|commit|tag|commence|start|begin|proceed|continue|"
    r"apply|do it|do that|do the (?:tag|release|merge|push|publish|deploy|commit)|run it|go ahead|go)\b", re.I)
AUTH_ANY = re.compile(r"\b(?:approved?|commence|go ahead|go for it|green ?light)\b", re.I)
AUTH_MAX_LEN = 100
CONSTRAINT = re.compile(
    r"\b(?:never|always|must|only|don'?t|do not|make sure|ensure|without|keep|before (?:pushing|committing|you)|"
    r"not needed|no need|unless|should not|shouldn'?t|stay|approved|decided|we will|we need|i want|i don'?t want)\b",
    re.I)
# A turn after one of these starts a new task segment.
BOUNDARY = re.compile(r"\b(?:wrap(?:ping)? up|hand ?off|new project|next task|new task|start a new|"
                      r"bench the current)\b", re.I)

# Fingerprint of how a human turn is defined (harness filters) and of every detector pattern and length
# cap. Audit cohorts or fix-evaluation periods produced under different fingerprints describe different
# populations of opportunities and must not be pooled or compared.
DETECTOR_HASH = hashlib.sha256("|".join(
    [p.pattern for p in STRONG + CONTEXTUAL]
    + [REVISION.pattern, WEAK.pattern, POSITIVE.pattern, AUTH.pattern, AUTH_ANY.pattern]
    + [str(WEAK_MAX_LEN), str(POSITIVE_MAX_LEN), str(AUTH_MAX_LEN)]
    + [WRAPPER_RE.pattern, PASTE_RE.pattern, SLASH_RE.pattern, SILENT_RE.pattern]
    + [p for p, _ in META_PREFIXES]).encode()).hexdigest()[:12]
# Bump when the meaning of a label changes (class definitions, episode/theme rules, approval types).
METHOD_VERSION = "m1"

CLASSES = ("correction", "friction", "clarification", "requirement_change", "approval", "neutral")
NEEDS_EPISODE = ("correction", "friction")
APPROVAL_TYPES = ("deliverable_accepted", "praise", "go_ahead", "answer_affirmative")
NOT_FOR_AUTHORIZATION = ("deliverable_accepted", "praise")
CLASS_PRECEDENCE = ("correction", "friction")

EVIDENCE_LEVELS = ((200, "usable"), (50, "provisional"), (0, "insufficient"))
AUDIT_MIN_FOR_RECALL = 50
DEFAULT_RETENTION_DAYS = 30
EXPOSURE_MIN = 20                 # exchanges needed before a per-action rate is called meaningful
ATTRIBUTION_MIN_CORRECTIONS = 30  # below this many attributed corrections, action rates are descriptive only
FIX_MIN_OPPORTUNITIES = 50        # opportunities needed (baseline and current) before a fix can be judged
FIX_STATUSES = ("implemented", "working", "not_proven", "regressed", "retired")
FIX_MECHANISMS = ("claude_md", "hook", "skill", "command", "memory", "settings", "other")


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
def utc_today():
    return datetime.datetime.now(datetime.timezone.utc).date()


def short_project(name):
    return re.sub(r"^c--(?:private-|users-[^-]+-)?", "", name, flags=re.I) or name


def content_text(content):
    if isinstance(content, str):
        return content, False
    if isinstance(content, list):
        out = []
        for p in content:
            if isinstance(p, dict):
                if p.get("type") == "tool_result":
                    return "", True
                if p.get("type") == "text":
                    out.append(p.get("text", ""))
            elif isinstance(p, str):
                out.append(p)
        return "\n".join(out), False
    return "", False


def harness_kind(o, raw):
    if o.get("isSidechain"):
        return "sidechain"
    for prefix, kind in META_PREFIXES:
        if raw.lstrip().startswith(prefix):
            return kind
    if o.get("isMeta"):
        return "meta_other"
    origin = o.get("origin")
    if isinstance(origin, dict) and origin.get("kind") not in (None, "human"):
        return str(origin.get("kind")).replace("-", "_")
    if SILENT_RE.search(raw):
        return "silent_nudge"
    if SLASH_RE.search(raw):
        return "slash_command"
    return None


def clean_turn(raw, max_text):
    stripped = WRAPPER_RE.sub("", raw)
    stripped_chars = len(raw) - len(stripped)
    pasted = []

    def _paste(m):
        pasted.append({"id": m.group(1), "chars": len(m.group(2).strip()),
                       "preview": re.sub(r"\s+", " ", m.group(2).strip())[:160]})
        return "[pasted#%d: %d chars]" % (len(pasted), len(m.group(2).strip()))

    stripped = PASTE_RE.sub(_paste, stripped)
    text = re.sub(r"\s+", " ", stripped).strip()
    return text[:max_text], pasted, stripped_chars


def tier_of(text, follows_question, edited_prev=False):
    sig = []
    for rx in STRONG:
        m = rx.search(text)
        if m:
            sig.append(m.group(0))
    if sig:
        return "strong", sig, None
    for rx in CONTEXTUAL:
        m = rx.search(text)
        if m:
            sig.append(m.group(0))
    if sig:
        return "contextual", sig, None
    if len(text) <= WEAK_MAX_LEN:
        ws = [m.group(0) for m in WEAK.finditer(text)]
        if ws:
            if follows_question:
                return None, ws, "weak_after_question"
            return "weak", ws, None
    elif WEAK.search(text):
        return None, [], "weak_in_long_turn"
    if edited_prev and len(text) <= 300 and REVISION.search(text):
        return "weak", ["revision_after_edit:" + REVISION.search(text).group(0).strip()], None
    if len(text) <= POSITIVE_MAX_LEN and POSITIVE.search(text):
        return "positive", [POSITIVE.search(text).group(0)], None
    if len(text) <= AUTH_MAX_LEN:
        m = AUTH.search(text) or AUTH_ANY.search(text)
        if m:
            return "authorization", [m.group(0).strip()], None
    return None, [], None


def norm_ws(s):
    return re.sub(r"\s+", " ", s or "").strip()


def parse_ts(ts):
    try:
        return datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except Exception:
        return None


def wilson(k, n, z=1.96):
    if n == 0:
        return None, None
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    a = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return max(0.0, (c - a) / d), min(1.0, (c + a) / d)


def diff_ci(k1, n1, k0, n0):
    """Newcombe hybrid-score 95% interval for (current - baseline) event rates, in events per 100.
    Built from the two Wilson intervals, so the uncertainty of BOTH periods counts; handles zero events."""
    p1, p0 = k1 / n1, k0 / n0
    l1, u1 = wilson(k1, n1)
    l0, u0 = wilson(k0, n0)
    d = p1 - p0
    lo = d - math.sqrt((p1 - l1) ** 2 + (u0 - p0) ** 2)
    hi = d + math.sqrt((u1 - p1) ** 2 + (p0 - l0) ** 2)
    return [round(100 * x, 2) for x in (d, lo, hi)]


REDACT_VERSION = "r3"
_BLOB = r"[A-Za-z0-9]{40,}"


def _path_repl(m):
    """Absolute paths expose user names and project/customer folder names: keep only the file name."""
    p = m.group(0).rstrip(".,;:)")
    base = re.split(r"[\\/]+", p.rstrip("\\/"))[-1] or "dir"
    return "[path]/" + base + m.group(0)[len(p):]

REDACT_RULES = tuple((kind, re.compile(rx, flags), rep) for kind, rx, flags, rep in (
    ("private_key", r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S, "[REDACTED:private_key]"),
    ("url_credentials", r"(\b[a-zA-Z][a-zA-Z0-9+.-]*://)[^\s/:@]+:[^\s/@]+@", 0, r"\1[REDACTED:credentials]@"),
    ("bearer", r"\b([Bb]earer|[Bb]asic)\s+[A-Za-z0-9._~+/=-]{8,}", 0, r"\1 [REDACTED:token]"),
    ("jwt", r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b", 0, "[REDACTED:jwt]"),
    ("vendor_token", r"\b(?:(?:AKIA|ASIA)[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
                     r"|xox[abprs]-[A-Za-z0-9-]{10,}|sk-(?:ant-|proj-)?[A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{30,}"
                     r"|(?:sk|pk|rk)_(?:live|test)_[A-Za-z0-9]{16,}|glpat-[A-Za-z0-9_-]{20,}|npm_[A-Za-z0-9]{30,})\b",
     0, "[REDACTED:token]"),
    ("secret_assignment", r"(?i)\b([a-z0-9_.-]*(?:password|passwd|pwd|passphrase|secret|token|api[_-]?key|apikey|"
                          r"access[_-]?key|private[_-]?key|client[_-]?secret|authorization|credential)s?)\b(\s*[:=]\s*)"
                          r"(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)", 0, r"\1\2[REDACTED:value]"),
    ("spoken_password", r"(?i)\b((?:password|passwd|pwd|passphrase|secret)s?\s+(?:is|was))\s+(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)",
     0, r"\1 [REDACTED:value]"),
    ("hex_blob", r"\b[A-Fa-f0-9]{32,}\b", 0, "[REDACTED:hex]"),
    ("alnum_blob", r"\b(?=[A-Za-z0-9]*\d)(?=[A-Za-z0-9]*[A-Za-z])" + _BLOB + r"\b", 0, "[REDACTED:blob]"),
    # UNC paths (\\server\share\... and //server/share/...) expose server, share and customer folder names;
    # the look-behind keeps URLs such as https://host/path out of this rule.
    ("abs_path_unc", r"(?<![\w:/\\.])(?:\\\\|//)[\w.$-]+[\\/][^\s\"'<>|]+", 0, _path_repl),
    ("abs_path_windows", r"\b[A-Za-z]:[\\/][^\s\"'<>|]*", 0, _path_repl),
    ("abs_path_posix", r"(?<![\w:/.~-])/(?:[\w.@+-]+/)+[\w.@+-]+", 0, _path_repl),
    ("email", r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", 0, "[REDACTED:email]"),
    ("ipv4", r"\b(?:\d{1,3}\.){3}\d{1,3}\b", 0, "[REDACTED:ip]"),
))


def redact(text):
    """Return (redacted_text, replacement_count). Idempotent. Used before anything is persisted."""
    n = 0
    for _kind, rx, rep in REDACT_RULES:
        text, k = rx.subn(rep, text)
        n += k
    return text, n


def evidence_level(human_turns):
    for floor, name in EVIDENCE_LEVELS:
        if human_turns >= floor:
            return name
    return "insufficient"


def resolve_window(args, today=None):
    """(since, until) as UTC 'YYYY-MM-DD' strings or None. `today` is injectable for tests."""
    since, until = args.since, args.until
    if args.period:
        if since or until:
            raise SystemExit("error: use --period OR --since/--until, not both")
        today = today or utc_today()
        if args.period == "previous-month":
            last = today.replace(day=1) - datetime.timedelta(days=1)
            since, until = last.replace(day=1).isoformat(), last.isoformat()
        else:
            n = 30 if args.period == "last-30-days" else 90
            since, until = (today - datetime.timedelta(days=n - 1)).isoformat(), today.isoformat()
    for v in (since, until):
        if v:
            try:
                datetime.date.fromisoformat(v)
            except ValueError:
                raise SystemExit("error: dates must be a real YYYY-MM-DD date, got %r" % v)
    if since and until and since > until:
        raise SystemExit("error: --since is after --until")
    return since or None, until or None


def in_window(ts, since, until):
    if not since and not until:
        return True
    if not ts:
        return False
    day = ts[:10]                      # transcript timestamps are UTC ('...Z')
    return (not since or day >= since) and (not until or day <= until)


def select_projects(args):
    dirs = sorted(d for d in glob.glob(os.path.join(args.root, "*")) if os.path.isdir(d))
    with_files = [d for d in dirs if glob.glob(os.path.join(d, "*.jsonl"))]
    without = [os.path.basename(d) for d in dirs if d not in with_files]
    if args.projects:
        want = set(args.projects)
        return "selected", [d for d in dirs if os.path.basename(d) in want], without
    if args.scope == "top":
        ranked = []
        for d in with_files:
            n = 0
            for f in glob.glob(os.path.join(d, "*.jsonl")):
                with open(f, encoding="utf-8", errors="replace") as fh:
                    n += sum(1 for _ in fh)
            ranked.append((n, d))
        ranked.sort(reverse=True)
        return "top", [d for _, d in ranked[:args.top]], without
    return "all", with_files, without


def claude_dir(root):
    """The Claude config directory that holds settings.json, history.jsonl and our fix log."""
    return os.path.dirname(os.path.normpath(root))


RETENTION_CHECK = ("read from the user settings.json on disk; this is not proof that the running Claude Code "
                   "loaded it. Confirm after a restart (see SKILL.md, 'Retention check')")


def read_retention(root):
    path = os.path.join(claude_dir(root), "settings.json")
    try:
        with open(path, encoding="utf-8") as fh:
            v = json.load(fh).get("cleanupPeriodDays")
    except Exception:
        v = None
    if isinstance(v, int) and v >= 1:
        return {"setting": v, "effective_days": v, "source": "user settings.json", "check": RETENTION_CHECK}
    return {"setting": None, "effective_days": DEFAULT_RETENTION_DAYS,
            "source": "default (key not set in the user settings.json)", "check": RETENTION_CHECK}


def read_prompt_history(root):
    path = os.path.join(claude_dir(root), "history.jsonl")
    months = collections.Counter()
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    t = json.loads(line).get("timestamp")
                except Exception:
                    continue
                if isinstance(t, (int, float)):
                    months[datetime.datetime.fromtimestamp(t / 1000, datetime.timezone.utc)
                           .strftime("%Y-%m")] += 1
    except Exception:
        return None
    return months


def rank_key(seed, rid):
    return hashlib.sha256(("%s|%s" % (seed, rid)).encode()).hexdigest()


# --------------------------------------------------------------------------
# EXTRACT
# --------------------------------------------------------------------------
class Tally:
    """Counters and collected records shared by every file of one extract run."""

    def __init__(self):
        self.cands, self.noncands, self.pasted_only = [], [], []
        self.tools, self.skills, self.agents = collections.Counter(), collections.Counter(), collections.Counter()
        self.harness, self.excluded, self.tiers = collections.Counter(), collections.Counter(), collections.Counter()
        self.month_turns = collections.Counter()                  # ALL human turns by month (ignores the window)
        self.exch_total = self.exch_action_n = 0
        self.exch_actions, self.exch_recent = collections.Counter(), collections.Counter()
        self.files_seen = self.files_in_window = 0
        self.stripped_turns = self.stripped_chars = self.human_total = 0
        self.lens = []
        self.all_first = self.all_last = self.win_first = self.win_last = self.human_first = None


def tool_label(name, inp):
    if name == "Skill":
        return "Skill:" + str(inp.get("skill", "?"))
    if name in ("Task", "Agent"):
        return "Agent:" + str(inp.get("subagent_type", "?"))
    return name


def build_task_context(prev_hist, task_origin, anchor, ctx_len):
    """What the task was when this turn arrived. All three sources are heuristics; Claude decides."""
    def mk(h, n):
        if not h:
            return None
        r = {"id": h["id"], "text": h["text"][:n], "ts": h["ts"]}
        if h.get("paste"):
            r["paste_preview"] = h["paste"]
        return r

    orig, cur, anc = (mk(prev_hist[0] if prev_hist else None, ctx_len),     # the session's first turn
                      mk(task_origin, ctx_len), mk(anchor, ctx_len))
    shown = {x["id"] for x in (orig, cur) if x}
    return {
        "is_first_turn_of_session": not prev_hist,
        "original_instruction": orig,
        "current_task_origin": ("same_as_original_instruction" if cur and orig and cur["id"] == orig["id"] else cur),
        "heuristic_anchor": ("same_as_current_task_origin" if anc and cur and anc["id"] == cur["id"]
                             else "same_as_original_instruction" if anc and orig and anc["id"] == orig["id"]
                             else anc),
        "earlier_constraint_like_turns": [mk(h, 200) for h in [x for x in prev_hist if x["constraint"]][-6:]
                                          if h["id"] not in shown],
        "recent_user_turns": [mk(h, 160) for h in prev_hist[-5:]],
    }


def scan_file(f, proj, ps, acc, args, since, until, gap):
    """Read one transcript file, updating the per-project stats `ps` and the run tally `acc`."""
    sid = os.path.splitext(os.path.basename(f))[0]
    file_hit = False
    hist, anchor, task_origin = [], None, None
    seg_flag, last_dt = True, None
    recent_exch = collections.deque(maxlen=3)
    asst_texts, asst_tools, asst_files = [], [], []
    open_rec, nxt_texts, nxt_tools = None, [], []

    def close_open():
        nonlocal open_rec, nxt_texts, nxt_tools
        if open_rec is not None:
            open_rec["next_assistant"] = {"text": (nxt_texts[0] if nxt_texts else "")[:args.ctx_next],
                                          "tools": sorted(set(nxt_tools))[:8]}
        open_rec, nxt_texts, nxt_tools = None, [], []

    with open(f, encoding="utf-8", errors="replace") as fh:
        for lineno, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            try:
                o = json.loads(line)
            except Exception:
                continue
            ts = o.get("timestamp")
            if ts:
                acc.all_first = ts if acc.all_first is None or ts < acc.all_first else acc.all_first
                acc.all_last = ts if acc.all_last is None or ts > acc.all_last else acc.all_last
            win = in_window(ts, since, until)
            msg = o.get("message") or {}
            role, content = msg.get("role"), msg.get("content")

            # ---------------- assistant ----------------
            if o.get("type") == "assistant" and role == "assistant":
                if win:
                    ps["assistant_turns"] += 1
                    file_hit = True
                side = bool(o.get("isSidechain"))
                for p in (content if isinstance(content, list) else []):
                    if not isinstance(p, dict):
                        continue
                    if p.get("type") == "text" and p.get("text", "").strip() and not side:
                        txt = norm_ws(p["text"])
                        asst_texts.append(txt)
                        if open_rec is not None:
                            nxt_texts.append(txt)
                    elif p.get("type") == "tool_use":
                        name, inp = p.get("name", ""), p.get("input") or {}
                        label = tool_label(name, inp)
                        if win:
                            acc.tools[name] += 1
                            if name == "Skill":
                                acc.skills[inp.get("skill", "?")] += 1
                            if name in ("Task", "Agent"):
                                acc.agents[inp.get("subagent_type", "?")] += 1
                        if not side:
                            asst_tools.append(label)
                            if open_rec is not None:
                                nxt_tools.append(label)
                            fp = inp.get("file_path") or inp.get("notebook_path")
                            if fp and name in ("Edit", "Write", "NotebookEdit"):
                                asst_files.append(os.path.basename(str(fp)))
                continue

            # ---------------- user ----------------
            if not (o.get("type") == "user" and role == "user"):
                continue
            raw, is_tool_result = content_text(content)
            if is_tool_result:
                continue
            kind = harness_kind(o, raw)
            if kind and kind != "slash_command":
                if win:
                    ps["harness"][kind] += 1
                    file_hit = True
                continue
            if kind == "slash_command":
                if win:
                    ps["harness"]["slash_command"] += 1
                    file_hit = True
                close_open()
                asst_texts, asst_tools, asst_files = [], [], []
                seg_flag = True                        # /clear, /boot ... start a new context
                continue

            text, pasted, stripped_chars = clean_turn(raw, args.max_text)
            if not text and not pasted:
                if win:
                    ps["harness"]["wrapper_only"] += 1
                continue

            # ----- a genuine human turn (any date: it still feeds context) -----
            close_open()
            if ts:
                acc.month_turns[ts[:7]] += 1
                acc.human_first = ts if acc.human_first is None or ts < acc.human_first else acc.human_first
            cur_dt = parse_ts(ts) if ts else None
            if last_dt and cur_dt and cur_dt - last_dt >= gap:
                seg_flag = True
            if cur_dt:
                last_dt = cur_dt
            words_only = PASTE_PLACEHOLDER.sub("", text).strip()
            last_text = asst_texts[-1] if asst_texts else ""
            follows_q = bool(re.search(r"\?[\W_]*$", last_text)) or \
                any(a.startswith("AskUserQuestion") for a in asst_tools)
            if words_only:
                tier, signals, excl = tier_of(text, follows_q, bool(asst_files))
            else:
                tier, signals, excl = None, [], "pasted_only"
            rid = "%s/%s/L%d" % (short_project(proj), sid[:8], lineno)

            # exchange bookkeeping: the assistant work that preceded this turn (exposure denominators)
            has_exchange = bool(asst_texts or asst_tools)
            actions = sorted(set(asst_tools))
            if has_exchange:
                recent_exch.append({a for a in actions if a.startswith(("Skill:", "Agent:"))})
            recent = sorted(set().union(*recent_exch)) if recent_exch else []

            prev_hist = hist                          # same list; the entry is appended after context is built
            entry = {"id": rid, "text": text[:200], "tier": tier or "unflagged",
                     "constraint": bool(words_only and CONSTRAINT.search(words_only)), "ts": ts,
                     "paste": (pasted[0]["preview"][:120] if pasted else None)}

            if win:
                file_hit = True
                acc.win_first = ts if acc.win_first is None or (ts and ts < acc.win_first) else acc.win_first
                acc.win_last = ts if acc.win_last is None or (ts and ts > acc.win_last) else acc.win_last
                if stripped_chars:
                    acc.stripped_turns += 1
                    acc.stripped_chars += stripped_chars
                ps["human_turns"] += 1
                acc.lens.append(len(text))
                if excl:
                    ps["excluded"][excl] += 1
                if has_exchange:
                    acc.exch_total += 1
                    acc.exch_action_n += len(actions)
                    acc.exch_actions.update(actions)
                    acc.exch_recent.update(recent)

                if not words_only:
                    ps["pasted_only"] += 1
                    acc.pasted_only.append({
                        "id": rid, "project": proj, "session": sid,
                        "blocks": len(pasted), "chars": sum(p["chars"] for p in pasted),
                        "preview": (pasted[0]["preview"][:100] if pasted else ""),
                        "source": {"file": os.path.basename(f), "line": lineno, "timestamp": ts}})
                    open_rec = None
                else:
                    rec = {
                        "id": rid, "project": proj, "session": sid,
                        "tier": tier or "audit_pool", "signals": signals[:4],
                        "hints": {"follows_question": follows_q, "len": len(text),
                                  "pasted_blocks": len(pasted), "excluded_reason": excl},
                        "source": {"file": os.path.basename(f), "line": lineno,
                                   "uuid": o.get("uuid"), "timestamp": ts},
                        "text": text,
                        "task_context": build_task_context(prev_hist, task_origin, anchor, args.ctx_anchor),
                        "prev_assistant": {
                            "has_exchange": has_exchange,
                            "text_tail": (asst_texts[-1][-args.ctx_prev:] if asst_texts else ""),
                            "actions": actions,
                            "recent_skills_agents": recent,
                            "tools_top": [k for k, _ in collections.Counter(asst_tools).most_common(10)],
                            "files_edited": sorted(set(asst_files))[:6]},
                    }
                    if pasted:
                        rec["pasted"] = pasted
                    if tier:
                        ps["candidates"][tier] += 1
                        acc.cands.append(rec)
                    else:
                        ps["unflagged"] += 1
                        acc.noncands.append(rec)
                    open_rec, nxt_texts, nxt_tools = rec, [], []

            if words_only:                            # pasted-only turns never become context
                hist.append(entry)
                # a substantive turn right after a boundary is the new task, even if a stray keyword made
                # it a weak candidate; contextual hits need to be long to qualify
                eligible = len(text) >= args.anchor_min and (
                    tier in (None, "weak") or (tier == "contextual" and len(text) >= 200))
                if seg_flag and eligible:
                    task_origin, seg_flag = entry, False
                if BOUNDARY.search(words_only):
                    seg_flag = True
                if not tier and len(text) >= args.anchor_min:
                    anchor = entry
            asst_texts, asst_tools, asst_files = [], [], []
    close_open()
    if file_hit:
        acc.files_in_window += 1


def select_audit(args, acc, seed):
    """Carried items from an earlier extract + a new hash-ranked draw from the current eligible pool."""
    pool_by_id = {r["id"]: r for r in acc.noncands}
    cand_ids = {r["id"] for r in acc.cands}
    frame_hash = hashlib.sha256("\n".join(sorted(pool_by_id)).encode()).hexdigest()[:12]
    carried, now_candidates, gone = [], [], []
    prior_detector = prior_frame = None
    if args.audit_carry:
        try:
            with open(args.audit_carry, encoding="utf-8") as fh:
                prior_doc = json.load(fh)
        except Exception as e:
            raise SystemExit("error: cannot read --audit-carry: %s" % e)
        prior_detector = (prior_doc.get("audit") or {}).get("detector_hash")      # absent in older extracts
        prior_frame = (prior_doc.get("audit") or {}).get("frame_hash")
        for i in (r["id"] for r in prior_doc.get("audit_sample", [])):
            if i in pool_by_id:
                carried.append(pool_by_id[i])
            elif i in cand_ids:
                now_candidates.append(i)
            else:
                gone.append(i)
    carried_ids = {r["id"] for r in carried}
    rest = sorted((r for r in acc.noncands if r["id"] not in carried_ids), key=lambda r: rank_key(seed, r["id"]))
    new_items = rest[:max(0, args.audit_sample)]
    for r in carried:
        r["carried"], r["cohort"] = True, "carried"
    for r in new_items:
        r["cohort"] = "new"
    items = sorted(carried + new_items, key=lambda r: r["id"])
    for r in items:
        r["tier"] = "audit"
    # Pooling is justified only when every cohort is a simple random sample of the SAME eligible
    # population: same detector and an identical set of eligible turns. Otherwise report cohorts apart.
    same_frame = bool(carried) and prior_detector == DETECTOR_HASH and prior_frame == frame_hash
    cohorts = [{"name": "new", "n": len(new_items), "same_population_as_current": True}]
    if args.audit_carry:
        cohorts.insert(0, {"name": "carried", "n": len(carried), "same_population_as_current": same_frame,
                           "drawn_with_detector": prior_detector, "drawn_from_frame": prior_frame})
    return {"items": items, "new_n": len(new_items), "carried_n": len(carried), "population": len(acc.noncands),
            "carried_now_candidates": now_candidates, "carried_unavailable": gone, "frame_hash": frame_hash,
            "cohorts": cohorts, "poolable": (not carried) or same_frame}


def coverage_checks(args, scope, since, until, without_files, acc, level, retention):
    """Warnings, prompt-history comparison and baseline comparison for the coverage block."""
    warnings = []
    if level != "usable":
        warnings.append("evidence level '%s': %d human turns in the window (usable >= 200). %s" % (
            level, acc.human_total, "Report observations only; no recommendations." if level == "insufficient"
            else "Findings are provisional; do not justify global changes."))
    if acc.files_in_window == 0:
        warnings.append("no transcript activity inside the requested window")
    if without_files and scope != "selected":
        warnings.append("%d project folder(s) contain no transcripts (history pruned or never recorded): %s"
                        % (len(without_files), ", ".join(short_project(x) for x in without_files[:12])
                           + (" ..." if len(without_files) > 12 else "")))
    if acc.pasted_only:
        warnings.append("%d human turn(s) consist only of pasted content: they are listed in 'pasted_only', "
                        "never classified and never audited (explicit recall limitation)" % len(acc.pasted_only))
    today, human_first = utc_today(), acc.human_first
    if since:
        if human_first and since < human_first[:10]:
            warnings.append("window starts %s but the earliest human turn in any transcript is %s: %d day(s) "
                            "of the window have no data" % (
                                since, human_first[:10],
                                (datetime.date.fromisoformat(human_first[:10])
                                 - datetime.date.fromisoformat(since)).days))
        span = (datetime.date.fromisoformat(until) if until else today) - datetime.date.fromisoformat(since)
        if span.days + 1 > retention["effective_days"]:
            warnings.append("window is %d days but cleanupPeriodDays is %d (%s): transcripts older than "
                            "that are deleted" % (span.days + 1, retention["effective_days"], retention["source"]))
        horizon = today - datetime.timedelta(days=retention["effective_days"])
        if since < horizon.isoformat():
            warnings.append("window starts %s, before the retention horizon %s: its oldest transcripts may be "
                            "deleted while you work, which changes the audit population" % (since, horizon.isoformat()))
    else:
        oldest_kept = today - datetime.timedelta(days=retention["effective_days"])
        if human_first and human_first[:10] >= oldest_kept.isoformat():
            warnings.append("all available transcripts fall inside the last %d days (cleanupPeriodDays = %d, "
                            "%s): older history is probably deleted" % (
                                retention["effective_days"], retention["effective_days"], retention["source"]))
    history = None
    if scope == "all":
        months = read_prompt_history(args.root)
        if months is not None:
            history = []
            for m in sorted(months):
                if (since and m < since[:7]) or (until and m > until[:7]):
                    continue
                typed, seen_turns = months[m], acc.month_turns.get(m, 0)
                row = {"month": m, "typed_prompts_in_history": typed, "human_turns_in_transcripts": seen_turns}
                if typed >= 20 and seen_turns < 0.2 * typed:
                    row["flag"] = "transcripts_missing"
                history.append(row)
            gaps = [r["month"] for r in history if r.get("flag")]
            if gaps:
                warnings.append("transcripts cover <20%% of the prompts recorded in history.jsonl for: %s "
                                "(older transcripts were deleted; those months cannot be analysed)" % ", ".join(gaps))
    baseline = None
    if args.baseline:
        try:
            with open(args.baseline, encoding="utf-8") as fh:
                b = json.load(fh)["coverage"]
            bw = b.get("window") or {}
            same = (bw.get("since"), bw.get("until")) == (since, until)
            baseline = {"files_in_window": [b.get("files_in_window", b.get("files")), acc.files_in_window],
                        "human_turns": [b["human_turns"], acc.human_total], "same_window": same}
            if not same:
                warnings.append("baseline used window %s..%s, this run %s..%s: coverage comparison is "
                                "informational only" % (bw.get("since"), bw.get("until"), since, until))
            else:
                if baseline["files_in_window"][0] and acc.files_in_window < 0.5 * baseline["files_in_window"][0]:
                    warnings.append("files dropped from %s to %d against a baseline with the same window: "
                                    "possible pruning" % (baseline["files_in_window"][0], acc.files_in_window))
                if b["human_turns"] and acc.human_total < 0.5 * b["human_turns"]:
                    warnings.append("human turns dropped from %d to %d against a baseline with the same window; "
                                    "not evidence of improvement unless coverage is comparable"
                                    % (b["human_turns"], acc.human_total))
        except Exception as e:
            warnings.append("could not read --baseline: %s" % e)
    return warnings, history, baseline


def extract(args):
    since, until = resolve_window(args)
    scope, projects, without_files = select_projects(args)
    if not projects:
        print(json.dumps({"error": "no matching projects", "root": args.root}))
        return 3
    gap = datetime.timedelta(minutes=args.task_gap_min)

    acc, per_project = Tally(), {}
    for d in projects:
        proj = os.path.basename(d)
        ps = {"files": 0, "human_turns": 0, "harness": collections.Counter(),
              "candidates": collections.Counter(), "excluded": collections.Counter(),
              "assistant_turns": 0, "unflagged": 0, "pasted_only": 0}
        for f in sorted(glob.glob(os.path.join(d, "*.jsonl"))):
            ps["files"] += 1
            acc.files_seen += 1
            scan_file(f, proj, ps, acc, args, since, until, gap)
        acc.human_total += ps["human_turns"]
        acc.harness.update(ps["harness"])
        acc.excluded.update(ps["excluded"])
        acc.tiers.update(ps["candidates"])
        ps["harness"], ps["candidates"], ps["excluded"] = (
            dict(ps["harness"]), dict(ps["candidates"]), dict(ps["excluded"]))
        per_project[proj] = ps

    seed = args.seed if args.seed is not None else "%s|%s|%s|%s" % (
        since, until, scope, ",".join(sorted(os.path.basename(p) for p in projects)))
    au = select_audit(args, acc, seed)
    retention = read_retention(args.root)
    level = evidence_level(acc.human_total)
    warnings, history, baseline = coverage_checks(args, scope, since, until, without_files, acc, level, retention)

    n_neg = sum(acc.tiers[t] for t in ("strong", "contextual", "weak"))
    emitted = acc.cands[:args.max_candidates]
    result = {
        "mode": "extract", "schema": 4,
        "note": ("Candidates and audit items are NOT corrections until Claude labels them (see SKILL.md). "
                 "negative_candidate_rate_pct is an unclassified upper bound."),
        "coverage": {
            "reporting_timezone": TZ_NOTE,
            "scope": scope,
            "scope_note": ("global findings = themes in 2+ projects with a shared root cause; evidence base is "
                           "scope=all" if scope != "all" else "all projects with transcripts"),
            "projects_analyzed": [os.path.basename(d) for d in projects],
            "projects_without_transcripts": without_files,
            "window": {"since": since, "until": until, "timezone": TZ_NOTE + ", dates inclusive"},
            "files": acc.files_seen, "files_in_window": acc.files_in_window,
            "data_range_all_records": [acc.all_first, acc.all_last],
            "first_human_turn_any_date": acc.human_first,
            "window_first_timestamp": acc.win_first, "window_last_timestamp": acc.win_last,
            "window_first_date": acc.win_first[:10] if acc.win_first else None,
            "window_last_date": acc.win_last[:10] if acc.win_last else None,
            "human_turns": acc.human_total,
            "classifiable_human_turns": acc.human_total - len(acc.pasted_only),
            "evidence_level": level,
            "retention": retention,
            "harness_excluded": dict(acc.harness),
            "harness_excluded_total": sum(acc.harness.values()),
            "turns_with_wrapper_blocks_stripped": acc.stripped_turns,
            "wrapper_chars_stripped": acc.stripped_chars,
            "excluded_non_candidates": dict(acc.excluded),
            "pasted_only_turns": len(acc.pasted_only),
            "median_human_turn_len": int(sorted(acc.lens)[len(acc.lens) // 2]) if acc.lens else 0,
            "prompt_history_vs_transcripts": history,
            "baseline_comparison": baseline,
            "warnings": warnings,
        },
        "candidate_stats": {
            "by_tier": dict(acc.tiers),
            "negative_candidates": n_neg,
            "negative_candidate_rate_pct": round(100 * n_neg / acc.human_total, 1) if acc.human_total else 0.0,
            "emitted": len(emitted), "truncated": len(acc.cands) - len(emitted),
        },
        "audit": {"population": au["population"], "new_requested": args.audit_sample,
                  "new_drawn": au["new_n"], "carried": au["carried_n"],
                  "carried_now_candidates": au["carried_now_candidates"], "carried_unavailable": au["carried_unavailable"],
                  "detector_hash": DETECTOR_HASH, "frame_hash": au["frame_hash"],
                  "window_closed": bool(until) and until < utc_today().isoformat(),
                  "cohorts": au["cohorts"], "poolable": au["poolable"],
                  "poolable_note": ("one cohort" if not au["carried_n"] else
                                    "cohorts share detector and eligible population" if au["poolable"] else
                                    "carried cohort was drawn under a different detector and/or eligible "
                                    "population; report cohorts separately, never pool them"),
                  "sampled_total": len(au["items"]), "seed": str(seed),
                  "method": "sha256(seed|id) ranking; the sample is stable when the pool shrinks and "
                            "extends when --audit-sample grows",
                  "min_sample_for_recall_estimate": AUDIT_MIN_FOR_RECALL},
        "exposure": {"unit": "exchange = the assistant work that preceded one human turn",
                     "exchanges": acc.exch_total,
                     "mean_actions_per_exchange": round(acc.exch_action_n / acc.exch_total, 2) if acc.exch_total else 0.0,
                     "by_action": dict(sorted(acc.exch_actions.items())),
                     "by_recent_skill_agent": dict(sorted(acc.exch_recent.items())),
                     "recent_window": "last 3 exchanges"},
        "per_project": per_project,
        "top_tools": acc.tools.most_common(20),
        "skill_invocations": acc.skills.most_common(30),
        "subagents": acc.agents.most_common(20),
        "candidates": emitted,
        "audit_sample": au["items"],
        "pasted_only": acc.pasted_only,
    }
    print(json.dumps(result, indent=2, ensure_ascii=False))
    print("[retrospect] scope=%s window=%s..%s (%s) | %d projects | %d files (%d in window) | %d human turns [%s] "
          "| candidates %s | pasted-only %d | audit %d (carried %d) of %d | %d warning(s) | NOT yet classified" % (
              scope, since or "-", until or "-", TZ_NOTE, len(projects), acc.files_seen, acc.files_in_window,
              acc.human_total, level, dict(acc.tiers), len(acc.pasted_only), len(au["items"]), au["carried_n"],
              au["population"], len(warnings)), file=sys.stderr)
    for w in warnings:
        print("  WARNING: " + w, file=sys.stderr)
    return 0


# --------------------------------------------------------------------------
# SUMMARIZE
# --------------------------------------------------------------------------
def rate_row(label, n, k):
    lo, hi = wilson(k, n)
    return {"action": label, "exchanges": n, "corrections": k,
            "per_100": round(100 * k / n, 1) if n else None,
            "ci95_per_100": [round(100 * lo, 1), round(100 * hi, 1)] if n else None,
            "meaningful": n >= EXPOSURE_MIN}


# --------------------------------------------------------------------------
# FIX LOG: a minimal persistent JSON file of fixes that were actually applied
# (default ~/.claude/retrospect/fixlog.json, override with --fixlog). No database.
# --------------------------------------------------------------------------
def fixlog_path(args):
    return args.fixlog or os.path.join(claude_dir(args.root), "retrospect", "fixlog.json")


SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")      # theme and root_cause identifiers


def projects_fp(salt, projects):
    """Salted fingerprint of a project set: lets periods be compared without persisting project names."""
    return hashlib.sha256(("%s|%s" % (salt, ",".join(sorted(projects or [])))).encode()).hexdigest()[:12]


# File names that carry no project or customer information and are worth keeping recognizable in the log.
STANDARD_CONFIG_NAMES = {n.lower(): n for n in (
    "CLAUDE.md", "CLAUDE.local.md", "SKILL.md", "AGENTS.md", "GEMINI.md", "README.md", "MEMORY.md",
    "settings.json", "settings.local.json", "keybindings.json", ".mcp.json", "hooks.json", "plugin.json",
    "marketplace.json")}


def persistent_target(t):
    """A fix target as it is stored. A standard configuration file keeps its name; any other file name could
    reveal a customer or project, so it becomes a generic indicator (its extension only). Directories are
    never stored, only a coarse level."""
    t = str(t).strip()
    has_path = bool(re.search(r"[\\/]", t))
    base = re.split(r"[\\/]+", t.rstrip("\\/"))[-1]
    looks_like_file = bool(re.fullmatch(r"\S+\.[A-Za-z0-9]{1,8}", base))
    if not has_path and not looks_like_file and base.lower() not in STANDARD_CONFIG_NAMES:
        return t                                        # plain text such as a setting name
    if base.lower() in STANDARD_CONFIG_NAMES:
        name = STANDARD_CONFIG_NAMES[base.lower()]
    else:
        ext = os.path.splitext(base)[1].lower()
        name = "project-specific %s file" % ext if ext else "project-specific path"
    if not has_path:
        return name
    user_level = t.startswith("~") or re.search(r"(?i)(^|[\\/])(users|home)[\\/][^\\/]+[\\/]\.claude([\\/]|$)", t)
    return "%s (%s)" % (name, "user-level" if user_level else "project-level")


def fixlog_load(path):
    if not os.path.exists(path):
        return {"schema": 1, "salt": None, "entries": []}
    with open(path, encoding="utf-8") as fh:
        log = json.load(fh)
    if not isinstance(log, dict) or not isinstance(log.get("entries"), list):
        raise SystemExit("error: %s is not a retrospect fix log" % path)
    return log


def fixlog_save(path, log):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(log, fh, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def valid_metric(metric):
    return metric in ("human_turns", "exchanges") or (metric.startswith("exchanges_with:") and len(metric) > 15)


def opportunities(s, metric):
    """Opportunity count for `metric`, read from a summarize result; None when unavailable."""
    if metric == "human_turns":
        return s["evidence"]["human_turns"]
    exp = s.get("exposure_adjusted") or {}
    if metric == "exchanges":
        return exp.get("exchanges")
    action = metric.split(":", 1)[1]
    return next((r["exchanges"] for r in exp.get("direct_preceding_exchange", []) if r["action"] == action), None)


def theme_row(s, theme):
    return next((t for t in s.get("themes", []) if t["theme"] == theme), None)


def rate_ci(k, n):
    lo, hi = wilson(k, n)
    return round(100 * k / n, 2), [round(100 * lo, 2), round(100 * hi, 2)]


def fix_add(args):
    path = fixlog_path(args)
    try:
        with open(args.fix_add, encoding="utf-8") as fh:
            spec = json.load(fh)
        with open(args.baseline_from, encoding="utf-8") as fh:
            s = json.load(fh)
    except Exception as e:
        raise SystemExit("error: %s" % e)
    if s.get("mode") != "summarize" or not s.get("valid"):
        raise SystemExit("error: --baseline-from must be a valid summarize output")
    problems = []
    for key in ("theme", "mechanism", "target", "implemented_evidence"):
        if not str(spec.get(key) or "").strip():
            problems.append("missing '%s'" % key)
    if spec.get("mechanism") not in FIX_MECHANISMS:
        problems.append("mechanism must be one of %s" % (FIX_MECHANISMS,))
    eo = spec.get("expected_outcome") or {}
    if not str(eo.get("description") or "").strip():
        problems.append("expected_outcome.description is required")
    today = utc_today().isoformat()
    applied = spec.get("date_applied") or today
    try:
        datetime.date.fromisoformat(applied)
        if applied > today:
            problems.append("date_applied %s is in the future: only fixes that are already implemented are logged" % applied)
    except ValueError:
        problems.append("date_applied must be YYYY-MM-DD")
    metric = spec.get("opportunity", "human_turns")
    if not valid_metric(metric):
        problems.append("opportunity must be human_turns, exchanges or exchanges_with:<action>")
    row = theme_row(s, str(spec.get("theme", "")))
    if not row:
        problems.append("theme %r has no labelled evidence in the baseline summary; a baseline is never invented"
                        % spec.get("theme"))
    ev = s["evidence"]
    if ev.get("window_last_date") and ev["window_last_date"] > applied:
        problems.append("baseline data runs to %s, after date_applied %s, so it is not pre-intervention"
                        % (ev["window_last_date"], applied))
    if not ev.get("detector_hash") or not ev.get("method_version"):
        problems.append("the baseline summary has no detector/method fingerprint (it predates this release); "
                        "re-run the extract and summarize so later periods can be shown to be comparable")
    opps = opportunities(s, metric) if valid_metric(metric) else None
    if valid_metric(metric) and not opps:
        problems.append("the baseline summary has no opportunities for %r" % metric)
    if not SLUG.match(str(spec.get("theme", ""))):
        problems.append("theme must be a short neutral identifier (letters, digits, _ . : -; max 64), "
                        "never a project, customer or person name")
    log = fixlog_load(path)
    if not log.get("salt"):
        log["salt"] = secrets.token_hex(8)          # stays inside the fix log; used only to fingerprint project sets
    target_ref = hashlib.sha256(("%s|%s" % (log["salt"], spec.get("target", ""))).encode()).hexdigest()[:12]
    if any(e["theme"] == spec.get("theme") and e.get("target_ref") == target_ref and e["status"] != "retired"
           for e in log["entries"]):
        problems.append("an active fix for this theme and target already exists")
    if problems:
        print(json.dumps({"mode": "fix-add", "ok": False, "errors": problems}, indent=2, ensure_ascii=False))
        return 4
    rate, ci = rate_ci(row["episodes"], opps)
    reasons = []
    if ev["level"] != "usable":
        reasons.append("baseline evidence level is %s" % ev["level"])
    if opps < FIX_MIN_OPPORTUNITIES:
        reasons.append("only %d baseline opportunities (< %d)" % (opps, FIX_MIN_OPPORTUNITIES))
    if row["episodes"] < 3:
        reasons.append("only %d baseline episode(s) (< 3)" % row["episodes"])
    n_same = sum(1 for e in log["entries"] if e["date_applied"] == applied)
    # Persistent records keep only redacted excerpts and source references, never exact quotes; the exact
    # quotes stay in the transient summary. Free text typed by the user is redacted the same way.
    n_red = 0

    def clean(s_, limit=None):
        nonlocal n_red
        t, k = redact(str(s_))
        n_red += k
        return t[:limit] if limit else t

    # A source reference is the session id and line only: no project name, no directory, no file name.
    examples = [{"ref": "%s:L%s" % (os.path.splitext((x.get("source") or {}).get("file") or "?")[0],
                                    (x.get("source") or {}).get("line")),
                 "timestamp": (x.get("source") or {}).get("timestamp"),
                 "excerpt": clean(x["quote"], 160)} for x in row["examples"]]
    with open(args.baseline_from, "rb") as fh:
        baseline_sha = hashlib.sha256(fh.read()).hexdigest()[:12]
    entry = {
        "fix_id": "fix-%s-%02d" % (applied.replace("-", ""), n_same + 1),
        "date_applied": applied, "theme": spec["theme"], "mechanism": spec["mechanism"],
        "target": clean(persistent_target(spec["target"])), "target_ref": target_ref,
        "implemented_evidence": clean(spec["implemented_evidence"], 300),
        "evidence": {"episodes": row["episodes"], "messages": row["messages"], "sessions": row["sessions"],
                     "n_projects": len(row["projects"]), "root_causes": sorted(row["root_causes"]),
                     "examples": examples},
        "baseline": {"derived_from_sha256_12": baseline_sha, "window": ev["window"],
                     "window_first_date": ev.get("window_first_date"), "window_last_date": ev.get("window_last_date"),
                     "evidence_level": ev["level"], "human_turns": ev["human_turns"],
                     "opportunity_metric": metric, "opportunities": opps, "theme_episodes": row["episodes"],
                     "rate_per_100": rate, "ci95_per_100": ci,
                     "method": {"detector_hash": ev["detector_hash"], "method_version": ev["method_version"],
                                "scope": ev.get("scope"), "n_projects": len(ev.get("projects") or []),
                                "projects_fp": projects_fp(log["salt"], ev.get("projects"))},
                     "quality": "PROVISIONAL" if reasons else "adequate", "quality_reasons": reasons},
        "expected_outcome": {"direction": "decrease", "description": clean(eo["description"], 300)},
        "status": "implemented", "last_evaluation": None}
    entry["redaction"] = {"version": REDACT_VERSION, "replacements": n_red,
                          "note": "quotes are stored as redacted excerpts only; exact quotes stay in the summary"}
    log["entries"].append(entry)
    fixlog_save(path, log)
    print(json.dumps({"mode": "fix-add", "ok": True, "fixlog": path, "entry": entry}, indent=2, ensure_ascii=False))
    return 0


def not_comparable(base, cur_ev, salt=None):
    """Reasons the current period cannot be compared with the baseline period (empty list = comparable)."""
    why = []
    if not base.get("detector_hash") or not cur_ev.get("detector_hash"):
        why.append("a detector fingerprint is missing, so comparability cannot be shown")
    elif base["detector_hash"] != cur_ev["detector_hash"]:
        why.append("turn definition or detector changed since the baseline (%s -> %s)"
                   % (base["detector_hash"], cur_ev["detector_hash"]))
    if base.get("method_version") != cur_ev.get("method_version"):
        why.append("label method changed (%s -> %s)" % (base.get("method_version"), cur_ev.get("method_version")))
    if base.get("scope") != cur_ev.get("scope"):
        why.append("scope differs (%s vs %s)" % (base.get("scope"), cur_ev.get("scope")))
    elif cur_ev.get("scope") != "all" and base.get("projects_fp") != projects_fp(salt, cur_ev.get("projects")):
        why.append("the analysed projects differ")
    return why


def fix_evaluate(log, cur, confirmed_absent=()):
    """Screen each active fix against the current summary. Only post-implementation data counts.
    A theme that is absent from this run's labels is not proof the problem is gone (it may have been
    named differently), so 'working' on zero episodes needs an explicit --confirm-absent FIX_ID."""
    ev, rows = cur["evidence"], []
    for e in log["entries"]:
        if e["status"] == "retired":
            continue
        b = e["baseline"]
        r = {"fix_id": e["fix_id"], "theme": e["theme"], "status_before": e["status"], "evaluable": False,
             "assessment": None, "reason": None, "current": None,
             "baseline": {"rate_per_100": b["rate_per_100"], "opportunities": b["opportunities"],
                          "episodes": b["theme_episodes"], "quality": b["quality"]}}
        rows.append(r)
        first = ev.get("window_first_date")
        opps = opportunities(cur, b["opportunity_metric"]) if first else None
        if not first or first <= e["date_applied"]:
            r["reason"] = ("the evaluated window contains data on or before date_applied %s; only "
                           "post-implementation data may be used" % e["date_applied"])
            continue
        if not opps:
            r["reason"] = "no opportunities for %s in the current window" % b["opportunity_metric"]
            continue
        incompatible = not_comparable(b.get("method") or {}, ev, log.get("salt"))
        if incompatible:
            r["assessment"], r["reason"] = "not_comparable", "; ".join(incompatible)
            continue
        row = theme_row(cur, e["theme"])
        k = row["episodes"] if row else 0
        rate, ci = rate_ci(k, opps)
        diff = diff_ci(k, opps, b["theme_episodes"], b["opportunities"])
        r["current"] = {"rate_per_100": rate, "ci95_per_100": ci, "opportunities": opps, "episodes": k,
                        "difference_per_100": {"point": diff[0], "ci95": diff[1:]},
                        "window": ev["window"], "window_first_date": first,
                        "evidence_level": ev["level"], "theme_absent_from_labels": row is None}
        r["evaluable"] = True
        weak = []
        if ev["level"] == "insufficient":
            weak.append("current evidence level is insufficient")
        if opps < FIX_MIN_OPPORTUNITIES:
            weak.append("only %d current opportunities (< %d)" % (opps, FIX_MIN_OPPORTUNITIES))
        if b["quality"] != "adequate":
            weak.append("baseline is PROVISIONAL: " + "; ".join(b["quality_reasons"]))
        if weak:
            r["assessment"], r["reason"] = "not_proven", "; ".join(weak)
        elif diff[2] < 0 and row is None and e["fix_id"] not in confirmed_absent:
            r["assessment"], r["reason"] = "not_proven", (
                "the theme is absent from this run's labels: zero episodes may mean it is fixed or that it was "
                "named differently; check the labels, then re-run with --confirm-absent %s" % e["fix_id"])
        elif diff[2] < 0:
            r["assessment"], r["reason"] = "working", (
                "95%% interval for (current - baseline) is %.2f to %.2f per 100, entirely below zero" % (diff[1], diff[2]))
        elif diff[1] > 0:
            r["assessment"], r["reason"] = "regressed", (
                "95%% interval for (current - baseline) is %.2f to %.2f per 100, entirely above zero" % (diff[1], diff[2]))
        else:
            r["assessment"], r["reason"] = "not_proven", (
                "95%% interval for (current - baseline) is %.2f to %.2f per 100 and includes zero" % (diff[1], diff[2]))
    return rows


def fix_apply(log, rows, cur):
    today = utc_today().isoformat()
    for r in rows:
        e = next(x for x in log["entries"] if x["fix_id"] == r["fix_id"])
        e["last_evaluation"] = {"date": today, "window": cur["evidence"]["window"],
                                "window_first_date": cur["evidence"].get("window_first_date"),
                                "evaluable": r["evaluable"], "assessment": r["assessment"],
                                "reason": r["reason"], "current": r["current"]}
        if r["evaluable"] and r["assessment"]:
            e["status"] = r["assessment"]


def fix_list(args):
    print(json.dumps(fixlog_load(fixlog_path(args)), indent=2, ensure_ascii=False))
    return 0


def fix_retire(args):
    path = fixlog_path(args)
    log = fixlog_load(path)
    e = next((x for x in log["entries"] if x["fix_id"] == args.fix_retire), None)
    if not e or not (args.reason or "").strip():
        print(json.dumps({"mode": "fix-retire", "ok": False,
                          "errors": ["unknown fix_id" if not e else "--reason is required"]}))
        return 4
    e["status"] = "retired"
    e["retired"] = {"date": utc_today().isoformat(), "reason": args.reason}
    fixlog_save(path, log)
    print(json.dumps({"mode": "fix-retire", "ok": True, "entry": e}, indent=2, ensure_ascii=False))
    return 0


def validate_labels(labels, cands, audit):
    """Return (by_id, errors). Every candidate and audit item must be labelled exactly once."""
    pool = {**cands, **audit}
    errors, by_id = [], {}
    for lab in labels:
        cid = lab.get("id")
        if cid not in pool:
            errors.append("unknown id: %s" % cid)
            continue
        if cid in by_id:
            errors.append("duplicate label for %s" % cid)
        cls = lab.get("class")
        if cls not in CLASSES:
            errors.append("%s: class %r not in %s" % (cid, cls, CLASSES))
            continue
        q = lab.get("quote")
        for key in ("theme", "root_cause"):                  # these reach the persistent fix log
            if lab.get(key) is not None and not SLUG.match(str(lab[key])):
                errors.append("%s: %s must be a short neutral identifier (letters, digits, _ . : -; max 64), "
                              "never a project, customer or person name" % (cid, key))
        if cls in NEEDS_EPISODE:
            if cid not in audit and (not lab.get("episode") or not lab.get("theme")):
                errors.append("%s: %s requires 'episode' and 'theme'" % (cid, cls))
            if not q:
                errors.append("%s: %s requires a verbatim 'quote'" % (cid, cls))
        if cls == "approval":
            at = lab.get("approval_type")
            if at not in APPROVAL_TYPES:
                errors.append("%s: approval requires approval_type in %s" % (cid, APPROVAL_TYPES))
            elif pool[cid].get("tier") == "authorization" and at in NOT_FOR_AUTHORIZATION:
                errors.append("%s: an imperative authorization cannot be %s; use go_ahead" % (cid, at))
            if not q:
                errors.append("%s: approval requires a verbatim 'quote'" % cid)
        if q and norm_ws(q) not in norm_ws(pool[cid]["text"]):
            errors.append("%s: quote is not verbatim in the source turn" % cid)
        by_id[cid] = lab
    missing = [c for c in pool if c not in by_id]
    if missing:
        errors.append("%d unlabeled candidate/audit item(s): %s" % (len(missing), ", ".join(missing[:10])))
    ep_sessions = collections.defaultdict(set)
    for cid, lab in by_id.items():
        if cid in cands and lab.get("class") in NEEDS_EPISODE and lab.get("episode"):
            ep_sessions[lab["episode"]].add((cands[cid]["project"], cands[cid]["session"]))
    for ep, ss in ep_sessions.items():
        if len(ss) > 1:
            errors.append("episode %r spans %d sessions; episodes are per-session, use a shared 'theme' "
                          "for cross-session recurrence" % (ep, len(ss)))
    return by_id, errors


def build_episodes_themes(cand_labels, cands, level, scope, truncated):
    """Message labels -> episodes (with a primary class) and themes (recurrence, root causes, global eligibility).
    A theme is global-eligible ONLY if every condition holds: recurring (3+ episodes in 2+ sessions), seen in
    2+ projects, a root cause shared by 2+ projects, scope == "all", a "usable" evidence level (200+ human
    turns) and no candidate truncation. Eligibility is still never authorization."""
    episodes, themes = {}, collections.defaultdict(lambda: {
        "episodes": set(), "messages": 0, "sessions": set(), "projects": set(),
        "classes": collections.Counter(), "examples": [], "root_causes": collections.defaultdict(set)})
    for cid, lab in cand_labels.items():
        if lab["class"] not in NEEDS_EPISODE:
            continue
        c = cands[cid]
        ek = (c["project"], c["session"], lab["episode"])
        e = episodes.setdefault(ek, {"episode": lab["episode"], "project": c["project"], "session": c["session"],
                                     "themes": collections.Counter(), "message_classes": collections.Counter(),
                                     "message_ids": []})
        e["message_classes"][lab["class"]] += 1
        e["themes"][lab["theme"]] += 1
        e["message_ids"].append(cid)
        t = themes[lab["theme"]]
        t["episodes"].add(ek)
        t["messages"] += 1
        t["sessions"].add((c["project"], c["session"]))
        t["projects"].add(c["project"])
        t["classes"][lab["class"]] += 1
        if lab.get("root_cause"):
            t["root_causes"][lab["root_cause"]].add(c["project"])
        t["examples"].append({"id": cid, "class": lab["class"], "quote": lab["quote"], "source": c["source"]})
    ep_rows = []
    for e in episodes.values():
        primary = next(c for c in CLASS_PRECEDENCE if e["message_classes"].get(c))
        ep_rows.append({"episode": e["episode"], "project": e["project"], "session": e["session"],
                        "primary_class": primary, "message_classes": dict(e["message_classes"]),
                        "friction_messages_inside": e["message_classes"].get("friction", 0) if primary == "correction" else 0,
                        "themes": dict(e["themes"]), "message_ids": e["message_ids"]})
    ep_rows.sort(key=lambda r: (r["project"], r["session"], r["episode"]))

    theme_rows = []
    for name, t in themes.items():
        n_ep, n_ses, n_prj = len(t["episodes"]), len(t["sessions"]), len(t["projects"])
        recurring = n_ep >= 3 and n_ses >= 2
        shared = sorted(rc for rc, prj in t["root_causes"].items() if len(prj) >= 2)
        blockers = []
        if not recurring:
            blockers.append("not recurring (needs 3+ episodes across 2+ sessions)")
        if n_prj < 2:
            blockers.append("seen in only %d project (needs 2+)" % n_prj)
        if not shared:
            blockers.append("no root_cause label shared by 2+ projects")
        if scope != "all":
            blockers.append("scope is %r: global findings need the full scope=all evidence base" % scope)
        if level != "usable":
            blockers.append("evidence level is %r: global findings need 'usable' (200+ human turns)" % level)
        if truncated:
            blockers.append("candidate extraction was truncated (%d candidate(s) not emitted): the evidence is "
                            "incomplete" % truncated)
        theme_rows.append({
            "theme": name, "episodes": n_ep, "messages": t["messages"], "sessions": n_ses,
            "projects": sorted(t["projects"]), "classes": dict(t["classes"]), "recurring": recurring,
            "root_causes": {rc: sorted(prj) for rc, prj in t["root_causes"].items()},
            "shared_root_causes": shared,
            "global_eligible": not blockers, "global_blockers": blockers,
            "global_action": "eligibility is NOT authorization: a global CLAUDE.md/settings change is only "
                             "proposed as a diff and needs explicit user approval",
            "examples": t["examples"][:3]})
    theme_rows.sort(key=lambda r: (-r["episodes"], -r["messages"]))
    return ep_rows, theme_rows


def build_audit_recall(ex, audit, audit_labels, corr_msgs):
    """Audit cohorts are reported separately unless they share one eligible population."""
    ia = ex["audit"]
    population = ia["population"]
    n_aud = len(audit_labels)
    aud_corr = [(i, l) for i, l in audit_labels.items() if l["class"] == "correction"]
    aud_fric = [(i, l) for i, l in audit_labels.items() if l["class"] == "friction"]
    by_cohort = collections.defaultdict(list)
    for i, l in audit_labels.items():
        by_cohort["carried" if audit[i].get("carried") else "new"].append(l)

    def cohort_row(name, labs):
        k = sum(1 for l in labs if l["class"] == "correction")
        lo_c, hi_c = wilson(k, len(labs))
        meta = next((c for c in ia.get("cohorts", []) if c["name"] == name), {})
        return {"name": name, "n": len(labs), "corrections_found": k,
                "friction_found": sum(1 for l in labs if l["class"] == "friction"),
                "sample_miss_rate_pct_95ci": [round(100 * lo_c, 1), round(100 * hi_c, 1)],
                "same_population_as_current": meta.get("same_population_as_current", name == "new"),
                "drawn_with_detector": meta.get("drawn_with_detector")}

    cohort_rows = [cohort_row(n, by_cohort[n]) for n in ("carried", "new") if by_cohort.get(n)]
    poolable = ia.get("poolable", len(cohort_rows) <= 1)
    if poolable:                                  # one random sample of one population
        n_eff, k_eff, pop_eff = n_aud, len(aud_corr), population
    else:                                         # only the new draw is a random sample of the current pool
        n_eff = len(by_cohort.get("new", []))
        k_eff = sum(1 for l in by_cohort.get("new", []) if l["class"] == "correction")
        pop_eff = population - len(by_cohort.get("carried", []))
    lo, hi = wilson(k_eff, n_eff)
    combined = ({"n": n_aud, "corrections_found": len(aud_corr),
                 "sample_miss_rate_pct_95ci": [round(100 * lo, 1), round(100 * hi, 1)]} if poolable and n_aud else None)
    audit_out = {
        "sampled": n_aud, "carried": ia.get("carried", 0), "new_drawn": ia.get("new_drawn", n_aud),
        "population_of_audit_eligible_turns": population, "seed": ia["seed"],
        "carried_now_candidates": ia.get("carried_now_candidates", []),
        "cohorts": cohort_rows, "poolable": poolable, "combined": combined,
        "combined_not_reported_because": None if poolable else ia.get(
            "poolable_note", "cohorts differ in detector and/or eligible population"),
        "corrections_found": len(aud_corr), "friction_found": len(aud_fric),
        "found": [{"id": i, "class": l["class"], "quote": l.get("quote")} for i, l in aud_corr + aud_fric],
        "approvals_missed_by_positive_tiers": [
            {"id": i, "type": l["approval_type"], "quote": l["quote"]} for i, l in audit_labels.items()
            if l["class"] == "approval"]}
    limitations = [
        {"limitation": "pasted_only_turns_not_audited_or_classified", "count": ex["coverage"].get("pasted_only_turns", 0)},
        {"limitation": "candidates_truncated", "count": ex["candidate_stats"]["truncated"]},
        {"limitation": "weak_keyword_hits_in_long_turns_not_candidates",
         "count": ex["coverage"]["excluded_non_candidates"].get("weak_in_long_turn", 0)}]
    recall = {"status": "not_established", "audit_sampled": n_aud, "n_usable_for_recall": n_eff,
              "reason": "usable audit sample %d < %d required; no recall percentage is quoted" % (n_eff, AUDIT_MIN_FOR_RECALL),
              "pooling": "all cohorts pooled (same detector and eligible population)" if poolable else
                         "NOT pooled: only the new cohort counts; " + str(audit_out["combined_not_reported_because"]),
              "sample_miss_rate_by_cohort": [{"name": c["name"], "n": c["n"], "corrections_found": c["corrections_found"],
                                              "pct_95ci": c["sample_miss_rate_pct_95ci"]} for c in cohort_rows],
              "sample_miss_rate_note": "a statistic about each audited sample only; it is NOT extrapolated to a "
                                       "population correction count",
              "known_limitations": limitations}
    if n_eff >= AUDIT_MIN_FOR_RECALL and corr_msgs:
        m_lo, m_hi = lo * pop_eff, hi * pop_eff
        recall.update({"status": "estimated",
                       "reason": "audit sample of %d of %d eligible turns" % (n_eff, pop_eff),
                       "estimated_missed_correction_messages_95ci": [round(m_lo, 1), round(m_hi, 1)],
                       "recall_range_pct": [round(100 * corr_msgs / (corr_msgs + m_hi), 1),
                                            round(100 * corr_msgs / (corr_msgs + m_lo), 1)],
                       "caveat": "assumes a random sample and correct labels; excludes the limitations below"})
    return audit_out, recall, aud_corr, aud_fric


def build_exposure(ex, cands, cand_labels, audit, aud_corr):
    """Descriptive, non-causal corrections per 100 exchanges that contained each action."""
    exp = ex.get("exposure", {})
    n_exch = exp.get("exchanges", 0)
    k_direct, k_recent, k_attr = collections.Counter(), collections.Counter(), 0
    for cid, lab in cand_labels.items():
        if lab["class"] != "correction":
            continue
        pa = cands[cid]["prev_assistant"]
        if not pa.get("has_exchange"):
            continue
        k_attr += 1
        k_direct.update(pa.get("actions", []))
        k_recent.update(pa.get("recent_skills_agents", []))

    omitted = {}

    def rows(by_action, k_by, key):
        out = [rate_row(a, n, k_by.get(a, 0)) for a, n in by_action.items()]
        keep = [r for r in out if r["corrections"] or r["meaningful"]]
        omitted[key] = len(out) - len(keep)
        keep.sort(key=lambda r: (-r["exchanges"], r["action"]))      # exposure order, deliberately NOT rate order
        return keep

    return {
        "unit": exp.get("unit"), "exchanges": n_exch, "corrections_attributed": k_attr,
        "current_reference_rate": {
            "per_100_exchanges": round(100 * k_attr / n_exch, 1) if n_exch else None,
            "corrections": k_attr, "exchanges": n_exch,
            "note": "descriptive reference for this window only; it is NOT a pre-intervention baseline"},
        "ranking": "none: rows are in exposure order; do not rank or compare tools or skills on this data",
        "comparison_status": (
            "descriptive only: %d attributed correction(s), fewer than %d" % (k_attr, ATTRIBUTION_MIN_CORRECTIONS)
            if k_attr < ATTRIBUTION_MIN_CORRECTIONS else "enough corrections to start comparing; still non-causal"),
        "overlap": {"mean_actions_per_exchange": exp.get("mean_actions_per_exchange"),
                    "note": "one exchange counts in the denominator of EVERY action it contained, so rows overlap: "
                            "they are not independent and must not be summed"},
        "audit_discovered_in_attribution": {
            "included": False,
            "reason": "the numerator is candidate-detected corrections only; audit finds come from a different, "
                      "sampled route and the matching denominators do not exist for them",
            "audit_found_preceding_actions": [
                {"id": i, "actions": (audit[i].get("prev_assistant") or {}).get("actions", [])}
                for i, _ in aud_corr]},
        "direct_preceding_exchange": rows(exp.get("by_action", {}), k_direct, "direct"),
        "skills_agents_in_last_3_exchanges": rows(exp.get("by_recent_skill_agent", {}), k_recent, "recent"),
        "rows_omitted_no_corrections_and_under_min_exposure": omitted,
        "meaningful_means": "at least %d exchanges contained the action" % EXPOSURE_MIN,
        "caveats": ["association, not causation: an action present before a correction did not necessarily cause it",
                    "rows with fewer than %d exchanges are not meaningful whatever their rate" % EXPOSURE_MIN]}


def summarize(args):
    with open(args.src, encoding="utf-8") as fh:
        ex = json.load(fh)
    with open(args.summarize, encoding="utf-8") as fh:
        labels = json.load(fh)
    cands = {c["id"]: c for c in ex["candidates"]}
    audit = {c["id"]: c for c in ex.get("audit_sample", [])}
    by_id, errors = validate_labels(labels, cands, audit)
    if errors:
        print(json.dumps({"mode": "summarize", "valid": False, "errors": errors}, indent=2, ensure_ascii=False))
        print("[retrospect] label validation FAILED (%d problem(s))" % len(errors), file=sys.stderr)
        return 4

    cand_labels = {i: l for i, l in by_id.items() if i in cands}
    audit_labels = {i: l for i, l in by_id.items() if i in audit}
    cls_counts = collections.Counter(l["class"] for l in cand_labels.values())
    human = ex["coverage"]["human_turns"]
    pasted_only = ex["coverage"].get("pasted_only_turns", 0)
    classifiable = ex["coverage"].get("classifiable_human_turns", human - pasted_only)
    level = ex["coverage"]["evidence_level"]
    status = "PROVISIONAL" if level != "usable" else "usable"
    corr_msgs = cls_counts.get("correction", 0)

    ep_rows, theme_rows = build_episodes_themes(cand_labels, cands, level, ex["coverage"].get("scope"),
                                                ex["candidate_stats"].get("truncated", 0))
    corr_eps = [e for e in ep_rows if e["primary_class"] == "correction"]
    fric_only = [e for e in ep_rows if e["primary_class"] == "friction"]
    fric_inside = sum(e["friction_messages_inside"] for e in corr_eps)
    appr = [l for l in cand_labels.values() if l["class"] == "approval"]
    appr_types = collections.Counter(l["approval_type"] for l in appr)
    audit_out, recall, aud_corr, _ = build_audit_recall(ex, audit, audit_labels, corr_msgs)

    out = {
        "mode": "summarize", "valid": True, "reporting_timezone": TZ_NOTE,
        "evidence": {"level": level, "status": status, "human_turns": human,
                     "classifiable_human_turns": classifiable,
                     "files_in_window": ex["coverage"].get("files_in_window"),
                     "window": ex["coverage"]["window"],
                     "window_first_date": ex["coverage"].get("window_first_date"),
                     "window_last_date": ex["coverage"].get("window_last_date"),
                     "scope": ex["coverage"].get("scope"), "projects": ex["coverage"].get("projects_analyzed"),
                     "detector_hash": ex["audit"].get("detector_hash"), "method_version": METHOD_VERSION,
                     "warnings": ex["coverage"]["warnings"]},
        "corrections": {
            "candidate_detected": {"messages": corr_msgs, "episodes": len(corr_eps),
                                   "messages_per_100_turns": round(100 * corr_msgs / human, 1) if human else 0.0,
                                   "episodes_per_100_turns": round(100 * len(corr_eps) / human, 1) if human else 0.0,
                                   "messages_per_100_classifiable_turns":
                                       round(100 * corr_msgs / classifiable, 1) if classifiable else 0.0,
                                   "episodes_per_100_classifiable_turns":
                                       round(100 * len(corr_eps) / classifiable, 1) if classifiable else 0.0,
                                   "denominators": {
                                       "human_turns": human, "pasted_only_turns": pasted_only,
                                       "classifiable_human_turns": classifiable,
                                       "note": "*_per_100_turns divides by ALL human turns (the headline metric, "
                                               "comparable across runs); *_per_100_classifiable_turns divides by "
                                               "human turns minus pasted-only turns, which can never be classified. "
                                               "Never mix the two denominators."},
                                   "status": status},
            "audit_discovered": {"messages": len(aud_corr), "ids": [i for i, _ in aud_corr],
                                 "note": "found in randomly audited non-candidate turns; kept separate from "
                                         "candidate-detected counts and not extrapolated"},
            "total_individually_identified": {"messages": corr_msgs + len(aud_corr),
                                              "note": "a lower bound on all corrections, not an estimate of them"},
        },
        "unclassified_upper_bound": {
            "negative_candidates_before_classification": ex["candidate_stats"]["negative_candidates"],
            "negative_candidate_rate_pct": ex["candidate_stats"]["negative_candidate_rate_pct"],
            "note": "heuristic hits before classification; NOT a correction rate"},
        "friction": {
            "messages": cls_counts.get("friction", 0), "friction_only_episodes": len(fric_only),
            "friction_messages_inside_correction_episodes": fric_inside,
            "note": "episodes carry a primary_class (correction > friction); message-level labels stay in "
                    "message_classes so friction is never lost inside a correction episode"},
        "messages_by_class": dict(cls_counts),
        "approvals": {"total": len(appr), "by_type": dict(appr_types),
                      "accepted_deliverables": appr_types.get("deliverable_accepted", 0),
                      "note": "only deliverable_accepted is an accepted result; go_ahead (incl. imperative "
                              "authorizations) and answer_affirmative are not"},
        "audit": audit_out, "recall": recall,
        "exposure_adjusted": build_exposure(ex, cands, cand_labels, audit, aud_corr),
        "classifier_stops_excluded": ex["coverage"]["harness_excluded"].get("classifier_stop", 0),
        "recurring_themes": sum(1 for r in theme_rows if r["recurring"]),
        "global_eligible_themes": sum(1 for r in theme_rows if r["global_eligible"]),
        "episodes": ep_rows, "themes": theme_rows,
    }
    log_path = fixlog_path(args)
    if args.fixlog or os.path.exists(log_path):
        log = fixlog_load(log_path)
        if log["entries"]:
            out["fix_evaluations"] = fix_evaluate(log, out, args.confirm_absent or ())
            out["fix_evaluation_note"] = ("a screening rule on post-implementation data, not a causal test: other "
                                          "changes can explain a difference; 'ineffective' is only ever set by a person")
            if args.fix_update:
                fix_apply(log, out["fix_evaluations"], out)
                fixlog_save(log_path, log)
                out["fix_log_updated"] = log_path
    print(json.dumps(out, indent=2, ensure_ascii=False))
    print("[retrospect] [%s] %d turns | corrections: candidate-detected %d (episodes %d) + audit-discovered %d = %d "
          "identified | audit %d | recall %s | %d theme(s), %d recurring, %d global-eligible" % (
              level, human, corr_msgs, len(corr_eps), len(aud_corr), corr_msgs + len(aud_corr), len(audit_labels),
              recall["status"], len(theme_rows), out["recurring_themes"], out["global_eligible_themes"]),
          file=sys.stderr)
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=os.path.expanduser(r"~/.claude/projects"),
                    help="projects root (default ~/.claude/projects)")
    ap.add_argument("--scope", choices=("all", "top"), default="all",
                    help="all = every project with transcripts (default); top = busiest --top N")
    ap.add_argument("--projects", nargs="*", default=None, help="explicit project dir names (scope=selected)")
    ap.add_argument("--top", type=int, default=7, help="N for --scope top")
    ap.add_argument("--since", help="window start, YYYY-MM-DD (UTC, inclusive)")
    ap.add_argument("--until", help="window end, YYYY-MM-DD (UTC, inclusive)")
    ap.add_argument("--period", choices=("previous-month", "last-30-days", "last-90-days"),
                    help="convenience window (UTC) instead of --since/--until")
    ap.add_argument("--baseline", metavar="EXTRACT_JSON", help="an earlier extract; coverage is compared (same window only)")
    ap.add_argument("--audit-sample", type=int, default=20, help="NEW random non-candidate turns to audit (default 20)")
    ap.add_argument("--audit-carry", metavar="EXTRACT_JSON",
                    help="keep the audit items of an earlier extract (those now detected as candidates are reported)")
    ap.add_argument("--seed", default=None, help="audit seed (default: hash of window, scope and projects)")
    ap.add_argument("--task-gap-min", type=int, default=90,
                    help="minutes between human turns that start a new task segment (default 90)")
    ap.add_argument("--max-text", type=int, default=600, help="max chars of a human turn kept")
    ap.add_argument("--max-candidates", type=int, default=400, help="max candidates to emit")
    ap.add_argument("--ctx-prev", type=int, default=500, help="chars of preceding assistant text kept (tail)")
    ap.add_argument("--ctx-next", type=int, default=300, help="chars of following assistant text kept")
    ap.add_argument("--ctx-anchor", type=int, default=400, help="chars of original/task-origin/anchor turns kept")
    ap.add_argument("--anchor-min", type=int, default=60, help="min length for a turn to be an instruction/anchor")
    ap.add_argument("--summarize", metavar="LABELS_JSON", help="SUMMARIZE mode: validate labels and compute counts")
    ap.add_argument("--from", dest="src", metavar="EXTRACT_JSON", help="the extract the labels refer to")
    ap.add_argument("--fixlog", metavar="PATH",
                    help="fix log file (default ~/.claude/retrospect/fixlog.json); evaluated during --summarize")
    ap.add_argument("--fix-add", metavar="ENTRY_JSON", help="log a fix that is ALREADY implemented (needs --baseline-from)")
    ap.add_argument("--baseline-from", metavar="SUMMARY_JSON", help="summarize output of the pre-fix window")
    ap.add_argument("--fix-list", action="store_true", help="print the fix log")
    ap.add_argument("--fix-retire", metavar="FIX_ID", help="retire a fix (needs --reason)")
    ap.add_argument("--reason", help="reason for --fix-retire")
    ap.add_argument("--confirm-absent", nargs="*", metavar="FIX_ID",
                    help="with --summarize: the theme of these fixes is verified absent from this run's labels (not renamed)")
    ap.add_argument("--fix-update", action="store_true",
                    help="with --summarize: write last_evaluation and the suggested status into the fix log")
    args = ap.parse_args()
    if args.fix_list:
        return fix_list(args)
    if args.fix_add:
        if not args.baseline_from:
            ap.error("--fix-add requires --baseline-from SUMMARY_JSON")
        return fix_add(args)
    if args.fix_retire:
        return fix_retire(args)
    if args.summarize:
        if not args.src:
            ap.error("--summarize requires --from EXTRACT_JSON")
        return summarize(args)
    return extract(args)


if __name__ == "__main__":
    sys.exit(main())
