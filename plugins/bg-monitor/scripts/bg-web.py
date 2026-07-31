#!/usr/bin/env python3
"""bg-web.py — monitor web local de los workflows del Workflow tool.

Sirve en 127.0.0.1 una SPA + API JSON sobre los mismos datos que
bg-monitor.py (que importa como módulo — ahí vive todo el parsing).

Uso:
  bg-web.py                    # sirve en foreground (Ctrl-C para parar)
  bg-web.py --ensure           # arranca en background si no corre ya
  bg-web.py --stop | stop      # para el servidor
  bg-web.py --port N --root D  # puerto / raíz de datos alternativos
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

VERSION = "0.5.0"
DEFAULT_PORT = 8378
MAX_BLOB = 8192  # caracteres máx. de un input/output de tool en la API (spec: 8 KB)
# Tope del script .js que sirve /api/run/<id>/script. El mayor del árbol real
# ronda los 61 KB, así que 512 KB es holgado y a la vez impide que un fichero
# absurdo se cargue entero en memoria y se meta en una respuesta JSON.
MAX_SCRIPT = 512 * 1024
HERE = os.path.dirname(os.path.abspath(__file__))


def _load_ws():
    spec = importlib.util.spec_from_file_location(
        "bg_monitor", os.path.join(HERE, "bg-monitor.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ws = _load_ws()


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
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                valid += 1
                try:
                    ts = rec.get("timestamp")
                    tse = ws.parse_ts(ts)
                    if tse is not None:
                        if out["firstTs"] is None:
                            out["firstTs"] = tse
                        out["lastTs"] = tse
                    rtype = rec.get("type")
                    msg = rec.get("message") or {}
                    if not isinstance(msg, dict):
                        msg = {}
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
                        if not isinstance(usage, dict):
                            usage = {}
                        out["outTokens"] += usage.get("output_tokens", 0) or 0
                        for b in (content if isinstance(content, list) else []):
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
                except (AttributeError, TypeError, KeyError):
                    continue
    # ValueError además de OSError: un transcript pillado a medio escribir
    # puede cortar un carácter multibyte y UnicodeDecodeError es ValueError.
    # 'errors=replace' ya lo evita hoy, pero la promesa del docstring ("nunca
    # lanza") tiene que estar en el except, no en un kwarg del open.
    except (OSError, ValueError) as exc:
        out["error"] = str(exc)
        return out
    if valid == 0:
        out["error"] = "transcript ilegible o vacío"
    return out


class TranscriptCache(object):
    """Cache de parse_transcript_full por (mtime, size, full) — un poll cada
    2 s no debe re-parsear transcripts de MB que no cambiaron.

    Delega en ws.FileCache, el mismo mecanismo que cachea el parser del
    inspector: sello (mtime_ns, size), LRU ACOTADA (esto antes era un dict sin
    tope en un proceso que vive días: una entrada por cada agente que alguien
    abriera, para siempre) y thread-safe. Cuando el fichero no se puede sellar
    —ruta con un NUL, que sube `stat: embedded null character`, un ValueError
    que NO es OSError— FileCache cae directamente al parser, que sí lo aguanta
    (os.path.exists() devuelve False y el error va en su campo). Sin ese
    camino, la excepción subía por do_GET, el hilo del handler moría y el
    cliente se quedaba sin respuesta: conexión cortada, ni siquiera un 500.
    """

    def __init__(self, maxsize=ws.TRANSCRIPT_CACHE_MAX):
        self._c = ws.FileCache(maxsize)

    def get(self, path, full=False):
        return self._c.get(path, ("full", bool(full)),
                           lambda: parse_transcript_full(path, full))

    def stats(self):
        return self._c.stats()


CACHE = TranscriptCache()


# Límites de la lectura COMPLETA (?full=1) de un .output de tarea. La lectura
# recortada por defecto ya usa los límites de fábrica de
# ws.read_task_output_tail (TASK_TAIL_MAX_LINES/TASK_TAIL_MAX_CHARS, 200/8000):
# de ahí que api_task() la llame SIN pasar límites para el caso normal. Para
# 'full' no hay contrato de "sin límite" -- un .output puede ser un log de
# horas -- así que se le pasan límites igual de generosos que MAX_SCRIPT (el
# tope del .js completo), sólo que en líneas/caracteres en vez de bytes.
TASK_TAIL_FULL_MAX_LINES = 10 ** 9  # en la práctica, "todas las líneas"
TASK_TAIL_FULL_MAX_CHARS = 2 * 1024 * 1024  # 2 MB, mismo orden que MAX_SCRIPT


def _read_task_output(path, full=False):
    """(texto, truncated) del .output de una tarea -- SIEMPRE vía
    ws.read_task_output_tail (nunca una lectura nueva): 'full' sólo cambia los
    límites que se le pasan, no el lector."""
    if full:
        return ws.read_task_output_tail(path, TASK_TAIL_FULL_MAX_LINES,
                                        TASK_TAIL_FULL_MAX_CHARS)
    return ws.read_task_output_tail(path)


class TaskOutputCache(object):
    """Cache de _read_task_output por (mtime, size, full) -- mismo mecanismo
    y mismo motivo que TranscriptCache: la vista de una tarea puede seguir
    sondeando cada 2 s mientras está 'running', y su .output no cambia entre
    dos ticks casi siempre."""

    def __init__(self, maxsize=ws.TRANSCRIPT_CACHE_MAX):
        self._c = ws.FileCache(maxsize)

    def get(self, path, full=False):
        return self._c.get(path, ("full", bool(full)),
                           lambda: _read_task_output(path, full))


TASK_CACHE = TaskOutputCache()


def _name_fields(name, run_id):
    """(name, hasName) — nombre pintable + si es un título de verdad.

    El nombre de un run sale del script .js persistido (runs vivos) o de
    `workflowName` (journal final); cuando no hay ninguno de los dos, el
    inspector rellena con el propio runId. 'name' siempre trae algo que se
    puede pintar, y 'hasName' dice si eso es un título real o el uid de
    relleno, para que la UI degrade con honestidad («sin nombre») en vez de
    disfrazar un uid de nombre de workflow.

    **hasName NO es hasScript**, y confundirlos fue una mentira real de la UI
    (pintaba «sin script» leyendo esta bandera). Los dos hechos divergen en los
    dos sentidos, con casos en el árbol real: un run terminado sin
    `workflowName` cuya sesión SÍ conservó el .js, y un run vivo cuyo .js
    existe pero no declara `name`. Si lo que quieres saber es si hay fuente que
    enseñar, pregunta por _has_script().
    """
    real = bool(name) and name != run_id
    return (name if real else run_id), real


def _has_script(session, run_id):
    """¿Conserva este run su .js persistido? Hecho INDEPENDIENTE de hasName.

    Cuesta un glob por llamada, así que va en los payloads de UN run
    (/api/run/<id>, que la vista abierta refresca cada 2 s: un glob) y no en
    /api/index, donde serían tantos globs como runs en disco cada 2 s para
    pintar algo que el dashboard no enseña. El dashboard sólo afirma lo que
    sabe sin tocar disco: si hay nombre o no.
    """
    return ws.script_path_of(session, run_id) is not None


def _agent_label(label, agent_id):
    """Etiqueta pintable de un agente, o None si no dice nada que el uid no diga.

    Misma honestidad que con el nombre del run: cuando no hay label —o el label
    ES el propio agentId— devolvemos None para que la vista pinte el uid UNA
    vez, en vez de repetirlo a los dos lados como si fuera un nombre. Se aplica
    en los cuatro sitios que publican una etiqueta (run vivo, run final y sus
    dos vistas de agente) para que las dos vistas del MISMO agente no
    discrepen.
    """
    if not label or label == agent_id:
        return None
    return label


def _live_session_dir(m):
    """<sesión> de un run vivo: m['dir'] es <sesión>/subagents/workflows/<runId>."""
    return os.path.dirname(os.path.dirname(os.path.dirname(m["dir"])))


def _live_elapsed_s(m, now=None):
    """Segundos transcurridos de un run vivo, o None si no hay ni un timestamp.

    El journal vivo NO lleva timestamps (los eventos started/result van sin
    fecha), así que el único reloj del run son los transcripts de sus agentes:
    tomamos el arranque más temprano de todos ellos. Si ningún agente tiene
    fecha (transcript ausente o corrupto) devolvemos None — el run lleva
    corriendo un rato, pero no sabemos cuánto y no lo inventamos.
    """
    starts = [d.get("start_ts") for d in (m.get("details") or {}).values()
              if isinstance(d, dict) and d.get("start_ts")]
    if not starts:
        return None
    return max(0, int((now if now is not None else time.time()) - min(starts)))


def _session_index_card(s, now):
    """Card ligera de una sesión de subagentes PUROS para /api/index — mismo
    nivel de detalle que una card de run activo (agregados, no el listado de
    agentes: eso vive en /api/run/<session>). 'id'/'label' siguen el mismo
    patrón que runId/name en las cards de workflow: 'id' es lo que hay que
    pasarle a /api/run/<id>, 'label' es lo pintable (el cwd de la sesión —
    una sesión de subagentes puros nunca tiene un nombre de workflow que
    ofrecer, así que no hay hasName que fingir aquí)."""
    return {"kind": "subagent-session", "id": s.get("session"),
            "label": s.get("cwd"), "session": s.get("session"),
            "cwd": s.get("cwd"),
            "agentCount": len(s.get("agents") or []),
            "running": len(s.get("running") or []),
            "silent": len(s.get("silent") or []),
            "done": len(s.get("done") or {}),
            "lastActivityS": ws.live_activity_age_s(s, now),
            "elapsedS": s.get("elapsedS")}


def api_index(root, window, silent_sec=ws.AGENT_SILENT_SEC, tmp_root=None,
             history_limit=ws.DEFAULT_HISTORY_LIMIT,
             running_sec=ws.TASK_RUNNING_SEC):
    """Runs activos (journal vivo) + histórico (journal final), sin duplicar:
    si un runId está vivo, gana el vivo y no aparece en history. Además, las
    dos fuentes de agentes VIVOS que no son un run de Workflow: las sesiones
    de subagentes PUROS (Agent/Task tool) y la lista plana que las cruza con
    los runs — ninguna de las dos se reparsea aquí, ambas ya las calculó el
    inspector (discover_subagent_sessions/flat_agents). Y las tareas BACKGROUND
    (Bash run_in_background=true): cualquier estado (running/done/failed) —
    a diferencia de la vista viva del CLI (live_bg_tasks()), que sólo enseña
    las 'running' dentro de la ventana, el dashboard tiene su propia sección
    «Tareas» con histórico incluido.

    ACOTADO desde tarea 17/v0.4.0 (antes: el censo COMPLETO, cualquiera que
    fuese su tamaño): `ws.discover_bg_tasks()` recibe `since=`
    `ws._midnight_today(now)` (gate de "hoy": nunca una tarea 'running'
    huérfana de ayer) y `limit=history_limit` (tope de recuento). Antes de
    esto, cada tick de 2 s del dashboard reparseaba TODOS los .output del
    árbol — ~1054 en el árbol real, con ~174 que ni siquiera eran tareas
    Bash (agent-ids, ver `ws._BG_AGENT_OUTPUT_RE`, ya excluidos por
    `discover_bg_tasks()` mismo) — vía `session_task_info()` sobre la sesión
    padre de CADA uno. Con since+limit el enriquecimiento pasa a ser
    O(history_limit), no O(censo): una tarea más allá del tope sigue
    alcanzable por id vía `/api/task/<id>` (`ws.find_bg_tasks()`, sin este
    tope). Una tarea que YA figura en `act` (agente/run vivo) no se excluye
    aquí — son fuentes independientes, cada una con su propia sección en el
    payload.

    Fix v0.4 (F1, review real): ese `limit=history_limit` se aplica sobre
    TODAS las tareas de hoy (running+done+failed) ordenadas por actividad,
    así que en una sesión concurrida >= history_limit tareas TERMINADAS más
    recientes que una que SIGUE corriendo la desplazan fuera del top-N y la
    tarea viva desaparece del payload — el lane "en curso" del dashboard
    (`tasksRunning` en la SPA, filtrado client-side sobre `t.state==
    "running"`) la pierde aunque siga viva. `tasks` ahora es la UNIÓN de
    `ws.running_bg_tasks()` (censo COMPLETO de 'running' ahora mismo, sin
    tope — ver su docstring: barato porque 'running' exige actividad <=
    task_running_sec, una ventana minúscula) con el histórico acotado de
    siempre, dedupe por taskid (gana la entrada de running_bg_tasks() si
    ambas listas traen la misma tarea). La FORMA del payload no cambia —
    sigue siendo `tasks: [...]`, la SPA sigue partiéndolo en "en curso"/
    "reciente" por `t.state` sin tocar JS — sólo que ahora ninguna tarea
    'running' de verdad puede faltar por el cap.

    'silent_sec' (tarea 16, F1) es el umbral running/silent, resuelto una vez
    en main() desde .claude/bg-monitor.local.md y pasado explícito en CADA
    llamada — el dashboard sondea esto cada 2 s, así que "resuelto una vez"
    tiene que decir "una vez por arranque del servidor", no "una vez por
    tick": un servidor vivo no relee el fichero de settings a media marcha.
    'tmp_root' (tarea 14), 'history_limit' (tarea 17) y 'running_sec'
    (tarea 18/v0.4.x, umbral running/ended de una tarea SIN notificación —
    ver ws._bg_task_state()) siguen la MISMA regla: se resuelven una vez en
    main() (CLI > .claude/bg-monitor.local.md > autodetección/default) y
    viajan aquí ya resueltos — nunca se relee el settings file por request.

    ACOTADO además desde v0.4.x (tarea perf): 'active' y 'sessions' se
    calculan UNA vez cada uno y se reutilizan para las tres secciones que
    los necesitan ('act', 'subs' y 'flat') en vez de que cada sección
    dispare su propio discover_active()/discover_subagent_sessions() —
    antes, 'flat' llamaba a flat_agents(root, ...), que internamente
    REPETÍA ambos discovery ya hechos arriba, así que el censo de
    subagentes puros (el más caro: summariza transcripts) se pagaba DOS
    veces por tick. ws.flat_agents_from(active, sessions) hace el mismo
    transform que ws.flat_agents() pero sobre listas ya calculadas, sin
    tocar disco otra vez."""
    active = ws.discover_active(root, window, silent_sec=silent_sec)
    sessions = ws.discover_subagent_sessions(root, window,
                                             silent_sec=silent_sec)
    active_ids = set()
    act = []
    now = time.time()
    for m in active:
        active_ids.add(m["runId"])
        name, has_name = _name_fields(m["name"], m["runId"])
        act.append({"runId": m["runId"], "name": name, "hasName": has_name,
                    # 'agents' = censo por transcripts en disco, no líneas del
                    # journal vivo: un journal congelado no puede seguir
                    # decidiendo cuántos agentes tiene el run (ver _live_model)
                    "agents": len(m["order"]), "done": len(m["done"]),
                    "running": len(m["running"]),
                    # los que ni escriben ni han dado 'result': se cuentan
                    # aparte porque decir que están "en curso" es mentira
                    "silent": len(m.get("silent") or []),
                    # actividad REAL (journal + transcripts), por el accesor
                    # del inspector: aquí no se vuelve a mirar el disco, y
                    # m["mtime"] —el último hand-off— no se publica jamás.
                    "lastActivityS": ws.live_activity_age_s(m, now),
                    "elapsedS": _live_elapsed_s(m, now),
                    "phases": m["phases"]})
    hist = []
    for j, _p in ws.discover(root):
        rid = j.get("runId")
        if rid in active_ids:
            continue
        name, has_name = _name_fields(j.get("workflowName"), rid)
        hist.append({"runId": rid, "name": name, "hasName": has_name,
                     "status": j.get("status"),
                     "agentCount": j.get("agentCount"),
                     "durationMs": j.get("durationMs"),
                     "startTime": j.get("startTime"),
                     "totalTokens": j.get("totalTokens")})
    subs = [_session_index_card(s, now) for s in sessions]
    flat = [ws.flat_agent_to_dict(e, now)
            for e in ws.flat_agents_from(active, sessions)]
    # Unión running-set-primero + histórico acotado, dedupe por taskid — ver
    # el docstring de arriba (Fix v0.4/F1): garantiza que NINGUNA tarea
    # 'running' de verdad falte del payload por el cap de history_limit.
    running_now = ws.running_bg_tasks(tmp_root=tmp_root, projects_root=root,
                                      now=now, running_sec=running_sec,
                                      window_sec=window)
    history_tasks = ws.discover_bg_tasks(tmp_root=tmp_root,
                                         projects_root=root,
                                         window_sec=window, now=now,
                                         since=ws._midnight_today(now),
                                         limit=history_limit,
                                         running_sec=running_sec)
    seen_taskids = set()
    tasks = []
    for t in running_now + history_tasks:
        tid = t.get("taskid")
        if tid in seen_taskids:
            continue
        seen_taskids.add(tid)
        tasks.append(ws.bg_task_to_dict(t, now))
    return {"active": act, "history": hist,
            "subagentSessions": subs, "flatAgents": flat, "tasks": tasks}


def _find_live(root, window, run_id, silent_sec=ws.AGENT_SILENT_SEC):
    for m in ws.discover_active(root, window, silent_sec=silent_sec):
        if m["runId"] == run_id:
            return m
    return None


def _find_final(root, run_id):
    for j, p in ws.discover(root):
        if j.get("runId") == run_id:
            return j, p
    return None, None


def _find_subagent_session(root, window, session_id,
                           silent_sec=ws.AGENT_SILENT_SEC):
    """La sesión de discover_subagent_sessions() cuyo id es 'session_id', o
    None. Igual que _find_live: sólo hay censo VIVO — un subagente puro no
    tiene journal final del que reconstruir historia, así que fuera de la
    ventana activa la sesión deja de existir para la API, exactamente como
    deja de existir para el CLI."""
    for s in ws.discover_subagent_sessions(root, window, silent_sec=silent_sec):
        if s.get("session") == session_id:
            return s
    return None


def _live_run_payload(m):
    """Payload de un run EN MARCHA, reconstruido del journal vivo.

    Dos honestidades que la vista necesita: 'label' se queda en None cuando el
    prompt del agente no declara rol (repetir el agentId como si fuera nombre
    sólo pinta el uid dos veces), y 'durationMs' sigue siendo None porque un
    run vivo no tiene duración final — el tiempo que lleva va en 'elapsedS'.

    Y una tercera: los agentes son TRES estados, no dos. 'done' lo dice el
    journal vivo; el resto se parte entre 'running' (escribió hace poco) y
    'silent' (tiene transcript, no ha escrito desde hace >= AGENT_SILENT_SEC y
    nadie ha registrado su 'result'). Pintar a un agente callado como si
    estuviera trabajando es lo que hacía que cuatro agentes terminados a las
    10:04 saliesen «activos desde hace 1h41m».
    """
    now = time.time()
    agents = []
    quiet = set(m.get("silent") or [])
    for i, aid in enumerate(m["order"], 1):
        det = m["details"].get(aid, {})
        running = aid in m["running"]
        silent = aid in quiet
        state = "running" if running else "silent" if silent else "done"
        lt = det.get("last_tool")
        agents.append({
            "agentId": aid, "index": i,
            "label": _agent_label(det.get("role"), aid),
            "phase": "", "state": state, "bucket": state,
            "type": det.get("type"), "tokens": det.get("tokens") or 0,
            "calls": det.get("calls") or 0,
            "lastTool": lt[0] if lt else None,
            "lastToolSummary": lt[1] if lt else None,
            "result": None if running or silent else det.get("result"),
            "promptPreview": det.get("prompt"),
            "activeForS": (int(now - det["start_ts"])
                           if running and det.get("start_ts") else None),
            # cuánto lleva callado; None si no está callado o no hay reloj
            "silentForS": det.get("silence_s") if silent else None})
    name, has_name = _name_fields(m["name"], m["runId"])
    return {"live": True, "runId": m["runId"], "name": name,
            "hasName": has_name,
            # el .js de un run vivo se busca en su sesión VIVA, no en la del
            # journal final obsoleto que pueda arrastrar de un resume
            "hasScript": _has_script(_live_session_dir(m), m["runId"]),
            "status": "running", "startTime": None, "durationMs": None,
            "elapsedS": _live_elapsed_s(m, now),
            "agentCount": len(agents),
            "totalTokens": sum(a["tokens"] for a in agents),
            "totalToolCalls": sum(a["calls"] for a in agents),
            "model": None, "taskId": None,
            # misma fuente que el índice: la actividad real del run, no el
            # mtime del journal (que sólo se mueve en los hand-off)
            "lastActivityS": ws.live_activity_age_s(m, now),
            "phases": [{"index": i + 1, "title": t, "detail": "",
                        "total": None, "counts": None}
                       for i, t in enumerate(m["phases"])],
            # misma FORMA que el payload final: un run vivo no tiene
            # workflowProgress que leer, así que aquí nunca hay nada que
            # explicar, pero la vista no debe preguntarse de qué payload viene
            "error": None,
            "logs": [], "agents": agents, "result": None}


def _final_run_payload(j, path):
    d = ws.run_to_dict(j, path)
    agents = [{"agentId": a["agentId"], "index": a["index"],
               "label": _agent_label(a["label"], a["agentId"]),
               "phase": a["phase"] or "",
               "state": a["state"], "bucket": a["bucket"],
               "type": a.get("model"), "tokens": a.get("tokens") or 0,
               "calls": a.get("toolCalls") or 0,
               "lastTool": a.get("lastToolName"),
               "lastToolSummary": a.get("lastToolSummary"),
               "result": a.get("resultPreview"),
               "promptPreview": a.get("promptPreview"), "activeForS": None,
               # un run terminado no tiene agentes "callados": su journal
               # final ya dice el estado de cada uno. Campo presente para que
               # la vista no tenga que saber de qué payload viene.
               "silentForS": None}
              for a in d["agents"]]
    phases = [{"index": ph["index"], "title": ph["title"],
               "detail": ph["detail"], "total": ph["total"],
               "counts": ph["counts"]} for ph in d["phaseProgress"]]
    name, has_name = _name_fields(d["workflowName"], d["runId"])
    return {"live": False, "runId": d["runId"], "name": name,
            "hasName": has_name,
            "hasScript": _has_script(ws.session_dir_of(path), d["runId"]),
            "status": d["status"], "startTime": d["startTime"],
            "durationMs": d["durationMs"], "elapsedS": None,
            "agentCount": d["agentCount"],
            "totalTokens": d["totalTokens"],
            "totalToolCalls": d["totalToolCalls"],
            "model": j.get("defaultModel"), "taskId": j.get("taskId"),
            "lastActivityS": None, "phases": phases,
            # error de DATOS = campo, no status (misma regla que /api/.../agent
            # y /script): el journal está ahí y se sirve entero, pero si su
            # workflowProgress no se puede recorrer la vista tiene que decirlo
            # en vez de pintar un run de cero agentes como si fuera un hecho.
            "error": d.get("progressError"),
            "logs": d["logs"] or [], "agents": agents,
            "result": d["result"]}


def _session_run_payload(s):
    """Payload de una sesión de subagentes PUROS con la MISMA forma que un
    run de Workflow (kind:"subagent-session" es la única marca distinta), así
    que vRun() la renderiza sin una vista aparte — 'reuse the run layout' del
    encargo. Dos cosas que NO son un dato ausente sino un hecho de esta
    unidad: 'phases' siempre vacío (ningún subagente puro declara fases) y
    'hasScript' siempre False (el .js persistido es cosa del Workflow tool;
    aquí no hay sesión de script que buscar, así que ni se glob-ea).

    ws.subagent_session_to_dict() ya deja los agentes con la forma final
    (index/agentId/state/bucket/label/agentType/...); esto sólo renombra
    campos al vocabulario que vRun ya conoce (type/calls/lastTool/...), igual
    que _live_run_payload/_final_run_payload hacen con SUS fuentes."""
    now = time.time()
    d = ws.subagent_session_to_dict(s, now)
    agents = [{
        "agentId": a["agentId"], "index": a["index"],
        "label": _agent_label(a.get("label"), a["agentId"]),
        "phase": "", "state": a["state"], "bucket": a["bucket"],
        "type": a.get("agentType"), "tokens": a.get("tokens") or 0,
        "calls": a.get("toolCalls") or 0,
        "lastTool": a.get("lastToolName"),
        "lastToolSummary": a.get("lastToolSummary"),
        # un subagente puro no tiene journal -> no hay 'result' de texto
        # que enseñar aquí (a diferencia de un agente de run de Workflow)
        "result": None,
        "promptPreview": a.get("promptPreview"),
        "activeForS": a.get("activeForS"),
        "silentForS": a.get("silentForS")}
        for a in (d.get("agents") or [])]
    label = d.get("cwd")
    return {"live": True, "kind": "subagent-session",
            "runId": d["session"], "name": label or d["session"],
            "hasName": bool(label),
            "hasScript": False,
            "status": "running", "startTime": None, "durationMs": None,
            "elapsedS": d.get("elapsedS"),
            "agentCount": d.get("agentCount") or 0,
            "totalTokens": sum(a["tokens"] for a in agents),
            "totalToolCalls": sum(a["calls"] for a in agents),
            "model": None, "taskId": None,
            "lastActivityS": d.get("lastActivityS"),
            "phases": [],
            "error": None,
            "logs": [], "agents": agents, "result": None}


def api_run(root, window, run_id, silent_sec=ws.AGENT_SILENT_SEC):
    m = _find_live(root, window, run_id, silent_sec=silent_sec)
    if m:
        return _live_run_payload(m)
    j, p = _find_final(root, run_id)
    if j:
        return _final_run_payload(j, p)
    s = _find_subagent_session(root, window, run_id, silent_sec=silent_sec)
    if s:
        return _session_run_payload(s)
    return None


def api_agent(root, window, run_id, agent_id, full=False,
             silent_sec=ws.AGENT_SILENT_SEC):
    """Transcript de un agente. 'label' es None cuando no hay más nombre que el
    propio agentId (que el cliente ya tiene): no lo repetimos disfrazado.

    'live' es m['running'], que ya excluye a los agentes callados: la cabecera
    de la vista no puede poner «▶ en curso» sobre un transcript cuya última
    línea es de hace hora y media.

    Busca en TRES sitios, en este orden: un run de Workflow vivo, un journal
    final, y —si ninguno de los dos conoce 'run_id'— una sesión de
    subagentes PUROS con ese id, cuyo transcript vive en
    <session>/subagents/agent-<id>.jsonl (subagent_agent_files()). Orden
    DISTINTO del de find_agent_hits() del inspector (vivo → sesiones de
    subagentes → journals finales): no hay colisión posible de 'run_id'
    entre las tres fuentes, así que el orden no cambia el resultado — pero
    no des por hecho que coincide con el otro sitio que hace esta misma
    búsqueda."""
    if "\\" in agent_id:
        return None  # separador de path en Windows -> 404, no filename
    m = _find_live(root, window, run_id, silent_sec=silent_sec)
    if m:
        tpath = os.path.join(m["dir"], "agent-%s.jsonl" % agent_id)
        det = m["details"].get(agent_id, {})
        parsed = CACHE.get(tpath, full)
        base = {"runId": run_id, "agentId": agent_id,
                "label": _agent_label(det.get("role"), agent_id),
                "live": agent_id in m["running"]}
        base.update(parsed)
        return base
    j, p = _find_final(root, run_id)
    if j is not None:
        entry = next((a for a in ws.agents_of(j)
                      if a.get("agentId") == agent_id), None)
        tpath = ws.agent_transcript_path(p, run_id, agent_id)
        parsed = CACHE.get(tpath, full) if tpath else \
            parse_transcript_full(None)  # -> error "sin transcript en disco"
        base = {"runId": run_id, "agentId": agent_id,
                "label": _agent_label((entry or {}).get("label"), agent_id),
                "live": False}
        base.update(parsed)
        if base["prompt"] is None and entry:
            base["prompt"] = entry.get("promptPreview")
        return base
    s = _find_subagent_session(root, window, run_id, silent_sec=silent_sec)
    if s is None:
        return None
    entry = next((a for a in (s.get("agents") or [])
                  if a.get("agentId") == agent_id), None)
    tpath = os.path.join(s.get("path") or "", "agent-%s.jsonl" % agent_id)
    parsed = CACHE.get(tpath, full)
    # 'live' = de verdad en marcha, no "pertenece a una sesión viva": un
    # subagente puro puede estar done/silent igual que uno de un run de
    # Workflow, y su 'bucket' ya lo dice (mismo campo que pinta la vista de
    # la sesión) — hardcodear True aquí pintaba «▶ en curso» sobre un agente
    # ya terminado.
    base = {"runId": run_id, "agentId": agent_id,
            "label": _agent_label((entry or {}).get("label"), agent_id),
            "live": bool(entry) and entry.get("bucket") == "running"}
    base.update(parsed)
    if base["prompt"] is None and entry:
        base["prompt"] = entry.get("promptPreview")
    return base


def _read_script(path):
    """(source, bytes, truncated, error) del .js de un workflow. Nunca lanza.

    'bytes' es el tamaño real en disco aunque el texto venga recortado a
    MAX_SCRIPT, para que el cliente sepa cuánto se dejó fuera.

    Se capturan OSError **y ValueError**, no sólo OSError: un
    UnicodeDecodeError ES un ValueError, y también lo son las rutas con un NUL
    (`stat: embedded null character`). Hoy el decode no salta porque el open
    lleva errors='replace', pero una promesa que depende de un kwarg que
    cualquiera puede quitar en una limpieza no es una promesa: sin este except
    la excepción sube por el handler y el cliente se queda sin respuesta (la
    conexión se corta) en vez de ver el error en su campo.
    """
    try:
        size = os.path.getsize(path)
    except (OSError, ValueError) as exc:
        return None, None, False, str(exc)
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            src = fh.read(MAX_SCRIPT + 1)
    except (OSError, ValueError) as exc:
        return None, size, False, str(exc)
    if len(src) > MAX_SCRIPT:
        return src[:MAX_SCRIPT], size, True, None
    return src, size, False, None


def api_script(root, window, run_id, silent_sec=ws.AGENT_SILENT_SEC):
    """Script .js persistido del run — vivo o terminado —, o None si el run no
    existe en disco (el handler lo traduce a 404).

    Que el run NO conservara su script es un caso NORMAL (en el árbol real sólo
    la mitad lo tienen), así que eso no es un 404: se responde 200 con
    source=None y el motivo en 'error', como el resto de errores de datos de
    esta API. Va en su propio endpoint a propósito: /api/run/<id> se refresca
    cada 2 s y no puede cargar con decenas de KB de fuente.
    """
    m = _find_live(root, window, run_id, silent_sec=silent_sec)
    if m:
        session = _live_session_dir(m)
        name, has_name = _name_fields(m["name"], run_id)
    else:
        j, p = _find_final(root, run_id)
        if j is None:
            return None
        session = ws.session_dir_of(p)
        name, has_name = _name_fields(j.get("workflowName"), run_id)
    out = {"runId": run_id, "name": name, "hasName": has_name,
           "hasScript": False, "path": None, "source": None, "bytes": None,
           "truncated": False, "error": None}
    path = ws.script_path_of(session, run_id)
    if not path:
        out["error"] = ("este run no conservó su script: no hay "
                        "workflows/scripts/*%s.js en su sesión" % run_id)
        return out
    # aquí hasScript se sabe de primera mano (ya tenemos la ruta); en
    # /api/run/<id> lo calcula _has_script() y las dos vistas deben coincidir
    out["hasScript"] = True
    out["path"] = path
    (out["source"], out["bytes"],
     out["truncated"], out["error"]) = _read_script(path)
    return out


def api_task(root, tmp_root, window, taskid, full=False,
            running_sec=ws.TASK_RUNNING_SEC):
    """Payload de UNA tarea BACKGROUND, o None si 'taskid' no está en disco
    (el handler lo traduce a 404 — igual que un runId desconocido en
    /api/run/<id>: aquí sí hay un id genuinamente inexistente que distinguir,
    a diferencia de un agentId dentro de un run conocido, donde la API nunca
    sabe si "no existe" o "aún no ha escrito").

    Tarea 17/v0.4.0: busca por `ws.find_bg_tasks(taskid, ...)` (glob DIRECTO
    por prefijo, enriquece sólo los pocos matches) en vez de censar y
    enriquecer TODAS las tareas del árbol (`discover_bg_tasks()` sin since/
    limit) para encontrar una — así una tarea más allá del tope de
    /api/index (history_limit) o de su gate de "hoy" SIGUE siendo alcanzable
    por id exacto. 'taskid' es exacto, no un prefijo: de los matches del
    glob (que pueden incluir otras tareas que comparten el mismo prefijo) se
    queda con el que iguala literalmente.

    'window' ya NO se usa aquí (find_bg_tasks() no tiene ventana propia,
    busca por id) — se conserva en la firma por paridad con el resto de
    funciones api_* y porque el despachador (ApiHandler._dispatch_get) sigue
    pasando self.window sin distinguir rutas.

    Reusa bg_task_to_dict() (los mismos campos que la card de /api/index) y le
    añade la cola de su .output — LAZY, sólo aquí: /api/index nunca lee el
    contenido de un .output (ver discover_bg_tasks). La lectura pasa por
    TASK_CACHE, así que el poll de 2 s de la vista de tarea no relee un
    fichero que no ha cambiado.

    Un .output que desaparece o se vuelve ilegible ENTRE el censo y la
    lectura (carrera, permisos) no es un taskid desconocido — la tarea SÍ
    está en el censo — así que aquí se queda en 'error', un dato que falta,
    nunca un 404: mismo principio que /api/run/<id>/script con un run que no
    conservó su .js.
    """
    now = time.time()
    hits = ws.find_bg_tasks(taskid, tmp_root=tmp_root, projects_root=root,
                            now=now, running_sec=running_sec)
    t = next((x for x in hits if x.get("taskid") == taskid), None)
    if t is None:
        return None
    out = ws.bg_task_to_dict(t, now)
    tail, truncated = TASK_CACHE.get(t.get("path") or "", full)
    out["outputTail"] = tail
    out["outputTruncated"] = truncated
    out["error"] = (None if tail is not None else
                    "no se pudo leer el .output de esta tarea")
    return out


PAGE = r"""<!doctype html>
<html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>bg-web</title>
<style>
:root{
 --bg:#0f1117;--panel:#171a22;--panel2:#1e222c;--line:#272c38;
 --text:#e6e9ef;--dim:#8b93a4;
 --live:#2dd4bf;--silent:#f5a623;--fail:#fb6f84;--done:#7bc9a0;
 --mono:ui-monospace,'Cascadia Code',Consolas,monospace}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);
