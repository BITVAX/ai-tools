#!/usr/bin/env python3
"""
workflow-status.py — Inspecciona el estado de los workflows del Workflow tool
de Claude Code (los que se lanzan con la herramienta `Workflow`).

Lee los journals que el CLI persiste en disco y produce, para cada run:
  - Resumen del workflow (estado, fases, duración, tokens, tool-calls).
  - TAREAS TERMINADAS + la acción/conclusión que tomó cada agente.
  - Qué QUEDA (agentes en cola / pendientes / bloqueados).
  - Qué se está HACIENDO ahora (agentes en curso + herramienta actual).
  - RESUMEN DEL JOURNAL del agente en curso (traza tool-a-tool del transcript).
    Si el workflow ya no está vivo, resume en su lugar el último agente terminado.

Funciona igual con workflows VIVOS (journal actualizándose) que INACTIVOS
(completed / aborted / failed): el journal se escribe de forma incremental.

Origen de datos (descubierto empíricamente, no documentado):
  ~/.claude/projects/<cwd-encoded>/<session-id>/
      workflows/wf_<runId>.json                         <- journal (estado global)
      subagents/workflows/<runId>/agent-<agentId>.jsonl <- transcript de cada agente
      subagents/workflows/<runId>/agent-<agentId>.meta.json

Uso:
  workflow-status.py                  # workflow activo si lo hay, si no el más reciente
  workflow-status.py --list           # índice de todos los runs encontrados
  workflow-status.py --all            # informe completo de todos los runs
  workflow-status.py --run <id|substr># un run concreto (por runId o nombre)
  workflow-status.py --active         # sólo runs en estado 'running'
  workflow-status.py --agent <id|lbl> # traza completa del journal de un agente del run
  workflow-status.py --full           # no truncar previews largos
  workflow-status.py --json           # salida estructurada (machine-readable)
  workflow-status.py --root <dir>     # override de ~/.claude/projects
"""

import argparse
import glob
import json
import os
import sys
import time

# Windows: la consola por defecto (cp1252) no puede codificar los emojis/caracteres
# de caja que usamos (✅ ▶ ⏳ 🧩 ─ ·). Forzamos UTF-8 en stdout/stderr para que la
# salida --markdown/ANSI no rompa con UnicodeEncodeError, también si se ejecuta el
# script directamente sin `python -X utf8`.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass

HOME = os.path.expanduser("~")
DEFAULT_ROOT = os.path.join(HOME, ".claude", "projects")

# --- normalización de estados (vocabulario real del CLI) -------------------
DONE_STATES    = {"done", "completed", "success", "ok"}
RUN_STATES     = {"running", "working", "active", "in_progress"}
QUEUE_STATES   = {"queued", "pending", "idle", "waiting"}
ERROR_STATES   = {"error", "failed", "crashed", "aborted", "cancelled",
                  "killed", "failure"}
BLOCKED_STATES = {"blocked"}
SKIP_STATES    = {"skipped"}

BUCKETS = [  # (clave, etiqueta, emoji, set)
    ("running", "EN CURSO",   "▶", RUN_STATES),
    ("queued",  "PENDIENTES", "⏳", QUEUE_STATES),
    ("blocked", "BLOQUEADOS", "⛔", BLOCKED_STATES),
    ("done",    "TERMINADAS", "✅", DONE_STATES),
    ("error",   "CON ERROR",  "✖", ERROR_STATES),
    ("skipped", "OMITIDOS",   "⊘", SKIP_STATES),
]

STATUS_EMOJI = {
    "running": "▶ VIVO", "completed": "✅ completado", "aborted": "✖ abortado",
    "failed": "✖ fallido", "cancelled": "✖ cancelado", "error": "✖ error",
}


def bucket_of(state):
    s = (state or "").lower()
    for key, _, _, members in BUCKETS:
        if s in members:
            return key
    return "queued"  # estado desconocido -> trátalo como pendiente, nunca rompas


# --- helpers de formato -----------------------------------------------------
def ms_to_local(ms):
    if not ms:
        return "—"
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ms / 1000.0))
    except Exception:
        return str(ms)


