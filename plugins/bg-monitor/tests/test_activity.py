"""El reloj de "última actividad" de un run vivo.

journal.jsonl sólo se escribe en los hand-off entre agentes ('started' /
'result'): un run de 18 agentes son 34 líneas EN TOTAL. Mientras un agente
trabaja, lo único que crece es su agent-<id>.jsonl. Publicar el mtime del
journal como "última actividad" mentía (desfases medidos de 71, 216 y 338 s
en el árbol real) y —mucho peor— ese mismo mtime era el que decidía si un run
seguía activo: un run con un agente largo y nadie arrancando ni terminando
DESAPARECÍA de la vista mientras estaba escribiendo.

Aquí se fija la actividad real (journal + transcripts + timestamps ya
parseados) y las dos redes que la hacen segura: un reloj adelantado no
inmortaliza un run, y un scandir que falla no lo borra.
"""
import io
import json
import os
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from unittest import mock

import fixtures

web = fixtures.load_web()
ws = web.ws

PROJ = "-home-user-proj"
WINDOW = ws.ACTIVE_WINDOW_SEC       # 1800 s
STALE = WINDOW + 100                # más viejo que la ventana


def live_dir(root, run_id="wf_live01", session="sess-bbb"):
    return os.path.join(root, PROJ, session, "subagents", "workflows", run_id)


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def scandir_failing_on(dirname):
    """os.scandir que revienta sólo en un dir concreto (el sharing violation
    de Windows sobre el dir que otro proceso está escribiendo). El resto pasa:
    glob() usa os.scandir por dentro y no puede quedarse ciego."""
    real = os.scandir

    def fake(path="."):
        if os.path.basename(str(path)) == dirname:
            raise OSError(13, "sharing violation")
        return real(path)
    return fake


def line_with(text, needle):
    return next(l for l in text.splitlines() if needle in l)


class TreeTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = fixtures.build_tree(self.tmp.name)
        self.live = live_dir(self.root)
        self.journal = os.path.join(self.live, "journal.jsonl")

    def tearDown(self):
        self.tmp.cleanup()

    def transcripts(self):
        return [os.path.join(self.live, n) for n in os.listdir(self.live)
                if n.startswith("agent-") and n.endswith(".jsonl")]

    def active_ids(self):
        return [m["runId"] for m in ws.discover_active(self.root)]

    def model(self, run_id="wf_live01"):
        return next(m for m in ws.discover_active(self.root)
                    if m["runId"] == run_id)


class TestFsActivity(TreeTestCase):
    """La última escritura observable del dir de un run, sin parsear nada."""

    def test_prefers_the_transcript_over_the_journal(self):
        fixtures.age_files(1000, self.journal)
        fs = ws._fs_activity(self.live)
        self.assertGreater(fs, os.path.getmtime(self.journal) + 900)
        self.assertAlmostEqual(fs, time.time(), delta=60)

    def test_falls_back_to_the_journal_when_no_transcript_moved(self):
        # el journal es el único reloj que se mueve entre fases
        fixtures.age_files(1000, *self.transcripts())
        self.assertAlmostEqual(ws._fs_activity(self.live),
                               os.path.getmtime(self.journal), delta=1)

    def test_ignores_files_that_are_not_writes_of_the_run(self):
        # los .meta.json se escriben una vez al arrancar el agente: no cuentan
        metas = [os.path.join(self.live, n) for n in os.listdir(self.live)
                 if n.endswith(".meta.json")]
        self.assertTrue(metas)
        fixtures.age_files(1000, self.journal, *self.transcripts())
        self.assertLess(ws._fs_activity(self.live), time.time() - 900)

    def test_missing_dir_is_zero_not_an_exception(self):
        self.assertEqual(ws._fs_activity(os.path.join(self.root, "no-existe")),
                         0.0)


class TestScandirFailsOpen(TreeTestCase):
    """Si el dir no se puede listar se cae al mtime del journal —la señal
    vieja, siempre disponible—, nunca a "sin actividad": con un 0 el filtro
    haría continue y el run vivo desaparecería sin dejar traza."""

    def test_fs_activity_is_zero_when_the_dir_cannot_be_listed(self):
        with mock.patch("os.scandir", scandir_failing_on("wf_live01")):
            self.assertEqual(ws._fs_activity(self.live), 0.0)

    def test_a_failing_scandir_never_deletes_a_live_run(self):
        # GUARDA: tampoco falla al revertir (el código viejo ni siquiera hacía
        # scandir). Vigila que el reloj nuevo no se convierta en un requisito.
        with mock.patch("os.scandir", scandir_failing_on("wf_live01")):
            ids = self.active_ids()
        self.assertIn("wf_live01", ids)

    def test_and_the_run_still_reports_an_age(self):
        with mock.patch("os.scandir", scandir_failing_on("wf_live01")):
            m = self.model()
        self.assertIsNotNone(ws.live_activity_age_s(m))
        self.assertLess(ws.live_activity_age_s(m), 60)


