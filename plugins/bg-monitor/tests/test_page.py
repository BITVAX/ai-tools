"""Tests de la SPA embebida (constante PAGE) de bg-web.

Tres niveles: contrato de la página (subcadenas que la UI necesita, puro
Python); ejecución de los helpers puros en node — única forma de comprobar de
verdad que el resaltado no rompe el escapado —; y render de las vistas
(vDash/vRun/vScript/vAgent) con payloads reales de la API contra un DOM
falso, verificando que no revientan y que el HTML sale bien formado.
"""
import html.parser
import json
import os
import shutil
import subprocess
import tempfile
import unittest

import fixtures

PAGE = fixtures.load_web().PAGE
WS = fixtures.load_web().ws
NODE = shutil.which("node")

# Una CUARTA tarea background, con "<" en su comando -- para probar que la
# tabla de Tareas de vDash y la cabecera de vTask escapan de verdad (tarea
# 14). Añadida a mano (no via fixtures._build_tasks, que sólo conoce las tres
# de siempre) porque el escenario es específico de ESTE fichero.
XSS_TASK_ID = "taskxss1"
XSS_TASK_CMD = 'echo "<script>alert(1)</script>"'
_XSS_TOOLUSEID = "tu-task-xss"


def _add_command_injection_task(root, tmp_root):
    path = fixtures.task_output_path(tmp_root, XSS_TASK_ID)
    fixtures._w(path, "<b>hecho</b>\n")
    sess_path = os.path.join(root, fixtures.CWD_ENC,
                             fixtures.TASK_SESSION + ".jsonl")
    with open(sess_path, "a", encoding="utf-8") as fh:
        fh.write(fixtures.jl(
            {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": _XSS_TOOLUSEID, "name": "Bash",
                 "input": {"command": XSS_TASK_CMD, "run_in_background": True,
                           "description": "comando con <b>marcado</b>"}}]}},
            {"type": "queue-operation", "operation": "task-notification",
             "sessionId": fixtures.TASK_SESSION,
             "content": (
                 "<task-notification>\n"
                 "<task-id>%s</task-id>\n"
                 "<tool-use-id>%s</tool-use-id>\n"
                 "<output-file>%s</output-file>\n"
                 "<status>completed</status>\n"
                 "<summary>Background command \"x\" completed "
                 "(exit code 0)</summary>\n"
                 "</task-notification>" % (XSS_TASK_ID, _XSS_TOOLUSEID,
                                           path))}))
    return path

# Una QUINTA tarea: SIN notificación y con el .output envejecido más allá
# del running_sec de fábrica -- 'ended' (tarea 18/v0.4.x), no 'running'. No
# necesita nada en la sesión padre (ver TestBgTaskEndedState en
# test_tasks.py, el mismo escenario a nivel de discover_bg_tasks()).
ENDED_TASK_ID = "taskended1"


def _add_ended_task(tmp_root):
    path = fixtures.task_output_path(tmp_root, ENDED_TASK_ID)
    fixtures._w(path, "se abandono sin avisar\n")
    fixtures.age_files(WS.TASK_RUNNING_SEC + 60, path)
    return path

# Trozo de la SPA sin DOM: de 'const esc=' a 'function route(' — ahí viven los
# helpers puros (esc/fmtTok/fmtDur/escCode/hi…), ejecutables fuera del navegador.
HELPERS = PAGE[PAGE.index("const esc="):PAGE.index("function route(")]
# ...y el <script> entero sin el tick() final, para poder llamar a las vistas.
BODY = PAGE[PAGE.index("<script>") + 8:PAGE.rindex("</script>")] \
    .replace("\ntick();\n", "\n")
