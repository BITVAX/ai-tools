# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this repo is

This repository **is** a Claude Code plugin marketplace. The repo is
`BITVAX/ai-tools` (added with `/plugin marketplace add BITVAX/ai-tools`) but the
marketplace **name** is `bitvax-ai` (from `marketplace.json`), so plugins install
as `<plugin>@bitvax-ai`. There is no build system, no package manager, and no
dependencies — the only runtime is **Python 3 stdlib** (pure, no `pip install`).

Design rule: **one utility = one plugin.** The marketplace grows by adding more
small plugins, not by piling commands into one. It currently ships **two**
plugins — `workflow-status` and its superset `bg-monitor` — which is a
deliberate, temporary exception to that rule: see
[`## bg-monitor`](#bg-monitor-superset-of-workflow-status) below for why.
`workflow-status`, installed with `/plugin install workflow-status@bitvax-ai`,
inspects runs launched with Claude Code's `Workflow` tool. Its commands are
`/workflow-status:active`, `:list`, `:all`, `:run`, `:agent`, `:web`.

**Command namespacing is fixed to the plugin name** — `/<plugin-name>:<command>`,
and subdirectories under `commands/` only *add* segments
(`commands/sub/x.md` → `/<plugin>:sub:x`). There is no way to decouple the prefix
from the plugin name. That constraint is *why* each utility is its own plugin: it
keeps commands short and utility-scoped (`/workflow-status:active`) instead of
`/ai-tools:workflow-status:active`.

## Commands

```bash
# Validate the marketplace + all plugins (run before committing/publishing)
claude plugin validate . --strict

# Tests (stdlib unittest, no runner config, 281 tests, ~53s)
python3 -m unittest discover -s plugins/workflow-status/tests

# Exercise the inspector directly (the fastest dev loop — no plugin reinstall)
python3 plugins/workflow-status/scripts/workflow-status.py --markdown --all
python3 plugins/workflow-status/scripts/workflow-status.py --json --list
python3 plugins/workflow-status/scripts/workflow-status.py --run <id|name-substr>
python3 plugins/workflow-status/scripts/workflow-status.py --agent <id-prefix|label>

# Point either script at a fixture/other tree instead of ~/.claude/projects
python3 plugins/workflow-status/scripts/workflow-status.py --root <dir> --all

# Web monitor (http://127.0.0.1:8377)
python3 plugins/workflow-status/scripts/workflow-web.py            # foreground
python3 plugins/workflow-status/scripts/workflow-web.py --ensure   # detached
python3 plugins/workflow-status/scripts/workflow-web.py stop
```

This repo is developed from **both Linux and Windows** — keep everything here
portable (paths via `os.path`, no shell-specific glue) and use whichever
interpreter the host has: `python3` on Linux/macOS, `py` on Windows (where a bare
`python` may be the Microsoft Store stub that just errors out). The command files
already cover both: they try `py -X utf8` first, then `python3`, then `python` (see
the `!` line in e.g. [active.md](plugins/workflow-status/commands/active.md)).

The suite covers both scripts (see [Tests](#tests)), but the page tests need
**`node`** on the PATH or they self-skip — run the suite on a host that has it
before claiming the UI is green. Either way, also sanity-check changes by eye
against real journals under `~/.claude/projects/`.

## bg-monitor (superset of workflow-status)

[plugins/bg-monitor/](plugins/bg-monitor/) — see its
[README](plugins/bg-monitor/README.md) for full detail — is a **superset of
`workflow-status`**: same architecture (one CLI script + a web server that
imports it, `FileCache`, the same defensive-reading conventions documented
below), extended to cover **four** sources instead of one, each still read
straight from disk, never assumed running:

- **Workflow runs** — what `workflow-status` already covers.
- **Pure subagents** (`Agent`/`Task` tool, no `Workflow`) — grouped by the
  session that spawned them; done-detection comes from a `tool_result` for
  the subagent's `toolUseId` in the parent session's `.jsonl`, not a journal.
- **Background Bash tasks** (`run_in_background=true`) — state/exit code
  come from the parent session's `task-notification` events.
- **The work itself** (`--work`, v0.6.0) — the uncommitted files of a tree,
  by `git status` + mtime, with a verdict. The other three read what agents
  write *about themselves* and share one blind spot: a finished task's
  `.output` is **truncated to 0 bytes**, so "empty and old" and "running
  quietly" are indistinguishable. The work product has no such ambiguity.
  `unknown` (git did not answer) never degrades to `clean` — claiming a clean
  tree when nothing could be read is the lie the monitor exists not to tell.
  It is also the only view that does **not** depend on the empirical
  `~/.claude/projects` layout.

Commands: `/bg-monitor:active`, `:list`, `:all`, `:run`, `:agent`, `:web`
(parity with `workflow-status`) plus `:subagents`, `:session`, `:agents`
(flat cross-source list), `:tasks`, `:task` for the two new sources, and
v0.6.0's five absorbed views — `:work` (above), `:exchanges` (every agent of
a run interleaved by clock), `:file` (a transcript read by PATH, not by id),
`:chat` (identify a session `.jsonl` without dumping it) and `:recover`
(salvage what a dead run already returned, `--schema`/`--out`). Those five
come from standalone `.mjs` helpers that lived in another project
(`watch-work`, `watch-agents`, `peek-agent`, `peek-chat`,
`recover-workflow-journal`); the **polling loops of the first two were
deliberately dropped** — the inspector is one-shot and the live role belongs
to the web dashboard. `--recover --out` is the **only write** in the whole
inspector, and only to a path the caller names. Web
dashboard on **`http://127.0.0.1:8378`** — `workflow-status` keeps `:8377`,
so both can run at once without colliding. Settings live in
`.claude/bg-monitor.local.md` (port, active/silent windows, tmp root),
gitignored and user-managed. It also ships a skill
([skills/bg-monitor/SKILL.md](plugins/bg-monitor/skills/bg-monitor/SKILL.md))
so Claude reaches for it on background-activity questions without a typed
slash command.

**Supersedes `workflow-status`.** `workflow-status` is now frozen — no new
feature work, [plugins/workflow-status/](plugins/workflow-status/) stays as
documented below — while `bg-monitor` is developed to parity plus the two
new sources. Both ship side by side on purpose during this migration; the
`one utility = one plugin` rule above tolerates this one pair as a
transition, not a precedent. Retiring `workflow-status` (dropping it from
`marketplace.json`, deleting its plugin directory) is left to Nacho to
decide when — not automated by this note.

## Architecture

For each plugin, declaration layers point at one executable:

1. [.claude-plugin/marketplace.json](.claude-plugin/marketplace.json) — the
   marketplace manifest (`name: bitvax-ai`); lists each plugin and its `source`
   path.
2. [plugins/workflow-status/.claude-plugin/plugin.json](plugins/workflow-status/.claude-plugin/plugin.json)
   — the plugin manifest (name, version, keywords).
3. [plugins/workflow-status/commands/](plugins/workflow-status/commands/) — **one
   `.md` per subcommand** (`active`, `list`, `all`, `run`, `agent`, `web`). Each is
   a thin wrapper: its frontmatter `allowed-tools` whitelists the Python launchers,
   and its `!`-prefixed line runs a script via `${CLAUDE_PLUGIN_ROOT}` with that
   command's mode flag (`active` passes *no* flag → the live view) plus
   `$ARGUMENTS`, then injects the output. Every body tells Claude to print the
   output **verbatim** — no summarizing. To add a status subcommand, copy one and
   change the flag; `web.md` is the exception — it targets `workflow-web.py
   --ensure`, not a mode of the inspector.

Two scripts, one parser.
[scripts/workflow-status.py](plugins/workflow-status/scripts/workflow-status.py)
holds all discovery/parsing/rendering behind a flag-based CLI (`--active`/`--list`/
`--all`/`--run`/`--agent`/`--full`/`--json`/`--markdown`);
[scripts/workflow-web.py](plugins/workflow-status/scripts/workflow-web.py) imports
it and serves the same data over HTTP. **Never re-implement parsing in the web
script** — it loads the inspector as a module for exactly that reason.

That single-parser rule is also why the **read cache lives in the inspector**,
not in the server. `FileCache` (in `workflow-status.py`) memoizes
`summarize_agent_transcript` and `read_json_retry`; the web reaches both only
from *inside* `discover_active() → _live_model() → _live_agent_detail()`, so
there is no seam to cache from outside without monkey-patching. Measured on the
real tree: `/api/index` re-parsed every transcript of every live run **on every
2 s tick** (6.6 MB + 2 MB of final journals; 51 ms → 8 ms per call once cached).
The CLI gains nothing — one-shot process, all misses — and loses nothing. Rules
for anything that touches it:

- **Validity is the file, never a clock.** The key is `(path, variant)` and the
  value is stamped `(st_mtime_ns, st_size)`; a transcript that grows misses and
  is re-read. **Never add a TTL** — "fresh for N seconds" on a live transcript
  is exactly the lie the monitor exists not to tell. The stamp is re-taken
  *after* producing and the value is dropped unless it matches, so a file
  written *while* being parsed never gets stored as if it were final.
- **Bounded** (`TRANSCRIPT_CACHE_MAX` 128 / `JSON_CACHE_MAX` 64, LRU): the web
  process lives for days and every new run brings new agents.
- **Thread-safe**, with the producer running *outside* the lock — the server is
  a `ThreadingHTTPServer` and a 6 MB parse must not serialize it. Two threads
  may parse the same file: wasted work, never corruption.
- **Cached values are shared and read-only.** Nothing may mutate a dict that
  came out of `summarize_agent_transcript`/`read_json_retry` — build a new one
  (`_live_agent_detail` does).
- No stamp (`os.stat` raising `OSError` *or* `ValueError` — a path with a NUL
  raises the latter) means "I don't know if it changed": produce, don't cache.

### Data model the script reads (undocumented CLI internals)

The script reverse-engineers files Claude Code persists per session under
`~/.claude/projects/<cwd-encoded>/<session-id>/`. This layout is **discovered
empirically, not a stable public contract** — treat it as the thing most likely
to break when the CLI changes:

| File | Role |
|------|------|
| `workflows/wf_<runId>.json` | **Final** journal: global state + `workflowProgress[]` (one entry per agent). Written when a run *ends* (`completed`/`aborted`/`failed`). |
| `subagents/workflows/<runId>/journal.jsonl` | **Live** journal: append-only `started`/`result` events. **These events carry NO timestamp**, and the file is only written on agent hand-offs — two lines per agent at most, so `wf_26d2a35d-85c`'s 18 agents amount to 36 lines for a two-hour run — and its mtime is therefore *not* a measure of activity. It is written by the *session* that launched the run, so it **stops forever if that session changes cwd** (leaving a git worktree). It is therefore not the run's census — see below; all it still decides is who emitted `result`. |
| `subagents/workflows/<runId>/agent-<id>.jsonl` | Per-agent tool-by-tool transcript. **The census of a live run**: one file = one agent, the id is in the filename. Each record has an ISO-8601 `timestamp` — the **only** per-agent clock. Grows every few seconds while an agent works, so its **mtime is the run's real activity signal**. `.meta.json` sidecar holds `agentType`. |
| `workflows/scripts/*<runId>.js` | The persisted workflow script — parsed best-effort for the run `name` and phase titles. Roughly half the runs on the real tree don't have one (`hasScript`), and served raw by `/api/run/<id>/script`. |

Because `journal.jsonl` has no timestamps, **per-agent duration is reconstructed
from the transcript**: start = first record's `timestamp`, end = last record's
`timestamp` (or the file `mtime` as fallback). `parse_ts()`/`fmt_span()` do this.

### Two code paths: live vs. historical

This split is central and easy to get wrong:

- **Default / `--active`** (the `/workflow-status:active` command passes *no* flag)
  → `discover_active()` reconstructs running runs from
  `subagents/workflows/<runId>/` — from the **transcripts**, not from
  `journal.jsonl` (the journal only locates the directory and answers who
  finished; see the census bullet below).
  A run counts as active only if the run **wrote something** within
  `ACTIVE_WINDOW_SEC` (1800s, override with `--active-window`) **and** no final
  journal exists yet — this excludes "zombie" runs killed without a final journal.
  "Wrote something" is *not* the journal's mtime: that file only moves on agent
  hand-offs (`started`/`result`), so a run whose single long agent is grinding
  looks idle for hours (measured on the real tree: journal 3634s stale while the
  run was writing 2s ago). `_fs_activity()` takes the newest mtime of
  `journal.jsonl` **and** every `agent-*.jsonl`; `_live_activity()` maxes that
  with the journal mtime and the already-parsed `det['end_ts']`. Clocks more than
  `FUTURE_GRACE_SEC` ahead of now are dropped at **both** levels, and that is not
  redundant: a future timestamp left in would make a run immortal (age pinned at
  0s forever), but dropping it only on `_fs_activity()`'s aggregate would let one
  stale-clock file (NTP stepped the system clock back, a `.jsonl` copied in) mask
  every good mtime under it and make a run that wrote 2s ago vanish instead — the
  same disappearing act, through the other door. So `_fs_activity()` discards
  per **file** and `_live_activity()` per candidate. Everything downstream — both live printers and both web
  payloads — reads it through `live_activity_of()` /`live_activity_age_s()`
  (`None` = no readable clock, paint a dash) and **never** `m["mtime"]`, which
  stays in the model only as the last hand-off. Known limit: an agent stuck
  inside a single tool-call writes nothing and still ages out. With nothing
  active, output is a single line; the historical dump is intentionally withheld.
  `_live_model()` then enriches each agent via `_live_agent_detail()` (one
  transcript read per agent) with **type, duration, load (tool-calls + tokens),
  last tool/action, and what it was asked** — the columns shown by
  `print_active_md/text`. That last column is `rol / prompt`, rendered by
  `_role_or_prompt()`: real workflows never write a `ROLE:` line, so showing
  only the role meant a dash *always* while `det['prompt']` — already read, and
  already served to the web as `promptPreview` — went in the bin. Role first,
  prompt as the fallback, dash only when there is neither. Phases are listed as
  a plan.
- **The census of a live run is `agent-*.jsonl`, not `journal.jsonl`.**
  `_agent_ids_on_disk()` lists the transcripts; the live journal is left with
  exactly two jobs — who emitted `result` (i.e. who *finished*) and the arrival
  order of agents that haven't written yet. Why: the journal's writer is the
  session that launched the run, and it **freezes forever if that session
  changes cwd**. Measured on the real tree — `wf_583949fc-7c3` was born at
  09:43:41Z, its session left a git worktree 5 s later, and the journal stopped
  at 500 bytes with 4 `started` and 0 `result` while **nine** agents ran and
  wrote transcripts normally. Enumerating from the journal painted 4 *ghost*
  agents «activo 1h41m» (they had finished at 10:04) and none of the 5 real
  ones. Everything else already came from the transcript — type, duration,
  load, last tool — so the journal was the single remaining thing deciding
  *who exists*, and it is the piece that freezes. Consequences to keep:
  - The census is the **union** of disk and journal: a transcript with no
    `started` is a real agent (it was invisible before), and a `started` with
    no transcript is *also* real — it just hasn't written yet, so it is kept,
    counted as `running` (no clock ⇒ no silence to measure) and sorted last.
  - **Order is newest-first, by each agent's LAST write** (`_agent_recency_key`,
    v0.7.0), tie-broken by `agentId`. These tables are read as a **log**, not as
    a conversation: what just happened goes on top. It supersedes the previous
    contract (first timestamp, ascending = start order) and is still *stable*
    across consecutive calls — the key only moves when an agent actually
    writes, and jumping to the top is then exactly what the reader wants; a
    directory order would shuffle the table under them. It applies to workflow
    runs, subagent sessions **and** the flat cross-source list, whose entries
    now carry their **own** `activity` (the agent's last write) with the unit's
    as a fallback: painting the unit's clock on every row printed "hace 8s" on
    eight rows, six of them agents idle for hours.
  - **A recorded `result` is not a life sentence** (`result_still_stands()`,
    v0.7.0). An agent can be *resumed* — a queued message, a `SendMessage` —
    and keep writing after its result was recorded; treating "there was a
    result" as final and permanent froze it as `done` forever. Measured on the
    real tree: `agent-abdf34cf8ce4295cd.jsonl` had written **4.8 s** ago and was
    still growing while `/api/index` reported it `done` and its session
    `running: 0, done: 7` — the green dot that never blinks even though "last
    activity" keeps updating. The result is overridden only with **both**
    conditions: the agent wrote **within the silence window** *and* **after**
    the result was recorded (+`RESUME_GRACE_SEC`). The second alone is not
    evidence and that is a measurement, not caution: in that same session
    **all eight** agents had written after their result (+12 s to +1220 s) and
    six had been finished for hours — the parent session's `tool_result`
    timestamp can lag the transcript's last write by up to ~20 min, so on its
    own it would resurrect everybody. Known, bounded residual: an agent that
    finished less than a window ago with a late-recorded result can read
    `running` until it falls out of the window — the error on the good side,
    and self-correcting. For workflow runs the only available upper bound is
    the **journal's mtime** (its events carry no timestamps), which makes the
    check conservative there.
  - **Three agent states, not two.** `live_agent_state()` returns `done`
    (journal said `result`, and that result still stands — above), `silent`
    (has a transcript, hasn't written for `AGENT_SILENT_SEC` = 600 s, and
    nobody recorded its result) or `running`.
    Silence is measured from `det['last_write']` = max(last record timestamp,
    file mtime, future clocks dropped) — **not** the in-file clock alone: the
    mtime is direct evidence of a write, and a transcript whose records carry
    stale dates would otherwise be born "silent for three days". `silent` is
    the honest answer, not a diagnosis: the agent may be 12 min inside one
    tool-call or may have finished with nobody to write it down.
  - `m["silent"]` is a **new list in the model** alongside `running`/`done`;
    printers read it with `.get()` so an older model dict can't crash them.
- **`--agent <q>` is a mode, not a filter of `--run`.** It searches *both*
  worlds (`find_agent_hits`: live census first, then final journals, dropping
  the final record of a `runId` that is live) and renders that agent's trace
  with `print_agent_text/md` — or, in `--json`, `agent_hit_to_dict`. Three
  things it fixes, all of them promises `commands/agent.md` was already making:
  - the mode **did not exist in the dispatcher**. `main()` chose the live view
    with `if not (args.all or args.list or args.run or args.json)`, which never
    named `args.agent`, so `--agent <id>` *alone* — exactly what the slash
    command runs, `--markdown --agent $ARGUMENTS` — fell through, dropped the
    request **in silence** and printed the active workflow instead. Keep
    `args.agent` in that condition even though its branch returns first.
  - it only ever looked inside **final** journals, so an agent of a *live* run
    (the one you actually want to watch) could not be found at all.
  - matching required the **exact** agentId while both live views print
    `aid[:15]`: the id in front of the user was already truncated. `--agent`
    now takes an id **prefix** (case-insensitive) or a label substring.
  With several matches it prints the candidates and how to narrow instead of
  picking one; with none, a message that says where it looked. **Never exit
  non-zero on "not found"**: the command file chains the three Python launchers
  with `||`, so any non-zero status re-runs the whole script with the next
  interpreter and prints everything twice.
- **`--all` / `--list` / `--run` / `--json`** → `discover()` reads *final*
  `wf_*.json` journals. It **dedups by `runId`, keeping the most recently written
  file by mtime** (not by `startTime`), so a resumed run replaces the stale prior
  record instead of duplicating it or showing an obsolete state. The one
  exception is **`--json --active`**, which goes through `discover_active()` +
  `live_model_to_dict()`: `--active` has to mean the same thing in all three
  output modes, and filtering *final* journals by `status=='running'` returned
  precisely the runs that are **not** alive (zombies killed without a closing
  journal) while the live census stayed invisible to the machine-readable mode.

### The web monitor (`workflow-web.py`)

Backs `/workflow-status:web`: a `ThreadingHTTPServer` on `127.0.0.1:8377` serving a
JSON API plus a **single-page UI embedded as the `PAGE` string inside the `.py`**
(vanilla HTML/CSS/JS — no CDN, no build step: the whole UI ships in that one
file). It reuses the inspector for everything except `parse_transcript_full()`,
which re-reads an agent transcript message by message into ordered events
(`prompt` / `tool_use` / `tool_result` / `assistant_text`); `TranscriptCache` is a
thin wrapper over the inspector's `FileCache` (same stamp, same bound, same
lock) so the client's 2 s poll doesn't re-parse MB-sized files. It covers only
`/api/run/<id>/agent/<id>` — everything the *dashboard* polls is cached one
layer down, inside the inspector.

Endpoints, and the hash route of the view that consumes each one:

| Endpoint | Hash route | Notes |
|----------|------------|-------|
| `GET /api/health` | — | `{ok, version, root}`; also the "already running?" probe |
| `GET /api/index` | `#/` (`vDash`) | active + history, polled every 2 s |
| `GET /api/run/<id>` | `#/run/<id>` (`vRun`) | live *or* final payload, same shape |
| `GET /api/run/<id>/agent/<aid>` | `#/run/<id>/agent/<aid>` (`vAgent`) | full transcript; `?full=1` unclips |
| `GET /api/run/<id>/script` | `#/run/<id>/script` (`vScript`) | the persisted `.js`, own endpoint on purpose |
| `POST /api/shutdown` | — | `stop` |

`/api/run/<id>/script` is **not** folded into `/api/run/<id>` because that one is
re-fetched every 2 s and the script is tens of KB; the client leaves the script
view out of the poll for the same reason (`r.v!=="script"` in `tick()`). It
clips at `MAX_SCRIPT` with `truncated: true`, and `vScript` renders it with a
line gutter and a hand-rolled highlighter (`hi()` escapes *first*, then wraps
tokens — regexes never see raw `<`).

Fields the payloads carry beyond the obvious, each answering "what does this
view genuinely know?":

- `elapsedS` — how long a *live* run has been going (min `start_ts` across its
  agents), `null` when no transcript gives a date. `durationMs` stays `null` for
  live runs: a run in flight has no final duration and mustn't fake one.
- `lastActivityS` — age of the real activity clock (see above), `null` when no
  clock is readable; the UI paints "sin actividad legible", never "hace —".
- `promptPreview` — what the agent was actually asked, served for live *and*
  finished agents; the same string the inspector falls back to in its
  `rol / prompt` column.
- `label` — `null` when there is no name beyond the `agentId` the client already
  has. Painting the uid as if it were a label printed it twice.
- `silent` (index card) / `bucket: "silent"` + `silentForS` (run payload) — the
  agents that have a transcript but neither wrote recently nor produced a
  `result`. They are counted apart from `running`, their `activeForS` is
  `null` (an uptime for an agent that stopped an hour ago is a lie), and they
  do **not** advance the `agentProgress` bar: nothing says they finished.
- `hasName` / `hasScript` — see the bullet below.

Contract points the tests pin down — don't change them casually:

- `GET /api/index` merges live + historical and **drops the final record when that
  `runId` is live**, so a resumed run never shows twice.
- **Data errors are a field, not a status.** Anything about the *data* — missing
  or corrupt transcript, a run that kept no `.js`, undecodable bytes, a
  `workflowProgress` that isn't a list — is HTTP
  200 with `error` set and the UI paints a warning. 404 is only for an unknown
  *route* or an unknown *run*: an `agentId` that doesn't exist inside a known run
  answers 200 with the transcript error, because the API can't tell "never
  existed" from "not written yet" (pinned by
  `test_api.TestAgent.test_agent_errors_as_field`). `/api/run/<id>` carries
  `error` too (`null` on every run of the real tree); `vRun` paints it above
  the agent list, because an empty list with no explanation reads as "this run
  had no agents". A 500 means the *code* broke, not the data — see the
  handler's catch-all in the conventions below.
