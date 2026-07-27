"""Blindaje: los datos los escribe OTRO proceso y ninguno de sus campos es
un contrato.

La convención del repo es que leer un fichero a medio escribir —o escrito por
una versión del CLI que no conocemos— no puede reventar nunca: se ignora lo
ilegible, se dice "no sé" y se sigue. Este fichero fija los siete agujeros que
la revisión adversarial encontró en esa promesa, cada uno con la vista que
tumbaba. Seis reventaban de verdad; el séptimo —el fallback al mtime en el
accesor de actividad— no revienta: MIENTE, que es el otro modo de fallo que
este monitor existe para no tener.

El patrón común: un `except` que sólo mira (OSError, ValueError) mientras el
fallo real es de TIPO (TypeError, AttributeError, 'unhashable type'). Ésos no
se capturan en ningún sitio y suben hasta el hilo del handler HTTP, que muere
SIN responder —ni siquiera un 500— dejando al cliente con la conexión cortada.
Varios cuelgan de discover_active() o de run_to_dict(), o sea de /api/index y
/api/run, que el dashboard repregunta cada 2 s: un solo campo con el tipo
cambiado deja la página en blanco. Al final va la red que hay DEBAJO de todo
esto (el catch-all del handler), que es un backstop y nunca una excusa para
saltarse la guarda.
"""
import io
import json
import os
import tempfile
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stdout

import fixtures
import test_page          # arnés de node + comprobador de HTML bien formado

web = fixtures.load_web()
ws = web.ws

PROJ = "-home-user-proj"