STUB = """
globalThis.location={hash:"#/"};globalThis.addEventListener=()=>{};
globalThis.innerHeight=800;globalThis.scrollY=0;
globalThis.document={addEventListener:()=>{},querySelector:()=>null,
 querySelectorAll:()=>[],body:{scrollHeight:0},activeElement:null};
"""
RENDER_TAIL = """
const inp=JSON.parse(require("fs").readFileSync(process.argv[2],"utf8"));
const out={};
for(const [k,[fn,data]] of Object.entries(inp)){
 try{out[k]={html:({vDash,vRun,vScript,vAgent,vTask})[fn](data)}}
 catch(e){out[k]={err:String((e&&e.stack)||e)}}}
console.log(JSON.stringify(out));
"""


def _node(source, *args):
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "t.js")
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(source)
        extra = []
        for i, a in enumerate(args):
            q = os.path.join(d, "a%d.json" % i)
            with open(q, "w", encoding="utf-8") as fh:
                json.dump(a, fh)
            extra.append(q)
        proc = subprocess.run([NODE, p] + extra, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, timeout=60)
        out = proc.stdout.decode("utf-8", "replace")
        if proc.returncode != 0:
            raise AssertionError("node falló:\n" + out)
        return json.loads(out)


def run_js(snippet):
    """Ejecuta HELPERS + snippet en node y devuelve el JSON impreso."""
    return _node(HELPERS + "\n" + snippet + "\n")


def render(payloads):
    """{clave: [vista, payload]} -> {clave: {html|err}} ejecutado en node."""
    return _node(STUB + BODY + RENDER_TAIL, payloads)


VOID_TAGS = {"br", "hr", "img", "input", "meta", "link"}


class WellFormed(html.parser.HTMLParser):
    """Comprobador mínimo de anidamiento: la UI se inyecta con innerHTML y un
    tag sin cerrar se come el resto de la página en silencio."""

    def __init__(self):
        html.parser.HTMLParser.__init__(self)
        self.stack, self.bad = [], []

    def handle_starttag(self, tag, attrs):
        if tag not in VOID_TAGS:
            self.stack.append(tag)

    def handle_endtag(self, tag):
        if self.stack and self.stack[-1] == tag:
            self.stack.pop()
        else:
            self.bad.append("</%s> con pila %r" % (tag, self.stack[-3:]))
            while self.stack and self.stack.pop() != tag:
                pass

    @classmethod
    def check(cls, markup):
        p = cls()
        p.feed(markup)
        p.close()
        return p.bad + ["sin cerrar: " + t for t in p.stack]


