#!/usr/bin/env python3
"""
bg-monitor.py — Inspecciona el estado de los workflows del Workflow tool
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
  bg-monitor.py                  # workflow activo si lo hay, si no el más reciente
  bg-monitor.py --list           # índice de todos los runs encontrados
  bg-monitor.py --all            # informe completo de todos los runs
  bg-monitor.py --run <id|substr># un run concreto (por runId o nombre)
  bg-monitor.py --active         # sólo lo que corre AHORA (vista viva)
  bg-monitor.py --agent <id|lbl> # traza de UN agente, buscado en TODOS los
                                      # runs (vivos e históricos); el id puede ir
                                      # abreviado. --run sólo acota la búsqueda
  bg-monitor.py --full           # no truncar previews largos
  bg-monitor.py --json           # salida estructurada (machine-readable)
  bg-monitor.py --root <dir>     # override de ~/.claude/projects
"""

import argparse
import collections
import datetime
import glob
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import threading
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

# Mirror LITERAL de bg-web.DEFAULT_PORT (tarea 16). No se importa desde ahí:
# bg-web.py YA importa este módulo (ver _load_ws() en bg-web.py) para no
# reimplementar el parsing (regla del repo); importar en la otra dirección
# crearía un ciclo. test_settings.py comprueba que ambos literales no diverjan.
DEFAULT_PORT = 8378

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
def as_number(v, default=0):
    """`v` como número finito, o `default` cuando no hay ninguno legible.

    Los journals los escribe OTRO proceso y el tipo de sus campos no es un
    contrato: 'durationMs', 'totalTokens' u 'output_tokens' pueden llegar como
    str ('50'), None, lista o dict. Criterio:

    - un número escrito como texto SÍ es un dato -> se convierte (no perder un
      dato legible por un tipo flojo es lo contrario de inventarlo);
    - lo que no se puede leer -> `default`, nunca una excepción que se lleve
      por delante la vista entera por un campo suelto;
    - NaN e infinito quedan fuera: no son cantidades pintables, y un inf
      además revienta el int() de fmt_dur con OverflowError;
    - bool queda fuera a propósito: True no es "1 token", es un campo con el
      tipo equivocado.
    """
    if v is None or isinstance(v, bool):
        return default
    if isinstance(v, (int, float)):
        return v if math.isfinite(v) else default
    if isinstance(v, str):
        s = v.strip()
        try:
            return int(s)
        except ValueError:
            pass
        try:
            f = float(s)
        except ValueError:
            return default
        return f if math.isfinite(f) else default
    return default


def ms_to_local(ms):
    if not ms:
        return "—"
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ms / 1000.0))
    except Exception:
        return str(ms)


def fmt_dur(ms):
    """Milisegundos -> '3m20s'. '—' cuando no hay una duración legible.

    El guion cubre los dos casos: el campo ausente/0 (como siempre) y el campo
    ilegible (un str no numérico, una lista). Un durationMs con el tipo
    equivocado tumbaba print_index y las dos tablas de runs con TypeError al
    dividir; y decir "0s" habría sido peor que decir "no sé".
    """
    if not ms:
        return "—"
    ms = as_number(ms, None)
    if ms is None:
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
    """Recuento de tokens -> '3.0k' / '50'. '—' cuando no es legible.

    Ausente o 0 sigue siendo "0" (es lo que consta: no hubo tokens); lo que
    cambia es que un valor con el tipo equivocado ya no revienta la
    comparación `n >= 1000` con TypeError — se pinta '—' porque de ése no
    sabemos el recuento.
    """
    if not n:
        return "0"
    n = as_number(n, None)
    if n is None:
        return "—"
    if n >= 1000:
        return f"{n/1000:.1f}k"
    return str(n)


def fmt_size(n):
    """Bytes -> '1.2 KB' / '340 B'. '—' cuando no es legible.

    Mismo criterio que fmt_tokens/fmt_dur: as_number() antes de comparar o
    dividir, para que un sizeBytes con el tipo equivocado pinte un guion en
    vez de tumbar el render con TypeError.
    """
    if n is None:
        return "—"
    n = as_number(n, None)
    if n is None:
        return "—"
    if n >= 1024:
        return f"{n / 1024:.1f} KB"
    return f"{int(n)} B"


def trunc(text, n, full=False):
    if text is None:
        return ""
    text = str(text).replace("\n", " ⏎ ").strip()
    if full or len(text) <= n:
        return text
    return text[: n - 1] + "…"


def parse_ts(s):
    """ISO-8601 ('2026-06-01T17:36:24.440Z') -> epoch en segundos, o None.

    Los eventos de journal.jsonl NO llevan timestamp; el único reloj fiable por
    agente está en cada registro del transcript (campo 'timestamp')."""
    if not isinstance(s, str) or not s:
        return None
    try:
        return datetime.datetime.fromisoformat(
            s.replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError):
        return None


def fmt_span(start, end):
    """Duración entre dos epochs (segundos) -> '3m20s', o '—'."""
    if not start or not end:
        return "—"
    ms = (end - start) * 1000.0
    return fmt_dur(ms) if ms >= 0 else "—"


# --- caché de lecturas de disco --------------------------------------------
# POR QUÉ VIVE AQUÍ Y NO EN EL MONITOR WEB: el parser caro es de este módulo
# (summarize_agent_transcript / read_json_retry), y la web lo alcanza SIEMPRE a
# través de discover_active() -> _live_model() -> _live_agent_detail(). Desde
# fuera no hay punto donde interceptarlo sin monkeypatchear el módulo, y
# re-implementar el parseo en la web está prohibido por diseño (ver CLAUDE.md).
# Medido: /api/index re-parseaba 6,6 MB de transcripts + 2 MB de journals en
# CADA tick del dashboard (uno cada 2 s) porque nada de eso pasaba por la
# TranscriptCache de la web, que sólo cubre /api/run/<id>/agent/<id>.
#
# El CLI no gana nada (proceso de un solo uso: todo son fallos de caché) pero
# tampoco pierde: un dict que se construye y se tira, cero syscalls extra
# —el os.stat del sello ya se hacía en _live_agent_detail—, cero I/O extra.
# Lo que NO se podía hacer es cachear "por N segundos": un transcript que crece
# tiene que releerse en el tick siguiente, si no el monitor miente.
class FileCache(object):
    """Memo de lecturas de fichero invalidada por el propio fichero.

    - **Nada rancio**: el valor sólo vale mientras el sello (mtime_ns, size) no
      cambie. Un transcript que crece cambia de tamaño y de mtime -> fallo de
      caché -> se relee. No hay TTL: el disco es la autoridad, no el reloj.
      Además se re-sella DESPUÉS de leer y sólo se guarda si el sello no se
      movió: un fichero que crece MIENTRAS lo parseamos no deja en la caché una
      lectura a medias sellada como si fuera la definitiva.
    - **Acotada**: LRU de `maxsize` entradas. El monitor vive días y cada run
      nuevo trae agentes nuevos; sin tope, la caché sería una fuga lenta.
    - **Thread-safe**: el servidor es ThreadingHTTPServer. El lock protege sólo
      el dict; el parseo ocurre FUERA de él, así que dos hilos pueden parsear a
      la vez el mismo fichero (trabajo desperdiciado, nunca corrupción) en vez
      de serializar el servidor entero detrás de una lectura de MB.

    Los valores se devuelven COMPARTIDOS, sin copiar (igual que la
    TranscriptCache de la web, que ya funcionaba así): quien los recibe los
    trata como de SÓLO LECTURA. Mutar un resultado cacheado se lo estaría
    mutando a todos los que vengan detrás.
    """

    def __init__(self, maxsize):
        self._d = collections.OrderedDict()
        self._lock = threading.Lock()
        self._maxsize = max(1, int(maxsize))
        self._hits = 0
        self._misses = 0

    @staticmethod
    def _stamp(path):
        """(mtime_ns, size) del fichero, o None si no se puede sellar.

        ValueError además de OSError: una ruta con un NUL sube «embedded null
        character», que no es OSError. Sin sello no se cachea NADA — es la
        respuesta honesta a "no sé si esto ha cambiado".
        """
        try:
            st = os.stat(path)
        except (OSError, ValueError):
            return None
        return (st.st_mtime_ns, st.st_size)

    def get(self, path, variant, produce):
        """Valor cacheado para (path, variant) o `produce()` recién ejecutado.

        `variant` distingue lecturas distintas del MISMO fichero (p. ej. el
        flag full), y `produce` es un callable sin argumentos para que la caché
        no tenga que saber nada de lo que cachea.
        """
        before = self._stamp(path)
        if before is None:
            return produce()
        key = (path, variant)
        with self._lock:
            hit = self._d.get(key)
            if hit is not None and hit[0] == before:
                self._d.move_to_end(key)
                self._hits += 1
                return hit[1]
            self._misses += 1
        data = produce()
        if self._stamp(path) != before:
            return data      # cambió mientras leíamos: no se guarda
        with self._lock:
            self._d[key] = (before, data)
            self._d.move_to_end(key)
            while len(self._d) > self._maxsize:
                self._d.popitem(last=False)
        return data

    def clear(self):
        with self._lock:
            self._d.clear()
            self._hits = self._misses = 0

    def stats(self):
        with self._lock:
            return {"entries": len(self._d), "maxsize": self._maxsize,
                    "hits": self._hits, "misses": self._misses}


# Topes. Un transcript resumido pesa poco (traza de tools + último texto), pero
# el último texto de un agente no está recortado en origen: 128 entradas son de
# sobra para el dashboard (los agentes de los runs vivos + los que se abren a
# mano) y acotan el peor caso en unas pocas decenas de MB. Los journals finales
# del árbol real son 19 y ~105 KB cada uno; 64 cubre un árbol tres veces mayor.
TRANSCRIPT_CACHE_MAX = 128
JSON_CACHE_MAX = 64

TRANSCRIPT_CACHE = FileCache(TRANSCRIPT_CACHE_MAX)
JSON_CACHE = FileCache(JSON_CACHE_MAX)


# --- descubrimiento de journals --------------------------------------------
def read_json_retry(path, tries=3):
    """Lee un JSON tolerando una escritura a medio camino (workflow vivo).

    encoding="utf-8" NO es opcional: el CLI escribe estos journals en UTF-8 y
    llevan emojis y flechas (✅ ▶ → 🎯) en logs y resultados. Sin el encoding
    explícito, open() usa la codificación local — cp1252 en Windows — y un solo
    emoji lanza UnicodeDecodeError, que al ser subclase de ValueError caía en el
    except de abajo, agotaba los reintentos y devolvía __error__: el journal se
    descartaba EN SILENCIO y el run desaparecía del histórico.
    Sólo se notaba en el monitor web, porque los comandos lo tapaban lanzando el
    inspector con `py -X utf8` mientras que el servidor de --ensure no lo hacía:
    5 de 16 runs reales eran invisibles en la web y visibles en el CLI.

    errors="replace" tampoco es opcional, y por el MISMO fallo entrando por la
    otra puerta: fijar la codificación arregla el journal bien escrito, pero un
    byte inválido —un journal pillado a medio escribir, un fichero copiado a
    medias— sigue lanzando UnicodeDecodeError, agota los tres reintentos y
    devuelve __error__, con lo que is_journal() vuelve a descartar el run sin
    decir nada. Y esto lee TODOS los journals finales: un byte suelto borraba
    un run entero del histórico. Con 'replace' ese byte se convierte en U+FFFD
    dentro de la cadena donde esté y el resto del journal —estado, agentes,
    fases— llega intacto: perder un carácter es infinitamente mejor que perder
    el run. Es además la convención que CLAUDE.md ya declaraba para TODOS los
    lectores del repo («errors="replace" y captura de (OSError, ValueError)»);
    éste era el único que la incumplía.

    CACHEADO por (mtime_ns, size) del fichero: el dashboard llama aquí una vez
    por journal final (2 MB en el árbol real) y una vez por .meta.json de cada
    agente en CADA tick de 2 s. El dict devuelto es COMPARTIDO: sólo lectura.
    Además la caché se traga los reintentos de un fichero corrupto, que costaban
    150 ms de sleep por llamada mientras el fichero no cambiara.
    """
    return JSON_CACHE.get(path, ("json", tries),
                          lambda: _read_json_uncached(path, tries))


def _read_json_uncached(path, tries=3):
    last = None
    for _ in range(tries):
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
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


# --- subagentes PUROS (Agent/Task tool, sin Workflow tool) -----------------
# Un subagente lanzado directo con la tool Agent/Task no tiene journal propio
# ni 'result': la única fuente de si ya terminó es el jsonl de la SESIÓN
# PADRE que lo lanzó — ahí queda, como en cualquier tool-call, el tool_use
# que lo lanzó (name="Agent") y, cuando vuelve, un tool_result cuyo
# tool_use_id es el mismo id. session_tool_results() indexa ese jsonl una vez
# y devuelve el set de tool_use_ids ya resueltos: done-detection es entonces
# "¿el toolUseId del agente está en este set?".
def parent_session_path(root, cwd_encoded, session_id):
    """<root>/<cwd_encoded>/<session_id>.jsonl — el jsonl de la sesión que
    lanzó el subagente, HERMANO de su directorio de sesión, no dentro."""
    return os.path.join(root, cwd_encoded, session_id + ".jsonl")


def _scan_tool_result_times(path):
    """{tool_use_id: epoch|None} de cada tool_result en `path`.

    El valor es CUÁNDO se registró ese result, que es lo que permite saber si
    sigue en pie (ver result_still_stands): un agente que escribió DESPUÉS no
    está terminado, por mucho que su result conste. None = terminó pero sin
    fecha legible; eso es distinto de "no está" (= no terminó), así que la
    clave se guarda igual.

    Nunca lanza: un byte inválido o un record raro cuesta ESE record, nunca el
    fichero entero.
    """
    out = {}
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    d = json.loads(line)
                    if not isinstance(d, dict):
                        continue
                    msg = d.get("message")
                    content = msg.get("content") if isinstance(msg, dict) \
                        else None
                    if not isinstance(content, list):
                        continue
                    ts = parse_ts(d.get("timestamp"))
                    for c in content:
                        if not (isinstance(c, dict)
                                and c.get("type") == "tool_result"):
                            continue
                        tid = c.get("tool_use_id")
                        if not isinstance(tid, str):
                            continue
                        # Si el mismo id apareciera dos veces, manda el
                        # registro MÁS NUEVO: es el result vigente.
                        prev = out.get(tid) if tid in out else None
                        if tid not in out or (ts is not None
                                              and (prev is None or ts > prev)):
                            out[tid] = ts
                except (ValueError, AttributeError, TypeError):
                    continue
    except (OSError, ValueError):
        return {}
    return out


def session_tool_result_times(path):
    """Dict (COMPARTIDO, sólo lectura) {tool_use_id: epoch|None} de la sesión
    padre `path`. Cacheado por (mtime, size) vía FileCache — mismo patrón que
    read_json_retry. {} si no se puede leer."""
    return JSON_CACHE.get(path, "toolresulttimes",
                          lambda: _scan_tool_result_times(path))


def session_tool_results(path):
    """Set de tool_use_ids con tool_result en la sesión padre `path`.

    Vista sobre session_tool_result_times() para que haya UNA sola lectura y
    UNA sola caché del jsonl de sesión (que en el árbol real son decenas de
    MB). El set se construye nuevo en cada llamada a propósito: el dict
    cacheado es compartido y de sólo lectura.
    """
    return set(session_tool_result_times(path))


RESUME_GRACE_SEC = 10


def result_still_stands(det, result_ts, now=None, grace=RESUME_GRACE_SEC,
                        window=None):
    """¿El `result` de este agente sigue siendo la última palabra?

    False —el agente está vivo otra vez— sólo con las DOS cosas a la vez:

      1. ha escrito HACE POCO (dentro de `window`, por defecto el mismo umbral
         de silencio que decide 'silent': si lleva más callado, lo que conste
         como final es lo mejor que hay), y
      2. esa escritura es POSTERIOR al momento en que se registró el result.

    La condición 2 sola NO vale, y esto es una medición, no una precaución:
    en el árbol real los OCHO subagentes de una sesión habían escrito después
    de su result —entre +12 s y +1220 s— y seis llevaban horas terminados. El
    `timestamp` del tool_result de la sesión padre puede ir muy por detrás de
    la última escritura del transcript, así que por sí solo resucitaría a todo
    el mundo. La condición 1 sola tampoco: un agente que acaba de terminar ha
    escrito hace segundos.

    Con cualquiera de los dos relojes ausente devuelve True: sin datos no se
    resucita a nadie, se mantiene lo que consta. El `grace` cubre el orden
    normal al terminar (el agente escribe su último registro y ACTO SEGUIDO la
    sesión padre apunta el tool_result): sin margen, el jitter entre esos dos
    relojes marcaría como vivo a quien acaba de terminar.

    Queda un error residual conocido y acotado: un agente que terminó hace
    menos de `window` y cuyo result se apuntó con retraso puede pintarse
    'running' hasta que caiga fuera de la ventana. Es el lado bueno del error
    —decir «trabajando» de algo que acaba de parar, en vez de «terminado» de
    algo que está escribiendo— y se corrige solo.
    """
    if not isinstance(det, dict):
        return True
    if not isinstance(result_ts, (int, float)):
        return True
    now = time.time() if now is None else now
    last_write = _newest_clock((det.get("last_write"), det.get("end_ts")), now)
    if last_write is None:
        return True
    if now - last_write > (AGENT_SILENT_SEC if window is None else window):
        return True                       # callado: el result es lo que hay
    return last_write <= result_ts + grace


# --- tareas BACKGROUND (Bash run_in_background=true) -----------------------
# Formato descubierto empíricamente en la tarea 10, verificado sobre 1313
# notificaciones reales — ver plugins/bg-monitor/tests/data/README-task-format.md.
# Un record de la sesión padre con 'content' de tipo STR conteniendo un bloque
# <task-notification> (el discriminante fiable; el 'type' observado es
# "queue-operation" pero NO es parte del contrato). Dentro, por regex sobre
# texto (no es JSON): <task-id>, <tool-use-id> (puede faltar), <status>,
# <summary> (trae el exit code en DOS fraseos: "completed (exit code N)" y
# "failed with exit code N" -- un único regex "exit code (-?\d+)" cubre
# ambos). El comando se cruza por <tool-use-id> contra el tool_use de Bash
# que lanzó la tarea, en la MISMA sesión.
_TASK_NOTIF_RE = re.compile(r"<task-notification>(.*?)</task-notification>",
                            re.S)
_TASK_ID_RE = re.compile(r"<task-id>(.*?)</task-id>", re.S)
_TASK_TOOL_USE_ID_RE = re.compile(r"<tool-use-id>(.*?)</tool-use-id>", re.S)
_TASK_STATUS_RE = re.compile(r"<status>(.*?)</status>", re.S)
_TASK_SUMMARY_RE = re.compile(r"<summary>(.*?)</summary>", re.S)
_TASK_EXIT_CODE_RE = re.compile(r"exit code (-?\d+)")

# completed/failed/killed/stopped -> done/failed (killed y stopped son fallos
# desde el punto de vista de "¿terminó bien?"; su texto de detalle sigue en
# 'summary' si hiciera falta distinguirlos más adelante). Un status fuera de
# este vocabulario NO se descarta ni se inventa -- se deja tal cual llegó,
# defensivo ante un status nuevo que el CLI empiece a emitir mañana.
_TASK_STATUS_MAP = {
    "completed": "done",
    "failed": "failed",
    "killed": "failed",
    "stopped": "failed",
}


def _parse_task_notification(block):
    """Un bloque <task-notification>...</task-notification> (SIN las
    etiquetas exteriores, ya extraído) -> dict task_id/tool_use_id/status/exit,
    o None si no trae <task-id> (nada que indexar). Nunca lanza."""
    m = _TASK_ID_RE.search(block)
    if not m:
        return None
    task_id = m.group(1).strip()
    tm = _TASK_TOOL_USE_ID_RE.search(block)
    tool_use_id = tm.group(1).strip() if tm else None
    sm = _TASK_STATUS_RE.search(block)
    raw_status = sm.group(1).strip() if sm else None
    status = _TASK_STATUS_MAP.get(raw_status, raw_status) if raw_status \
        else None
    um = _TASK_SUMMARY_RE.search(block)
    summary = um.group(1) if um else ""
    em = _TASK_EXIT_CODE_RE.search(summary)
    exit_code = int(em.group(1)) if em else None
    return {"task_id": task_id, "tool_use_id": tool_use_id,
            "status": status, "exit": exit_code}


def _scan_task_notifications_and_bash(path):
    """Un pase por la sesión padre `path`: notificaciones <task-notification>
    (taskid -> status/exit/tool_use_id) + mapa tool_use_id -> input del
    tool_use de Bash que lanzó cada tarea. Nunca lanza: un record raro cuesta
    ESE record, nunca el fichero entero."""
    notifications = {}
    bash_inputs = {}
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(d, dict):
                    continue
                content = d.get("content")
                if isinstance(content, str) \
                        and "<task-notification>" in content:
                    for block in _TASK_NOTIF_RE.findall(content):
                        try:
                            parsed = _parse_task_notification(block)
                        except (AttributeError, TypeError, ValueError):
                            parsed = None
                        if parsed is not None:
                            notifications[parsed["task_id"]] = parsed
                msg = d.get("message")
                mcontent = msg.get("content") if isinstance(msg, dict) \
                    else None
                if not isinstance(mcontent, list):
                    continue
                for c in mcontent:
                    try:
                        if not (isinstance(c, dict)
                                and c.get("type") == "tool_use"
                                and c.get("name") == "Bash"):
                            continue
                        tid = c.get("id")
                        inp = c.get("input")
                        if isinstance(tid, str) and isinstance(inp, dict):
                            bash_inputs[tid] = inp
                    except (AttributeError, TypeError):
                        continue
    except (OSError, ValueError):
        return {}, {}
    return notifications, bash_inputs


def _build_task_info(path):
    notifications, bash_inputs = _scan_task_notifications_and_bash(path)
    out = {}
    for task_id, notif in notifications.items():
        tool_use_id = notif.get("tool_use_id")
        inp = bash_inputs.get(tool_use_id) \
            if isinstance(tool_use_id, str) else None
        command = inp.get("command") if isinstance(inp, dict) else None
        rib = inp.get("run_in_background") if isinstance(inp, dict) \
            else None
        out[task_id] = {
            "command": command if isinstance(command, str) else None,
            "run_in_background": rib if isinstance(rib, bool) else None,
            "status": notif.get("status"),
            "exit": notif.get("exit"),
        }
    return out


def session_task_info(path):
    """dict (COMPARTIDO, sólo lectura) taskid -> {command, run_in_background,
    status, exit} indexando la sesión padre `path`: cruza cada
    <task-notification> con el tool_use de Bash que lanzó la tarea (por
    tool-use-id). Cada campo es None cuando falta (notificación sin
    tool-use-id, tool_use no encontrado, killed/stopped sin exit code).

    Una tarea SIN notificación (sigue corriendo, o quedó huérfana) NO
    aparece en el dict devuelto -- igual que session_tool_results() no lista
    un toolUseId sin resolver; "ausente" es la respuesta honesta a "no sé si
    terminó", no un {status: None} que invitaría a tratarla como un estado
    más. Distinguir "corriendo" de "huérfana" es trabajo de quien liste los
    .output en disco, no de este índice.

    Cacheado por (mtime, size) vía FileCache — mismo patrón que
    read_json_retry / session_tool_results, variant distinto porque indexa
    el mismo jsonl de otra forma (notificaciones + tool_use de Bash en vez de
    tool_result de Agent/Task). {} si no se puede leer."""
    return JSON_CACHE.get(path, "taskinfo",
                          lambda: _build_task_info(path))


def subagent_agent_files(session_dir):
    """Transcripts agent-*.jsonl de los subagentes PUROS de una sesión.

    Glob DIRECTO sobre <session_dir>/subagents/agent-*.jsonl: 'agent-*.jsonl'
    de glob.glob() nunca cruza os.sep, así que esto estructuralmente NO PUEDE
    matchear subagents/workflows/<runId>/agent-*.jsonl (un nivel de más) — es
    justo esa NO-recursividad la que separa a los subagentes puros (lanzados
    con la tool Agent/Task) de los agentes de un run de Workflow (esos los
    censa discover_active()/_live_model(), no esto)."""
    pattern = os.path.join(session_dir, "subagents", "agent-*.jsonl")
    return glob.glob(pattern)


def discover(root):
    """Devuelve lista de (journal_dict, journal_path) ordenada por inicio desc.

    Deduplica por runId quedándose con el journal escrito más recientemente
    (mtime de fichero, no startTime): un run reanudado/re-ejecutado escribe un
    journal nuevo bajo otra sesión con el MISMO runId, y debe reemplazar al
    registro viejo en vez de mostrarse como fila duplicada o ganar el estado
    obsoleto (p.ej. 'killed' tras un resume).
    """
    by_run = {}
    pattern = os.path.join(root, "*", "*", "workflows", "wf_*.json")
    for path in glob.glob(pattern):
        if os.path.basename(path).endswith(".meta.json"):
            continue
        obj = read_json_retry(path)
        if not is_journal(obj):
            continue
        rid = obj.get("runId") or path
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            mtime = 0
        prev = by_run.get(rid)
        if prev is None or mtime > prev[1]:
            by_run[rid] = ((obj, path), mtime)
    runs = [entry for entry, _ in by_run.values()]
    runs.sort(key=lambda r: r[0].get("startTime") or 0, reverse=True)
    return runs


# --- runs EN VUELO (estado vivo: aún sin journal final) --------------------
# Un run cuenta como "activo" sólo si se le vio ESCRIBIR algo hace menos de
# esto. El VALOR no ha cambiado (siguen siendo 30 min); lo que cambió es QUÉ
# se mide. Antes era el mtime de journal.jsonl, y ese fichero sólo se toca en
# los hand-off entre agentes ('started'/'result': un run de 18 agentes son 34
# líneas EN TOTAL), así que un run con un agente largo y nadie arrancando ni
# terminando dejaba de "tener actividad" y DESAPARECÍA de la vista de activos
# justo mientras estaba trabajando: medido en el árbol real, un run con 4
# agentes en marcha llevaba 3634 s sin tocar el journal (el doble de esta
# ventana) y había escrito hacía 2 s.
# Ahora se mide la última escritura observable del run: journal.jsonl **o**
# cualquier agent-*.jsonl (ver _fs_activity/_live_activity).
#
# LÍMITE CONOCIDO: a un agente sólo se le "ve" cuando su transcript crece, o
# sea cuando una tool VUELVE. Si se pasa 40 min dentro de UNA sola tool-call no
# escribe nada y se sigue cayendo de la lista exactamente igual que antes; esta
# ventana no lo arregla, sólo elimina los huecos ENTRE tools. Los huecos
# medidos en el árbol real (máx. 279 s) son un máximo OBSERVADO, no una cota:
# por eso la ventana sigue siendo generosa. Override con --active-window.
ACTIVE_WINDOW_SEC = 1800  # 30 min