def fmt_dur(ms):
    if not ms:
        return "—"
    s = int(ms / 1000)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    if h:
        return f"{h}h{m:02d}m{sec:02d}s"
    if m:
        return f"{m}m{sec:02d}s"
    return f"{sec}s"


def fmt_tokens(n):
    if not n:
        return "0"
    if n >= 1000:
        return f"{n/1000:.1f}k"
    return str(n)


def trunc(text, n, full=False):
    if text is None:
        return ""
    text = str(text).replace("\n", " ⏎ ").strip()
    if full or len(text) <= n:
        return text
    return text[: n - 1] + "…"


# --- descubrimiento de journals --------------------------------------------
def read_json_retry(path, tries=3):
    """Lee un JSON tolerando una escritura a medio camino (workflow vivo)."""
    last = None
    for _ in range(tries):
        try:
            with open(path, "r") as fh:
                return json.load(fh)
        except (json.JSONDecodeError, ValueError) as exc:
            last = exc
            time.sleep(0.05)
        except OSError as exc:
            return {"__error__": str(exc)}
    return {"__error__": f"json parcial/ilegible: {last}"}


def is_journal(obj):
    return (isinstance(obj, dict) and "runId" in obj
            and "workflowProgress" in obj)


def discover(root):
    """Devuelve lista de (journal_dict, journal_path) ordenada por inicio desc."""
    runs = []
    pattern = os.path.join(root, "*", "*", "workflows", "wf_*.json")
    for path in glob.glob(pattern):
        if os.path.basename(path).endswith(".meta.json"):
            continue
        obj = read_json_retry(path)
        if is_journal(obj):
            runs.append((obj, path))
    runs.sort(key=lambda r: r[0].get("startTime") or 0, reverse=True)
    return runs


# --- modelo derivado de un run ---------------------------------------------
def agents_of(journal):
    return [e for e in journal.get("workflowProgress", [])
            if e.get("type") == "workflow_agent"]


def bucketize(agents):
    out = {key: [] for key, *_ in BUCKETS}
    for a in agents:
        out[bucket_of(a.get("state"))].append(a)
    return out


def empty_counts():
    return {key: 0 for key, *_ in BUCKETS}


def counts_brief(counts):
    """'✅15 ▶2 ⏳3' — sólo buckets no vacíos."""
    parts = [f"{emoji}{counts[key]}"
             for key, _, emoji, _ in BUCKETS if counts[key]]
    return " ".join(parts) or "—"


def phase_state(counts):
    total = sum(counts.values())
    if total == 0:
        return "⏳ pendiente"
    if counts["running"]:
        s = "▶ en curso"
    elif counts["queued"] + counts["blocked"] == total:
        s = "⏳ pendiente"
    elif counts["done"] + counts["error"] + counts["skipped"] == total:
        s = "✅ completa"
    else:
        s = "◐ parcial"
    if counts["error"]:
        s += " ⚠"
    return s


def phase_progress(journal):
    """Lista ordenada de fases con su recuento de agentes por estado.

    Incluye SIEMPRE todas las fases declaradas (aunque estén pendientes y sus
    agentes aún en cola), agrupando por phaseIndex.
    """
    agents = agents_of(journal)
    phases_meta = journal.get("phases") or []
    wp_titles = {e.get("index"): e.get("title")
                 for e in journal.get("workflowProgress", [])
                 if e.get("type") == "workflow_phase"}

    declared = set(wp_titles) | set(range(1, len(phases_meta) + 1))
    present = {a.get("phaseIndex") for a in agents
               if a.get("phaseIndex") is not None}
    all_idx = sorted(i for i in (declared | present) if isinstance(i, int))

    out = []
    if not all_idx:
        # workflow plano sin fases declaradas: una agrupación sintética
        counts = empty_counts()
        for a in agents:
            counts[bucket_of(a.get("state"))] += 1
        if agents:
            out.append({"index": "—", "title": "(sin fases)", "detail": "",
                        "counts": counts, "total": len(agents)})
        return out

    for i in all_idx:
        title = (wp_titles.get(i)
                 or (phases_meta[i - 1].get("title")
                     if 0 < i <= len(phases_meta) else None)
                 or f"Fase {i}")
        detail = (phases_meta[i - 1].get("detail")
                  if 0 < i <= len(phases_meta) else "")
        counts = empty_counts()
        n = 0
        for a in agents:
            if a.get("phaseIndex") == i:
                counts[bucket_of(a.get("state"))] += 1
                n += 1
        out.append({"index": i, "title": title, "detail": detail or "",
                    "counts": counts, "total": n})
    return out


