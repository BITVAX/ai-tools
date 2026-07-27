# bg-monitor Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship `bg-monitor`, a Claude Code plugin that monitors **all** on-disk background activity — workflow runs, pure subagents, and `run_in_background` Bash tasks — as a superset of `workflow-status` that will eventually replace it.

**Architecture:** Port `workflow-status` verbatim into a new `plugins/bg-monitor/` (reusing its transcript parser, `FileCache`, activity clock, state vocabulary, renderers, SPA and 281 tests), then add two new discovery layers that follow the same pattern the ported code already uses: a per-agent/per-task transcript on disk is the census + activity clock, and the **parent session `.jsonl`** is cross-referenced only for terminal state and naming. `workflow-status` is left frozen and untouched.

**Tech Stack:** Python 3 stdlib only (no `pip`), stdlib `unittest`, `node` optional for the SPA tests, `claude plugin validate`.

## Global Constraints

- **Pure stdlib, no dependencies.** Never add an import that needs `pip`.
- **Never crash on partial/odd data.** Every reader opens with `errors="replace"` **and** catches `(OSError, ValueError)`. Guard the TYPE, not just the value (`as_number`, `isinstance(x, str)` before a filename/dict-key, per-record `try` inside every `.jsonl` loop).
- **The parent session `.jsonl` / `journal.jsonl` is never a source of truth for census or clock** — the transcript is. It answers only terminal state (`result`/`tool_result`/notification) and naming.
- **Three output modes stay in parity:** terminal (default), `--markdown`, `--json`. A reported change touches all three, and the web payloads if it changes the model dicts.
- **Windows-safe:** keep the stdout/stderr UTF-8 shim; paths via `os.path`; command files try `py -X utf8` then `python3` then `python`.
- **Scripts loaded via `spec_from_file_location`** because filenames have hyphens — renaming a script breaks `fixtures.py` and the web loader silently; update both loaders in the same step.
- **Version:** `bg-monitor` starts at `0.1.0`. Bump the minor on every phase. Keep `plugin.json`, the `VERSION` constant in the web script, and the `test_api` assertion in sync.
- **Web port:** `bg-monitor` binds **8378** (workflow-status keeps 8377). Localhost-only bind + per-request `Host` check stay.
- **Docs in Spanish** (user-facing README/command text), matching the repo.
- **Data errors are a field, not a status** (HTTP 200 + `error`); 404 only for unknown route/run; 500 only for code faults.

Every task's requirements implicitly include this section.

---

## Phase 0 — Port `workflow-status` → `bg-monitor` (rename, tests green)

Deterministic. Deliverable: a new plugin identical in behavior to `workflow-status` under the new name, on port 8378, with the ported suite green and `validate --strict` passing. Nothing under `plugins/workflow-status/` changes.

### Task 1: Copy the tree and rename the plugin identity

**Files:**
- Create: `plugins/bg-monitor/**` (copy of `plugins/workflow-status/**`)
- Modify: `plugins/bg-monitor/.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`

**Interfaces:**
- Produces: a `bg-monitor` plugin dir whose scripts are `plugins/bg-monitor/scripts/bg-monitor.py` and `bg-web.py`.

- [ ] **Step 1: Copy the tree**

```bash
cp -a plugins/workflow-status plugins/bg-monitor
git -C plugins/bg-monitor mv scripts/workflow-status.py scripts/bg-monitor.py 2>/dev/null || mv plugins/bg-monitor/scripts/workflow-status.py plugins/bg-monitor/scripts/bg-monitor.py
mv plugins/bg-monitor/scripts/workflow-web.py plugins/bg-monitor/scripts/bg-web.py
```

- [ ] **Step 2: Rewrite the two `spec_from_file_location` loaders**

The web script and `tests/fixtures.py` load the inspector by hyphenated filename. Point them at the new names.

Run to find them:
```bash
grep -rn "workflow-status.py\|workflow-web.py" plugins/bg-monitor/
```
Replace `workflow-status.py` → `bg-monitor.py` and `workflow-web.py` → `bg-web.py` in `plugins/bg-monitor/scripts/bg-web.py` and `plugins/bg-monitor/tests/fixtures.py` (and any test that references the filename).

- [ ] **Step 3: Update manifests**

`plugins/bg-monitor/.claude-plugin/plugin.json`: `name` → `bg-monitor`, `version` → `0.1.0`, keep/adjust keywords.
`.claude-plugin/marketplace.json`: add a **new** `bg-monitor` entry (source `./plugins/bg-monitor`) alongside the untouched `workflow-status` entry; description lists the commands.

