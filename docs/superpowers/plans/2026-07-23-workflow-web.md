# workflow-web Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Servidor web local (un fichero, stdlib) que muestra los workflows del Workflow tool de Claude Code — runs vivos e históricos, fases, agentes y todos sus mensajes — con refresco en vivo.

**Architecture:** `workflow-web.py` importa `workflow-status.py` (mismo dir) como módulo para todo el parsing existente; añade `parse_transcript_full` (transcript mensaje a mensaje), una cache por mtime, 4 endpoints JSON y una SPA embebida (vanilla JS, hash-routing, polling 2 s). Un comando de plugin `/workflow-status:web` lo arranca/para.

**Tech Stack:** Python ≥3.8 stdlib únicamente (`http.server`, `importlib`, `urllib`). HTML/CSS/JS vanilla embebido. Tests con `unittest` (corren también bajo pytest).

**Spec:** `docs/superpowers/specs/2026-07-23-workflow-web-design.md`

## Global Constraints

- Repo `BITVAX/ai-tools` = **git-de-producción**: PROHIBIDO `git commit`/`git push` durante las tareas. Commit ÚNICO al final (Task 9) tras verificación UI y con OK explícito de Nacho. Las tareas terminan con la suite verde, no con commit.
- Python ≥3.8 compatible (el system python3 es 3.8): nada de `match`, `X | Y` en tipos, `dict |`.
- Cero dependencias pip. Ni en servidor ni en tests.
- NO modificar `workflow-status.py`.
- Bind `127.0.0.1`, puerto por defecto `8377`, truncado de blobs `MAX_BLOB = 8192` bytes, ventana de actividad viva `ACTIVE_WINDOW_SEC` (1800) reutilizada del módulo importado.
- Respuestas API siempre `Cache-Control: no-store`. Errores de datos → campo `error` con HTTP 200; 404 solo para rutas/ids inexistentes.
- Sin ANSI colors en output de scripts.
- Comando para correr la suite (siempre el mismo):
  `cd /home/nacho/.claude/plugins/marketplaces/bitvax-ai && python3 -m unittest discover -s plugins/workflow-status/tests -p 'test_*.py' -v`

## File Structure

```text
plugins/workflow-status/
├── scripts/
│   ├── workflow-status.py      (existe — NO tocar)
│   └── workflow-web.py         (NUEVO — servidor + API + SPA, un fichero)
├── commands/
│   └── web.md                  (NUEVO — /workflow-status:web)
├── tests/                      (NUEVO)
│   ├── fixtures.py             (árbol projects/ sintético + helpers servidor)
│   ├── test_transcript.py      (parse_transcript_full + cache)
│   └── test_api.py             (endpoints)
├── README.md                   (Modify — sección del comando web)
└── .claude-plugin/plugin.json  (Modify — version 0.3.0 → 0.4.0)
```

---

### Task 1: Esqueleto del servidor + fixtures + `/api/health`

**Files:**
- Create: `plugins/workflow-status/scripts/workflow-web.py`
- Create: `plugins/workflow-status/tests/fixtures.py`
- Test: `plugins/workflow-status/tests/test_api.py`

**Interfaces:**
- Consumes: `workflow-status.py` (mismo dir): `read_json_retry`, `parse_ts`, `discover`, `discover_active`, `run_to_dict`, `agent_transcript_path`, `DEFAULT_ROOT`, `ACTIVE_WINDOW_SEC`.
- Produces: módulo `workflow-web.py` con `ws` (módulo importado), `VERSION = "0.4.0"`, `DEFAULT_PORT = 8377`, `MAX_BLOB = 8192`, `ApiHandler` (class attrs `root`, `window`), `make_server(root, port=DEFAULT_PORT, window=ws.ACTIVE_WINDOW_SEC) -> ThreadingHTTPServer`, `main()`. Fixtures: `build_tree(root) -> root`, `load_web() -> module`, `start_server(web, root) -> (srv, base_url)`, `get_json(base, path) -> dict`, `transcript_lines(agent_id, n_tools=2, big_output=False) -> str`.

- [ ] **Step 1: Escribir fixtures compartidos**

`plugins/workflow-status/tests/fixtures.py`:

```python
"""Fixtures: árbol ~/.claude/projects sintético + helpers de servidor."""
import importlib.util
import json
import os
import threading
import urllib.request

_HERE = os.path.dirname(os.path.abspath(__file__))
WEB_PATH = os.path.join(_HERE, "..", "scripts", "workflow-web.py")
_web = None


def load_web():
    """Carga workflow-web.py (nombre con guion) una sola vez."""
    global _web
    if _web is None:
        spec = importlib.util.spec_from_file_location("workflow_web", WEB_PATH)
        _web = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_web)
    return _web


def _w(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def _wj(path, obj):
    _w(path, json.dumps(obj, ensure_ascii=False))


def jl(*objs):
    return "".join(json.dumps(o, ensure_ascii=False) + "\n" for o in objs)


TS = "2026-07-23T10:00:{:02d}.000Z"


def transcript_lines(agent_id, n_tools=2, big_output=False):
    """Transcript .jsonl realista: prompt, tool_use/tool_result x n, texto final."""
    recs = [{"type": "user", "agentId": agent_id,
             "message": {"role": "user",
                         "content": "ROLE: buscador de campos\nBusca X"},
             "timestamp": TS.format(0)}]
    for i in range(n_tools):
        recs.append({"type": "assistant", "agentId": agent_id,
                     "message": {"usage": {"output_tokens": 100},
                                 "content": [{"type": "tool_use", "id": "tu%d" % i,
                                              "name": "Read" if i % 2 else "Grep",
                                              "input": {"file_path": "/tmp/f%d.py" % i}}]},
                     "timestamp": TS.format(1 + i * 2)})
        out = ("x" * 20000) if (big_output and i == 0) else "contenido %d" % i
        recs.append({"type": "user", "agentId": agent_id,
                     "message": {"role": "user",
                                 "content": [{"type": "tool_result",
                                              "tool_use_id": "tu%d" % i,
                                              "content": [{"type": "text",
                                                           "text": out}]}]},
                     "timestamp": TS.format(2 + i * 2)})
    recs.append({"type": "assistant", "agentId": agent_id,
                 "message": {"usage": {"output_tokens": 50},
                             "content": [{"type": "text",
                                          "text": "Conclusión final."}]},
                 "timestamp": TS.format(20)})
    return jl(*recs)


def build_tree(root):
    """Crea bajo root: run TERMINADO (wf_final01), run VIVO (wf_live01),
    transcript corrupto (agent-abroken) y agente sin transcript (afinal2)."""
    proj = os.path.join(root, "-home-user-proj")

    # --- run terminado: journal final + 1 transcript ---
    sa = os.path.join(proj, "sess-aaa")
    _wj(os.path.join(sa, "workflows", "wf_final01.json"), {
        "runId": "wf_final01", "workflowName": "review-changes",
        "status": "completed", "startTime": 1753253000000,
        "durationMs": 300000, "agentCount": 2, "totalTokens": 5000,
        "totalToolCalls": 12, "taskId": "task_1",
        "defaultModel": "claude-fable-5", "summary": "review",
        "logs": ["empezando", "2 findings"],
        "phases": [{"title": "Review", "detail": "por dimensión"},
                   {"title": "Verify", "detail": "adversarial"}],
        "workflowProgress": [
            {"type": "workflow_phase", "index": 1, "title": "Review"},
            {"type": "workflow_phase", "index": 2, "title": "Verify"},
            {"type": "workflow_agent", "index": 1, "agentId": "afinal1",
             "label": "review:bugs", "state": "completed", "phaseIndex": 1,
             "phaseTitle": "Review", "tokens": 3000, "toolCalls": 8,
             "model": "claude-fable-5", "lastToolName": "Read",
             "lastToolSummary": "/x.py", "resultPreview": "2 bugs",
             "promptPreview": "Busca bugs", "startedAt": 1753253000000},
            {"type": "workflow_agent", "index": 2, "agentId": "afinal2",
             "label": "verify:1", "state": "completed", "phaseIndex": 2,
             "phaseTitle": "Verify", "tokens": 2000, "toolCalls": 4,
             "model": "claude-fable-5", "lastToolName": "Grep",
             "lastToolSummary": "def foo", "resultPreview": "CONFIRMED",
             "promptPreview": "Verifica", "startedAt": 1753253100000}],
        "result": {"confirmed": 1}})
    _w(os.path.join(sa, "subagents", "workflows", "wf_final01",
                    "agent-afinal1.jsonl"), transcript_lines("afinal1"))
    _wj(os.path.join(sa, "subagents", "workflows", "wf_final01",
                     "agent-afinal1.meta.json"), {"agentType": "workflow"})
    # afinal2 a propósito SIN transcript (borde "sin transcript en disco")

    # --- run vivo: journal.jsonl sin journal final ---
    sb = os.path.join(proj, "sess-bbb")
    d = os.path.join(sb, "subagents", "workflows", "wf_live01")
    _w(os.path.join(d, "journal.jsonl"), jl(
        {"type": "started", "key": "k1", "agentId": "alive1"},
        {"type": "started", "key": "k2", "agentId": "alive2"},
        {"type": "result", "key": "k1", "agentId": "alive1",
         "result": {"summary": "área analizada"}}))
    _w(os.path.join(d, "agent-alive1.jsonl"), transcript_lines("alive1"))
    _wj(os.path.join(d, "agent-alive1.meta.json"), {"agentType": "Explore"})
    _w(os.path.join(d, "agent-alive2.jsonl"),
       transcript_lines("alive2", n_tools=1, big_output=True))
    _wj(os.path.join(d, "agent-alive2.meta.json"),
        {"agentType": "general-purpose"})
    _w(os.path.join(sb, "workflows", "scripts", "wf-x-wf_live01.js"),
       "export const meta = { name: 'live-audit', description: 'x',"
       " phases: [ { title: 'Scan' }, { title: 'Fix' } ] }\n")

    # --- transcript corrupto (0 registros válidos) ---
    _w(os.path.join(d, "agent-abroken.jsonl"), "{esto no es json\n")
    return root


def start_server(web, root):
    """Servidor real en puerto efímero (0) en un thread daemon."""
    srv = web.make_server(root, port=0)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    return srv, "http://127.0.0.1:%d" % srv.server_address[1]


def get_json(base, path):
    with urllib.request.urlopen(base + path, timeout=5) as r:
        return json.loads(r.read().decode("utf-8"))
```