def session_dir_of(journal_path):
    # .../<session>/workflows/wf_X.json -> .../<session>
    return os.path.dirname(os.path.dirname(journal_path))


def agent_transcript_path(journal_path, run_id, agent_id):
    base = session_dir_of(journal_path)
    cands = [
        os.path.join(base, "subagents", "workflows", run_id,
                     f"agent-{agent_id}.jsonl"),
        os.path.join(base, "subagents", f"agent-{agent_id}.jsonl"),
    ]
    for c in cands:
        if os.path.exists(c):
            return c
    return None


# --- resumen del journal (transcript) de un agente -------------------------
def _tool_arg_summary(inp):
    """Una línea con el dato más informativo del input de una tool."""
    if not isinstance(inp, dict):
        return trunc(json.dumps(inp, ensure_ascii=False), 80)
    for key in ("query", "command", "description", "prompt", "pattern"):
        if inp.get(key):
            return f"{key}={trunc(inp[key], 90)}"
    for key in ("file_path", "path", "notebook_path"):
        if inp.get(key):
            return trunc(inp[key], 90)
    return trunc(json.dumps(inp, ensure_ascii=False), 90)


def summarize_agent_transcript(path, full=False):
    """Extrae del .jsonl: prompt, traza de tool_use, último texto, usage."""
    if not path or not os.path.exists(path):
        return None
    prompt = None
    tools = []           # (tool_name, arg_summary)
    last_text = None
    out_tokens = 0
    agent_type = None
    meta = path[:-6] + ".meta.json" if path.endswith(".jsonl") else None
    if meta and os.path.exists(meta):
        m = read_json_retry(meta)
        if isinstance(m, dict):
            agent_type = m.get("agentType")
    try:
        with open(path, "r") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except (json.JSONDecodeError, ValueError):
                    continue
                rtype = rec.get("type")
                msg = rec.get("message") or {}
                if rtype == "user" and prompt is None:
                    content = msg.get("content")
                    if isinstance(content, str):
                        prompt = content
                    elif isinstance(content, list):
                        for b in content:
                            if isinstance(b, dict) and b.get("type") == "text":
                                prompt = b.get("text")
                                break
                elif rtype == "assistant":
                    usage = msg.get("usage") or {}
                    out_tokens += usage.get("output_tokens", 0) or 0
                    for b in msg.get("content", []) or []:
                        if not isinstance(b, dict):
                            continue
                        if b.get("type") == "tool_use":
                            tools.append((b.get("name", "?"),
                                          _tool_arg_summary(b.get("input"))))
                        elif b.get("type") == "text" and b.get("text", "").strip():
                            last_text = b["text"]
    except OSError as exc:
        return {"__error__": str(exc)}
    return {
        "agent_type": agent_type,
        "prompt": prompt,
        "tools": tools,
        "last_text": last_text,
        "out_tokens": out_tokens,
    }


# --- render humano ----------------------------------------------------------
C_DIM = "\033[2m"
C_B = "\033[1m"
C_R = "\033[0m"


def _supports_color():
    return sys.stdout.isatty() and os.environ.get("NO_COLOR") is None


def H(s):
    return f"{C_B}{s}{C_R}" if _supports_color() else s


def D(s):
    return f"{C_DIM}{s}{C_R}" if _supports_color() else s


def print_index(runs):
    if not runs:
        print("No se encontró ningún workflow en disco.")
        return
    print(H(f"\n{len(runs)} workflow(s) encontrados "
            f"(más reciente primero):\n"))
    print(f"  {'RUN':<20} {'ESTADO':<14} {'AGENTES':>7}  "
          f"{'DURACIÓN':>9}  {'INICIO':<19}  NOMBRE")
    print("  " + "─" * 92)
    for j, _ in runs:
        st = j.get("status", "?")
        label = STATUS_EMOJI.get(st, st)
        print(f"  {j.get('runId',''):<20} {label:<14} "
              f"{str(j.get('agentCount','?')):>7}  "
              f"{fmt_dur(j.get('durationMs')):>9}  "
              f"{ms_to_local(j.get('startTime')):<19}  "
              f"{j.get('workflowName','')}")
    print()