class TestPageContract(unittest.TestCase):
    """La página tiene que seguir cableando lo que la API expone."""

    def test_script_view_is_routed_and_linked(self):
        self.assertIn(r"/^#\/run\/([^/]+)\/script$/", PAGE)
        self.assertIn('"/api/run/"+r.run+"/script"', PAGE)
        self.assertIn("/script\">📜 ver script", PAGE)
        # ...y la ruta de script va ANTES que el match genérico de run
        self.assertLess(PAGE.index(r"\/script$/"), PAGE.index(r"^#\/run\/(.+)$"))

    def test_script_is_out_of_the_2s_poll(self):
        self.assertIn(
            'r.v==="dash"||(r.v==="task"?data.state==="running":\n'
            '  (r.v!=="script"&&data.live))', PAGE)

    def test_title_beats_uid_in_the_history_table(self):
        self.assertLess(PAGE.index("<th>nombre</th>"), PAGE.index("<th>run</th>"))

    def test_degrades_when_the_run_has_no_name(self):
        self.assertIn("a.hasName?", PAGE)
        self.assertIn("d.hasName?", PAGE)
        self.assertIn("sin nombre</span>", PAGE)

    def test_the_missing_name_tag_does_not_talk_about_the_script(self):
        # hasName sólo sabe del NOMBRE: la etiqueta y su tooltip no pueden
        # afirmar nada del .js (eso es hasScript, un hecho aparte)
        self.assertIn("const NO_NAME=", PAGE)
        self.assertIn("const NO_SCRIPT=", PAGE)
        no_name = PAGE[PAGE.index("const NO_NAME="):PAGE.index("const NO_SCRIPT=")]
        self.assertNotIn("no conservó su script", no_name)
        self.assertIn("si lo conservó", no_name)   # hedge: no afirma que falte
        # ...y el enlace al script depende de hasScript, no de hasName
        self.assertIn("d.hasScript===false?", PAGE)

    def test_history_filter_widgets(self):
        for frag in ('id="hq"', 'id="hs"', 'id="hcount"', 'id="hempty"',
                     "function applyHistFilter()", "data-hay=", "data-status="):
            self.assertIn(frag, PAGE)
        # el filtro vive fuera del innerHTML (listeners delegados en document)
        self.assertIn('document.addEventListener("input"', PAGE)
        self.assertIn('setSelectionRange', PAGE)

    def test_live_run_paints_elapsed_and_agent_progress(self):
        self.assertIn("d.elapsedS!=null", PAGE)
        self.assertIn("a.elapsedS!=null", PAGE)
        self.assertIn("function agentProgress(d)", PAGE)
        self.assertIn("sin fases declaradas", PAGE)

    def test_prompt_preview_and_tooltips(self):
        self.assertIn("a.promptPreview?", PAGE)
        self.assertIn('class="dim grow" title="', PAGE)
        self.assertIn('class="aprompt" title="', PAGE)

    def test_no_duplicate_agent_id_when_label_is_null(self):
        # con label se pintan id + label; sin label, sólo el id (una vez)
        self.assertIn("a.label?", PAGE)
        self.assertIn("d.label?", PAGE)

    def test_details_state_and_autoscroll_survive(self):
        self.assertIn("details[open][data-id]", PAGE)
        self.assertIn("nearBottom", PAGE)

    def test_dash_has_a_subagent_sessions_section(self):
        self.assertIn("Subagentes", PAGE)
        self.assertIn("d.subagentSessions", PAGE)
        # cada card de sesión enlaza a la MISMA ruta de run (#/run/<id>):
        # vRun ya sabe pintar kind:"subagent-session"
        self.assertIn('href="#/run/', PAGE)

    def test_dash_has_a_flat_agents_section(self):
        self.assertIn("Agentes (plano)", PAGE)
        self.assertIn("d.flatAgents", PAGE)

    def test_dash_has_a_tasks_section(self):
        self.assertIn(">Tareas", PAGE)
        self.assertIn("d.tasks", PAGE)

    def test_task_view_is_routed_and_linked(self):
        self.assertIn(r"/^#\/task\/(.+)$/", PAGE)
        self.assertIn('"/api/task/"+r.task', PAGE)
        self.assertIn('data-task="', PAGE)

    def test_task_rows_navigate_via_the_delegated_click_handler(self):
        self.assertIn('tr[data-run],tr[data-task]', PAGE)
        self.assertIn('"#/task/"+tr.dataset.task', PAGE)

    def test_task_view_only_polls_while_running(self):
        self.assertIn('data.state==="running"', PAGE)