- [ ] **Step 2: Escribir el test que falla (health)**

`plugins/workflow-status/tests/test_api.py`:

```python
"""Tests de los endpoints HTTP de workflow-web."""
import tempfile
import unittest

import fixtures


class ApiTestCase(unittest.TestCase):
    """Base: árbol sintético + servidor efímero por test."""

    def setUp(self):
        self.web = fixtures.load_web()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = fixtures.build_tree(self.tmp.name)
        self.srv, self.base = fixtures.start_server(self.web, self.root)

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()

    def get(self, path):
        return fixtures.get_json(self.base, path)


class TestHealth(ApiTestCase):
    def test_health(self):
        h = self.get("/api/health")
        self.assertTrue(h["ok"])
        self.assertEqual(h["version"], "0.4.0")
        self.assertEqual(h["root"], self.root)
```

- [ ] **Step 3: Verificar que falla**

Run: `cd /home/nacho/.claude/plugins/marketplaces/bitvax-ai && python3 -m unittest discover -s plugins/workflow-status/tests -p 'test_*.py' -v`
Expected: ERROR — `FileNotFoundError` al cargar `workflow-web.py` (no existe).

- [ ] **Step 4: Implementación mínima del servidor**

`plugins/workflow-status/scripts/workflow-web.py`:

```python
#!/usr/bin/env python3
"""workflow-web.py — monitor web local de los workflows del Workflow tool.

Sirve en 127.0.0.1 una SPA + API JSON sobre los mismos datos que
workflow-status.py (que importa como módulo — ahí vive todo el parsing).

Uso:
  workflow-web.py                    # sirve en foreground (Ctrl-C para parar)
  workflow-web.py --ensure           # arranca en background si no corre ya
  workflow-web.py --stop | stop      # para el servidor
  workflow-web.py --port N --root D  # puerto / raíz de datos alternativos
"""
import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "0.4.0"
DEFAULT_PORT = 8377
MAX_BLOB = 8192  # bytes máx. de un input/output de tool en la API (spec: 8 KB)
HERE = os.path.dirname(os.path.abspath(__file__))


def _load_ws():
    spec = importlib.util.spec_from_file_location(
        "workflow_status", os.path.join(HERE, "workflow-status.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ws = _load_ws()


class ApiHandler(BaseHTTPRequestHandler):
    root = ws.DEFAULT_ROOT
    window = ws.ACTIVE_WINDOW_SEC
    server_version = "workflow-web/" + VERSION

    def log_message(self, fmt, *args):  # sin ruido en stdout
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path, _, query = self.path.partition("?")
        qs = urllib.parse.parse_qs(query)
        full = qs.get("full", ["0"])[0] in ("1", "true")
        del full  # se usa a partir de la Task 5
        if path == "/api/health":
            return self._json({"ok": True, "version": VERSION,
                               "root": self.root})
        return self._json({"error": "ruta desconocida: %s" % path}, 404)


def make_server(root, port=DEFAULT_PORT, window=ws.ACTIVE_WINDOW_SEC):
    handler = type("Handler", (ApiHandler,),
                   {"root": root, "window": window})
    return ThreadingHTTPServer(("127.0.0.1", port), handler)


def main():
    ap = argparse.ArgumentParser(
        description="Monitor web de los workflows de Claude Code.")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--root", default=ws.DEFAULT_ROOT,
                    help="dir de proyectos (def: ~/.claude/projects)")
    ap.add_argument("--active-window", type=int,
                    default=ws.ACTIVE_WINDOW_SEC, dest="active_window")
    args = ap.parse_args()
    srv = make_server(args.root, args.port, args.active_window)
    print("workflow-web escuchando en http://127.0.0.1:%d" % args.port)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
```

- [ ] **Step 5: Verificar que pasa**

Run: `cd /home/nacho/.claude/plugins/marketplaces/bitvax-ai && python3 -m unittest discover -s plugins/workflow-status/tests -p 'test_*.py' -v`
Expected: `test_health ... ok` — 1 test, OK.

---

### Task 2: `parse_transcript_full` + `TranscriptCache`

**Files:**
- Modify: `plugins/workflow-status/scripts/workflow-web.py` (añadir tras `ws = _load_ws()`)
- Test: `plugins/workflow-status/tests/test_transcript.py`

**Interfaces:**
- Produces: `parse_transcript_full(path, full=False) -> dict` con claves `agentType, prompt, outTokens, firstTs, lastTs, events, error`. Cada evento: `{i, ts, kind, tool, inputSummary, inputJson, output, text, truncated}` donde `kind ∈ prompt|assistant_text|tool_use|tool_result` (claves no aplicables = None). `_clip(s) -> (s, truncated)`. `TranscriptCache` con `.get(path, full=False)`; instancia global `CACHE`.

- [ ] **Step 1: Test que falla**

`plugins/workflow-status/tests/test_transcript.py`:

```python
"""Tests de parse_transcript_full y TranscriptCache."""
import os
import tempfile
import unittest

import fixtures


class TestParseTranscript(unittest.TestCase):
    def setUp(self):
        self.web = fixtures.load_web()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = fixtures.build_tree(self.tmp.name)
        self.live = os.path.join(self.root, "-home-user-proj", "sess-bbb",
                                 "subagents", "workflows", "wf_live01")

    def tearDown(self):
        self.tmp.cleanup()

    def test_event_order_and_kinds(self):
        t = self.web.parse_transcript_full(
            os.path.join(self.live, "agent-alive1.jsonl"))
        self.assertIsNone(t["error"])
        kinds = [e["kind"] for e in t["events"]]
        self.assertEqual(kinds, ["prompt", "tool_use", "tool_result",
                                 "tool_use", "tool_result",
                                 "assistant_text"])
        self.assertEqual(t["agentType"], "Explore")
        self.assertEqual(t["outTokens"], 250)          # 100+100+50
        self.assertTrue(t["prompt"].startswith("ROLE:"))
        self.assertEqual(t["events"][1]["tool"], "Grep")
        self.assertEqual(t["events"][2]["tool"], "Grep")   # via tool_use_id
        self.assertEqual(t["events"][-1]["text"], "Conclusión final.")
        self.assertTrue(all(e["ts"] for e in t["events"]))

    def test_truncation_and_full(self):
        p = os.path.join(self.live, "agent-alive2.jsonl")
        t = self.web.parse_transcript_full(p)
        big = [e for e in t["events"] if e["kind"] == "tool_result"][0]
        self.assertTrue(big["truncated"])
        self.assertEqual(len(big["output"]), self.web.MAX_BLOB)
        t2 = self.web.parse_transcript_full(p, full=True)
        big2 = [e for e in t2["events"] if e["kind"] == "tool_result"][0]
        self.assertFalse(big2["truncated"])
        self.assertEqual(len(big2["output"]), 20000)

    def test_missing_and_corrupt(self):
        t = self.web.parse_transcript_full(
            os.path.join(self.live, "agent-nope.jsonl"))
        self.assertIn("sin transcript", t["error"])
        t = self.web.parse_transcript_full(
            os.path.join(self.live, "agent-abroken.jsonl"))
        self.assertIn("ilegible", t["error"])
        self.assertEqual(t["events"], [])

    def test_cache_by_mtime(self):
        cache = self.web.TranscriptCache()
        p = os.path.join(self.live, "agent-alive1.jsonl")
        a = cache.get(p)
        self.assertIs(a, cache.get(p))                 # hit: mismo objeto
        st = os.stat(p)
        os.utime(p, (st.st_atime, st.st_mtime + 5))    # tocar mtime
        self.assertIsNot(a, cache.get(p))              # miss: re-parsea
```

- [ ] **Step 2: Verificar que falla**

Run: la suite (comando de Global Constraints).
Expected: 4 ERROR — `AttributeError: ... has no attribute 'parse_transcript_full'`.

- [ ] **Step 3: Implementar**

Añadir a `workflow-web.py` justo después de `ws = _load_ws()`:

```python
def _clip(s):
    """(texto, truncated) — recorta a MAX_BLOB caracteres."""
    if s is None:
        return None, False
    if len(s) > MAX_BLOB:
        return s[:MAX_BLOB], True
    return s, False


def _result_text(block):
    """Texto plano del content de un tool_result (str o lista de blocks)."""
    c = block.get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return "\n".join(b.get("text", "") for b in c
                         if isinstance(b, dict) and b.get("type") == "text")
    return ""


def parse_transcript_full(path, full=False):
    """Transcript completo, mensaje a mensaje. Nunca lanza: error va en campo.

    Eventos (orden de aparición): prompt | tool_use | tool_result |
    assistant_text. inputs/outputs se recortan a MAX_BLOB salvo full=True.
    """
    out = {"agentType": None, "prompt": None, "outTokens": 0,
           "firstTs": None, "lastTs": None, "events": [], "error": None}
    if not path or not os.path.exists(path):
        out["error"] = "sin transcript en disco"
        return out
    meta = path[:-6] + ".meta.json" if path.endswith(".jsonl") else None
    if meta and os.path.exists(meta):
        m = ws.read_json_retry(meta)
        if isinstance(m, dict):
            out["agentType"] = m.get("agentType")
    tool_names = {}  # tool_use_id -> nombre, para etiquetar tool_results
    valid = 0

    def ev(**kw):
        base = {"i": len(out["events"]), "ts": None, "kind": None,
                "tool": None, "inputSummary": None, "inputJson": None,
                "output": None, "text": None, "truncated": False}
        base.update(kw)
        out["events"].append(base)

    try:
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                valid += 1
                ts = rec.get("timestamp")
                tse = ws.parse_ts(ts)
                if tse is not None:
                    if out["firstTs"] is None:
                        out["firstTs"] = tse
                    out["lastTs"] = tse
                rtype = rec.get("type")
                msg = rec.get("message") or {}
                content = msg.get("content")
                if rtype == "user":
                    if isinstance(content, str):
                        if out["prompt"] is None:
                            out["prompt"] = content
                            txt, tr = (content, False) if full else _clip(content)
                            ev(ts=ts, kind="prompt", text=txt, truncated=tr)
                    elif isinstance(content, list):
                        for b in content:
                            if (isinstance(b, dict)
                                    and b.get("type") == "tool_result"):
                                txt = _result_text(b)
                                txt, tr = (txt, False) if full else _clip(txt)
                                ev(ts=ts, kind="tool_result",
                                   tool=tool_names.get(b.get("tool_use_id")),
                                   output=txt, truncated=tr)
                elif rtype == "assistant":
                    usage = msg.get("usage") or {}
                    out["outTokens"] += usage.get("output_tokens", 0) or 0
                    for b in content or []:
                        if not isinstance(b, dict):
                            continue
                        if b.get("type") == "tool_use":
                            name = b.get("name", "?")
                            tool_names[b.get("id")] = name
                            ij = json.dumps(b.get("input"),
                                            ensure_ascii=False, indent=2)
                            ij, tr = (ij, False) if full else _clip(ij)
                            ev(ts=ts, kind="tool_use", tool=name,
                               inputSummary=ws._tool_arg_summary(
                                   b.get("input")),
                               inputJson=ij, truncated=tr)
                        elif (b.get("type") == "text"
                                and (b.get("text") or "").strip()):
                            txt, tr = ((b["text"], False) if full
                                       else _clip(b["text"]))
                            ev(ts=ts, kind="assistant_text", text=txt,
                               truncated=tr)
    except OSError as exc:
        out["error"] = str(exc)
        return out
    if valid == 0:
        out["error"] = "transcript ilegible o vacío"
    return out


class TranscriptCache(object):
    """Cache en memoria por (mtime, size, full) — un poll cada 2 s no debe
    re-parsear transcripts de MB que no cambiaron."""

    def __init__(self):
        self._d = {}
        self._lock = threading.Lock()

    def get(self, path, full=False):
        try:
            st = os.stat(path)
            key = (st.st_mtime, st.st_size, bool(full))
        except OSError:
            return parse_transcript_full(path, full)
        with self._lock:
            hit = self._d.get((path, bool(full)))
            if hit and hit[0] == key:
                return hit[1]
        data = parse_transcript_full(path, full)
        with self._lock:
            self._d[(path, bool(full))] = (key, data)
        return data


CACHE = TranscriptCache()
```

- [ ] **Step 4: Verificar que pasa**

Run: la suite.
Expected: 5 tests, OK (los 4 nuevos + health).

---

### Task 3: `GET /api/index` — activos + histórico deduplicados

**Files:**
- Modify: `plugins/workflow-status/scripts/workflow-web.py`
- Test: `plugins/workflow-status/tests/test_api.py` (añadir clase)

**Interfaces:**
- Produces: `api_index(root, window) -> {"active": [...], "history": [...]}`. Entrada active: `{runId, name, agents, done, running, lastActivityS, phases}` (phases = lista de títulos). Entrada history: `{runId, name, status, agentCount, durationMs, startTime, totalTokens}`.

- [ ] **Step 1: Test que falla** — añadir a `test_api.py`:

```python
class TestIndex(ApiTestCase):
    def test_index_merge_and_dedup(self):
        d = self.get("/api/index")
        self.assertEqual([a["runId"] for a in d["active"]], ["wf_live01"])
        a = d["active"][0]
        self.assertEqual(a["name"], "live-audit")
        self.assertEqual(a["agents"], 2)
        self.assertEqual(a["done"], 1)
        self.assertEqual(a["running"], 1)
        self.assertEqual(a["phases"], ["Scan", "Fix"])
        self.assertLess(a["lastActivityS"], 60)
        self.assertEqual([h["runId"] for h in d["history"]], ["wf_final01"])
        h = d["history"][0]
        self.assertEqual(h["status"], "completed")
        self.assertEqual(h["name"], "review-changes")
        self.assertEqual(h["agentCount"], 2)
```

- [ ] **Step 2: Verificar que falla**

Run: la suite. Expected: `TestIndex` falla con HTTP 404 (`urllib.error.HTTPError`).

- [ ] **Step 3: Implementar** — añadir a `workflow-web.py` (tras `CACHE = ...`):