def render_run(journal, journal_path, full=False, focus_agent=None):
    rid = journal.get("runId", "?")
    status = journal.get("status", "?")
    agents = agents_of(journal)
    buckets = bucketize(agents)

    print(H("\n" + "═" * 96))
    print(H(f"WORKFLOW  {journal.get('workflowName','(sin nombre)')}   "
            f"[{STATUS_EMOJI.get(status, status)}]"))
    print(H("═" * 96))
    print(f"  runId        {rid}      taskId {journal.get('taskId','—')}")
    print(f"  resumen      {trunc(journal.get('summary',''), 110, full)}")
    print(f"  inicio       {ms_to_local(journal.get('startTime'))}"
          f"     duración {fmt_dur(journal.get('durationMs'))}")
    print(f"  modelo       {journal.get('defaultModel','—')}")
    print(f"  agentes      {journal.get('agentCount','?')}"
          f"     tokens {fmt_tokens(journal.get('totalTokens'))}"
          f"     tool-calls {journal.get('totalToolCalls','?')}")
    print(f"  journal      {D(journal_path)}")

    pp = phase_progress(journal)
    if pp:
        print(H("\n  FASES (progreso — hechas/total, siempre todas)"))
        for ph in pp:
            c = ph["counts"]
            print(f"    {str(ph['index']):>2}. {ph['title']:<16} "
                  f"{phase_state(c):<14} {c['done']}/{ph['total']:<3} "
                  f"{counts_brief(c)}")
            if ph["detail"]:
                print(D(f"        {trunc(ph['detail'], 90, full)}"))

    logs = journal.get("logs") or []
    if logs:
        print(H("\n  NARRADOR (log)"))
        for ln in logs:
            print(f"    · {trunc(ln, 110, full)}")

    # recuento por bucket
    counts = "   ".join(
        f"{emoji} {len(buckets[key])} {lbl.lower()}"
        for key, lbl, emoji, _ in BUCKETS if buckets[key])
    print(H("\n  AGENTES  ") + counts)

    # En modo --agent saltamos los listados completos: sólo cabecera + journal.
    if focus_agent:
        _render_journal_section(journal, journal_path, buckets, full, focus_agent)
        print()
        return

    # --- ✅ TERMINADAS + acción tomada ---
    if buckets["done"]:
        print(H(f"\n  ✅ TAREAS TERMINADAS ({len(buckets['done'])})"))
        for a in sorted(buckets["done"], key=lambda x: x.get("index", 0)):
            _print_agent_line(a, full, with_result=True)

    # --- ✖ errores ---
    for key, lbl, emoji in (("error", "CON ERROR", "✖"),
                            ("skipped", "OMITIDOS", "⊘")):
        if buckets[key]:
            print(H(f"\n  {emoji} {lbl} ({len(buckets[key])})"))
            for a in sorted(buckets[key], key=lambda x: x.get("index", 0)):
                _print_agent_line(a, full, with_result=True)

    # --- ⏳ qué queda ---
    pending = buckets["queued"] + buckets["blocked"]
    if pending:
        print(H(f"\n  ⏳ QUÉ QUEDA — pendientes/en cola ({len(pending)})"))
        for a in sorted(pending, key=lambda x: x.get("index", 0)):
            _print_agent_line(a, full, with_result=False)

    # --- ▶ qué se está haciendo ---
    running = buckets["running"]
    if running:
        print(H(f"\n  ▶ EN CURSO AHORA ({len(running)})"))
        for a in sorted(running, key=lambda x: x.get("index", 0)):
            _print_agent_line(a, full, with_result=False, live=True)

    # --- 📓 resumen del journal del agente en curso ---
    _render_journal_section(journal, journal_path, buckets, full, focus_agent)

    # --- 🎯 resultado final ---
    result = journal.get("result")
    if result is not None and not focus_agent:
        print(H("\n  🎯 RESULTADO FINAL (return del workflow)"))
        txt = json.dumps(result, ensure_ascii=False, indent=2)
        lim = 4000 if full else 1200
        for ln in txt[:lim].splitlines():
            print(f"    {ln}")
        if len(txt) > lim:
            print(D(f"    … (+{len(txt)-lim} chars — usa --json o --full)"))
    print()