@unittest.skipUnless(NODE, "node no está en el PATH")
class TestPageJs(unittest.TestCase):
    """Los helpers puros de la SPA, ejecutados de verdad."""

    def test_token_scale_reaches_M_and_G(self):
        got = run_js("console.log(JSON.stringify("
                     "[0,999,1500,3539600,2400000000].map(fmtTok)))")
        self.assertEqual(got, ["0", "999", "1.5k", "3.5M", "2.4G"])

    def test_elapsed_seconds_formatting(self):
        got = run_js("console.log(JSON.stringify("
                     "[null,45,600,7200].map(fmtSec)))")
        self.assertEqual(got, ["—", "45s", "10m00s", "2h00m"])

    def test_highlight_never_breaks_the_escaping(self):
        got = run_js(r"""
const src = [
 "// comentario con < y & dentro",
 'const a = "x & y < z";',
 "/* bloque",
 "   multi < línea & */",
 "await agent({ n: 42, s: 'a\\'b' });",
 "parallel(() => log(`plantilla ${x} < y`));"].join("\n");
const h = hi(src);
const stripped = h.replace(/<span class="c-[a-z]+">/g, "")
                  .replace(/<\/span>/g, "");
const back = stripped.replace(/&lt;/g, "<").replace(/&gt;/g, ">")
                     .replace(/&amp;/g, "&");
console.log(JSON.stringify({
 roundtrip: back === src,
 // sobre el texto ya escapado no puede quedar ni un < ni un > sueltos
 noBareAngle: stripped.indexOf("<") < 0 && stripped.indexOf(">") < 0,
 kw: h.indexOf('<span class="c-kw">const</span>') >= 0,
 dsl: h.indexOf('<span class="c-dsl">agent</span>') >= 0
   && h.indexOf('<span class="c-dsl">parallel</span>') >= 0
   && h.indexOf('<span class="c-dsl">log</span>') >= 0,
 num: h.indexOf('<span class="c-num">42</span>') >= 0,
 str: h.indexOf('c-str">"x &amp; y &lt; z"') >= 0,
 com: h.indexOf('c-com">// comentario con &lt; y &amp; dentro') >= 0,
 blockCom: h.indexOf('c-com">/* bloque') >= 0}));
""")
        self.assertTrue(got["roundtrip"], got)
        self.assertTrue(got["noBareAngle"], got)
        for k in ("kw", "dsl", "num", "str", "com", "blockCom"):
            self.assertTrue(got[k], k)

    def test_entities_are_not_mistaken_for_code(self):
        # &amp;/&lt;/&gt; no llevan dígitos ni keywords: ningún patrón entra
        got = run_js(r"""
console.log(JSON.stringify(hi("a && b; x < 1;")));
""")
        self.assertIn("&amp;&amp;", got)
        self.assertIn("&lt;", got)
        self.assertNotIn('<span class="c-num">1</span>;&', got)

    def test_task_dot_and_label_cover_the_ended_state(self):
        # 'ended' (tarea 18/v0.4.x): sin notificación Y sin escritura
        # reciente -- terminó o se abandonó, no sabemos cómo. El punto tiene
        # que ser DIM (ni pulso vivo ni color de éxito/fallo, "no sé") y su
        # etiqueta la misma que _bg_task_state_label('ended') del inspector.
        # Slice propio (no HELPERS: TASK_STATE_LABEL/taskDotOf viven DESPUÉS
        # de 'function route(', fuera de ese rango) -- son puros, no
        # necesitan esc()/el resto de helpers ni el STUB de DOM.
        src = PAGE[PAGE.index("const TASK_STATE_LABEL="):
                  PAGE.index("function vDash(")]
        got = _node(src + """
console.log(JSON.stringify({
 dots: ["running","done","failed","ended"].map(taskDotOf),
 endedLabel: taskStateLabel("ended")}));
""")
        self.assertEqual(got["dots"],
                         ["dot-run pulse", "dot-ok", "dot-err", "dot-dim"])
        self.assertEqual(got["endedLabel"], "◌ finalizada")


