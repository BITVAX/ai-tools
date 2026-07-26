# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this repo is

This repository **is** a Claude Code plugin marketplace. The repo is
`BITVAX/ai-tools` (added with `/plugin marketplace add BITVAX/ai-tools`) but the
marketplace **name** is `bitvax-ai` (from `marketplace.json`), so plugins install
as `<plugin>@bitvax-ai`. There is no build system, no package manager, and no
dependencies — the only runtime is **Python 3 stdlib** (pure, no `pip install`).

Design rule: **one utility = one plugin.** The marketplace grows by adding more
small plugins, not by piling commands into one. It currently ships one plugin,
`workflow-status`, installed with `/plugin install workflow-status@bitvax-ai`,
which inspects runs launched with Claude Code's `Workflow` tool. Its commands are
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

# Tests (stdlib unittest, no runner config, ~12s)
python3 -m unittest discover -s plugins/workflow-status/tests

# Exercise the inspector directly (the fastest dev loop — no plugin reinstall)
python3 plugins/workflow-status/scripts/workflow-status.py --markdown --all
python3 plugins/workflow-status/scripts/workflow-status.py --json --list
python3 plugins/workflow-status/scripts/workflow-status.py --run <id|name-substr>
python3 plugins/workflow-status/scripts/workflow-status.py --agent <id|label>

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

The tests cover `workflow-web.py` only; verify inspector/renderer changes by eye
against real journals under `~/.claude/projects/`.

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

### Data model the script reads (undocumented CLI internals)

The script reverse-engineers files Claude Code persists per session under
`~/.claude/projects/<cwd-encoded>/<session-id>/`. This layout is **discovered
empirically, not a stable public contract** — treat it as the thing most likely
to break when the CLI changes:

| File | Role |
|------|------|
| `workflows/wf_<runId>.json` | **Final** journal: global state + `workflowProgress[]` (one entry per agent). Written when a run *ends* (`completed`/`aborted`/`failed`). |
| `subagents/workflows/<runId>/journal.jsonl` | **Live** journal: append-only `started`/`result` events. Basis for the live view of *active* runs. **These events carry NO timestamp**, and the file is only written on agent hand-offs (18 agents = 34 lines total) — so its mtime is *not* a measure of activity. |
| `subagents/workflows/<runId>/agent-<id>.jsonl` | Per-agent tool-by-tool transcript. Each record has an ISO-8601 `timestamp` — the **only** per-agent clock. `.meta.json` sidecar holds `agentType`. |
| `workflows/scripts/*<runId>.js` | The persisted workflow script — parsed best-effort for the run `name` and phase titles. |

Because `journal.jsonl` has no timestamps, **per-agent duration is reconstructed
from the transcript**: start = first record's `timestamp`, end = last record's
`timestamp` (or the file `mtime` as fallback). `parse_ts()`/`fmt_span()` do this.

### Two code paths: live vs. historical

This split is central and easy to get wrong:

- **Default / `--active`** (the `/workflow-status:active` command passes *no* flag)
  → `discover_active()` reconstructs running runs from the *live* `journal.jsonl`.
  A run counts as active only if the run **wrote something** within
  `ACTIVE_WINDOW_SEC` (1800s, override with `--active-window`) **and** no final
  journal exists yet — this excludes "zombie" runs killed without a final journal.
  "Wrote something" is *not* the journal's mtime: that file only moves on agent
  hand-offs (`started`/`result`), so a run whose single long agent is grinding
  looks idle for hours (measured on the real tree: journal 3634s stale while the
  run was writing 2s ago). `_fs_activity()` takes the newest mtime of
  `journal.jsonl` **and** every `agent-*.jsonl`; `_live_activity()` maxes that
  with the journal mtime and the already-parsed `det['end_ts']`, dropping clocks
  more than `FUTURE_GRACE_SEC` ahead of now (a future timestamp would otherwise
  make a run immortal). Everything downstream — both live printers and both web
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
  a plan; not-yet-started agents can't appear (the live journal only knows
  agents once they emit a `started` event).
- **`--all` / `--list` / `--run` / `--json`** → `discover()` reads *final*
  `wf_*.json` journals. It **dedups by `runId`, keeping the most recently written
  file by mtime** (not by `startTime`), so a resumed run replaces the stale prior
  record instead of duplicating it or showing an obsolete state.

### The web monitor (`workflow-web.py`)

Backs `/workflow-status:web`: a `ThreadingHTTPServer` on `127.0.0.1:8377` serving a
JSON API plus a **single-page UI embedded as the `PAGE` string inside the `.py`**
(vanilla HTML/CSS/JS — no CDN, no build step: the whole UI ships in that one
file). It reuses the inspector for everything except `parse_transcript_full()`,
which re-reads an agent transcript message by message into ordered events
(`prompt` / `tool_use` / `tool_result` / `assistant_text`); `TranscriptCache` keys on
`(path, mtime, size, full)` so the client's 2 s poll doesn't re-parse MB-sized files.

Contract points the tests pin down — don't change them casually:

- `GET /api/index` merges live + historical and **drops the final record when that
  `runId` is live**, so a resumed run never shows twice.
- **Data errors are a field, not a status.** Missing/corrupt transcript → HTTP 200
  with `error` set and the UI paints a warning; 404 is only for an unknown
  route/run/agent.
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
than mocking. They cover `workflow-web.py` plus the inspector helpers the API rides
on (`test_inspector.py`, `test_activity.py`); the historical renderers have none.

`build_tree()` writes every file in one go, so all clocks are equal and any
mtime-vs-real-activity bug is invisible: anything about *time* must call
`fixtures.age_files(secs, *paths)` (`os.utime`; negative = future) to pull the
clocks apart first.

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
  raises" must be backed by the `except`, not by the encoding kwarg.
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

### Publishing

Maintainers publish by committing and pushing; installed clients pull changes via
`claude plugin update workflow-status`. Run `claude plugin validate . --strict`
first. Documentation is in Spanish — match that in user-facing READMEs and
command text.