class TestLiveActivityClock(unittest.TestCase):
    """_live_activity: el max de los tres relojes, a prueba de datos raros."""

    NOW = 10000.0

    def act(self, jm, fs, details=None):
        return ws._live_activity(jm, fs, details, self.NOW)

    def test_is_the_max_of_the_three_clocks(self):
        n = self.NOW
        det = lambda ts: {"a": {"end_ts": ts}}       # noqa: E731
        self.assertEqual(self.act(n - 30, n - 900, det(n - 300)), n - 30)
        self.assertEqual(self.act(n - 900, n - 30, det(n - 300)), n - 30)
        self.assertEqual(self.act(n - 900, n - 300, det(n - 30)), n - 30)

    def test_never_raises_on_odd_details(self):
        n = self.NOW
        self.assertEqual(
            self.act(n - 10, 0, {"a": {"end_ts": None}, "b": "no-dict"}),
            n - 10)
        self.assertEqual(self.act(0, 0, None), 0.0)
        self.assertEqual(self.act(None, "x", {"a": {"end_ts": "raro"}}), 0.0)
        self.assertEqual(self.act(-5, float("nan"), ["ni una lista revienta"]),
                         0.0)

    def test_a_clock_ahead_of_now_is_discarded_not_trusted(self):
        # un timestamp ISO adelantado dentro de un transcript no puede
        # resucitar un run muerto ni clavar su edad en 0 s para siempre
        n, stale = self.NOW, self.NOW - 4000
        self.assertEqual(self.act(stale, stale, {"a": {"end_ts": n + 86400}}),
                         stale)

    def test_normal_skew_still_counts_as_now(self):
        # el run escribe entre que tomamos 'now' y statamos: eso es ahora
        n = self.NOW
        self.assertEqual(self.act(n + 0.5, n - 4000), n)
        self.assertEqual(self.act(n + ws.FUTURE_GRACE_SEC, n - 4000), n)


class TestActiveGate(TreeTestCase):
    """Qué entra y qué no en la lista de activos."""

    def test_a_run_writing_transcripts_survives_a_stale_journal(self):
        """EL test del bug: el hand-off es más viejo que la ventana entera y
        los transcripts están frescos -> el run SIGUE activo. Con el código
        anterior la lista se quedaba vacía."""
        fixtures.age_files(STALE, self.journal)
        self.assertGreater(STALE, WINDOW)
        self.assertIn("wf_live01", self.active_ids())

    def test_a_zombie_with_everything_stale_still_drops(self):
        """GUARDA: este test NO falla al revertir el cambio (el código viejo
        también lo excluía). Está para que un fix futuro más permisivo no
        resucite a los zombies: un run matado sin journal final se queda con
        TODO envejecido y no puede volver a aparecer como activo."""
        fixtures.age_files(STALE, self.journal, *self.transcripts())
        self.assertNotIn("wf_live01", self.active_ids())

    def test_a_future_journal_mtime_does_not_make_a_run_immortal(self):
        # sin descartar el reloj roto, now - actividad sale negativo, nunca
        # supera la ventana y el run se queda en la lista para siempre
        fixtures.age_files(4000, *self.transcripts())
        fixtures.age_files(-7200, self.journal)
        self.assertNotIn("wf_live01", self.active_ids())

    def test_active_runs_are_sorted_by_real_activity_not_by_hand_off(self):
        d2 = live_dir(self.root, "wf_live02", "sess-ddd")
        write(os.path.join(d2, "journal.jsonl"),
              fixtures.jl({"type": "started", "key": "k1",
                           "agentId": "aotro"}))
        write(os.path.join(d2, "agent-aotro.jsonl"),
              fixtures.transcript_lines("aotro"))
        # live02: hand-off viejo pero escribiendo AHORA
        fixtures.age_files(100, os.path.join(d2, "journal.jsonl"))
        # live01: hand-off recién hecho, pero sin escribir desde hace rato
        fixtures.age_files(300, *self.transcripts())
        fixtures.age_files(5, self.journal)
        self.assertEqual(self.active_ids(), ["wf_live02", "wf_live01"])