```python
def api_index(root, window):
    """Runs activos (journal vivo) + histórico (journal final), sin duplicar:
    si un runId está vivo, gana el vivo y no aparece en history."""
    active = ws.discover_active(root, window)
    active_ids = set()
    act = []
    now = time.time()
    for m in active:
        active_ids.add(m["runId"])
        act.append({"runId": m["runId"], "name": m["name"],
                    "agents": len(m["order"]), "done": len(m["done"]),
                    "running": len(m["running"]),
                    "lastActivityS": max(0, int(now - m["mtime"])),
                    "phases": m["phases"]})
    hist = []
    for j, _p in ws.discover(root):
        rid = j.get("runId")
        if rid in active_ids:
            continue
        hist.append({"runId": rid, "name": j.get("workflowName"),
                     "status": j.get("status"),
                     "agentCount": j.get("agentCount"),
                     "durationMs": j.get("durationMs"),
                     "startTime": j.get("startTime"),
                     "totalTokens": j.get("totalTokens")})
    return {"active": act, "history": hist}
```

Y en `ApiHandler.do_GET`, antes del 404:

```python
        if path == "/api/index":
            return self._json(api_index(self.root, self.window))
```

- [ ] **Step 4: Verificar que pasa** — Run: la suite. Expected: todo OK.

---

### Task 4: `GET /api/run/<runId>` — detalle normalizado (vivo y terminado)

**Files:**
- Modify: `plugins/workflow-status/scripts/workflow-web.py`
- Test: `plugins/workflow-status/tests/test_api.py` (añadir clase)

**Interfaces:**
- Produces: `api_run(root, window, run_id) -> dict|None` (None → 404). Shape ÚNICO para vivo y terminado: `{live, runId, name, status, startTime, durationMs, agentCount, totalTokens, totalToolCalls, model, taskId, lastActivityS, phases: [{index,title,detail,total,counts}], logs, agents: [...], result}`. Agente: `{agentId, index, label, phase, state, bucket, type, tokens, calls, lastTool, lastToolSummary, result, promptPreview, activeForS}`. En runs vivos `counts`/`total` de fase son `null` (no se conocen los agentes futuros); en terminados `counts = {running,queued,blocked,done,error,skipped}`.
- Consumes: `ws.discover_active` (modelo live con `order/done/running/details/phases/name/mtime`), `ws.discover`, `ws.run_to_dict`, `ws.bucket_of`.

- [ ] **Step 1: Test que falla** — añadir a `test_api.py`:

```python
class TestRun(ApiTestCase):
    def test_run_final(self):
        d = self.get("/api/run/wf_final01")
        self.assertFalse(d["live"])
        self.assertEqual(d["status"], "completed")
        self.assertEqual(d["name"], "review-changes")
        self.assertEqual(len(d["phases"]), 2)
        self.assertEqual(d["phases"][0]["title"], "Review")
        self.assertEqual(d["phases"][0]["counts"]["done"], 1)
        self.assertEqual(len(d["agents"]), 2)
        a1 = d["agents"][0]
        self.assertEqual(a1["agentId"], "afinal1")
        self.assertEqual(a1["label"], "review:bugs")
        self.assertEqual(a1["bucket"], "done")
        self.assertEqual(a1["calls"], 8)
        self.assertEqual(a1["result"], "2 bugs")
        self.assertEqual(d["result"], {"confirmed": 1})

    def test_run_live(self):
        d = self.get("/api/run/wf_live01")
        self.assertTrue(d["live"])
        self.assertEqual(d["status"], "running")
        self.assertEqual(d["name"], "live-audit")
        self.assertEqual([p["title"] for p in d["phases"]], ["Scan", "Fix"])
        self.assertIsNone(d["phases"][0]["counts"])
        by_id = {a["agentId"]: a for a in d["agents"]}
        self.assertEqual(by_id["alive1"]["bucket"], "done")
        self.assertEqual(by_id["alive2"]["bucket"], "running")
        self.assertEqual(by_id["alive1"]["type"], "Explore")
        self.assertIsNotNone(by_id["alive2"]["activeForS"])
        self.assertIn("área analizada", by_id["alive1"]["result"])

    def test_run_404(self):
        import urllib.error
        with self.assertRaises(urllib.error.HTTPError) as cm:
            self.get("/api/run/wf_nope")
        self.assertEqual(cm.exception.code, 404)
```

- [ ] **Step 2: Verificar que falla** — Run: la suite. Expected: `TestRun` con 404 en todos.

- [ ] **Step 3: Implementar** — añadir a `workflow-web.py`:

```python
def _find_live(root, window, run_id):
    for m in ws.discover_active(root, window):
        if m["runId"] == run_id:
            return m
    return None


def _find_final(root, run_id):
    for j, p in ws.discover(root):
        if j.get("runId") == run_id:
            return j, p
    return None, None


def _live_run_payload(m):
    now = time.time()
    agents = []
    for i, aid in enumerate(m["order"], 1):
        det = m["details"].get(aid, {})
        running = aid in m["running"]
        lt = det.get("last_tool")
        role = det.get("role")
        agents.append({
            "agentId": aid, "index": i,
            "label": role if role and role != "—" else aid,
            "phase": "", "state": "running" if running else "done",
            "bucket": "running" if running else "done",
            "type": det.get("type"), "tokens": det.get("tokens") or 0,
            "calls": det.get("calls") or 0,
            "lastTool": lt[0] if lt else None,
            "lastToolSummary": lt[1] if lt else None,
            "result": None if running else det.get("result"),
            "promptPreview": None,
            "activeForS": (int(now - det["start_ts"])
                           if running and det.get("start_ts") else None)})
    return {"live": True, "runId": m["runId"], "name": m["name"],
            "status": "running", "startTime": None, "durationMs": None,
            "agentCount": len(agents),
            "totalTokens": sum(a["tokens"] for a in agents),
            "totalToolCalls": sum(a["calls"] for a in agents),
            "model": None, "taskId": None,
            "lastActivityS": max(0, int(now - m["mtime"])),
            "phases": [{"index": i + 1, "title": t, "detail": "",
                        "total": None, "counts": None}
                       for i, t in enumerate(m["phases"])],
            "logs": [], "agents": agents, "result": None}


def _final_run_payload(j, path):
    d = ws.run_to_dict(j, path)
    agents = [{"agentId": a["agentId"], "index": a["index"],
               "label": a["label"], "phase": a["phase"] or "",
               "state": a["state"], "bucket": a["bucket"],
               "type": a.get("model"), "tokens": a.get("tokens") or 0,
               "calls": a.get("toolCalls") or 0,
               "lastTool": a.get("lastToolName"),
               "lastToolSummary": a.get("lastToolSummary"),
               "result": a.get("resultPreview"),
               "promptPreview": a.get("promptPreview"), "activeForS": None}
              for a in d["agents"]]
    phases = [{"index": ph["index"], "title": ph["title"],
               "detail": ph["detail"], "total": ph["total"],
               "counts": ph["counts"]} for ph in d["phaseProgress"]]
    return {"live": False, "runId": d["runId"], "name": d["workflowName"],
            "status": d["status"], "startTime": d["startTime"],
            "durationMs": d["durationMs"], "agentCount": d["agentCount"],
            "totalTokens": d["totalTokens"],
            "totalToolCalls": d["totalToolCalls"],
            "model": j.get("defaultModel"), "taskId": j.get("taskId"),
            "lastActivityS": None, "phases": phases,
            "logs": d["logs"] or [], "agents": agents,
            "result": d["result"]}


def api_run(root, window, run_id):
    m = _find_live(root, window, run_id)
    if m:
        return _live_run_payload(m)
    j, p = _find_final(root, run_id)
    if j:
        return _final_run_payload(j, p)
    return None
```

Y en `ApiHandler.do_GET`, antes del 404 final:

```python
        m = re.match(r"^/api/run/([^/]+)$", path)
        if m:
            payload = api_run(self.root, self.window, m.group(1))
            if payload is None:
                return self._json({"error": "run desconocido"}, 404)
            return self._json(payload)
```

- [ ] **Step 4: Verificar que pasa** — Run: la suite. Expected: todo OK.

---

### Task 5: `GET /api/run/<runId>/agent/<agentId>` — transcript completo

**Files:**
- Modify: `plugins/workflow-status/scripts/workflow-web.py`
- Test: `plugins/workflow-status/tests/test_api.py` (añadir clase)

