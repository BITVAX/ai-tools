"""El CENSO de agentes de un run vivo sale de los transcripts, no del journal.

journal.jsonl lo escribe la sesión que lanzó el run. Si esa sesión cambia de
cwd —salir de un git worktree— el escritor se queda congelado PARA SIEMPRE
mientras los agentes siguen corriendo y escribiendo sus agent-*.jsonl con toda
normalidad. Medido en el árbol real del usuario: wf_583949fc-7c3 nació a las
09:43:41Z, su sesión salió del worktree 5 s después, y su journal se quedó en
500 bytes con 4 'started' y 0 'result'; los 5 agentes que corrieron luego no
dejaron ni un evento. Enumerando por el journal, el monitor pintaba 4 agentes
FANTASMA «activos desde hace 1h41m» (habían terminado a las 10:04) y NINGUNO
de los 5 reales.

Lo que se fija aquí:
  1. el censo son los ficheros agent-*.jsonl (un transcript sin 'started' es
     un agente REAL, no un fichero suelto);
  2. el journal sigue mandando en una sola cosa — quién emitió 'result';
  3. un agente que lleva mucho sin escribir y sin 'result' NO es "en curso":
     se dice "sin noticias desde hace X", que es lo único que consta;
  4. el orden es el de arranque (primer timestamp del transcript) y es ESTABLE
     entre llamadas: la web repinta cada 2 s y la tabla no puede barajarse;
  5. NO-REGRESIÓN: en un run cuyo journal está íntegro, el censo es
     exactamente el del journal — este cambio no toca a los runs sanos.
"""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout

import fixtures
# sólo los HELPERS (render en node + WellFormed): importar el módulo no
# duplica sus tests, unittest los descubre una vez y bajo su propio nombre
import test_page

web = fixtures.load_web()
ws = web.ws

PROJ = "-home-user-proj"
SESS = "sess-zzz"

# Los transcripts se escriben AHORA (mtime = ahora), así que sus agentes están
# "en curso" salvo que un test los envejezca a propósito con age_files().
TS = "2026-07-23T10:%02d:00.000Z"


