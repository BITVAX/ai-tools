"""Fixtures: árbol ~/.claude/projects sintético + helpers de servidor."""
import importlib.util
import json
import os
import threading
import time
import urllib.request

_HERE = os.path.dirname(os.path.abspath(__file__))
WEB_PATH = os.path.join(_HERE, "..", "scripts", "bg-web.py")
_web = None


def load_web():
    """Carga bg-web.py (nombre con guion) una sola vez."""
    global _web
    if _web is None:
        spec = importlib.util.spec_from_file_location("bg_web", WEB_PATH)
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

# Encoding del cwd tal y como lo usa build_tree(): raíz de proyecto sintética
# compartida por todas las sesiones del árbol de fixtures.
CWD_ENC = "-home-user-proj"

# Sesión con subagentes PUROS (Agent/Task tool, sin Workflow tool) que
# build_tree() añade para el done-detection de la tarea 3: SUB_DONE_AGENT
# terminó (su toolUseId tiene tool_result en la sesión padre),
# SUB_RUNNING_AGENT no (transcript reciente), SUB_SILENT_AGENT tampoco pero
# su transcript está envejecido más allá de AGENT_SILENT_SEC.
SUB_SESSION = "sess-eee"
SUB_DONE_AGENT = "asubdone1"
SUB_RUNNING_AGENT = "asubrun1"
SUB_SILENT_AGENT = "asubsilent1"
SUB_DONE_TOOLUSEID = "tu-sub-done"
SUB_RUNNING_TOOLUSEID = "tu-sub-running"
SUB_SILENT_TOOLUSEID = "tu-sub-silent"
# subagents/workflows/<runId>/ hermano de los subagentes puros de arriba:
# pertenece a un run del Workflow tool y debe quedar EXCLUIDO del censo de
# subagentes puros (tarea 5). Se guarda como dato, no como fixture invisible.
SUB_WF_RUN_ID = "wf_nested01"
SUB_WF_AGENT_ID = "awfnested1"

# --- tareas BACKGROUND (Bash run_in_background=true), tarea 11 -------------
# Una tarea background vive en DOS sitios (ver README-task-format.md, tarea
# 10): el .output bajo /tmp/claude-<uid>/<cwd-encoded>/<session>/tasks/ — aquí
# un tmp_root que el TEST controla, nunca /tmp/claude-1000 hardcodeado, que es
# uid-specific — y el estado/comando en el .jsonl de la sesión PADRE (aquí,
# root/CWD_ENC/TASK_SESSION.jsonl), como un <task-notification> (content str
# del record) + el tool_use de Bash que la lanzó, cruzados por tool-use-id.
# "TMP_ROOT" no es una constante fija: build_tree(root, tmp_root) recibe el
# tempdir que cada test crea (tempfile.TemporaryDirectory) y task_output_path()
# construye rutas bajo él; así el discovery real (tarea 12) puede tomar el
# mismo parámetro vía --tmp-root en vez de asumir un uid.
TASK_SESSION = "sess-tasks"
TASK_DONE_ID = "taskdone1"
TASK_FAILED_ID = "taskfail1"
TASK_RUNNING_ID = "taskrun1"
TASK_DONE_TOOLUSEID = "tu-task-done"
TASK_FAILED_TOOLUSEID = "tu-task-failed"
TASK_DONE_CMD = "echo hecho"
TASK_FAILED_CMD = "false"

# .output de un SUBAGENTE puro (Agent/Task tool) -- vive en el MISMO
# directorio tasks/ que una tarea Bash real (mismo layout de disco), pero su
# nombre es el agentId completo: 'a' + 16 hex = 17 caracteres, frente a los
# ids CORTOS de una tarea Bash (p.ej. TASK_DONE_ID, 9 caracteres). Tarea
# 17/v0.4.0: discover_bg_tasks()/find_bg_tasks() deben EXCLUIRLO del censo
# de tareas (ver ws._BG_AGENT_OUTPUT_RE) -- por eso build_tree() lo deja
# aquí siempre que hay tmp_root, y los tests existentes que ya afirman
# "exactamente las tres tareas de fixtures" (TASK_DONE/FAILED/RUNNING_ID)
# duplican como regresión: si la exclusión se rompe, esos tests empiezan a
# ver 4 en vez de 3.
TASK_AGENT_OUTPUT_ID = "a0123456789abcdef"


