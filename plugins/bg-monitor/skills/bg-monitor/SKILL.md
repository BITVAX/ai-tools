---
name: bg-monitor
description: This skill should be used when the user asks to inspect Claude Code's background activity — "¿qué hay corriendo en background?", "¿qué agentes están activos?", "muéstrame las tareas en background", "¿sigue corriendo mi workflow?", "qué subagentes hay en marcha", "¿siguen vivos o han muerto?", "¿qué han escrito?", "recupera lo que dio ese workflow", "qué sesión es este .jsonl", "what agents are active", "what's running in the background", "is my workflow still running", "are the agents dead or working", "show background tasks", "check background activity", "which subagents are still going", "recover what that run produced". It surfaces workflow runs, pure subagents (Agent/Task tool), run_in_background Bash tasks and the uncommitted work they produce, live or historical, in the terminal or a web dashboard.
version: 0.2.0
---

# bg-monitor

## Purpose

Claude Code runs work asynchronously and leaves it on disk: **Workflow runs**, **pure
subagents** (spawns of the Agent/Task tool without a workflow), and **background Bash
tasks** (`run_in_background=true`). `bg-monitor` reads that state and reports what is
running now, what finished, and what each unit did — without re-running anything.

Reach for this skill whenever the user wants to know the state of background activity:
what is live, whether a run/agent/task finished, why one failed, or a detailed trace of
one agent's tool-by-tool journal.

## The fourth source: the work itself

The three sources below all read what agents write **about themselves**, and share one
blind spot: a finished task's `.output` is truncated to 0 bytes, so "empty and old" and
"running quietly" look identical. When the question is *"are they still alive?"* rather
than *"what did they say?"*, reach for `/bg-monitor:work [dir]` — it asks git what is
uncommitted in a tree, sorts it by last write and returns a verdict: `clean` / `working` /
`stalled` (nobody has written for a while: whoever was working there finished or died) /
`unknown` (git did not answer — never downgraded to "clean").

## The three sources (one model)

All three are read from `~/.claude/projects/…` (and, for tasks, the per-session
`tasks/*.output` under the OS temp dir). Each unit reports a state and an activity clock;
the census is always the **transcripts on disk**, never a journal's mtime.

- **Workflow runs** — grouped by `runId`. Agents inside report running / silent / done.
- **Subagent sessions** — pure Agent/Task subagents grouped by the session that spawned
  them. Done-detection comes from the parent session's `tool_result`, not a journal.
- **Background tasks** — `run_in_background` Bash commands. State (running / done / failed)
  and exit code come from the session's `task-notification` events.

An agent/task is **silent** when it has a transcript but has neither written recently nor
recorded a result — reported as silent (the output reads "sin noticias"), never silently
as done.

A recorded result is **not permanent**: an agent that was resumed keeps writing after its
result was filed, and is reported as `running` again when it wrote both recently and after
that result. Lists are ordered **newest write first**, like a log, and each row carries its
own clock — not its unit's.

## How to use it — prefer the commands

The plugin ships slash commands; use them as the primary interface. Run the one that
matches the question and print its output verbatim:

| Question | Command |
|----------|---------|
| What is live right now? (runs + subagents + running tasks) | `/bg-monitor:active` |
| Everything in disk, full historical report | `/bg-monitor:all` |
| Index of all workflow runs | `/bg-monitor:list` |
| Just the subagent sessions | `/bg-monitor:subagents` |
| Just the background Bash tasks | `/bg-monitor:tasks` |
| A flat list of every agent across runs+sessions | `/bg-monitor:agents` |
| One workflow run in detail | `/bg-monitor:run <id\|name-substr>` |
| One subagent session in detail | `/bg-monitor:session <id>` |
| One background task (command, exit, output tail) | `/bg-monitor:task <id>` |
| Deep-dive one agent's tool-by-tool journal | `/bg-monitor:agent <id-prefix\|label>` |
| Are they working or dead? What has been written? | `/bg-monitor:work [dir]` |
| The whole run's conversation, in time order | `/bg-monitor:exchanges [run]` |
| Read a transcript/`.output` by its PATH (no id) | `/bg-monitor:file <path>` |
| Which session is this `.jsonl`? | `/bg-monitor:chat <path>` |
| Salvage what a dead run already returned | `/bg-monitor:recover <journal.jsonl>` |
| Open the live web dashboard | `/bg-monitor:web` |

Picking between the overlapping ones: `:agent` is one agent end to end, `:exchanges` is
every agent of a run interleaved, `:active` is each one's last action. Use `:file` instead
of `:agent` when what you have is a path rather than an id.

The web dashboard (`/bg-monitor:web`) serves the same data at `http://127.0.0.1:8378`,
with drill-down into per-agent transcripts, refreshing every 2 s.

## Running the inspector script directly

When a command is not the right fit (scripting, a custom flag, parsing JSON), call the
inspector directly. It is **pure Python 3 stdlib** — no install. Use the portable
interpreter chain (`py -X utf8` on Windows, else `python3`, else `python`; the examples
below use `python3` for brevity):

```bash
python3 ${CLAUDE_PLUGIN_ROOT}/scripts/bg-monitor.py --markdown --all
python3 ${CLAUDE_PLUGIN_ROOT}/scripts/bg-monitor.py --json --active
python3 ${CLAUDE_PLUGIN_ROOT}/scripts/bg-monitor.py --json --tasks
python3 ${CLAUDE_PLUGIN_ROOT}/scripts/bg-monitor.py --markdown --agent <id-prefix|label>
python3 ${CLAUDE_PLUGIN_ROOT}/scripts/bg-monitor.py --markdown --work [dir]
python3 ${CLAUDE_PLUGIN_ROOT}/scripts/bg-monitor.py --markdown --exchanges [runId]
python3 ${CLAUDE_PLUGIN_ROOT}/scripts/bg-monitor.py --markdown --recover <journal.jsonl>
```

Flags: `--active` (live, the default with no flag), `--all`, `--list`, `--run <q>`,
`--subagents`, `--session <q>`, `--tasks`, `--task <q>`, `--agents`, `--agent <q>`,
`--work [dir]` (+`--idle-warn <s>`), `--exchanges [run]`, `--file <path>`, `--chat <path>`
(the last three take `--tail <n>`), `--recover <journal>` (+`--schema`, `--out <file>`);
output
modes `--markdown` and `--json` (default is the terminal view). Point it at another tree
with `--root <dir>`; override the background-task temp base with `--tmp-root <dir>`; widen
the live window with `--active-window <seconds>`.

To read a specific `runId`/session/task, pass an id **prefix** or a name/label substring —
the ids printed in the views are already truncated, so a prefix matches.

## Configuration

Per-project settings live in `.claude/bg-monitor.local.md` (gitignored). Frontmatter keys:
`port` (web, default 8378), `active_window_sec` (default 1800), `agent_silent_sec` (default
600), `tmp_root` (background-task temp base; default auto-discovered). An explicit CLI flag
always overrides the settings file, which overrides the built-in default. The web server
bakes these in at startup — restart it to pick up a change.

## Cross-platform

Everything is `os.path`-based and works on Windows and Linux. The background-task temp base
is discovered by globbing `claude-*` under the OS temp dir (never a hardcoded `/tmp` or a
POSIX-only `os.getuid()`), so `--tmp-root` and the `tmp_root` setting are the way to point
it elsewhere.