def _print_agent_line(a, full, with_result, live=False):
    idx = a.get("index", "?")
    label = a.get("label") or a.get("title") or f"agente {idx}"
    phase = a.get("phaseTitle", "")
    meta = (f"{fmt_tokens(a.get('tokens'))}tok · "
            f"{a.get('toolCalls','?')} calls")
    head = f"    [{idx:>2}] {H(label)}  {D('('+phase+')') if phase else ''}  {D(meta)}"
    print(head)
    tool = a.get("lastToolName")
    summ = a.get("lastToolSummary")
    if live:
        elapsed = ""
        if a.get("startedAt"):
            elapsed = f" · activo {fmt_dur((time.time()*1000)-a['startedAt'])}"
        print(f"         {D('→ ahora:')} {tool or '—'}"
              f"{(' · '+trunc(summ,70,full)) if summ else ''}{D(elapsed)}")
    else:
        if tool or summ:
            print(D(f"         · última tool: {tool or '—'}"
                    f"{(' — '+trunc(summ,70,full)) if summ else ''}"))
    if with_result and a.get("resultPreview"):
        print(f"         {D('↳ acción/resultado:')} "
              f"{trunc(a['resultPreview'], 220, full)}")


def _render_journal_section(journal, journal_path, buckets, full, focus_agent):
    rid = journal.get("runId", "?")
    target = None
    label = None

    if focus_agent:
        for a in agents_of(journal):
            if (focus_agent == a.get("agentId")
                    or focus_agent.lower() in (a.get("label") or "").lower()):
                target = a
                break
        if target is None:
            print(H(f"\n  📓 (sin coincidencia para agente '{focus_agent}')"))
            return
        label = "agente seleccionado"
    elif buckets["running"]:
        # el primero en curso (orden por arranque)
        target = sorted(buckets["running"],
                        key=lambda x: x.get("startedAt") or 0)[0]
        label = "AGENTE EN CURSO"
    elif buckets["done"]:
        # workflow inactivo: resume el último agente que terminó
        target = sorted(buckets["done"],
                        key=lambda x: x.get("startedAt") or 0)[-1]
        label = "ÚLTIMO AGENTE FINALIZADO (no hay ninguno en curso)"

    if target is None:
        return

    aid = target.get("agentId")
    tpath = agent_transcript_path(journal_path, rid, aid)
    print(H(f"\n  📓 RESUMEN DEL JOURNAL — {label}"))
    print(f"     [{target.get('index','?')}] "
          f"{H(target.get('label') or aid)}  "
          f"{D('('+target.get('phaseTitle','')+')')}")
    if target.get("promptPreview"):
        print(f"     {D('tarea asignada:')} "
              f"{trunc(target['promptPreview'], 200, full)}")

    summary = summarize_agent_transcript(tpath, full)
    if summary is None:
        print(D(f"     (sin transcript en disco para {aid})"))
        return
    if "__error__" in summary:
        print(D(f"     (error leyendo transcript: {summary['__error__']})"))
        return

    tools = summary["tools"]
    print(f"     {D('tipo:')} {summary.get('agent_type') or '—'}"
          f"   {D('tool-calls en transcript:')} {len(tools)}"
          f"   {D('out-tokens:')} {fmt_tokens(summary['out_tokens'])}")
    if tools:
        print(H("     traza de acciones:"))
        shown = tools if full else tools[:25]
        for i, (name, arg) in enumerate(shown, 1):
            print(f"       {i:>2}. {name}  {D(arg)}")
        if len(tools) > len(shown):
            print(D(f"       … (+{len(tools)-len(shown)} más — usa --full)"))
    if summary["last_text"]:
        print(H("     último texto del agente:"))
        txt = trunc(summary["last_text"], 6000 if full else 600, full)
        for ln in txt.split(" ⏎ "):
            print(f"       {ln}")