@unittest.skipUnless(NODE, "node no está en el PATH")
class TestPageRender(unittest.TestCase):
    """Las vistas, ejecutadas con payloads de verdad de la API."""

    @classmethod
    def setUpClass(cls):
        cls.web = fixtures.load_web()
        cls.tmp = tempfile.TemporaryDirectory()
        # tmp_root propio y aislado (tarea 14): api_index()/api_task() se
        # llaman aquí en proceso (sin servidor HTTP de por medio), pero el
        # riesgo de host-state es el mismo -- sin tmp_root explícito
        # discover_bg_tasks() autodetectaría el /tmp/claude-* real.
        cls.tmproot = tempfile.TemporaryDirectory()
        cls.root = fixtures.build_tree(cls.tmp.name, cls.tmproot.name)
        _add_command_injection_task(cls.root, cls.tmproot.name)
        _add_ended_task(cls.tmproot.name)
        w = cls.web.ws.ACTIVE_WINDOW_SEC
        pay = {
            "dash": ["vDash", cls.web.api_index(cls.root, w,
                                                tmp_root=cls.tmproot.name)],
            "task-done": ["vTask", cls.web.api_task(
                cls.root, cls.tmproot.name, w, fixtures.TASK_DONE_ID)],
            "task-running": ["vTask", cls.web.api_task(
                cls.root, cls.tmproot.name, w, fixtures.TASK_RUNNING_ID)],
            "task-xss": ["vTask", cls.web.api_task(
                cls.root, cls.tmproot.name, w, XSS_TASK_ID)],
            "task-ended": ["vTask", cls.web.api_task(
                cls.root, cls.tmproot.name, w, ENDED_TASK_ID)],
            "run-live": ["vRun", cls.web.api_run(cls.root, w, "wf_live01")],
            "run-final": ["vRun", cls.web.api_run(cls.root, w, "wf_final01")],
            "script-ok": ["vScript",
                          cls.web.api_script(cls.root, w, "wf_live01")],
            "script-none": ["vScript",
                            cls.web.api_script(cls.root, w, "wf_final01")],
            "agent": ["vAgent", cls.web.api_agent(cls.root, w, "wf_live01",
                                                  "alive2")],
            "agent-broken": ["vAgent", cls.web.api_agent(cls.root, w,
                                                         "wf_live01",
                                                         "abroken")],
            "run-subsession": ["vRun", cls.web.api_run(
                cls.root, w, fixtures.SUB_SESSION)],
            # DONE y RUNNING a propósito, no sólo uno: pinnean las dos
            # direcciones de 'live' (F1 del review de la tarea 9 — el done
            # se pintaba como "en curso" por un 'live: True' hardcodeado).
            "agent-sub": ["vAgent", cls.web.api_agent(
                cls.root, w, fixtures.SUB_SESSION, fixtures.SUB_DONE_AGENT)],
            "agent-sub-running": ["vAgent", cls.web.api_agent(
                cls.root, w, fixtures.SUB_SESSION,
                fixtures.SUB_RUNNING_AGENT)],
        }
        # alive2 sin 'ROLE:' en el prompt -> label null (el caso normal de los
        # workflows reales, cuyos prompts empiezan por 'PROJECT:')
        with open(os.path.join(cls.root, "-home-user-proj", "sess-bbb",
                               "subagents", "workflows", "wf_live01",
                               "agent-alive2.jsonl"), "w",
                  encoding="utf-8") as fh:
            fh.write(fixtures.jl(
                {"type": "user", "agentId": "alive2",
                 "message": {"role": "user", "content": "PROJECT: x\n Haz X"},
                 "timestamp": fixtures.TS.format(0)},
                {"type": "assistant", "agentId": "alive2",
                 "message": {"usage": {"output_tokens": 10},
                             "content": [{"type": "text", "text": "ok"}]},
                 "timestamp": fixtures.TS.format(2)}))
        pay["run-nolabel"] = ["vRun", cls.web.api_run(cls.root, w,
                                                      "wf_live01")]
        # .js persistido que NO declara name: sin nombre pero CON script — los
        # dos hechos que la cabecera confundía en una sola etiqueta
        js = os.path.join(cls.root, "-home-user-proj", "sess-bbb",
                          "workflows", "scripts", "wf-x-wf_live01.js")
        with open(js, "w", encoding="utf-8") as fh:
            fh.write("export const meta = { description: 'sin name',"
                     " phases: [ { title: 'Scan' } ] }\n")
        pay["run-noname"] = ["vRun", cls.web.api_run(cls.root, w, "wf_live01")]
        # sin el .js persistido el run vivo se queda sin nombre Y sin fases:
        # es el caso real que dejaba la cabecera muda
        os.remove(js)
        pay["run-bare"] = ["vRun", cls.web.api_run(cls.root, w, "wf_live01")]
        pay["dash-bare"] = ["vDash", cls.web.api_index(
            cls.root, w, tmp_root=cls.tmproot.name)]
        cls.pay = pay
        cls.out = render(pay)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()
        cls.tmproot.cleanup()

    def html(self, key):
        v = self.out[key]
        self.assertNotIn("err", v, "%s reventó: %s" % (key, v.get("err")))
        return v["html"]

    def test_every_view_renders_well_formed_html(self):
        for k in self.out:
            bad = WellFormed.check(self.html(k))
            self.assertEqual(bad, [], "%s: %s" % (k, bad))

    def test_live_run_without_phases_shows_agent_progress(self):
        self.assertEqual(self.pay["run-bare"][1]["phases"], [])
        h = self.html("run-bare")
        self.assertIn('<div class="bar">', h)
        # 3 agentes: alive1, alive2 y abroken — el censo del run vivo son sus
        # transcripts en disco, no las líneas de su journal
        self.assertIn("/3 agentes", h)
        self.assertIn("sin fases declaradas", h)
        # con fases manda el stepper, no la barra
        self.assertNotIn('<div class="bar">', self.html("run-live"))

    def test_live_run_paints_elapsed_not_a_dash(self):
        h = self.html("run-live")
        self.assertIn("en curso</span>", h)
        self.assertIn("⏱ ", h)

    def test_uid_is_secondary_when_there_is_a_title(self):
        h = self.html("dash")
        self.assertIn('<strong class="ctitle" title="live-audit">', h)
        self.assertIn('<div class="uid">wf_live01</div>', h)
        # el uid de un run con nombre no se disfraza de título
        self.assertNotIn('ctitle mono" title="wf_live01"', h)

    def test_uid_is_the_title_only_when_there_is_no_name(self):
        h = self.html("dash-bare")
        self.assertIn('ctitle mono" title="wf_live01"', h)
        # el dashboard sólo sabe del nombre: no puede hablar del .js
        self.assertIn(">sin nombre</span>", h)
        self.assertNotIn("sin script", h)

    def test_no_name_and_no_script_are_two_different_labels(self):
        con_js = self.html("run-noname")       # sin nombre, CON script
        self.assertFalse(self.pay["run-noname"][1]["hasName"])
        self.assertTrue(self.pay["run-noname"][1]["hasScript"])
        self.assertIn(">sin nombre</span>", con_js)
        self.assertNotIn(">sin script</span>", con_js)
        self.assertIn('/script">📜 ver script', con_js)

        sin_js = self.html("run-bare")         # sin nombre y SIN script
        self.assertFalse(self.pay["run-bare"][1]["hasScript"])
        self.assertIn(">sin nombre</span>", sin_js)
        self.assertIn(">sin script</span>", sin_js)
        self.assertNotIn("📜 ver script", sin_js)   # no se enlaza a una vista vacía

    def test_a_named_run_keeps_the_script_link(self):
        h = self.html("run-live")
        self.assertTrue(self.pay["run-live"][1]["hasScript"])
        self.assertIn('/script">📜 ver script', h)
        self.assertNotIn("sin nombre", h)
        self.assertNotIn("sin script", h)

    def test_agent_id_is_painted_once_when_label_is_null(self):
        h = self.html("run-nolabel")
        self.assertIsNone(
            next(a for a in self.pay["run-nolabel"][1]["agents"]
                 if a["agentId"] == "alive2")["label"])
        self.assertIn('<strong class="mono">alive2</strong>', h)
        self.assertEqual(h.count(">alive2<"), 1)      # una vez, no dos
        self.assertNotIn("<strong></strong>", h)
        # y con label sí se pintan los dos, cada uno en su jerarquía
        self.assertIn('aid">alive2</span><strong>buscador de campos</strong>',
                      self.html("run-live"))

    def test_truncated_cells_carry_a_tooltip(self):
        h = self.html("run-live")
        self.assertIn('class="dim grow" title="área analizada"', h)
        self.assertIn('class="aprompt" title="ROLE: buscador de campos', h)

    def test_script_view_numbers_lines_and_highlights(self):
        h = self.html("script-ok")
        self.assertIn('<pre class="gutter">1\n2</pre>', h)
        self.assertIn('c-kw">export</span>', h)
        self.assertIn("c-str", h)

    def test_script_view_is_honest_when_there_is_none(self):
        h = self.html("script-none")
        self.assertIn("no conservó", h)
        self.assertNotIn('<div class="code">', h)

    def test_agent_view_survives_a_corrupt_transcript(self):
        self.assertIn("ilegible", self.html("agent-broken"))

    def test_dash_paints_subagent_sessions_and_flat_agents(self):
        h = self.html("dash")
        self.assertIn(">Subagentes", h)
        self.assertIn(">Agentes (plano)", h)
        self.assertIn(fixtures.SUB_SESSION, h)
        self.assertIn('href="#/run/%s"' % fixtures.SUB_SESSION, h)
        # los tres subagentes puros de la sesión fixture aparecen en la
        # tabla plana, cruzados con al menos un agente de workflow
        self.assertIn(fixtures.SUB_DONE_AGENT, h)
        self.assertIn("alive1", h)

    def test_dash_paints_the_tasks_section_with_all_three_states(self):
        h = self.html("dash")
        self.assertIn(">Tareas", h)
        self.assertIn(fixtures.TASK_DONE_ID, h)
        self.assertIn(fixtures.TASK_FAILED_ID, h)
        self.assertIn(fixtures.TASK_RUNNING_ID, h)
        self.assertIn('data-task="%s"' % fixtures.TASK_DONE_ID, h)
        self.assertIn(fixtures.TASK_DONE_CMD, h)

    def test_dash_escapes_a_task_command_containing_angle_brackets(self):
        h = self.html("dash")
        self.assertIn(XSS_TASK_ID, h)
        # el comando crudo con '<script>' NUNCA debe aparecer sin escapar
        self.assertNotIn("<script>alert(1)</script>", h)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", h)

    def test_dash_shows_the_ended_task_in_reciente_not_en_curso(self):
        # tarea 18/v0.4.x: una tarea 'ended' (regresión del bug real) tiene
        # que aparecer en el dashboard -- pero en "Reciente", nunca en
        # "▶ En curso" (esa lane sólo cuenta 'running', ver tasksRunning en
        # vDash). taskRow() la pinta con dot-dim, nunca dot-run.
        self.assertEqual(self.pay["dash"][1]["tasks"][
            [t["taskid"] for t in self.pay["dash"][1]["tasks"]]
            .index(ENDED_TASK_ID)]["state"], "ended")
        h = self.html("dash")
        self.assertIn(ENDED_TASK_ID, h)
        # '<span class="eyebrow">Tareas</span>' marca el ARRANQUE de la lane
        # de tareas -- el ribbon de arriba también dice "Tareas" (contador),
        # así que anclamos por esta cabecera propia, no por la primera
        # aparición cualquiera de la palabra.
        lane_start = h.index('<span class="eyebrow">Tareas</span>')
        lane_curso = h.index("▶ En curso", lane_start)
        lane_reciente = h.index("Reciente", lane_curso)
        self.assertLess(lane_start, lane_curso)
        self.assertLess(lane_curso, lane_reciente)
        # la fila de la tarea ended cae DESPUÉS de "Reciente" (tabla propia),
        # no en la tabla de "En curso" que la precede.
        self.assertGreater(h.index(ENDED_TASK_ID), lane_reciente)

    def test_task_view_shows_command_state_exit_and_output_tail(self):
        h = self.html("task-done")
        self.assertEqual(self.pay["task-done"][1]["state"], "done")
        self.assertIn(fixtures.TASK_DONE_ID, h)
        self.assertIn(fixtures.TASK_DONE_CMD, h)
        self.assertIn("hecho", h)
        self.assertNotIn('class="err"', h)

    def test_task_view_of_a_running_task_has_no_exit_code(self):
        h = self.html("task-running")
        self.assertEqual(self.pay["task-running"][1]["exit"], None)
        self.assertIn(fixtures.TASK_RUNNING_ID, h)
        self.assertIn("todavia", h)

    def test_task_view_of_an_ended_task_shows_the_neutral_label(self):
        # tarea 18/v0.4.x: vTask('ended') no puede decir "en curso" (mentira,
        # ver el bug real) ni "terminada"/"fallida" (no lo sabemos -- nunca
        # leemos el contenido del .output en el censo).
        self.assertEqual(self.pay["task-ended"][1]["state"], "ended")
        h = self.html("task-ended")
        self.assertIn(ENDED_TASK_ID, h)
        self.assertIn("finalizada", h)
        self.assertNotIn("en curso", h)

    def test_task_view_escapes_a_command_with_angle_brackets(self):
        h = self.html("task-xss")
        self.assertIn(XSS_TASK_ID, h)
        self.assertNotIn("<script>alert(1)</script>", h)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", h)
        # el propio output ('<b>hecho</b>') tampoco se interpreta como marcado
        self.assertNotIn("<b>hecho</b>", h)
        self.assertIn("&lt;b&gt;hecho&lt;/b&gt;", h)

    def test_subagent_session_renders_through_the_run_view(self):
        # vRun no necesita saber de sesiones: la misma vista pinta un run de
        # Workflow y una sesión de subagentes puros porque el backend ya
        # entrega la MISMA forma de payload
        h = self.html("run-subsession")
        self.assertIn(fixtures.SUB_SESSION, h)
        self.assertIn(fixtures.SUB_DONE_AGENT, h)
        self.assertIn(fixtures.SUB_RUNNING_AGENT, h)
        self.assertIn(fixtures.SUB_SILENT_AGENT, h)
        self.assertIn(">sin script</span>", h)   # nunca hay .js de subagentes
        self.assertIn('<div class="bar">', h)    # sin fases -> agentProgress

    def test_subagent_transcript_renders_through_the_agent_view(self):
        h = self.html("agent-sub")
        self.assertIn("busca campos", h)
        self.assertNotIn("class=\"err\"", h)

    def test_agent_view_never_lies_about_a_done_subagent_being_live(self):
        # F1 del review de la tarea 9: 'live' venía hardcodeado a True en el
        # payload -> vAgent pintaba "en curso" con dot-run pulse sobre un
        # subagente que ya había terminado. Con el fix, sólo el que SIGUE en
        # marcha lleva ese marcador.
        done = self.html("agent-sub")
        running = self.html("agent-sub-running")
        self.assertNotIn("en curso", done)
        self.assertNotIn('dot dot-run pulse', done)
        self.assertIn("en curso", running)
        self.assertIn('dot dot-run pulse', running)