# Un reloj por delante de 'now' no es actividad: es desajuste. Hasta esta
# holgura se toma como "ahora" (entre que tomamos now y statamos los ficheros
# el run puede escribir, y NTP mueve el reloj del sistema); más allá se
# DESCARTA ese candidato y se cae a los otros relojes. Sin el descarte, un
# timestamp adelantado —un mtime tocado a mano, un transcript con fecha
# futura— haría que now - actividad fuese siempre negativo: el run quedaría
# INMORTAL en la lista de activos y su edad clavada en 0 s para siempre.
FUTURE_GRACE_SEC = 120

# Un agente vivo que lleva MÁS de esto sin tocar su transcript deja de contarse
# como "en curso" y pasa a "sin noticias". No es lo mismo y no se puede fingir
# que lo es: lo único que sabemos de un agente es cuándo escribió por última vez.
#
# Por qué 600 s: a un agente sólo se le "ve" cuando una tool VUELVE, así que el
# hueco normal entre escrituras es el de una tool-call. El máximo OBSERVADO en
# el árbol real del usuario es 279 s (ver ACTIVE_WINDOW_SEC), o sea que esto es
# más del doble del peor hueco medido; por debajo empezaríamos a llamar "sin
# noticias" a agentes que sólo están dentro de un `npm test` largo. Y por
# encima nos acercaríamos a la ventana del RUN (1800 s), con lo que un run
# entero podría estar a punto de caerse de la lista de activos mientras sus
# agentes se siguen pintando como si trabajasen.
#
# Lo que "sin noticias" afirma es EXACTAMENTE lo que consta: este agente no ha
# escrito nada desde hace X y su run no ha registrado su 'result'. No dice que
# haya muerto (puede llevar 12 min dentro de una sola tool) ni que siga vivo.
# El caso que lo motiva es el opuesto y era una mentira redonda: cuatro agentes
# que habían terminado a las 10:04 se pintaban «activo 1h41m» a las 11:45.
AGENT_SILENT_SEC = 600  # 10 min

# Tope de tareas BACKGROUND que --tasks/el dashboard enseñan de una vez
# (tarea 17/v0.4.0). El censo completo del árbol real ronda las 1000+
# .output (ver discover_bg_tasks()); ni un listado de terminal ni la
# sección "Tareas" del dashboard necesitan pintar más que un puñado de las
# más RECIENTES -- las demás siguen alcanzables por id vía --task/find_bg_
# tasks(), que nunca pasa por este tope (busca por prefijo, no censa).
# Configurable vía .claude/bg-monitor.local.md ('history_limit'); sin
# settings file se queda en este valor.
DEFAULT_HISTORY_LIMIT = 30

# Umbral running/ended de una tarea BACKGROUND SIN notificación (bug real,
# medido en el árbol real del usuario: 16 de 30 tareas del dashboard salían
# "▶ en curso" con su .output sin tocar desde hace 1500-14000 s -- una
# terminada hace rato cuya sesión nunca escribió su <task-notification>, no
# una que sigue viva). _bg_task_state() antes trataba "sin notificación" como
# sinónimo de "running" incondicionalmente; eso era cierto SOLO mientras la
# sesión seguía viva para recibirla, y muchas tareas terminan sin que esa
# notificación llegue nunca a escribirse (la sesión que la lanzó cambia de
# cwd, se cierra, o el usuario simplemente no vuelve a preguntar).
#
# La señal que SÍ tenemos sin notificación es la actividad real del .output
# (su mtime, la misma que ya usan live_activity_of()/live_activity_age_s()):
# una tarea que sigue corriendo de verdad sigue escribiendo. Por debajo de
# este umbral "sin notificación todavía" se lee como "probablemente sigue
# viva" (running); por encima, como "terminó o se abandonó, no sabemos cómo"
# (ended) -- un tercer estado neutro, no failed ni done, porque discover_bg_
# tasks() deliberadamente NO lee el contenido del .output (ver su docstring)
# y por tanto no puede saber el resultado.
#
# Por qué 300 s (5 min): un tool-call de Bash normal tarda segundos; una
# tarea 'running' de verdad reescribe su .output con mucha más frecuencia que
# esto. Configurable vía .claude/bg-monitor.local.md ('task_running_sec');
# sin settings file se queda en este valor.
TASK_RUNNING_SEC = 300  # 5 min


# --- settings de usuario: .claude/bg-monitor.local.md (tarea 16) -----------
# Patrón "plugin-settings" de Claude Code: frontmatter YAML entre '---' en un
# fichero por-proyecto, gestionado a mano por el usuario, NUNCA versionado
# (ver .gitignore). El plugin es stdlib puro (ver CLAUDE.md del repo) así que
# el parser es DELIBERADAMENTE artesanal -- nada de `import yaml`, que no es
# stdlib. No hace falta más que cuatro escalares: no hay listas, ni anidado,
# ni multi-línea.
_SETTINGS_INT_FIELDS = ("port", "active_window_sec", "agent_silent_sec",
                        "history_limit", "task_running_sec")


def load_settings(cwd=None):
    """Lee <cwd o os.getcwd()>/.claude/bg-monitor.local.md y devuelve
    {port, active_window_sec, agent_silent_sec, tmp_root, history_limit,
    task_running_sec}.

    Cualquier campo AUSENTE o MAL FORMADO cae al valor de fábrica
    (DEFAULT_PORT/ACTIVE_WINDOW_SEC/AGENT_SILENT_SEC/None/
    DEFAULT_HISTORY_LIMIT/TASK_RUNNING_SEC) -- campo a campo,
    no fichero a fichero: un 'port' con un valor no numérico no debe tirar un
    'active_window_sec' bueno que esté al lado.

    NUNCA lanza -- mismo principio que read_json_retry()/_scan_task_notifications
    para datos que escribe/edita OTRO proceso (aquí, a mano, el usuario, con
    más razón para tolerar un error de formato): fichero ausente, ilegible,
    con bytes inválidos o sin el '---' de cierre -> defaults completos.
    encoding="utf-8", errors="replace" (nunca UnicodeDecodeError) y
    except (OSError, ValueError) alrededor de la apertura (una ruta con un
    NUL, un directorio con ese nombre en vez de fichero, permisos).

    Claves desconocidas se ignoran. El parser NO es YAML: primera línea
    '---', pares 'clave: valor' (split en el PRIMER ':', para no romper un
    valor tipo 'C:\\ruta' en Windows) hasta la segunda '---'; sin esa segunda
    marca el bloque no está bien formado y se cae a defaults enteros --
    "no sé dónde termina el frontmatter" es tan poco fiable como no tener
    ninguno. Los valores se despojan de espacios y, si vienen envueltos en un
    único par de comillas simples o dobles, de esas comillas.

    Seguridad: un 'tmp_root' que contenga '..' (path traversal -- apuntar
    fuera del árbol esperado con un '../../lo-que-sea') se RECHAZA -> cae al
    default (None, que ya significa "autodetectar", ver _bg_tmp_bases()).
    """
    defaults = {
        "port": DEFAULT_PORT,
        "active_window_sec": ACTIVE_WINDOW_SEC,
        "agent_silent_sec": AGENT_SILENT_SEC,
        "tmp_root": None,
        "history_limit": DEFAULT_HISTORY_LIMIT,
        "task_running_sec": TASK_RUNNING_SEC,
    }
    path = os.path.join(cwd or os.getcwd(), ".claude", "bg-monitor.local.md")
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            lines = fh.readlines()
    except (OSError, ValueError):
        return defaults

    raw = {}
    in_frontmatter = False
    closed = False
    for line in lines:
        stripped = line.rstrip("\r\n").strip()
        if stripped == "---":
            if not in_frontmatter:
                in_frontmatter = True
                continue
            closed = True
            break
        if not in_frontmatter or ":" not in stripped:
            continue
        key, _, value = stripped.partition(":")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        if key:
            raw[key] = value

    if not closed:
        return defaults  # frontmatter sin cerrar: no se puede confiar en él

    out = dict(defaults)
    for field in _SETTINGS_INT_FIELDS:
        if field not in raw:
            continue
        try:
            out[field] = int(raw[field])
        except (TypeError, ValueError):
            pass  # malformado -> se queda el default de ese campo
    if "tmp_root" in raw:
        v = raw["tmp_root"]
        if v and ".." not in v:
            out["tmp_root"] = v
        # vacío o con '..' -> se queda el default (None)
    return out


def _fs_activity(d, now=None):
    """Epoch de la última escritura observable en el dir de un run vivo.

    Es el max de los mtimes de journal.jsonl y de todos los agent-*.jsonl: un
    os.scandir + un os.stat por fichero, SIN abrir ni parsear nada, para poder
    usarse ANTES de decidir si el run entra siquiera en la lista.

    os.stat(e.path) a propósito, y NO e.stat(): en Windows el segundo devuelve
    los datos CACHEADOS en la entrada de directorio, justo en los ficheros que
    otro proceso tiene abiertos y está escribiendo — o sea, exactamente los que
    aquí importan.

    Los mtimes por delante de 'now' más de FUTURE_GRACE_SEC se descartan **aquí,
    fichero a fichero**, y no arriba en _live_activity: como esto devuelve un
    max, un solo fichero con la fecha adelantada (el reloj del sistema movido
    hacia atrás por NTP, un .jsonl copiado de otra máquina) TAPA a todos los
    demás, y al descartarse el agregado se perdía también el transcript que
    acababa de escribirse hace 2 s. O sea: el run vivo desaparecía de la lista
    — exactamente el fallo que _live_activity existe para eliminar, entrando
    por la otra puerta. Descartando el reloj roto de ESE fichero, los buenos
    siguen contando.

    Devuelve 0.0 cuando no hay nada legible, incluido el OSError de scandir
    (permisos, o el sharing violation transitorio de Windows sobre un dir que
    otro proceso está escribiendo). Ese 0.0 significa "no sé", NO "hace mucho":
    quien llama lo combina SIEMPRE con el mtime del journal en _live_activity,
    que es la señal vieja y siempre está disponible. Usado a solas, un scandir
    fallido borraría un run vivo de la lista sin dejar rastro — justo la clase
    de fallo que este código existe para eliminar.
    """
    limit = (time.time() if now is None else now) + FUTURE_GRACE_SEC
    best = 0.0
    try:
        with os.scandir(d) as it:
            for e in it:
                n = e.name
                if n != "journal.jsonl" and not (n.startswith("agent-")
                                                 and n.endswith(".jsonl")):
                    continue
                try:
                    m = os.stat(e.path).st_mtime
                except OSError:
                    continue
                if m > limit:
                    continue      # reloj roto de ESTE fichero: no tapa a los otros
                if m > best:
                    best = m
    except OSError:
        return 0.0
    return best


def _live_activity(journal_mtime, fs_activity, details, now=None):
    """Epoch de la última actividad REAL de un run vivo: el max de tres relojes.

    1. journal_mtime: el ÚNICO que se mueve entre fases, cuando ningún
       transcript crece (el hand-off de un agente al siguiente).
    2. fs_activity: la última escritura de cualquier fichero del run.
    3. det['end_ts']: el último timestamp que _live_agent_detail YA parseó de
       cada transcript (cuesta 0 syscalls extra y salva el caso de un mtime
       que no se corresponde con el contenido).

    Los candidatos por delante de 'now' se tratan según FUTURE_GRACE_SEC.
    Devuelve 0.0 si no hay ninguno legible. Nunca revienta: 'details' puede
    traer valores que no son dicts y relojes que no son números.
    """
    now = time.time() if now is None else now
    cands = [journal_mtime, fs_activity]
    if isinstance(details, dict):
        for det in details.values():
            if isinstance(det, dict):
                cands.append(det.get("end_ts"))
    best = 0.0
    for c in cands:
        try:
            c = float(c)
        except (TypeError, ValueError):
            continue
        if not c > 0:                      # 0, negativo o NaN: no es un reloj
            continue
        if c > now:
            if c > now + FUTURE_GRACE_SEC:
                continue                   # reloj roto: descartar
            c = now                        # desajuste normal: es "ahora"
        if c > best:
            best = c
    return best


def live_activity_of(m):
    """Epoch de la última actividad real de un run vivo (0.0 si no hay reloj).

    PUNTO ÚNICO DE ACCESO: las tres salidas del CLI y la web leen la actividad
    por aquí y NUNCA por m['mtime'] — eso es el último hand-off entre agentes,
    no actividad, y publicarlo como tal fue el bug que este accesor cierra.

    Y por eso AQUÍ TAMPOCO se cae al mtime. El fallback `or m['mtime']` que
    vivía en esta línea contradecía la propia convención que el accesor
    impone: bastaba un modelo con activity=0 —o sea, "ningún reloj legible"—
    para que la edad volviera a medirse contra el hand-off, exactamente el
    número que este código existe para no pintar. Con un mtime en el futuro el
    resultado era todavía peor: live_activity_age_s hace max(0, …) y salía
    «hace 0s», o sea "acaba de escribir" sobre un run del que no sabemos nada.
    Sin 'activity' la respuesta honesta es "no sé" (0.0 -> el accesor de edad
    devuelve None -> las vistas pintan un guion). m['mtime'] sigue en el modelo
    como el último hand-off, sólo que ya no hay ningún camino que lo pinte.
    """
    if not isinstance(m, dict):
        return 0.0
    v = m.get("activity")
    try:
        v = float(v)
    except (TypeError, ValueError):
        return 0.0
    if not v > 0 or not math.isfinite(v):
        return 0.0
    return v


def live_activity_age_s(m, now=None):
    """Segundos desde la última actividad real de un run vivo, o **None** si no
    hay ningún reloj legible — el consumidor pinta un guion; no se inventa un
    0, que se leería como "acaba de escribir"."""
    act = live_activity_of(m)
    if not act:
        return None
    return max(0, int((time.time() if now is None else now) - act))


def discover_active(root, window_sec=ACTIVE_WINDOW_SEC,
                    silent_sec=AGENT_SILENT_SEC):
    """Runs en marcha: cada dir subagents/workflows/<runId> cuya sesión aún NO
    ha escrito el journal final workflows/<runId>.json y que haya ESCRITO algo
    (journal o transcript) hace < window_sec. Más activo 1º.

    El orden de los filtros es deliberado: primero los dos isfile() —un stat
    cada uno, y el del journal final descarta 20 de los 23 dirs del árbol
    real—, y sólo los supervivientes pagan el scandir de _fs_activity.

    'silent_sec' (tarea 16) es el umbral que decide cuándo un agente sin
    'result' pasa de 'running' a 'silent' -- se limita a viajar hasta
    _live_model()/live_agent_state(), nunca se usa aquí. Configurable vía
    .claude/bg-monitor.local.md (load_settings()['agent_silent_sec']); sin
    settings file se queda en AGENT_SILENT_SEC, exactamente el comportamiento
    de antes de esta tarea.
    """
    out = []
    now = time.time()
    pattern = os.path.join(root, "*", "*", "subagents", "workflows", "wf_*")
    for d in glob.glob(pattern):
        jpath = os.path.join(d, "journal.jsonl")
        if not os.path.isfile(jpath):
            continue
        run_id = os.path.basename(d)
        session = os.path.dirname(os.path.dirname(os.path.dirname(d)))
        if os.path.isfile(os.path.join(session, "workflows", run_id + ".json")):
            continue  # ya finalizó (existe journal final en su sesión)
        try:
            jmtime = os.path.getmtime(jpath)
        except OSError:
            jmtime = 0.0
        fs = _fs_activity(d, now)
        act = _live_activity(jmtime, fs, None, now)
        if not act or now - act > window_sec:
            continue  # no ha escrito nada en la ventana: no está corriendo
        # el mismo 'now' que ha decidido si el run entra: así el silencio de
        # sus agentes se mide contra el mismo instante que su actividad, y la
        # foto que sale es coherente entre todos los runs de una llamada
        model = _live_model(d, jpath, run_id, session, fs, now,
                           silent_sec=silent_sec)
        if model:
            out.append(model)
    out.sort(key=live_activity_of, reverse=True)
    return out


def discover_subagent_sessions(root, window_sec=ACTIVE_WINDOW_SEC,
                               silent_sec=AGENT_SILENT_SEC):
    """Censo de sesiones con subagentes PUROS en marcha — el análogo de
    discover_active()/_live_model() para agentes lanzados con la tool
    Agent/Task (sin Workflow), agrupados por sesión.

    Mismo criterio que discover_active(): el censo son los transcripts en
    disco (subagent_agent_files), nunca un journal — un subagente puro no
    tiene ninguno. 'done' sale de session_tool_results() (¿su toolUseId tiene
    tool_result en el jsonl de la sesión padre?); 'silent'/'running' salen
    del mismo reloj de silencio que un agente de workflow
    (agent_silence_s/live_agent_state, umbral 'silent_sec' -- tarea 16,
    configurable vía .claude/bg-monitor.local.md, default AGENT_SILENT_SEC).
    Una sesión sin escritura observable en los últimos window_sec queda
    fuera, igual que un run de workflow inactivo cae de discover_active().

    Orden de sesiones: más actividad primero, empate por (cwd, session) para
    que sea estable. Orden de agentes DENTRO de una sesión: por el primer
    timestamp de su transcript, empate por agentId — mismo criterio que
    _live_model(), estable entre llamadas consecutivas.
    """
    now = time.time()
    by_session = {}
    # No recursivo: no puede matchear subagents/workflows/<runId>/agent-*.jsonl
    # (un nivel de más) — ver subagent_agent_files().
    pattern = os.path.join(root, "*", "*", "subagents", "agent-*.jsonl")
    for p in glob.glob(pattern):
        sub_dir = os.path.dirname(p)
        session_dir = os.path.dirname(sub_dir)
        by_session.setdefault(session_dir, []).append(p)

    out = []
    for session_dir in sorted(by_session):
        files = by_session[session_dir]
        cwd = os.path.basename(os.path.dirname(session_dir))
        session_id = os.path.basename(session_dir)
        sub_dir = os.path.join(session_dir, "subagents")

        aids = []
        for p in files:
            base = os.path.basename(p)
            aid = base[len("agent-"):-len(".jsonl")]
            if aid:
                aids.append(aid)
        if not aids:
            continue

        # Pre-filtro BARATO ANTES de cualquier lectura cara de esta sesión
        # -- ni el summarize de transcripts, ni siquiera session_tool_results()
        # (que en el árbol real puede leer DECENAS de MB: es el .jsonl de la
        # SESIÓN PADRE entera, no de los subagentes). El mismo scandir+stat
        # que más abajo alimenta 'activity' (_fs_activity, sólo os.stat, sin
        # abrir ni parsear ningún transcript), calculado AQUÍ para poder
        # saltarse por completo esta sesión si ya se ve vieja.
        # No cambia el resultado: 'activity' (más abajo) es max(fs_activity,
        # det['end_ts'] de cada agente, ambos con el mismo tope de
        # reloj-futuro), y un registro dentro de un .jsonl no puede llevar
        # timestamp posterior a la última escritura del PROPIO fichero que lo
        # contiene -- por construcción, el proceso que lo escribe genera el
        # timestamp y acto seguido escribe el byte, nunca al revés. O sea
        # fs_activity ya acota por arriba a la 'activity' final:
        # 'now - fs_activity > window_sec' implica 'now - activity >
        # window_sec', que es EXACTAMENTE el gate de más abajo (siempre se
        # mantiene como autoridad, sin tocar). Sólo evita las lecturas caras
        # de sesiones que ese gate iba a descartar de todos modos -- el
        # done_map/metas/session_tool_results de una sesión descartada aquí
        # no le hacía falta a nadie: el modelo entero de esa sesión se tira.
        # 'not fs_activity' (0.0: nada legible, scandir falló o no hay
        # ficheros) NO se trata aquí como "vieja" -- eso sería inventar un
        # dato que no se tiene -- se deja pasar y que decida el gate de abajo
        # con la 'activity' completa (incluye det['end_ts'], que no depende
        # de este stat).
        #
        # Ojo -- el "por construcción" de arriba tiene un hueco patológico,
        # no restructurado a propósito (demasiado raro para pagar la
        # complejidad, ver review real): _fs_activity() DESCARTA un fichero
        # entero cuando su mtime va por delante de 'now' más de
        # FUTURE_GRACE_SEC (reloj futuro), mientras que la 'activity' final
        # (_live_activity, la autoridad) SIGUE contando el timestamp del
        # último RECORD de ese mismo fichero -- que puede ser perfectamente
        # actual. Un fichero con mtime en el futuro lejano (paso de NTP,
        # copia que preserva mtime) pero records con fecha de hoy pasaría
        # este pre-filtro (se descarta como si no aportase nada) aunque el
        # gate de abajo lo habría mantenido. Es un atajo barato con ese
        # límite conocido, no una garantía absoluta.
        fs_activity = _fs_activity(sub_dir, now)
        if fs_activity and now - fs_activity > window_sec:
            continue

        metas = {}
        for aid in aids:
            meta_path = os.path.join(sub_dir, "agent-%s.meta.json" % aid)
            m = read_json_retry(meta_path)
            metas[aid] = m if isinstance(m, dict) else {}

        parent_path = parent_session_path(root, cwd, session_id)
        result_times = session_tool_result_times(parent_path)

        # sin 'result' propio (no hay journal): _live_agent_detail sólo lo usa
        # para rellenar det['result'], que aquí no aplica.
        details = {aid: _live_agent_detail(sub_dir, aid, None) for aid in aids}

        # 'done' NO es "consta un tool_result", es "consta y SIGUE EN PIE".
        # Un agente retomado (SendMessage, una cola de mensajes) escribe
        # después de su result: medido en el árbol real, así se quedaban
        # 'done' para siempre agentes que estaban escribiendo hace 5 s — el
        # punto verde que nunca parpadeaba. Ver result_still_stands().
        done_map = {}
        for aid in aids:
            tuid = metas[aid].get("toolUseId")
            if not (isinstance(tuid, str) and tuid in result_times):
                continue
            if result_still_stands(details[aid], result_times[tuid], now,
                                   window=silent_sec):
                done_map[aid] = True

        order = sorted(aids, key=lambda a: _agent_recency_key(details.get(a),
                                                              a))

        # 'done_map' YA es el dict {agentId: marker} que decide el estado
        # (live_agent_state hace 'aid in (done or {})'), así que es también el
        # 'done' del modelo final — igual que _live_model, donde 'done' es un
        # dict consultado con .get(aid), nunca una lista. Aquí no hay un
        # 'result' de journal que guardar por agente (un subagente puro no
        # tiene journal), así que el marcador es el mismo True que ya se usa
        # para decidir el estado.
        running, silent = [], []
        for aid in order:
            det = details[aid]
            det["silence_s"] = agent_silence_s(det, now)
            state = live_agent_state(aid, done_map, det, now,
                                     silent_sec=silent_sec)
            if state == "silent":
                silent.append(aid)
            elif state == "running":
                running.append(aid)

        # 'fs_activity' ya se calculó arriba, para el pre-filtro -- este
        # gate sigue siendo la AUTORIDAD (nunca se retira): es el único que
        # ve 'activity' completa, con det['end_ts'] incluido.
        activity = _live_activity(0, fs_activity, details, now)
        if not activity or now - activity > window_sec:
            continue  # nada escrito en la ventana: la sesión no está "activa"

        starts = [details[a].get("start_ts") for a in aids
                  if isinstance(details[a].get("start_ts"), (int, float))]
        elapsed_s = int(now - min(starts)) if starts else None

        silent_set = set(silent)
        agents = []
        for i, aid in enumerate(order, 1):
            det = details[aid]
            meta = metas.get(aid) or {}
            lt = det.get("last_tool")
            state = ("done" if aid in done_map
                     else "silent" if aid in silent_set else "running")
            desc = meta.get("description")
            label = desc if isinstance(desc, str) and desc.strip() else None
            agents.append({
                "index": i, "agentId": aid, "state": state, "bucket": state,
                "label": label, "agentType": det.get("type"),
                "role": det.get("role"), "promptPreview": det.get("prompt"),
                "tokens": det.get("tokens") or 0,
                "toolCalls": det.get("calls") or 0,
                "lastToolName": lt[0] if lt else None,
                "lastToolSummary": lt[1] if lt else None,
                "toolUseId": meta.get("toolUseId"),
                "spawnDepth": meta.get("spawnDepth"),
                "activeForS": (int(now - det["start_ts"])
                               if state == "running" and det.get("start_ts")
                               else None),
                "silentForS": det.get("silence_s") if state == "silent"
                              else None,
            })

        out.append({
            "kind": "subagent-session",
            "cwd": cwd, "session": session_id, "path": sub_dir,
            "agents": agents,
            "running": running, "silent": silent, "done": done_map,
            "order": order, "details": details,
            "activity": activity, "elapsedS": elapsed_s,
        })

    out.sort(key=lambda s: (-s["activity"], s["cwd"], s["session"]))
    return out


def _flatten_unit(m, kind, unit_id, unit_kind):
    """Agentes de UNA unidad viva (un run de discover_active() o una sesión
    de discover_subagent_sessions()) como entradas planas.

    Ambas funciones exponen el mismo censo — 'order' (lista de agentId),
    'details' (dict agentId -> det ya calculado por _live_agent_detail, sin
    volver a tocar el transcript), 'done' (dict) y 'silent' (lista) — así que
    esto no reparsea nada: sólo copia lo que discover_active()/
    discover_subagent_sessions() ya calcularon y le añade las cuatro cosas
    que dan sentido a una lista PLANA cruzando fuentes: 'kind', el id de la
    unidad, el estado por agente y su actividad.

    'activity' es la del AGENTE (su última escritura), con la de la unidad
    —leída vía live_activity_of(), nunca m['mtime'] ni un os.stat propio—
    sólo como respaldo para quien no tiene reloj propio. Antes era siempre la
    de la unidad, y en una tabla con una fila por agente eso pinta la MISMA
    edad para todos: se veía «hace 8s» en ocho filas, seis de ellas de
    agentes que llevaban horas parados. Una lista plana existe justamente
    para comparar agentes entre sí; con el reloj de la unidad no se puede.
    """
    details = m.get("details") or {}
    done = m.get("done") or {}
    silent = set(m.get("silent") or [])
    act = live_activity_of(m)
    out = []
    for aid in (m.get("order") or []):
        det = details.get(aid) or {}
        if not isinstance(det, dict):
            det = {}
        state = ("done" if aid in done
                 else "silent" if aid in silent else "running")
        entry = dict(det)  # copia: nunca mutar el det compartido del modelo
        own = _newest_clock((det.get("last_write"), det.get("end_ts")))
        entry.update({
            "kind": kind, "unitKind": unit_kind, "unit": unit_id,
            "agentId": aid, "state": state,
            "activity": own if own is not None else act,
            "unitActivity": act,
        })
        out.append(entry)
    return out


