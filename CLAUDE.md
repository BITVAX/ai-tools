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
`/workflow-status:active`, `:list`, `:all`, `:run`, `:agent`.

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

# Exercise the core script directly (the fastest dev loop — no plugin reinstall)
python plugins/workflow-status/scripts/workflow-status.py --markdown --all
python plugins/workflow-status/scripts/workflow-status.py --json --list
python plugins/workflow-status/scripts/workflow-status.py --run <id|name-substr>
python plugins/workflow-status/scripts/workflow-status.py --agent <id|label>

# Point the script at a fixture/other tree instead of ~/.claude/projects
python plugins/workflow-status/scripts/workflow-status.py --root <dir> --all
```

On Windows the launcher tries `py` first, then `python3`, then `python` (see the
`!` line in any command file, e.g.
[active.md](plugins/workflow-status/commands/active.md)); when testing locally use
whichever is on PATH. There are no automated tests — verify changes by running the
script against real journals under `~/.claude/projects/`.

## Architecture

For each plugin, declaration layers point at one executable:

1. [.claude-plugin/marketplace.json](.claude-plugin/marketplace.json) — the
   marketplace manifest (`name: bitvax-ai`); lists each plugin and its `source`
   path.
2. [plugins/workflow-status/.claude-plugin/plugin.json](plugins/workflow-status/.claude-plugin/plugin.json)
   — the plugin manifest (name, version, keywords).
3. [plugins/workflow-status/commands/](plugins/workflow-status/commands/) — **one
   `.md` per subcommand** (`active`, `list`, `all`, `run`, `agent`). Each is a thin
   wrapper: its frontmatter `allowed-tools` whitelists the Python launchers, and
   its `!`-prefixed line runs the script via `${CLAUDE_PLUGIN_ROOT}` with that
   command's mode flag (`active` passes *no* flag → the live view) plus
   `$ARGUMENTS`, then injects the Markdown output. Every body tells Claude to print
   the output **verbatim** — no summarizing. To add a subcommand, copy one and
   change the flag.

All real logic lives in
[scripts/workflow-status.py](plugins/workflow-status/scripts/workflow-status.py),
which keeps a single flag-based CLI (`--active`/`--list`/`--all`/`--run`/`--agent`/
`--full`/`--json`); the command files are just per-mode wrappers over it.

### Data model the script reads (undocumented CLI internals)

The script reverse-engineers files Claude Code persists per session under
`~/.claude/projects/<cwd-encoded>/<session-id>/`. This layout is **discovered
empirically, not a stable public contract** — treat it as the thing most likely
to break when the CLI changes:

| File | Role |
|------|------|
| `workflows/wf_<runId>.json` | **Final** journal: global state + `workflowProgress[]` (one entry per agent). Written when a run *ends* (`completed`/`aborted`/`failed`). |
| `subagents/workflows/<runId>/journal.jsonl` | **Live** journal: append-only `started`/`result` events. Basis for the live view of *active* runs. **These events carry NO timestamp.** |
| `subagents/workflows/<runId>/agent-<id>.jsonl` | Per-agent tool-by-tool transcript. Each record has an ISO-8601 `timestamp` — the **only** per-agent clock. `.meta.json` sidecar holds `agentType`. |
| `workflows/scripts/*<runId>.js` | The persisted workflow script — parsed best-effort for the run `name` and phase titles. |

Because `journal.jsonl` has no timestamps, **per-agent duration is reconstructed
from the transcript**: start = first record's `timestamp`, end = last record's
`timestamp` (or the file `mtime` as fallback). `parse_ts()`/`fmt_span()` do this.

### Two code paths: live vs. historical

This split is central and easy to get wrong:

- **Default / `--active`** (the `/workflow-status:active` command passes *no* flag)
  → `discover_active()` reconstructs running runs from the *live* `journal.jsonl`.
  A run counts as active only if that file was touched within `ACTIVE_WINDOW_SEC`
  (1800s, override with `--active-window`) **and** no final journal exists yet —
  this excludes "zombie" runs killed without a final journal. With nothing active,
  output is a single line; the historical dump is intentionally withheld.
  `_live_model()` then enriches each agent via `_live_agent_detail()` (one
  transcript read per agent) with **type, duration, load (tool-calls + tokens),
  and last tool/action** — the columns shown by `print_active_md/text`. Phases are
  listed as a plan; not-yet-started agents can't appear (the live journal only
  knows agents once they emit a `started` event).
- **`--all` / `--list` / `--run` / `--json`** → `discover()` reads *final*
  `wf_*.json` journals. It **dedups by `runId`, keeping the most recently written
  file by mtime** (not by `startTime`), so a resumed run replaces the stale prior
  record instead of duplicating it or showing an obsolete state.

### Conventions to preserve

- **Pure stdlib, no dependencies.** Never add an import that needs `pip`.
- **Never crash on partial/odd data.** `read_json_retry()` tolerates a
  half-written live journal; `bucket_of()` maps any unknown agent state to
  `queued` rather than raising. Keep new code equally defensive — these files are
  read while another process is writing them.
- **State vocabulary** is normalized via the `*_STATES` sets and `BUCKETS` near
  the top of the script. Add new CLI states there, not with scattered string
  checks.
- **Three output modes must stay in parity:** terminal/ANSI (default),
  `--markdown` (UI tables, used by the slash command), and `--json`
  (machine-readable). A change to what's reported usually needs touching all
  three render paths.
- **Windows-safe output:** stdout/stderr are reconfigured to UTF-8 at startup so
  the box-drawing/emoji characters don't raise `UnicodeEncodeError` on cp1252
  consoles. Don't remove that shim.
- **Version bumps** must be kept in sync across `plugin.json` and the marketplace
  entry in `marketplace.json`.

### Publishing

Maintainers publish by committing and pushing; installed clients pull changes via
`claude plugin update workflow-status`. Run `claude plugin validate . --strict`
first. Documentation is in Spanish — match that in user-facing READMEs and
command text.