- [ ] **Step 4: Point the web script at port 8378 and VERSION 0.1.0**

In `plugins/bg-monitor/scripts/bg-web.py`: `DEFAULT_PORT = 8378`, `VERSION = "0.1.0"`.
In `plugins/bg-monitor/tests/test_api.py`: update the health-version assertion to `"0.1.0"`.

- [ ] **Step 5: Run the ported suite**

Run: `python3 -m unittest discover -s plugins/bg-monitor/tests`
Expected: `OK` (same count as workflow-status, ~281; `skipped=…` only if `node` absent — verify node present so the SPA tests actually run).

- [ ] **Step 6: Validate**

Run: `claude plugin validate . --strict`
Expected: passes for both plugins.

- [ ] **Step 7: Commit**

```bash
git add plugins/bg-monitor .claude-plugin/marketplace.json
git commit -m "feat(bg-monitor): portar workflow-status al plugin nuevo (:8378, v0.1.0)"
```

### Task 2: Rename command files and internal identifiers

**Files:**
- Modify: `plugins/bg-monitor/commands/*.md`, `plugins/bg-monitor/README.md`

- [ ] **Step 1: Fix command `!` launcher lines**

Each `commands/*.md` runs the inspector via `${CLAUDE_PLUGIN_ROOT}/scripts/…`. Update the script name to `bg-monitor.py` (and `web.md` → `bg-web.py`). The command filenames (`active.md`, `list.md`, …) stay — the prefix is now `/bg-monitor:`.

Run to confirm none reference the old script name:
```bash
grep -rn "workflow-status.py\|workflow-web.py\|workflow-status:" plugins/bg-monitor/commands/
```
Expected after edits: no hits.

- [ ] **Step 2: Update README references**

`plugins/bg-monitor/README.md`: replace `workflow-status` → `bg-monitor`, `/workflow-status:` → `/bg-monitor:`, port 8377 → 8378. Keep it accurate to current (still workflow-only) behavior; the new sources land in later phases.

- [ ] **Step 3: Re-run suite + validate**

Run: `python3 -m unittest discover -s plugins/bg-monitor/tests && claude plugin validate . --strict`
Expected: green.

- [ ] **Step 4: Manual smoke of every command path**

Run each and eyeball against a real tree:
```bash
python3 plugins/bg-monitor/scripts/bg-monitor.py --markdown --all
python3 plugins/bg-monitor/scripts/bg-monitor.py --json --list
python3 plugins/bg-monitor/scripts/bg-monitor.py --markdown   # live view
python3 plugins/bg-monitor/scripts/bg-web.py --ensure && curl -s -H 'Host: 127.0.0.1:8378' http://127.0.0.1:8378/api/health && python3 plugins/bg-monitor/scripts/bg-web.py stop
```
Expected: same output shapes as workflow-status; health reports version 0.1.0 and port 8378.

- [ ] **Step 5: Commit**

```bash
git add plugins/bg-monitor
git commit -m "feat(bg-monitor): comandos /bg-monitor:* y README del plugin nuevo"
```

---

## Phase 1 — Pure subagents (grouped by session + flat list)

Deliverable: `bg-monitor` discovers pure `Agent`/`Task` subagents, grouped by session, with `running`/`silent`/`done` states, in the live view, the historical/list views, the flat agent list, `--agent`, all three output modes, and the web dashboard. Bump to `0.2.0`.

**Verified data model (from the design doc, re-confirmed):**
- Transcripts at `<root>/<cwd-encoded>/<session-id>/subagents/agent-<id>.jsonl`, **excluding** `subagents/workflows/**`. Same record format as workflow agents (ISO `timestamp`, `agentId`).
- `agent-<id>.meta.json` → `{agentType, description, toolUseId, spawnDepth}`.
- **done** ⇔ the parent session `<root>/<cwd-encoded>/<session-id>.jsonl` contains a `tool_result` whose `content[].tool_use_id == meta.toolUseId` (record `type:"user"`). The spawn is the matching `tool_use` (`id==toolUseId`, `name=="Agent"`).

### Task 3: Parent-session `tool_result` index (done-detection primitive)

**Files:**
- Modify: `plugins/bg-monitor/scripts/bg-monitor.py`
- Test: `plugins/bg-monitor/tests/test_subagents.py` (create)