font:14px/1.5 system-ui,'Segoe UI',sans-serif}
a{color:var(--live);text-decoration:none}a:hover{text-decoration:underline}
:focus-visible{outline:2px solid var(--live);outline-offset:2px}
header{position:sticky;top:0;z-index:9;display:flex;align-items:center;gap:12px;
padding:10px 18px;background:var(--panel);border-bottom:1px solid var(--line)}
header .logo{font-weight:700;color:var(--text);letter-spacing:.02em}
header .crumb{color:var(--dim);font-family:var(--mono);font-size:12px;
font-variant-numeric:tabular-nums;
overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
main{max-width:1280px;margin:0 auto;padding:18px}
h2{font-size:16px;margin:18px 0 10px}h3{font-size:12px;color:var(--dim);
margin:14px 0 6px;text-transform:uppercase;letter-spacing:.08em;font-weight:700}
.dim{color:var(--dim)}
.mono{font-family:var(--mono);font-size:12px;font-variant-numeric:tabular-nums}
.err{color:var(--fail)}
.dot{display:inline-block;width:9px;height:9px;border-radius:50%;
background:var(--dim);flex:none}
.dot-run{background:var(--live)}.dot-ok,.dot-done{background:var(--done)}
.dot-err{background:var(--fail)}.dot-silent{background:var(--silent)}
.dot-dim{background:var(--dim)}
/* la señal de "vivo ahora": brillo + respiración -- SOLO en running. Un
terminal/silencioso no lleva glow ni animación, es el contraste deliberado */
.pulse{animation:pu 1.4s ease-in-out infinite;
box-shadow:0 0 0 1px var(--live),0 0 14px -6px var(--live)}
@keyframes pu{50%{opacity:.35}}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));
gap:12px}
.card{display:block;background:var(--panel);border:1px solid var(--line);
border-radius:10px;padding:14px;color:var(--text);transition:border-color .15s}
.card:hover{border-color:var(--live);text-decoration:none}
.card.live{border-left:3px solid var(--live);
box-shadow:0 0 0 1px var(--live),0 0 20px -10px var(--live)}
.cardhead{display:flex;align-items:center;gap:8px;margin-bottom:2px}
.cardhead .ctitle{font-size:15px;overflow:hidden;text-overflow:ellipsis;
white-space:nowrap}
.cardmeta{font-size:13px}
/* el uid es dato menor: mono, dim y pequeño — el título manda */
.uid{color:var(--dim);font-family:var(--mono);font-size:11px;
font-variant-numeric:tabular-nums}
td.uid{font-size:11px}
.tag{background:var(--panel2);color:var(--silent);border-radius:5px;
padding:0 6px;font-size:10px;flex:none;white-space:nowrap}
.filters{display:flex;gap:8px;align-items:center;margin:0 0 8px;flex-wrap:wrap}
.filters input,.filters select{background:var(--panel2);color:var(--text);
border:1px solid var(--line);border-radius:6px;padding:5px 9px;font:inherit;
font-size:13px}
.filters input{flex:1;min-width:180px;max-width:340px}
.filters input:focus,.filters select:focus{outline:1px solid var(--live)}
.phasechips{margin-top:8px;display:flex;flex-wrap:wrap;gap:6px}
.phasechips span{background:var(--panel2);border-radius:99px;padding:1px 10px;
font-size:11px;color:var(--dim)}
/* tablas anchas (comando de tarea, nombre de run…) no deben desbordar la
página en móvil -- el wrapper es el único que scrollea, nunca el body */
.tbl-wrap{overflow-x:auto}
table{width:100%;border-collapse:collapse;background:var(--panel);
border:1px solid var(--line);border-radius:10px;overflow:hidden}
th,td{padding:7px 10px;text-align:left;border-bottom:1px solid var(--line);
font-size:13px}
th{color:var(--dim);font-weight:600;font-size:11px;text-transform:uppercase;
letter-spacing:.05em}
tbody tr{cursor:pointer}tbody tr:hover{background:var(--panel2)}
tbody tr:last-child td{border-bottom:none}
td.num{text-align:right;font-family:var(--mono);font-size:12px;
font-variant-numeric:tabular-nums}
table.tbl-compact th,table.tbl-compact td{padding:4px 8px;font-size:12px}
.runhead h2{display:flex;align-items:center;gap:10px;margin:6px 0}
.stats{display:flex;gap:14px;color:var(--dim);font-size:13px;flex-wrap:wrap}
.subhead{display:flex;gap:12px;align-items:center;flex-wrap:wrap;font-size:12px;
margin:2px 0 6px}
/* --- estado global: una línea calma con lo que está vivo AHORA ---------- */
.ribbon{display:flex;align-items:center;gap:14px;flex-wrap:wrap;
padding:9px 14px;background:var(--panel);border:1px solid var(--line);
border-radius:10px;margin-bottom:18px;font-size:13px}
.ribbon strong{font-variant-numeric:tabular-nums}
.ribbon-counters{display:flex;gap:14px;margin-left:auto;flex-wrap:wrap}
.ribbon-counters .rc{color:var(--dim);font-size:12px}
.ribbon-counters .rc strong{color:var(--text);font-family:var(--mono);
font-variant-numeric:tabular-nums;margin-left:4px}
/* --- las tres fuentes, separadas de verdad: carril por fuente ----------- */
.lane{background:var(--panel);border:1px solid var(--line);
border-left:3px solid var(--line);border-radius:10px;padding:16px 18px;
margin-bottom:20px}
.lane-workflows{border-left-color:var(--live)}
.lane-subagents{border-left-color:var(--done)}
/* Tareas es la fuente SECUNDARIA a propósito -- "saber que están, ya":
carril más apretado, sin acento de color propio */
.lane-tasks{padding:12px 16px}
.lane-head{display:flex;align-items:baseline;gap:10px;margin-bottom:12px}
.eyebrow{font-size:11px;text-transform:uppercase;letter-spacing:.12em;
color:var(--dim);font-weight:700}
.lane-count{font-size:22px;color:var(--text);font-variant-numeric:tabular-nums}
.lane-tasks .lane-count{font-size:16px}
h3.lane-sub{margin:12px 0 6px;font-size:11px}
.flatwrap{background:var(--panel);border:1px solid var(--line);
border-radius:10px;padding:10px 14px;margin-top:20px}
.flatwrap summary{font-size:13px;color:var(--text)}
.stepper{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin:14px 0;
padding:10px;background:var(--panel2);border:1px solid var(--line);
border-radius:10px}
.bar{flex:1;min-width:140px;height:8px;background:var(--panel);
border-radius:99px;overflow:hidden}
.bar i{display:block;height:100%;background:var(--done);transition:width .3s}
.phase{display:flex;align-items:center;gap:7px;padding:4px 12px;
border-radius:99px;background:var(--panel);font-size:13px}
.phase .phnum{color:var(--dim);font-family:var(--mono);font-size:11px;
font-variant-numeric:tabular-nums}
.ph-run{outline:1px solid var(--live)}.ph-done{outline:1px solid var(--done)}
.ph-part{outline:1px dashed var(--done)}
.arrow{color:var(--dim)}
.arow{display:flex;flex-direction:column;gap:3px;padding:8px 12px;margin:4px 0;
background:var(--panel);border:1px solid var(--line);border-radius:8px;
color:var(--text);font-size:13px}
.arow:hover{border-color:var(--live);text-decoration:none}
.aline{display:flex;align-items:center;gap:10px;min-width:0}
.arow .aid{color:var(--dim)}.arow .grow{flex:1;min-width:0;overflow:hidden;
text-overflow:ellipsis;white-space:nowrap}
.aprompt{color:var(--dim);font-size:12px;padding-left:19px;overflow:hidden;
text-overflow:ellipsis;white-space:nowrap}
.badge{background:var(--panel2);border-radius:5px;padding:0 7px;font-size:11px;
color:var(--dim);font-family:var(--mono);font-variant-numeric:tabular-nums}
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
font-variant-numeric:tabular-nums;margin-right:8px}
.ev .delta{color:var(--dim);font-size:10px;margin-right:8px}
.ev-tool code.tool{color:var(--silent);font-family:var(--mono)}
.ev-res{margin-left:22px}.ev-res details{margin:2px 0}
.ev-text .bubble{background:var(--panel2);border:1px solid var(--line);
border-left:3px solid var(--live);border-radius:8px;padding:8px 12px;
margin:4px 0;white-space:pre-wrap;word-break:break-word}
label.chk{display:flex;gap:5px;align-items:center;font-size:12px;
color:var(--dim);margin-left:auto}
.code{display:flex;background:var(--panel2);border:1px solid var(--line);
border-radius:8px;overflow:hidden;margin:10px 0}
.code pre{margin:0;padding:10px 0;font-family:var(--mono);font-size:12px;
line-height:1.55}
.code .gutter{flex:none;padding:10px 10px 10px 12px;text-align:right;
color:var(--dim);background:var(--panel);user-select:none;
font-variant-numeric:tabular-nums}
.code .src{flex:1;min-width:0;padding:10px 14px;overflow-x:auto;
white-space:pre;color:var(--text)}
.c-com{color:var(--dim);font-style:italic}
.c-str{color:var(--done)}
.c-num{color:var(--silent)}
.c-kw{color:var(--live)}
.c-dsl{color:#b98cf0;font-weight:600}
.empty{background:var(--panel);border:1px solid var(--line);border-radius:10px;
padding:18px;color:var(--dim)}
@media (max-width:720px){
main{padding:12px}
.ribbon{flex-direction:column;align-items:flex-start}
.ribbon-counters{margin-left:0}
.lane{padding:12px}
}
@media (prefers-reduced-motion: reduce){*{animation:none!important}}
</style></head><body>
<header><a class="logo" href="#/">⚙ bg-web</a>
<span class="crumb" id="crumb"></span></header>
<main id="app"><p class="dim">cargando…</p></main>
<script>
const POLL=2000;
let lastBody=null,timer=null,ascChecked=true,histQuery="",histStatus="";
const $=s=>document.querySelector(s);
const esc=s=>(s==null?"":String(s)).replace(/[&<>"']/g,
 c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
// tokens: un run real llega a millones — 3539.6k no se lee
const fmtTok=n=>{if(!n)return"0";
 for(const[d,s]of[[1e9,"G"],[1e6,"M"],[1e3,"k"]])
  if(n>=d)return(n/d).toFixed(1)+s;
 return String(n)};
const fmtDur=ms=>{if(ms==null)return"—";let s=Math.floor(ms/1000),
 h=Math.floor(s/3600),m=Math.floor(s%3600/60),x=s%60;
 return h?h+"h"+String(m).padStart(2,"0")+"m":m?m+"m"+
 String(x).padStart(2,"0")+"s":x+"s"};
const fmtSec=s=>s==null?"—":fmtDur(s*1000);
const fmtB=n=>n==null?"—":(n>=1024?(n/1024).toFixed(1)+" KB":n+" B");
const fmtTs=iso=>iso?new Date(iso).toLocaleTimeString():"—";
const ago=s=>s==null?"—":(s<90?s+"s":Math.floor(s/60)+"m"+
 String(s%60).padStart(2,"0")+"s");
const dotOf=st=>st==="running"?"dot-run":(st==="completed"?"dot-ok":
 (["aborted","failed","cancelled","error","killed"].includes(st)?
  "dot-err":"dot-dim"));
// una tabla ancha (comando de tarea, nombre largo…) scrollea en SU wrapper,
// nunca en el body -- piso de accesibilidad/responsive del rediseño.
const tblWrap=h=>'<div class="tbl-wrap">'+h+'</div>';
// --- resaltado de sintaxis a mano (sin librerías) -------------------------
// Se escapa PRIMERO y se resalta sobre el texto ya escapado: por eso aquí NO
// se tocan las comillas (si " fuese &quot; el lexer de strings no las vería).
// Las únicas entidades que quedan son &amp; &lt; &gt;, sin dígitos ni palabras
// clave dentro, así que ningún patrón puede partirlas por la mitad.
const escCode=s=>(s==null?"":String(s)).replace(/[&<>]/g,
 c=>({"&":"&amp;","<":"&lt;",">":"&gt;"}[c]));
const JS_KW=/^(?:const|let|var|function|return|async|await|if|else|for|while|do|of|in|new|class|extends|export|import|from|default|try|catch|finally|throw|typeof|instanceof|this|null|true|false|undefined|break|continue|switch|case|yield|delete|void)$/;
const DSL=/^(?:agent|parallel|pipeline|phase|log|workflow)$/;
const RX=/(\/\*[\s\S]*?\*\/|\/\/[^\n]*)|('(?:[^'\\\n]|\\.)*'|"(?:[^"\\\n]|\\.)*"|`(?:[^`\\]|\\.)*`)|(\b\d+(?:\.\d+)?\b)|([A-Za-z_$][\w$]*)/g;
const hi=src=>escCode(src).replace(RX,(m,com,str,num,id)=>
 com!=null?'<span class="c-com">'+m+'</span>':
 str!=null?'<span class="c-str">'+m+'</span>':
 num!=null?'<span class="c-num">'+m+'</span>':
 DSL.test(id)?'<span class="c-dsl">'+m+'</span>':
 JS_KW.test(id)?'<span class="c-kw">'+m+'</span>':m);
function route(){const h=location.hash||"#/";let m;
 if(m=h.match(/^#\/run\/([^/]+)\/agent\/(.+)$/))
  return{v:"agent",run:m[1],agent:m[2]};
 if(m=h.match(/^#\/run\/([^/]+)\/script$/))return{v:"script",run:m[1]};
 if(m=h.match(/^#\/run\/(.+)$/))return{v:"run",run:m[1]};
 if(m=h.match(/^#\/task\/(.+)$/))return{v:"task",task:m[1]};
 return{v:"dash"}}
function apiFor(r){return r.v==="agent"?
 "/api/run/"+r.run+"/agent/"+r.agent:
 r.v==="script"?"/api/run/"+r.run+"/script":
 r.v==="task"?"/api/task/"+r.task:
 r.v==="run"?"/api/run/"+r.run:"/api/index"}
async function tick(){clearTimeout(timer);const r=route();let data,body;
 try{const resp=await fetch(apiFor(r),{cache:"no-store"});
  body=await resp.text();
  if(!resp.ok)throw new Error("HTTP "+resp.status);
  data=JSON.parse(body)}
 catch(e){$("#app").innerHTML='<p class="err">⚠ '+esc(e.message)+
  ' — ¿servidor parado?</p>';timer=setTimeout(tick,POLL);return}
 if(body!==lastBody){lastBody=body;render(r,data)}
 // el script NO entra en el poll: se carga una vez al entrar en la vista.
 // una tarea sólo sigue sondeándose mientras está 'running' -- una done/
 // failed no va a cambiar, igual que un run final no entra en el poll de
 // 'live'.
 const keepPolling=r.v==="dash"||(r.v==="task"?data.state==="running":
  (r.v!=="script"&&data.live));
 if(keepPolling)timer=setTimeout(tick,POLL)}
addEventListener("hashchange",()=>{lastBody=null;scrollTo(0,0);tick()});
document.addEventListener("click",e=>{
 const tr=e.target.closest("tr[data-run],tr[data-task]");
 if(!tr)return;
 location.hash=tr.dataset.run?"#/run/"+tr.dataset.run:
  "#/task/"+tr.dataset.task});
// piso de accesibilidad: las filas navegables son focuseables (tabindex=0 en
// su markup) -- Enter las activa igual que un click, mismo destino
document.addEventListener("keydown",e=>{
 if(e.key!=="Enter")return;
 const tr=e.target.closest("tr[data-run],tr[data-task]");
 if(!tr)return;
 location.hash=tr.dataset.run?"#/run/"+tr.dataset.run:
  "#/task/"+tr.dataset.task});
// filtro del histórico: delegado en document para sobrevivir al innerHTML
document.addEventListener("input",e=>{
 if(e.target.id==="hq"){histQuery=e.target.value;applyHistFilter()}});
document.addEventListener("change",e=>{
 if(e.target.id==="hs"){histStatus=e.target.value;applyHistFilter()}});
function applyHistFilter(){
 const q=histQuery.trim().toLowerCase();let vis=0,tot=0;
 document.querySelectorAll("tr[data-run]").forEach(tr=>{tot++;
  const ok=(!q||(tr.dataset.hay||"").includes(q))&&
   (!histStatus||tr.dataset.status===histStatus);
  tr.style.display=ok?"":"none";if(ok)vis++});
 const c=$("#hcount");
 if(c)c.textContent=(vis===tot?tot+" runs":vis+" de "+tot);
 const e=$("#hempty");if(e)e.style.display=(tot&&!vis)?"":"none"}
function render(r,data){
 const open=new Set(Array.from(
  document.querySelectorAll("details[open][data-id]"),d=>d.dataset.id));
 const cb=$("#autoscroll");if(cb)ascChecked=cb.checked;
 const nearBottom=innerHeight+scrollY>=document.body.scrollHeight-80;
 // si el poll repinta mientras se teclea el filtro, devolvemos foco y caret
 const af=document.activeElement,afId=af&&af.id;let selS=null,selE=null;
 if(afId){try{selS=af.selectionStart;selE=af.selectionEnd}catch(e){}}
 $("#app").innerHTML=r.v==="dash"?vDash(data):
  r.v==="run"?vRun(data):r.v==="script"?vScript(data):
  r.v==="task"?vTask(data):vAgent(data);
 document.querySelectorAll("details[data-id]").forEach(d=>{
  if(open.has(d.dataset.id))d.open=true});
 if(r.v==="dash")applyHistFilter();
 if(afId){const n=document.getElementById(afId);
  if(n){n.focus();
   if(selS!=null){try{n.setSelectionRange(selS,selE)}catch(e){}}}}
 const cr=$("#crumb");
 cr.textContent=r.v==="dash"?"":
  r.v==="run"?(data.name||r.run):
  r.v==="script"?(data.name||r.run)+" · script":
  r.v==="task"?(data.taskid||r.task):
  r.run+" · "+(data.label||r.agent);
 cr.title=cr.textContent;
 if(r.v==="agent"&&data.live&&ascChecked&&nearBottom)
  scrollTo(0,document.body.scrollHeight)}
// DOS hechos distintos, no uno: que no sepamos el nombre (hasName) no dice
// nada de si el .js está en disco (hasScript). Divergen en los dos sentidos:
// hay runs terminados sin workflowName cuya sesión sí guardó el script, y .js
// guardados que no declaran name. Cada etiqueta afirma sólo lo suyo.
const NO_NAME="no sabemos cómo se llama este workflow: su journal no trae "+
 "workflowName y su script, si lo conservó, no declara name; sólo queda el "+
 "identificador";
const NO_SCRIPT="este run no conservó su script: no hay ningún .js suyo en "+
 "workflows/scripts de su sesión, así que no hay fuente que enseñar";
// Lo que el monitor SABE de un agente callado, ni una palabra más: cuándo
// escribió por última vez y que su run no ha registrado su 'result'. Puede
// llevar 20 min dentro de una sola tool o haber terminado sin que nadie lo
// apuntase — el journal vivo se congela si su sesión cambia de cwd.
const SILENT_HINT="tiene transcript en disco pero no escribe desde entonces "+
 "y su run no ha registrado su 'result': puede seguir dentro de una tool "+
 "larga o haber terminado sin que nadie lo apuntase";
// Tareas BACKGROUND (Bash run_in_background=true): CUATRO estados, mismo
// vocabulario que _bg_task_state_label() del inspector. 'running' es el
// único con pulso -- 'done'/'failed' ya no van a cambiar, así que su punto es
// sólido (verde/rojo), sin animación. 'ended' (tarea 18/v0.4.x): sin
// notificación Y sin escritura reciente -- terminó o se abandonó, no
// sabemos cómo (nunca leemos el .output en el censo) -- punto DIM, ni
// pulso ni color de éxito/fallo, exactamente como "no sé".
const TASK_STATE_LABEL={running:"▶ en curso",done:"✅ terminada",
 failed:"✖ fallida",ended:"◌ finalizada"};
const taskStateLabel=s=>TASK_STATE_LABEL[s]||s||"—";
const taskDotOf=st=>st==="running"?"dot-run pulse":
 st==="done"?"dot-ok":st==="failed"?"dot-err":"dot-dim";
function vDash(d){
 // manda el título; el uid baja a dato menor. En vivo puede no haber título
 // (sin .js persistido): entonces el uid ES el título, en mono y marcado.
 const act=d.active.map(a=>'<a class="card live" href="#/run/'+esc(a.runId)+
  '"><div class="cardhead"><span class="dot dot-run pulse"></span>'+
  (a.hasName?'<strong class="ctitle" title="'+esc(a.name)+'">'+esc(a.name)+
    '</strong>':'<strong class="ctitle mono" title="'+esc(a.runId)+'">'+
    esc(a.runId)+'</strong><span class="tag" title="'+esc(NO_NAME)+
    '">sin nombre</span>')+'</div>'+
  (a.hasName?'<div class="uid">'+esc(a.runId)+'</div>':"")+
  '<div class="cardmeta">'+a.agents+' agentes · ✅ '+a.done+' · ▶ '+
  a.running+' en curso'+(a.silent?' · 💤 '+a.silent+' sin noticias':"")+
  '</div>'+
  '<div class="cardmeta dim">'+
  (a.elapsedS!=null?'⏱ '+fmtSec(a.elapsedS)+' · ':"")+
  // null = ningún reloj legible; no se pinta "hace —" como si fuese una edad
  (a.lastActivityS!=null?'última actividad hace '+ago(a.lastActivityS):
   'sin actividad legible')+
  '</div>'+(a.phases.length?'<div class="phasechips">'+
  a.phases.map(t=>'<span>'+esc(t)+'</span>').join("")+'</div>':
  '<div class="phasechips"><span>sin fases declaradas</span></div>')+
  '</a>').join("");
 // tabindex: piso de accesibilidad -- fila navegable, foco de teclado
 const rows=d.history.map(h=>'<tr data-run="'+esc(h.runId)+
  '" data-status="'+esc(h.status||"?")+'" data-hay="'+
  esc(((h.hasName?h.name:"")+" "+h.runId).toLowerCase())+
  '" tabindex="0"><td><span class="dot '+dotOf(h.status)+'"></span> '+
  esc(h.status)+'</td><td title="'+esc(h.hasName?h.name:h.runId)+'">'+
  (h.hasName?esc(h.name):'<span class="mono">'+esc(h.runId)+
   '</span> <span class="tag" title="'+esc(NO_NAME)+'">sin nombre</span>')+
  '</td><td class="uid">'+esc(h.runId)+'</td><td class="num">'+
  (h.agentCount??"?")+'</td><td class="num">'+fmtTok(h.totalTokens)+
  '</td><td class="num">'+fmtDur(h.durationMs)+'</td><td class="dim">'+
  (h.startTime?new Date(h.startTime).toLocaleString():"—")+
  '</td></tr>').join("");
 const sts=Array.from(new Set(d.history.map(h=>h.status||"?"))).sort();
 if(histStatus&&sts.indexOf(histStatus)<0)histStatus="";
 const opts='<option value="">todos los estados</option>'+
  sts.map(s=>'<option value="'+esc(s)+'"'+(s===histStatus?" selected":"")+
   '>'+esc(s)+'</option>').join("");
 // Sesiones de subagentes PUROS (Agent/Task tool, sin Workflow tool): mismo
 // molde de card que un run activo, pero sin nombre de workflow que fingir
 // (el cwd de la sesión es lo único pintable) y sin fases.
 const subs=(d.subagentSessions||[]).map(s=>'<a class="card live" href="#/run/'+
  esc(s.id)+'"><div class="cardhead"><span class="dot dot-run pulse">'+
  '</span><strong class="ctitle mono" title="'+esc(s.label||s.id)+'">'+
  esc(s.label||s.id)+'</strong></div><div class="uid">'+esc(s.id)+'</div>'+
  '<div class="cardmeta">'+s.agentCount+' agentes · ✅ '+s.done+' · ▶ '+
  s.running+' en curso'+(s.silent?' · 💤 '+s.silent+' sin noticias':"")+
  '</div><div class="cardmeta dim">'+
  (s.elapsedS!=null?'⏱ '+fmtSec(s.elapsedS)+' · ':"")+
  (s.lastActivityS!=null?'última actividad hace '+ago(s.lastActivityS):
   'sin actividad legible')+'</div></a>').join("");
 // Vista plana: un agente por fila, cruzando runs de Workflow y sesiones de
 // subagentes puros — mismo censo que --agents del CLI, en tabla. Vive
 // FUERA de los tres carriles a propósito: es una vista cruzada, no una
 // cuarta fuente, así que baja a un <details> plegado por defecto.
 const flatRows=(d.flatAgents||[]).map(e=>{
  const tail=e.role||e.promptPreview||"";
  return '<tr><td>'+(e.kind==="workflow"?"▶ workflow":"🧩 subagent")+
  '</td><td class="uid">'+esc(e.unit)+'</td><td class="mono">'+
  esc(e.agentId)+'</td><td>'+esc(e.agentType||"?")+'</td><td>'+
  esc(e.state||"?")+'</td><td class="num">'+fmtTok(e.tokens)+
  '</td><td class="num">'+(e.toolCalls??"?")+'</td><td class="dim" title="'+
  esc(tail)+'">'+esc(tail)+'</td><td class="dim">'+
  (e.lastActivityS!=null?ago(e.lastActivityS):"—")+'</td></tr>'}).join("");
 // Tareas BACKGROUND (Bash run_in_background=true): fuente SECUNDARIA a
 // propósito -- no son agentes, "saber que están activas, ya". Filas densas
 // (sin cards), partidas aquí en curso/reciente; el array 'tasks' ya llega
 // acotado del servidor (tope + gate de hoy), ambas listas se pintan enteras.
 const taskRow=t=>'<tr data-task="'+esc(t.taskid)+'" tabindex="0"><td>'+
  '<span class="dot '+taskDotOf(t.state)+'"></span> '+
  esc(taskStateLabel(t.state))+'</td><td class="mono">'+esc(t.taskid)+
  '</td><td class="dim" title="'+esc(t.command||"—")+'">'+
  esc(t.command||"—")+'</td><td class="num">'+
  (t.exit==null?"—":t.exit)+'</td><td class="dim">'+
  (t.lastActivityS!=null?ago(t.lastActivityS):"—")+'</td><td class="num">'+
  fmtB(t.sizeBytes)+'</td></tr>';
 const TASK_HEAD='<thead><tr><th>estado</th><th>taskid</th><th>comando</th>'+
  '<th>exit</th><th>actividad</th><th>tamaño</th></tr></thead>';
 const tasks=d.tasks||[];
 const tasksRunning=tasks.filter(t=>t.state==="running");
 const tasksRest=tasks.filter(t=>t.state!=="running");
 // --- señal de "algo vivo AHORA", cruzando las tres fuentes -------------
 // sólo cuenta lo que tiene reloj legible; null = no se puede afirmar edad
 const liveAges=[];
 d.active.forEach(a=>{if(a.lastActivityS!=null)liveAges.push(a.lastActivityS)});
 (d.subagentSessions||[]).forEach(s=>{
  if(s.lastActivityS!=null)liveAges.push(s.lastActivityS)});
 tasksRunning.forEach(t=>{
  if(t.lastActivityS!=null)liveAges.push(t.lastActivityS)});
 const freshest=liveAges.length?Math.min(...liveAges):null;
 const totalLive=d.active.length+(d.subagentSessions||[]).length+
  tasksRunning.length;
 const ribbon='<div class="ribbon">'+
  (totalLive?'<span class="dot dot-run pulse"></span><strong class="mono">'+
    totalLive+'</strong> vivos ahora':
   '<span class="dot dot-dim"></span><span class="dim">Nada en curso</span>')+
  (freshest!=null?'<span class="dim">última actividad hace '+
   ago(freshest)+'</span>':"")+
  '<span class="ribbon-counters">'+
  '<span class="rc">Workflows<strong>'+d.active.length+'</strong></span>'+
  '<span class="rc">Subagentes<strong>'+
   (d.subagentSessions||[]).length+'</strong></span>'+
  '<span class="rc">Tareas<strong>'+tasksRunning.length+'</strong></span>'+
  '</span></div>';
 // --- las tres fuentes, cada una en su carril, separadas de verdad ------
 const wfLane='<section class="lane lane-workflows">'+
  '<div class="lane-head"><span class="eyebrow">Workflows</span>'+
  '<span class="lane-count mono">'+d.active.length+'</span></div>'+
  (d.active.length?'<div class="cards">'+act+'</div>':
   '<p class="dim">ningún workflow activo ahora mismo</p>')+
  '<h3 class="lane-sub">Reciente</h3>'+
  (d.history.length?'<div class="filters"><input id="hq" type="search" '+
   'placeholder="filtrar por nombre o uid…" value="'+esc(histQuery)+
   '"><select id="hs">'+opts+'</select>'+
   '<span class="dim" id="hcount"></span></div>'+
   tblWrap('<table><thead><tr><th>estado</th><th>nombre</th><th>run</th>'+
   '<th>ag.</th><th>tok</th><th>duración</th>'+
   '<th>inicio</th></tr></thead><tbody>'+rows+'</tbody></table>')+
   '<p class="dim" id="hempty" style="display:none">ningún run casa con '+
   'el filtro</p>':
   '<p class="dim">sin runs en disco</p>')+
  '</section>';
 const subLane='<section class="lane lane-subagents">'+
  '<div class="lane-head"><span class="eyebrow">Subagentes</span>'+
  '<span class="lane-count mono">'+(d.subagentSessions||[]).length+
  '</span></div>'+
  ((d.subagentSessions||[]).length?'<div class="cards">'+subs+'</div>':
   '<p class="dim">ninguna sesión de subagentes puros ahora mismo</p>')+
  '</section>';
 // secundaria: sin cards, densa, en curso primero -- "saber que están, ya"
 const taskLane='<section class="lane lane-tasks">'+
  '<div class="lane-head"><span class="eyebrow">Tareas</span>'+
  '<span class="lane-count mono">'+tasksRunning.length+'</span></div>'+
  '<h3 class="lane-sub">▶ En curso</h3>'+
  (tasksRunning.length?tblWrap('<table class="tbl-compact">'+TASK_HEAD+
   '<tbody>'+tasksRunning.map(taskRow).join("")+'</tbody></table>'):
   '<p class="dim">ninguna tarea en curso</p>')+
  '<h3 class="lane-sub">Reciente</h3>'+
  (tasksRest.length?tblWrap('<table class="tbl-compact">'+TASK_HEAD+
   '<tbody>'+tasksRest.map(taskRow).join("")+'</tbody></table>'):
   '<p class="dim">sin tareas recientes en disco</p>')+
  '</section>';
 const flatSection='<details class="flatwrap" data-id="flatagents">'+
  '<summary>Agentes (plano) ('+(d.flatAgents||[]).length+
  ') — vista cruzada de las tres fuentes</summary>'+
  ((d.flatAgents||[]).length?tblWrap(
   '<table><thead><tr><th>origen</th><th>unidad</th><th>agente</th>'+
   '<th>tipo</th><th>estado</th><th>tok</th><th>calls</th><th>rol/tarea</th>'+
   '<th>actividad</th></tr></thead><tbody>'+flatRows+'</tbody></table>'):
   '<p class="dim">sin agentes vivos</p>')+'</details>';
 return ribbon+wfLane+subLane+taskLane+flatSection}
// sin fases declaradas el run se quedaba mudo: progreso por AGENTES
function agentProgress(d){
 const tot=d.agents.length;if(!tot)return"";
 const n=b=>d.agents.filter(a=>a.bucket===b).length;
 const done=n("done"),err=n("error"),run=n("running"),sil=n("silent");
 const pct=Math.round((done+err)*100/tot);
 return '<div class="stepper"><span>'+(done+err)+'/'+tot+' agentes</span>'+
  '<div class="bar"><i style="width:'+pct+'%"></i></div>'+
  '<span class="dim">'+pct+'%'+(run?' · ▶ '+run+' en curso':"")+
  // los callados NO engordan la barra: no consta que hayan terminado
  (sil?' · 💤 '+sil+' sin noticias':"")+
  (err?' · ✖ '+err:"")+' · sin fases declaradas</span></div>'}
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
  .join('<span class="arrow">→</span>')+'</div>':agentProgress(d);
 const groups={};
 d.agents.forEach(a=>{const k=a.phase||"—";
  (groups[k]=groups[k]||[]).push(a)});
 const agentRows=Object.entries(groups).map(([ph,list])=>
  (ph!=="—"||Object.keys(groups).length>1?'<h3>'+esc(ph)+'</h3>':"")+
  list.map(a=>{
   // un agente callado NO enseña "→ tool" como si la estuviera ejecutando:
   // enseña la última que se le vio, que es lo que consta
   const tail=a.bucket==="running"?
    "→ "+(a.lastTool||"—")+" · "+(a.lastToolSummary||""):
    a.bucket==="silent"?
    "última: "+(a.lastTool||"—")+" · "+(a.lastToolSummary||""):
    (a.result||a.lastToolSummary||"");
   return '<a class="arow" href="#/run/'+esc(d.runId)+'/agent/'+
   esc(a.agentId)+'"><span class="aline"><span class="dot '+
   (a.bucket==="running"?"dot-run pulse":a.bucket==="done"?"dot-ok":
    a.bucket==="error"?"dot-err":a.bucket==="silent"?"dot-silent":
    "dot-dim")+'"></span>'+
   // sin label no repetimos el id: se pinta una vez y con más peso
   (a.label?'<span class="mono aid">'+esc(a.agentId)+'</span><strong>'+
    esc(a.label)+'</strong>':'<strong class="mono">'+esc(a.agentId)+
    '</strong>')+'<span class="badge">'+esc(a.type||"?")+
   '</span><span class="dim">'+(a.calls??"?")+' calls · '+
   fmtTok(a.tokens)+' tok</span><span class="dim grow" title="'+
   esc(tail)+'">'+esc(tail)+'</span>'+
   (a.activeForS!=null?'<span class="dim">'+ago(a.activeForS)+'</span>':
    a.bucket==="silent"?'<span class="dim" title="'+esc(SILENT_HINT)+
     '">💤 sin noticias'+(a.silentForS!=null?" hace "+ago(a.silentForS):"")+
     '</span>':"")+'</span>'+
   (a.promptPreview?'<span class="aprompt" title="'+esc(a.promptPreview)+
    '">📋 '+esc(a.promptPreview)+'</span>':"")+'</a>'}).join("")).join("");
 const elapsed=d.live?(d.elapsedS!=null?'⏱ '+fmtSec(d.elapsedS)+' en curso':
  'en curso'):fmtDur(d.durationMs);
 return '<div class="runhead"><a href="#/">← workflows</a>'+
  '<h2><span class="dot '+dotOf(d.status)+(d.live?" pulse":"")+
  '"></span> '+(d.hasName?esc(d.name):'<span class="mono">'+esc(d.runId)+
   '</span> <span class="tag" title="'+esc(NO_NAME)+'">sin nombre</span>')+
  ' <span class="dim">'+esc(d.status)+
  '</span></h2><div class="subhead">'+
  (d.hasName?'<span class="uid">'+esc(d.runId)+'</span>':"")+
  // sin .js en disco no se ofrece un enlace a una vista vacía: se dice que no
  // lo hay (===false: un payload viejo sin el campo mantiene el enlace)
  (d.hasScript===false?'<span class="tag" title="'+esc(NO_SCRIPT)+
   '">sin script</span>':
   '<a href="#/run/'+esc(d.runId)+'/script">📜 ver script</a>')+'</div>'+
  '<div class="stats"><span>'+(d.agentCount??"?")+
  ' agentes</span><span>'+fmtTok(d.totalTokens)+' tok</span><span>'+
  (d.totalToolCalls??"?")+' tool-calls</span><span>'+elapsed+'</span>'+
  (d.model?'<span class="mono">'+esc(d.model)+'</span>':"")+
  (d.lastActivityS!=null?'<span>últ. act. hace '+
   ago(d.lastActivityS)+'</span>':"")+'</div></div>'+
  // un error de DATOS se pinta, no se traduce a "cero agentes": si el
  // workflowProgress del journal no se puede recorrer, la lista de abajo sale
  // vacía y sin esta línea eso se leería como "este run no tuvo agentes"
  (d.error?'<p class="err">⚠ '+esc(d.error)+'</p>':"")+stepper+agentRows+
  (d.logs&&d.logs.length?'<h3>Narrador</h3><ul class="logs">'+
   d.logs.map(l=>'<li>'+esc(l)+'</li>').join("")+'</ul>':"")+
  (d.result!=null?'<details data-id="result"><summary>🎯 Resultado '+
   'final</summary><pre>'+esc(JSON.stringify(d.result,null,2))+
   '</pre></details>':"")}
function vScript(d){
 const head='<div class="agenthead"><a href="#/run/'+esc(d.runId)+
  '">← run</a>'+(d.hasName?'<strong>'+esc(d.name)+'</strong>'+
   '<span class="uid">'+esc(d.runId)+'</span>':
   '<strong class="mono">'+esc(d.runId)+'</strong>')+
  '<span class="badge">script</span>'+
  (d.source?'<span class="dim">'+fmtB(d.bytes)+
   (d.truncated?' · recortado':"")+'</span>':"")+
  '</div>';
 if(!d.source)return head+'<div class="empty"><p>📄 '+
  esc(d.error||(d.path?"el .js está en disco pero vacío":
   "este run no conservó su script"))+'</p>'+
  '<p>No todos los runs guardan su <span class="mono">.js</span>: cuando la '+
  'sesión no lo persistió no hay nada que enseñar — y no se inventa.</p>'+
  '</div>';
 const gut=d.source.split("\n").map((_,i)=>i+1).join("\n");
 return head+(d.path?'<p class="uid">'+esc(d.path)+'</p>':"")+
  '<div class="code"><pre class="gutter">'+gut+'</pre>'+
  '<pre class="src">'+hi(d.source)+'</pre></div>'+
  (d.truncated?'<p class="dim">… fichero recortado: sólo se sirven los '+
   'primeros '+d.source.length+' caracteres de '+fmtB(d.bytes)+'</p>':"")}
function vTask(d){
 const head='<div class="agenthead"><a href="#/">← tareas</a>'+
  '<strong class="mono">'+esc(d.taskid)+'</strong>'+
  '<span class="dot '+taskDotOf(d.state)+'"></span><span class="dim">'+
  esc(taskStateLabel(d.state))+'</span>'+
  '<span class="badge">exit '+(d.exit==null?"—":d.exit)+'</span>'+
  '<span class="dim">'+fmtB(d.sizeBytes)+'</span>'+
  (d.lastActivityS!=null?'<span class="dim">act. hace '+
   ago(d.lastActivityS)+'</span>':"")+'</div>';
 const meta='<p class="uid">'+esc(d.cwd||"")+' · '+esc(d.session||"")+
  '</p><p class="mono">'+esc(d.command||"—")+'</p>';
 // error de DATOS (el .output desapareció o se volvió ilegible ENTRE el
 // censo y la lectura): se pinta, no se traduce en "sin output" mudo
 const err=d.error?'<p class="err">⚠ '+esc(d.error)+'</p>':"";
 const tail=d.outputTail!=null?
  '<details data-id="tail" open><summary>cola del output'+
  (d.outputTruncated?' (recortada — <a href="'+esc(apiFor(route()))+
   '?full=1" target="_blank">ver completo</a>)':"")+
  '</summary><pre>'+esc(d.outputTail)+'</pre></details>':
  '<p class="dim">sin output que enseñar</p>';
 return head+meta+err+tail}
function vAgent(d){
 const head='<div class="agenthead"><a href="#/run/'+esc(d.runId)+
  '">← run</a>'+(d.label?'<strong>'+esc(d.label)+'</strong>'+
   '<span class="uid">'+esc(d.agentId)+'</span>':
   '<strong class="mono">'+esc(d.agentId)+'</strong>')+
  '<span class="badge">'+esc(d.agentType||"?")+'</span>'+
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
    ' (truncado — <a href="'+esc(apiFor(route()))+'?full=1" target='+
    '"_blank">JSON completo</a>)':"")+'</summary><pre>'+esc(e.output)+
   '</pre></details></div>';
  return '<div class="ev ev-text"><span class="ts">'+fmtTs(e.ts)+
   '</span><span class="delta">'+delta+'</span>'+
   '<div class="bubble">'+esc(e.text)+'</div></div>'}).join("");
 return head+'<div class="events">'+ev+'</div>'}
tick();
</script></body></html>"""


class ApiHandler(BaseHTTPRequestHandler):
    root = ws.DEFAULT_ROOT
    window = ws.ACTIVE_WINDOW_SEC
    silent_sec = ws.AGENT_SILENT_SEC
    # None = autodetección (ver ws._bg_tmp_bases) -- mismo default que el CLI
    # sin --tmp-root. Resuelto UNA vez en main() (CLI > settings file >
    # autodetectar) y horneado aquí vía make_server(): el servidor NO relee
    # el settings file en cada tick de 2 s, sólo al arrancar (tarea 14).
    tmp_root = None
    # Tope de tareas que /api/index enriquece y sirve (tarea 17/v0.4.0) --
    # MISMA regla que tmp_root/silent_sec: resuelto UNA vez en main() desde
    # .claude/bg-monitor.local.md y horneado vía make_server(), nunca releído
    # por request.
    history_limit = ws.DEFAULT_HISTORY_LIMIT
    # Umbral running/ended de una tarea SIN notificación (tarea 18/v0.4.x,
    # ver ws._bg_task_state()) -- MISMA regla que history_limit: resuelto UNA
    # vez en main() y horneado vía make_server(), nunca releído por request.
    running_sec = ws.TASK_RUNNING_SEC
    server_version = "bg-web/" + VERSION

    def log_message(self, fmt, *args):  # sin ruido en stdout
        pass

    # ¿se ha empezado ya a escribir una respuesta en esta conexión? Lo mira
    # _fail: meter un segundo status line detrás de uno ya enviado no arregla
    # nada, sólo convierte una respuesta rota en un flujo HTTP corrupto.
    _responded = False

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._responded = True
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _host_ok(self):
        host = (self.headers.get("Host") or "").split(":")[0].lower()
        return host in ("127.0.0.1", "localhost")

    def do_GET(self):
        """Red de seguridad: NINGUNA petición puede matar el hilo del handler.

        Los datos los escribe otro proceso y su forma no es un contrato, así
        que cada parser se blinda por su cuenta; esto es lo que hay debajo
        cuando aun así se cuela algo. Sin ello, una excepción sube hasta
        socketserver, que la imprime y CIERRA la conexión: el navegador no
        recibe ni un 500, sólo una petición que muere, y el dashboard —que
        repregunta cada 2 s— se queda en blanco sin decir por qué. Un 500 con
        el error dentro es peor que un 200, pero infinitamente mejor que el
        silencio, y además es lo que hace que el fallo se VEA.

        El flag se REARMA en cada petición y no sólo al crear el handler: hoy
        el servidor habla HTTP/1.0 (una petición por conexión, instancia
        nueva cada vez), pero en cuanto alguien ponga
        `protocol_version = "HTTP/1.1"` la misma instancia atenderá varias
        seguidas y un flag pegado dejaría sin 500 a todas menos la primera.
        """
        self._responded = False
        try:
            self._dispatch_get()
        except Exception as exc:              # noqa: BLE001 — es la red, ver ^
            self._fail(exc)

    def _fail(self, exc):
        """500 con el error dentro — o cierre limpio si ya no cabe uno.

        El caso "ya se había empezado a responder" es real y tiene nombre: el
        cliente que corta la conexión a media escritura (ConnectionResetError
        / BrokenPipeError en wfile.write). Eso NO es un fallo del servidor y
        no merece ni un traceback ni un segundo intento de responder: se cierra
        la conexión y se acabó.
        """
        if self._responded:
            self.close_connection = True
            return
        try:
            self._json({"error": "fallo interno: %s: %s"
                                 % (type(exc).__name__, exc)}, 500)
        except Exception:
            self.close_connection = True

    def _dispatch_get(self):
        if not self._host_ok():
            return self._json({"error": "host no permitido"}, 403)
        path, _, query = self.path.partition("?")
        qs = urllib.parse.parse_qs(query)
        full = qs.get("full", ["0"])[0] in ("1", "true")
        if path == "/" or path == "/index.html":
            body = PAGE.encode("utf-8")
            self._responded = True
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/api/health":
            return self._json({"ok": True, "version": VERSION,
                               "root": self.root})
        if path == "/api/index":
            return self._json(api_index(self.root, self.window,
                                        silent_sec=self.silent_sec,
                                        tmp_root=self.tmp_root,
                                        history_limit=self.history_limit,
                                        running_sec=self.running_sec))
        m = re.match(r"^/api/task/([^/]+)$", path)
        if m:
            payload = api_task(self.root, self.tmp_root, self.window,
                               m.group(1), full,
                               running_sec=self.running_sec)
            if payload is None:
                return self._json({"error": "tarea desconocida"}, 404)
            return self._json(payload)
        m = re.match(r"^/api/run/([^/]+)/agent/([^/]+)$", path)
        if m:
            payload = api_agent(self.root, self.window,
                                m.group(1), m.group(2), full,
                                silent_sec=self.silent_sec)
            if payload is None:
                return self._json({"error": "run desconocido"}, 404)
            return self._json(payload)
        m = re.match(r"^/api/run/([^/]+)/script$", path)
        if m:
            payload = api_script(self.root, self.window, m.group(1),
                                 silent_sec=self.silent_sec)
            if payload is None:
                return self._json({"error": "run desconocido"}, 404)
            return self._json(payload)
        m = re.match(r"^/api/run/([^/]+)$", path)
        if m:
            payload = api_run(self.root, self.window, m.group(1),
                              silent_sec=self.silent_sec)
            if payload is None:
                return self._json({"error": "run desconocido"}, 404)
            return self._json(payload)
        return self._json({"error": "ruta desconocida: %s" % path}, 404)

    def do_POST(self):
        self._responded = False
        try:
            self._dispatch_post()
        except Exception as exc:              # noqa: BLE001 — ver do_GET
            self._fail(exc)

    def _dispatch_post(self):
        if not self._host_ok():
            return self._json({"error": "host no permitido"}, 403)
        if self.path == "/api/shutdown":
            self._json({"ok": True})
            threading.Thread(target=self.server.shutdown,
                             daemon=True).start()
            return
        return self._json({"error": "ruta desconocida"}, 404)


def _health_at(base):
    """dict del /api/health o None si no responde."""
    try:
        with urllib.request.urlopen(base + "/api/health", timeout=1) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return None


def _health(port):
    return _health_at("http://127.0.0.1:%d" % port)


def make_server(root, port=DEFAULT_PORT, window=ws.ACTIVE_WINDOW_SEC,
               silent_sec=ws.AGENT_SILENT_SEC, tmp_root=None,
               history_limit=ws.DEFAULT_HISTORY_LIMIT,
               running_sec=ws.TASK_RUNNING_SEC):
    handler = type("Handler", (ApiHandler,),
                   {"root": root, "window": window, "silent_sec": silent_sec,
                    "tmp_root": tmp_root, "history_limit": history_limit,
                    "running_sec": running_sec})
    return ThreadingHTTPServer(("127.0.0.1", port), handler)


def main():
    ap = argparse.ArgumentParser(
        description="Monitor web de los workflows de Claude Code.")
    ap.add_argument("action", nargs="?", choices=["stop"],
                    help="'stop' = parar el servidor")
    ap.add_argument("--port", type=int, default=None,
                    help="def: %d, o 'port' de .claude/bg-monitor.local.md "
                         "si existe (RESTART del servidor para que un cambio "
                         "de puerto surta efecto)" % DEFAULT_PORT)
    ap.add_argument("--root", default=ws.DEFAULT_ROOT,
                    help="dir de proyectos (def: ~/.claude/projects)")
    ap.add_argument("--active-window", type=int,
                    default=None, dest="active_window",
                    help="def: %d, o 'active_window_sec' de "
                         ".claude/bg-monitor.local.md si existe"
                         % ws.ACTIVE_WINDOW_SEC)
    ap.add_argument("--tmp-root", default=None, dest="tmp_root",
                    help="base tmp de las tareas background (Bash "
                         "run_in_background=true); def: autodetección, o "
                         "'tmp_root' de .claude/bg-monitor.local.md si "
                         "existe (RESTART del servidor para que un cambio "
                         "surta efecto)")
    ap.add_argument("--ensure", action="store_true",
                    help="arranca en background si no corre ya; imprime URL")
    ap.add_argument("--stop", action="store_true")
    ap.add_argument("--ensure-tries", type=int, default=50,
                    help=argparse.SUPPRESS)
    args = ap.parse_args()

    # PRECEDENCIA (tarea 16, extendida en la 14 a --tmp-root): --port/
    # --active-window/--tmp-root explícitos > settings file
    # (.claude/bg-monitor.local.md del cwd donde se lanza bg-web.py) >
    # default de fábrica. default=None arriba es el CENTINELA que distingue
    # "no lo pasaron" de "pasaron el valor por defecto"; sin él el settings
    # file no podría aplicarse nunca. Un cambio de puerto/tmp_root en el
    # fichero sólo se recoge al ARRANCAR el proceso -- de ahí el aviso en el
    # --help y en el README: el servidor ya vivo sigue con lo que tenía al
    # arrancar.
    settings = ws.load_settings()
    if args.port is None:
        args.port = settings["port"]
    if args.active_window is None:
        args.active_window = settings["active_window_sec"]
    if args.tmp_root is None:
        args.tmp_root = settings["tmp_root"]
    # 'agent_silent_sec' (tarea 16, F1) no tiene flag de CLI propio -- settings
    # file > default de fábrica, sin el baile del centinela (no hay flag del
    # que distinguir "omitido"). Se resuelve UNA vez al arrancar el proceso y
    # viaja al handler vía make_server()/ApiHandler.silent_sec: el servidor no
    # relee el fichero de settings en cada tick de 2 s, sólo al arrancar —
    # igual que 'port'/'tmp_root', un cambio exige reiniciar (ver README).
    silent_sec = settings["agent_silent_sec"]
    # 'history_limit' (tarea 17/v0.4.0): MISMO patrón que 'agent_silent_sec'
    # -- sin flag de CLI propio, settings file > default de fábrica, resuelto
    # una vez y horneado en el handler vía make_server()/ApiHandler.
    # history_limit -- un cambio en el fichero exige reiniciar el servidor,
    # igual que el resto de settings de esta sección.
    history_limit = settings["history_limit"]
    # 'task_running_sec' (tarea 18/v0.4.x): MISMO patrón que 'history_limit'
    # -- umbral running/ended de una tarea SIN notificación (ver
    # ws._bg_task_state()), sin flag de CLI propio, resuelto una vez y
    # horneado en el handler vía make_server()/ApiHandler.running_sec.
    task_running_sec = settings["task_running_sec"]

    url = "http://127.0.0.1:%d" % args.port

    if args.stop or args.action == "stop":
        if _health(args.port) is None:
            print("bg-web: no hay servidor en %s" % url)
            return
        try:
            req = urllib.request.Request(url + "/api/shutdown",
                                         data=b"", method="POST")
            urllib.request.urlopen(req, timeout=2).read()
        except Exception as exc:
            print("bg-web: no se pudo parar (%s): %s" % (url, exc))
            sys.exit(1)
        print("bg-web: servidor parado (%s)" % url)
        return

    if args.ensure:
        if _health(args.port):
            print("bg-web ya está corriendo: %s" % url)
            return
        # -X utf8: el servidor hereda el modo UTF-8 que los comandos ya se
        # aplican en su línea `!`. Sin él, el hijo arranca con la codificación
        # local (cp1252 en Windows) y cualquier lectura de fichero que no fije
        # encoding explícito trata los journals —que el CLI escribe en UTF-8—
        # como cp1252. Es defensa en profundidad: read_json_retry ya fija el
        # suyo, pero el servidor no puede depender de que nadie lo olvide.
        cmd = [sys.executable, "-X", "utf8", os.path.abspath(__file__),
               "--port", str(args.port), "--root", args.root,
               "--active-window", str(args.active_window)]
        # tmp_root YA resuelto arriba (CLI > settings > None); si sigue en
        # None el hijo lo vuelve a resolver igual desde el mismo settings
        # file (hereda el cwd del padre) -- sólo hace falta pasarlo cuando
        # hay un valor concreto que un 'None' en la línea de comandos no
        # podría representar sin ambigüedad.
        if args.tmp_root is not None:
            cmd += ["--tmp-root", args.tmp_root]
        kw = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
              "stdin": subprocess.DEVNULL, "close_fds": True}
        if os.name == "nt":
            # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
            kw["creationflags"] = 0x00000008 | 0x00000200
        else:
            kw["start_new_session"] = True
        subprocess.Popen(cmd, **kw)
        for _ in range(args.ensure_tries):
            if _health(args.port):
                print("bg-web arrancado: %s" % url)
                return
            time.sleep(0.1)
        print("bg-web: ERROR — el servidor no respondió en %s "
              "(¿puerto ocupado? ¿python sin permisos?)" % url)
        sys.exit(1)

    srv = make_server(args.root, args.port, args.active_window, silent_sec,
                      args.tmp_root, history_limit, task_running_sec)
    print("bg-web escuchando en %s" % url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