- **`hasName` is not `hasScript`.** Two independent facts that the UI once
  merged into one label: `_name_fields()` says whether we know the run's *name*
  (`workflowName`, or `name:` inside the `.js`), `_has_script()` whether the
  `.js` is *on disk*. They diverge in both directions on the real tree — a
  finished run with no `workflowName` whose session did keep the script, and a
  live `.js` that declares no `name`. So the tag is «sin nombre» (never «sin
  script»), and only `hasScript===false` replaces the "ver script" link. It
  ships in `/api/run/<id>` and `/api/run/<id>/script`, deliberately **not** in
  `/api/index`: one glob per run on a 2 s poll to paint something the dashboard
  doesn't show.
- Blobs clip to `MAX_BLOB` (8 KB) with `truncated: true`; `?full=1` returns whole.
- **Security posture:** localhost-only bind *and* a per-request `Host` header check
  (403 otherwise) against DNS rebinding. Keep both.
- **Pid-less lifecycle:** "already running?" is `GET /api/health`, not a pidfile.
  `--ensure` spawns a detached child (`DETACHED_PROCESS` on Windows,
  `start_new_session` elsewhere), polls health, and exits non-zero printing `ERROR`
  if it never answers; `stop` is `POST /api/shutdown`.

### Tests

[plugins/workflow-status/tests/](plugins/workflow-status/tests/) — stdlib
`unittest`, no runner config, no network beyond an ephemeral loopback port.
`fixtures.build_tree()` writes a synthetic `~/.claude/projects` tree (finished run,
live run, *obsolete final journal for the live run*, corrupt transcript, agent with
no transcript) so tests never touch real journals; add new edge cases there rather
than mocking. Coverage by file:

| File | What it pins |
|------|--------------|
| `test_api.py` | the HTTP endpoints end to end (health/version, index merge+dedup, run, agent, script, host check, `--ensure`/shutdown) |
| `test_script.py` | `GET /api/run/<id>/script` on its own: live vs. finished run, no script on disk, clipping, unreadable bytes |
| `test_transcript.py` | `parse_transcript_full()` + `TranscriptCache` |
| `test_inspector.py` | inspector helpers the API rides on: tool-arg summary, `_role_or_prompt()`, `script_path_of()`, odd/undecodable records |
| `test_activity.py` | the "last activity" clock: `_fs_activity()`, `_live_activity()`, the active gate, the accessors, and that both live printers and the API agree |
| `test_page.py` | the embedded SPA (`PAGE`): substrings the UI contract needs (pure Python) **plus** the pure JS helpers and the `vDash`/`vRun`/`vScript`/`vAgent` renders, executed in `node` |
| `test_censo.py` | the live census: frozen journal (2 `started`, 0 `result`) vs 5 transcripts, the `running`/`silent`/`done` split, stable order, `started` with no transcript, and the **no-regression half** — a healthy run's census is byte-for-byte the journal's. Builds its own runs (`build_run()`), not `build_tree()` |
| `test_agent.py` | the `--agent` mode: live *and* historical hits, id prefix, label substring, ambiguity, no match, `--run` as a narrowing filter, `--json` parity. Most of it drives **`main()`** (in-process, `run_cli()`) plus one real subprocess — the bug was in the dispatcher, so a test that called `find_agent_hits()` would pass with it intact |
| `test_cache.py` | `FileCache`: growth re-reads, same bytes don't, same-size rewrite caught by mtime, written-while-read isn't stored, LRU bound + eviction order, unstampable path, threads; and end-to-end that a second `/api/index` parses **zero** transcripts (counted by wrapping `_summarize_agent_transcript`) while a grown one is re-parsed |
| `test_encoding.py` | journals are UTF-8 even when the process isn't: `discover()` keeps a run whose journal has emoji when run under `PYTHONUTF8=0`/`LC_ALL=C`, the AST guard that no text `open()` lacks `encoding`, and that `--ensure` spawns the server with `-X utf8` |
| `test_blindaje.py` | seven type/encoding holes, each with the view it used to kill: bad byte in a *final* journal, `index: null`, non-string `agentId`, `output_tokens` as text, non-list `workflowProgress`, `durationMs`/`totalTokens` with the wrong type, and the activity accessor's mtime fallback — plus the handler's catch-all. Tests marked **GUARDA** don't go red on revert on purpose (they pin the good path) |