def task_output_path(tmp_root, task_id, cwd_encoded=CWD_ENC, session=TASK_SESSION):
    """<tmp_root>/<cwd_encoded>/<session>/tasks/<task_id>.output — mismo layout
    que /tmp/claude-<uid>/<cwd-encoded>/<session-id>/tasks/ de
    README-task-format.md. tmp_root SIEMPRE lo aporta quien llama."""
    return os.path.join(tmp_root, cwd_encoded, session, "tasks",
                        task_id + ".output")


def _build_tasks(root, tmp_root):
    """Tres tareas background bajo TASK_SESSION: TASK_DONE_ID (completed,
    exit 0), TASK_FAILED_ID (failed with exit code 1 -- el OTRO fraseo del
    exit code, ver README-task-format.md), TASK_RUNNING_ID (.output en disco
    pero SIN notificación -> sigue corriendo, invisible para session_task_info
    a propósito, igual que session_tool_results no lista un toolUseId sin
    resolver)."""
    proj = os.path.join(root, CWD_ENC)
    _w(task_output_path(tmp_root, TASK_DONE_ID), "hecho\n")
    _w(task_output_path(tmp_root, TASK_FAILED_ID), "boom\n")
    _w(task_output_path(tmp_root, TASK_RUNNING_ID), "todavia...\n")
    # .output de un subagente puro, MISMO directorio -- debe quedar EXCLUIDO
    # del censo de tareas Bash (ver TASK_AGENT_OUTPUT_ID más arriba).
    _w(task_output_path(tmp_root, TASK_AGENT_OUTPUT_ID), "transcript, no tarea\n")

    def bash_tool_use(tool_use_id, command, description):
        return {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": tool_use_id, "name": "Bash",
             "input": {"command": command, "run_in_background": True,
                       "description": description}}]}}

    def notif(task_id, tool_use_id, status, summary):
        return {"type": "queue-operation", "operation": "task-notification",
                "sessionId": TASK_SESSION,
                "content": (
                    "<task-notification>\n"
                    "<task-id>%s</task-id>\n"
                    "<tool-use-id>%s</tool-use-id>\n"
                    "<output-file>%s</output-file>\n"
                    "<status>%s</status>\n"
                    "<summary>%s</summary>\n"
                    "</task-notification>" % (
                        task_id, tool_use_id,
                        task_output_path(tmp_root, task_id), status, summary))}

    _w(os.path.join(proj, TASK_SESSION + ".jsonl"), jl(
        bash_tool_use(TASK_DONE_TOOLUSEID, TASK_DONE_CMD, "Done task"),
        bash_tool_use(TASK_FAILED_TOOLUSEID, TASK_FAILED_CMD, "Failed task"),
        notif(TASK_DONE_ID, TASK_DONE_TOOLUSEID, "completed",
              'Background command "Done task" completed (exit code 0)'),
        notif(TASK_FAILED_ID, TASK_FAILED_TOOLUSEID, "failed",
              'Background command "Failed task" failed with exit code 1'),
        # TASK_RUNNING_ID a propósito SIN notificación en el jsonl.
    ))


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


