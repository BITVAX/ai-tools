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
  workflow-status.py --active         # sólo lo que corre AHORA (vista viva)
  workflow-status.py --agent <id|lbl> # traza completa del journal de un agente del run
  workflow-status.py --full           # no truncar previews largos
  workflow-status.py --json           # salida estructurada (machine-readable)
  workflow-status.py --root <dir>     # override de ~/.claude/projects
"""

import argparse
import datetime
import glob
import json
import os
import re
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
    """
    last = None
    for _ in range(tries):
        try:
            with open(path, "r", encoding="utf-8") as fh:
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
    Un modelo viejo sin 'activity' cae al mtime, que es lo que había antes.
    """
    if not isinstance(m, dict):
        return 0.0
    v = m.get("activity") or m.get("mtime") or 0.0
    try:
        v = float(v)
    except (TypeError, ValueError):
        return 0.0
    return v if v > 0 else 0.0


def live_activity_age_s(m, now=None):
    """Segundos desde la última actividad real de un run vivo, o **None** si no
    hay ningún reloj legible — el consumidor pinta un guion; no se inventa un
    0, que se leería como "acaba de escribir"."""
    act = live_activity_of(m)
    if not act:
        return None
    return max(0, int((time.time() if now is None else now) - act))


def discover_active(root, window_sec=ACTIVE_WINDOW_SEC):
    """Runs en marcha: cada dir subagents/workflows/<runId> cuya sesión aún NO
    ha escrito el journal final workflows/<runId>.json y que haya ESCRITO algo
    (journal o transcript) hace < window_sec. Más activo 1º.

    El orden de los filtros es deliberado: primero los dos isfile() —un stat
    cada uno, y el del journal final descarta 20 de los 23 dirs del árbol
    real—, y sólo los supervivientes pagan el scandir de _fs_activity.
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
        model = _live_model(d, jpath, run_id, session, fs, now)
        if model:
            out.append(model)
    out.sort(key=live_activity_of, reverse=True)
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


def _live_model(d, jpath, run_id, session, fs_activity=None, now=None):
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
                if not aid:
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

    def _order_key(aid):
        try:
            ts = float((details.get(aid) or {}).get("start_ts"))
        except (TypeError, ValueError):
            ts = None
        if ts and ts > 0:
            return (0, ts, aid)          # con reloj: orden real de arranque
        if aid in disk:
            return (1, 0.0, aid)         # transcript sin fecha legible
        return (2, float(j_index.get(aid, 0)), aid)  # sólo journal: su orden

    order = sorted(census, key=_order_key)
    running, silent = [], []
    for aid in order:
        det = details[aid]
        det["silence_s"] = agent_silence_s(det, now)
        state = live_agent_state(aid, done, det, now)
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


# --- modelo derivado de un run ---------------------------------------------
def agents_of(journal):
    # isinstance: un journal final medio escrito puede traer una entrada que
    # no es un objeto; se ignora en vez de reventar el informe entero.
    return [e for e in journal.get("workflowProgress", [])
            if isinstance(e, dict) and e.get("type") == "workflow_agent"]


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
                 if isinstance(e, dict) and e.get("type") == "workflow_phase"}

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
    """Extrae del .jsonl: prompt, traza de tool_use, último texto, usage."""
    if not path or not os.path.exists(path):
        return None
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
                            if isinstance(b, dict) and b.get("type") == "text":
                                prompt = b.get("text")
                                break
                elif rtype == "assistant":
                    usage = msg.get("usage") or {}
                    if not isinstance(usage, dict):
                        usage = {}
                    out_tokens += usage.get("output_tokens", 0) or 0
                    for b in msg.get("content", []) or []:
                        if not isinstance(b, dict):
                            continue
                        if b.get("type") == "tool_use":
                            tools.append((b.get("name", "?"),
                                          _tool_arg_summary(b.get("input"))))
                        elif b.get("type") == "text" and b.get("text", "").strip():
                            last_text = b["text"]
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
                    help="sólo lo que corre ahora (vista viva)")
    ap.add_argument("--run", help="runId o substring de nombre")
    ap.add_argument("--agent", help="agentId o substring de label a inspeccionar")
    ap.add_argument("--full", action="store_true", help="no truncar previews")
    ap.add_argument("--json", action="store_true", help="salida JSON")
    ap.add_argument("--markdown", "--md", action="store_true", dest="markdown",
                    help="salida Markdown (tablas/cabeceras para la UI)")
    ap.add_argument("--active-window", type=int, default=ACTIVE_WINDOW_SEC,
                    dest="active_window",
                    help="seg. máx. desde la última escritura del run (journal "
                         "vivo o transcript de cualquier agente) para contarlo "
                         f"como activo (def: {ACTIVE_WINDOW_SEC})")
    args = ap.parse_args()

    if not os.path.isdir(args.root):
        print(f"No existe el directorio de proyectos: {args.root}",
              file=sys.stderr)
        sys.exit(2)

    runs = discover(args.root)

    if args.json and args.active:
        # PARIDAD: --active significa lo mismo en las tres salidas — lo que
        # corre AHORA, censado por los transcripts de cada run vivo. Antes
        # aquí se filtraban los journals FINALES por status=='running', que
        # son justo los runs que ya no están vivos.
        print(json.dumps(
            [live_model_to_dict(m)
             for m in discover_active(args.root, args.active_window)],
            ensure_ascii=False, indent=2))
        return

    if args.json and not (args.run or args.all):
        # json sin selección -> índice completo
        print(json.dumps([run_to_dict(j, p) for j, p in runs],
                         ensure_ascii=False, indent=2))
        return

    # Por defecto (y con --active): SOLO lo que corre AHORA mismo, en vivo
    # (reconstruido desde journal.jsonl). El histórico de runs terminados
    # queda detrás de --all / --list / --run. Sin run activo -> una línea.
    if not (args.all or args.list or args.run or args.json):
        active = discover_active(args.root, args.active_window)
        (print_active_md if args.markdown else print_active_text)(active)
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