**Interfaces:**
- Produces: `api_agent(root, window, run_id, agent_id, full=False) -> dict|None`. Shape: `{runId, agentId, label, live, agentType, prompt, outTokens, firstTs, lastTs, error, events}` (campos de transcript = los de `parse_transcript_full`). `?full=1` desactiva el truncado.
- Consumes: `CACHE.get`, `ws.agent_transcript_path`, `_find_live`, `_find_final`.

- [ ] **Step 1: Test que falla** — añadir a `test_api.py`:

```python
class TestAgent(ApiTestCase):
    def test_agent_of_final_run(self):
        d = self.get("/api/run/wf_final01/agent/afinal1")
        self.assertEqual(d["label"], "review:bugs")
        self.assertFalse(d["live"])
        self.assertEqual(d["agentType"], "workflow")
        kinds = [e["kind"] for e in d["events"]]
        self.assertIn("tool_use", kinds)
        self.assertIn("tool_result", kinds)

    def test_agent_live_and_full(self):
        d = self.get("/api/run/wf_live01/agent/alive2")
        self.assertTrue(d["live"])
        big = [e for e in d["events"] if e["kind"] == "tool_result"][0]
        self.assertTrue(big["truncated"])
        d2 = self.get("/api/run/wf_live01/agent/alive2?full=1")
        big2 = [e for e in d2["events"] if e["kind"] == "tool_result"][0]
        self.assertFalse(big2["truncated"])

    def test_agent_errors_as_field(self):
        d = self.get("/api/run/wf_final01/agent/afinal2")
        self.assertIn("sin transcript", d["error"])       # HTTP 200
        d = self.get("/api/run/wf_live01/agent/abroken")
        self.assertIn("ilegible", d["error"])

    def test_agent_404_run(self):
        import urllib.error
        with self.assertRaises(urllib.error.HTTPError) as cm:
            self.get("/api/run/wf_nope/agent/x")
        self.assertEqual(cm.exception.code, 404)
```

- [ ] **Step 2: Verificar que falla** — Run: la suite. Expected: `TestAgent` con 404.

- [ ] **Step 3: Implementar** — añadir a `workflow-web.py`:

```python
def api_agent(root, window, run_id, agent_id, full=False):
    m = _find_live(root, window, run_id)
    if m:
        tpath = os.path.join(m["dir"], "agent-%s.jsonl" % agent_id)
        det = m["details"].get(agent_id, {})
        role = det.get("role")
        parsed = CACHE.get(tpath, full)
        base = {"runId": run_id, "agentId": agent_id,
                "label": role if role and role != "—" else agent_id,
                "live": agent_id in m["running"]}
        base.update(parsed)
        return base
    j, p = _find_final(root, run_id)
    if j is None:
        return None
    entry = next((a for a in ws.agents_of(j)
                  if a.get("agentId") == agent_id), None)
    tpath = ws.agent_transcript_path(p, run_id, agent_id)
    parsed = CACHE.get(tpath, full) if tpath else \
        parse_transcript_full(None)  # -> error "sin transcript en disco"
    base = {"runId": run_id, "agentId": agent_id,
            "label": (entry or {}).get("label") or agent_id, "live": False}
    base.update(parsed)
    if base["prompt"] is None and entry:
        base["prompt"] = entry.get("promptPreview")
    return base
```

Y en `ApiHandler.do_GET` (ANTES del match de `/api/run/<id>` — la ruta más específica primero), quitando además el `del full` de la Task 1:

```python
        m = re.match(r"^/api/run/([^/]+)/agent/([^/]+)$", path)
        if m:
            payload = api_agent(self.root, self.window,
                                m.group(1), m.group(2), full)
            if payload is None:
                return self._json({"error": "run desconocido"}, 404)
            return self._json(payload)
```

- [ ] **Step 4: Verificar que pasa** — Run: la suite. Expected: todo OK.

---

### Task 6: shutdown + CLI `--ensure` / `--stop` / `stop`

**Files:**
- Modify: `plugins/workflow-status/scripts/workflow-web.py` (`do_POST`, `main`)
- Test: `plugins/workflow-status/tests/test_api.py` (añadir clase)

**Interfaces:**
- Produces: `POST /api/shutdown` → `{"ok": true}` y el servidor se para. `_health(port) -> dict|None`. CLI: `--ensure` (spawn detached + espera health + imprime URL), `--stop` o posicional `stop` (POST shutdown), sin flags → foreground.

- [ ] **Step 1: Test que falla** — añadir a `test_api.py`:

```python
class TestShutdown(ApiTestCase):
    def test_shutdown_stops_server(self):
        import urllib.request
        req = urllib.request.Request(self.base + "/api/shutdown",
                                     data=b"", method="POST")
        with urllib.request.urlopen(req, timeout=5) as r:
            self.assertTrue(json.loads(r.read().decode())["ok"])
        deadline = time.time() + 5
        while time.time() < deadline:
            if fixtures.load_web()._health_at(self.base) is None:
                break
            time.sleep(0.1)
        self.assertIsNone(fixtures.load_web()._health_at(self.base))
```

Añadir arriba del fichero de test los imports que faltan: `import json`, `import time`.

- [ ] **Step 2: Verificar que falla** — Run: la suite. Expected: fallo (405/404 en POST o `AttributeError: _health_at`).

- [ ] **Step 3: Implementar** — en `ApiHandler` añadir:

```python
    def do_POST(self):
        if self.path == "/api/shutdown":
            self._json({"ok": True})
            threading.Thread(target=self.server.shutdown,
                             daemon=True).start()
            return
        return self._json({"error": "ruta desconocida"}, 404)
```

Y a nivel de módulo (antes de `main`):

```python
def _health_at(base):
    """dict del /api/health o None si no responde."""
    try:
        with urllib.request.urlopen(base + "/api/health", timeout=1) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return None


def _health(port):
    return _health_at("http://127.0.0.1:%d" % port)
```

Reemplazar `main()` entero por:

```python
def main():
    ap = argparse.ArgumentParser(
        description="Monitor web de los workflows de Claude Code.")
    ap.add_argument("action", nargs="?", choices=["stop"],
                    help="'stop' = parar el servidor")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--root", default=ws.DEFAULT_ROOT,
                    help="dir de proyectos (def: ~/.claude/projects)")
    ap.add_argument("--active-window", type=int,
                    default=ws.ACTIVE_WINDOW_SEC, dest="active_window")
    ap.add_argument("--ensure", action="store_true",
                    help="arranca en background si no corre ya; imprime URL")
    ap.add_argument("--stop", action="store_true")
    args = ap.parse_args()
    url = "http://127.0.0.1:%d" % args.port

    if args.stop or args.action == "stop":
        if _health(args.port) is None:
            print("workflow-web: no hay servidor en %s" % url)
            return
        req = urllib.request.Request(url + "/api/shutdown",
                                     data=b"", method="POST")
        urllib.request.urlopen(req, timeout=2).read()
        print("workflow-web: servidor parado (%s)" % url)
        return

    if args.ensure:
        if _health(args.port):
            print("workflow-web ya está corriendo: %s" % url)
            return
        cmd = [sys.executable, os.path.abspath(__file__),
               "--port", str(args.port), "--root", args.root,
               "--active-window", str(args.active_window)]
        kw = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
              "stdin": subprocess.DEVNULL, "close_fds": True}
        if os.name == "nt":
            # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
            kw["creationflags"] = 0x00000008 | 0x00000200
        else:
            kw["start_new_session"] = True
        subprocess.Popen(cmd, **kw)
        for _ in range(50):
            if _health(args.port):
                break
            time.sleep(0.1)
        print("workflow-web arrancado: %s" % url)
        return

    srv = make_server(args.root, args.port, args.active_window)
    print("workflow-web escuchando en %s" % url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
```

- [ ] **Step 4: Verificar que pasa** — Run: la suite. Expected: todo OK.

- [ ] **Step 5: Smoke manual del ciclo ensure/stop (foreground, sin bg de Claude)**

Run: `python3 /home/nacho/.claude/plugins/marketplaces/bitvax-ai/plugins/workflow-status/scripts/workflow-web.py --ensure --port 8390 && python3 /home/nacho/.claude/plugins/marketplaces/bitvax-ai/plugins/workflow-status/scripts/workflow-web.py stop --port 8390`
Expected: `workflow-web arrancado: http://127.0.0.1:8390` seguido de `workflow-web: servidor parado (...)`.