The historical run renderers (`--all`/`--run`, text and markdown) have no tests
of their *output*: `test_blindaje` drives `render_run`/`render_run_md` but only
asserts they survive odd data and print every agent. What guards their actual
text is a manual byte-for-byte diff against `~/.claude/projects` before each
commit that touches them (see the last two commits' notes).

**Optional dependency — `node`.** `test_page.py` shells out to whatever
`shutil.which("node")` finds, and its three JS classes (`TestPageJs`,
`TestPageRender`, `TestHistoryFilter`, 17 tests) carry `@skipUnless(NODE)`, as
do `test_censo.TestSilentAgentInTheUI` (2 more) and one case in
`test_blindaje` — all of which import `test_page`'s `render`/`WellFormed`
rather than duplicating the node harness.
This does **not** break the "pure stdlib, no dependencies" rule: nothing the
plugin *ships* needs node, only these tests. The trap is that a host without it
still **ends green** — `Ran 281 tests … OK (skipped=20)`, same test count,
`OK` — while the *only* checks that the hand-rolled highlighter doesn't break
HTML escaping and that `vDash`/`vRun`/`vScript`/`vAgent` emit well-formed HTML
have quietly not run. So `(skipped=…)` on the last line is not cosmetic: on a UI
change it means the UI wasn't tested. Verify node is on the PATH before claiming
a green run covers the page. Never make node mandatory either: it must stay a
`skipUnless`, never an import or a hard failure.

`build_tree()` writes every file in one go, so all clocks are equal and any
mtime-vs-real-activity bug is invisible: anything about *time* must call
`fixtures.age_files(secs, *paths)` (`os.utime`; negative = future) to pull the
clocks apart first. Note it now also pulls agents apart: ageing an
`agent-*.jsonl` past `AGENT_SILENT_SEC` moves that agent to `silent`.

`build_tree()`'s `agent-abroken.jsonl` is a transcript on disk with **no**
`started` event, so it is the *third* agent of `wf_live01`'s census (it used to
be invisible). Several assertions say 3 where they once said 2 — that count is
the contract, not an off-by-one.