# --- JSON mode --------------------------------------------------------------
def run_to_dict(journal, journal_path):
    agents = agents_of(journal)
    buckets = bucketize(agents)
    return {
        "runId": journal.get("runId"),
        "workflowName": journal.get("workflowName"),
        "status": journal.get("status"),
        "startTime": journal.get("startTime"),
        "durationMs": journal.get("durationMs"),
        "agentCount": journal.get("agentCount"),
        "totalTokens": journal.get("totalTokens"),
        "totalToolCalls": journal.get("totalToolCalls"),
        "phases": journal.get("phases"),
        "phaseProgress": phase_progress(journal),
        "logs": journal.get("logs"),
        "journalPath": journal_path,
        "counts": {k: len(v) for k, v in buckets.items()},
        "agents": [
            {
                "index": a.get("index"), "label": a.get("label"),
                "phase": a.get("phaseTitle"), "state": a.get("state"),
                "bucket": bucket_of(a.get("state")),
                "agentId": a.get("agentId"), "model": a.get("model"),
                "tokens": a.get("tokens"), "toolCalls": a.get("toolCalls"),
                "lastToolName": a.get("lastToolName"),
                "lastToolSummary": a.get("lastToolSummary"),
                "resultPreview": a.get("resultPreview"),
                "promptPreview": a.get("promptPreview"),
            }
            for a in sorted(agents, key=lambda x: x.get("index", 0))
        ],
        "result": journal.get("result"),
    }


# --- render Markdown (para mostrar bonito en la UI de Claude Code) ----------
def cell(text, n, full=False):
    """Celda de tabla: trunca y escapa pipes/saltos."""
    return trunc(text, n, full).replace("|", "\\|")


def md_inline(text, full=False, n=200):
    return trunc(text, n, full)


def _md_agent_table(agents, full, with_result):
    if not agents:
        return ""
    if with_result:
        head = ("| # | Agente | Fase | tok | calls | Acción / resultado |\n"
                "|--:|---|---|--:|--:|---|")
    else:
        head = ("| # | Agente | Fase | Estado | tok | calls | "
                "Ahora / última tool |\n|--:|---|---|---|--:|--:|---|")
    rows = []
    for a in sorted(agents, key=lambda x: x.get("index", 0)):
        idx = a.get("index", "?")
        label = cell(a.get("label") or a.get("title") or f"agente {idx}", 40, full)
        phase = cell(a.get("phaseTitle", ""), 18, full)
        tok = fmt_tokens(a.get("tokens"))
        calls = a.get("toolCalls", "?")
        if with_result:
            rp = cell(a.get("resultPreview") or a.get("lastToolSummary") or "",
                      160, full)
            rows.append(f"| {idx} | {label} | {phase} | {tok} | {calls} | {rp} |")
        else:
            st = cell(a.get("state", ""), 10, full)
            now = a.get("lastToolName") or "—"
            summ = a.get("lastToolSummary")
            now_s = cell(now + (f" — {summ}" if summ else ""), 90, full)
            rows.append(f"| {idx} | {label} | {phase} | {st} | {tok} | "
                        f"{calls} | {now_s} |")
    return head + "\n" + "\n".join(rows) + "\n"


def print_index_md(runs):
    if not runs:
        print("_No se encontró ningún workflow en disco._")
        return
    print(f"## Workflows encontrados ({len(runs)})\n")
    print("| Run | Estado | Agentes | Duración | Inicio | Nombre |")
    print("|-----|--------|--------:|---------:|--------|--------|")
    for j, _ in runs:
        st = j.get("status", "?")
        print(f"| `{j.get('runId','')}` | {STATUS_EMOJI.get(st, st)} | "
              f"{j.get('agentCount','?')} | {fmt_dur(j.get('durationMs'))} | "
              f"{ms_to_local(j.get('startTime'))} | "
              f"{cell(j.get('workflowName',''), 40)} |")
    print()


