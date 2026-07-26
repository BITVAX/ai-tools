"""Fixtures: árbol ~/.claude/projects sintético + helpers de servidor."""
import importlib.util
import json
import os
import threading
import time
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
    transcript corrupto (agent-abroken) y agente sin transcript (afinal2).

    Ojo con 'abroken': su transcript está en disco y NO tiene evento 'started'
    en el journal vivo, así que es el TERCER agente del censo de wf_live01 (el
    censo de un run vivo son sus agent-*.jsonl, ver _live_model). Antes era
    invisible; ahora cuenta, y varios tests afirman 3 donde antes decían 2."""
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
    proj = os.path.join(root, "-home-user-proj")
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
    return os.path.join(root, "-home-user-proj", session,
                        "workflows", "scripts", name)


def start_server(web, root):
    """Servidor real en puerto efímero (0) en un thread daemon."""
    srv = web.make_server(root, port=0)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    return srv, "http://127.0.0.1:%d" % srv.server_address[1]


def get_json(base, path):
    with urllib.request.urlopen(base + path, timeout=5) as r:
        return json.loads(r.read().decode("utf-8"))