def build_tree(root, tmp_root=None):
    """Crea bajo root: run TERMINADO (wf_final01), run VIVO (wf_live01),
    transcript corrupto (agent-abroken) y agente sin transcript (afinal2).

    `tmp_root` es opcional (compat con todos los llamantes existentes, que
    pasan un único arg): cuando se da (un tempdir que el TEST controla, nunca
    /tmp/claude-1000 hardcodeado), añade además el escenario de tareas
    BACKGROUND de la tarea 11 (ver _build_tasks) bajo TASK_SESSION.

    Ojo con 'abroken': su transcript está en disco y NO tiene evento 'started'
    en el journal vivo, así que es el TERCER agente del censo de wf_live01 (el
    censo de un run vivo son sus agent-*.jsonl, ver _live_model). Antes era
    invisible; ahora cuenta, y varios tests afirman 3 donde antes decían 2."""
    proj = os.path.join(root, CWD_ENC)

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

    # --- journal final OBSOLETO de wf_live01 en OTRA sesión (caso resume):
    # discover() lo encuentra, pero el run está vivo en sess-bbb → el dedup
    # de api_index debe excluirlo de history.
    sc = os.path.join(proj, "sess-ccc")
    _wj(os.path.join(sc, "workflows", "wf_live01.json"), {
        "runId": "wf_live01", "workflowName": "live-audit",
        "status": "killed", "startTime": 1753252000000,
        "durationMs": 60000, "agentCount": 1, "totalTokens": 100,
        "totalToolCalls": 2, "phases": [],
        "workflowProgress": [], "logs": [], "result": None})

    # --- transcript corrupto (0 registros válidos) ---
    _w(os.path.join(d, "agent-abroken.jsonl"), "{esto no es json\n")

    # --- sesión con subagentes PUROS (Agent/Task tool, sin Workflow tool) --
    # La sesión padre vive en <proj>/<SUB_SESSION>.jsonl, HERMANO del dir de
    # sesión (parent_session_path), no dentro. Ahí quedan los tool_use que
    # lanzaron a los tres subagentes y el tool_result SOLO del que terminó:
    # done-detection es "¿su toolUseId tiene tool_result en la sesión padre?".
    se = os.path.join(proj, SUB_SESSION)
    sub = os.path.join(se, "subagents")
    _w(os.path.join(sub, "agent-%s.jsonl" % SUB_DONE_AGENT),
       transcript_lines(SUB_DONE_AGENT))
    _wj(os.path.join(sub, "agent-%s.meta.json" % SUB_DONE_AGENT),
        {"agentType": "Explore", "description": "busca campos",
         "toolUseId": SUB_DONE_TOOLUSEID, "spawnDepth": 0})
    _w(os.path.join(sub, "agent-%s.jsonl" % SUB_RUNNING_AGENT),
       transcript_lines(SUB_RUNNING_AGENT))
    _wj(os.path.join(sub, "agent-%s.meta.json" % SUB_RUNNING_AGENT),
        {"agentType": "general-purpose", "description": "en marcha",
         "toolUseId": SUB_RUNNING_TOOLUSEID, "spawnDepth": 0})
    silent_path = os.path.join(sub, "agent-%s.jsonl" % SUB_SILENT_AGENT)
    _w(silent_path, transcript_lines(SUB_SILENT_AGENT))
    _wj(os.path.join(sub, "agent-%s.meta.json" % SUB_SILENT_AGENT),
        {"agentType": "general-purpose", "description": "sin noticias",
         "toolUseId": SUB_SILENT_TOOLUSEID, "spawnDepth": 0})
    # envejecido más allá de AGENT_SILENT_SEC: build_tree() escribe todo el
    # árbol de una tacada (mismo reloj para todos), así que sin age_files()
    # este agente sería indistinguible de SUB_RUNNING_AGENT.
    ws = load_web().ws
    age_files(ws.AGENT_SILENT_SEC + 60, silent_path)

    # subagents/workflows/<runId>/ es HERMANO de los subagentes puros de
    # arriba pero pertenece a un run del Workflow tool: debe quedar
    # EXCLUIDO del censo de subagentes puros (tarea 5).
    wfd = os.path.join(sub, "workflows", SUB_WF_RUN_ID)
    _w(os.path.join(wfd, "agent-%s.jsonl" % SUB_WF_AGENT_ID),
       transcript_lines(SUB_WF_AGENT_ID))
    _wj(os.path.join(wfd, "agent-%s.meta.json" % SUB_WF_AGENT_ID),
        {"agentType": "workflow"})

    _w(os.path.join(proj, SUB_SESSION + ".jsonl"), jl(
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": SUB_DONE_TOOLUSEID, "name": "Agent",
             "input": {"description": "busca campos",
                       "prompt": "Busca X"}}]}},
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": SUB_RUNNING_TOOLUSEID, "name": "Agent",
             "input": {"description": "en marcha",
                       "prompt": "Busca Y"}}]}},
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": SUB_SILENT_TOOLUSEID, "name": "Agent",
             "input": {"description": "sin noticias",
                       "prompt": "Busca Z"}}]}},
        {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": SUB_DONE_TOOLUSEID,
             "content": [{"type": "text", "text": "listo"}]}]}}))

    if tmp_root is not None:
        _build_tasks(root, tmp_root)
    return root


# .js persistido realista: mismo formato que los de ~/.claude/projects
# (export const meta con name/description/phases + plantillas y comentarios).
# Lleva acentos, flechas y un emoji a propósito: el endpoint lo sirve dentro de
# un JSON y el round-trip por UTF-8 tiene que ser exacto.
FINAL_SCRIPT_NAME = "review-changes-2-wf_final02.js"
FINAL_SCRIPT_JS = """export const meta = {
  name: 'review-changes-2',
  description: 'Revisión por dimensiones → verificación adversarial 🔍',
  phases: [
    { title: 'Revisar', detail: 'una dimensión por agente' },
    { title: 'Verificar', detail: 'sin piedad' },
  ],
}

// El prompt va en una plantilla multilínea, como en los scripts reales.
const PROMPT = `Eres un revisor de código.
Busca defectos REALES; si no hay ninguno, dilo.`

export default async function ({ agent, parallel, phase, log }) {
  await phase(1)
  const hallazgos = await parallel(
    ['corrección', 'rendimiento'].map((dim) =>
      agent({ prompt: PROMPT + '\\nDIMENSIÓN: ' + dim })),
  )
  log(`${hallazgos.length} hallazgos`)
  return { findings: hallazgos }
}
"""