def _md_journal_section(journal, journal_path, buckets, full, focus_agent):
    rid = journal.get("runId", "?")
    target = None
    label = None
    if focus_agent:
        for a in agents_of(journal):
            if (focus_agent == a.get("agentId")
                    or focus_agent.lower() in (a.get("label") or "").lower()):
                target = a
                break
        if target is None:
            print(f"\n### 📓 (sin coincidencia para agente `{focus_agent}`)")
            return
        label = "agente seleccionado"
    elif buckets["running"]:
        target = sorted(buckets["running"],
                        key=lambda x: x.get("startedAt") or 0)[0]
        label = "AGENTE EN CURSO"
    elif buckets["done"]:
        target = sorted(buckets["done"],
                        key=lambda x: x.get("startedAt") or 0)[-1]
        label = "último agente finalizado (no hay ninguno en curso)"
    if target is None:
        return
    aid = target.get("agentId")
    tpath = agent_transcript_path(journal_path, rid, aid)
    print(f"\n### 📓 Journal — {label}\n")
    print(f"**[{target.get('index','?')}] `{target.get('label') or aid}`**  "
          f"({target.get('phaseTitle','')})\n")
    if target.get("promptPreview"):
        print(f"**Tarea asignada:** {md_inline(target['promptPreview'], full, 260)}\n")
    summary = summarize_agent_transcript(tpath, full)
    if not summary:
        print(f"_(sin transcript en disco para {aid})_")
        return
    if "__error__" in summary:
        print(f"_(error leyendo transcript: {summary['__error__']})_")
        return
    tools = summary["tools"]
    print(f"_tipo: {summary.get('agent_type') or '—'} · "
          f"tool-calls: {len(tools)} · "
          f"out-tokens: {fmt_tokens(summary['out_tokens'])}_\n")
    if tools:
        print("**Traza de acciones:**\n")
        shown = tools if full else tools[:25]
        for i, (name, arg) in enumerate(shown, 1):
            print(f"{i}. `{name}` — {md_inline(arg, full, 100)}")
        if len(tools) > len(shown):
            print(f"… (+{len(tools)-len(shown)} más — usa `--full`)")
    if summary["last_text"]:
        print("\n**Último texto del agente:**\n")
        txt = trunc(summary["last_text"], 6000 if full else 700, full)
        for ln in txt.split(" ⏎ "):
            print(f"> {ln}")


def render_run_md(journal, journal_path, full=False, focus_agent=None):
    rid = journal.get("runId", "?")
    status = journal.get("status", "?")
    agents = agents_of(journal)
    buckets = bucketize(agents)

    print(f"## 🧩 `{journal.get('workflowName','(sin nombre)')}` — "
          f"{STATUS_EMOJI.get(status, status)}\n")
    print(f"- **runId**: `{rid}`  ·  **taskId**: `{journal.get('taskId','—')}`")
    print(f"- **inicio**: {ms_to_local(journal.get('startTime'))}  ·  "
          f"**duración**: {fmt_dur(journal.get('durationMs'))}")
    print(f"- **modelo**: `{journal.get('defaultModel','—')}`")
    print(f"- **agentes**: {journal.get('agentCount','?')}  ·  "
          f"**tokens**: {fmt_tokens(journal.get('totalTokens'))}  ·  "
          f"**tool-calls**: {journal.get('totalToolCalls','?')}")
    if journal.get("summary"):
        print(f"- **resumen**: {md_inline(journal['summary'], full, 240)}")
    print(f"- **journal**: `{journal_path}`")

    pp = phase_progress(journal)
    if pp:
        print("\n**Fases (progreso — todas, hechas/total)**\n")
        print("| # | Fase | Estado | Hechas | Total | Agentes | Descripción |")
        print("|--:|------|--------|------:|------:|---------|-------------|")
        for ph in pp:
            c = ph["counts"]
            print(f"| {ph['index']} | {cell(ph['title'], 24)} | "
                  f"{phase_state(c)} | {c['done']} | {ph['total']} | "
                  f"{counts_brief(c)} | {cell(ph['detail'], 60, full)} |")
    logs = journal.get("logs") or []
    if logs:
        print("\n**Narrador**")
        for ln in logs:
            print(f"- {md_inline(ln, full, 200)}")

    counts = "  ·  ".join(f"{emoji} {len(buckets[k])} {lbl.lower()}"
                          for k, lbl, emoji, _ in BUCKETS if buckets[k])
    print(f"\n**Agentes:** {counts}")

    if focus_agent:
        _md_journal_section(journal, journal_path, buckets, full, focus_agent)
        print()
        return

    if buckets["done"]:
        print(f"\n### ✅ Tareas terminadas ({len(buckets['done'])})\n")
        print(_md_agent_table(buckets["done"], full, with_result=True))
    for key, lbl, emoji in (("error", "Con error", "✖"),
                            ("skipped", "Omitidos", "⊘")):
        if buckets[key]:
            print(f"\n### {emoji} {lbl} ({len(buckets[key])})\n")
            print(_md_agent_table(buckets[key], full, with_result=True))
    pending = buckets["queued"] + buckets["blocked"]
    if pending:
        print(f"\n### ⏳ Qué queda — pendientes/en cola ({len(pending)})\n")
        print(_md_agent_table(pending, full, with_result=False))
    if buckets["running"]:
        print(f"\n### ▶ En curso ahora ({len(buckets['running'])})\n")
        print(_md_agent_table(buckets["running"], full, with_result=False))

    _md_journal_section(journal, journal_path, buckets, full, None)

    result = journal.get("result")
    if result is not None:
        print("\n### 🎯 Resultado final\n")
        txt = json.dumps(result, ensure_ascii=False, indent=2)
        lim = 6000 if full else 1500
        print("```json")
        print(txt[:lim] + ("" if len(txt) <= lim
                           else f"\n… (+{len(txt)-lim} chars — usa --json o --full)"))
        print("```")
    print()