---

### Task 7: SPA embebida (dashboard / run / agente) servida en `/`

**Files:**
- Modify: `plugins/workflow-status/scripts/workflow-web.py` (constante `PAGE` + ruta `/`)
- Test: `plugins/workflow-status/tests/test_api.py` (añadir clase)

**Interfaces:**
- Consumes: los 3 endpoints JSON (shapes exactos de Tasks 3-5).
- Produces: `GET /` → HTML (`text/html; charset=utf-8`), contiene `id="app"`. Rutas hash: `#/`, `#/run/<id>`, `#/run/<id>/agent/<aid>`.

- [ ] **Step 1: Test que falla** — añadir a `test_api.py`:

```python
class TestPage(ApiTestCase):
    def test_root_serves_html(self):
        import urllib.request
        with urllib.request.urlopen(self.base + "/", timeout=5) as r:
            self.assertEqual(r.status, 200)
            self.assertIn("text/html", r.headers.get("Content-Type", ""))
            body = r.read().decode("utf-8")
        self.assertIn('id="app"', body)
        self.assertIn("workflow-web", body)
```

- [ ] **Step 2: Verificar que falla** — Run: la suite. Expected: 404 en `/`.

- [ ] **Step 3: Implementar la página** — añadir a `workflow-web.py` (tras los `api_*`) la constante y el handler. En `do_GET`, como primera ruta:

```python
        if path == "/" or path == "/index.html":
            body = PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
```

Y la página completa (copiar VERBATIM — es la baseline funcional; el pulido visual fino se hace en Task 9 sobre navegador real):