**Interfaces:**
- Produces:
  - `parent_session_path(root, cwd_encoded, session_id) -> str` → `<root>/<cwd_encoded>/<session_id>.jsonl`.
  - `session_tool_results(parent_path) -> set[str]` → the set of `tool_use_id`s that have a `tool_result` in that session. Reads through `FileCache` (stamp `(mtime,size)`), opens with `errors="replace"`, catches `(OSError, ValueError)`, per-record `try`; returns `set()` if unreadable.

- [ ] **Step 1: Write the failing test**

```python
# test_subagents.py — uses fixtures.build_tree()
import fixtures
from bg_monitor import parent_session_path, session_tool_results  # loaded via importlib in fixtures

class TestToolResults(unittest.TestCase):
    def test_finished_tooluseid_is_in_the_set(self):
        root = fixtures.build_tree(self.tmp)   # extended in 4 to add a subagent session
        p = parent_session_path(root, fixtures.CWD_ENC, fixtures.SUB_SESSION)
        self.assertIn(fixtures.SUB_DONE_TOOLUSEID, session_tool_results(p))
    def test_unfinished_tooluseid_is_absent(self):
        root = fixtures.build_tree(self.tmp)
        p = parent_session_path(root, fixtures.CWD_ENC, fixtures.SUB_SESSION)
        self.assertNotIn(fixtures.SUB_RUNNING_TOOLUSEID, session_tool_results(p))
    def test_unreadable_parent_is_empty_set_not_crash(self):
        self.assertEqual(session_tool_results("/no/such.jsonl"), set())
```

- [ ] **Step 2: Run it — expect ImportError / fixture attrs missing (fails).**

Run: `python3 -m unittest test_subagents -v` (from the tests dir)
Expected: FAIL (functions/fixtures not defined). Fixtures land in 4 — for now assert the import fails.

- [ ] **Step 3: Implement `parent_session_path` + `session_tool_results`**

```python
def parent_session_path(root, cwd_encoded, session_id):
    return os.path.join(root, cwd_encoded, session_id + ".jsonl")

def _scan_tool_results(path):
    out = set()
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    d = json.loads(line)
                    msg = d.get("message")
                    content = msg.get("content") if isinstance(msg, dict) else None
                    if isinstance(content, list):
                        for c in content:
                            if isinstance(c, dict) and c.get("type") == "tool_result":
                                tid = c.get("tool_use_id")
                                if isinstance(tid, str):
                                    out.add(tid)
                except (ValueError, AttributeError, TypeError):
                    continue
    except (OSError, ValueError):
        return set()
    return out

def session_tool_results(path):
    return JSON_CACHE.get(path, "toolresults", lambda: _scan_tool_results(path))
```
(Use the existing `FileCache` API; if `get` doesn't take a producer variant, mirror `read_json_retry`'s caching call. Cached value is a read-only `set` — never mutate it downstream.)

- [ ] **Step 4: (deferred)** test passes after 4 adds the fixtures. Proceed to 4, then return and run Step 1's tests green.

- [ ] **Step 5: Commit** (with 4, since the tests depend on the fixtures)

### Task 4: Extend `build_tree()` with a subagent session

**Files:**
- Modify: `plugins/bg-monitor/tests/fixtures.py`

**Interfaces:**
- Produces (module attrs): `CWD_ENC`, `SUB_SESSION`, `SUB_DONE_TOOLUSEID`, `SUB_RUNNING_TOOLUSEID`, `SUB_SILENT_AGENT`, and agent ids for the session's subagents.

- [ ] **Step 1: Add builder code** that writes, under the existing tree:
  - `<CWD_ENC>/<SUB_SESSION>/subagents/agent-<id>.jsonl` for: one **done** agent (its `toolUseId` appears as a `tool_result` in the parent), one **running** agent (no `tool_result`, recent records), one **silent** agent (no `tool_result`, records aged past `AGENT_SILENT_SEC` via `age_files`).
  - `agent-<id>.meta.json` for each with `agentType`, `description`, `toolUseId`, `spawnDepth`.
  - `<CWD_ENC>/<SUB_SESSION>.jsonl` parent with a `tool_result` for the done agent's `toolUseId` (record `{"type":"user","message":{"content":[{"type":"tool_result","tool_use_id": ...}]}}`) and the `Agent` `tool_use` spawns.
  - A `subagents/workflows/<runId>/` alongside, to prove the discovery **excludes** it.