# --- selección de runs ------------------------------------------------------
def pick_runs(runs, args):
    if args.run:
        sel = [(j, p) for j, p in runs
               if args.run.lower() in (j.get("runId", "").lower()
                                       + " " + j.get("workflowName", "").lower())]
        return sel or []
    if args.active:
        return [(j, p) for j, p in runs if j.get("status") == "running"]
    if args.all:
        return runs
    # default: el activo si lo hay, si no el más reciente
    active = [(j, p) for j, p in runs if j.get("status") == "running"]
    if active:
        return active[:1]
    return runs[:1]


def main():
    ap = argparse.ArgumentParser(
        description="Estado de los workflows del Workflow tool de Claude Code.")
    ap.add_argument("--root", default=DEFAULT_ROOT,
                    help="dir de proyectos (def: ~/.claude/projects)")
    ap.add_argument("--list", action="store_true", help="sólo el índice de runs")
    ap.add_argument("--all", action="store_true", help="informe de todos los runs")
    ap.add_argument("--active", action="store_true",
                    help="sólo runs en estado 'running'")
    ap.add_argument("--run", help="runId o substring de nombre")
    ap.add_argument("--agent", help="agentId o substring de label a inspeccionar")
    ap.add_argument("--full", action="store_true", help="no truncar previews")
    ap.add_argument("--json", action="store_true", help="salida JSON")
    ap.add_argument("--markdown", "--md", action="store_true", dest="markdown",
                    help="salida Markdown (tablas/cabeceras para la UI)")
    args = ap.parse_args()

    if not os.path.isdir(args.root):
        print(f"No existe el directorio de proyectos: {args.root}",
              file=sys.stderr)
        sys.exit(2)

    runs = discover(args.root)

    if args.json and not (args.run or args.all or args.active):
        # json sin selección -> índice completo
        print(json.dumps([run_to_dict(j, p) for j, p in runs],
                         ensure_ascii=False, indent=2))
        return

    if args.list:
        (print_index_md if args.markdown else print_index)(runs)
        return

    if not runs:
        msg = ("_No se encontró ningún workflow en disco._" if args.markdown
               else "No se encontró ningún workflow en disco "
               f"(busqué en {args.root}/*/*/workflows/wf_*.json).")
        print(msg)
        return

    selected = pick_runs(runs, args)
    if not selected:
        print("Ningún run coincide con el filtro.\n")
        (print_index_md if args.markdown else print_index)(runs)
        return

    if args.json:
        print(json.dumps([run_to_dict(j, p) for j, p in selected],
                         ensure_ascii=False, indent=2))
        return

    # índice arriba como contexto si hay más de uno
    if len(runs) > 1 and not args.agent:
        (print_index_md if args.markdown else print_index)(runs)

    for j, p in selected:
        if args.markdown:
            render_run_md(j, p, full=args.full, focus_agent=args.agent)
        else:
            render_run(j, p, full=args.full, focus_agent=args.agent)


if __name__ == "__main__":
    try:
        main()
    except BrokenPipeError:
        pass
    except KeyboardInterrupt:
        sys.exit(130)