def flat_agents_from(active_models, sessions, now=None):
    """Lista PLANA de agentes a partir de resultados YA DISCOVERED — el mismo
    transform que flat_agents() hace sobre discover_active()/
    discover_subagent_sessions(), pero tomando esas dos listas como
    argumento en vez de recalcularlas. Cero disco, cero re-discovery: existe
    para que un caller que YA llamó discover_active()/
    discover_subagent_sessions() (típicamente api_index(), que también los
    necesita para sus propias secciones 'active'/'subagentSessions') no
    pague esa lectura una segunda vez sólo para construir la vista plana.

    'now' no se usa para nada propio (la actividad sale de live_activity_of()
    sobre los modelos ya calculados, no de un reloj nuevo); se acepta por
    simetría con el resto de funciones *_to_dict/*_from de este módulo y por
    si un futuro campo lo necesitase — hoy es un no-op documentado, no
    dead code accidental.
    """
    out = []
    for m in active_models:
        out.extend(_flatten_unit(m, "workflow", m.get("runId"), "run"))
    for s in sessions:
        out.extend(_flatten_unit(s, "subagent", s.get("session"), "session"))
    # Orden: EL AGENTE MÁS NUEVO PRIMERO, por SU propio reloj y no por el de
    # su unidad. Antes ordenaba por la actividad de la unidad, así que los
    # agentes de un mismo run/sesión —que la comparten— caían en orden
    # alfabético de agentId: en una lista que se lee como un log, el que
    # acaba de escribir podía salir el último. La actividad de la unidad
    # queda de desempate para los agentes sin reloj propio.
    out.sort(key=lambda e: (_agent_recency_key(e, str(e.get("agentId"))),
                            -live_activity_of(e)))
    return out


def flat_agents(root, window_sec=ACTIVE_WINDOW_SEC,
                silent_sec=AGENT_SILENT_SEC):
    """Lista PLANA de agentes cruzando AMBAS fuentes vivas: los runs de
    discover_active() (Workflow tool) y las sesiones de
    discover_subagent_sessions() (Agent/Task tool sin Workflow), una entrada
    por agente, ordenada por actividad DESCENDENTE.

    Cada entrada lleva 'kind' ('workflow' | 'subagent'), 'unit' (el runId o
    el session al que pertenece — ver 'unitKind'), su 'state'
    ('running'/'silent'/'done') y su 'activity', además de los campos de
    detalle que ambos discovery ya calcularon (type, role, prompt, calls,
    tokens, last_tool, start_ts, end_ts, last_write, result). No se vuelve a
    leer ni un transcript aquí: todo sale de los 'details' que
    discover_active()/discover_subagent_sessions() ya construyeron.

    El orden es por el reloj DE CADA AGENTE (su última escritura), el más
    nuevo primero, con la actividad de la UNIDAD —leída siempre vía
    live_activity_of()— como desempate para los agentes sin reloj propio, y
    el agentId como último desempate para que dos llamadas seguidas den
    exactamente la misma lista.

    Punto de entrada del CLI: SIEMPRE re-descubre (discover_active() +
    discover_subagent_sessions()), a diferencia de flat_agents_from(), que
    toma esas dos listas ya calculadas. Es la ÚNICA implementación del
    transform -- este wrapper delega en flat_agents_from() en vez de
    duplicarlo.
    """
    active = discover_active(root, window_sec, silent_sec=silent_sec)
    sessions = discover_subagent_sessions(root, window_sec,
                                          silent_sec=silent_sec)
    return flat_agents_from(active, sessions)


def flat_items(root, tmp_root=None, projects_root=None,
               window_sec=ACTIVE_WINDOW_SEC, silent_sec=AGENT_SILENT_SEC):
    """flat_agents() + las tareas BACKGROUND de discover_bg_tasks(), una
    lista PLANA única ordenada por actividad DESCENDENTE.

    SIBLING de flat_agents(), no un reemplazo: flat_agents() sigue devolviendo
    SOLO agentes (workflow/subagent) sin cambiar de forma -- los tests y
    llamantes existentes (CLI --agents, /api/index) no se tocan en esta
    tarea. 'projects_root' por defecto es 'root' (el mismo árbol que ya se
    pasa a flat_agents): un caso de uso normal sólo tiene un projects_root, y
    exigir pasarlo dos veces sería ruido.

    Cablear esta lista en el dashboard/CLI (que exigiría decidir cómo viaja
    tmp_root hasta el servidor HTTP) queda para la tarea que exponga
    --tmp-root, tal y como pide el propio encargo de discover_bg_tasks(); esta
    función existe para que esa tarea tenga de dónde tirar sin reabrir el
    diseño del censo de tareas.

    Cada entrada de tarea ya trae 'kind':'task' (de discover_bg_tasks) y
    'activity' en la MISMA forma que las entradas de agente, así que
    live_activity_of()/live_activity_age_s() funcionan igual sobre las dos.
    Desempate determinista: agentId para agentes, taskid para tareas (ambos
    con el mismo prefijo de campo 'agentId' ausente en tareas, así que se usa
    'taskid' cuando 'agentId' no está presente).

    PRECEDENCIA (tarea 16): un 'tmp_root' explícito (el que pondrá --tmp-root
    cuando exista) SIEMPRE gana; si viene None se resuelve con
    load_settings()['tmp_root'], que a su vez es None si no hay settings file
    o no fija ese campo -- en ese caso discover_bg_tasks() sigue autodetectando
    exactamente como antes de esta tarea (ver _bg_tmp_bases()). Sólo se lee el
    settings file cuando hace falta (tmp_root explícito no lo toca).
    """
    proot = root if projects_root is None else projects_root
    resolved_tmp_root = tmp_root
    if resolved_tmp_root is None:
        resolved_tmp_root = load_settings()["tmp_root"]
    out = list(flat_agents(root, window_sec, silent_sec=silent_sec))
    out.extend(discover_bg_tasks(tmp_root=resolved_tmp_root, projects_root=proot,
                                 window_sec=window_sec))
    out.sort(key=lambda e: (-live_activity_of(e),
                            str(e.get("agentId") or e.get("taskid"))))
    return out


def _agent_ids_on_disk(d):
    """agentIds cuyo transcript existe en el dir de un run vivo.

    ESTE es el censo de agentes de un run en marcha, no el journal. Un
    scandir sin abrir ni parsear nada: el nombre del fichero ya lleva el id.

    Se filtra por sufijo '.jsonl', que deja fuera los sidecar
    'agent-<id>.meta.json' sin necesidad de una segunda regla. Un
    'agent-.jsonl' (id vacío) se descarta: no hay agente al que apuntar.

    Devuelve [] si el dir no se puede leer — mismo criterio que _fs_activity:
    un scandir fallido significa "no sé", y quien llama completa el censo con
    lo que sí sabe (los agentes del journal).
    """
    out = []
    try:
        with os.scandir(d) as it:
            for e in it:
                n = e.name
                if not (n.startswith("agent-") and n.endswith(".jsonl")):
                    continue
                aid = n[len("agent-"):-len(".jsonl")]
                if aid:
                    out.append(aid)
    except OSError:
        return []
    return out


def _newest_clock(cands, now=None):
    """El más reciente de varios epochs, descartando los del futuro.

    Mismo criterio que _fs_activity/_live_activity, aquí a escala de un
    fichero: un reloj más de FUTURE_GRACE_SEC por delante no es actividad
    reciente, es desajuste, y dejarlo pasar congelaría la edad en 0 para
    siempre. Devuelve None cuando no hay ningún candidato legible.
    """
    now = time.time() if now is None else now
    best = None
    for c in cands:
        try:
            c = float(c)
        except (TypeError, ValueError):
            continue
        if not c > 0:
            continue
        if c > now + FUTURE_GRACE_SEC:
            continue
        if c > now:
            c = now
        if best is None or c > best:
            best = c
    return best


def _bg_tmp_bases(tmp_root=None):
    """Directorios base bajo los que viven las tareas background en disco.

    CROSS-PLATFORM a propósito -- ver tests/data/README-task-format.md y el
    docstring de discover_bg_tasks(): en Linux la base real es
    '/tmp/claude-<uid>', pero construir ese nombre exigiría el uid del
    proceso (una llamada que NO EXISTE en Windows). En vez de eso,
    DESCUBRIMOS la base por glob de 'claude-*' bajo tempfile.gettempdir()
    (más '/tmp' como candidato extra en POSIX, por si gettempdir() no
    coincide) -- eso encuentra 'claude-1000' en Linux y 'claude-<lo-que-sea>'
    en Windows sin construir ningún nombre ni depender de esa llamada en
    NINGÚN punto de este módulo.

    Con tmp_root explícito (los tests, y más adelante --tmp-root) se usa
    EXACTAMENTE ese, sin autodescubrir nada.
    """
    if tmp_root is not None:
        return [tmp_root]
    roots = set()
    try:
        roots.add(tempfile.gettempdir())
    except OSError:
        pass
    if os.name == "posix":
        roots.add(os.sep + "tmp")
    bases = []
    seen = set()
    for r in roots:
        try:
            found = glob.glob(os.path.join(r, "claude-*"))
        except OSError:
            continue
        for b in found:
            key = os.path.normcase(os.path.normpath(b))
            if key not in seen:
                seen.add(key)
                bases.append(b)
    return bases


# Tarea 17/v0.4.0 (feedback de usuario, medido en el árbol real: ~1054
# .output bajo /tmp/claude-*, de los que 174 NO son tareas Bash). Un
# subagente puro (Agent/Task tool) también escribe su .output bajo
# .../tasks/<id>.output -- MISMO directorio que una tarea Bash -- pero su id
# es el agentId completo: 'a' + 16 hex (17 caracteres), frente a los 9
# caracteres cortos de un taskid de tarea Bash real (p.ej. 'bfksrcaru').
# Sin excluirlos, discover_bg_tasks()/find_bg_tasks() los listaban con
# command/exit en blanco, duplicando lo que --subagents/--agents ya enseñan.
_BG_AGENT_OUTPUT_RE = re.compile(r"a[0-9a-f]{16}\Z")


def _midnight_today(now=None):
    """Epoch de la medianoche LOCAL correspondiente a 'now' (o a ahora si
    None) -- time.localtime()/time.mktime() son la pareja estándar de la
    stdlib para ir de 'ahora' a 'medianoche de este mismo día EN LA ZONA DEL
    USUARIO' sin reimplementar el cálculo de offset/DST a mano (tm_isdst ya
    sale resuelto de localtime()).

    Motivación (tarea 17/v0.4.0, feedback de usuario): "nada corriendo más
    allá de hoy; lo que aparente correr debe estar próximo a now" -- una
    tarea BACKGROUND 'running' de ayer (huérfana: el proceso que la lanzó
    murió sin que llegara nunca su <task-notification>) no debe seguir
    apareciendo en la vista viva como si estuviera en marcha.
    """
    now = time.time() if now is None else now
    lt = time.localtime(now)
    return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday,
                        0, 0, 0, 0, 0, lt.tm_isdst))


def _task_id_from_output_path(path):
    """basename de un `.output` sin la extensión, o None si no es un
    `.output` de verdad o es el transcript de un subagente puro (ver
    _BG_AGENT_OUTPUT_RE) -- nunca una tarea Bash."""
    base_name = os.path.basename(path)
    if not base_name.endswith(".output"):
        return None
    task_id = base_name[:-len(".output")]
    if not task_id or _BG_AGENT_OUTPUT_RE.match(task_id):
        return None
    return task_id


def _stat_bg_task_candidate(path, now):
    """`.output` -> dict LIVIANO (taskid/cwd/session/path/sizeBytes/activity)
    SIN enriquecer -- la fase BARATA (glob + os.stat, sin abrir la sesión
    padre) compartida por discover_bg_tasks()/find_bg_tasks(). None si el
    fichero no es una tarea Bash (_task_id_from_output_path) o desapareció
    entre el glob y el stat (carrera)."""
    task_id = _task_id_from_output_path(path)
    if task_id is None:
        return None
    tasks_dir = os.path.dirname(path)
    session_dir = os.path.dirname(tasks_dir)
    cwd_dir = os.path.dirname(session_dir)
    session = os.path.basename(session_dir)
    cwd = os.path.basename(cwd_dir)
    try:
        st = os.stat(path)
    except OSError:
        return None
    act = _newest_clock((st.st_mtime,), now)
    return {"taskid": task_id, "cwd": cwd, "session": session, "path": path,
            "sizeBytes": st.st_size,
            "activity": act if act is not None else 0.0}


def _enrich_bg_task(cand, proot, now=None, running_sec=TASK_RUNNING_SEC):
    """Candidato de _stat_bg_task_candidate() -> dict COMPLETO (fase CARA:
    session_task_info() sobre la sesión padre -- el coste que discover_bg_
    tasks()/find_bg_tasks() pagan SOLO sobre los supervivientes de since/
    limit o los pocos matches de un prefijo, nunca sobre el censo entero).

    'age' para _bg_task_state() sale del MISMO accesor que el resto del
    inspector (live_activity_age_s(), nunca cand['activity'] a pelo) --
    None si el candidato no trae ningún reloj legible, que _bg_task_state()
    trata como "muy vieja" (nunca 'running' sin evidencia)."""
    parent_path = parent_session_path(proot, cand["cwd"], cand["session"])
    info = session_task_info(parent_path).get(cand["taskid"])
    age = live_activity_age_s(cand, now)
    return {
        "kind": "task",
        "taskid": cand["taskid"],
        "cwd": cand["cwd"],
        "session": cand["session"],
        "path": cand["path"],
        "sizeBytes": cand["sizeBytes"],
        "activity": cand["activity"],
        "command": info.get("command") if info else None,
        "status": info.get("status") if info else None,
        "exit": info.get("exit") if info else None,
        "state": _bg_task_state(info, age=age, running_sec=running_sec),
    }


def _bg_task_state(info, age=None, running_sec=TASK_RUNNING_SEC):
    """{command,status,exit} de session_task_info() (o None si la tarea no
    tiene notificación) -> 'running'/'done'/'failed'/'ended'.

    REGLA ABSOLUTA (F1 de la review real, #bzc2a1f1a -- 2h de edad seguía
    saliendo 'running'): 'running' SIEMPRE exige actividad RECIENTE; sólo una
    señal terminal DEFINITIVA la salta. Dos pasos, en este orden:

    1. Un desenlace terminal sólo cuenta si 'info' trae ALGO reconocible: un
       status ya mapeado a 'completed'/'failed'/'killed'/'stopped' (ver
       _TASK_STATUS_MAP -- 'completed' es éxito, los otros tres fallo) O un
       'exit' NUMÉRICO (int, incluido 0 -- 0 es tan definitivo como
       cualquier otro código). 'completed'/exit==0 -> 'done';
       'failed'/'killed'/'stopped'/exit!=0 -> 'failed'. Guardas de TIPO: un
       'exit' no-int (una cadena, un float) o un 'status' no-str NUNCA
       cuentan como definitivos -- se tratan como si no estuvieran.
    2. CUALQUIER otro caso -- 'info' es None, o 'info' existe pero no trae
       ninguna de las dos señales de arriba (una notificación MALFORMADA o
       PARCIAL: sin <status> reconocido y sin exit code, p.ej. sin
       <tool-use-id> o con un status nuevo que el CLI aún no mapea) -- cae al
       MISMO gate de recencia: 'age <= running_sec' -> 'running', si no
       'ended'. Antes de este fix una notificación presente pero SIN
       desenlace reconocible se colaba en 'running' incondicional (el mismo
       bug de fondo, sólo que con 'info' no-None en vez de None) -- una tarea
       de horas de edad con una notificación basura seguía "en curso" para
       siempre. Ahora "sin notificación" y "notificación sin desenlace" son
       la MISMA rama: ninguna de las dos es, por sí sola, evidencia de que la
       tarea siga viva.

    'age' es la misma edad que ya calculan live_activity_of()/
    live_activity_age_s() sobre el .output (nunca se lee su CONTENIDO, ver
    discover_bg_tasks()) -- una tarea viva de verdad sigue escribiéndolo.
    'ended' es un estado neutro: terminó o se abandonó, no sabemos cómo,
    porque no hay 'done'/'failed' honesto que dar sin un desenlace
    definitivo.
    """
    if info is not None:
        status = info.get("status")
        exit_code = info.get("exit")
        status_ok = isinstance(status, str)
        exit_ok = isinstance(exit_code, int) and not isinstance(exit_code, bool)
        if (status_ok and status == "failed") or (exit_ok and exit_code != 0):
            return "failed"
        if (status_ok and status == "done") or (exit_ok and exit_code == 0):
            return "done"
    if age is not None and age <= running_sec:
        return "running"
    return "ended"


def discover_bg_tasks(tmp_root=None, projects_root=None,
                      window_sec=ACTIVE_WINDOW_SEC, now=None,
                      since=None, limit=None, running_sec=TASK_RUNNING_SEC):
    """Censo de tareas BACKGROUND (Bash run_in_background=true) EN DISCO.

    Una tarea es un fichero <base>/<cwd-encoded>/<session-id>/tasks/<taskid>.output
    (ver tests/data/README-task-format.md). El censo son los .output que
    EXISTEN -- igual que _agent_ids_on_disk()/subagent_agent_files() son el
    censo de agentes vivos, nunca un journal -- así que una tarea corriendo
    (sin notificación todavía) aparece igual que una terminada. Los .output de
    un SUBAGENTE puro (agentId de 17 caracteres, ver _BG_AGENT_OUTPUT_RE)
    quedan FUERA del censo: no son tareas Bash, son transcripts que
    --subagents/--agents ya enseñan.

    `window_sec` se acepta por SIMETRÍA con discover_active()/
    discover_subagent_sessions() (paridad de firma para quien orqueste las
    tres fuentes) pero no es lo que acota esta función -- ver since/limit.

    ENRIQUECIDO ACOTADO (tarea 17/v0.4.0). Antes, cada .output pagaba
    session_task_info() -- parsear la sesión padre entera, potencialmente
    varios MB -- sin excepción: medido en el árbol real, ~1054 .output bajo
    /tmp/claude-*, reparseados en CADA llamada (y /api/index se sondea cada
    2 s). Ahora el enriquecido es O(supervivientes), no O(censo):

      Fase 1 (BARATA): glob + exclusión de agent-ids + os.stat (mtime +
        tamaño) de TODOS los .output -- sin session_task_info todavía
        (_stat_bg_task_candidate).
      since (si no es None): descarta los candidatos cuya actividad
        (live_activity_of, mismo accesor que el resto del inspector) quede
        por debajo del corte -- p.ej. _midnight_today() para "sólo hoy".
      Los supervivientes se ordenan por actividad DESCENDENTE (empate por
        taskid, mismo criterio que el orden final).
      limit (si no es None): se queda con los primeros 'limit' tras
        ordenar. Una tarea 'running' de verdad SIEMPRE tiene mtime
        reciente, así que un limit razonable nunca la descarta -- lo que
        cae son tareas done/failed antiguas.
      Fase 2 (CARA): session_task_info() SOLO sobre esos supervivientes
        (_enrich_bg_task).

    since=None Y limit=None (el default) -> comportamiento IDÉNTICO al de
    antes de esta tarea: todo enriquecido, nada descartado -- los llamantes
    existentes que no pasan ninguno de los dos siguen viendo el censo entero.

    Cada dict lleva 'activity': el mtime del .output pasado por la MISMA
    guardia de reloj futuro que el resto del inspector (_newest_clock,
    FUTURE_GRACE_SEC) -- en la MISMA forma que un modelo de run/sesión, así
    que se lee con los mismos accesores (live_activity_of()/
    live_activity_age_s()), nunca un mtime pintado a pelo.

    'running_sec' (tarea 18/v0.4.x): umbral running/ended para una tarea SIN
    notificación -- ver _bg_task_state(). Resuelto en main() desde
    .claude/bg-monitor.local.md ('task_running_sec') y pasado explícito,
    mismo patrón que silent_sec/history_limit.

    Nunca lanza: base inexistente o sin permiso -> []; un .output que
    desaparece entre el glob y el stat (carrera) se salta, no aborta el resto.
    """
    now = time.time() if now is None else now
    proot = DEFAULT_ROOT if projects_root is None else projects_root
    candidates = []
    seen_paths = set()
    for base in _bg_tmp_bases(tmp_root):
        pattern = os.path.join(base, "*", "*", "tasks", "*.output")
        try:
            paths = glob.glob(pattern)
        except OSError:
            continue
        for path in paths:
            key = os.path.normcase(os.path.normpath(path))
            if key in seen_paths:
                continue
            seen_paths.add(key)
            cand = _stat_bg_task_candidate(path, now)
            if cand is not None:
                candidates.append(cand)
    if since is not None:
        candidates = [c for c in candidates if live_activity_of(c) >= since]
    candidates.sort(key=lambda c: (-live_activity_of(c), str(c["taskid"])))
    if limit is not None:
        candidates = candidates[:limit]
    out = [_enrich_bg_task(c, proot, now=now, running_sec=running_sec)
           for c in candidates]
    out.sort(key=lambda t: (-live_activity_of(t), str(t.get("taskid"))))
    return out


def find_bg_tasks(prefix, tmp_root=None, projects_root=None, now=None,
                  running_sec=TASK_RUNNING_SEC):
    """Tareas BACKGROUND cuyo taskid empieza por `prefix`, buscadas por glob
    DIRECTO -- <base>/*/*/tasks/<prefix>*.output -- en vez de censar y
    enriquecer las ~1000+ tareas del árbol real para encontrar una.

    Usado por `--task <prefijo>`/`/api/task/<id>` (tarea 17/v0.4.0): una
    tarea más allá del tope del dashboard (history_limit) o de la ventana de
    'hoy' sigue siendo alcanzable por id sin pagar el escaneo completo.
    Misma exclusión de agent-ids y mismo enriquecimiento que
    discover_bg_tasks() (comparten _stat_bg_task_candidate/_enrich_bg_task),
    pero SOLO sobre los pocos ficheros que matchean el patrón -- nunca sobre
    el resto del árbol. Devuelve la MISMA forma de dict; pick_bg_task() sigue
    siendo quien decide qué hacer con varios matches (prefijo case-
    insensitive, ambigüedad).

    `prefix` se valida contra separadores de ruta y NUL -- construir un
    patrón de glob con eso sería, como mínimo, buscar en el sitio
    equivocado, y como máximo escapar del árbol de tareas esperado. []
    (nunca una excepción) si `prefix` está vacío o no pasa la validación.
    glob.escape() sobre el resto: un prefijo con '*'/'?'/'[' no debe
    interpretarse como patrón, sólo como texto literal + el '*' final que
    esta función añade a propósito.
    """
    if not prefix:
        return []
    if os.sep in prefix or (os.altsep and os.altsep in prefix) \
            or "\x00" in prefix:
        return []
    now = time.time() if now is None else now
    proot = DEFAULT_ROOT if projects_root is None else projects_root
    out = []
    seen_paths = set()
    for base in _bg_tmp_bases(tmp_root):
        pattern = os.path.join(base, "*", "*", "tasks",
                               glob.escape(prefix) + "*.output")
        try:
            paths = glob.glob(pattern)
        except OSError:
            continue
        for path in paths:
            key = os.path.normcase(os.path.normpath(path))
            if key in seen_paths:
                continue
            seen_paths.add(key)
            cand = _stat_bg_task_candidate(path, now)
            if cand is None:
                continue
            out.append(_enrich_bg_task(cand, proot, now=now,
                                       running_sec=running_sec))
    out.sort(key=lambda t: (-live_activity_of(t), str(t.get("taskid"))))
    return out


def live_bg_tasks(tasks, window_sec=ACTIVE_WINDOW_SEC, now=None, since=None):
    """Tareas 'running' de discover_bg_tasks() que además pasan un gate de
    actividad -- el filtro que discover_bg_tasks() deliberadamente NO aplica
    por sí sola (su contrato es censar lo que hay en disco, acotado por su
    propio since/limit si se le pasan). Esto es lo que la vista viva
    (`--active`/default) añade encima: 'done'/'failed' quedan fuera aquí a
    propósito -- esas viven bajo --tasks (el histórico), no en la foto de
    "qué corre ahora mismo" -- igual que un run terminado no aparece en
    discover_active().

    Dos modos de gate, léelos siempre vía los accesores del inspector, nunca
    t['activity'] a pelo:

    - `since` (tarea 17/v0.4.0, gate de "HOY"): si no es None, sustituye la
      ventana por un corte ABSOLUTO -- se queda con las tareas cuya
      live_activity_of() sea >= since (p.ej. _midnight_today()). Motivación
      del usuario: "nada corriendo más allá de hoy".
    - `window_sec` (comportamiento previo, RETROCOMPATIBLE): si `since` es
      None, cae al criterio de ventana relativa de antes -- live_activity_
      age_s() <= window_sec segundos desde 'now'.
    """
    now = time.time() if now is None else now
    out = []
    for t in tasks:
        if t.get("state") != "running":
            continue
        if since is not None:
            act = live_activity_of(t)
            if not act or act < since:
                continue
        else:
            age = live_activity_age_s(t, now)
            if age is None or age > window_sec:
                continue
        out.append(t)
    return out


def running_bg_tasks(tmp_root=None, projects_root=None, now=None,
                     running_sec=TASK_RUNNING_SEC,
                     window_sec=ACTIVE_WINDOW_SEC):
    """Censo COMPLETO de tareas 'running' AHORA MISMO, inmune al tope de
    history_limit -- el fix de la review real (F1, rama v0.4): las vistas
    vivas (CLI por defecto/--active, y /api/index) llamaban a
    discover_bg_tasks(since=_midnight_today(now), limit=history_limit) y
    LUEGO filtraban a state=='running' con live_bg_tasks(). Ese orden es el
    bug: el tope se aplica sobre TODAS las tareas de hoy (running + done +
    failed) ordenadas por actividad, así que en una sesión con >= history_
    limit tareas TERMINADAS más recientes que una que sigue corriendo, la
    tarea viva queda fuera del top-N recortado y desaparece de "en curso" --
    no porque no exista, sino porque perdió el sitio en la cola contra
    tareas que ya no importan para esa vista.

    La salida es barata sin pagar ese precio porque _bg_task_state() (ver su
    docstring) es una regla ABSOLUTA, no una heurística: 'running' EXIGE
    age <= running_sec salvo que una notificación terminal diga 'done'/
    'failed' (y en ese caso nunca es 'running', sin importar age). Así que
    NINGUNA tarea con actividad más vieja que running_sec (300s de fábrica --
    unos minutos, no un día) puede estar 'running' -- basta con acotar
    discover_bg_tasks(since=now-running_sec, limit=None) para censar TODAS
    las candidatas posibles sin límite de cuenta (la ventana ya es minúscula
    frente al árbol completo) y filtrar el puñado de supervivientes a
    state=='running'. Esto es la fuente AUTORITATIVA de "qué corre ahora":
    la vista viva del CLI y api_index() la usan en vez de la porción
    'running' del histórico acotado por history_limit. `live_bg_tasks()`
    sigue existiendo (y probada) para quien ya tenga una lista descubierta y
    sólo quiera filtrarla -- esta función hace su propio discover_bg_tasks()
    con la ventana correcta para el caso "quiero TODAS las que corren".

    'window_sec' se acepta por paridad de firma con discover_bg_tasks()/
    live_bg_tasks() pero no acota nada aquí -- since=now-running_sec ya es
    un corte más estrecho que cualquier ventana relativa razonable."""
    now = time.time() if now is None else now
    since = now - running_sec
    tasks = discover_bg_tasks(tmp_root=tmp_root, projects_root=projects_root,
                              window_sec=window_sec, now=now, since=since,
                              limit=None, running_sec=running_sec)
    return [t for t in tasks if t.get("state") == "running"]