def _w(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def transcript(aid, minute=0, tools=2):
    """Transcript con reloj propio: el primer registro marca el arranque, que
    es la clave de orden del censo. 'minute' separa a unos agentes de otros."""
    recs = [{"type": "user", "agentId": aid,
             "message": {"role": "user",
                         "content": "PROJECT: censo\nHaz lo tuyo, %s" % aid},
             "timestamp": TS % minute}]
    for i in range(tools):
        recs.append({"type": "assistant", "agentId": aid,
                     "message": {"usage": {"output_tokens": 100},
                                 "content": [{"type": "tool_use", "id": "t%d" % i,
                                              "name": "Read",
                                              "input": {"file_path": "/x.py"}}]},
                     "timestamp": TS % (minute + 1 + i)})
    return fixtures.jl(*recs)


def build_run(root, run_id, journal_events, transcripts):
    """Un run VIVO (sin journal final) bajo root, a la carta.

    journal_events: lista de (tipo, agentId) -> líneas de journal.jsonl.
    transcripts:    lista de (agentId, minuto) -> ficheros agent-*.jsonl.
    """
    d = os.path.join(root, PROJ, SESS, "subagents", "workflows", run_id)
    _w(os.path.join(d, "journal.jsonl"), fixtures.jl(*[
        ({"type": t, "key": "k-" + a, "agentId": a} if t != "result" else
         {"type": "result", "key": "k-" + a, "agentId": a,
          "result": {"summary": "lo de " + a}})
        for t, a in journal_events]))
    for aid, minute in transcripts:
        _w(os.path.join(d, "agent-%s.jsonl" % aid), transcript(aid, minute))
        _w(os.path.join(d, "agent-%s.meta.json" % aid),
           json.dumps({"agentType": "workflow-subagent"}))
    return d


# --- el run del bug: journal congelado (2 'started', 0 'result') + 5 en disco
FROZEN = "wf_frozen01"
FROZEN_JOURNAL = [("started", "acongelado1"), ("started", "acongelado2")]
FROZEN_DISK = [("acongelado1", 0), ("acongelado2", 5), ("ainvisible1", 10),
               ("ainvisible2", 15), ("ainvisible3", 20)]

# --- run sano: 3 agentes, 3 'started' + 3 'result', 3 transcripts
HEALTHY = "wf_sano01"
HEALTHY_IDS = ["asano1", "asano2", "asano3"]


class CensoTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.dir = build_run(self.root, FROZEN, FROZEN_JOURNAL, FROZEN_DISK)

    def tearDown(self):
        self.tmp.cleanup()

    def model(self, run_id=FROZEN):
        return next(m for m in ws.discover_active(self.root)
                    if m["runId"] == run_id)

    def render(self, printer):
        buf = io.StringIO()
        with redirect_stdout(buf):
            printer(ws.discover_active(self.root))
        return buf.getvalue()

    def transcript_path(self, aid, run_id=FROZEN):
        return os.path.join(self.root, PROJ, SESS, "subagents", "workflows",
                            run_id, "agent-%s.jsonl" % aid)


class TestFrozenJournal(CensoTestCase):
    """El caso medido: 5 transcripts en disco, 2 en el journal, 0 'result'."""

    def test_the_five_agents_on_disk_are_all_censused(self):
        m = self.model()
        self.assertEqual(sorted(m["order"]),
                         sorted(a for a, _ in FROZEN_DISK))
        self.assertEqual(len(m["order"]), 5)      # con el bug: 2

    def test_an_agent_without_started_is_real_not_invisible(self):
        m = self.model()
        for aid in ("ainvisible1", "ainvisible2", "ainvisible3"):
            self.assertIn(aid, m["order"], aid)
            self.assertEqual(m["details"][aid]["type"], "workflow-subagent")
            self.assertTrue(m["details"][aid]["prompt"].startswith("PROJECT:"))

    def test_the_journal_still_decides_who_finished(self):
        # journal congelado: 0 'result' -> nadie ha terminado, y no se inventa
        self.assertEqual(self.model()["done"], {})

    def test_the_three_outputs_show_the_five(self):
        md = self.render(ws.print_active_md)
        txt = self.render(ws.print_active_text)
        js = json.dumps(ws.live_model_to_dict(self.model()),
                        ensure_ascii=False)
        for aid, _ in FROZEN_DISK:
            self.assertIn(aid[:15], md, "markdown: " + aid)
            self.assertIn(aid[:15], txt, "terminal: " + aid)
            self.assertIn(aid, js, "json: " + aid)

    def test_the_web_index_and_run_show_the_five(self):
        w = ws.ACTIVE_WINDOW_SEC
        card = next(a for a in web.api_index(self.root, w)["active"]
                    if a["runId"] == FROZEN)
        self.assertEqual(card["agents"], 5)
        self.assertEqual(card["done"], 0)
        payload = web.api_run(self.root, w, FROZEN)
        self.assertEqual(payload["agentCount"], 5)
        self.assertEqual(sorted(a["agentId"] for a in payload["agents"]),
                         sorted(a for a, _ in FROZEN_DISK))


class TestSilentAgents(CensoTestCase):
    """Un agente parado no es un agente trabajando."""

    def stall(self, *aids, secs=None):
        secs = ws.AGENT_SILENT_SEC + 300 if secs is None else secs
        return fixtures.age_files(secs, *[self.transcript_path(a)
                                          for a in aids])

    def test_a_stalled_agent_is_not_running(self):
        self.stall("acongelado1", "acongelado2")
        m = self.model()
        self.assertEqual(sorted(m["silent"]), ["acongelado1", "acongelado2"])
        for aid in ("acongelado1", "acongelado2"):
            self.assertNotIn(aid, m["running"])
        # y los que sí escriben siguen en curso
        self.assertEqual(sorted(m["running"]),
                         ["ainvisible1", "ainvisible2", "ainvisible3"])

    def test_the_silence_is_measured_and_published(self):
        self.stall("acongelado1", secs=ws.AGENT_SILENT_SEC + 1200)
        det = self.model()["details"]["acongelado1"]
        self.assertGreater(det["silence_s"], ws.AGENT_SILENT_SEC)
        self.assertLess(abs(det["silence_s"] - (ws.AGENT_SILENT_SEC + 1200)), 30)

    def test_the_views_say_no_news_instead_of_faking_activity(self):
        self.stall("acongelado1", "acongelado2")
        md = self.render(ws.print_active_md)
        txt = self.render(ws.print_active_text)
        self.assertIn("Sin noticias", md)
        self.assertIn("SIN NOTICIAS", txt)
        # el agente callado no aparece en la tabla de "en curso"
        curso_md = md.split("Sin noticias")[0]
        self.assertNotIn("acongelado1", curso_md)
        for aid in ("acongelado1", "acongelado2"):
            self.assertIn(aid[:15], md, aid)
            self.assertIn(aid[:15], txt, aid)

    def test_the_web_marks_them_silent_and_never_active(self):
        self.stall("acongelado1")
        w = ws.ACTIVE_WINDOW_SEC
        card = next(a for a in web.api_index(self.root, w)["active"]
                    if a["runId"] == FROZEN)
        self.assertEqual(card["silent"], 1)
        self.assertEqual(card["running"], 4)
        agent = next(a for a in web.api_run(self.root, w, FROZEN)["agents"]
                     if a["agentId"] == "acongelado1")
        self.assertEqual(agent["bucket"], "silent")
        self.assertIsNone(agent["activeForS"])    # con el bug: 1h41m
        self.assertGreater(agent["silentForS"], ws.AGENT_SILENT_SEC)
        # y su vista de agente no se anuncia "en curso"
        self.assertFalse(web.api_agent(self.root, w, FROZEN,
                                       "acongelado1")["live"])

    def test_json_output_carries_the_three_states(self):
        self.stall("acongelado1")
        d = ws.live_model_to_dict(self.model())
        by_id = {a["agentId"]: a for a in d["agents"]}
        self.assertEqual(by_id["acongelado1"]["state"], "silent")
        self.assertEqual(by_id["ainvisible1"]["state"], "running")
        self.assertEqual(d["counts"], {"running": 4, "silent": 1, "done": 0})

    def test_the_mtime_wins_over_a_stale_in_file_clock(self):
        # el transcript lleva timestamps de 2026-07-23 pero se acaba de
        # escribir: el disco desmiente al reloj de dentro y manda el disco.
        # Sin esto, TODO agente cuyo transcript traiga fechas viejas saldría
        # "sin noticias desde hace tres días" nada más arrancar.
        det = self.model()["details"]["ainvisible1"]
        self.assertLess(det["silence_s"], 120)
        self.assertIn("ainvisible1", self.model()["running"])


class TestStartedWithoutTranscript(CensoTestCase):
    """Un 'started' sin fichero en disco: existe, pero aún no ha escrito.

    Decisión (documentada en live_agent_state): se CENSA igual — el CLI dice
    que arrancó, y borrarlo cambiaría un agujero por otro— y se cuenta como
    'en curso', porque sin ningún reloj no hay silencio que medir y lo menos
    inventado para algo recién arrancado es "en curso". El día que escriba,
    su reloj decidirá.
    """

    def setUp(self):
        super().setUp()
        with open(os.path.join(self.dir, "journal.jsonl"), "a",
                  encoding="utf-8") as fh:
            fh.write(fixtures.jl({"type": "started", "key": "k-nuevo",
                                  "agentId": "asinfichero"}))

    def test_it_is_censused_and_counted_as_running(self):
        m = self.model()
        self.assertIn("asinfichero", m["order"])
        self.assertIn("asinfichero", m["running"])
        self.assertNotIn("asinfichero", m["silent"])

    def test_it_goes_last_because_it_has_no_clock_to_sort_by(self):
        self.assertEqual(self.model()["order"][-1], "asinfichero")

    def test_nothing_is_invented_about_it(self):
        det = self.model()["details"]["asinfichero"]
        self.assertIsNone(det["prompt"])
        self.assertIsNone(det["role"])
        self.assertIsNone(det["silence_s"])       # sin reloj: None, no 0
        self.assertEqual(det["calls"], 0)


class TestStableOrder(CensoTestCase):
    def test_order_is_newest_first(self):
        # CONTRATO NUEVO (v0.7.0): estas tablas se leen como un LOG, así que
        # manda la ÚLTIMA escritura y lo más nuevo va arriba. Deroga el orden
        # anterior (primer timestamp, ascendente = orden de arranque).
        #
        # build_run() escribe los cinco transcripts de una tacada, así que sus
        # mtimes son todos "ahora" y el minuto del fixture no separaría nada:
        # hay que envejecerlos para que el reloj de cada agente sea distinto,
        # que es lo que pasa en el árbol real (el mtime de un transcript ES
        # cuándo escribió por última vez). Segundos, no minutos: por encima de
        # AGENT_SILENT_SEC todos pasarían a 'silent' y este test dejaría de
        # hablar del orden.
        for aid, minute in FROZEN_DISK:
            fixtures.age_files(20 - minute,
                               os.path.join(self.dir, "agent-%s.jsonl" % aid))
        self.assertEqual(self.model()["order"],
                         [a for a, _ in reversed(FROZEN_DISK)])

    def test_order_is_identical_between_consecutive_calls(self):
        # el listado se repinta cada 2 s: si el orden viniera del directorio,
        # la tabla se barajaría delante de quien la está leyendo
        first = self.model()["order"]
        for _ in range(4):
            self.assertEqual(self.model()["order"], first)

    def test_a_transcript_without_a_readable_clock_still_appears(self):
        _w(os.path.join(self.dir, "agent-asinreloj.jsonl"),
           "{esto no es json\n")
        # Los otros cinco se envejecen para que el basura quede sin discusión
        # el más reciente: build_run() los escribe todos seguidos y en Windows
        # los mtimes de dos ficheros escritos en el mismo milisegundo salen
        # IDÉNTICOS, así que sin esto el orden lo decidiría el desempate por
        # agentId y el test no hablaría del reloj.
        fixtures.age_files(30, *[os.path.join(self.dir, "agent-%s.jsonl" % a)
                                 for a, _ in FROZEN_DISK])
        order = self.model()["order"]
        self.assertIn("asinreloj", order)
        # Va el PRIMERO, y no es un descuido: su contenido no tiene ninguna
        # fecha legible, pero el fichero se acaba de escribir y el mtime es
        # evidencia directa de una escritura (es la razón por la que
        # 'last_write' es max(último timestamp, mtime) en todo el plugin).
        # El que no tiene reloj DE NINGÚN TIPO es el agente sin transcript, y
        # ése sí se va al final -- lo fija el test de 'asinfichero'.
        self.assertEqual(order[0], "asinreloj")


class TestHealthyRunIsUntouched(unittest.TestCase):
    """NO-REGRESIÓN: con el journal íntegro, el censo es el del journal.

    Es la mitad que este cambio NO puede romper: en el árbol real,
    wf_26d2a35d-85c tiene 18 agentes, 36 eventos y un journal de 195.920
    bytes, y tiene que seguir contando 18.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        events = ([("started", a) for a in HEALTHY_IDS] +
                  [("result", a) for a in HEALTHY_IDS])
        build_run(self.root, HEALTHY, events,
                  [(a, i * 5) for i, a in enumerate(HEALTHY_IDS)])

    def tearDown(self):
        self.tmp.cleanup()

    def model(self):
        return next(m for m in ws.discover_active(self.root)
                    if m["runId"] == HEALTHY)

    def journal_census(self):
        """El censo tal y como lo hacía el código viejo: recorrer el journal."""
        order = []
        with open(os.path.join(self.root, PROJ, SESS, "subagents", "workflows",
                               HEALTHY, "journal.jsonl"),
                  encoding="utf-8") as fh:
            for line in fh:
                aid = json.loads(line)["agentId"]
                if aid not in order:
                    order.append(aid)
        return order

    def test_census_matches_the_journal_exactly(self):
        # El CENSO (quién existe) es lo que este test protege: con el journal
        # íntegro tiene que ser exactamente el del journal, ni uno más ni uno
        # menos. La comparación va como CONJUNTO desde v0.7.0: el orden ya no
        # es el de arranque sino el de última escritura (lo más nuevo arriba),
        # y con los tres transcripts escritos en la misma tacada sus mtimes se
        # diferencian en microsegundos — acoplar este test a ese orden lo
        # haría intermitente sin proteger nada. El orden tiene sus propios
        # tests, con los relojes separados a propósito.
        self.assertEqual(sorted(self.model()["order"]),
                         sorted(self.journal_census()))

    def test_everyone_who_emitted_result_is_done_and_nobody_is_silent(self):
        m = self.model()
        self.assertEqual(sorted(m["done"]), sorted(HEALTHY_IDS))
        self.assertEqual(m["running"], [])
        self.assertEqual(m["silent"], [])

    def test_the_web_counts_are_the_journal_counts(self):
        w = ws.ACTIVE_WINDOW_SEC
        card = next(a for a in web.api_index(self.root, w)["active"]
                    if a["runId"] == HEALTHY)
        self.assertEqual((card["agents"], card["done"], card["running"],
                          card["silent"]), (3, 3, 0, 0))

    def test_a_finished_agent_is_not_relabelled_silent_when_it_goes_quiet(self):
        # un agente que ya dio 'result' lleva por definición un rato sin
        # escribir: el silencio NO puede reabrir su estado
        fixtures.age_files(ws.AGENT_SILENT_SEC + 600,
                           *[os.path.join(self.root, PROJ, SESS, "subagents",
                                          "workflows", HEALTHY,
                                          "agent-%s.jsonl" % a)
                             for a in HEALTHY_IDS])
        m = self.model()
        self.assertEqual(m["silent"], [])
        self.assertEqual(sorted(m["done"]), sorted(HEALTHY_IDS))


@unittest.skipUnless(test_page.NODE, "node no está en el PATH")
class TestSilentAgentInTheUI(CensoTestCase):
    """La SPA también tiene que decirlo: es la salida que mira el usuario.

    Se apoya en los helpers de test_page (render en node + WellFormed) en vez
    de duplicarlos; el árbol de fixtures de allí no tiene ningún agente
    callado, así que este caso sólo se ve desde aquí.
    """

    def html(self):
        fixtures.age_files(ws.AGENT_SILENT_SEC + 900,
                           self.transcript_path("acongelado1"))
        payload = web.api_run(self.root, ws.ACTIVE_WINDOW_SEC, FROZEN)
        out = test_page.render({"run": ["vRun", payload]})["run"]
        self.assertNotIn("err", out, out.get("err"))
        return out["html"]

    def test_the_row_says_no_news_and_not_an_uptime(self):
        h = self.html()
        self.assertIn("💤 sin noticias hace ", h)
        self.assertIn("última: ", h)          # la última tool vista, no "→"
        self.assertIn("💤 1 sin noticias", h)  # el resumen por agentes

    def test_it_still_renders_well_formed_html(self):
        self.assertEqual(test_page.WellFormed.check(self.html()), [])


if __name__ == "__main__":
    unittest.main()