class TestOneBrokenClockDoesNotHideTheOthers(TreeTestCase):
    """El descarte del reloj adelantado se hace fichero a fichero.

    _fs_activity devuelve un MAX. Si el descarte se hiciera sólo sobre ese
    agregado (en _live_activity), un único fichero con la fecha adelantada
    —reloj del sistema movido atrás por NTP, un .jsonl copiado de otra
    máquina— taparía a todos los demás: al descartarse el max se perdía
    también el transcript escrito hace 2 s y el run vivo DESAPARECÍA de la
    lista. Es el mismo fallo que _live_activity existe para evitar, entrando
    por la puerta de al lado.
    """

    def test_a_future_file_does_not_hide_a_transcript_written_now(self):
        fixtures.age_files(STALE, self.journal)
        otros = [p for p in self.transcripts() if "abroken" not in p]
        fixtures.age_files(-86400, os.path.join(self.live,
                                                "agent-abroken.jsonl"))
        fixtures.age_files(2, *otros)
        self.assertIn("wf_live01", self.active_ids())
        self.assertLess(ws.live_activity_age_s(self.model()), 60)

    def test_fs_activity_ignores_the_broken_clock_and_keeps_the_good_one(self):
        now = time.time()
        fixtures.age_files(300, self.journal, *self.transcripts())
        fixtures.age_files(-86400, os.path.join(self.live,
                                                "agent-abroken.jsonl"))
        fs = ws._fs_activity(self.live, now)
        self.assertLess(fs, now + ws.FUTURE_GRACE_SEC)   # no es el del futuro
        self.assertAlmostEqual(fs, now - 300, delta=5)   # es el de los buenos

    def test_a_skew_inside_the_grace_still_counts(self):
        # el desfase normal (el run escribe entre now y el stat) NO se descarta
        now = time.time()
        fixtures.age_files(STALE, self.journal, *self.transcripts())
        fixtures.age_files(-(ws.FUTURE_GRACE_SEC - 10),
                           os.path.join(self.live, "agent-alive1.jsonl"))
        self.assertGreater(ws._fs_activity(self.live, now), now)
        self.assertIn("wf_live01", self.active_ids())

    def test_everything_in_the_future_is_still_not_activity(self):
        # GUARDA del test hermano de arriba: descartar por fichero no puede
        # resucitar el caso que TestActiveGate ya fija (todos los relojes rotos)
        fixtures.age_files(-86400, self.journal, *self.transcripts())
        self.assertNotIn("wf_live01", self.active_ids())


class TestModelAndAccessors(TreeTestCase):
    def test_model_publishes_activity_and_keeps_the_hand_off_apart(self):
        fixtures.age_files(600, self.journal)
        m = self.model()
        self.assertGreater(m["activity"], m["mtime"])
        self.assertAlmostEqual(m["mtime"], os.path.getmtime(self.journal),
                               delta=1)
        self.assertGreater(time.time() - m["mtime"], 590)   # el hand-off, viejo
        self.assertLess(ws.live_activity_age_s(m), 60)      # la actividad, no

    def test_the_accessor_is_none_when_no_clock_is_readable(self):
        self.assertIsNone(ws.live_activity_age_s({}))
        self.assertIsNone(ws.live_activity_age_s({"activity": 0, "mtime": 0}))
        self.assertIsNone(ws.live_activity_age_s({"activity": "raro"}))
        self.assertIsNone(ws.live_activity_age_s("no soy un modelo"))

    def test_the_accessor_measures_from_the_activity(self):
        self.assertEqual(ws.live_activity_age_s({"activity": 940.0,
                                                 "mtime": 100.0}, 1000.0), 60)
        # Sin 'activity' NO se cae al mtime. Aquí se afirmaba lo contrario
        # («modelo viejo: cae al mtime, como antes») y era el fallback el que
        # estaba mal, no este cambio: el mtime es el último hand-off entre
        # agentes, que este mismo módulo existe para no volver a pintar. Con
        # un mtime en el futuro además salía «hace 0s», o sea "acaba de
        # escribir" sobre un run sin ningún reloj legible. Lo detalla
        # test_blindaje.TestActividadNuncaCaeAlHandOff.
        self.assertIsNone(ws.live_activity_age_s({"mtime": 900.0}, 1000.0))