_BG_TASK_STATE_LABEL = {
    "running": "▶ en curso",
    "done": "✅ terminada",
    "failed": "✖ fallida",
    # sin notificación Y sin escritura reciente: terminó o se abandonó, no
    # sabemos cómo (discover_bg_tasks() no lee el contenido del .output) --
    # ni éxito ni fallo, un tercer estado neutro. Ver _bg_task_state().
    "ended": "◌ finalizada",
}


def _bg_task_state_label(state):
    return _BG_TASK_STATE_LABEL.get(state, state or "—")


# Topes de la cola del .output que lee --task (tarea 13). Es la PRIMERA vez
# que este módulo lee el CONTENIDO de un .output -- discover_bg_tasks() sólo
# lo statea (tamaño + mtime), a propósito, para que listar tareas (--tasks)
# nunca pague el coste de leer ficheros potencialmente grandes. La lectura de
# contenido es LAZY: sólo ocurre aquí, sólo cuando --task pide detalle de UNA
# tarea concreta.
TASK_TAIL_MAX_LINES = 200
TASK_TAIL_MAX_CHARS = 8000


def read_task_output_tail(path, max_lines=TASK_TAIL_MAX_LINES,
                          max_chars=TASK_TAIL_MAX_CHARS):
    """Cola clipeada del `.output` de una tarea -> (texto, truncated).

    (None, False) cuando el fichero no se puede leer (ausente, permisos, una
    ruta con NUL) -- 'no sé' nunca es una excepción que tumbe --task, ver la
    convención del repo (errors='replace' + except (OSError, ValueError)).

    Recorta por LÍNEAS primero (últimas `max_lines`) y por CARACTERES después
    (últimos `max_chars`) -- nunca con un seek negativo desde el final del
    fichero en bytes: ese approach corta a mitad de un carácter multibyte al
    borde exacto del corte y es idéntico en Windows/Linux sólo si se hace
    sobre texto ya decodificado, no sobre bytes crudos. Para los .output de
    este repo (comandos de shell, no vídeos) leer entero y recortar en
    memoria es barato y portable.
    """
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            data = fh.read()
    except (OSError, ValueError):
        return None, False
    truncated = False
    lines = data.splitlines()
    if len(lines) > max_lines:
        lines = lines[-max_lines:]
        truncated = True
    text = "\n".join(lines)
    if len(text) > max_chars:
        text = text[-max_chars:]
        truncated = True
    return text, truncated


def print_bg_tasks_md(tasks, title="🗒️ Tareas background", show_count=True):
    """Listado plano de tareas -- PARIDAD con print_subagent_sessions_md en
    estructura (tabla + estado), pero sin agrupar: una tarea no pertenece a
    ninguna jerarquía, así que una sola tabla basta. Usado por `--tasks`
    (todas, cualquier estado) y por la vista viva (sólo las 'running', via
    live_bg_tasks()) con un título distinto.

    `show_count` (tarea 17/v0.4.0): si False, NO se añade '(N)' tras el
    título -- para cuando el propio `title` ya lleva el recuento incrustado
    en su texto (p.ej. "mostrando N recientes" de --tasks, acotado por
    history_limit) y un '(N)' repetido detrás sería ruido, no información."""
    if not tasks:
        print("_No hay ninguna tarea background en disco ahora mismo._  \n"
              "(lanzadas con `Bash(run_in_background=true)`)")
        return
    now = time.time()
    count_suffix = f" ({len(tasks)})" if show_count else ""
    print(f"## {title}{count_suffix}\n")
    print("| taskid | estado | comando | exit | actividad | tamaño |")
    print("|---|---|---|--:|---|--:|")
    for t in tasks:
        exit_code = t.get("exit")
        print(f"| `{t.get('taskid')}` | {_bg_task_state_label(t.get('state'))} | "
              f"{_td_clean(t.get('command') or '—', 60)} | "
              f"{exit_code if exit_code is not None else '—'} | "
              f"{_fmt_ago(live_activity_age_s(t, now))} | "
              f"{fmt_size(t.get('sizeBytes'))} |")
    print()


def print_bg_tasks_text(tasks, title="TAREAS BACKGROUND", show_count=True):
    """Ver print_bg_tasks_md() -- mismo `show_count` (tarea 17/v0.4.0)."""
    if not tasks:
        print("No hay ninguna tarea background en disco ahora mismo. "
              "(lanzadas con Bash(run_in_background=true))")
        return
    now = time.time()
    count_suffix = f" ({len(tasks)})" if show_count else ""
    print(f"🗒️ {title}{count_suffix}")
    for t in tasks:
        exit_code = t.get("exit")
        print(f"    {_bg_task_state_label(t.get('state'))}  "
              f"{t.get('taskid')}  "
              f"exit={exit_code if exit_code is not None else '—'}  ·  "
              f"act. {_fmt_ago(live_activity_age_s(t, now))}  ·  "
              f"{fmt_size(t.get('sizeBytes'))}  ·  "
              f"{trunc(t.get('command') or '—', 60)}")
    print()


def print_bg_task_md(t, tail, truncated):
    print(f"## 📄 Tarea `{t.get('taskid')}` — "
          f"{_bg_task_state_label(t.get('state'))}\n")
    print(f"- **cwd**: `{t.get('cwd')}`")
    print(f"- **sesión**: `{t.get('session')}`")
    print(f"- **comando**: `{t.get('command') or '—'}`")
    exit_code = t.get("exit")
    print(f"- **exit**: {exit_code if exit_code is not None else '—'}")
    print(f"- **actividad**: {_fmt_ago(live_activity_age_s(t))}")
    print(f"- **tamaño**: {fmt_size(t.get('sizeBytes'))}")
    print(f"- **output**: `{t.get('path')}`")
    print()
    if tail is None:
        print("_No se pudo leer el `.output` de esta tarea._")
        return
    if not tail:
        print("_El `.output` está vacío por ahora._")
        return
    print("**Cola del output" + (" (recortada)" if truncated else "") + ":**\n")
    print("```")
    print(tail)
    print("```")


def print_bg_task_text(t, tail, truncated):
    print(f"📄 TAREA  {t.get('taskid')}  "
          f"[{_bg_task_state_label(t.get('state'))}]")
    print(f"  cwd          {t.get('cwd')}")
    print(f"  sesión       {t.get('session')}")
    print(f"  comando      {t.get('command') or '—'}")
    exit_code = t.get("exit")
    print(f"  exit         {exit_code if exit_code is not None else '—'}")
    print(f"  actividad    {_fmt_ago(live_activity_age_s(t))}")
    print(f"  tamaño       {fmt_size(t.get('sizeBytes'))}")
    print(f"  output       {t.get('path')}")
    print()
    if tail is None:
        print("  (no se pudo leer el .output de esta tarea)")
        return
    if not tail:
        print("  (el .output está vacío por ahora)")
        return
    print("  cola del output" + (" (recortada):" if truncated else ":"))
    for ln in tail.split("\n"):
        print(f"    {ln}")


def bg_task_to_dict(t, now=None):
    """Una tarea de discover_bg_tasks() en JSON: PARIDAD con
    subagent_session_to_dict/live_model_to_dict -- actividad SIEMPRE vía
    live_activity_age_s() (nunca t['activity'] crudo), el resto de campos ya
    salen explícitos de discover_bg_tasks() así que se copian tal cual."""
    return {
        "kind": "task",
        "taskid": t.get("taskid"),
        "cwd": t.get("cwd"),
        "session": t.get("session"),
        "path": t.get("path"),
        "sizeBytes": t.get("sizeBytes"),
        "command": t.get("command"),
        "status": t.get("status"),
        "exit": t.get("exit"),
        "state": t.get("state"),
        "lastActivityS": live_activity_age_s(t, now),
    }


def pick_bg_task(tasks, query):
    """Tareas de discover_bg_tasks()/find_bg_tasks() cuyo taskid empieza por
    `query` (case-insensitive) -- mismo criterio de PREFIJO que
    --agent/--session: lo que se ve en pantalla puede ir truncado, así que
    basta el principio. Tarea 17/v0.4.0: el llamante típico ya no es
    discover_bg_tasks() (censo completo) sino find_bg_tasks() (glob acotado
    por el propio prefijo) -- esta función se limita a elegir/desambiguar
    entre los pocos resultados que le lleguen, sea cual sea su origen.
    Lista vacía si `query` es None/vacío o no casa nada; nunca lanza."""
    if not query:
        return []
    q = query.strip().lower()
    if not q:
        return []
    return [t for t in tasks if (t.get("taskid") or "").lower().startswith(q)]


def agent_silence_s(det, now=None):
    """Segundos desde la última escritura del transcript de un agente, o None.

    None = no hay reloj (transcript ausente o sin timestamps legibles); NO es
    0, que se leería como "acaba de escribir". Mismo criterio que
    live_activity_age_s a nivel de run.

    Lee 'last_write' (max del último timestamp del transcript y del mtime del
    fichero, ver _live_agent_detail) y cae a 'end_ts' para modelos construidos
    antes de que ese campo existiera.
    """
    if not isinstance(det, dict):
        return None
    end = _newest_clock((det.get("last_write"), det.get("end_ts")), now)
    if end is None:
        return None
    return max(0, int((time.time() if now is None else now) - end))


def _agent_recency_key(det, aid):
    """Clave de orden de un agente: EL MÁS NUEVO PRIMERO, como un log.

    Deroga a propósito el orden anterior (primer timestamp, ascendente: el
    orden de arranque). Estas tablas se leen como un registro de actividad,
    no como una conversación, así que lo último que ha pasado va arriba.

    Sigue siendo ESTABLE entre repintados —el dashboard repinta cada 2 s—
    porque la clave sólo se mueve cuando el agente escribe de verdad, y en
    ese momento subir al principio es exactamente lo que se quiere ver. Sin
    reloj legible el agente va al final: no se puede fingir su recencia.
    """
    clock = None
    if isinstance(det, dict):
        clock = _newest_clock((det.get("last_write"), det.get("end_ts"),
                               det.get("start_ts")))
    if clock is None:
        return (1, 0.0, aid)
    return (0, -clock, aid)


def live_agent_state(aid, done, det, now=None, silent_sec=AGENT_SILENT_SEC):
    """Estado de un agente de un run vivo: 'done' | 'running' | 'silent'.

    - 'done' lo dice el JOURNAL y sólo el journal: es quien registra el evento
      'result'. Es lo ÚNICO que el journal decide ya (el censo sale del disco).
    - 'silent' es un agente sin 'result' que lleva >= silent_sec sin tocar su
      transcript: se dice "sin noticias desde hace X", que es lo que consta.
    - 'running' es el resto, incluido el agente cuyo transcript aún no existe
      (arrancó según el journal y todavía no ha escrito nada): sin reloj no se
      puede medir silencio, y el estado menos inventado para algo que acaba de
      arrancar es "en curso". Cuando escriba, su reloj decidirá.
    """
    if aid in (done or {}):
        return "done"
    s = agent_silence_s(det, now)
    if s is not None and s >= silent_sec:
        return "silent"
    return "running"