```python
PAGE = r"""<!doctype html>
<html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>workflow-web</title>
<style>
:root{--bg:#0b0e14;--panel:#141a26;--panel2:#1b2333;--line:#232d42;
--text:#d8dee9;--dim:#8b94a7;--green:#4ade80;--blue:#60a5fa;--red:#f87171;
--amber:#fbbf24;--mono:ui-monospace,'Cascadia Code',Consolas,monospace}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);
font:14px/1.5 system-ui,'Segoe UI',sans-serif}
a{color:var(--blue);text-decoration:none}a:hover{text-decoration:underline}
header{position:sticky;top:0;z-index:9;display:flex;align-items:center;gap:12px;
padding:10px 18px;background:var(--panel);border-bottom:1px solid var(--line)}
header .logo{font-weight:700;color:var(--text)}
header .crumb{color:var(--dim);font-family:var(--mono);font-size:12px;
overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
main{max-width:1200px;margin:0 auto;padding:18px}
h2{font-size:16px;margin:18px 0 10px}h3{font-size:13px;color:var(--dim);
margin:16px 0 6px;text-transform:uppercase;letter-spacing:.06em}
.dim{color:var(--dim)}.mono{font-family:var(--mono);font-size:12px}
.err{color:var(--red)}
.dot{display:inline-block;width:9px;height:9px;border-radius:50%;
background:var(--dim);flex:none}
.dot-run{background:var(--green)}.dot-ok{background:var(--blue)}
.dot-err{background:var(--red)}.dot-dim{background:var(--dim)}
.pulse{animation:pu 1.2s ease-in-out infinite}
@keyframes pu{50%{opacity:.25}}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));
gap:12px}
.card{display:block;background:var(--panel);border:1px solid var(--line);
border-radius:10px;padding:14px;color:var(--text)}
.card:hover{border-color:var(--blue);text-decoration:none}
.card.live{border-left:3px solid var(--green)}
.cardhead{display:flex;align-items:center;gap:8px;margin-bottom:6px}
.cardmeta{font-size:13px}
.phasechips{margin-top:8px;display:flex;flex-wrap:wrap;gap:6px}
.phasechips span{background:var(--panel2);border-radius:99px;padding:1px 10px;
font-size:11px;color:var(--dim)}
table{width:100%;border-collapse:collapse;background:var(--panel);
border:1px solid var(--line);border-radius:10px;overflow:hidden}
th,td{padding:7px 10px;text-align:left;border-bottom:1px solid var(--line);
font-size:13px}
th{color:var(--dim);font-weight:600;font-size:11px;text-transform:uppercase;
letter-spacing:.05em}
tbody tr{cursor:pointer}tbody tr:hover{background:var(--panel2)}
td.num{text-align:right;font-family:var(--mono);font-size:12px}
.runhead h2{display:flex;align-items:center;gap:10px;margin:6px 0}
.stats{display:flex;gap:14px;color:var(--dim);font-size:13px;flex-wrap:wrap}
.stepper{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin:14px 0;
padding:10px;background:var(--panel);border:1px solid var(--line);
border-radius:10px}
.phase{display:flex;align-items:center;gap:7px;padding:4px 12px;
border-radius:99px;background:var(--panel2);font-size:13px}
.phase .phnum{color:var(--dim);font-family:var(--mono);font-size:11px}
.ph-run{outline:1px solid var(--green)}.ph-done{outline:1px solid var(--blue)}
.ph-part{outline:1px dashed var(--blue)}
.arrow{color:var(--dim)}
.arow{display:flex;align-items:center;gap:10px;padding:8px 12px;margin:4px 0;
background:var(--panel);border:1px solid var(--line);border-radius:8px;
color:var(--text);font-size:13px}
.arow:hover{border-color:var(--blue);text-decoration:none}
.arow .aid{color:var(--dim)}.arow .grow{flex:1;overflow:hidden;
text-overflow:ellipsis;white-space:nowrap}
.badge{background:var(--panel2);border-radius:5px;padding:0 7px;font-size:11px;
color:var(--dim);font-family:var(--mono)}
.logs li{color:var(--dim);font-size:13px}
details{background:var(--panel);border:1px solid var(--line);border-radius:8px;
padding:6px 10px;margin:6px 0}
details summary{cursor:pointer;color:var(--dim);font-size:12px}
details pre{margin:8px 0 2px;white-space:pre-wrap;word-break:break-word;
font-family:var(--mono);font-size:12px;color:var(--text);max-height:480px;
overflow:auto}
.agenthead{display:flex;align-items:center;gap:10px;flex-wrap:wrap;
padding:10px 0;border-bottom:1px solid var(--line);margin-bottom:10px}
.events{display:flex;flex-direction:column;gap:2px}
.ev{padding:5px 8px;border-radius:6px;font-size:13px}
.ev .ts{color:var(--dim);font-family:var(--mono);font-size:11px;
margin-right:8px}
.ev .delta{color:var(--dim);font-size:10px;margin-right:8px}
.ev-tool code.tool{color:var(--amber);font-family:var(--mono)}
.ev-res{margin-left:22px}.ev-res details{margin:2px 0}
.ev-text .bubble{background:var(--panel);border:1px solid var(--line);
border-left:3px solid var(--blue);border-radius:8px;padding:8px 12px;
margin:4px 0;white-space:pre-wrap;word-break:break-word}
label.chk{display:flex;gap:5px;align-items:center;font-size:12px;
color:var(--dim);margin-left:auto}
</style></head><body>
<header><a class="logo" href="#/">⚙ workflow-web</a>
<span class="crumb" id="crumb"></span></header>
<main id="app"><p class="dim">cargando…</p></main>
<script>
const POLL=2000;
let lastBody=null,timer=null,ascChecked=true;
const $=s=>document.querySelector(s);
const esc=s=>(s==null?"":String(s)).replace(/[&<>"']/g,
 c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const fmtTok=n=>!n?"0":(n>=1000?(n/1000).toFixed(1)+"k":String(n));
const fmtDur=ms=>{if(!ms)return"—";let s=Math.floor(ms/1000),
 h=Math.floor(s/3600),m=Math.floor(s%3600/60),x=s%60;
 return h?h+"h"+String(m).padStart(2,"0")+"m":m?m+"m"+
 String(x).padStart(2,"0")+"s":x+"s"};
const fmtTs=iso=>iso?new Date(iso).toLocaleTimeString():"—";
const ago=s=>s==null?"—":(s<90?s+"s":Math.floor(s/60)+"m"+
 String(s%60).padStart(2,"0")+"s");
const dotOf=st=>st==="running"?"dot-run":(st==="completed"?"dot-ok":
 (["aborted","failed","cancelled","error","killed"].includes(st)?
  "dot-err":"dot-dim"));
function route(){const h=location.hash||"#/";let m;
 if(m=h.match(/^#\/run\/([^/]+)\/agent\/(.+)$/))
  return{v:"agent",run:m[1],agent:m[2]};
 if(m=h.match(/^#\/run\/(.+)$/))return{v:"run",run:m[1]};
 return{v:"dash"}}
function apiFor(r){return r.v==="agent"?
 "/api/run/"+r.run+"/agent/"+r.agent:
 r.v==="run"?"/api/run/"+r.run:"/api/index"}
async function tick(){clearTimeout(timer);const r=route();let data,body;
 try{const resp=await fetch(apiFor(r),{cache:"no-store"});
  body=await resp.text();
  if(!resp.ok)throw new Error("HTTP "+resp.status);
  data=JSON.parse(body)}
 catch(e){$("#app").innerHTML='<p class="err">⚠ '+esc(e.message)+
  ' — ¿servidor parado?</p>';timer=setTimeout(tick,POLL);return}
 if(body!==lastBody){lastBody=body;render(r,data)}
 if(r.v==="dash"||data.live)timer=setTimeout(tick,POLL)}
addEventListener("hashchange",()=>{lastBody=null;scrollTo(0,0);tick()});
function render(r,data){
 const open=new Set(Array.from(
  document.querySelectorAll("details[open][data-id]"),d=>d.dataset.id));
 const cb=$("#autoscroll");if(cb)ascChecked=cb.checked;
 const nearBottom=innerHeight+scrollY>=document.body.scrollHeight-80;
 $("#app").innerHTML=r.v==="dash"?vDash(data):
  r.v==="run"?vRun(data):vAgent(data);
 document.querySelectorAll("details[data-id]").forEach(d=>{
  if(open.has(d.dataset.id))d.open=true});
 $("#crumb").textContent=r.v==="dash"?"":
  r.v==="run"?(data.name||r.run):
  r.run+" · "+(data.label||r.agent);
 if(r.v==="agent"&&data.live&&ascChecked&&nearBottom)
  scrollTo(0,document.body.scrollHeight)}
function vDash(d){
 const act=d.active.map(a=>'<a class="card live" href="#/run/'+a.runId+'">'+
  '<div class="cardhead"><span class="dot dot-run pulse"></span><strong>'+
  esc(a.name)+'</strong></div>'+
  '<div class="cardmeta">'+a.agents+' agentes · ✅ '+a.done+' · ▶ '+
  a.running+' en curso</div>'+
  '<div class="cardmeta dim">última actividad hace '+ago(a.lastActivityS)+
  '</div>'+(a.phases.length?'<div class="phasechips">'+
  a.phases.map(t=>'<span>'+esc(t)+'</span>').join("")+'</div>':"")+
  '</a>').join("");
 const rows=d.history.map(h=>'<tr onclick="location.hash=\'#/run/'+
  h.runId+'\'"><td><span class="dot '+dotOf(h.status)+'"></span> '+
  esc(h.status)+'</td><td class="mono">'+esc(h.runId)+'</td><td>'+
  esc(h.name)+'</td><td class="num">'+(h.agentCount??"?")+
  '</td><td class="num">'+fmtTok(h.totalTokens)+'</td><td class="num">'+
  fmtDur(h.durationMs)+'</td><td class="dim">'+
  (h.startTime?new Date(h.startTime).toLocaleString():"—")+
  '</td></tr>').join("");
 return '<h2>▶ Activos ('+d.active.length+')</h2>'+
  (d.active.length?'<div class="cards">'+act+'</div>':
   '<p class="dim">ninguno ahora mismo</p>')+
  '<h2>Histórico ('+d.history.length+')</h2>'+
  (d.history.length?'<table><thead><tr><th>estado</th><th>run</th>'+
   '<th>nombre</th><th>ag.</th><th>tok</th><th>duración</th>'+
   '<th>inicio</th></tr></thead><tbody>'+rows+'</tbody></table>':
   '<p class="dim">sin runs en disco</p>')}
function vRun(d){
 const stepper=d.phases.length?'<div class="stepper">'+d.phases.map(p=>{
  const c=p.counts;let cls="",txt="";
  if(c){const tot=p.total||0;
   if(c.running)cls="ph-run";
   else if(tot&&c.done+c.error+c.skipped>=tot)cls="ph-done";
   else if(c.done||c.error)cls="ph-part";
   txt=c.done+"/"+tot+(c.error?" ✖"+c.error:"")}
  return '<div class="phase '+cls+'"><span class="phnum">'+p.index+
   '</span>'+esc(p.title)+' <span class="dim">'+txt+'</span></div>'})
  .join('<span class="arrow">→</span>')+'</div>':"";
 const groups={};
 d.agents.forEach(a=>{const k=a.phase||"—";
  (groups[k]=groups[k]||[]).push(a)});
 const agentRows=Object.entries(groups).map(([ph,list])=>
  (ph!=="—"||Object.keys(groups).length>1?'<h3>'+esc(ph)+'</h3>':"")+
  list.map(a=>'<a class="arow" href="#/run/'+d.runId+'/agent/'+
   a.agentId+'"><span class="dot '+
   (a.bucket==="running"?"dot-run pulse":a.bucket==="done"?"dot-ok":
    a.bucket==="error"?"dot-err":"dot-dim")+'"></span>'+
   '<span class="mono aid">'+esc(a.agentId)+'</span><strong>'+
   esc(a.label||"")+'</strong><span class="badge">'+esc(a.type||"?")+
   '</span><span class="dim">'+(a.calls??"?")+' calls · '+
   fmtTok(a.tokens)+' tok</span><span class="dim grow">'+
   (a.bucket==="running"?"→ "+esc(a.lastTool||"—")+" · "+
    esc(a.lastToolSummary||""):esc(a.result||a.lastToolSummary||""))+
   '</span>'+(a.activeForS!=null?'<span class="dim">'+
   ago(a.activeForS)+'</span>':"")+'</a>').join("")).join("");
 return '<div class="runhead"><a href="#/">← workflows</a>'+
  '<h2><span class="dot '+dotOf(d.status)+(d.live?" pulse":"")+
  '"></span> '+esc(d.name)+' <span class="dim">'+esc(d.status)+
  '</span></h2><div class="stats"><span>'+(d.agentCount??"?")+
  ' agentes</span><span>'+fmtTok(d.totalTokens)+' tok</span><span>'+
  (d.totalToolCalls??"?")+' tool-calls</span><span>'+
  fmtDur(d.durationMs)+'</span>'+
  (d.model?'<span class="mono">'+esc(d.model)+'</span>':"")+
  (d.lastActivityS!=null?'<span>últ. act. hace '+
   ago(d.lastActivityS)+'</span>':"")+'</div></div>'+stepper+agentRows+
  (d.logs&&d.logs.length?'<h3>Narrador</h3><ul class="logs">'+
   d.logs.map(l=>'<li>'+esc(l)+'</li>').join("")+'</ul>':"")+
  (d.result!=null?'<details data-id="result"><summary>🎯 Resultado '+
   'final</summary><pre>'+esc(JSON.stringify(d.result,null,2))+
   '</pre></details>':"")}
function vAgent(d){
 const head='<div class="agenthead"><a href="#/run/'+d.runId+
  '">← run</a><strong class="mono">'+esc(d.agentId)+
  '</strong><span class="badge">'+esc(d.agentType||"?")+'</span>'+
  (d.live?'<span class="dot dot-run pulse"></span> en curso':"")+
  '<span class="dim">'+fmtTok(d.outTokens)+' tok out · '+
  d.events.filter(e=>e.kind==="tool_use").length+' tool calls</span>'+
  '<label class="chk"><input type="checkbox" id="autoscroll"'+
  (ascChecked?" checked":"")+'> auto-scroll</label></div>';
 if(d.error)return head+'<p class="err">⚠ '+esc(d.error)+'</p>'+
  (d.prompt?'<details data-id="prompt" open><summary>📋 tarea '+
   'asignada</summary><pre>'+esc(d.prompt)+'</pre></details>':"");
 const ev=d.events.map((e,i)=>{
  const prev=d.events[i-1];
  const delta=prev&&e.ts&&prev.ts?
   "+"+((new Date(e.ts)-new Date(prev.ts))/1000).toFixed(1)+"s":"";
  if(e.kind==="prompt")return '<details class="ev" data-id="p'+e.i+
   '"><summary>📋 tarea asignada'+(e.truncated?" (truncada)":"")+
   '</summary><pre>'+esc(e.text)+'</pre></details>';
  if(e.kind==="tool_use")return '<div class="ev ev-tool">'+
   '<span class="ts">'+fmtTs(e.ts)+'</span><span class="delta">'+delta+
   '</span><code class="tool">'+esc(e.tool)+'</code> <span class="dim">'+
   esc(e.inputSummary||"")+'</span>'+
   (e.inputJson?'<details data-id="in'+e.i+'"><summary>args'+
    (e.truncated?" (truncados)":"")+'</summary><pre>'+esc(e.inputJson)+
    '</pre></details>':"")+'</div>';
  if(e.kind==="tool_result")return '<div class="ev ev-res">'+
   '<details data-id="out'+e.i+'"><summary>↳ resultado'+
   (e.tool?" de "+esc(e.tool):"")+(e.truncated?
    ' (truncado — <a href="'+apiFor(route())+'?full=1" target='+
    '"_blank">JSON completo</a>)':"")+'</summary><pre>'+esc(e.output)+
   '</pre></details></div>';
  return '<div class="ev ev-text"><span class="ts">'+fmtTs(e.ts)+
   '</span><span class="delta">'+delta+'</span>'+
   '<div class="bubble">'+esc(e.text)+'</div></div>'}).join("");
 return head+'<div class="events">'+ev+'</div>'}
tick();
</script></body></html>"""
```