def build_tree_with_scripts(root):
    """build_tree() + un SEGUNDO run terminado (wf_final02, sess-ddd) que sí
    conservó su script .js persistido.

    Va en su propia función y no dentro de build_tree() porque el contenido
    exacto de ese árbol ya es contrato de tests existentes (uno afirma que el
    histórico es *exactamente* [wf_final01], otro que wf_final01 NO tiene .js),
    así que meter el run nuevo ahí cambiaría el comportamiento de lo que ya
    existe. Aquí el reparto queda: wf_final02 = terminado CON script,
    wf_final01 = terminado SIN script, wf_live01 = vivo CON script (y con un
    journal final obsoleto en otra sesión que NO tiene scripts, para que se
    note si alguien deja de mirar la sesión viva).
    """
    build_tree(root)
    proj = os.path.join(root, CWD_ENC)
    sd = os.path.join(proj, "sess-ddd")
    _wj(os.path.join(sd, "workflows", "wf_final02.json"), {
        "runId": "wf_final02", "workflowName": "review-changes-2",
        "status": "completed", "startTime": 1753254000000,
        "durationMs": 120000, "agentCount": 1, "totalTokens": 900,
        "totalToolCalls": 3, "taskId": "task_2",
        "defaultModel": "claude-fable-5", "summary": "review 2",
        "logs": ["2 hallazgos"],
        "phases": [{"title": "Revisar", "detail": "una dimensión por agente"}],
        "workflowProgress": [
            {"type": "workflow_phase", "index": 1, "title": "Revisar"},
            {"type": "workflow_agent", "index": 1, "agentId": "adone1",
             "label": "review:corrección", "state": "completed",
             "phaseIndex": 1, "phaseTitle": "Revisar", "tokens": 900,
             "toolCalls": 3, "model": "claude-fable-5",
             "lastToolName": "Read", "lastToolSummary": "/y.py",
             "resultPreview": "1 bug", "promptPreview": "Revisa",
             "startedAt": 1753254000000}],
        "result": {"confirmed": 1}})
    _w(os.path.join(sd, "workflows", "scripts", FINAL_SCRIPT_NAME),
       FINAL_SCRIPT_JS)
    return root


def age_files(secs, *paths):
    """Envejece ficheros: les deja mtime/atime = ahora - secs. Devuelve ese
    epoch. Con secs NEGATIVO los manda al FUTURO (relojes desajustados).

    Imprescindible para cualquier test de "última actividad": build_tree()
    escribe el árbol entero de una tacada, así que todos los relojes valen lo
    mismo y confundir el mtime del journal con la actividad real es INVISIBLE.
    os.utime es lo único que separa un reloj de otro.
    """
    t = time.time() - secs
    for p in paths:
        os.utime(p, (t, t))
    return t


def script_path(root, session, name):
    return os.path.join(root, CWD_ENC, session,
                        "workflows", "scripts", name)


def start_server(web, root, tmp_root=None, history_limit=None):
    """Servidor real en puerto efímero (0) en un thread daemon.

    `tmp_root` (tarea 14) SIEMPRE que el servidor vaya a atender /api/index o
    /api/task/<id>: sin él, ApiHandler.tmp_root queda en None y
    discover_bg_tasks() autodetecta la base /tmp/claude-* REAL de la máquina
    de desarrollo -- exactamente el mismo escape a host state que ya mordió
    al CLI en la tarea 13 (ver test_activity.py/test_settings.py de esa
    tarea). Pásalo siempre que el test vaya a leer /api/index.

    `history_limit` (tarea 17/v0.4.0) es opcional -- None deja el default de
    make_server() (ws.DEFAULT_HISTORY_LIMIT), igual que tmp_root=None deja
    la autodetección; pásalo sólo cuando el test necesite un tope bajo para
    ejercitar el acotado de /api/index sin fabricar cientos de tareas."""
    kw = {}
    if history_limit is not None:
        kw["history_limit"] = history_limit
    srv = web.make_server(root, port=0, tmp_root=tmp_root, **kw)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    return srv, "http://127.0.0.1:%d" % srv.server_address[1]


def get_json(base, path):
    with urllib.request.urlopen(base + path, timeout=5) as r:
        return json.loads(r.read().decode("utf-8"))