def _live_model(d, jpath, run_id, session, fs_activity=None, now=None,
                silent_sec=AGENT_SILENT_SEC):
    """Modelo de un run VIVO.

    El censo de agentes son los transcripts agent-*.jsonl del dir del run, NO
    las líneas del journal vivo. El journal se sigue leyendo, pero ya sólo para
    dos cosas: quién ha emitido 'result' (quién terminó) y el orden de arranque
    de los agentes que aún no han escrito nada.

    Por qué: journal.jsonl lo escribe la sesión que lanzó el run, y si esa
    sesión cambia de cwd (salir de un git worktree) el escritor se queda
    congelado PARA SIEMPRE mientras los agentes siguen corriendo y escribiendo
    sus transcripts con normalidad. Medido en el árbol real: wf_583949fc-7c3
    nació a las 09:43:41Z, su sesión salió del worktree 5 s después y el
    journal se quedó en 500 bytes con 4 'started' y 0 'result'; los 5 agentes
    posteriores no dejaron ni un evento. Enumerando por el journal, el monitor
    pintaba 4 agentes FANTASMA «activos desde hace 1h41m» (habían terminado a
    las 10:04) y no enseñaba ni uno de los 5 reales. Y el transcript ya era la
    fuente de todo lo demás —tipo, duración, carga, última tool—: el journal
    era la única pieza que decidía QUIÉN existe, y es la que se congela.

    ORDEN: por el primer timestamp del transcript, o sea el orden real de
    arranque. Es el mismo que daba el journal en un run sano, y es ESTABLE
    entre llamadas (el listado se repinta cada 2 s en la web): el desempate
    final es el agentId, así que dos llamadas seguidas sobre los mismos
    ficheros devuelven exactamente la misma lista. Un orden de directorio
    —lo que devuelve scandir— barajaría la tabla en cada tick.
    """
    now = time.time() if now is None else now
    j_order, done = [], {}
    try:
        # el journal vivo se lee mientras se le añaden líneas: ni un decode a
        # medias puede tumbar la vista (ver summarize_agent_transcript)
        with open(jpath, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(ev, dict):
                    continue  # línea válida pero no un evento (escalar/lista)
                aid = ev.get("agentId")
                # el TIPO importa tanto como el valor: un agentId es el nombre
                # de un fichero (agent-<id>.jsonl), o sea una cadena. Con un
                # número salta TypeError al construir la ruta, y con una lista
                # o un dict salta 'unhashable type' al meterlo en el set del
                # censo o en el dict de 'done'. Cualquiera de los tres se lleva
                # por delante discover_active() ENTERO —no este run, todos— y
                # con él /api/index cada 2 s: el dashboard en blanco. Un evento
                # cuyo agentId no es una cadena no apunta a ningún agente que
                # podamos leer, así que se ignora como cualquier otra línea
                # ilegible del journal.
                if not isinstance(aid, str) or not aid:
                    continue
                if aid not in j_order:
                    j_order.append(aid)
                if ev.get("type") == "result":
                    done[aid] = ev.get("result")
    except (OSError, ValueError):
        return None
    try:
        mtime = os.path.getmtime(jpath)
    except OSError:
        mtime = 0
    name, phases = _script_meta(session, run_id)

    # censo = transcripts en disco ∪ agentes que el journal vio arrancar. La
    # unión, no el disco a secas: un agente con 'started' y sin transcript
    # EXISTE (el CLI lo lanzó) y sólo significa "aún no ha escrito" o "su
    # transcript se perdió". Borrarlo sería cambiar un agujero por otro.
    on_disk = _agent_ids_on_disk(d)
    disk = set(on_disk)
    census = list(on_disk)
    j_index = {}
    for i, aid in enumerate(j_order):
        j_index[aid] = i
        if aid not in disk:
            census.append(aid)
    details = {aid: _live_agent_detail(d, aid, done.get(aid)) for aid in census}

    # Un 'result' del journal sólo sigue en pie mientras el agente no haya
    # escrito DESPUÉS. Los eventos del journal NO llevan fecha (está
    # documentado), así que el único tope disponible es el MTIME del journal:
    # es posterior o igual a cuando se apuntó cualquiera de sus results. Eso
    # lo hace conservador —los results recientes quedan cubiertos por
    # escrituras posteriores de OTROS agentes en el mismo fichero— y por tanto
    # sólo resucita a quien lleva escribiendo desde después del último
    # hand-off, que es justo el caso que importa.
    for aid in list(done):
        if not result_still_stands(details.get(aid), mtime or None, now,
                                   window=silent_sec):
            del done[aid]
            det = details.get(aid)
            if isinstance(det, dict):
                det["result"] = None      # su result era de un turno anterior

    order = sorted(census, key=lambda a: _agent_recency_key(details.get(a), a))
    running, silent = [], []
    for aid in order:
        det = details[aid]
        det["silence_s"] = agent_silence_s(det, now)
        state = live_agent_state(aid, done, det, now, silent_sec=silent_sec)
        if state == "running":
            running.append(aid)
        elif state == "silent":
            silent.append(aid)

    if fs_activity is None:            # llamada suelta (tests, reutilización)
        fs_activity = _fs_activity(d)
    return {"runId": run_id, "name": name, "phases": phases, "dir": d,
            # 'mtime' = último hand-off entre agentes (started/result), NO es
            # actividad: mientras un agente trabaja este fichero no se toca.
            # Lo que se pinta es 'activity', y siempre vía live_activity_of().
            "mtime": mtime,
            "activity": _live_activity(mtime, fs_activity, details),
            "order": order, "done": done,
            "running": running, "silent": silent,
            "details": details}


def script_path_of(session, run_id):
    """Ruta del script .js persistido de un run, o None si no se conservó.

    El CLI guarda el script del workflow en <session>/workflows/scripts/ con un
    nombre que TERMINA en '<runId>.js', pero no siempre: en el árbol real del
    usuario sólo 11 de 20 runs lo conservan, y un run recién arrancado puede no
    tenerlo todavía. **Que no exista es un caso NORMAL, no un error** — los
    consumidores deben tratar el None como "no disponible", no como fallo.
    Si hubiera varias coincidencias se devuelve la primera en orden alfabético
    (determinista); es una situación teórica: el patrón ya lleva el runId.
    """
    if not session or not run_id:
        return None
    matches = sorted(glob.glob(os.path.join(session, "workflows", "scripts",
                                            "*" + run_id + ".js")))
    return matches[0] if matches else None


def _script_meta(session, run_id):
    """name + títulos de fase desde el script persistido del run (best-effort)."""
    name, phases = run_id, []
    sp = script_path_of(session, run_id)
    if not sp:
        return name, phases
    try:
        # mismo blindaje que el resto de lectores: si el .js no decodifica
        # (bytes raros, fichero a medio persistir) esto NO puede reventar —
        # cuelga de _live_model, o sea del índice y del dashboard entero
        with open(sp, "r", encoding="utf-8", errors="replace") as fh:
            src = fh.read()
    except (OSError, ValueError):
        return name, phases
    m = re.search(r"name:\s*['\"]([^'\"]+)['\"]", src)
    if m:
        name = m.group(1)
    pm = re.search(r"phases:\s*\[(.*?)\]", src, re.S)
    if pm:
        phases = re.findall(r"title:\s*['\"]([^'\"]+)['\"]", pm.group(1))
    return name, phases


def _fmt_ago(secs):
    """Edad en segundos -> 'hace 12s' / 'hace 3m05s'; '—' si no se sabe.

    Recibe la edad ya calculada (live_activity_age_s) en vez de un epoch: así
    ningún llamador puede colar aquí el mtime del journal por descuido.
    """
    if secs is None:
        return "—"
    secs = max(0, int(secs))
    if secs < 90:
        return f"hace {secs}s"
    mins, s = divmod(secs, 60)
    if mins < 60:
        return f"hace {mins}m{s:02d}s"
    h, mm = divmod(mins, 60)
    return f"hace {h}h{mm:02d}m"


def _td_clean(s, width):
    s = (s or "").replace("\n", " ").replace("\r", " ").replace("|", "¦")
    return cell(s, width)


def _result_head(result):
    if isinstance(result, dict):
        for k in ("area", "approach", "chosenApproach", "summary",
                  "verdict", "title"):
            v = result.get(k)
            if isinstance(v, str) and v.strip():
                return _td_clean(v, 150)
        return _td_clean(json.dumps(result, ensure_ascii=False), 150)
    return _td_clean(str(result), 150) if result is not None else "—"


def _role_from_text(s):
    """'ROLE: …' (o 'Context:') extraído del prompt ya leído del agente.

    Devuelve **None cuando el prompt no declara rol**, que es el caso HABITUAL:
    los workflows reales del usuario empiezan sus prompts por 'PROJECT: …' y no
    escriben nunca una línea 'ROLE:'. Decisión deliberada: NO se inventa un rol
    a partir de otra línea del prompt (sería adivinar y mentir en la columna).
    Devolvemos None —y no el '—' de adorno de antes— para que el consumidor
    distinga "no hay rol" sin comparar contra un guion: la vista de terminal
    pinta '—' y la web cae al agentId como etiqueta.
    """
    if not s:
        return None
    for pat in (r"ROLE:\s*([^\n\\\"]{3,90})", r"Context:\s*([^\n\\\"]{3,90})"):
        m = re.search(pat, s)
        if m:
            return _td_clean(m.group(1).strip(), 90)
    return None


PROMPT_PREVIEW_CHARS = 300


def _prompt_preview(text, n=PROMPT_PREVIEW_CHARS):
    """Primeras ~n chars del prompt de un agente, en una línea legible, o None.

    Colapsa los blancos (los prompts van con saltos y sangrías) para que valga
    tanto en una celda como en un tooltip del monitor web."""
    if not isinstance(text, str) or not text.strip():
        return None
    s = re.sub(r"\s+", " ", text).strip()
    return s if len(s) <= n else s[: n - 1] + "…"


def _role_or_prompt(det, width):
    """Qué le pidieron a un agente: su rol si lo declara y, si no —el caso
    HABITUAL: los workflows reales no escriben nunca una línea 'ROLE:'—, el
    principio de su prompt. '—' sólo cuando no hay ni una cosa ni la otra
    (transcript ausente o ilegible).

    PARIDAD: det['prompt'] se calcula para todos los agentes en cada llamada,
    pero durante un tiempo sólo lo consumió la web (promptPreview) mientras las
    dos vistas vivas del CLI pintaban el rol a secas — o sea, un guion SIEMPRE,
    con el prompt ya leído y tirado a la basura. Las tres salidas cuentan lo
    mismo por aquí.

    Recorta a 'width' y pasa por _td_clean: un prompt trae saltos de línea y
    puede traer pipes, y en la tabla markdown eso rompe la fila entera.
    """
    if not isinstance(det, dict):
        return "—"
    for key in ("role", "prompt"):
        v = det.get(key)
        if v:
            return _td_clean(v, width)
    return "—"


ROLE_COL_MD = 70      # ancho de la columna 'rol / prompt' en la tabla markdown
ROLE_COL_TXT = 60     # ...y en la vista de terminal, donde va en línea


def _live_agent_detail(d, aid, result):
    """Lee el transcript de un agente vivo y extrae lo que pide el listado
    activo: tipo (agentType), duración (start/end ts), carga (tool-calls +
    out-tokens), última tool, el prompt que recibió y —si terminó— el resumen
    de su resultado.

    'prompt' es el primer mensaje de usuario del transcript recortado a
    PROMPT_PREVIEW_CHARS: en un run vivo no existe todavía el journal final,
    así que el transcript es la ÚNICA fuente del promptPreview de un agente en
    marcha. 'role' es None si el prompt no declara rol (ver _role_from_text)."""
    tpath = os.path.join(d, "agent-" + aid + ".jsonl")
    det = {"type": "—", "role": None, "prompt": None, "calls": 0, "tokens": 0,
           "last_tool": None, "start_ts": None, "end_ts": None,
           "result": _result_head(result) if result is not None else "—"}
    summ = summarize_agent_transcript(tpath)
    if summ and "__error__" not in summ:
        det["type"] = summ.get("agent_type") or "—"
        det["role"] = _role_from_text(summ.get("prompt"))
        det["prompt"] = _prompt_preview(summ.get("prompt"))
        tools = summ.get("tools") or []
        det["calls"] = len(tools)
        det["tokens"] = summ.get("out_tokens") or 0
        if tools:
            det["last_tool"] = tools[-1]          # (name, arg_summary)
        det["start_ts"] = summ.get("first_ts")
        det["end_ts"] = summ.get("last_ts")
    try:
        mtime = os.path.getmtime(tpath)
    except OSError:
        mtime = None
    if det["end_ts"] is None:                      # fallback: mtime del fichero
        det["end_ts"] = mtime
    # 'last_write' = la última vez que se VIO escribir a este agente, que es lo
    # que mide el silencio. Es el max de sus dos relojes y no sólo el de dentro
    # del fichero: el mtime es prueba DIRECTA de una escritura, mientras que el
    # timestamp del último registro es lo que el CLI apuntó — si van
    # desacompasados (reloj del proceso movido, transcript copiado, registro
    # final sin fecha) quedarse con el de dentro se inventaría un silencio que
    # el disco desmiente. Los relojes del futuro se descartan igual que en
    # _fs_activity: si no, un mtime adelantado deja al agente eternamente
    # "acaba de escribir".
    det["last_write"] = _newest_clock((det["end_ts"], mtime))
    return det


def _carga(det):
    return f"{det.get('calls', 0)} calls · {fmt_tokens(det.get('tokens', 0))} tok"


# Nota al pie de la tabla de agentes callados. Se imprime entera porque la
# alternativa —dejar "sin noticias hace 1h41m" a secas— invita justo a la
# lectura que este cambio elimina: que el monitor sabe si el agente vive.
SILENT_NOTE = ("_Tienen transcript en disco pero no han escrito nada desde "
               "entonces y su run no ha registrado su `result`. Puede que "
               "sigan dentro de una tool larga o que su journal se quedara "
               "sin escribano: el monitor no lo sabe y no lo afirma._")


def print_active_md(models):
    if not models:
        print("_No hay ningún workflow activo ahora mismo._  \n"
              "(usa `--all` para el histórico · `--list` para el índice)")
        return
    now = time.time()
    for m in models:
        details = m.get("details", {})
        quiet = m.get("silent") or []
        n_all, n_done, n_run = len(m["order"]), len(m["done"]), len(m["running"])
        print(f"## ▶ Workflow activo — `{m['name']}`\n")
        print(f"- **runId**: `{m['runId']}`")
        print(f"- **agentes**: {n_all} en el run · ✅ {n_done} hechos · "
              f"▶ {n_run} en curso"
              + (f" · 💤 {len(quiet)} sin noticias" if quiet else ""))
        print(f"- **última actividad**: "
              f"{_fmt_ago(live_activity_age_s(m, now))}")

        if m["running"]:
            print(f"\n### ▶ En curso ahora ({n_run})\n")
            print("| # | agentId | tipo | rol / prompt | activo | "
                  "carga | acción ahora |")
            print("|--:|---|---|---|--:|---|---|")
            for i, aid in enumerate(m["running"], 1):
                det = details.get(aid, {})
                lt = det.get("last_tool")
                accion = f"{lt[0]} · {lt[1]}" if lt else "—"
                print(f"| {i} | `{aid[:15]}` | {det.get('type', '—')} | "
                      f"{_role_or_prompt(det, ROLE_COL_MD)} | "
                      f"{fmt_span(det.get('start_ts'), now)} | "
                      f"{_carga(det)} | {_td_clean(accion, 80)} |")

        if quiet:
            print(f"\n### 💤 Sin noticias ({len(quiet)})\n")
            print("| # | agentId | tipo | rol / prompt | sin escribir | "
                  "carga | última acción |")
            print("|--:|---|---|---|--:|---|---|")
            for i, aid in enumerate(quiet, 1):
                det = details.get(aid, {})
                lt = det.get("last_tool")
                accion = f"{lt[0]} · {lt[1]}" if lt else "—"
                print(f"| {i} | `{aid[:15]}` | {det.get('type', '—')} | "
                      f"{_role_or_prompt(det, ROLE_COL_MD)} | "
                      f"{_fmt_ago(det.get('silence_s'))} | "
                      f"{_carga(det)} | {_td_clean(accion, 80)} |")
            print("\n" + SILENT_NOTE)

        if m["done"]:
            print(f"\n### ✅ Ya terminados en este run ({n_done})\n")
            print("| # | agentId | tipo | duró | carga | última tool | "
                  "resultado |")
            print("|--:|---|---|--:|---|---|---|")
            for i, aid in enumerate([a for a in m["order"] if a in m["done"]], 1):
                det = details.get(aid, {})
                lt = det.get("last_tool")
                print(f"| {i} | `{aid[:15]}` | {det.get('type', '—')} | "
                      f"{fmt_span(det.get('start_ts'), det.get('end_ts'))} | "
                      f"{_carga(det)} | {lt[0] if lt else '—'} | "
                      f"{det.get('result', '—')} |")

        if m["phases"]:
            print(f"\n### 🧭 Fases del workflow ({len(m['phases'])})\n")
            for i, t in enumerate(m["phases"], 1):
                print(f"{i}. {t}")
            print("\n_La vista en vivo no marca cuál está en curso ni lista los "
                  "agentes futuros (se crean dinámicamente); el desglose por fase "
                  "del run terminado está en `--all`._")
        print()


def print_active_text(models):
    if not models:
        print("No hay ningún workflow activo ahora mismo. "
              "(usa --all para el histórico)")
        return
    now = time.time()
    for m in models:
        details = m.get("details", {})
        quiet = m.get("silent") or []
        print(f"▶ ACTIVO  {m['name']}  ({m['runId']})")
        print(f"  agentes: {len(m['order'])} en el run, {len(m['done'])} hechos, "
              f"{len(m['running'])} en curso"
              + (f", {len(quiet)} sin noticias" if quiet else "")
              + f"  ·  últ. act. {_fmt_ago(live_activity_age_s(m, now))}")
        if m["running"]:
            print("  ▶ EN CURSO:")
            for aid in m["running"]:
                det = details.get(aid, {})
                lt = det.get("last_tool")
                accion = f"{lt[0]} · {trunc(lt[1], 50)}" if lt else "—"
                print(f"    ▶ {aid[:15]}  [{det.get('type', '—')}]  "
                      f"activo {fmt_span(det.get('start_ts'), now)}  ·  "
                      f"{_carga(det)}  ·  "
                      f"{_role_or_prompt(det, ROLE_COL_TXT)}  ·  "
                      f"→ {accion}")
        if quiet:
            print("  💤 SIN NOTICIAS (no escriben y no han dado 'result'):")
            for aid in quiet:
                det = details.get(aid, {})
                lt = det.get("last_tool")
                accion = f"{lt[0]} · {trunc(lt[1], 50)}" if lt else "—"
                print(f"    💤 {aid[:15]}  [{det.get('type', '—')}]  "
                      f"sin escribir {_fmt_ago(det.get('silence_s'))}  ·  "
                      f"{_carga(det)}  ·  "
                      f"{_role_or_prompt(det, ROLE_COL_TXT)}  ·  "
                      f"→ {accion}")
        if m["done"]:
            print("  ✅ TERMINADOS:")
            for aid in (a for a in m["order"] if a in m["done"]):
                det = details.get(aid, {})
                print(f"    ✓ {aid[:15]}  [{det.get('type', '—')}]  "
                      f"duró {fmt_span(det.get('start_ts'), det.get('end_ts'))}  ·  "
                      f"{_carga(det)}  ·  {det.get('result', '—')}")
        if m["phases"]:
            print("  🧭 FASES: " + "  →  ".join(m["phases"]))
        print()


def _fmt_active(secs):
    """activeForS -> duración plana '3m20s' (NO 'hace X': un agente en curso
    lleva activo X, no dejó de escribir hace X — misma distinción de
    vocabulario que ya separa fmt_span() de _fmt_ago() en print_active_md/
    text, aquí sobre el 'activeForS' ya calculado de una sesión de
    subagentes en vez de un start_ts+now sueltos)."""
    return fmt_dur(secs * 1000) if secs is not None else "—"


def _sess_role_or_prompt(a, width):
    """Igual que _role_or_prompt() pero sobre una entrada 'agents' de
    discover_subagent_sessions(), que lleva 'promptPreview' en vez de
    'prompt' (ese dict ya sale aplanado a nombres de campo JSON)."""
    if not isinstance(a, dict):
        return "—"
    for key in ("label", "promptPreview"):
        v = a.get(key)
        if v:
            return _td_clean(v, width)
    return "—"


SESSION_SILENT_NOTE = ("_Tienen transcript en disco pero no han escrito nada "
                       "desde entonces y su sesión padre no ha visto el "
                       "`tool_result` que los cierra. Puede que sigan dentro "
                       "de una tool larga o que el resultado no se haya "
                       "registrado: el monitor no lo sabe y no lo afirma._")


def print_subagent_sessions_md(sessions):
    if not sessions:
        print("_No hay ninguna sesión con subagentes activa ahora mismo._  \n"
              "(usa `/bg-monitor:agents` para el listado plano cruzando "
              "fuentes)")
        return
    now = time.time()
    for s in sessions:
        agents = s.get("agents") or []
        running = [a for a in agents if a.get("state") == "running"]
        silent = [a for a in agents if a.get("state") == "silent"]
        done = [a for a in agents if a.get("state") == "done"]
        print(f"## 🧵 Sesión con subagentes — `{s.get('session')}`\n")
        print(f"- **cwd**: `{s.get('cwd')}`")
        print(f"- **agentes**: {len(agents)} en la sesión · "
              f"✅ {len(done)} hechos · ▶ {len(running)} en curso"
              + (f" · 💤 {len(silent)} sin noticias" if silent else ""))
        print(f"- **última actividad**: "
              f"{_fmt_ago(live_activity_age_s(s, now))}")

        if running:
            print(f"\n### ▶ En curso ahora ({len(running)})\n")
            print("| # | agentId | tipo | rol / prompt | activo | "
                  "carga | acción ahora |")
            print("|--:|---|---|---|--:|---|---|")
            for a in running:
                lt = a.get("lastToolName")
                accion = (f"{lt} · {a.get('lastToolSummary')}" if lt else "—")
                print(f"| {a.get('index','?')} | `{(a.get('agentId') or '')[:15]}` | "
                      f"{a.get('agentType') or '—'} | "
                      f"{_sess_role_or_prompt(a, ROLE_COL_MD)} | "
                      f"{_fmt_active(a.get('activeForS'))} | "
                      f"{a.get('toolCalls', 0)} calls · "
                      f"{fmt_tokens(a.get('tokens', 0))} tok | "
                      f"{_td_clean(accion, 80)} |")

        if silent:
            print(f"\n### 💤 Sin noticias ({len(silent)})\n")
            print("| # | agentId | tipo | rol / prompt | sin escribir | "
                  "carga | última acción |")
            print("|--:|---|---|---|--:|---|---|")
            for a in silent:
                lt = a.get("lastToolName")
                accion = (f"{lt} · {a.get('lastToolSummary')}" if lt else "—")
                print(f"| {a.get('index','?')} | `{(a.get('agentId') or '')[:15]}` | "
                      f"{a.get('agentType') or '—'} | "
                      f"{_sess_role_or_prompt(a, ROLE_COL_MD)} | "
                      f"{_fmt_ago(a.get('silentForS'))} | "
                      f"{a.get('toolCalls', 0)} calls · "
                      f"{fmt_tokens(a.get('tokens', 0))} tok | "
                      f"{_td_clean(accion, 80)} |")
            print("\n" + SESSION_SILENT_NOTE)

        if done:
            print(f"\n### ✅ Ya terminados en esta sesión ({len(done)})\n")
            print("| # | agentId | tipo | carga | última tool |")
            print("|--:|---|---|---|---|")
            for a in done:
                lt = a.get("lastToolName")
                print(f"| {a.get('index','?')} | `{(a.get('agentId') or '')[:15]}` | "
                      f"{a.get('agentType') or '—'} | "
                      f"{a.get('toolCalls', 0)} calls · "
                      f"{fmt_tokens(a.get('tokens', 0))} tok | {lt or '—'} |")
        print()


def print_subagent_sessions_text(sessions):
    if not sessions:
        print("No hay ninguna sesión con subagentes activa ahora mismo. "
              "(usa --agents para el listado plano cruzando fuentes)")
        return
    now = time.time()
    for s in sessions:
        agents = s.get("agents") or []
        running = [a for a in agents if a.get("state") == "running"]
        silent = [a for a in agents if a.get("state") == "silent"]
        done = [a for a in agents if a.get("state") == "done"]
        print(f"🧵 SESIÓN  {s.get('session')}  ({s.get('cwd')})")
        print(f"  agentes: {len(agents)} en la sesión, {len(done)} hechos, "
              f"{len(running)} en curso"
              + (f", {len(silent)} sin noticias" if silent else "")
              + f"  ·  últ. act. {_fmt_ago(live_activity_age_s(s, now))}")
        if running:
            print("  ▶ EN CURSO:")
            for a in running:
                lt = a.get("lastToolName")
                accion = (f"{lt} · {trunc(a.get('lastToolSummary'), 50)}"
                          if lt else "—")
                print(f"    ▶ {(a.get('agentId') or '')[:15]}  "
                      f"[{a.get('agentType', '—')}]  "
                      f"activo {_fmt_active(a.get('activeForS'))}  ·  "
                      f"{a.get('toolCalls', 0)} calls · "
                      f"{fmt_tokens(a.get('tokens', 0))} tok  ·  "
                      f"{_sess_role_or_prompt(a, ROLE_COL_TXT)}  ·  "
                      f"→ {accion}")
        if silent:
            print("  💤 SIN NOTICIAS:")
            for a in silent:
                lt = a.get("lastToolName")
                accion = (f"{lt} · {trunc(a.get('lastToolSummary'), 50)}"
                          if lt else "—")
                print(f"    💤 {(a.get('agentId') or '')[:15]}  "
                      f"[{a.get('agentType', '—')}]  "
                      f"sin escribir {_fmt_ago(a.get('silentForS'))}  ·  "
                      f"{a.get('toolCalls', 0)} calls · "
                      f"{fmt_tokens(a.get('tokens', 0))} tok  ·  "
                      f"{_sess_role_or_prompt(a, ROLE_COL_TXT)}  ·  "
                      f"→ {accion}")
        if done:
            print("  ✅ TERMINADOS:")
            for a in done:
                lt = a.get("lastToolName")
                print(f"    ✓ {(a.get('agentId') or '')[:15]}  "
                      f"[{a.get('agentType', '—')}]  ·  "
                      f"{a.get('toolCalls', 0)} calls · "
                      f"{fmt_tokens(a.get('tokens', 0))} tok  ·  "
                      f"última tool: {lt or '—'}")
        print()


def print_active_all_md(models, sessions, bg_tasks=None):
    """Vista viva por defecto: runs de workflow + sesiones de subagentes
    puros + (tarea 13) tareas BACKGROUND 'running', cada censo por su propio
    discover_*()/live_bg_tasks() pero unificados en UNA sola vista — sección
    de workflows, debajo sesiones, debajo tareas. Sin especial-casear el
    mezclado por-agente: cada renderer ya sabe pintar su censo (print_active_md
    / print_subagent_sessions_md / print_bg_tasks_md), así que esto es sólo
    orquestación.

    'bg_tasks' es opcional (default None -> []) para no romper una llamada
    directa existente con sólo dos argumentos.

    El mensaje de "nada activo" es el MISMO texto de siempre
    (print_active_md con models=[]): sólo si NINGUNO de los tres censos tiene
    nada se delega en él, en vez de escribir un mensaje nuevo — así el caso
    "nada vivo" no cambia de una palabra."""
    bg_tasks = bg_tasks or []
    if not models and not sessions and not bg_tasks:
        print_active_md(models)
        return
    if models:
        print_active_md(models)
    if sessions:
        print_subagent_sessions_md(sessions)
    if bg_tasks:
        print_bg_tasks_md(bg_tasks, title="▶ Tareas en curso (background)")


def print_active_all_text(models, sessions, bg_tasks=None):
    """Igual que print_active_all_md pero en texto plano — ver ahí."""
    bg_tasks = bg_tasks or []
    if not models and not sessions and not bg_tasks:
        print_active_text(models)
        return
    if models:
        print_active_text(models)
    if sessions:
        print_subagent_sessions_text(sessions)
    if bg_tasks:
        print_bg_tasks_text(bg_tasks, title="TAREAS EN CURSO (background)")


def _flat_agents_title(flat):
    """«N agentes en unidades vivas — X en curso, Y sin noticias, Z hechos»,
    con cada tramo sólo si existe. Un único dueño del titular para que la
    tabla y la vista de terminal no puedan contar cosas distintas."""
    counts = collections.Counter(e.get("state") for e in flat)
    partes = []
    for state, label in (("running", "en curso"), ("silent", "sin noticias"),
                         ("done", "hechos")):
        if counts.get(state):
            partes.append(f"{counts[state]} {label}")
    detalle = " · ".join(partes)
    return (f"{len(flat)} agente(s) en unidades vivas"
            + (f" — {detalle}" if detalle else "")
            + " · workflows + subagentes")


def print_agents_md(flat):
    if not flat:
        print("_No hay ningún agente activo ahora mismo (ni de workflow ni "
              "de subagente puro)._  \n"
              "(usa `/bg-monitor:subagents` o `/bg-monitor:active` para las "
              "vistas agrupadas)")
        return
    now = time.time()
    # El título cuenta lo que hay, no "todo en marcha": esta vista lista los
    # agentes de las unidades VIVAS, y dentro de una unidad viva hay agentes
    # ya terminados. Decir "8 en marcha" con 6 hechos era la misma clase de
    # mentira que el estado congelado en 'done'.
    print(f"## 🧬 {_flat_agents_title(flat)}\n")
    print("| # | fuente | unidad | agentId | estado | tipo | rol / prompt | "
          "actividad | carga | última acción |")
    print("|--:|---|---|---|---|---|---|--:|---|---|")
    for i, e in enumerate(flat, 1):
        lt = e.get("last_tool")
        accion = f"{lt[0]} · {lt[1]}" if lt else "—"
        estado = {"running": "▶", "silent": "💤",
                  "done": "✅"}.get(e.get("state"), e.get("state") or "—")
        print(f"| {i} | {e.get('kind')} | `{_td_clean(str(e.get('unit')), 30)}` "
              f"| `{(e.get('agentId') or '')[:15]}` | {estado} | "
              f"{e.get('type') or '—'} | "
              f"{_role_or_prompt(e, ROLE_COL_MD)} | "
              f"{_fmt_ago(live_activity_age_s(e, now))} | "
              f"{e.get('calls', 0)} calls · {fmt_tokens(e.get('tokens', 0))} tok | "
              f"{_td_clean(accion, 80)} |")
    print()


def print_agents_text(flat):
    if not flat:
        print("No hay ningún agente activo ahora mismo (ni de workflow ni "
              "de subagente puro).")
        return
    now = time.time()
    print(f"🧬 {_flat_agents_title(flat)}")
    for e in flat:
        lt = e.get("last_tool")
        accion = f"{lt[0]} · {trunc(lt[1], 50)}" if lt else "—"
        icon = {"running": "▶", "silent": "💤",
                "done": "✅"}.get(e.get("state"), "•")
        print(f"  {icon} [{e.get('kind')}] {e.get('unit')}  "
              f"{(e.get('agentId') or '')[:15]}  [{e.get('type', '—')}]  "
              f"{_role_or_prompt(e, ROLE_COL_TXT)}  ·  "
              f"{e.get('calls', 0)} calls · {fmt_tokens(e.get('tokens', 0))} tok  ·  "
              f"{_fmt_ago(live_activity_age_s(e, now))}  ·  → {accion}")
    print()


# --- modelo derivado de un run ---------------------------------------------
def progress_entries(journal):
    """`workflowProgress` como LISTA, siempre.

    is_journal() sólo exige que la CLAVE exista, y con razón: apretar ese
    filtro haría desaparecer el run del histórico sin decir nada, que es
    justo el modo de fallo que este repo persigue. Pero entonces el valor
    puede ser cualquier cosa, y `for e in 7` es TypeError — en /api/run/<id>
    eso mataba el hilo del handler y el cliente se quedaba sin respuesta, ni
    siquiera un 500. Aquí un progreso que no es una lista se convierte en
    "no hay entradas legibles" (lista vacía), y quien lo pinta lo dice con
    progress_error(): 0 agentes a secas SERÍA la mentira, porque el run los
    tuvo.
    """
    if not isinstance(journal, dict):
        return []
    wp = journal.get("workflowProgress")
    return wp if isinstance(wp, list) else []


def progress_error(journal):
    """Por qué no hay agentes que listar, o None si no hay nada que explicar.

    Sólo habla cuando el campo EXISTE y no es una lista: una lista vacía es
    un run sin agentes registrados (normal), no un error.
    """
    if not isinstance(journal, dict):
        return None
    wp = journal.get("workflowProgress")
    if wp is None or isinstance(wp, list):
        return None
    return (f"workflowProgress ilegible (tipo {type(wp).__name__}): "
            f"este run no puede listar sus agentes")


def agents_of(journal):
    # isinstance: un journal final medio escrito puede traer una entrada que
    # no es un objeto; se ignora en vez de reventar el informe entero.
    return [e for e in progress_entries(journal)
            if isinstance(e, dict) and e.get("type") == "workflow_agent"]


def agent_order_key(a):
    """Clave para ordenar agentes por su 'index' sin fiarse de su tipo.

    Una lambda `x.get("index", 0)` como clave vivía copiada en cuatro sitios
    (render_run, _md_agent_table, run_to_dict y, a través de éste, el
    payload de la web) y bastaba UN agente con `"index": null` —que el CLI
    escribe— para tumbar los cuatro con «'<' not supported between instances
    of 'int' and 'NoneType'». En el servidor eso no era ni un 500: la
    excepción mataba el hilo del handler y el cliente se quedaba con la
    conexión cortada.

    - índice numérico (o numérico escrito como texto) -> ese número;
    - cualquier otra cosa -> al FINAL, conservando el orden de llegada
      (sorted es estable), que es lo más parecido a "no sé dónde va" sin
      inventarle un puesto entre los numerados. Un `index` ausente cae aquí
      igual que uno nulo: la tabla ya pinta '?' en su columna '#'.
    """
    if not isinstance(a, dict):
        return (1, 0.0)
    n = as_number(a.get("index"), None)
    return (0, float(n)) if n is not None else (1, 0.0)


def agent_index_label(a):
    """El '#' PINTABLE de un agente: su índice, o '?' si no hay uno legible.

    Compañero de agent_order_key para el otro extremo del mismo campo: no basta
    con poder ORDENAR por un index nulo, hay que poder imprimirlo. La vista de
    terminal lo alinea con `f"[{idx:>2}]"`, y una especificación de formato
    sobre None es TypeError («unsupported format string passed to
    NoneType.__format__») — el informe entero se caía en el primer agente sin
    índice. Devolver siempre una cadena mantiene la alineación y dice lo que
    hay: '?'.
    """
    if not isinstance(a, dict):
        return "?"
    n = as_number(a.get("index"), None)
    if n is None:
        return "?"
    return str(int(n)) if float(n).is_integer() else str(n)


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
    phases_meta = journal.get("phases")
    if not isinstance(phases_meta, list):
        phases_meta = []            # mismo criterio que progress_entries
    # sólo índices que son un entero de verdad: el índice de una fase se usa
    # como clave de dict y dentro de un set, así que un 'index' que llegue como
    # lista o dict sube 'unhashable type' AQUÍ y mata /api/run/<id> igual que
    # lo hacía el sorted() por 'index'. Lo que no sea entero no puede casar
    # nunca con el phaseIndex de un agente, así que no se pierde nada.
    wp_titles = {}
    for e in progress_entries(journal):
        if not (isinstance(e, dict) and e.get("type") == "workflow_phase"):
            continue
        idx = e.get("index")
        if isinstance(idx, int) and not isinstance(idx, bool):
            wp_titles[idx] = e.get("title")

    declared = set(wp_titles) | set(range(1, len(phases_meta) + 1))
    present = {a.get("phaseIndex") for a in agents
               if isinstance(a.get("phaseIndex"), int)
               and not isinstance(a.get("phaseIndex"), bool)}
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
        # la entrada de 'phases' puede no ser un objeto (journal a medias):
        # tratarla como {} da "Fase N" sin título, que es lo que consta
        meta = phases_meta[i - 1] if 0 < i <= len(phases_meta) else None
        if not isinstance(meta, dict):
            meta = {}
        title = wp_titles.get(i) or meta.get("title") or f"Fase {i}"
        detail = meta.get("detail")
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
    """Una línea con el dato más informativo del input de una tool.

    'description' se mira ANTES que nada y se devuelve como PROSA, sin el
    prefijo 'clave=': cuando la tool la trae (Bash, Task/Agent la definen;
    Grep/Read no) es una frase escrita por el agente para humanos
    («Confirm worktree and git state»), y explica la intención mucho mejor
    que el argumento en crudo (`command=cd "C:/Users/…"`). Las demás claves
    sí conservan el prefijo, porque ahí el nombre del argumento es el que da
    sentido al valor. Sin description se cae al orden de siempre.
    """
    if not isinstance(inp, dict):
        return trunc(json.dumps(inp, ensure_ascii=False), 80)
    desc = inp.get("description")
    if isinstance(desc, str) and desc.strip():
        return trunc(desc, 90)
    for key in ("query", "command", "prompt", "pattern"):
        if inp.get(key):
            return f"{key}={trunc(inp[key], 90)}"
    for key in ("file_path", "path", "notebook_path"):
        if inp.get(key):
            return trunc(inp[key], 90)
    return trunc(json.dumps(inp, ensure_ascii=False), 90)


def summarize_agent_transcript(path, full=False):
    """Extrae del .jsonl: prompt, traza de tool_use, último texto, usage.

    ESTE es el parser caro del proyecto —lee el transcript entero, línea a
    línea— y el dashboard lo alcanza una vez por agente de cada run vivo en
    cada tick de 2 s (medido: 6,6 MB por petición). Va cacheado por
    (mtime_ns, size) del fichero: mientras el transcript no crezca se devuelve
    el MISMO dict, y en cuanto crece se relee. El dict es compartido: quien lo
    recibe lo trata como de sólo lectura.
    """
    if not path or not os.path.exists(path):
        return None
    return TRANSCRIPT_CACHE.get(
        path, ("summary", bool(full)),
        lambda: _summarize_agent_transcript(path, full))


def _summarize_agent_transcript(path, full=False):
    prompt = None
    tools = []           # (tool_name, arg_summary)
    last_text = None
    out_tokens = 0
    agent_type = None
    first_ts = None
    last_ts = None
    meta = path[:-6] + ".meta.json" if path.endswith(".jsonl") else None
    if meta and os.path.exists(meta):
        m = read_json_retry(meta)
        if isinstance(m, dict):
            agent_type = m.get("agentType")
    try:
        # errors='replace' + ValueError en el except: estos ficheros se leen
        # MIENTRAS otro proceso los escribe, así que el final puede caer en
        # medio de un carácter multibyte. Sin las dos cosas, un transcript a
        # medio escribir sube un UnicodeDecodeError (que es ValueError) y se
        # lleva por delante la vista entera, no sólo a este agente.
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except (json.JSONDecodeError, ValueError):
                    continue
                # Un .jsonl a medio escribir puede traer una línea que parsea
                # pero no es un registro (escalar, lista) — o un 'message' que
                # no es objeto. Nunca reventamos leyendo: se ignora y sigue.
                if not isinstance(rec, dict):
                    continue
                # UN registro raro cuesta UN registro, no el fichero ni la
                # vista. El parser gemelo de la web (parse_transcript_full)
                # lleva este mismo try DENTRO del bucle desde el principio y
                # por eso sobrevivía a registros que aquí tumbaban
                # discover_active() entero (y con él /api/index): los dos
                # parsers leen exactamente los mismos ficheros, escritos por
                # otro proceso, así que tienen que ser igual de duros. Se
                # capturan los errores de TIPO —el .jsonl no tiene esquema
                # garantizado—, nunca los de I/O, que sí significan que el
                # fichero entero no se puede seguir leyendo y los coge el
                # except de fuera.
                try:
                    ts = parse_ts(rec.get("timestamp"))
                    if ts is not None:
                        if first_ts is None:
                            first_ts = ts
                        last_ts = ts
                    rtype = rec.get("type")
                    msg = rec.get("message") or {}
                    if not isinstance(msg, dict):
                        msg = {}
                    if rtype == "user" and prompt is None:
                        content = msg.get("content")
                        if isinstance(content, str):
                            prompt = content
                        elif isinstance(content, list):
                            for b in content:
                                if (isinstance(b, dict)
                                        and b.get("type") == "text"):
                                    prompt = b.get("text")
                                    break
                    elif rtype == "assistant":
                        usage = msg.get("usage") or {}
                        if not isinstance(usage, dict):
                            usage = {}
                        # as_number: 'output_tokens' llega a veces como str y
                        # `0 + '50'` es TypeError. Un recuento escrito como
                        # texto se suma; lo ilegible cuenta 0 y no se lleva
                        # por delante ni el registro ni el run.
                        out_tokens += as_number(usage.get("output_tokens"), 0)
                        for b in msg.get("content", []) or []:
                            if not isinstance(b, dict):
                                continue
                            if b.get("type") == "tool_use":
                                tools.append((b.get("name", "?"),
                                              _tool_arg_summary(b.get("input"))))
                            elif (b.get("type") == "text"
                                    and str(b.get("text") or "").strip()):
                                last_text = b["text"]
                except (AttributeError, TypeError, KeyError):
                    continue
    except (OSError, ValueError) as exc:
        return {"__error__": str(exc)}
    return {
        "agent_type": agent_type,
        "prompt": prompt,
        "tools": tools,
        "last_text": last_text,
        "out_tokens": out_tokens,
        "first_ts": first_ts,
        "last_ts": last_ts,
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


def render_run(journal, journal_path, full=False):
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
    perr = progress_error(journal)
    if perr:
        # sin esto, un workflowProgress con el tipo equivocado se pintaba como
        # un run de cero agentes: la ausencia se lee como un hecho ("no tuvo
        # agentes") cuando lo cierto es que no se pueden leer
        print(f"  ⚠ {perr}")

    # --- ✅ TERMINADAS + acción tomada ---
    if buckets["done"]:
        print(H(f"\n  ✅ TAREAS TERMINADAS ({len(buckets['done'])})"))
        for a in sorted(buckets["done"], key=agent_order_key):
            _print_agent_line(a, full, with_result=True)

    # --- ✖ errores ---
    for key, lbl, emoji in (("error", "CON ERROR", "✖"),
                            ("skipped", "OMITIDOS", "⊘")):
        if buckets[key]:
            print(H(f"\n  {emoji} {lbl} ({len(buckets[key])})"))
            for a in sorted(buckets[key], key=agent_order_key):
                _print_agent_line(a, full, with_result=True)

    # --- ⏳ qué queda ---
    pending = buckets["queued"] + buckets["blocked"]
    if pending:
        print(H(f"\n  ⏳ QUÉ QUEDA — pendientes/en cola ({len(pending)})"))
        for a in sorted(pending, key=agent_order_key):
            _print_agent_line(a, full, with_result=False)

    # --- ▶ qué se está haciendo ---
    running = buckets["running"]
    if running:
        print(H(f"\n  ▶ EN CURSO AHORA ({len(running)})"))
        for a in sorted(running, key=agent_order_key):
            _print_agent_line(a, full, with_result=False, live=True)

    # --- 📓 resumen del journal del agente en curso ---
    _render_journal_section(journal, journal_path, buckets, full)

    # --- 🎯 resultado final ---
    result = journal.get("result")
    if result is not None:
        print(H("\n  🎯 RESULTADO FINAL (return del workflow)"))
        txt = json.dumps(result, ensure_ascii=False, indent=2)
        lim = 4000 if full else 1200
        for ln in txt[:lim].splitlines():
            print(f"    {ln}")
        if len(txt) > lim:
            print(D(f"    … (+{len(txt)-lim} chars — usa --json o --full)"))
    print()


def _print_agent_line(a, full, with_result, live=False):
    idx = agent_index_label(a)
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


def _render_journal_section(journal, journal_path, buckets, full):
    """Journal del agente que representa al run: el que está en curso o, si no
    hay ninguno, el último que terminó.

    Ya NO tiene modo 'agente concreto': inspeccionar un agente por id o label
    es `--agent`, que lo busca en TODOS los runs (find_agent_hits) en vez de en
    éste, y con matching por prefijo. El filtro que vivía aquí exigía el
    agentId exacto — imposible de teclear desde una vista que imprime aid[:15].
    """
    rid = journal.get("runId", "?")
    target = None
    label = None

    if buckets["running"]:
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
        # None mientras el progreso se pueda leer; si no, POR QUÉ no hay
        # agentes que listar. Es el mismo criterio que la web: un error de
        # DATOS es un campo, no un status (y desde luego no una lista vacía
        # sin explicación).
        "progressError": progress_error(journal),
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
            for a in sorted(agents, key=agent_order_key)
        ],
        "result": journal.get("result"),
    }