- [ ] **Step 4: Verificar que pasa** — Run: la suite. Expected: todo OK.

- [ ] **Step 5: Smoke visual contra datos REALES**

Run (background, sin pipes): `python3 /home/nacho/.claude/plugins/marketplaces/bitvax-ai/plugins/workflow-status/scripts/workflow-web.py --ensure`
Expected: `workflow-web arrancado: http://127.0.0.1:8377`. Comprobar con `curl -s http://127.0.0.1:8377/api/index` que devuelve JSON con runs reales. NO parar el servidor: queda para la verificación de Nacho en Task 9.

---

### Task 8: Comando `/workflow-status:web` + README + bump versión

**Files:**
- Create: `plugins/workflow-status/commands/web.md`
- Modify: `plugins/workflow-status/README.md` (añadir sección)
- Modify: `plugins/workflow-status/.claude-plugin/plugin.json` (`"version": "0.3.0"` → `"0.4.0"`)

**Interfaces:**
- Consumes: CLI de Task 6 (`--ensure`, `stop`, `--port`, `--root`).

- [ ] **Step 1: Crear `commands/web.md`**

```markdown
---
description: Monitor web de workflows en el navegador (dashboard vivo de runs, agentes y sus mensajes) — arranca/reusa el servidor local y da la URL
argument-hint: "[stop] [--port <n>] [--root <dir>]"
allowed-tools: Bash(python3:*), Bash(py:*), Bash(python:*)
---

# Monitor web de workflows

Arranca (o reutiliza) el servidor web local de workflows y muestra la URL.
Con `stop` lo para.

Argumentos recibidos: `$ARGUMENTS`

!`py -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/workflow-web.py" --ensure $ARGUMENTS 2>/dev/null || python3 "${CLAUDE_PLUGIN_ROOT}/scripts/workflow-web.py" --ensure $ARGUMENTS 2>/dev/null || python "${CLAUDE_PLUGIN_ROOT}/scripts/workflow-web.py" --ensure $ARGUMENTS`

## Tu tarea

Muestra la salida de arriba tal cual (la URL o el mensaje de parada) en una
línea, y si hay URL recuérdale al usuario que puede abrirla en el navegador.
No añadas análisis ni resúmenes.
```

Nota: con `stop` en `$ARGUMENTS`, el posicional `stop` gana sobre `--ensure` en `main()` (Task 6), así que el mismo one-liner sirve para parar.

- [ ] **Step 2: README — añadir tras la sección de comandos existente**

```markdown
### `/workflow-status:web` — monitor en el navegador

Servidor web local (stdlib, sin dependencias) con dashboard en vivo:
runs activos e históricos, fases, agentes y el transcript completo de cada
agente (tools, argumentos, resultados y textos), refrescado cada 2 s.

- `/workflow-status:web` — arranca (o reutiliza) el servidor y da la URL
  (por defecto `http://127.0.0.1:8377`).
- `/workflow-status:web stop` — lo para.
- `/workflow-status:web --port 9000 --root /otro/projects` — puerto/datos
  alternativos.

También se puede lanzar a mano:
`python3 scripts/workflow-web.py` (foreground) o `--ensure` (background).
```

- [ ] **Step 3: Bump de versión** — en `plugins/workflow-status/.claude-plugin/plugin.json` cambiar `"version": "0.3.0"` por `"version": "0.4.0"`.

- [ ] **Step 4: Verificar** — Run: la suite completa. Expected: todo OK. Además `python3 -c "import json; json.load(open('plugins/workflow-status/.claude-plugin/plugin.json'))"` sin error.

---

### Task 9: Verificación UI con Nacho + commit final (con OK)

**Files:** ninguno nuevo.

- [ ] **Step 1: Servidor arriba con datos reales** — si no quedó de Task 7: `python3 plugins/workflow-status/scripts/workflow-web.py --ensure` → URL `http://127.0.0.1:8377`.

- [ ] **Step 2: Pedir a Nacho que verifique en el navegador** (regla "fase de test local en UI obligatoria antes de commit"): dashboard con histórico real, click en un run terminado (fases + agentes + resultado), click en un agente (transcript completo, expandir args/resultados), y si hay un workflow vivo, verlo refrescar solo. Iterar el CSS/UX según su feedback (editar `PAGE`, re-lanzar `stop` + `--ensure`).

- [ ] **Step 3: Commit final ÚNICO — SOLO tras OK explícito de Nacho** (repo git-de-producción). Mostrar antes `git status` + diff resumido. Mensaje propuesto:

```bash
git add plugins/workflow-status docs/superpowers
git commit -m "feat(workflow-status): /workflow-status:web — monitor web local de workflows

Servidor stdlib un-fichero (scripts/workflow-web.py) que reusa el parsing de
workflow-status.py: API JSON (/api/index, /api/run/<id>,
/api/run/<id>/agent/<aid>, health/shutdown) + SPA embebida (dashboard vivo,
detalle de run con fases, transcript completo por agente). Polling 2s,
truncado 8KB con ?full=1, cache por mtime, tests unittest sin deps.
Bump plugin 0.3.0 -> 0.4.0. Incluye spec y plan en docs/superpowers/."
```

(Sin `Co-Authored-By` — regla de Nacho. `git push` también solo con OK.)

- [ ] **Step 4: Recordatorio post-commit** — para que el comando `/workflow-status:web` exista en las sesiones, Nacho debe actualizar el plugin instalado (el cache `0.3.0` no lo tiene): reinstalar/actualizar `workflow-status` desde el marketplace `bitvax-ai`.

---

## Self-Review (hecho al escribir el plan)

1. **Spec coverage**: health/index/run/agent/shutdown → Tasks 1,3,4,5,6. parse_transcript_full + 8KB + ?full=1 + cache → Tasks 2,5. SPA 3 niveles + polling + preservar expandidos + auto-scroll → Task 7. Comando web.md + stop → Task 8. Errores como campo (200) y 404 solo para ids inexistentes → Tasks 4,5 (tests explícitos). Bordes (JSON a medio escribir, zombies) → cubiertos por reuso de `read_json_retry`/ventana en el módulo importado (sin código nuevo). Fixtures con corrupto/sin-transcript → Task 1.
2. **Placeholders**: ninguno — todo el código está inline.
3. **Consistencia de tipos**: `make_server(root, port, window)` usado igual en fixtures y Tasks 1/6; shapes de agente (`calls`, `tokens`, `lastTool`, `bucket`) idénticos entre `_live_run_payload`/`_final_run_payload` y el JS (`a.calls`, `a.tokens`, `a.lastTool`, `a.bucket`); eventos (`kind`, `inputJson`, `inputSummary`, `output`, `truncated`) idénticos entre Task 2 y el JS de Task 7.
```