# --- helpers de árbol -------------------------------------------------------
def _mk(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    return path


def write_text(path, text):
    with open(_mk(path), "w", encoding="utf-8") as fh:
        fh.write(text)


def write_bytes(path, data):
    with open(_mk(path), "wb") as fh:
        fh.write(data)


def final_journal(root, run_id, session="sess-fin", **over):
    """Journal FINAL mínimo pero completo, con los campos que se pintan."""
    j = {"runId": run_id, "workflowName": "run-" + run_id,
         "status": "completed", "startTime": 1785000000000,
         "durationMs": 60000, "agentCount": 1, "totalTokens": 100,
         "totalToolCalls": 2, "taskId": "t1", "defaultModel": "m",
         "summary": "s", "logs": [], "phases": [{"title": "Fase 1"}],
         "workflowProgress": [], "result": None}
    j.update(over)
    path = os.path.join(root, PROJ, session, "workflows", run_id + ".json")
    write_text(path, json.dumps(j, ensure_ascii=False))
    return j, path


def agent_entry(**over):
    a = {"type": "workflow_agent", "index": 1, "agentId": "a1",
         "label": "uno", "state": "completed", "phaseIndex": 1,
         "phaseTitle": "Fase 1", "tokens": 10, "toolCalls": 1,
         "model": "m", "lastToolName": "Read", "lastToolSummary": "/x.py",
         "resultPreview": "ok", "promptPreview": "haz x",
         "startedAt": 1785000000000}
    a.update(over)
    return a


def live_run(root, run_id="wf_live99", session="sess-live", events=(),
             agents=()):
    """Run VIVO: dir con journal.jsonl y los transcripts que se le pasen.

    `agents` = [(agentId, lineas_del_transcript)]. Sin journal final: es lo que
    hace que discover_active() lo considere en marcha.
    """
    d = os.path.join(root, PROJ, session, "subagents", "workflows", run_id)
    write_text(os.path.join(d, "journal.jsonl"), fixtures.jl(*events))
    for aid, lines in agents:
        write_text(os.path.join(d, "agent-%s.jsonl" % aid), lines)
    return d


def render(fn, *a, **kw):
    buf = io.StringIO()
    with redirect_stdout(buf):
        fn(*a, **kw)
    return buf.getvalue()


class TreeCase(unittest.TestCase):
    """Árbol propio por test + cachés limpias.

    Las cachés se limpian porque son de módulo y viven entre tests: dos
    árboles temporales distintos podrían reutilizar una ruta con el mismo
    sello y hacer pasar un test con el valor cacheado del anterior.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        # tmp_root propio y aislado (tarea 14): serve() acaba sirviendo
        # /api/index, que ahora también censa tareas background -- sin
        # --tmp-root/tmp_root explícito discover_bg_tasks() autodetectaría
        # el /tmp/claude-* REAL de la máquina que corre los tests.
        self.tmproot = tempfile.TemporaryDirectory()
        ws.JSON_CACHE.clear()
        ws.TRANSCRIPT_CACHE.clear()

    def tearDown(self):
        self.tmp.cleanup()
        self.tmproot.cleanup()

    def serve(self):
        srv, base = fixtures.start_server(web, self.root,
                                          tmp_root=self.tmproot.name)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return base


# --- 1. read_json_retry sin errors="replace" -------------------------------
class TestByteInvalidoEnUnJournalFinal(TreeCase):
    """Un byte inválido borraba el run ENTERO del histórico, en silencio.

    read_json_retry fijaba encoding="utf-8" pero no errors="replace", así que
    un byte que no es UTF-8 sube UnicodeDecodeError -> es un ValueError -> lo
    traga el except del bucle de reintentos -> tres vueltas -> __error__ ->
    is_journal() dice que no -> discover() se lo salta. El mismo modo de fallo
    que el commit del encoding vino a matar, entrando por la otra puerta.
    """

    def setUp(self):
        super().setUp()
        j, self.path = final_journal(self.root, "wf_bad01")
        # journal COMPLETO y bien formado salvo UN byte imposible en UTF-8,
        # dentro de una cadena (un fichero copiado a medias, un journal
        # pillado mientras se escribía)
        raw = json.dumps(j, ensure_ascii=False).encode("utf-8")
        self.raw = raw.replace(b'"run-wf_bad01"', b'"run-\xffbad01"')
        write_bytes(self.path, self.raw)

    def test_the_journal_is_read_not_discarded(self):
        got = ws.read_json_retry(self.path)
        self.assertNotIn("__error__", got,
                         "un byte inválido tira el journal entero")
        self.assertEqual(got["runId"], "wf_bad01")

    def test_only_the_bad_byte_is_lost(self):
        """Perder un carácter es aceptable; perder el run, no."""
        got = ws.read_json_retry(self.path)
        self.assertEqual(got["workflowName"], "run-�bad01")
        self.assertEqual(got["status"], "completed")

    def test_discover_still_finds_the_run(self):
        self.assertEqual([j["runId"] for j, _ in ws.discover(self.root)],
                         ["wf_bad01"])

    def test_the_api_still_serves_it(self):
        base = self.serve()
        idx = fixtures.get_json(base, "/api/index")
        self.assertEqual([h["runId"] for h in idx["history"]], ["wf_bad01"])
        self.assertEqual(fixtures.get_json(base, "/api/run/wf_bad01")["runId"],
                         "wf_bad01")

    def test_a_truly_broken_json_is_still_an_error_not_a_crash(self):
        """GUARDA: 'replace' no puede convertir basura en un journal válido."""
        p = os.path.join(self.root, PROJ, "s", "workflows", "wf_x.json")
        write_bytes(p, b"{esto no es json\xff")
        got = ws.read_json_retry(p, tries=1)
        self.assertIn("__error__", got)


class TestContratoDeLectores(unittest.TestCase):
    """CLAUDE.md declara que TODO lector abre con errors='replace' y captura
    (OSError, ValueError). Se comprueba sobre el AST, no sobre el texto: un
    open() citado en un docstring no es una llamada."""

    def test_every_text_open_replaces_bad_bytes(self):
        import ast
        here = os.path.dirname(os.path.abspath(__file__))
        for name in ("bg-monitor.py", "bg-web.py"):
            path = os.path.join(here, "..", "scripts", name)
            with open(path, "r", encoding="utf-8") as fh:
                tree = ast.parse(fh.read(), filename=path)
            for node in ast.walk(tree):
                if not (isinstance(node, ast.Call)
                        and isinstance(node.func, ast.Name)
                        and node.func.id == "open"):
                    continue
                mode = ""
                if len(node.args) > 1 and isinstance(node.args[1], ast.Constant):
                    mode = str(node.args[1].value)
                if "b" in mode or "w" in mode or "a" in mode:
                    continue          # binario o escritura: no decodifica nada
                kwargs = {k.arg for k in node.keywords}
                self.assertIn(
                    "errors", kwargs,
                    "%s:%d lee texto sin errors='replace': un byte inválido "
                    "sube UnicodeDecodeError y descarta el fichero entero"
                    % (name, node.lineno))


# --- 2. 'index': null en un agente ------------------------------------------
class TestIndiceIlegibleEnUnAgente(TreeCase):
    """`sorted(agents, key=lambda x: x.get("index", 0))` con un index nulo:
    «'<' not supported between instances of 'NoneType' and 'int'».

    Tumbaba los tres renderers del CLI y —vía run_to_dict— /api/run/<id>, donde
    ni siquiera salía un 500: moría el hilo del handler.
    """

    def setUp(self):
        super().setUp()
        sin_index = agent_entry(agentId="sin", label="sin", state="running")
        del sin_index["index"]                       # agente SIN el campo
        self.j, self.path = final_journal(
            self.root, "wf_idx01", agentCount=4,
            workflowProgress=[
                {"type": "workflow_phase", "index": 1, "title": "Fase 1"},
                agent_entry(index=2, agentId="dos", label="dos"),
                agent_entry(index=None, agentId="nulo", label="nulo"),
                agent_entry(index="1", agentId="uno", label="uno"),
                sin_index,
            ])

    def ids(self):
        return [a["agentId"] for a in ws.run_to_dict(self.j, self.path)["agents"]]

    def test_run_to_dict_does_not_explode(self):
        self.assertEqual(len(self.ids()), 4)

    def test_the_numbered_ones_keep_their_order(self):
        """'1' escrito como texto es un dato, no basura: se ordena con el 2."""
        got = self.ids()
        self.assertEqual(got[:2], ["uno", "dos"])

    def test_the_unreadable_ones_go_last_in_arrival_order(self):
        """No se les inventa un puesto entre los numerados; sorted es estable,
        así que conservan el orden en que venían."""
        self.assertEqual(self.ids()[2:], ["nulo", "sin"])

    def test_the_text_renderer_prints_every_agent(self):
        out = render(ws.render_run, self.j, self.path)
        for aid in ("uno", "dos", "nulo", "sin"):
            self.assertIn(aid, out)

    def test_the_markdown_renderer_prints_every_agent(self):
        out = render(ws.render_run_md, self.j, self.path)
        for aid in ("uno", "dos", "nulo", "sin"):
            self.assertIn(aid, out)

    def test_the_api_answers_with_the_agents(self):
        base = self.serve()
        d = fixtures.get_json(base, "/api/run/wf_idx01")
        self.assertEqual(len(d["agents"]), 4)
        self.assertEqual([a["agentId"] for a in d["agents"]][:2],
                         ["uno", "dos"])

    def test_the_key_is_total_over_any_garbage(self):
        """GUARDA de la clave misma: ninguna combinación puede ser TypeError."""
        raros = [{"index": None}, {"index": [1]}, {"index": {"a": 1}},
                 {"index": "no"}, {"index": 3}, {"index": "4"},
                 {"index": float("nan")}, {"index": True}, {}, "ni un dict"]
        got = sorted(raros, key=ws.agent_order_key)
        self.assertEqual(len(got), len(raros))


class TestFaseIlegible(TreeCase):
    """Mismo tipo de campo, misma consecuencia: un 'index' de fase o un
    'phaseIndex' que no son hashables suben 'unhashable type' dentro de
    phase_progress(), que también cuelga de /api/run/<id>."""

    def test_phase_progress_survives_unhashable_indexes(self):
        j, p = final_journal(
            self.root, "wf_ph01",
            phases="no soy una lista",
            workflowProgress=[
                {"type": "workflow_phase", "index": ["1"], "title": "rara"},
                {"type": "workflow_phase", "index": 1, "title": "buena"},
                agent_entry(phaseIndex={"a": 1}),
                agent_entry(agentId="a2", phaseIndex=1),
            ])
        pp = ws.phase_progress(j)
        self.assertEqual([ph["title"] for ph in pp], ["buena"])
        self.assertEqual(pp[0]["total"], 1)
        self.assertIn("a2", render(ws.render_run_md, j, p))


# --- 3. agentId que no es una cadena ----------------------------------------
class TestAgentIdConTipoRaro(TreeCase):
    """Un agentId numérico -> TypeError; una lista o un dict -> 'unhashable
    type'. Cualquiera de los tres se lleva por delante discover_active()
    ENTERO (no ese run: todos), y con él /api/index cada 2 s: dashboard en
    blanco."""

    def setUp(self):
        super().setUp()
        live_run(self.root, events=[
            {"type": "started", "agentId": 123},
            {"type": "started", "agentId": ["a"]},
            {"type": "started", "agentId": {"x": 1}},
            {"type": "started", "agentId": "abueno"},
            {"type": "result", "agentId": 123, "result": {"summary": "x"}},
        ], agents=[("abueno", fixtures.transcript_lines("abueno"))])

    def model(self):
        ms = ws.discover_active(self.root)
        self.assertEqual(len(ms), 1)
        return ms[0]

    def test_discover_active_survives_all_three(self):
        self.assertEqual(self.model()["order"], ["abueno"])

    def test_the_good_agent_is_not_collateral_damage(self):
        m = self.model()
        self.assertEqual(m["running"], ["abueno"])
        self.assertEqual(m["details"]["abueno"]["type"], "—")

    def test_the_dashboard_still_answers(self):
        base = self.serve()
        card = fixtures.get_json(base, "/api/index")["active"][0]
        self.assertEqual(card["agents"], 1)

    def test_the_live_views_print_it(self):
        ms = ws.discover_active(self.root)
        self.assertIn("abueno", render(ws.print_active_text, ms))
        self.assertIn("abueno", render(ws.print_active_md, ms))


# --- 4. el parser de transcripts frente a un registro con tipos raros -------
BAD_USAGE = fixtures.jl(
    {"type": "user", "message": {"content": "ROLE: x\nhaz x"},
     "timestamp": "2026-07-23T10:00:00.000Z"},
    # output_tokens como TEXTO: `0 + '50'` es TypeError
    {"type": "assistant", "timestamp": "2026-07-23T10:00:01.000Z",
     "message": {"usage": {"output_tokens": "50"},
                 "content": [{"type": "tool_use", "id": "t1", "name": "Read",
                              "input": {"file_path": "/x.py"}}]}},
    # output_tokens que no es ni un número escrito: cuenta 0, no revienta
    {"type": "assistant", "timestamp": "2026-07-23T10:00:02.000Z",
     "message": {"usage": {"output_tokens": {"total": 9}},
                 "content": [{"type": "tool_use", "id": "t2", "name": "Grep",
                              "input": {"pattern": "x"}}]}},
    # 'text' que no es texto: b.get("text","").strip() era AttributeError
    {"type": "assistant", "timestamp": "2026-07-23T10:00:03.000Z",
     "message": {"content": [{"type": "text", "text": 123}]}},
)


class TestTranscriptConTiposRaros(TreeCase):
    def setUp(self):
        super().setUp()
        self.d = live_run(self.root, agents=[("araro", BAD_USAGE)])
        self.tpath = os.path.join(self.d, "agent-araro.jsonl")

    def test_a_token_count_written_as_text_counts(self):
        s = ws.summarize_agent_transcript(self.tpath)
        self.assertNotIn("__error__", s)
        self.assertEqual(s["out_tokens"], 50)

    def test_the_rest_of_the_record_is_not_thrown_away(self):
        """El registro con el usage raro TAMBIÉN traía una tool: contarla es
        justo lo que separa 'blindar' de 'tragarse el registro entero'."""
        s = ws.summarize_agent_transcript(self.tpath)
        self.assertEqual([n for n, _ in s["tools"]], ["Read", "Grep"])

    def test_both_parsers_survive_the_same_file(self):
        """PARIDAD: los dos parsers leen los MISMOS ficheros. El de la web ya
        tenía el try dentro del bucle; el del inspector no, y por eso este
        transcript mataba discover_active() y sobrevivía en /api/.../agent."""
        full = web.parse_transcript_full(self.tpath)
        self.assertIsNone(full["error"])
        s = ws.summarize_agent_transcript(self.tpath)
        self.assertNotIn("__error__", s)

    def test_the_live_view_survives(self):
        ms = ws.discover_active(self.root)
        self.assertEqual(ms[0]["order"], ["araro"])
        self.assertIn("araro", render(ws.print_active_md, ms))

    def test_the_dashboard_survives(self):
        base = self.serve()
        d = fixtures.get_json(base, "/api/run/wf_live99")
        self.assertEqual(d["agents"][0]["tokens"], 50)


class TestAsNumber(unittest.TestCase):
    """La regla de conversión, en un sitio: un número escrito como texto es un
    dato; lo demás es "no sé" y devuelve el default."""

    def test_numbers_and_numeric_text_pass(self):
        for v, want in ((5, 5), (5.5, 5.5), ("50", 50), (" 7 ", 7),
                        ("2.5", 2.5), (-3, -3)):
            self.assertEqual(ws.as_number(v, None), want, repr(v))

    def test_everything_else_is_the_default(self):
        for v in (None, "", "x", [], {}, (1,), True, False,
                  float("nan"), float("inf"), "nan", "inf"):
            self.assertEqual(ws.as_number(v, "?"), "?", repr(v))


# --- 5. workflowProgress que no es una lista --------------------------------
class TestProgresoQueNoEsLista(TreeCase):
    """`for e in 7` es TypeError y mataba /api/run/<id>; con un dict no
    reventaba pero devolvía 0 agentes EN SILENCIO, que es peor: la ausencia se
    lee como un hecho ("este run no tuvo agentes")."""

    def journal(self, wp):
        return final_journal(self.root, "wf_wp01", agentCount=3,
                             workflowProgress=wp)

    def test_a_scalar_does_not_crash_the_readers(self):
        j, p = self.journal(7)
        self.assertEqual(ws.agents_of(j), [])
        self.assertEqual(ws.run_to_dict(j, p)["agents"], [])
        # las fases declaradas en 'phases' se siguen listando (eso sí se lee),
        # con 0 agentes dentro porque no hay ninguno legible
        self.assertEqual([ph["total"] for ph in ws.phase_progress(j)], [0])

    def test_a_dict_does_not_crash_them_either(self):
        """GUARDA (no falla al revertir): un dict nunca reventó, y por eso era
        el caso PEOR — lo que se le añade es la explicación, que sí la fija
        test_it_says_why_instead_of_showing_zero_agents."""
        j, p = self.journal({"a": 1})
        self.assertEqual(ws.agents_of(j), [])
        self.assertEqual(ws.run_to_dict(j, p)["agents"], [])

    def test_it_says_why_instead_of_showing_zero_agents(self):
        j, p = self.journal(7)
        self.assertIn("workflowProgress ilegible",
                      ws.run_to_dict(j, p)["progressError"])
        self.assertIn("⚠", render(ws.render_run, j, p))
        self.assertIn("⚠", render(ws.render_run_md, j, p))

    def test_an_empty_list_is_not_an_error(self):
        """GUARDA: un run sin agentes registrados es NORMAL y no se marca."""
        j, p = self.journal([])
        self.assertIsNone(ws.run_to_dict(j, p)["progressError"])
        self.assertNotIn("⚠", render(ws.render_run_md, j, p))

    def test_the_api_answers_200_with_the_error_in_a_field(self):
        """Un error de DATOS es un campo, no un status —y desde luego no un
        hilo muerto."""
        self.journal(7)
        base = self.serve()
        d = fixtures.get_json(base, "/api/run/wf_wp01")
        self.assertEqual(d["agents"], [])
        self.assertIn("workflowProgress ilegible", d["error"])
        self.assertEqual(d["agentCount"], 3)   # el journal declara 3

    def test_the_ui_paints_that_field(self):
        self.assertIn("d.error", web.PAGE.split("function vRun")[1]
                      .split("function vScript")[0],
                      "vRun no pinta el error del payload: volvería a "
                      "enseñar un run de cero agentes sin explicación")

    @unittest.skipUnless(test_page.NODE, "node no está en el PATH")
    def test_the_ui_really_renders_it(self):
        """El contrato de arriba es una subcadena; esto ejecuta vRun de verdad
        en node con el payload real, como test_censo con los agentes callados.
        Reutiliza el arnés de test_page en vez de duplicarlo."""
        self.journal(7)
        payload = web.api_run(self.root, ws.ACTIVE_WINDOW_SEC, "wf_wp01")
        out = test_page.render({"run": ["vRun", payload]})["run"]
        self.assertNotIn("err", out, out.get("err"))
        self.assertIn("⚠ workflowProgress ilegible", out["html"])
        self.assertEqual(test_page.WellFormed.check(out["html"]), [])


# --- 6. duraciones y tokens con el tipo equivocado --------------------------
class TestFormateadoresConTiposRaros(TreeCase):
    def test_fmt_dur(self):
        self.assertEqual(ws.fmt_dur(300000), "5m00s")
        self.assertEqual(ws.fmt_dur("300000"), "5m00s")
        self.assertEqual(ws.fmt_dur(None), "—")
        self.assertEqual(ws.fmt_dur(0), "—")
        for v in ("abc", [1], {"a": 1}, float("inf")):
            self.assertEqual(ws.fmt_dur(v), "—", repr(v))

    def test_fmt_tokens(self):
        self.assertEqual(ws.fmt_tokens(3000), "3.0k")
        self.assertEqual(ws.fmt_tokens("3000"), "3.0k")
        self.assertEqual(ws.fmt_tokens(None), "0")
        self.assertEqual(ws.fmt_tokens(0), "0")
        for v in ("abc", [1], {"a": 1}, float("nan")):
            self.assertEqual(ws.fmt_tokens(v), "—", repr(v))

    def test_the_index_survives_a_journal_with_both(self):
        """print_index formatea duración y tokens de CADA run: uno con el tipo
        cambiado se llevaba por delante el índice entero, no su fila."""
        final_journal(self.root, "wf_ok01")
        final_journal(self.root, "wf_raro1", session="sess-2",
                      durationMs="mucho", totalTokens=["x"],
                      agentCount=None)
        runs = ws.discover(self.root)
        self.assertEqual(len(runs), 2)
        for printer in (ws.print_index, ws.print_index_md):
            out = render(printer, runs)
            self.assertIn("wf_raro1", out)
            self.assertIn("wf_ok01", out)

    def test_the_run_report_survives_them_too(self):
        j, p = final_journal(self.root, "wf_raro2", durationMs="mucho",
                             totalTokens="un-montón",
                             workflowProgress=[agent_entry(tokens="99")])
        self.assertIn("wf_raro2", render(ws.render_run, j, p))
        self.assertIn("wf_raro2", render(ws.render_run_md, j, p))


# --- 7. live_activity_of no puede caer al mtime -----------------------------
class TestActividadNuncaCaeAlHandOff(TreeCase):
    """m['mtime'] es el último hand-off entre agentes, no actividad: CLAUDE.md
    dice que no se pinta JAMÁS. El fallback `or m['mtime']` del accesor decía
    lo contrario, y con un mtime en el futuro la edad salía 0 -> «hace 0s», o
    sea "acaba de escribir" sobre un run del que no sabemos nada."""

    def test_without_activity_the_answer_is_i_dont_know(self):
        self.assertEqual(ws.live_activity_of({"mtime": 900.0}), 0.0)
        self.assertIsNone(ws.live_activity_age_s({"mtime": 900.0}, 1000.0))

    def test_a_future_hand_off_no_longer_reads_as_just_wrote(self):
        m = {"activity": 0, "mtime": 1000.0 + 86400}
        self.assertIsNone(ws.live_activity_age_s(m, 1000.0))

    def test_the_printer_shows_a_dash_and_not_hace_0s(self):
        m = {"runId": "wf_x", "name": "x", "phases": [], "order": [],
             "done": {}, "running": [], "details": {},
             "activity": 0, "mtime": 1000.0 + 86400}
        out = render(ws.print_active_text, [m])
        self.assertIn("últ. act. —", out)
        self.assertNotIn("hace 0s", out)

    def test_a_real_activity_is_still_measured(self):
        """GUARDA: quitar el fallback no puede romper el camino bueno."""
        self.assertEqual(
            ws.live_activity_age_s({"activity": 940.0, "mtime": 1e12}, 1000.0),
            60)

    def test_a_live_run_still_reports_its_activity(self):
        """GUARDA (no falla al revertir): el run de verdad publica 'activity',
        así que quitar el fallback no puede dejarlo sin reloj. Está para que
        nadie "arregle" esto vaciando también el camino bueno."""
        live_run(self.root, agents=[("a1", fixtures.transcript_lines("a1"))])
        m = ws.discover_active(self.root)[0]
        self.assertLess(ws.live_activity_age_s(m), 60)


# --- red de seguridad del servidor -----------------------------------------
class TestElHiloDelHandlerNoMuere(TreeCase):
    """Cada parser se blinda por su cuenta; esto es lo que hay DEBAJO.

    Sin la red, una excepción sube a socketserver, que la imprime y cierra la
    conexión: el navegador no recibe ni un 500 —sólo una petición muerta— y el
    dashboard se queda en blanco sin decir por qué.
    """

    def setUp(self):
        super().setUp()
        final_journal(self.root, "wf_ok01")
        self.base = self.serve()

    def get_code(self, path):
        try:
            with urllib.request.urlopen(self.base + path, timeout=5) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))

    def test_an_exploding_endpoint_answers_500_with_the_reason(self):
        real = web.api_index
        web.api_index = lambda *a, **k: 1 / 0
        try:
            code, body = self.get_code("/api/index")
        finally:
            web.api_index = real
        self.assertEqual(code, 500)
        self.assertIn("ZeroDivisionError", body["error"])

    def test_the_server_keeps_serving_afterwards(self):
        real = web.api_index
        web.api_index = lambda *a, **k: 1 / 0
        try:
            self.get_code("/api/index")
        finally:
            web.api_index = real
        code, body = self.get_code("/api/index")
        self.assertEqual(code, 200)
        self.assertEqual([h["runId"] for h in body["history"]], ["wf_ok01"])

    def test_a_client_that_hangs_up_does_not_take_the_server_with_it(self):
        """GUARDA (no falla al revertir, y no puede: depende de si la respuesta
        cabe en el buffer del socket). Un cliente que se va a media escritura
        sólo se lleva SU conexión."""
        import socket
        _host, port = self.base.rsplit(":", 1)
        s = socket.create_connection(("127.0.0.1", int(port)), timeout=5)
        s.sendall(b"GET /api/index HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        s.close()
        code, _ = self.get_code("/api/index")
        self.assertEqual(code, 200)

    def test_a_broken_pipe_does_not_try_to_answer_twice(self):
        """La parte determinista de lo anterior: si ya se había empezado a
        responder, _fail NO manda un segundo status line —eso convertiría una
        respuesta rota en un flujo HTTP corrupto—, cierra y calla. Un cliente
        que cuelga no es un error del servidor."""
        h = web.ApiHandler.__new__(web.ApiHandler)
        h._responded = True
        h.close_connection = False
        h._json = lambda *a, **k: self.fail("no puede responder dos veces")
        web.ApiHandler._fail(h, ConnectionResetError(10054, "reset"))
        self.assertTrue(h.close_connection)


if __name__ == "__main__":
    unittest.main()