Two gotchas: the tests `import fixtures` as a top-level module, so the **tests dir
must be the discovery start dir** (`-s plugins/workflow-status/tests`); and both
`fixtures.py` and `workflow-web.py` load their target through
`importlib.util.spec_from_file_location` because `workflow-status.py` /
`workflow-web.py` **have hyphens and cannot be `import`ed** — renaming either file
breaks both loaders silently.

### Conventions to preserve

- **Pure stdlib, no dependencies.** Never add an import that needs `pip`.
- **Never crash on partial/odd data.** `read_json_retry()` tolerates a
  half-written live journal; `bucket_of()` maps any unknown agent state to
  `queued` rather than raising. Keep new code equally defensive — these files are
  read while another process is writing them. Concretely: every reader opens
  with `errors="replace"` **and** catches `(OSError, ValueError)`. A file caught
  mid-write can end inside a multi-byte character, and `UnicodeDecodeError` is a
  `ValueError`, not an `OSError` — `except OSError` alone leaves the whole live
  view (`_live_model` → `discover_active` → `/api/index`) hanging off a keyword
  argument someone can drop in a cleanup. A docstring that promises "never
  raises" must be backed by the `except`, not by the encoding kwarg. Both halves
  of that sentence are now enforced by an AST walk over *both* scripts
  (`test_encoding` for `encoding=`, `test_blindaje` for `errors=`) because the
  rule was written down and then broken in `read_json_retry` itself — the one
  reader that opens **every final journal**, where a single bad byte silently
  dropped a whole run from the history.