def live_model_to_dict(m, now=None):
    """El modelo de un run VIVO en JSON: el censo que ven las otras dos salidas.

    Existe por PARIDAD. `--active` significa "lo que corre ahora" en la vista
    de terminal y en `--markdown` (ambas van por discover_active/_live_model),
    pero `--json --active` filtraba los journals FINALES por status=='running'
    — o sea, exactamente los runs que NO están vivos: los zombies que murieron
    sin que nadie cerrase su journal. La misma bandera describía dos conjuntos
    distintos según el formato, y el censo por transcripts sólo se veía en dos
    de las tres salidas. Aquí se emite el mismo modelo, con los tres estados
    ('running' / 'silent' / 'done') explícitos por agente.
    """
    now = time.time() if now is None else now
    details = m.get("details") or {}
    done = m.get("done") or {}
    quiet = set(m.get("silent") or [])
    agents = []
    for i, aid in enumerate(m.get("order") or [], 1):
        det = details.get(aid) or {}
        lt = det.get("last_tool")
        state = ("done" if aid in done
                 else "silent" if aid in quiet else "running")
        agents.append({
            "index": i, "agentId": aid, "state": state, "bucket": state,
            "label": det.get("role"), "model": det.get("type"),
            "tokens": det.get("tokens") or 0,
            "toolCalls": det.get("calls") or 0,
            "lastToolName": lt[0] if lt else None,
            "lastToolSummary": lt[1] if lt else None,
            "resultPreview": det.get("result") if aid in done else None,
            "promptPreview": det.get("prompt"),
            # el transcript existe en disco: el agente es real aunque el
            # journal vivo no lo haya visto nunca arrancar
            "hasTranscript": det.get("start_ts") is not None
                             or det.get("end_ts") is not None,
            "activeForS": (int(now - det["start_ts"])
                           if state == "running" and det.get("start_ts")
                           else None),
            "silentForS": det.get("silence_s") if state == "silent" else None,
        })
    return {
        "kind": "workflow-run",
        "runId": m.get("runId"), "workflowName": m.get("name"),
        "status": "running", "live": True,
        "startTime": None, "durationMs": None,
        "agentCount": len(agents),
        "totalTokens": sum(a["tokens"] for a in agents),
        "totalToolCalls": sum(a["toolCalls"] for a in agents),
        "phases": [{"title": t} for t in (m.get("phases") or [])],
        "phaseProgress": [], "logs": [],
        "journalPath": os.path.join(m.get("dir") or "", "journal.jsonl"),
        "lastActivityS": live_activity_age_s(m, now),
        "counts": {"running": len(m.get("running") or []),
                   "silent": len(quiet), "done": len(done)},
        "agents": agents, "result": None,
    }


def subagent_session_to_dict(s, now=None):
    """Una sesión de discover_subagent_sessions() en JSON: PARIDAD con
    live_model_to_dict — mismo criterio de campos explícitos, actividad leída
    SIEMPRE vía live_activity_age_s (nunca s['activity'] a pelo desde fuera).

    's["agents"]' ya sale de discover_subagent_sessions() con la forma final
    (index/agentId/state/label/... , sin tuplas ni objetos internos), así que
    aquí no hace falta reconstruir nada por agente — sólo envolverlo con el
    resumen de la sesión."""
    now = time.time() if now is None else now
    done = s.get("done") or {}
    return {
        "kind": "subagent-session", "cwd": s.get("cwd"),
        "session": s.get("session"), "path": s.get("path"),
        "agentCount": len(s.get("agents") or []),
        "counts": {"running": len(s.get("running") or []),
                   "silent": len(s.get("silent") or []),
                   "done": len(done)},
        "elapsedS": s.get("elapsedS"),
        "lastActivityS": live_activity_age_s(s, now),
        "agents": s.get("agents") or [],
    }