@unittest.skipUnless(NODE, "node no está en el PATH")
class TestHistoryFilter(unittest.TestCase):
    """applyHistFilter() sobre un DOM falso: el filtro tiene que filtrar."""

    ROWS = [{"run": "wf_a", "status": "completed", "hay": "audit-deps wf_a"},
            {"run": "wf_b", "status": "killed", "hay": "audit-web wf_b"},
            {"run": "wf_c", "status": "completed", "hay": "review-pr wf_c"}]
    TAIL = """
const rows=JSON.parse(require("fs").readFileSync(process.argv[2],"utf8"))
 .map(r=>({dataset:r,style:{}}));
document.querySelectorAll=()=>rows;
const vis=()=>rows.filter(r=>r.style.display!=="none").map(r=>r.dataset.run);
const res={};
histQuery="audit";histStatus="";applyHistFilter();res.byName=vis();
histQuery="";histStatus="killed";applyHistFilter();res.byStatus=vis();
histQuery="WF_A";histStatus="completed";applyHistFilter();res.both=vis();
histQuery="nada";histStatus="";applyHistFilter();res.none=vis();
histQuery="";histStatus="";applyHistFilter();res.cleared=vis();
console.log(JSON.stringify(res));
"""

    def test_filters_by_name_status_and_both(self):
        got = _node(STUB + BODY + self.TAIL, self.ROWS)
        self.assertEqual(got["byName"], ["wf_a", "wf_b"])
        self.assertEqual(got["byStatus"], ["wf_b"])
        self.assertEqual(got["both"], ["wf_a"])      # búsqueda sin mayúsculas
        self.assertEqual(got["none"], [])
        self.assertEqual(got["cleared"], ["wf_a", "wf_b", "wf_c"])