- **The data has no schema — guard the TYPE, not just the value.** These
  journals are written by another program and every field can arrive as
  `null`, as a string, or as a list. The failures that actually happened were
  *not* `OSError`/`ValueError` but `TypeError` / `AttributeError` /
  "unhashable type", which sail straight through the readers' `except` and
  kill the HTTP handler thread — the client gets a dead socket, not even a
  500. So: `as_number()` for anything arithmetic or formatted (`fmt_dur`,
  `fmt_tokens`, `output_tokens`), `agent_order_key()`/`agent_index_label()`
  for `index` (sorting *and* printing it), `progress_entries()` for
  `workflowProgress`, `isinstance(aid, str)` before an `agentId` becomes a
  filename or a dict key, and a per-record `try` inside every `.jsonl` loop so
  one odd record costs one record. Prefer "I don't know" (`None`, `"—"`, `[]`)
  to a made-up value — and when the honest answer is an empty list, **say why**
  (`progress_error()` → the `progressError` field, the `⚠` line in both
  renderers, `error` in `/api/run/<id>`): an unexplained zero reads as a fact.
  `ApiHandler.do_GET`/`do_POST` wrap the dispatch and answer 500 as a last
  resort; that net is a backstop, never an excuse to skip the guard.
- **`journal.jsonl` is not a source of truth — neither as a clock nor as a
  census.** Two independent lies, both *measured* on the real tree, both from
  the same root cause: the file is written by the **session** that launched the
  run, only at agent hand-offs, and its events carry **no timestamp**.
  - As a **clock** it is written *rarely*: two lines per agent, so
    `wf_26d2a35d-85c` filled 36 lines in two hours of work. A run whose
    single long agent is grinding hasn't touched it for hours — journal 3634 s
    stale while the run wrote 2 s ago — so its mtime as "last activity" made
    live runs vanish from `:active`.
  - As a **census** it *freezes*. `wf_583949fc-7c3`: run born `09:43:41Z`, its
    session's `cwd` was `…\.claude\worktrees\main-slimdown` at `09:43:17Z` and
    `…\tb303-synth` at `09:43:46Z` — it left the worktree **5 s into the run**.
    The journal stopped there at 500 bytes with 4 `started` / 0 `result`, while
    **nine** agents ran to completion writing transcripts until `11:26Z`.
    Enumerating from it painted 4 ghosts «activo 3h08m» (they had finished
    hours earlier) and none of the 5 agents born after the freeze. Re-check it
    yourself the same way: copy the session dir with `cp -a`, delete
    `workflows/wf_<runId>.json`, and run with `--root`. This is not a rare
    accident — a session entering or leaving a worktree with a workflow in
    flight is the *normal* way this repo is developed.
  Anything that must be **true** comes from `agent-*.jsonl`: who exists
  (`_agent_ids_on_disk`), when anything last happened (`_fs_activity`), how long
  each agent took, what it did. The journal keeps exactly the two things it is
  the only witness to — who emitted `result`, and the arrival order of an agent
  that hasn't written yet — and must never be given a third. In particular:
  **its silence is not evidence.** A journal that stops proves its writer went
  away, not that the run did; that is why a transcript that stops writing is
  reported as `silent` («sin noticias hace X»), never as `done`.