- [ ] **Step 2: Keep clocks pull-apart-able** — write all records, then `age_files()` the silent agent past `AGENT_SILENT_SEC`. Do not rely on equal mtimes.

- [ ] **Step 3: Run 3's tests** → green now.

Run: `python3 -m unittest test_subagents -v`
Expected: PASS.

- [ ] **Step 4: Commit**

```bash
git add plugins/bg-monitor/scripts/bg-monitor.py plugins/bg-monitor/tests/test_subagents.py plugins/bg-monitor/tests/fixtures.py
git commit -m "feat(bg-monitor): done-detection de subagentes por tool_result de la sesión padre"
```

### Task 5: Discover subagent sessions (census + states)

**Files:**
- Modify: `plugins/bg-monitor/scripts/bg-monitor.py`
- Test: `plugins/bg-monitor/tests/test_subagents.py`

**Interfaces:**
- Consumes: `session_tool_results`, `summarize_agent_transcript`, the activity clock (`_fs_activity`/`_live_activity` or their subagent analog), `live_agent_state`, `AGENT_SILENT_SEC`.
- Produces:
  - `subagent_agent_files(session_dir) -> list[str]` — the `subagents/agent-*.jsonl` **excluding** `subagents/workflows/**`.
  - `discover_subagent_sessions(root, window_sec=ACTIVE_WINDOW_SEC) -> list[dict]` — one dict per session with subagents: `{kind:"subagent-session", cwd, session, path, agents:[...], running:[...], silent:[...], done:[...], activity, elapsedS,...}`, each agent enriched via the existing `_live_agent_detail`-style read (type, duration, load, last tool, prompt/description). State via `session_tool_results` membership → `done`; else `silent`/`running` by transcript age.

- [ ] **Step 1: Write failing tests** — census counts (done/running/silent), the `workflows/` exclusion, stable order (first-timestamp then agentId), and that an agent's `description` from meta is used as its label.

```python
def test_session_census_splits_states(self):
    root = fixtures.build_tree(self.tmp)
    s = [x for x in discover_subagent_sessions(root) if x["session"] == fixtures.SUB_SESSION][0]
    self.assertEqual(len(s["done"]), 1)
    self.assertEqual(len(s["running"]), 1)
    self.assertEqual(len(s["silent"]), 1)
def test_excludes_workflow_agents(self):
    root = fixtures.build_tree(self.tmp)
    s = [x for x in discover_subagent_sessions(root) if x["session"] == fixtures.SUB_SESSION][0]
    ids = {a["agentId"] for a in s["agents"]}
    self.assertNotIn(fixtures.WF_AGENT_ID, ids)   # workflow agent not counted here
```

- [ ] **Step 2: Run — FAIL** (functions absent).

- [ ] **Step 3: Implement** `subagent_agent_files` (glob `subagents/agent-*.jsonl`, filter out any path with `os.sep+"workflows"+os.sep`) and `discover_subagent_sessions` reusing the transcript detail + activity + state helpers already ported. Reuse `live_agent_state(aid, done, det)` where `done = toolUseId in session_tool_results(parent)`.

- [ ] **Step 4: Run — PASS.**

- [ ] **Step 5: Commit** `feat(bg-monitor): censo de subagentes puros agrupado por sesión`.

### Task 6: Flat recent-agents list (cross-source)

**Files:**
- Modify: `plugins/bg-monitor/scripts/bg-monitor.py`
- Test: `plugins/bg-monitor/tests/test_subagents.py`

**Interfaces:**
- Produces: `flat_agents(root, window_sec=ACTIVE_WINDOW_SEC) -> list[dict]` — every agent from **both** live workflow runs and subagent sessions, one flat list, sorted by activity desc, each tagged with its `kind` and its unit id (`runId` or `session`).

- [ ] **Step 1: Failing test** — the flat list contains agents from both a workflow run and a subagent session in the fixture, newest-activity first, each carrying `kind`.
- [ ] **Step 2: Run — FAIL.**
- [ ] **Step 3: Implement** by unioning `discover_active()`'s agents and `discover_subagent_sessions()`'s agents, mapping each to a common shape, sorting by `live_activity_of`.
- [ ] **Step 4: Run — PASS.**
- [ ] **Step 5: Commit** `feat(bg-monitor): vista plana de agentes cruzando workflows y subagentes`.

### Task 7: CLI surface + renderers (3 modes) for subagents