class TestLivePrinters(TreeTestCase):
    """Las dos vistas vivas del CLI pintan la actividad real. Con el reloj del
    journal envejecido 1900 s dirían 'hace 31m40s' teniendo transcripts de
    hace segundos (y, de hecho, ni siquiera llegarían a pintar el run)."""

    def render(self, printer):
        fixtures.age_files(1900, self.journal)
        models = ws.discover_active(self.root)
        buf = io.StringIO()
        with redirect_stdout(buf):
            printer(models)
        return buf.getvalue()

    def test_markdown_shows_the_real_activity(self):
        out = self.render(ws.print_active_md)
        self.assertIn("wf_live01", out)
        linea = line_with(out, "última actividad")
        self.assertRegex(linea, r"hace \d{1,2}s$")
        self.assertNotIn("31m", linea)

    def test_terminal_view_shows_the_real_activity(self):
        out = self.render(ws.print_active_text)
        self.assertIn("wf_live01", out)
        linea = line_with(out, "últ. act.")
        self.assertRegex(linea, r"últ\. act\. hace \d{1,2}s$")
        self.assertNotIn("31m", linea)

    def test_an_unreadable_clock_prints_a_dash_not_a_zero(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            ws.print_active_text([{"runId": "wf_x", "name": "x", "phases": [],
                                   "mtime": 0, "activity": 0, "order": [],
                                   "done": {}, "running": [], "details": {}}])
        self.assertIn("últ. act. —", buf.getvalue())


def run_cli(*argv):
    buf = io.StringIO()
    old, code = sys.argv, 0
    sys.argv = ["bg-monitor.py"] + list(argv)
    try:
        with redirect_stdout(buf):
            ws.main()
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    finally:
        sys.argv = old
    return buf.getvalue(), code


class TestLiveViewIncludesSubagentSessions(unittest.TestCase):
    """La vista viva por defecto (sin flag, `--active`) tiene que enseñar
    TAMBIÉN las sesiones de subagentes puros (Agent/Task tool sin Workflow),
    no sólo los runs de workflow — build_tree() ya trae una sesión viva
    (fixtures.SUB_SESSION) separada del run vivo wf_live01, así que el
    fixture por sí solo basta para distinguir "sólo workflows" de "workflows
    + sesiones"."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = fixtures.build_tree(self.tmp.name)
        # tarea 13: la vista viva por defecto ahora también censa tareas
        # BACKGROUND, y con tmp_root=None discover_bg_tasks() AUTODESCUBRE la
        # base 'claude-*' real del sistema (ver _bg_tmp_bases) -- en la
        # máquina de desarrollo eso son tareas REALES de sesiones en curso.
        # Un --tmp-root propio y vacío aísla esta clase de esa ambigüedad,
        # igual que --root ya aísla de ~/.claude/projects real.
        self.tmproot = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()
        self.tmproot.cleanup()

    def cli(self, *argv):
        return run_cli("--root", self.root, "--tmp-root", self.tmproot.name,
                       *argv)

    def sub_transcripts(self):
        sub = os.path.join(self.root, PROJ, fixtures.SUB_SESSION, "subagents")
        return [os.path.join(sub, n) for n in os.listdir(sub)
                if n.startswith("agent-") and n.endswith(".jsonl")]

    def sub_metas(self):
        sub = os.path.join(self.root, PROJ, fixtures.SUB_SESSION, "subagents")
        return [os.path.join(sub, n) for n in os.listdir(sub)
                if n.endswith(".meta.json")]

    def age_out_the_session(self):
        # empuja el ÚNICO reloj de la sesión (mtime de sus transcripts, los
        # timestamps EN el fixture ya son viejos de por sí) más allá de la
        # ventana activa: eso es "todos los agentes done/aged out" desde el
        # punto de vista del censo — discover_subagent_sessions() la excluye.
        fixtures.age_files(WINDOW + 300,
                           *(self.sub_transcripts() + self.sub_metas()))

    def test_markdown_lists_the_live_subagent_session(self):
        out, code = self.cli("--markdown")
        self.assertEqual(code, 0)
        self.assertIn("wf_live01", out)                 # el run sigue ahí
        self.assertIn(fixtures.SUB_SESSION, out)         # y la sesión también
        self.assertIn(fixtures.SUB_RUNNING_AGENT[:15], out)

    def test_terminal_lists_the_live_subagent_session(self):
        out, code = self.cli()
        self.assertEqual(code, 0)
        self.assertIn("wf_live01", out)
        self.assertIn(fixtures.SUB_SESSION, out)
        self.assertIn(fixtures.SUB_RUNNING_AGENT[:15], out)

    def test_json_active_includes_the_subagent_session(self):
        out, code = self.cli("--json", "--active")
        self.assertEqual(code, 0)
        data = json.loads(out)
        kinds = {d.get("kind") for d in data}
        self.assertIn("subagent-session", kinds)
        sess = next(d for d in data if d.get("kind") == "subagent-session")
        self.assertEqual(sess["session"], fixtures.SUB_SESSION)
        runs = [d for d in data if d.get("runId") == "wf_live01"]
        self.assertEqual(len(runs), 1)

    def test_aged_out_session_does_not_appear(self):
        self.age_out_the_session()
        out, code = self.cli("--markdown")
        self.assertEqual(code, 0)
        self.assertNotIn(fixtures.SUB_SESSION, out)
        self.assertIn("wf_live01", out)                  # el run sigue vivo

    def test_aged_out_session_absent_from_json_active(self):
        self.age_out_the_session()
        out, code = self.cli("--json", "--active")
        data = json.loads(out)
        kinds = {d.get("kind") for d in data}
        self.assertNotIn("subagent-session", kinds)

    def test_nothing_live_is_still_the_single_line_message(self):
        # envejece TODO: el run de workflow y la sesión de subagentes
        live = live_dir(self.root)
        journal = os.path.join(live, "journal.jsonl")
        transcripts = [os.path.join(live, n) for n in os.listdir(live)
                       if n.startswith("agent-") and n.endswith(".jsonl")]
        self.age_out_the_session()
        fixtures.age_files(WINDOW + 300, journal, *transcripts)
        out, code = self.cli("--markdown")
        self.assertEqual(code, 0)
        self.assertIn("No hay ningún workflow activo ahora mismo.", out)
        # una sola línea de contenido (más el salto que trae el propio texto)
        self.assertNotIn(fixtures.SUB_SESSION, out)
        self.assertNotIn("wf_live01", out)

        out_txt, _ = self.cli()
        self.assertIn("No hay ningún workflow activo ahora mismo.", out_txt)


class TestApiDoesNotLieAboutActivity(unittest.TestCase):
    """La web consume el mismo accesor (no vuelve a leer disco): si el índice
    y el run dicen edades distintas de la real, es que alguien volvió a pintar
    el mtime del journal."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        # tmp_root propio y aislado (tarea 14): /api/index ahora también
        # censa tareas background, y sin --tmp-root/tmp_root explícito
        # discover_bg_tasks() autodetectaría el /tmp/claude-* REAL de la
        # máquina que corre los tests -- mismo escape a host state que ya
        # mordió al CLI (ver test_settings.py/TestPrecedenceMainActiveWindow
        # de la tarea 13).
        self.tmproot = tempfile.TemporaryDirectory()
        self.root = fixtures.build_tree(self.tmp.name, self.tmproot.name)
        self.journal = os.path.join(live_dir(self.root), "journal.jsonl")
        fixtures.age_files(600, self.journal)      # hand-off de hace 10 min
        self.srv, self.base = fixtures.start_server(
            web, self.root, tmp_root=self.tmproot.name)

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()
        self.tmproot.cleanup()

    def get(self, path):
        return fixtures.get_json(self.base, path)

    def test_index_card_shows_the_real_activity(self):
        card = next(a for a in self.get("/api/index")["active"]
                    if a["runId"] == "wf_live01")
        self.assertLess(card["lastActivityS"], 60)     # con el bug: ~600

    def test_run_payload_shows_the_real_activity(self):
        d = self.get("/api/run/wf_live01")
        self.assertTrue(d["live"])
        self.assertLess(d["lastActivityS"], 60)

    def test_both_views_agree(self):
        # GUARDA de paridad: no falla al revertir (con el bug las dos vistas
        # mentían lo mismo). Está para que nadie arregle sólo una de las dos.
        card = next(a for a in self.get("/api/index")["active"]
                    if a["runId"] == "wf_live01")
        self.assertAlmostEqual(card["lastActivityS"],
                               self.get("/api/run/wf_live01")["lastActivityS"],
                               delta=5)

    def test_a_run_with_a_journal_older_than_the_window_is_still_live(self):
        # con el bug, /api/run caía al journal final OBSOLETO de sess-ccc y
        # servía el run como 'killed' mientras seguía escribiendo
        fixtures.age_files(STALE, self.journal)
        d = self.get("/api/run/wf_live01")
        self.assertTrue(d["live"])
        self.assertEqual(d["status"], "running")
        self.assertLess(d["lastActivityS"], 60)
        self.assertIn("wf_live01",
                      [a["runId"] for a in self.get("/api/index")["active"]])


if __name__ == "__main__":
    unittest.main()