- **One clock for "last activity", read through the accessors.** Whatever
  answers "when did this run last do something" is computed once in
  `_live_activity()`, stored as `m["activity"]`, and read *only* via
  `live_activity_of(m)` / `live_activity_age_s(m, now)` — inspector printers and
  both web payloads alike, no second `os.stat()` downstream. `m["mtime"]` stays
  in the model as the last hand-off and is **never painted**; re-deriving
  activity from it is the exact bug this replaced. That now holds literally:
  `live_activity_of()` has **no `or m["mtime"]` fallback** — it used to, which
  meant any model without a readable `activity` quietly went back to painting
  the hand-off, and with an mtime in the future the age came out as 0 ("just
  wrote") for a run we know nothing about. The accessors return `None`
  when no clock is readable, and `None` must be rendered as "unknown", never as
  age zero.
- **State vocabulary** is normalized via the `*_STATES` sets and `BUCKETS` near
  the top of the script. Add new CLI states there, not with scattered string
  checks.
- **Three output modes must stay in parity:** terminal/ANSI (default),
  `--markdown` (UI tables, used by the slash command), and `--json`
  (machine-readable). A change to what's reported usually needs touching all
  three render paths — and, if it changes `run_to_dict()`/`_live_model()`, the
  web API payloads that build on them too.
- **Windows-safe output:** stdout/stderr are reconfigured to UTF-8 at startup so
  the box-drawing/emoji characters don't raise `UnicodeEncodeError` on cp1252
  consoles. Don't remove that shim.
- **Version bumps touch three places:** `plugin.json`, the `VERSION` constant in
  `workflow-web.py` (served by `/api/health`), and the assertion on it in
  `tests/test_api.py` — a bump with a stale constant fails the suite. The
  marketplace *entry* has no `version` field; what it does carry is a plugin
  `description` listing the commands, which silently drifts when you add one
  (`metadata.version` there is the marketplace's own, tracked separately).
  **Bump the minor on every feature branch** (0.1 → 0.2 → … → 0.5): shipping a
  new endpoint or view under the version already on `master` makes
  `/api/health` lie about which build is answering. That matters because
  `--ensure` reuses *any* server that answers health on the port without
  comparing versions — a long-lived process from the previous release keeps
  serving the old UI, and `version` is the only clue that the code you edited
  isn't the code running.

### Publishing

Maintainers publish by committing and pushing; installed clients pull changes via
`claude plugin update workflow-status`. Run `claude plugin validate . --strict`
first. Documentation is in Spanish — match that in user-facing READMEs and
command text.