**Files:**
- Modify: `plugins/bg-monitor/scripts/bg-monitor.py`, `plugins/bg-monitor/commands/` (add `subagents.md`, `agents.md`, `session.md`)
- Test: `plugins/bg-monitor/tests/test_subagents.py`, `test_agent.py`

**Interfaces:**
- Consumes: `discover_subagent_sessions`, `flat_agents`.
- Produces: dispatcher flags `--subagents`, `--agents` (flat), `--session <id>`; each in text / `--markdown` / `--json`. `--agent <q>` extended to also search subagent transcripts (add subagent census to `find_agent_hits`, keep dropping a `runId`'s final record when live).

- [ ] **Step 1: Failing tests** driving `main()` in-process (`run_cli()`): `--json --subagents` returns the session with its agent states; `--agent <subagent-id-prefix>` finds a **pure subagent** (previously impossible); `--markdown --subagents` prints a table row per session. Assert `--subagents` alone doesn't fall through to the live view (the dispatcher-condition bug class from workflow-status).
- [ ] **Step 2: Run — FAIL.**
- [ ] **Step 3: Implement** the flags, the three render paths (parity), extend `find_agent_hits`, and add the three command `.md` files (thin wrappers, print verbatim). Never exit non-zero on "not found".
- [ ] **Step 4: Run — PASS**, plus full suite + `validate --strict`.
- [ ] **Step 5: Commit** `feat(bg-monitor): comandos :subagents/:agents/:session y --agent sobre subagentes`.

### Task 8: Live view includes subagent sessions

**Files:**
- Modify: `plugins/bg-monitor/scripts/bg-monitor.py`
- Test: `plugins/bg-monitor/tests/test_activity.py` (or test_subagents)

**Interfaces:**
- Produces: the default/`--active` view merges live workflow runs **and** live subagent sessions (activity within `ACTIVE_WINDOW_SEC`, no obvious "done" closing). Read activity through the accessors only; `None` clock → dash.

- [ ] **Step 1: Failing test** — with a live subagent session in the fixture, the active view lists it; with all its agents `done`/aged out, it doesn't.
- [ ] **Step 2: Run — FAIL. Step 3: Implement the merge. Step 4: PASS.**
- [ ] **Step 5: Commit** `feat(bg-monitor): la vista viva incluye sesiones de subagentes`.

### Task 9: Web dashboard — subagent section + API

**Files:**
- Modify: `plugins/bg-monitor/scripts/bg-web.py` (endpoints + `PAGE`)
- Test: `plugins/bg-monitor/tests/test_api.py`, `test_page.py`

**Interfaces:**
- Consumes: `discover_subagent_sessions`, `flat_agents`, `run_to_dict`-style serializers.
- Produces:
  - `/api/index` gains `subagentSessions:[...]` and `flatAgents:[...]` (index card shape: kind, id/label, running/silent/done counts, `lastActivityS`, `elapsedS`).
  - `/api/run/<id>` serves a subagent **session** payload too (same shape, `kind:"subagent-session"`), so `#/run/<id>` renders it. `/api/run/<id>/agent/<aid>` already serves any transcript — extend the lookup to find subagent transcripts.
  - `PAGE`: `vDash` renders a **Subagentes** section and a **Agentes (plano)** section; `vRun` renders a session; existing routes unchanged. Version bump surfaced by `/api/health`.

- [ ] **Step 1: Failing tests** — `test_api`: index carries a subagent session and a flat-agents array; a subagent session is fetchable at `/api/run/<session>`; a subagent agent transcript at `/api/run/<session>/agent/<aid>` is 200 with events (or `error` field if the fixture agent is the broken one). `test_page` (node): `vDash` emits the two new sections well-formed; the highlighter/escaping invariants hold.
- [ ] **Step 2: Run — FAIL.**
- [ ] **Step 3: Implement** the endpoints (reuse the inspector; **do not** re-parse in the web except `parse_transcript_full`), then the `PAGE` sections. Keep host-check, localhost bind, data-errors-as-field, blob clipping.
- [ ] **Step 4: Run — PASS** (with `node`), full suite, `validate --strict`.
- [ ] **Step 5: Bump to 0.2.0** in `plugin.json`, `VERSION`, `test_api` assertion. Run suite.
- [ ] **Step 6: Commit** `feat(bg-monitor): dashboard web con subagentes + flat, v0.2.0`.

---

## Phase 2 — Background tasks (`run_in_background` Bash)

Deliverable: `bg-monitor` lists background Bash tasks with `running`/`done`/`failed` state, command and exit code, in the live view, `:tasks`, the flat list, all three modes, and the web dashboard. Bump to `0.3.0`.

**Verified data model (re-confirmed above):**
- `.output` files at `TMP_ROOT/<cwd-encoded>/<session-id>/tasks/<taskid>.output` (raw stdout+stderr, **no sidecar**). `TMP_ROOT` defaults to `/tmp/claude-<uid>` — discover the uid dir from the running user (`/tmp/claude-<os.getuid()>` on POSIX); allow `--tmp-root` override for tests.
- Enrichment from the parent session `.jsonl`:
  - **command**: find the `tool_result` whose text contains `Command running in background with ID: <taskid>` → its `tool_use_id` → the `Bash` `tool_use` with that `id` → `input.command`, `input.run_in_background`.
  - **status/exit**: records `type:"queue-operation"` whose `content` string contains `<task-notification>` with a matching `<task-id><taskid></task-id>` and `<status>completed|failed</status>` (parse exit code from the same text if present).

### Task 10: Investigation — nail the notification text format

**Files:**
- Create: `plugins/bg-monitor/tests/data/README-task-format.md` (a short note recording the exact strings observed)

- [ ] **Step 1:** On a real tree, dump 3–5 `queue-operation` records and the `Command running in background with ID:` tool_result verbatim:

```bash
python3 - <<'PY'
import json, glob, os
# find a session jsonl with a tasks/ dir, print the launch tool_result text and every task-notification block
PY
```

- [ ] **Step 2:** Record verbatim in the README: the exact launch-text prefix, the `<task-notification>` tag names actually present (`<task-id>`, `<status>`, exit field), and the status vocabulary (`completed`/`failed`/others). This file is the spec the parser tests assert against.
- [ ] **Step 3: Commit** `test(bg-monitor): formato real de las task-notifications`.

### Task 11: Parent-session task index (command + status)

**Files:**
- Modify: `plugins/bg-monitor/scripts/bg-monitor.py`
- Test: `plugins/bg-monitor/tests/test_tasks.py` (create), `fixtures.py`

**Interfaces:**
- Produces: `session_task_info(parent_path) -> dict[str, dict]` — `taskid -> {command, run_in_background, status, exit}` (any field `None` when absent). Cached via `FileCache`; `errors="replace"`; `(OSError, ValueError)` → `{}`; per-record `try`. Uses the two mechanisms from 10, matched by exact strings recorded there.

- [ ] **Step 1:** Extend `fixtures.build_tree()`: a `TMP_ROOT/<CWD_ENC>/<TASK_SESSION>/tasks/` with a **done** task (`.output` + a `completed` notification and its launch tool_result/command in the parent), a **failed** task (`failed`/nonzero exit), and a **running** task (`.output`, no notification). Add module attrs `TASK_SESSION`, `TASK_DONE_ID`, `TASK_FAILED_ID`, `TASK_RUNNING_ID`, `TASK_DONE_CMD`.
- [ ] **Step 2: Failing tests** — `session_task_info` returns command+`completed` for the done task, `failed`+exit for the failed one, and `{status:None}`-ish for the running one; unreadable parent → `{}`.
- [ ] **Step 3: Run — FAIL. Step 4: Implement. Step 5: Run — PASS.**
- [ ] **Step 6: Commit** `feat(bg-monitor): índice de tareas background desde la sesión padre`.

### Task 12: Discover background tasks

**Files:**
- Modify: `plugins/bg-monitor/scripts/bg-monitor.py`
- Test: `plugins/bg-monitor/tests/test_tasks.py`

**Interfaces:**
- Produces: `discover_bg_tasks(tmp_root, projects_root, window_sec=ACTIVE_WINDOW_SEC) -> list[dict]` — one dict per `.output`: `{kind:"task", taskid, cwd, session, path, sizeBytes, activity(mtime through the future-clock guard), command, status, exit, state}`. `state`: `failed` (notification failed / exit≠0), `done` (completed), else `running`; activity via the same accessor discipline (mtime, future clocks dropped). Tail of output read lazily/clipped, not in discovery.

- [ ] **Step 1: Failing tests** — three tasks discovered with correct states/commands; a task whose parent session is missing still appears (id + mtime, `status:None`, `state:"running"`), never crashes.
- [ ] **Step 2: Run — FAIL. Step 3: Implement. Step 4: PASS.**
- [ ] **Step 5:** Add tasks to `flat_agents` (rename to `flat_items` or keep and add a sibling `flat_items` unioning agents+tasks — pick one, update 6 callers). Test the flat list now includes tasks.
- [ ] **Step 6: Commit** `feat(bg-monitor): discovery de tareas background`.

### Task 13: CLI `:tasks` + `:task <id>` + live view + 3 modes

**Files:**
- Modify: `plugins/bg-monitor/scripts/bg-monitor.py`, `commands/tasks.md`, `commands/task.md`
- Test: `plugins/bg-monitor/tests/test_tasks.py`

**Interfaces:**
- Produces: flags `--tasks`, `--task <id>` (text/markdown/json), `--task` showing command + state + exit + clipped output tail; live view includes running tasks; historical/`--all` includes finished tasks.

- [ ] **Step 1: Failing tests** — `--json --tasks` lists all three; `--task <id-prefix>` shows the done task's command+exit and a tail of its output; `--tasks` alone doesn't fall through to the live view; live view lists only the running task.
- [ ] **Step 2: Run — FAIL. Step 3: Implement + two command files (verbatim print). Step 4: PASS + full suite + validate.**
- [ ] **Step 5: Commit** `feat(bg-monitor): comandos :tasks/:task y tareas en la vista viva`.

### Task 14: Web dashboard — tasks section

**Files:**
- Modify: `plugins/bg-monitor/scripts/bg-web.py` (endpoints + `PAGE`)
- Test: `plugins/bg-monitor/tests/test_api.py`, `test_page.py`

**Interfaces:**
- Produces: `/api/index` gains `tasks:[...]`; `/api/run/<taskid>` (or `/api/task/<id>`) serves a task payload (command, state, exit, output tail, `?full=1` unclipped); `PAGE` `vDash` renders a **Tareas** section and a task detail view. Errors-as-field; clipping via `MAX_BLOB`.

- [ ] **Step 1: Failing tests** — index carries the three tasks with states; task detail endpoint returns command+exit+clipped tail and `?full=1` unclips; page renders the Tareas section well-formed (node).
- [ ] **Step 2: Run — FAIL. Step 3: Implement (reuse inspector; new `parse_task_output` tail reader cached like transcripts). Step 4: PASS (node) + full suite + validate.**
- [ ] **Step 5: Bump to 0.3.0** across `plugin.json`/`VERSION`/`test_api`. Run suite.
- [ ] **Step 6: Commit** `feat(bg-monitor): dashboard con tareas background, v0.3.0`.

---

## Phase 3 — Docs + deprecation note

### Task 15: bg-monitor CLAUDE.md/README + marketplace description

**Files:**
- Create/Modify: `plugins/bg-monitor/README.md`, root `CLAUDE.md` (add a bg-monitor section describing the three sources and that it supersedes workflow-status), `.claude-plugin/marketplace.json` (bg-monitor description lists all commands).

- [ ] **Step 1:** Write the docs (Spanish, user-facing) covering the three sources, the two visions, the commands, port 8378, and the empirical-layout caveat. Note `workflow-status` is frozen and slated for removal once bg-monitor has parity+extras (leave the removal itself to Nacho).
- [ ] **Step 2:** `claude plugin validate . --strict` + full suite.
- [ ] **Step 3: Commit** `docs(bg-monitor): las tres fuentes, comandos y el reemplazo de workflow-status`.

---

## Self-Review (author checklist — done)

- **Spec coverage:** three sources → Phases 0/1/2; both visions → 5+6 (grouped+flat) reused for tasks in 12; web superset → 9+14; read-only scope → no kill task in plan (phase 4 explicitly out); rename/replace → Phase 0 + 15; ports → Global Constraints + 1.
- **Placeholder scan:** the two investigation tasks (10, and the deferred fixture in 3→4) are *deliberate* empirical steps that produce concrete artifacts, not "TODO"s; all code steps carry real signatures/logic. No "add error handling" hand-waves — the defensive contract is in Global Constraints and each reader spells out `errors="replace"` + `except (OSError, ValueError)`.
- **Type consistency:** `session_tool_results`/`session_task_info` return `set`/`dict`; `discover_subagent_sessions`/`discover_bg_tasks` return `list[dict]` with a `kind` tag; `flat_*` unions them; done-detection is `toolUseId in session_tool_results(parent)` throughout. The flat-list function name is decided in 12 (unify on one) — callers updated there.

---

## Phase 2b/3 additions (user-requested mid-run: plugin-settings + skill)

### Task 16: plugin-settings — `.claude/bg-monitor.local.md`

**Files:**
- Modify: `plugins/bg-monitor/scripts/bg-monitor.py` (add `load_settings()`, wire defaults), `plugins/bg-monitor/scripts/bg-web.py` (port/window from settings), `.gitignore` (repo root), `plugins/bg-monitor/README.md`
- Test: `plugins/bg-monitor/tests/test_settings.py` (create)

**Interfaces:**
- Produces: `load_settings(cwd=None) -> dict` — reads `<cwd or os.getcwd()>/.claude/bg-monitor.local.md`, parses its YAML frontmatter with a tiny **pure-stdlib** line parser (NO `import yaml`), returns `{port, active_window_sec, agent_silent_sec, tmp_root}` with any missing/malformed field falling back to the built-in default (`DEFAULT_PORT` 8378 / `ACTIVE_WINDOW_SEC` 1800 / `AGENT_SILENT_SEC` 600 / `None`). Never raises (missing file → all defaults; unreadable/odd → defaults + keep going). `tmp_root` with `..` path-traversal is rejected (fall back to default).

**Precedence (hard rule):** explicit CLI arg > settings file value > built-in default. The CLI flags (`--active-window`, `--tmp-root`, and a new `--port` passthrough on the web) keep working and OVERRIDE the settings file; the settings file only supplies the default when the flag is absent.

- [ ] **Step 1 (TDD):** write `test_settings.py` FIRST: file absent → all defaults; a well-formed file sets each field; a malformed/partial file → defaults for the bad fields, good ones honored; `tmp_root: ../evil` → rejected to default; precedence: an explicit arg beats the file. Run → FAIL.
- [ ] **Step 2:** implement `load_settings()` (tiny frontmatter parser: read lines between the first two `---`, split on first `:`, strip quotes, coerce ints where expected, ignore unknown keys). `encoding="utf-8", errors="replace"`, `except (OSError, ValueError)` → defaults.
- [ ] **Step 3:** wire it: the default/live view + subagent discovery read `active_window_sec`/`agent_silent_sec` from settings when no CLI override; `discover_bg_tasks` uses `tmp_root` from settings when no `--tmp-root`; `bg-web.py` binds `port` from settings when no `--port`. Keep CLI overrides winning.
- [ ] **Step 4:** add `.claude/*.local.md` to the repo-root `.gitignore`.
- [ ] **Step 5:** README: document the settings file with a template + note the web server must be restarted to pick up a port change. Spanish.
- [ ] **Step 6:** full suite green + `claude plugin validate . --strict`. Commit `feat(bg-monitor): settings configurables via .claude/bg-monitor.local.md`.

### Task 17: skill — auto-invoke the monitor

**Files:**
- Create: `plugins/bg-monitor/skills/bg-monitor/SKILL.md`
- Modify: `plugins/bg-monitor/README.md` (mention the skill)

- [ ] **Step 1:** create `skills/bg-monitor/SKILL.md`. Frontmatter (third person, concrete trigger phrases in ES+EN): name `bg-monitor`; description e.g. *"This skill should be used when the user asks '¿qué hay corriendo en background?', '¿qué agentes están activos?', 'muéstrame las tareas en background', 'is my workflow still running', 'what agents are active', 'check background activity', or wants to inspect Claude Code's on-disk background activity."*
- [ ] **Step 2:** body in IMPERATIVE form, lean (~800-1500 words): the three sources (workflow runs, pure subagents, background Bash tasks), the two visions (grouped + flat), which command to reach for (`/bg-monitor:active` live, `:subagents`, `:tasks`, `:agents`, `:run`/`:session`/`:task`, `:agent <id>`, `:web`), and how to run the inspector script directly (`python3 ${CLAUDE_PLUGIN_ROOT}/scripts/bg-monitor.py --markdown --all` etc., with the `py -X utf8`→`python3`→`python` portability note). Point to the commands as the primary interface. No second person.
- [ ] **Step 3:** `claude plugin validate . --strict` passes (skill auto-discovered). Optionally dispatch the `plugin-dev:skill-reviewer` agent and address its notes.
- [ ] **Step 4:** README: one line that bg-monitor ships a skill so Claude auto-invokes it. Commit `feat(bg-monitor): skill para auto-invocar el monitor`.