def flat_agent_to_dict(e, now=None):
    """Una entrada de flat_agents() en JSON: mismo criterio que
    live_model_to_dict/agent_hit_to_dict — nombres de campo explícitos, nunca
    la tupla interna 'last_tool' ni un m['activity'] leído a pelo."""
    now = time.time() if now is None else now
    lt = e.get("last_tool")
    act = live_activity_of(e)
    return {
        "kind": e.get("kind"), "unitKind": e.get("unitKind"),
        "unit": e.get("unit"), "agentId": e.get("agentId"),
        "state": e.get("state"), "agentType": e.get("type"),
        "role": e.get("role"), "promptPreview": e.get("prompt"),
        "tokens": e.get("tokens") or 0, "toolCalls": e.get("calls") or 0,
        "lastToolName": lt[0] if lt else None,
        "lastToolSummary": lt[1] if lt else None,
        "startTs": e.get("start_ts"), "endTs": e.get("end_ts"),
        "lastActivityS": (max(0, int(now - act)) if act else None),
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
    for a in sorted(agents, key=agent_order_key):
        idx = agent_index_label(a)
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


def _md_journal_section(journal, journal_path, buckets, full):
    """Igual que _render_journal_section, en markdown (y sin modo 'agente
    concreto', que ahora es `--agent` / find_agent_hits)."""
    rid = journal.get("runId", "?")
    target = None
    label = None
    if buckets["running"]:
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


def render_run_md(journal, journal_path, full=False):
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
    perr = progress_error(journal)
    if perr:
        print(f"\n> ⚠ {perr}")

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

    _md_journal_section(journal, journal_path, buckets, full)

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


# --- búsqueda de UN agente (modo --agent) -----------------------------------
# `--agent <id>` era una promesa incumplida: el comando /workflow-status:agent
# lanza el inspector con `--markdown --agent $ARGUMENTS` y NADA más, pero la
# condición que elige la vista viva no miraba args.agent, así que la petición
# se tiraba EN SILENCIO y salía el workflow activo — una vista que no tiene
# nada que ver con lo que se pidió. Sólo funcionaba añadiendo --run, y aun
# entonces exigía el agentId exacto contra un journal FINAL: el de un run vivo
# no aparecía nunca, y el id que las vistas imprimen va cortado a 15 caracteres.
# Ahora `--agent` es un modo propio: busca en runs vivos e históricos, acepta
# prefijos, y `--run` sólo ACOTA la búsqueda.
def _agent_matches(query, agent_id, label):
    """¿Casa 'query' con este agente?

    - Por id: igual o PREFIJO, sin distinguir mayúsculas. El prefijo no es un
      lujo: las dos vistas vivas imprimen `aid[:15]`, o sea que el id que el
      usuario tiene delante para copiar YA está truncado y un match exacto no
      podía funcionar desde la propia UI.
    - Por label: substring, que es lo que el comando anuncia ("id o substring
      del label").
    """
    if not query:
        return False
    q = query.strip().lower()
    if not q:
        return False
    aid = (agent_id or "").lower()
    if aid and (aid == q or aid.startswith(q)):
        return True
    return q in (label or "").lower()


def _run_matches(query, run_id, name):
    """Mismo criterio que pick_runs para --run: substring de runId o nombre."""
    if not query:
        return True
    return query.lower() in ((run_id or "") + " " + (name or "")).lower()


def _hit(**kw):
    """Un agente encontrado, con la MISMA forma venga de un run vivo o de un
    journal final: quien lo pinta no tiene que saber de dónde salió."""
    base = {"runId": None, "runName": None, "runStatus": None, "live": False,
            "agentId": None, "label": None, "index": None, "state": None,
            "phase": None, "type": None, "tokens": 0, "calls": 0,
            "result": None, "prompt": None, "transcript": None}
    base.update(kw)
    return base


def _live_hits(m, query):
    hits = []
    quiet = set(m.get("silent") or [])
    for i, aid in enumerate(m.get("order") or [], 1):
        det = (m.get("details") or {}).get(aid) or {}
        label = det.get("role")
        if not _agent_matches(query, aid, label):
            continue
        state = ("done" if aid in (m.get("done") or {})
                 else "silent" if aid in quiet else "running")
        tpath = os.path.join(m["dir"], "agent-%s.jsonl" % aid)
        hits.append(_hit(
            runId=m.get("runId"), runName=m.get("name"), runStatus="running",
            live=True, agentId=aid, label=label, index=i, state=state,
            type=det.get("type"), tokens=det.get("tokens") or 0,
            calls=det.get("calls") or 0,
            result=det.get("result") if state == "done" else None,
            prompt=det.get("prompt"),
            transcript=tpath if os.path.exists(tpath) else None))
    return hits


def _final_hits(journal, path, query):
    hits = []
    rid = journal.get("runId")
    for a in agents_of(journal):
        aid = a.get("agentId")
        if not _agent_matches(query, aid, a.get("label")):
            continue
        hits.append(_hit(
            runId=rid, runName=journal.get("workflowName"),
            runStatus=journal.get("status"), live=False, agentId=aid,
            label=a.get("label"), index=a.get("index"), state=a.get("state"),
            phase=a.get("phaseTitle"), type=a.get("model"),
            tokens=a.get("tokens") or 0, calls=a.get("toolCalls") or 0,
            result=a.get("resultPreview"), prompt=a.get("promptPreview"),
            transcript=agent_transcript_path(path, rid, aid)))
    return hits


def _subagent_hits(s, query):
    """Agentes de UNA sesión de discover_subagent_sessions() que casan con
    'query' — extiende --agent a subagentes PUROS (Agent/Task tool, sin
    Workflow). Nunca tienen journal ni journal final: siempre 'live', y su
    'runId'/'runName' pasan a ser el session-id y el cwd de la sesión (mismo
    truco que _run_label ya hace honesto: sin journal no hay 'resultado' de
    texto que enseñar, así que 'result' se deja en None en vez de inventarlo
    con el marcador booleano de done_map)."""
    hits = []
    for a in (s.get("agents") or []):
        aid = a.get("agentId")
        label = a.get("label")
        if not _agent_matches(query, aid, label):
            continue
        tpath = os.path.join(s.get("path") or "", "agent-%s.jsonl" % aid)
        hits.append(_hit(
            runId=s.get("session"), runName=s.get("cwd"), runStatus="running",
            live=True, agentId=aid, label=label, index=a.get("index"),
            state=a.get("state"), type=a.get("agentType"),
            tokens=a.get("tokens") or 0, calls=a.get("toolCalls") or 0,
            result=None, prompt=a.get("promptPreview"),
            transcript=tpath if os.path.exists(tpath) else None))
    return hits


def find_agent_hits(root, query, runs=None, run_filter=None,
                    window_sec=ACTIVE_WINDOW_SEC,
                    silent_sec=AGENT_SILENT_SEC):
    """Todos los agentes que casan con 'query', vivos primero.

    Busca en TRES sitios porque el agente que a uno le interesa mirar suele
    ser justamente el que está corriendo, y ése no está en ningún journal
    final todavía: (1) el censo vivo de runs del Workflow tool, (2) el censo
    vivo de sesiones con subagentes PUROS (Agent/Task tool, sin Workflow) —
    antes invisibles para --agent, que sólo miraba journals de workflow — y
    (3) los journals finales. `run_filter` (el --run del usuario) sólo acota:
    no es obligatorio, y para una sesión de subagentes se compara contra su
    session-id/cwd con el mismo criterio que un runId/nombre.

    Dedup por runId igual que /api/index: si un runId está vivo, su journal
    final —que puede ser el obsoleto de un resume— no vuelve a aportar agentes.
    Las sesiones de subagentes no tienen journal final del que dedupar.
    """
    live = [m for m in discover_active(root, window_sec, silent_sec=silent_sec)
            if _run_matches(run_filter, m.get("runId"), m.get("name"))]
    hits = []
    live_ids = set()
    for m in live:
        live_ids.add(m.get("runId"))
        hits.extend(_live_hits(m, query))
    for s in discover_subagent_sessions(root, window_sec, silent_sec=silent_sec):
        if not _run_matches(run_filter, s.get("session"), s.get("cwd")):
            continue
        hits.extend(_subagent_hits(s, query))
    for j, p in (discover(root) if runs is None else runs):
        if j.get("runId") in live_ids:
            continue
        if not _run_matches(run_filter, j.get("runId"), j.get("workflowName")):
            continue
        hits.extend(_final_hits(j, p, query))
    return hits


def _hit_state_label(hit):
    """Estado del agente con su emoji. En vivo son tres ('running'/'silent'/
    'done', ver live_agent_state); en un journal final se pinta el estado que
    dice el CLI con el emoji de su bucket, sin traducirlo."""
    st = hit.get("state") or "—"
    if hit.get("live"):
        return {"running": "▶ en curso", "silent": "💤 sin noticias",
                "done": "✅ terminado"}.get(st, st)
    key = bucket_of(st)
    for k, _lbl, emoji, _members in BUCKETS:
        if k == key:
            return f"{emoji} {st}"
    return st


def _run_label(run_id, name):
    """'<runId> · <nombre>', o sólo el runId cuando no hay nombre de verdad.

    Misma honestidad que _name_fields() en la web: el inspector rellena el
    nombre de un run sin título con su propio runId, y pintarlo entonces lo
    imprimiría dos veces disfrazado de nombre.
    """
    rid = run_id or "?"
    return f"{rid} · {name}" if name and name != rid else rid


def _hit_run_label(hit):
    return _run_label(hit.get("runId"), hit.get("runName"))


# Topes de los mensajes de desambiguación: una lista de 200 líneas dentro de
# una respuesta de chat no ayuda a acotar, sólo tapa la pregunta.
MAX_CANDIDATES_LISTED = 25
MAX_AGENT_IDS_LISTED = 12


def _no_agent_match_lines(query, run_filter, hits_runs, markdown):
    """Mensaje de 'no hay coincidencia' con lo que hace falta para acertar a la
    siguiente. Nunca sale con código != 0: el comando encadena los tres
    lanzadores de Python con `||`, así que un exit code de error re-ejecutaría
    el script entero con el siguiente intérprete."""
    code = "`" if markdown else "'"
    out = [f"No hay ningún agente que case con {code}{query}{code}."]
    if run_filter is not None and not hits_runs:
        out.append(f"Tampoco hay ningún run que case con "
                   f"{code}{run_filter}{code} (prueba `--list`).")
        return out
    out.append("El id puede ir abreviado —basta el principio, que es lo que "
               "imprimen las vistas— o ser un trozo del label.")
    if run_filter is not None and hits_runs:
        out.append("Agentes en los runs que casan con "
                   f"{code}{run_filter}{code}:")
        for rid, name, ids in hits_runs:
            shown = ids[:MAX_AGENT_IDS_LISTED]
            extra = ("" if len(ids) == len(shown)
                     else f" … (+{len(ids)-len(shown)} más)")
            out.append(f"  - {_run_label(rid, name)}: "
                       + ((", ".join(shown) + extra) if ids else "sin agentes"))
    else:
        out.append("Acota con `--run <id|nombre>` o mira `--list` para ver "
                   "qué runs hay en disco.")
    return out


def _agents_of_matching_runs(root, run_filter, window_sec):
    """[(runId, nombre, [agentIds])] de los runs que casan con --run. Sólo se
    calcula para el mensaje de error: si el usuario acotó a un run, lo útil es
    enseñarle los ids que ese run SÍ tiene."""
    out = []
    live_ids = set()
    for m in discover_active(root, window_sec):
        if _run_matches(run_filter, m.get("runId"), m.get("name")):
            live_ids.add(m.get("runId"))
            out.append((m.get("runId"), m.get("name"), list(m.get("order") or [])))
    for j, _p in discover(root):
        rid = j.get("runId")
        if rid in live_ids:
            continue
        if _run_matches(run_filter, rid, j.get("workflowName")):
            out.append((rid, j.get("workflowName"),
                        [a.get("agentId") for a in agents_of(j)]))
    return out


def print_agent_candidates_text(query, hits):
    shown = hits[:MAX_CANDIDATES_LISTED]
    print(f"\n{len(hits)} agentes casan con '{query}'. "
          f"Acota con --run <id> o con un id más largo:\n")
    for h in shown:
        print(f"  {h['agentId']}   {_hit_state_label(h):<16} "
              f"{'vivo' if h['live'] else 'histórico':<10} "
              f"{_hit_run_label(h)}"
              + (f"   [{h['label']}]" if h.get("label") else ""))
    if len(hits) > len(shown):
        print(f"  … (+{len(hits)-len(shown)} más)")
    print()


def print_agent_candidates_md(query, hits):
    shown = hits[:MAX_CANDIDATES_LISTED]
    print(f"## 🔎 {len(hits)} agentes casan con `{query}`\n")
    print("Acota con `--run <id>` o con un id más largo.\n")
    print("| agentId | estado | run | label |")
    print("|---------|--------|-----|-------|")
    for h in shown:
        print(f"| `{h['agentId']}` | {_hit_state_label(h)} | "
              f"{_td_clean(_hit_run_label(h), 50)} | "
              f"{_td_clean(h.get('label') or '—', 40)} |")
    if len(hits) > len(shown):
        print(f"\n_… y {len(hits)-len(shown)} más._")
    print()


def _hit_summary(hit, full=False):
    """(summary, error) del transcript del agente. error != None cuando no hay
    nada que enseñar, con el motivo ya redactado."""
    tpath = hit.get("transcript")
    if not tpath:
        return None, f"sin transcript en disco para {hit.get('agentId')}"
    summary = summarize_agent_transcript(tpath, full)
    if summary is None:
        return None, f"sin transcript en disco para {hit.get('agentId')}"
    if "__error__" in summary:
        return None, f"error leyendo el transcript: {summary['__error__']}"
    return summary, None


def print_agent_text(hit, full=False):
    print(H("\n" + "═" * 96))
    print(H(f"AGENTE  {hit.get('agentId')}   [{_hit_state_label(hit)}]"))
    print(H("═" * 96))
    print(f"  run          {_hit_run_label(hit)}   "
          f"[{'▶ VIVO' if hit['live'] else STATUS_EMOJI.get(hit.get('runStatus'), hit.get('runStatus') or '—')}]")
    print(f"  agente       [{hit.get('index','?')}] {hit.get('label') or '—'}"
          + (f"   (fase: {hit['phase']})" if hit.get("phase") else ""))
    print(f"  carga        {hit.get('calls', 0)} tool-calls (journal) · "
          f"{fmt_tokens(hit.get('tokens'))} tokens")
    print(f"  transcript   {D(hit.get('transcript') or '—')}")
    if hit.get("prompt"):
        print(f"  {D('tarea asignada:')} {trunc(hit['prompt'], 200, full)}")
    if hit.get("result"):
        print(f"  {D('resultado:')} {trunc(hit['result'], 220, full)}")

    summary, err = _hit_summary(hit, full)
    if err:
        print(D(f"\n  ({err})"))
        print()
        return
    tools = summary["tools"]
    print(f"\n  {D('tipo:')} {summary.get('agent_type') or '—'}"
          f"   {D('tool-calls en transcript:')} {len(tools)}"
          f"   {D('out-tokens:')} {fmt_tokens(summary['out_tokens'])}")
    if tools:
        print(H("  traza de acciones:"))
        shown = tools if full else tools[:25]
        for i, (name, arg) in enumerate(shown, 1):
            print(f"    {i:>2}. {name}  {D(arg)}")
        if len(tools) > len(shown):
            print(D(f"    … (+{len(tools)-len(shown)} más — usa --full)"))
    if summary["last_text"]:
        print(H("  último texto del agente:"))
        for ln in trunc(summary["last_text"], 6000 if full else 600,
                        full).split(" ⏎ "):
            print(f"    {ln}")
    print()


def print_agent_md(hit, full=False):
    print(f"## 📓 Agente `{hit.get('agentId')}` — {_hit_state_label(hit)}\n")
    print(f"- **run**: `{hit.get('runId')}`"
          + (f" · {hit['runName']}" if hit.get("runName")
             and hit["runName"] != hit.get("runId") else "")
          + f"  ·  {'▶ VIVO' if hit['live'] else STATUS_EMOJI.get(hit.get('runStatus'), hit.get('runStatus') or '—')}")
    print(f"- **agente**: [{hit.get('index','?')}] "
          f"{('`' + hit['label'] + '`') if hit.get('label') else '(sin label)'}"
          + (f"  ·  fase: {hit['phase']}" if hit.get("phase") else ""))
    print(f"- **carga (journal)**: {hit.get('calls', 0)} tool-calls  ·  "
          f"{fmt_tokens(hit.get('tokens'))} tokens")
    print(f"- **transcript**: `{hit.get('transcript') or '—'}`")
    if hit.get("prompt"):
        print(f"\n**Tarea asignada:** {md_inline(hit['prompt'], full, 260)}")
    if hit.get("result"):
        print(f"\n**Resultado:** {md_inline(hit['result'], full, 260)}")

    summary, err = _hit_summary(hit, full)
    if err:
        print(f"\n_({err})_\n")
        return
    tools = summary["tools"]
    print(f"\n_tipo: {summary.get('agent_type') or '—'} · "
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
        for ln in trunc(summary["last_text"], 6000 if full else 700,
                        full).split(" ⏎ "):
            print(f"> {ln}")
    print()


def agent_hit_to_dict(hit, full=False):
    """PARIDAD: --agent también existe en --json. Antes `--json --agent X`
    imprimía el índice completo de runs, ignorando el --agent igual que la
    salida de texto."""
    d = dict(hit)
    summary, err = _hit_summary(hit, full)
    d["transcriptError"] = err
    d["agentType"] = summary.get("agent_type") if summary else None
    d["outTokens"] = summary.get("out_tokens") if summary else None
    d["tools"] = ([{"name": n, "arg": a} for n, a in summary["tools"]]
                  if summary else [])
    d["lastText"] = (trunc(summary["last_text"], 6000, full)
                     if summary and summary.get("last_text") else None)
    return d


# --- selección de runs ------------------------------------------------------
# --------------------------------------------------------------------------
# CUARTA FUENTE: el TRABAJO en disco (--work)
#
# Las otras tres fuentes leen lo que los agentes escriben SOBRE SÍ MISMOS
# (journal, transcript, .output). Todas comparten el mismo punto ciego: cuando
# un agente calla, el disco no distingue «pensando» de «muerto» — y el
# `.output` de una tarea terminada se TRUNCA A 0 BYTES, así que «vacío y
# viejo» y «corriendo en silencio» se leen exactamente igual.
#
# El trabajo no miente: mientras algo vivo trabaja, los ficheros del working
# tree se escriben cada pocos segundos. Esta vista pregunta a git qué hay sin
# commitear, mira el mtime de cada fichero y da UN veredicto sobre el más
# reciente. Es la única de las cuatro fuentes que no depende del layout
# empírico de ~/.claude/projects.
# --------------------------------------------------------------------------

WORK_IDLE_WARN_SEC = 120  # silencio a partir del cual el árbol está parado
GIT_TIMEOUT_SEC = 20


def _unquote_git_path(p):
    """Ruta tal y como la imprime git -> ruta de verdad.

    Con `core.quotePath` (el default) git entrecomilla la ruta en cuanto lleva
    espacios o bytes no ASCII y escapa `"` y `\\`. Se deshacen esos dos
    escapes y nada más: los escapes octales de un nombre no-UTF8 se dejan tal
    cual —una ruta rara pintada literal es un mal menor frente a un decode que
    puede reventar— y el mtime de esa entrada saldrá como «no se sabe».
    """
    if len(p) >= 2 and p.startswith('"') and p.endswith('"'):
        p = p[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    return p


def parse_git_status_lines(lines):
    """Líneas de `git status --porcelain=v1` -> [{status, path}].

    El formato es `XY <ruta>`, con X e Y significativos incluso cuando son
    espacios (` M` = modificado sin añadir al índice, `??` = sin trackear), y
    un rename llega como `R  origen -> destino`. Del rename nos quedamos con
    el DESTINO: es el fichero que existe en disco y cuyo mtime vamos a mirar.
    Una línea corta o vacía cuesta esa línea, nunca el listado.
    """
    out = []
    for raw in lines or []:
        if not isinstance(raw, str) or len(raw) < 4:
            continue
        status = raw[:2].strip() or "?"
        path = raw[3:]
        if " -> " in path:                    # rename/copy: XY origen -> destino
            path = path.split(" -> ", 1)[1]
        path = _unquote_git_path(path).strip()
        if not path:
            continue
        out.append({"status": status, "path": path})
    return out


def _git_status_entries(directory):
    """[{status, path}] del working tree, o None si no se pudo preguntar.

    None NO es «árbol limpio»: es «no lo sé» (git no está en el PATH, el
    directorio no es un repo, el comando tardó demasiado). Los dos casos se
    pintan distinto a propósito — ver collect_work().
    """
    try:
        proc = subprocess.run(
            ["git", "status", "--porcelain=v1", "--untracked-files=all"],
            cwd=directory, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=GIT_TIMEOUT_SEC)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return parse_git_status_lines((proc.stdout or "").splitlines())


def collect_work(directory=None, idle_warn=WORK_IDLE_WARN_SEC, now=None):
    """Estado del trabajo sin commitear de un árbol -> modelo con veredicto.

    {dir, error, files[{status, path, mtime, ageS}], newest, idleS, verdict}

    Cuatro veredictos, y la diferencia entre dos de ellos es el sentido de
    toda la vista:
      - `clean`    — git contestó y no hay nada sin commitear.
      - `working`  — el fichero más reciente se escribió hace < idle_warn.
      - `stalled`  — hay trabajo pero nadie lo toca desde hace más: quien lo
                     estuviera escribiendo ha terminado o está muerto.
      - `unknown`  — no hubo respuesta de git, o hay ficheros pero ninguno con
                     reloj legible. Nunca se degrada a `clean`: «árbol limpio»
                     cuando en realidad no se pudo mirar es exactamente la
                     mentira que este monitor existe para no contar.
    """
    now = time.time() if now is None else now
    directory = os.path.abspath(directory or os.getcwd())
    entries = _git_status_entries(directory)
    if entries is None:
        return {"dir": directory, "files": [], "newest": None, "idleS": None,
                "verdict": "unknown",
                "error": "git no contestó (¿no está en el PATH, o el "
                         "directorio no es un repo?)"}
    files = []
    for e in entries:
        try:
            mtime = os.stat(os.path.join(directory, e["path"])).st_mtime
        except (OSError, ValueError):
            mtime = None                      # borrado, o ruta ilegible
        files.append({"status": e["status"], "path": e["path"],
                      "mtime": mtime,
                      "ageS": None if mtime is None else max(0.0, now - mtime)})
    # Orden: lo escrito más recientemente arriba; sin reloj, al final.
    files.sort(key=lambda f: (f["mtime"] is not None, f["mtime"] or 0),
               reverse=True)
    clocks = [f["mtime"] for f in files if f["mtime"] is not None]
    newest = max(clocks) if clocks else None
    if not files:
        verdict, idle = "clean", None
    elif newest is None:
        verdict, idle = "unknown", None
    else:
        idle = max(0.0, now - newest)
        verdict = "working" if idle <= idle_warn else "stalled"
    return {"dir": directory, "files": files, "newest": newest, "idleS": idle,
            "verdict": verdict, "error": None}


_WORK_VERDICT_LINE = {
    "clean": "árbol limpio — no hay nada en vuelo",
    "working": "trabajando",
    "stalled": "NADIE ha escrito nada",
    "unknown": "sin reloj legible — no se puede decir si algo sigue vivo",
}

WORK_STALLED_NOTE = ("quien estuviera escribiendo ha terminado o está muerto")
WORK_FILES_LISTED = 40


def _work_status_label(status):
    return "nuevo" if status == "??" else status.lower()


def work_to_dict(w):
    """Modelo -> JSON. `kind` distingue esta entrada de las otras fuentes."""
    return {
        "kind": "work",
        "dir": w.get("dir"),
        "error": w.get("error"),
        "verdict": w.get("verdict"),
        "idleS": None if w.get("idleS") is None else round(w["idleS"], 1),
        "files": [{"status": f["status"], "path": f["path"],
                   "ageS": None if f["ageS"] is None else round(f["ageS"], 1)}
                  for f in w.get("files") or []],
    }


def _work_verdict_text(w):
    """La línea que resume el veredicto, compartida por markdown y terminal."""
    v = w.get("verdict")
    head = _WORK_VERDICT_LINE.get(v, v or "—")
    if v == "working":
        return f"{head} — última escritura {_fmt_ago(w.get('idleS'))}"
    if v == "stalled":
        return (f"{head} desde {_fmt_ago(w.get('idleS'))}: "
                f"{WORK_STALLED_NOTE}")
    if v == "unknown" and w.get("error"):
        return w["error"]
    return head


def print_work_md(w):
    print(f"## 🛠️ Trabajo sin commitear — `{w.get('dir')}`\n")
    files = w.get("files") or []
    if files:
        print("| | fichero | última escritura |")
        print("|---|---|---|")
        for f in files[:WORK_FILES_LISTED]:
            print(f"| {_work_status_label(f['status'])} | "
                  f"`{_td_clean(f['path'], 70)}` | {_fmt_ago(f['ageS'])} |")
        if len(files) > WORK_FILES_LISTED:
            print(f"| … | _y {len(files) - WORK_FILES_LISTED} más_ | |")
        print()
    print(f"**{_work_verdict_text(w)}**")


def print_work_text(w):
    print(H(f"TRABAJO SIN COMMITEAR — {w.get('dir')}"))
    for f in (w.get("files") or [])[:WORK_FILES_LISTED]:
        print(f"  {_work_status_label(f['status']):<5} "
              f"{cell(f['path'], 60):<60} {_fmt_ago(f['ageS']):>14}")
    files = w.get("files") or []
    if len(files) > WORK_FILES_LISTED:
        print(D(f"  … y {len(files) - WORK_FILES_LISTED} más"))
    print()
    print(f"  {_work_verdict_text(w)}")


# --------------------------------------------------------------------------
# --file: un transcript LEÍDO DONDE ESTÁ
#
# --agent busca por id dentro del layout de ~/.claude/projects. Este modo es
# para cuando lo que tienes es la RUTA — te la dio otra vista, la encontraste
# a mano, está en un árbol ajeno — y no quieres inventarte un id ni montar un
# árbol falso alrededor para poder mirarla.
# --------------------------------------------------------------------------

TRANSCRIPT_TAIL_DEFAULT = 24
RAW_TAIL_CHARS = 1200
EXCHANGE_TEXT_CHARS = 200

TRUNCATED_OUTPUT_NOTE = (
    "0 bytes. Eso NO significa «no hizo nada»: el `.output` de un subagente o "
    "una tarea se trunca a 0 al terminar, así que «vacío y viejo» y "
    "«corriendo en silencio» se leen igual desde aquí — para saber si sigue "
    "vivo mira el trabajo en disco (`--work`)")


def _record_exchanges(rec, full=False):
    """Un registro del .jsonl -> lista de intercambios legibles.

    Tres tipos y su marca: 💬 texto del agente, → llamada a tool, ← su
    resultado. Cualquier otra cosa se ignora en silencio: estos ficheros los
    escribe otro programa y no tienen esquema garantizado.
    """
    if not isinstance(rec, dict):
        return []
    msg = rec.get("message")
    if not isinstance(msg, dict):
        return []
    content = msg.get("content")
    if isinstance(content, str):
        content = [{"type": "text", "text": content}]
    if not isinstance(content, list):
        return []
    out = []
    for part in content:
        if not isinstance(part, dict):
            continue
        kind = part.get("type")
        if kind == "text":
            text = part.get("text")
            if isinstance(text, str) and text.strip():
                out.append({"kind": "text", "tool": None,
                            "text": trunc(" ".join(text.split()),
                                          EXCHANGE_TEXT_CHARS, full)})
        elif kind == "tool_use":
            name = part.get("name")
            out.append({"kind": "tool",
                        "tool": name if isinstance(name, str) else "?",
                        "text": _tool_arg_summary(part.get("input"))})
        elif kind == "tool_result":
            body = part.get("content")
            if isinstance(body, list):
                body = " ".join(p.get("text", "") for p in body
                                if isinstance(p, dict))
            if not isinstance(body, str):
                body = json.dumps(body, ensure_ascii=False, default=str)
            out.append({"kind": "result", "tool": None,
                        "text": trunc(" ".join(body.split()),
                                      EXCHANGE_TEXT_CHARS, full)})
    return out


def render_transcript_file(path, tail=TRANSCRIPT_TAIL_DEFAULT, full=False):
    """Cualquier .jsonl/.output -> {exchanges, note, rawTail, error, …}.

    Tres desenlaces posibles, y los tres son información:
      - parsea → los últimos `tail` intercambios (`total` dice cuántos había).
      - 0 bytes → una NOTA que explica por qué (ver TRUNCATED_OUTPUT_NOTE); una
        lista vacía a secas se lee como «no hizo nada», que es un hecho que
        aquí nadie sabe.
      - no parsea como JSONL → su cola en crudo, que es justo lo que se quería
        mirar (un `.output` de shell no es un transcript).
    """
    out = {"kind": "transcript-file", "path": path, "bytes": None,
           "lines": 0, "total": 0, "exchanges": [], "note": None,
           "rawTail": None, "error": None}
    try:
        out["bytes"] = os.stat(path).st_size
    except (OSError, ValueError):
        out["bytes"] = None
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            data = fh.read()
    except (OSError, ValueError) as exc:
        out["error"] = f"no se pudo leer `{path}`: {exc}"
        return out
    if out["bytes"] is None:
        out["bytes"] = len(data)
    lines = [ln for ln in data.splitlines() if ln.strip()]
    out["lines"] = len(lines)
    exchanges = []
    for ln in lines:
        try:
            rec = json.loads(ln)
        except (json.JSONDecodeError, ValueError):
            continue
        try:
            exchanges.extend(_record_exchanges(rec, full))
        except (TypeError, AttributeError):
            continue          # un registro raro cuesta un registro
    out["total"] = len(exchanges)
    if exchanges:
        out["exchanges"] = exchanges[-tail:] if tail and tail > 0 else exchanges
    elif not out["bytes"]:
        out["note"] = TRUNCATED_OUTPUT_NOTE
    else:
        out["rawTail"] = data[-RAW_TAIL_CHARS:]
    return out


_EXCHANGE_MARK = {"text": "💬", "tool": "→", "result": "←"}


def _exchange_line(e):
    mark = _EXCHANGE_MARK.get(e.get("kind"), "·")
    if e.get("kind") == "tool":
        return f"{mark} {e.get('tool')}: {e.get('text')}"
    return f"{mark} {e.get('text')}"


def transcript_file_to_dict(r):
    return r          # el modelo YA es el payload: un solo dueño del formato


def _transcript_head_lines(r):
    """Cabecera común a markdown y terminal: qué fichero y cuánto hay."""
    head = [f"fichero: {r.get('path')}"]
    if r.get("bytes") is not None:
        shown = len(r.get("exchanges") or [])
        total = r.get("total") or 0
        extra = f" · intercambios: {total}" if total else ""
        if total and shown < total:
            extra += f" (últimos {shown})"
        head.append(f"{fmt_size(r['bytes'])} · líneas: {r.get('lines')}{extra}")
    return head


def print_transcript_file_md(r):
    print(f"## 📄 Transcript — `{os.path.basename(r.get('path') or '')}`\n")
    for ln in _transcript_head_lines(r):
        print(f"- {ln}")
    print()
    if r.get("error"):
        print(f"⚠️ {r['error']}")
        return
    if r.get("note"):
        print(f"⚠️ {r['note']}.")
        return
    if r.get("rawTail") is not None:
        print("No hay ningún intercambio JSON que enseñar; cola en crudo:\n")
        print("```text")
        print(r["rawTail"])
        print("```")
        return
    print("```text")
    for e in r.get("exchanges") or []:
        print(_exchange_line(e))
    print("```")


def print_transcript_file_text(r):
    print(H(f"TRANSCRIPT — {r.get('path')}"))
    for ln in _transcript_head_lines(r)[1:]:
        print(D(f"  {ln}"))
    if r.get("error"):
        print(f"  {r['error']}")
        return
    if r.get("note"):
        print(f"  {r['note']}.")
        return
    if r.get("rawTail") is not None:
        print(D("  (sin intercambios JSON; cola en crudo)"))
        print(r["rawTail"])
        return
    for e in r.get("exchanges") or []:
        print(f"  {_exchange_line(e)}")


# --------------------------------------------------------------------------
# --chat: resumir una SESIÓN sin volcarla entera
#
# El `.jsonl` de una sesión pesa megas y no cabe en un contexto. Para saber
# CUÁL es hacen falta cuatro cosas: cuánto abarca, con qué se pidió, cómo
# acabó y cuánto se habló. El caso real que lo motiva es de este repo: una
# sesión que entró en un worktree se archiva bajo el slug de ESE cwd y
# desaparece del `--resume` del proyecto principal — el fichero se encuentra,
# pero no se sabe cuál es sin abrirlo.
# --------------------------------------------------------------------------

CHAT_TAIL_DEFAULT = 6
CHAT_FIRST_CHARS = 800
CHAT_MSG_CHARS = 500

# Un `type: user` no significa «lo escribió una persona»: el CLI mete por ahí
# los tool_result, la expansión de los slash commands y sus recordatorios.
# Enseñar el primero literal es enseñar fontanería en vez de la petición.
_CHAT_MACHINE_PREFIXES = ("<command-name>", "<command-message>",
                          "<local-command-stdout>", "<system-reminder>",
                          "<user-prompt-submit-hook>", "↩ tool_result",
                          "Caveat: The messages below were generated")


def _chat_text_of(content):
    """`content` (string o lista de bloques) -> una línea legible.

    Los bloques que no son texto se RESUMEN, no se vuelcan: una llamada a tool
    como `⛭ Bash(...)` dice lo que hizo el turno sin arrastrar su input entero.
    """
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = []
    for b in content:
        if isinstance(b, str):
            parts.append(b)
        elif not isinstance(b, dict):
            continue
        elif b.get("type") == "text" and isinstance(b.get("text"), str):
            parts.append(b["text"])
        elif b.get("type") == "tool_use":
            name = b.get("name") if isinstance(b.get("name"), str) else "?"
            parts.append(f"⛭ {name}({_tool_arg_summary(b.get('input'))})")
        elif b.get("type") == "tool_result":
            parts.append("↩ tool_result")
        elif b.get("type") == "thinking":
            parts.append("💭 …")
    return " ".join(p for p in parts if p)


def _looks_machine_written(text):
    t = (text or "").lstrip()
    return any(t.startswith(p) for p in _CHAT_MACHINE_PREFIXES)


def summarize_chat_file(path, tail=CHAT_TAIL_DEFAULT, full=False):
    """Un `.jsonl` de sesión -> {firstTs, lastTs, firstUser, tail, …}.

    `firstUser` es el primer mensaje de usuario que PARECE escrito por una
    persona; si no lo parece ninguno se cae al primero a secas — «no hay
    mensaje humano» sería una conclusión, y aquí sólo se reparten datos.
    """
    out = {"kind": "chat-file", "path": path, "lines": 0, "messages": 0,
           "firstTs": None, "lastTs": None, "firstUser": None, "tail": [],
           "error": None}
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            data = fh.read()
    except (OSError, ValueError) as exc:
        out["error"] = f"no se pudo leer `{path}`: {exc}"
        return out
    lines = [ln for ln in data.splitlines() if ln.strip()]
    out["lines"] = len(lines)
    msgs = []
    for ln in lines:
        try:
            rec = json.loads(ln)
        except (json.JSONDecodeError, ValueError):
            continue
        if not isinstance(rec, dict):
            continue
        ts = rec.get("timestamp")
        if isinstance(ts, str) and ts:
            if out["firstTs"] is None:
                out["firstTs"] = ts
            out["lastTs"] = ts
        if rec.get("type") not in ("user", "assistant"):
            continue
        msg = rec.get("message")
        role = rec.get("type")
        content = None
        if isinstance(msg, dict):
            role = msg.get("role") if isinstance(msg.get("role"), str) else role
            content = msg.get("content")
        try:
            text = " ".join(_chat_text_of(content).split())
        except (TypeError, AttributeError):
            continue
        if not text:
            continue
        msgs.append({"role": role, "ts": ts if isinstance(ts, str) else None,
                     "text": text})
    out["messages"] = len(msgs)
    users = [m for m in msgs if m["role"] == "user"]
    human = next((m for m in users if not _looks_machine_written(m["text"])),
                 None)
    first = human or (users[0] if users else None)
    if first:
        out["firstUser"] = trunc(first["text"], CHAT_FIRST_CHARS, full)
    picked = msgs[-tail:] if tail and tail > 0 else msgs
    out["tail"] = [{"role": m["role"], "ts": m["ts"],
                    "text": trunc(m["text"], CHAT_MSG_CHARS, full)}
                   for m in picked]
    return out


def chat_file_to_dict(s):
    return s          # el modelo YA es el payload (un solo dueño del formato)


def print_chat_file_md(s):
    print(f"## 💬 Sesión — `{os.path.basename(s.get('path') or '')}`\n")
    if s.get("error"):
        print(f"⚠️ {s['error']}")
        return
    print(f"- líneas: {s.get('lines')} · mensajes (user+assistant): "
          f"{s.get('messages')}")
    print(f"- span: `{s.get('firstTs') or '—'}` → `{s.get('lastTs') or '—'}`\n")
    print("### Primer mensaje del usuario\n")
    print(f"> {(s.get('firstUser') or '—')}\n")
    print(f"### Últimos {len(s.get('tail') or [])} mensajes\n")
    for m in s.get("tail") or []:
        print(f"**[{m['role']}]** {m.get('ts') or ''}  ")
        print(f"{_td_clean(m['text'], CHAT_MSG_CHARS)}\n")


def print_chat_file_text(s):
    print(H(f"SESIÓN — {s.get('path')}"))
    if s.get("error"):
        print(f"  {s['error']}")
        return
    print(D(f"  líneas: {s.get('lines')} · mensajes: {s.get('messages')}"))
    print(D(f"  span: {s.get('firstTs') or '—'} → {s.get('lastTs') or '—'}"))
    print()
    print(H("  PRIMER MENSAJE DEL USUARIO"))
    print(f"  {s.get('firstUser') or '—'}")
    print()
    print(H(f"  ÚLTIMOS {len(s.get('tail') or [])} MENSAJES"))
    for m in s.get("tail") or []:
        print(f"  [{m['role']}] {m.get('ts') or ''}")
        print(f"  {m['text']}")


# --------------------------------------------------------------------------
# --recover: rescatar lo que un workflow YA produjo
#
# Un run que muere a medias (límite de sesión, kill, la sesión cambia de cwd y
# congela el journal) pierde sólo las fases que no llegaron a ejecutarse: cada
# agente que terminó ya escribió su valor de retorno. Repetir la investigación
# cara porque el run no llegó al final es tirar trabajo que está en disco.
#
# El journal REAL sólo trae `type`/`key`/`agentId`/`result` — ni label ni
# fase. El nombre honesto de un agente es lo que se le PIDIÓ, y eso está en su
# transcript hermano; cuando no hay transcript, el label es None y se pinta
# como tal. Inventarlo sería peor que no darlo.
# --------------------------------------------------------------------------

RECOVERY_LABEL_CHARS = 120
SCHEMA_SAMPLE_CHARS = 600


def _journal_events(path):
    """(eventos, error). Una línea partida cuesta esa línea, no el fichero:
    estos journals se leen MIENTRAS otro proceso los escribe."""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            data = fh.read()
    except (OSError, ValueError) as exc:
        return [], f"no se pudo leer `{path}`: {exc}"
    events = []
    for ln in data.splitlines():
        if not ln.strip():
            continue
        try:
            events.append(json.loads(ln))
        except (json.JSONDecodeError, ValueError):
            continue
    return events, None


def _recovery_label(journal_path, agent_id):
    """Lo que se le pidió a ese agente, leído de su transcript hermano.

    None cuando no hay transcript legible — el journal no guarda labels y
    ponerle el agentId de nombre sería pintarlo dos veces.
    """
    if not isinstance(agent_id, str) or not agent_id:
        return None
    cand = os.path.join(os.path.dirname(journal_path), f"agent-{agent_id}.jsonl")
    det = summarize_agent_transcript(cand)
    if not isinstance(det, dict):
        return None
    prompt = det.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        return None
    return trunc(" ".join(prompt.split()), RECOVERY_LABEL_CHARS)


def recover_journal(path, full=False):
    """journal.jsonl -> {results: [{agentId, label, value}], events, error}."""
    events, error = _journal_events(path)
    out = {"kind": "journal-recovery", "path": path, "events": len(events),
           "results": [], "error": error}
    if error:
        return out
    for ev in events:
        if not isinstance(ev, dict) or ev.get("type") != "result":
            continue
        if "result" not in ev:
            continue
        aid = ev.get("agentId")
        out["results"].append({
            "agentId": aid if isinstance(aid, str) else None,
            "label": _recovery_label(path, aid),
            "value": ev.get("result"),
        })
    return out


def journal_schema(path):
    """Las FORMAS de los eventos de un journal: tipo, cuántos, qué claves.

    Existe porque el formato de estos ficheros no es un contrato público:
    cuando cambie, esta vista lo dice sin tener que leerlo a mano.
    """
    events, error = _journal_events(path)
    out = {"kind": "journal-schema", "path": path, "events": len(events),
           "types": [], "error": error}
    if error:
        return out
    by = collections.OrderedDict()
    for ev in events:
        if isinstance(ev, dict):
            etype = ev.get("type") or ev.get("kind") or ev.get("event")
            keys = list(ev.keys())
        else:
            etype, keys = None, []
        etype = etype if isinstance(etype, str) else "(sin tipo)"
        slot = by.setdefault(etype, {"type": etype, "count": 0, "keys": [],
                                     "sample": None})
        slot["count"] += 1
        for k in keys:
            if isinstance(k, str) and k not in slot["keys"]:
                slot["keys"].append(k)
        if slot["sample"] is None:
            slot["sample"] = trunc(
                json.dumps(ev, ensure_ascii=False, default=str),
                SCHEMA_SAMPLE_CHARS)
    out["types"] = list(by.values())
    return out


def _recovery_value_block(value):
    try:
        return json.dumps(value, ensure_ascii=False, indent=2, default=str)
    except (TypeError, ValueError):
        return str(value)


def recovery_markdown(r):
    """El digest en Markdown — lo mismo que se imprime y lo que va a --out,
    UN solo dueño del formato para que no puedan divergir."""
    lines = ["# Resultados rescatados del journal", "",
             f"Journal: `{r.get('path')}`", ""]
    if r.get("error"):
        lines += [f"⚠️ {r['error']}", ""]
        return "\n".join(lines)
    results = r.get("results") or []
    lines += [f"{len(results)} resultado(s) de agente rescatados de "
              f"{r.get('events')} eventos.", ""]
    if not results:
        lines += ["_Ningún agente había emitido `result` todavía: este run "
                  "murió antes de que nada terminase._", ""]
    for res in results:
        head = res.get("label") or "(sin label en el journal)"
        lines += [f"## `{res.get('agentId') or '—'}` — {head}", "",
                  "```json", _recovery_value_block(res.get("value")), "```",
                  ""]
    return "\n".join(lines)


def print_recovery_md(r):
    print(recovery_markdown(r))


def print_recovery_text(r):
    print(H(f"RESCATE DEL JOURNAL — {r.get('path')}"))
    if r.get("error"):
        print(f"  {r['error']}")
        return
    results = r.get("results") or []
    print(D(f"  {len(results)} resultado(s) de {r.get('events')} eventos"))
    for res in results:
        print()
        print(H(f"  {res.get('agentId') or '—'} — "
                f"{res.get('label') or '(sin label)'}"))
        print(_recovery_value_block(res.get("value")))


def print_schema_md(s):
    print(f"## 🔬 Formas de los eventos — `{s.get('path')}`\n")
    if s.get("error"):
        print(f"⚠️ {s['error']}")
        return
    print(f"{s.get('events')} eventos, {len(s.get('types') or [])} tipos "
          "distintos.\n")
    for t in s.get("types") or []:
        print(f"### `{t['type']}` ({t['count']})\n")
        print(f"- claves: {', '.join(f'`{k}`' for k in t['keys']) or '—'}")
        print(f"- ejemplo: `{_td_clean(t['sample'] or '', SCHEMA_SAMPLE_CHARS)}`\n")


def print_schema_text(s):
    print(H(f"FORMAS DE LOS EVENTOS — {s.get('path')}"))
    if s.get("error"):
        print(f"  {s['error']}")
        return
    print(D(f"  {s.get('events')} eventos, {len(s.get('types') or [])} tipos"))
    for t in s.get("types") or []:
        print()
        print(H(f"  == {t['type']}  ({t['count']})"))
        print(f"     claves: {', '.join(t['keys']) or '—'}")
        print(f"     ejemplo: {t['sample'] or '—'}")


def write_recovery_digest(r, dest):
    """Escribe el digest donde el usuario diga -> (ok, mensaje).

    Es la ÚNICA escritura de todo el inspector, y sólo a una ruta que pide
    quien lo llama. Un fallo se cuenta, no se lanza: el comando encadena los
    tres lanzadores de Python con `||` y un exit != 0 lo re-ejecutaría entero.
    """
    body = recovery_markdown(r)
    try:
        with open(dest, "w", encoding="utf-8", errors="replace") as fh:
            fh.write(body)
    except (OSError, ValueError) as exc:
        return False, f"no se pudo escribir `{dest}`: {exc}"
    return True, (f"{len(r.get('results') or [])} resultado(s) "
                  f"({len(body)} bytes) → `{dest}`")


# --------------------------------------------------------------------------
# --exchanges: la CONVERSACIÓN de un run entero
#
# --agent enseña un agente completo; --active, la última acción de cada uno.
# Falta la vista de en medio: lo que se están diciendo TODOS los agentes de un
# run, entrelazado por tiempo — cómo se sigue un fan-out mientras trabaja, sin
# abrir cinco transcripts a mano.
#
# El orden es el RELOJ de los registros, nunca el del directorio: los ficheros
# se listan en orden arbitrario y leerlos seguidos contaría la historia de
# cada agente por separado, que es lo que ya hace --agent.
# --------------------------------------------------------------------------

EXCHANGES_TAIL_DEFAULT = 40


def _run_dirs_on_disk(root):
    """[{runId, dir, activity}] de cada subagents/workflows/wf_* del árbol."""
    out = []
    pattern = os.path.join(root, "*", "*", "subagents", "workflows", "wf_*")
    for d in glob.glob(pattern):
        if not os.path.isdir(d):
            continue
        act = _fs_activity(d)
        if act is None:
            try:
                act = os.stat(d).st_mtime
            except (OSError, ValueError):
                act = 0
        out.append({"runId": os.path.basename(d), "dir": d, "activity": act})
    out.sort(key=lambda r: r["activity"], reverse=True)
    return out


def _pick_run_dir(root, query):
    """(elegido, candidatos). Sin query, el run que ha escrito más recientemente.

    Con varias coincidencias se queda con la más reciente en vez de pedir que
    acotes: aquí la pregunta es «qué está pasando», y el run vivo es el que
    tiene la actividad de hace un momento.
    """
    dirs = _run_dirs_on_disk(root)
    names = [d["runId"] for d in dirs]
    if not query:
        return (dirs[0] if dirs else None), names
    q = query.strip().lower()
    hits = [d for d in dirs
            if d["runId"].lower().startswith(q) or q in d["runId"].lower()]
    return (hits[0] if hits else None), names


def run_exchanges(root, query, tail=EXCHANGES_TAIL_DEFAULT, full=False):
    """Los intercambios de TODOS los agentes de un run, entrelazados.

    Un registro sin `timestamp` hereda el último de SU fichero: los
    transcripts se escriben en orden, así que su sitio real es detrás del
    anterior — no al principio (que es donde lo mandaría un `None`) ni al
    final. `total` dice cuántos había antes de recortar a `tail`.
    """
    out = {"kind": "run-exchanges", "runId": None, "dir": None, "agents": 0,
           "total": 0, "exchanges": [], "candidates": [], "error": None}
    chosen, names = _pick_run_dir(root, query)
    out["candidates"] = names
    if chosen is None:
        out["error"] = (f"ningún run casa con `{query}`" if query else
                        "no hay ningún run con transcripts en disco")
        return out
    out["runId"], out["dir"] = chosen["runId"], chosen["dir"]
    try:
        files = sorted(f for f in os.listdir(chosen["dir"])
                       if f.startswith("agent-") and f.endswith(".jsonl"))
    except (OSError, ValueError) as exc:
        out["error"] = f"no se pudo listar `{chosen['dir']}`: {exc}"
        return out
    out["agents"] = len(files)
    items = []
    for fname in files:
        aid = fname[len("agent-"):-len(".jsonl")]
        try:
            with open(os.path.join(chosen["dir"], fname), "r",
                      encoding="utf-8", errors="replace") as fh:
                lines = fh.readlines()
        except (OSError, ValueError):
            continue
        last_ts = ""
        for ln in lines:
            if not ln.strip():
                continue
            try:
                rec = json.loads(ln)
            except (json.JSONDecodeError, ValueError):
                continue
            if isinstance(rec, dict):
                ts = rec.get("timestamp")
                if isinstance(ts, str) and ts:
                    last_ts = ts
            try:
                for e in _record_exchanges(rec, full):
                    e = dict(e)
                    e["agentId"] = aid
                    e["ts"] = last_ts or None
                    items.append((last_ts, e))
            except (TypeError, AttributeError):
                continue
    items.sort(key=lambda it: it[0])          # estable: empate = orden de lectura
    exchanges = [e for _, e in items]
    out["total"] = len(exchanges)
    out["exchanges"] = (exchanges[-tail:] if tail and tail > 0 else exchanges)
    return out


def _exchange_run_line(e):
    """Como _exchange_line, anteponiendo de quién es (agentId abreviado)."""
    return f"[{(e.get('agentId') or '?')[:6]}] {_exchange_line(e)}"


def run_exchanges_to_dict(r):
    return r          # el modelo YA es el payload (un solo dueño del formato)


def _exchanges_candidates_lines(r, markdown):
    lines = [f"{r['error']}."]
    cands = r.get("candidates") or []
    if cands:
        lines.append("Runs con transcripts en disco:")
        for name in cands[:MAX_CANDIDATES_LISTED]:
            lines.append(f"- `{name}`" if markdown else f"  {name}")
        if len(cands) > MAX_CANDIDATES_LISTED:
            lines.append(f"… y {len(cands) - MAX_CANDIDATES_LISTED} más")
    return lines


def print_run_exchanges_md(r):
    if r.get("error"):
        for ln in _exchanges_candidates_lines(r, True):
            print(ln)
        return
    print(f"## 🗣️ Conversación del run — `{r.get('runId')}`\n")
    shown, total = len(r.get("exchanges") or []), r.get("total") or 0
    extra = f" (últimos {shown})" if shown < total else ""
    print(f"- {r.get('agents')} agente(s) · {total} intercambios{extra}\n")
    print("```text")
    for e in r.get("exchanges") or []:
        print(_exchange_run_line(e))
    print("```")


def print_run_exchanges_text(r):
    if r.get("error"):
        for ln in _exchanges_candidates_lines(r, False):
            print(ln)
        return
    print(H(f"CONVERSACIÓN DEL RUN — {r.get('runId')}"))
    print(D(f"  {r.get('agents')} agente(s) · {r.get('total')} intercambios"))
    for e in r.get("exchanges") or []:
        print(f"  {_exchange_run_line(e)}")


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


def pick_subagent_sessions(sessions, query):
    """Sesiones de discover_subagent_sessions() que casan con 'query' — el
    análogo de pick_runs()/--run para --session: prefijo del session-id
    (mismo criterio que --agent, donde lo que se ve en pantalla puede ir
    truncado) o substring del cwd."""
    if not query:
        return sessions
    q = query.strip().lower()
    if not q:
        return sessions
    out = []
    for s in sessions:
        sid = (s.get("session") or "").lower()
        cwd = (s.get("cwd") or "").lower()
        if sid.startswith(q) or q in cwd:
            out.append(s)
    return out


def main():
    ap = argparse.ArgumentParser(
        description="Estado de los workflows del Workflow tool de Claude Code.")
    ap.add_argument("--root", default=DEFAULT_ROOT,
                    help="dir de proyectos (def: ~/.claude/projects)")
    ap.add_argument("--list", action="store_true", help="sólo el índice de runs")
    ap.add_argument("--all", action="store_true", help="informe de todos los runs")
    ap.add_argument("--active", action="store_true",
                    help="sólo lo que corre ahora (vista viva)")
    ap.add_argument("--run", help="runId o substring de nombre")
    ap.add_argument("--agent",
                    help="traza de UN agente: agentId (basta el principio) o "
                         "substring de su label. Lo busca en los runs vivos, "
                         "en las sesiones con subagentes puros y en los "
                         "históricos; --run sólo acota la búsqueda")
    ap.add_argument("--subagents", action="store_true",
                    help="sesiones con subagentes PUROS (Agent/Task tool, sin "
                         "Workflow) activas ahora, agrupadas por sesión")
    ap.add_argument("--session",
                    help="detalle de UNA sesión con subagentes puros: "
                         "prefijo del session-id o substring de su cwd")
    ap.add_argument("--agents", action="store_true",
                    help="lista plana de agentes activos ahora, cruzando "
                         "runs de workflow y sesiones de subagentes puros")
    ap.add_argument("--tasks", action="store_true",
                    help="índice de todas las tareas BACKGROUND "
                         "(Bash run_in_background=true) encontradas en disco, "
                         "cualquier estado")
    ap.add_argument("--task",
                    help="detalle de UNA tarea background: prefijo de su "
                         "taskid. Incluye comando, estado, exit code y la "
                         "cola de su .output")
    ap.add_argument("--tmp-root", default=None, dest="tmp_root",
                    help="base bajo la que buscar tareas background (def: "
                         "autodetectar 'claude-*' bajo el tmp del sistema, o "
                         "tmp_root de .claude/bg-monitor.local.md si existe)")
    ap.add_argument("--work", nargs="?", const="", default=None,
                    metavar="DIR",
                    help="qué trabajo hay sin commitear en un árbol y desde "
                         "cuándo nadie lo toca (def: el directorio actual). "
                         "La única fuente que no depende de que un agente "
                         "escriba sobre sí mismo")
    ap.add_argument("--file", dest="file", metavar="RUTA",
                    help="lee un transcript (.jsonl) o un .output DONDE ESTÉ "
                         "y lo pinta como intercambios; para cuando lo que "
                         "tienes es la ruta y no un agentId")
    ap.add_argument("--exchanges", nargs="?", const="", default=None,
                    metavar="RUN",
                    help="la conversación de TODOS los agentes de un run, "
                         "entrelazada por tiempo (def: el run que ha escrito "
                         "más recientemente)")
    ap.add_argument("--recover", dest="recover", metavar="RUTA",
                    help="rescata de un journal.jsonl lo que sus agentes YA "
                         "devolvieron (un run muerto a medias no pierde lo "
                         "que terminó)")
    ap.add_argument("--schema", action="store_true",
                    help="con --recover: enseña las FORMAS de los eventos "
                         "(tipo, cuántos, qué claves) en vez de los "
                         "resultados")
    ap.add_argument("--out", dest="out", metavar="RUTA",
                    help="con --recover: escribe el digest en ese fichero en "
                         "vez de por pantalla")
    ap.add_argument("--chat", dest="chat", metavar="RUTA",
                    help="resume el .jsonl de UNA SESIÓN de chat (span, "
                         "primer mensaje humano, últimos N) sin volcarla")
    ap.add_argument("--tail", type=int, default=None, metavar="N",
                    help="cuántos intercambios/mensajes enseñar del final "
                         f"(--file def: {TRANSCRIPT_TAIL_DEFAULT}; --chat "
                         f"def: {CHAT_TAIL_DEFAULT})")
    ap.add_argument("--idle-warn", type=int, default=WORK_IDLE_WARN_SEC,
                    dest="idle_warn",
                    help="seg. de silencio a partir de los cuales --work "
                         f"declara el árbol parado (def: {WORK_IDLE_WARN_SEC})")
    ap.add_argument("--full", action="store_true", help="no truncar previews")
    ap.add_argument("--json", action="store_true", help="salida JSON")
    ap.add_argument("--markdown", "--md", action="store_true", dest="markdown",
                    help="salida Markdown (tablas/cabeceras para la UI)")
    ap.add_argument("--active-window", type=int, default=None,
                    dest="active_window",
                    help="seg. máx. desde la última escritura del run (journal "
                         "vivo o transcript de cualquier agente) para contarlo "
                         f"como activo (def: {ACTIVE_WINDOW_SEC}, o "
                         "active_window_sec de .claude/bg-monitor.local.md "
                         "si existe)")
    args = ap.parse_args()

    # PRECEDENCIA (tarea 16): --active-window explícito > settings file >
    # default de fábrica. default=None arriba es el CENTINELA que distingue
    # "no lo pasaron" de "pasaron justo el valor por defecto" -- con
    # default=ACTIVE_WINDOW_SEC (como antes de esta tarea) ambos casos son
    # indistinguibles y el settings file nunca podría aplicarse.
    settings = load_settings()
    if args.active_window is None:
        args.active_window = settings["active_window_sec"]

    # MISMO patrón de centinela para --tmp-root (tarea 13, cierra el hueco
    # de la tarea 12: discover_bg_tasks() ya aceptaba tmp_root, pero nada en
    # el CLI lo exponía). Precedencia idéntica a --active-window: flag
    # explícito > settings file > None (que ya significa "autodetectar" para
    # _bg_tmp_bases()).
    if args.tmp_root is None:
        args.tmp_root = settings["tmp_root"]

    # 'agent_silent_sec' (tarea 16, F1) no tiene flag de CLI propio -- no hace
    # falta el baile del centinela default=None: siempre es settings file >
    # default de fábrica, resuelto UNA vez aquí y pasado explícito a cada
    # discover_active()/discover_subagent_sessions()/flat_agents()/
    # find_agent_hits() de más abajo (el mismo patrón que active_window).
    silent_sec = settings["agent_silent_sec"]

    # 'history_limit' (tarea 17/v0.4.0): mismo patrón que agent_silent_sec --
    # sin flag de CLI propio, settings file > default de fábrica, resuelto
    # UNA vez aquí y pasado explícito a discover_bg_tasks()/live_bg_tasks()
    # más abajo (--tasks, --active, vista viva por defecto).
    history_limit = settings["history_limit"]

    # 'task_running_sec' (tarea 18/v0.4.x): MISMO patrón que history_limit --
    # sin flag de CLI propio, settings file > default de fábrica, resuelto
    # UNA vez aquí y pasado explícito a discover_bg_tasks()/find_bg_tasks()
    # más abajo (--tasks, --task, --active, vista viva por defecto): el
    # umbral running/ended de una tarea SIN notificación (ver
    # _bg_task_state()).
    task_running_sec = settings["task_running_sec"]

    # --work va ANTES del chequeo de --root: es la única vista que no lee
    # ~/.claude/projects, así que un árbol de proyectos ausente no tiene por
    # qué impedirla. Y como toda flag nueva, se nombra también en el `if` de
    # la vista viva de más abajo (misma clase de bug que --agent).
    # OJO con el centinela: `--work` a secas vale "" (falsy) y "ausente" es
    # None -- aquí y en aquel `if` se compara SIEMPRE con `is not None`.
    if args.work is not None:
        w = collect_work(args.work or None, idle_warn=args.idle_warn)
        if args.json:
            print(json.dumps(work_to_dict(w), ensure_ascii=False, indent=2))
            return
        (print_work_md if args.markdown else print_work_text)(w)
        return

    # --file tampoco lee ~/.claude/projects: la ruta la pone quien pregunta.
    if args.file:
        r = render_transcript_file(
            args.file,
            tail=TRANSCRIPT_TAIL_DEFAULT if args.tail is None else args.tail,
            full=args.full)
        if args.json:
            print(json.dumps(transcript_file_to_dict(r), ensure_ascii=False,
                             indent=2))
            return
        (print_transcript_file_md if args.markdown
         else print_transcript_file_text)(r)
        return

    if args.chat:
        s = summarize_chat_file(
            args.chat,
            tail=CHAT_TAIL_DEFAULT if args.tail is None else args.tail,
            full=args.full)
        if args.json:
            print(json.dumps(chat_file_to_dict(s), ensure_ascii=False,
                             indent=2))
            return
        (print_chat_file_md if args.markdown else print_chat_file_text)(s)
        return

    if args.recover:
        if args.schema:
            sch = journal_schema(args.recover)
            if args.json:
                print(json.dumps(sch, ensure_ascii=False, indent=2))
                return
            (print_schema_md if args.markdown else print_schema_text)(sch)
            return
        r = recover_journal(args.recover, full=args.full)
        if args.out:
            _, msg = write_recovery_digest(r, args.out)
            print(msg)
            return
        if args.json:
            print(json.dumps(r, ensure_ascii=False, indent=2, default=str))
            return
        (print_recovery_md if args.markdown else print_recovery_text)(r)
        return

    if not os.path.isdir(args.root):
        print(f"No existe el directorio de proyectos: {args.root}",
              file=sys.stderr)
        sys.exit(2)

    runs = discover(args.root)

    # --exchanges: MISMO centinela que --work ("" = a secas, None = ausente),
    # así que aquí y en el `if` de la vista viva se compara con `is not None`.
    if args.exchanges is not None:
        rx = run_exchanges(
            args.root, args.exchanges or None,
            tail=EXCHANGES_TAIL_DEFAULT if args.tail is None else args.tail,
            full=args.full)
        if args.json:
            print(json.dumps(run_exchanges_to_dict(rx), ensure_ascii=False,
                             indent=2))
            return
        (print_run_exchanges_md if args.markdown
         else print_run_exchanges_text)(rx)
        return

    # --agent es un MODO, no un adorno de --run: busca el agente en los runs
    # vivos y en los históricos y enseña su traza. Va ANTES QUE TODO LO DEMÁS,
    # incluida la vista viva en json, porque quien pasa --agent ha pedido un
    # agente concreto y eso es más específico que cualquier otra vista; el bug
    # que esto cierra era exactamente que la petición se caía por un `if` que
    # no la nombraba y salía otra vista sin avisar.
    if args.agent:
        hits = find_agent_hits(args.root, args.agent, runs, args.run,
                               args.active_window, silent_sec=silent_sec)
        if args.json:
            print(json.dumps([agent_hit_to_dict(h, args.full) for h in hits],
                             ensure_ascii=False, indent=2))
            return
        if not hits:
            ctx = (_agents_of_matching_runs(args.root, args.run,
                                            args.active_window)
                   if args.run else [])
            lines = _no_agent_match_lines(args.agent, args.run, ctx,
                                          args.markdown)
            print(("_" + lines[0] + "_" if args.markdown else lines[0]))
            for ln in lines[1:]:
                print(ln)
            return
        if len(hits) > 1:
            (print_agent_candidates_md if args.markdown
             else print_agent_candidates_text)(args.agent, hits)
            return
        (print_agent_md if args.markdown else print_agent_text)(hits[0],
                                                                args.full)
        return

    # --subagents / --session / --agents son MODOS propios, igual que --agent
    # arriba: van antes que cualquier otra vista para que no puedan caer en
    # silencio a la vista viva de workflows si el `if` de más abajo no los
    # nombrase (la MISMA clase de bug que --agent, documentada arriba).
    if args.subagents:
        sessions = discover_subagent_sessions(args.root, args.active_window,
                                              silent_sec=silent_sec)
        if args.json:
            print(json.dumps(
                [subagent_session_to_dict(s) for s in sessions],
                ensure_ascii=False, indent=2))
            return
        (print_subagent_sessions_md if args.markdown
         else print_subagent_sessions_text)(sessions)
        return

    if args.session:
        sessions = discover_subagent_sessions(args.root, args.active_window,
                                              silent_sec=silent_sec)
        selected = pick_subagent_sessions(sessions, args.session)
        if args.json:
            print(json.dumps(
                [subagent_session_to_dict(s) for s in selected],
                ensure_ascii=False, indent=2))
            return
        if not selected:
            msg = ("_Ninguna sesión con subagentes coincide con el filtro._"
                   if args.markdown else
                   "Ninguna sesión con subagentes coincide con el filtro.")
            print(msg + "\n")
            (print_subagent_sessions_md if args.markdown
             else print_subagent_sessions_text)(sessions)
            return
        (print_subagent_sessions_md if args.markdown
         else print_subagent_sessions_text)(selected)
        return

    if args.agents:
        flat = flat_agents(args.root, args.active_window, silent_sec=silent_sec)
        if args.json:
            print(json.dumps([flat_agent_to_dict(e) for e in flat],
                             ensure_ascii=False, indent=2))
            return
        (print_agents_md if args.markdown else print_agents_text)(flat)
        return

    # --tasks / --task son MODOS propios, igual que --agent/--subagents/
    # --session/--agents arriba: van antes que cualquier otra vista para que
    # no puedan caer en silencio a la vista viva de workflows (la MISMA clase
    # de bug documentada arriba). --task NUNCA sale con código != 0 en "no
    # encontrado": el comando encadena los tres lanzadores de Python con
    # `||`, y un exit != 0 re-ejecutaría el script entero con el siguiente
    # intérprete.
    if args.tasks:
        # Tarea 17/v0.4.0: acotado a HOY (since=_midnight_today) y a
        # history_limit tareas -- ya NO enriquece el censo completo (~1000+
        # .output en el árbol real). Una tarea más antigua sigue siendo
        # alcanzable por id vía --task (find_bg_tasks, sin este tope).
        now = time.time()
        tasks = discover_bg_tasks(tmp_root=args.tmp_root,
                                  projects_root=args.root,
                                  window_sec=args.active_window, now=now,
                                  since=_midnight_today(now),
                                  limit=history_limit,
                                  running_sec=task_running_sec)
        if args.json:
            print(json.dumps([bg_task_to_dict(t) for t in tasks],
                             ensure_ascii=False, indent=2))
            return
        title_md = f"🗒️ Tareas background (mostrando {len(tasks)} recientes)"
        title_text = f"TAREAS BACKGROUND (mostrando {len(tasks)} recientes)"
        if args.markdown:
            print_bg_tasks_md(tasks, title=title_md, show_count=False)
        else:
            print_bg_tasks_text(tasks, title=title_text, show_count=False)
        return

    if args.task:
        # Tarea 17/v0.4.0: find_bg_tasks() busca DIRECTO por prefijo (glob
        # acotado) en vez de censar+enriquecer todo el árbol para una sola
        # tarea -- alcanza tareas más allá de history_limit/hoy sin pagar
        # ese escaneo. pick_bg_task() sigue siendo quien desambigua.
        hits = pick_bg_task(
            find_bg_tasks(args.task, tmp_root=args.tmp_root,
                         projects_root=args.root,
                         running_sec=task_running_sec),
            args.task)
        if not hits:
            msg = (f"_No hay ninguna tarea que case con `{args.task}`._"
                   if args.markdown else
                   f"No hay ninguna tarea que case con '{args.task}'.")
            if args.json:
                print(json.dumps([], ensure_ascii=False, indent=2))
            else:
                print(msg)
            return
        if len(hits) > 1:
            if args.json:
                print(json.dumps([bg_task_to_dict(t) for t in hits],
                                 ensure_ascii=False, indent=2))
                return
            title = f"🔎 {len(hits)} tareas casan con `{args.task}`" \
                if args.markdown else f"{len(hits)} tareas casan con '{args.task}'"
            (print_bg_tasks_md if args.markdown
             else print_bg_tasks_text)(hits, title=title)
            return
        t = hits[0]
        tail, truncated = read_task_output_tail(t.get("path"))
        if args.json:
            d = bg_task_to_dict(t)
            d["outputTail"] = tail
            d["outputTruncated"] = truncated
            print(json.dumps([d], ensure_ascii=False, indent=2))
            return
        (print_bg_task_md if args.markdown
         else print_bg_task_text)(t, tail, truncated)
        return

    if args.json and args.active:
        # PARIDAD: --active significa lo mismo en las tres salidas — lo que
        # corre AHORA, censado por los transcripts de cada run vivo. Antes
        # aquí se filtraban los journals FINALES por status=='running', que
        # son justo los runs que ya no están vivos.
        # Y desde la tarea 8, "lo que corre ahora" también incluye las
        # sesiones de subagentes puros — el mismo censo que ya se pinta en
        # markdown/texto, ahora también aquí. 'kind' distingue cada entrada
        # ('workflow-run' vs 'subagent-session' vs 'task') en la lista plana.
        # Tarea 13: también las tareas BACKGROUND 'running' — done/failed
        # quedan fuera, igual que en la vista markdown/texto. Fix v0.4 (F1,
        # review real): el censo 'running' viene de running_bg_tasks(), NO
        # de filtrar discover_bg_tasks(limit=history_limit) — ese tope se
        # aplica a TODAS las tareas de hoy (running+done+failed) ordenadas
        # por actividad, así que en una sesión concurrida >= history_limit
        # tareas TERMINADAS más recientes pueden desplazar a una tarea que
        # SIGUE corriendo fuera del top-N y hacerla desaparecer de "en
        # curso" pese a estar viva. running_bg_tasks() censa sin ese tope —
        # ver su docstring: 'running' exige actividad <= task_running_sec,
        # así que la ventana que necesita recorrer es minúscula.
        _now = time.time()
        print(json.dumps(
            [live_model_to_dict(m)
             for m in discover_active(args.root, args.active_window,
                                      silent_sec=silent_sec)]
            + [subagent_session_to_dict(s)
               for s in discover_subagent_sessions(args.root,
                                                    args.active_window,
                                                    silent_sec=silent_sec)]
            + [bg_task_to_dict(t)
               for t in running_bg_tasks(tmp_root=args.tmp_root,
                                         projects_root=args.root,
                                         now=_now,
                                         running_sec=task_running_sec,
                                         window_sec=args.active_window)],
            ensure_ascii=False, indent=2))
        return

    if args.json and not (args.run or args.all):
        # json sin selección -> índice completo
        print(json.dumps([run_to_dict(j, p) for j, p in runs],
                         ensure_ascii=False, indent=2))
        return

    # Por defecto (y con --active): SOLO lo que corre AHORA mismo, en vivo
    # (reconstruido desde journal.jsonl y, desde la tarea 8, también desde
    # las sesiones de subagentes puros — el mismo censo que --subagents).
    # El histórico de runs terminados queda detrás de --all / --list / --run.
    # Sin nada activo -> una línea.
    # args.agent/args.subagents/args.session/args.agents/args.tasks/args.task
    # están en la lista aunque sus ramas de arriba siempre hagan return: el
    # fallo que esto arregla fue justo un modo que no aparecía aquí y caía
    # sin ruido en la vista viva de workflows (la misma clase de bug para
    # cada flag nueva).
    if not (args.all or args.list or args.run or args.json or args.agent
            or args.subagents or args.session or args.agents
            or args.tasks or args.task or args.work is not None
            or args.file or args.chat or args.recover
            or args.exchanges is not None):
        active = discover_active(args.root, args.active_window,
                                 silent_sec=silent_sec)
        sessions = discover_subagent_sessions(args.root, args.active_window,
                                              silent_sec=silent_sec)
        # Tarea 13: la vista viva por defecto también incluye las tareas
        # BACKGROUND 'running' — done/failed quedan para --tasks, no para
        # "qué corre ahora". Fix v0.4 (F1, review real): running_bg_tasks(),
        # NO la porción 'running' de discover_bg_tasks(limit=history_limit)
        # — ese tope, aplicado sobre TODAS las tareas de hoy ordenadas por
        # actividad, puede desplazar a una tarea que sigue corriendo fuera
        # del top-N si >= history_limit tareas TERMINADAS son más recientes,
        # haciéndola desaparecer de "en curso" pese a estar viva. Ver el
        # docstring de running_bg_tasks() para por qué censar SIN tope es
        # barato aquí (la ventana running_sec es minúscula).
        _now = time.time()
        bg_tasks = running_bg_tasks(tmp_root=args.tmp_root,
                                    projects_root=args.root, now=_now,
                                    running_sec=task_running_sec,
                                    window_sec=args.active_window)
        (print_active_all_md if args.markdown
         else print_active_all_text)(active, sessions, bg_tasks)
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

    # índice arriba como contexto si hay más de uno (--agent ya ha vuelto
    # arriba: aquí nunca es un modo, sólo un filtro que no existe)
    if len(runs) > 1:
        (print_index_md if args.markdown else print_index)(runs)

    for j, p in selected:
        if args.markdown:
            render_run_md(j, p, full=args.full)
        else:
            render_run(j, p, full=args.full)


if __name__ == "__main__":
    try:
        main()
    except BrokenPipeError:
        pass
    except KeyboardInterrupt:
        sys.exit(130)
