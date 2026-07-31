"""Índice de tareas BACKGROUND (Bash run_in_background=true) leído de la
sesión padre — tarea 11.

Una tarea vive en dos sitios (ver tests/data/README-task-format.md, tarea
10): el .output bajo /tmp/claude-<uid>/.../tasks/ (aquí, un tmp_root de test,
NUNCA /tmp/claude-1000 hardcodeado) y el estado/comando en el .jsonl de la
sesión PADRE, como <task-notification> + el tool_use de Bash que la lanzó,
cruzados por tool-use-id. session_task_info() indexa ese jsonl una vez
(cacheado, igual que session_tool_results) y devuelve
taskid -> {command, run_in_background, status, exit}.

Contrato elegido para "running" (sin notificación): la tarea NO aparece en el
dict devuelto -- igual que session_tool_results() no lista un toolUseId sin
resolver. "Ausente" == sigue corriendo o no existe; la distinción entre esos
dos casos (mirar si el .output existe) es trabajo de la tarea 12, no de ésta.

Tarea 12 (discover_bg_tasks, más abajo): censa los .output EN DISCO --
running == ".output existe, sin notificación"-- y cruza cada uno con
session_task_info() de su sesión padre para status/exit/command. El riesgo
central es cross-platform: nada de os.getuid() sin guardia hasattr(), nada de
'/tmp/claude-1000' a fuego, todo vía os.path y descubrimiento por glob de
'claude-*' bajo tempfile.gettempdir().
"""
import io
import json
import os
import sys
import tempfile
import time
import unittest
import unittest.mock
from contextlib import redirect_stdout

import fixtures

ws = fixtures.load_web().ws
BG_MONITOR_SRC = fixtures.WEB_PATH  # bg-web.py; el .py real está al lado
BG_MONITOR_PATH = os.path.join(os.path.dirname(BG_MONITOR_SRC),
                               "bg-monitor.py")

LIVE_HEADER = "Workflow activo"  # cabecera de print_active_md/print_active_text


def run_cli(*argv):
    """Igual que run_cli() en test_cli_subagents.py/test_agent.py: driva
    main() EN PROCESO (no un subprocess) para que el bug de referencia --un
    flag nuevo ausente del guard de la vista viva-- se detecte aquí también,
    no sólo en las funciones de más abajo."""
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


class TaskTreeCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmproot = tempfile.TemporaryDirectory()
        self.root = fixtures.build_tree(self.tmp.name, self.tmproot.name)

    def tearDown(self):
        self.tmp.cleanup()
        self.tmproot.cleanup()

    def parent_path(self):
        return ws.parent_session_path(self.root, fixtures.CWD_ENC,
                                       fixtures.TASK_SESSION)


class TestSessionTaskInfo(TaskTreeCase):
    def test_done_task_has_command_and_status_and_exit(self):
        got = ws.session_task_info(self.parent_path())
        entry = got[fixtures.TASK_DONE_ID]
        self.assertEqual(entry["command"], fixtures.TASK_DONE_CMD)
        self.assertIs(entry["run_in_background"], True)
        self.assertEqual(entry["status"], "done")
        self.assertEqual(entry["exit"], 0)

    def test_failed_task_status_and_exit_with_the_other_phrasing(self):
        # "failed with exit code N" -- SIN paréntesis, el otro fraseo del
        # summary frente a "completed (exit code N)".
        got = ws.session_task_info(self.parent_path())
        entry = got[fixtures.TASK_FAILED_ID]
        self.assertEqual(entry["command"], fixtures.TASK_FAILED_CMD)
        self.assertEqual(entry["status"], "failed")
        self.assertEqual(entry["exit"], 1)

    def test_running_task_is_absent_from_the_index(self):
        got = ws.session_task_info(self.parent_path())
        self.assertNotIn(fixtures.TASK_RUNNING_ID, got)

    def test_unreadable_parent_is_empty_dict_not_crash(self):
        self.assertEqual(ws.session_task_info("/no/such/parent.jsonl"), {})

    def test_missing_parent_under_a_real_root_is_empty_dict(self):
        p = ws.parent_session_path(self.root, fixtures.CWD_ENC,
                                    "no-such-session")
        self.assertEqual(ws.session_task_info(p), {})


class TestOddNotifications(unittest.TestCase):
    """Casos borde escritos a mano (fuera de build_tree): killed sin exit
    code y una notificación sin <tool-use-id> (README: "puede faltar")."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.cwd_enc = fixtures.CWD_ENC
        self.session = "sess-odd-tasks"

    def tearDown(self):
        self.tmp.cleanup()

    def parent_path(self):
        return ws.parent_session_path(self.root, self.cwd_enc, self.session)

    def _write(self, *records):
        fixtures._w(self.parent_path(), fixtures.jl(*records))

    def _notif(self, task_id, status, summary, tool_use_id=None):
        tag = ("<tool-use-id>%s</tool-use-id>\n" % tool_use_id
               if tool_use_id else "")
        return {"type": "queue-operation", "operation": "task-notification",
                "content": (
                    "<task-notification>\n"
                    "<task-id>%s</task-id>\n"
                    "%s"
                    "<output-file>/tmp/x/%s.output</output-file>\n"
                    "<status>%s</status>\n"
                    "<summary>%s</summary>\n"
                    "</task-notification>" % (task_id, tag, task_id,
                                              status, summary))}

    def test_killed_notification_has_no_exit_code(self):
        self._write(self._notif(
            "tkilled1", "killed",
            'Background command "Start Odoo" was stopped',
            tool_use_id="tu-killed1"))
        got = ws.session_task_info(self.parent_path())
        entry = got["tkilled1"]
        self.assertEqual(entry["status"], "failed")
        self.assertIsNone(entry["exit"])

    def test_notification_missing_tool_use_id_gives_command_none(self):
        self._write(self._notif(
            "tnotool1", "stopped",
            "No completion record was found for this background shell "
            "command from the previous session."))
        got = ws.session_task_info(self.parent_path())
        entry = got["tnotool1"]
        self.assertIsNone(entry["command"])
        self.assertIsNone(entry["run_in_background"])
        self.assertEqual(entry["status"], "failed")
        self.assertIsNone(entry["exit"])

    def test_unknown_status_does_not_crash(self):
        self._write(self._notif("tweird1", "frobnicated",
                                 "Background command weirded out"))
        got = ws.session_task_info(self.parent_path())
        # defensivo: no lanza, y el status crudo sobrevive en vez de un
        # crash o un valor inventado.
        self.assertEqual(got["tweird1"]["status"], "frobnicated")


# --- tarea 12: discover_bg_tasks() -- censo cross-platform ------------------
class TaskDiscoveryCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmproot = tempfile.TemporaryDirectory()
        self.root = fixtures.build_tree(self.tmp.name, self.tmproot.name)

    def tearDown(self):
        self.tmp.cleanup()
        self.tmproot.cleanup()

    def by_id(self, tasks, task_id):
        return next(t for t in tasks if t["taskid"] == task_id)


class TestDiscoverBgTasksFixtures(TaskDiscoveryCase):
    """Las tres tareas de build_tree(), con tmp_root EXPLÍCITO (no depende
    de auto-discovery -- eso lo cubre TestAutoDiscovery aparte)."""

    def discover(self):
        return ws.discover_bg_tasks(tmp_root=self.tmproot.name,
                                    projects_root=self.root)

    def test_done_task(self):
        t = self.by_id(self.discover(), fixtures.TASK_DONE_ID)
        self.assertEqual(t["kind"], "task")
        self.assertEqual(t["cwd"], fixtures.CWD_ENC)
        self.assertEqual(t["session"], fixtures.TASK_SESSION)
        self.assertEqual(t["command"], fixtures.TASK_DONE_CMD)
        self.assertEqual(t["status"], "done")
        self.assertEqual(t["exit"], 0)
        self.assertEqual(t["state"], "done")
        self.assertGreater(t["sizeBytes"], 0)
        self.assertTrue(os.path.isfile(t["path"]))

    def test_failed_task(self):
        t = self.by_id(self.discover(), fixtures.TASK_FAILED_ID)
        self.assertEqual(t["command"], fixtures.TASK_FAILED_CMD)
        self.assertEqual(t["status"], "failed")
        self.assertEqual(t["exit"], 1)
        self.assertEqual(t["state"], "failed")

    def test_running_task_no_notification(self):
        t = self.by_id(self.discover(), fixtures.TASK_RUNNING_ID)
        self.assertIsNone(t["command"])
        self.assertIsNone(t["status"])
        self.assertIsNone(t["exit"])
        self.assertEqual(t["state"], "running")

    def test_activity_is_readable_through_the_accessors(self):
        # activity va en la misma forma que runs/sesiones vivas: se lee por
        # los accesores del inspector, nunca un mtime a pelo.
        t = self.by_id(self.discover(), fixtures.TASK_DONE_ID)
        self.assertIsNotNone(ws.live_activity_of(t))
        self.assertIsNotNone(ws.live_activity_age_s(t))

    def test_exactly_three_fixture_tasks_discovered(self):
        ids = {t["taskid"] for t in self.discover()}
        self.assertEqual(ids, {fixtures.TASK_DONE_ID, fixtures.TASK_FAILED_ID,
                               fixtures.TASK_RUNNING_ID})


# --- tarea 18/v0.4.x: 'ended' -- regresión del bug real ("16 de 30 tareas
# del dashboard en curso, .output sin tocar desde 1500-14000s") -------------
class TestBgTaskEndedState(TaskDiscoveryCase):
    """Una tarea SIN <task-notification> ya NO es 'running' incondicional:
    sólo lo es mientras su .output tiene actividad RECIENTE (<= running_sec,
    el mismo reloj que live_activity_of()/live_activity_age_s()). Por encima
    del umbral (o sin notificación Y sin reloj legible) es 'ended' -- terminó
    o se abandonó, no sabemos cómo (discover_bg_tasks() no lee el CONTENIDO
    del .output, sólo lo statea)."""

    def test_fresh_no_notification_is_running(self):
        task_id = "tfresh01"
        path = fixtures.task_output_path(self.tmproot.name, task_id,
                                         session="sess-freshtask")
        fixtures._w(path, "todavia corriendo\n")
        t = self.by_id(
            ws.discover_bg_tasks(tmp_root=self.tmproot.name,
                                 projects_root=self.root),
            task_id)
        self.assertIsNone(t["command"])
        self.assertEqual(t["state"], "running")

    def test_stale_no_notification_is_ended(self):
        # LA regresión del bug real: mismo escenario de arriba, pero el
        # .output lleva más del running_sec de FÁBRICA sin escribirse --
        # exactamente lo medido en el árbol real del usuario (1500-14000s).
        task_id = "tstale01"
        path = fixtures.task_output_path(self.tmproot.name, task_id,
                                         session="sess-staletask")
        fixtures._w(path, "terminó hace rato, nadie lo dijo\n")
        fixtures.age_files(ws.TASK_RUNNING_SEC + 60, path)
        t = self.by_id(
            ws.discover_bg_tasks(tmp_root=self.tmproot.name,
                                 projects_root=self.root),
            task_id)
        self.assertIsNone(t["command"])
        self.assertEqual(t["state"], "ended")

    def test_boundary_respects_explicit_running_sec(self):
        # MISMO fichero en disco (50s de antigüedad), sólo cambia el
        # running_sec que se le pasa a discover_bg_tasks() -- la prueba de
        # que el parámetro viaja de verdad hasta _bg_task_state(), no sólo
        # hasta la firma.
        task_id = "tbound01"
        path = fixtures.task_output_path(self.tmproot.name, task_id,
                                         session="sess-boundtask")
        fixtures._w(path, "boundary\n")
        fixtures.age_files(50, path)
        running = self.by_id(
            ws.discover_bg_tasks(tmp_root=self.tmproot.name,
                                 projects_root=self.root, running_sec=100),
            task_id)
        self.assertEqual(running["state"], "running")
        ended = self.by_id(
            ws.discover_bg_tasks(tmp_root=self.tmproot.name,
                                 projects_root=self.root, running_sec=10),
            task_id)
        self.assertEqual(ended["state"], "ended")

    def test_notification_wins_over_stale_mtime(self):
        # 'done'/'failed' con notificación NUNCA se reclasifican por edad --
        # running_sec sólo entra en juego cuando NO hay notificación.
        done_path = fixtures.task_output_path(self.tmproot.name,
                                              fixtures.TASK_DONE_ID)
        fixtures.age_files(ws.TASK_RUNNING_SEC + 500, done_path)
        failed_path = fixtures.task_output_path(self.tmproot.name,
                                                 fixtures.TASK_FAILED_ID)
        fixtures.age_files(ws.TASK_RUNNING_SEC + 500, failed_path)
        tasks = ws.discover_bg_tasks(tmp_root=self.tmproot.name,
                                     projects_root=self.root)
        self.assertEqual(self.by_id(tasks, fixtures.TASK_DONE_ID)["state"],
                         "done")
        self.assertEqual(self.by_id(tasks, fixtures.TASK_FAILED_ID)["state"],
                         "failed")

    def test_ended_task_never_returned_by_live_bg_tasks(self):
        task_id = "tstaleliv1"
        path = fixtures.task_output_path(self.tmproot.name, task_id,
                                         session="sess-staleliv")
        fixtures._w(path, "abandonada\n")
        fixtures.age_files(ws.TASK_RUNNING_SEC + 60, path)
        tasks = ws.discover_bg_tasks(tmp_root=self.tmproot.name,
                                     projects_root=self.root)
        live = ws.live_bg_tasks(tasks)
        self.assertNotIn(task_id, {t["taskid"] for t in live})

    def test_find_bg_tasks_honours_running_sec_too(self):
        # find_bg_tasks() es el otro punto de entrada (--task/api/task/<id>)
        # que enriquece con _enrich_bg_task() -- el mismo guard tiene que
        # aplicar ahí, no sólo en discover_bg_tasks().
        task_id = "tfindstale1"
        path = fixtures.task_output_path(self.tmproot.name, task_id,
                                         session="sess-findstale")
        fixtures._w(path, "abandonada tambien\n")
        fixtures.age_files(ws.TASK_RUNNING_SEC + 60, path)
        hits = ws.find_bg_tasks(task_id, tmp_root=self.tmproot.name,
                                projects_root=self.root)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["state"], "ended")


# --- F1 (review real, #bzc2a1f1a): notificación PRESENTE pero sin desenlace
# reconocible -- el MISMO bug con 'info' no-None en vez de None. ------------
class TestBgTaskStateTypeGuards(unittest.TestCase):
    """_bg_task_state() en aislamiento: un 'exit' no-int (string/float/bool)
    o un 'status' no-str NUNCA cuentan como desenlace definitivo -- caen al
    gate de recencia igual que 'info' ausente. exit==0 SIGUE siendo
    definitivo (0 es un código tan real como cualquier otro; el guard es de
    TIPO, no de valor)."""

    def test_non_int_exit_is_not_definitive(self):
        self.assertEqual(
            ws._bg_task_state({"status": None, "exit": "0"}, age=9999,
                              running_sec=300),
            "ended")
        self.assertEqual(
            ws._bg_task_state({"status": None, "exit": 0.0}, age=9999,
                              running_sec=300),
            "ended")

    def test_non_str_status_is_not_definitive(self):
        self.assertEqual(
            ws._bg_task_state({"status": 1, "exit": None}, age=9999,
                              running_sec=300),
            "ended")

    def test_bool_exit_is_not_definitive(self):
        # isinstance(True, int) es True en Python -- guard EXPLÍCITO para no
        # colar un exit==True/False como si fuese un código real.
        self.assertEqual(
            ws._bg_task_state({"status": None, "exit": False}, age=9999,
                              running_sec=300),
            "ended")
        self.assertEqual(
            ws._bg_task_state({"status": None, "exit": True}, age=9999,
                              running_sec=300),
            "ended")

    def test_recognized_exit_zero_is_still_definitive_done(self):
        self.assertEqual(
            ws._bg_task_state({"status": None, "exit": 0}, age=9999,
                              running_sec=300),
            "done")

    def test_no_info_and_no_age_is_ended_never_running(self):
        # sin notificación Y sin reloj legible (age=None) -- nunca 'running'
        # por defecto de ausencia.
        self.assertEqual(ws._bg_task_state(None, age=None, running_sec=300),
                         "ended")


class TestBgTaskMalformedNotificationEndedState(unittest.TestCase):
    """Regresión F1 (#bzc2a1f1a, review real): una notificación PRESENTE en
    la sesión padre pero SIN <status> reconocido y SIN exit code (parcial o
    malformada -- p.ej. sin <tool-use-id>, "No completion record was found
    ...") NO es evidencia de que la tarea siga viva. Antes de este fix se
    colaba en 'running' incondicional por el catch-all de 'info is not
    None'; una tarea de 2h de edad con basura en vez de notificación se
    quedaba "en curso" para siempre -- el MISMO bug que 'sin notificación en
    absoluto', sólo que con 'info' no-None."""

    TASK_ID = "tmalformed1"
    SESSION = "sess-malformed-notif"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmproot = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()
        self.tmproot.cleanup()

    def _write_malformed_notification(self):
        # SIN <status> y SIN "exit code N" en el summary -- session_task_
        # info() debe indexar la tarea (info no-None) con status=exit=None.
        parent = ws.parent_session_path(self.root, fixtures.CWD_ENC,
                                        self.SESSION)
        fixtures._w(parent, fixtures.jl(
            {"type": "queue-operation", "operation": "task-notification",
             "content": (
                 "<task-notification>\n"
                 "<task-id>%s</task-id>\n"
                 "<output-file>/tmp/x/%s.output</output-file>\n"
                 "<summary>No completion record was found for this "
                 "background shell command from the previous session."
                 "</summary>\n"
                 "</task-notification>" % (self.TASK_ID, self.TASK_ID))}))

    def _write_output(self):
        return fixtures.task_output_path(self.tmproot.name, self.TASK_ID,
                                         session=self.SESSION)

    def discover(self):
        return ws.discover_bg_tasks(tmp_root=self.tmproot.name,
                                    projects_root=self.root)

    def test_malformed_notification_is_present_but_not_definitive(self):
        # confirma el escenario: la notificación SÍ existe (info no-None)
        # pero ni status ni exit dicen nada -- es EXACTAMENTE el caso real
        # medido (#bzc2a1f1a: command=None, status=None, exit=None).
        self._write_malformed_notification()
        parent = ws.parent_session_path(self.root, fixtures.CWD_ENC,
                                        self.SESSION)
        info = ws.session_task_info(parent).get(self.TASK_ID)
        self.assertIsNotNone(info)
        self.assertIsNone(info["status"])
        self.assertIsNone(info["exit"])

    def test_malformed_notification_with_stale_mtime_is_ended(self):
        # LA regresión: MISMA notificación basura, pero el .output lleva más
        # del running_sec de fábrica sin escribirse -- ya NO puede ser
        # 'running' para siempre.
        self._write_malformed_notification()
        path = self._write_output()
        fixtures._w(path, "salida vieja\n")
        fixtures.age_files(ws.TASK_RUNNING_SEC + 60, path)
        t = next(x for x in self.discover() if x["taskid"] == self.TASK_ID)
        self.assertEqual(t["state"], "ended")

    def test_malformed_notification_with_fresh_mtime_is_running(self):
        # la MISMA notificación basura, pero actividad reciente -- sigue
        # siendo 'running' (no penalizamos una tarea que de verdad escribe).
        self._write_malformed_notification()
        path = self._write_output()
        fixtures._w(path, "salida reciente\n")
        t = next(x for x in self.discover() if x["taskid"] == self.TASK_ID)
        self.assertEqual(t["state"], "running")


class TestDiscoverBgTasksMissingParent(TaskDiscoveryCase):
    """Un .output cuya sesión padre NO existe en absoluto bajo projects_root:
    la tarea sigue apareciendo -- id + mtime, status None, running, sin
    lanzar -- exactamente el mismo criterio defensivo que
    session_task_info() ya aplica a un parent inexistente."""

    def test_orphan_task_still_appears(self):
        orphan_id = "torphan1"
        path = fixtures.task_output_path(self.tmproot.name, orphan_id,
                                         session="sess-no-parent-at-all")
        fixtures._w(path, "salida huerfana\n")
        tasks = ws.discover_bg_tasks(tmp_root=self.tmproot.name,
                                     projects_root=self.root)
        t = self.by_id(tasks, orphan_id)
        self.assertEqual(t["session"], "sess-no-parent-at-all")
        self.assertIsNone(t["command"])
        self.assertIsNone(t["status"])
        self.assertIsNone(t["exit"])
        self.assertEqual(t["state"], "running")
        self.assertIsNotNone(t["activity"])


class TestDiscoverBgTasksAutoDiscovery(unittest.TestCase):
    """tmp_root=None: descubre la base 'claude-*' por glob bajo
    tempfile.gettempdir() -- SIN construir un uid, SIN hardcodear
    /tmp/claude-1000. Se simula parcheando tempfile.gettempdir()."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fake_tmpdir = tempfile.TemporaryDirectory()
        # base real que un usuario tendría: <tempdir>/claude-<algo>
        self.base = os.path.join(self.fake_tmpdir.name, "claude-9999")
        os.makedirs(self.base)
        self.root = fixtures.build_tree(self.tmp.name, self.base)

    def tearDown(self):
        self.tmp.cleanup()
        self.fake_tmpdir.cleanup()

    def test_auto_discovery_finds_fixture_tasks(self):
        # ASSERT superset, no igualdad: '/tmp' es candidato EXTRA fijo en
        # POSIX (a propósito, ver _bg_tmp_bases) y esta misma máquina de
        # desarrollo tiene su propio /tmp/claude-<uid> real con tareas del
        # usuario -- la igualdad exacta haría el test frágil ante el estado
        # de la máquina que lo corre, no ante el código bajo prueba.
        with unittest.mock.patch.object(ws.tempfile, "gettempdir",
                                        return_value=self.fake_tmpdir.name):
            tasks = ws.discover_bg_tasks(projects_root=self.root)
        ids = {t["taskid"] for t in tasks}
        self.assertTrue(
            {fixtures.TASK_DONE_ID, fixtures.TASK_FAILED_ID,
             fixtures.TASK_RUNNING_ID}.issubset(ids))
        fixture_tasks = [t for t in tasks if t["taskid"] in
                         (fixtures.TASK_DONE_ID, fixtures.TASK_FAILED_ID,
                          fixtures.TASK_RUNNING_ID)]
        self.assertTrue(all(t["cwd"] == fixtures.CWD_ENC
                            for t in fixture_tasks))


class TestDiscoverBgTasksNonexistentTmpRoot(unittest.TestCase):
    def test_nonexistent_tmp_root_is_empty_list(self):
        self.assertEqual(
            ws.discover_bg_tasks(tmp_root="/no/such/dir/at/all-98765",
                                 projects_root="/no/such/root-98765"),
            [])

    def test_nonexistent_projects_root_alone_does_not_crash(self):
        with tempfile.TemporaryDirectory() as tmp, \
                tempfile.TemporaryDirectory() as tmproot:
            root = fixtures.build_tree(tmp, tmproot)
            tasks = ws.discover_bg_tasks(
                tmp_root=tmproot, projects_root="/no/such/root-98765")
            # las 3 tareas siguen en disco -- sólo su enriquecimiento falta
            self.assertEqual(len(tasks), 3)
            self.assertTrue(all(t["command"] is None for t in tasks))


class TestDiscoverBgTasksWindowsSimulation(TaskDiscoveryCase):
    """Simula Windows borrando os.getuid del módulo os: discover_bg_tasks()
    nunca debería tocarlo (el enfoque es glob 'claude-*', no construir un
    uid), así que el resultado tiene que ser IDÉNTICO con o sin el atributo."""

    def test_discovery_unaffected_by_missing_getuid(self):
        had_getuid = hasattr(os, "getuid")
        saved = getattr(os, "getuid", None)
        if had_getuid:
            del os.getuid
        try:
            tasks = ws.discover_bg_tasks(tmp_root=self.tmproot.name,
                                         projects_root=self.root)
        finally:
            if had_getuid:
                os.getuid = saved
        ids = {t["taskid"] for t in tasks}
        self.assertEqual(ids, {fixtures.TASK_DONE_ID, fixtures.TASK_FAILED_ID,
                               fixtures.TASK_RUNNING_ID})


# --- tarea 17/v0.4.0: excluir agent-ids, since/limit acotados, find_bg_tasks
class TestAgentOutputExcluded(TaskDiscoveryCase):
    """.output cuyo nombre es un agentId (17 caracteres: 'a' + 16 hex, ver
    ws._BG_AGENT_OUTPUT_RE) NO es una tarea Bash -- build_tree() ya deja
    fixtures.TASK_AGENT_OUTPUT_ID bajo el MISMO tasks/ que las tres tareas
    reales para blindar justo esto."""

    def test_agent_output_absent_from_discover_bg_tasks(self):
        ids = {t["taskid"] for t in ws.discover_bg_tasks(
            tmp_root=self.tmproot.name, projects_root=self.root)}
        self.assertNotIn(fixtures.TASK_AGENT_OUTPUT_ID, ids)
        # la exclusión no se lleva nada más por delante
        self.assertEqual(ids, {fixtures.TASK_DONE_ID, fixtures.TASK_FAILED_ID,
                               fixtures.TASK_RUNNING_ID})

    def test_agent_output_absent_from_find_bg_tasks(self):
        # ni siquiera un glob por el PROPIO prefijo del agentId debe colarlo.
        hits = ws.find_bg_tasks(fixtures.TASK_AGENT_OUTPUT_ID,
                                tmp_root=self.tmproot.name,
                                projects_root=self.root)
        self.assertEqual(hits, [])

    def test_bare_a_prefix_never_returns_the_agent_output(self):
        hits = ws.find_bg_tasks("a", tmp_root=self.tmproot.name,
                                projects_root=self.root)
        ids = {t["taskid"] for t in hits}
        self.assertNotIn(fixtures.TASK_AGENT_OUTPUT_ID, ids)


class BoundedTasksCase(unittest.TestCase):
    """N tareas propias (sin las tres de fixtures.build_tree, para no
    mezclar) con mtimes EXPLÍCITOS vía age_files -- el índice ALTO ==
    escrita más tarde == más RECIENTE, la ordenación por actividad DESC de
    discover_bg_tasks() debe reflejarlo exactamente."""

    N = 12
    SESSION = "sess-bounded"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmproot = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.ids = []
        for i in range(self.N):
            tid = "tbounded%02d" % i
            self.ids.append(tid)
            path = fixtures.task_output_path(self.tmproot.name, tid,
                                             session=self.SESSION)
            fixtures._w(path, "salida %d\n" % i)
            fixtures.age_files(self.N - i, path)  # i alto -> secs bajo -> reciente

    def tearDown(self):
        self.tmp.cleanup()
        self.tmproot.cleanup()

    def discover(self, **kw):
        return ws.discover_bg_tasks(tmp_root=self.tmproot.name,
                                    projects_root=self.root, **kw)


class TestDiscoverBgTasksLimit(BoundedTasksCase):
    LIMIT = 5

    def test_limit_keeps_exactly_n_most_recent(self):
        tasks = self.discover(limit=self.LIMIT)
        self.assertEqual(len(tasks), self.LIMIT)
        got_ids = {t["taskid"] for t in tasks}
        # los LIMIT últimos de self.ids son los más RECIENTES (ver setUp)
        self.assertEqual(got_ids, set(self.ids[-self.LIMIT:]))

    def test_limit_bounds_the_enrichment_calls(self):
        # session_task_info() es la fase CARA (parsea la sesión padre) --
        # con limit debe llamarse a lo sumo LIMIT veces, nunca N.
        calls = []
        real = ws.session_task_info

        def spy(path):
            calls.append(path)
            return real(path)

        with unittest.mock.patch.object(ws, "session_task_info", spy):
            self.discover(limit=self.LIMIT)
        self.assertLessEqual(len(calls), self.LIMIT)

    def test_no_limit_enriches_everything_like_before(self):
        calls = []
        real = ws.session_task_info

        def spy(path):
            calls.append(path)
            return real(path)

        with unittest.mock.patch.object(ws, "session_task_info", spy):
            tasks = self.discover()
        self.assertEqual(len(tasks), self.N)
        self.assertEqual(len(calls), self.N)


class TestDiscoverBgTasksSince(TaskDiscoveryCase):
    """since (tarea 17/v0.4.0): un candidato cuya actividad cae ANTES del
    corte queda fuera -- ejercitado con el gate real de "hoy"
    (ws._midnight_today), no un corte arbitrario."""

    def test_task_aged_before_midnight_is_dropped(self):
        path = fixtures.task_output_path(self.tmproot.name,
                                         fixtures.TASK_DONE_ID)
        # 30h de margen: sea cual sea la hora local a la que corra el test
        # (con DST incluido, +/-1h), esto cae SIEMPRE antes de la medianoche
        # de HOY.
        fixtures.age_files(30 * 3600, path)
        since = ws._midnight_today()
        tasks = ws.discover_bg_tasks(tmp_root=self.tmproot.name,
                                     projects_root=self.root, since=since)
        ids = {t["taskid"] for t in tasks}
        self.assertNotIn(fixtures.TASK_DONE_ID, ids)
        # las otras dos -- mtime de HOY, recién escritas por build_tree()  --
        # siguen dentro del corte.
        self.assertIn(fixtures.TASK_FAILED_ID, ids)
        self.assertIn(fixtures.TASK_RUNNING_ID, ids)

    def test_since_none_is_the_old_unbounded_behaviour(self):
        path = fixtures.task_output_path(self.tmproot.name,
                                         fixtures.TASK_DONE_ID)
        fixtures.age_files(30 * 3600, path)
        tasks = ws.discover_bg_tasks(tmp_root=self.tmproot.name,
                                     projects_root=self.root)  # since=None
        ids = {t["taskid"] for t in tasks}
        self.assertIn(fixtures.TASK_DONE_ID, ids)  # nada se descarta


class TestFindBgTasks(TaskDiscoveryCase):
    """find_bg_tasks(): glob DIRECTO por prefijo, sin censar el árbol
    entero -- lo que --task/'/api/task/<id>' usan desde la tarea 17."""

    def test_finds_by_unambiguous_prefix(self):
        hits = ws.find_bg_tasks(fixtures.TASK_DONE_ID[:6],
                                tmp_root=self.tmproot.name,
                                projects_root=self.root)
        self.assertEqual({t["taskid"] for t in hits}, {fixtures.TASK_DONE_ID})
        self.assertEqual(hits[0]["command"], fixtures.TASK_DONE_CMD)
        self.assertEqual(hits[0]["state"], "done")

    def test_common_prefix_returns_all_matches(self):
        hits = ws.find_bg_tasks("task", tmp_root=self.tmproot.name,
                                projects_root=self.root)
        ids = {t["taskid"] for t in hits}
        self.assertEqual(ids, {fixtures.TASK_DONE_ID, fixtures.TASK_FAILED_ID,
                               fixtures.TASK_RUNNING_ID})

    def test_empty_or_bad_prefix_returns_empty_list(self):
        self.assertEqual(ws.find_bg_tasks(""), [])
        self.assertEqual(ws.find_bg_tasks(None), [])
        self.assertEqual(ws.find_bg_tasks("../etc"), [])
        self.assertEqual(ws.find_bg_tasks("a" + os.sep + "b"), [])
        self.assertEqual(ws.find_bg_tasks("bad\x00id"), [])

    def test_finds_a_task_left_out_by_a_dashboard_cap(self):
        # tope explícito (mtimes propios, no el orden de escritura de
        # build_tree) para que quede determinista qué se cae del tope.
        fixtures.age_files(30, fixtures.task_output_path(
            self.tmproot.name, fixtures.TASK_DONE_ID))
        fixtures.age_files(20, fixtures.task_output_path(
            self.tmproot.name, fixtures.TASK_FAILED_ID))
        fixtures.age_files(10, fixtures.task_output_path(
            self.tmproot.name, fixtures.TASK_RUNNING_ID))
        capped = ws.discover_bg_tasks(tmp_root=self.tmproot.name,
                                      projects_root=self.root, limit=1)
        self.assertEqual({t["taskid"] for t in capped},
                         {fixtures.TASK_RUNNING_ID})
        # TASK_DONE_ID se quedó fuera del tope -- sigue alcanzable por id.
        hits = ws.find_bg_tasks(fixtures.TASK_DONE_ID,
                                tmp_root=self.tmproot.name,
                                projects_root=self.root)
        self.assertEqual({t["taskid"] for t in hits}, {fixtures.TASK_DONE_ID})


class TestFlatItems(TaskDiscoveryCase):
    """flat_items(): SIBLING de flat_agents() (no un reemplazo -- ver su
    docstring) que además une las tareas background de discover_bg_tasks().
    build_tree(root, tmproot) YA deja agentes (workflow/subagent) bajo root
    Y tareas bajo tmproot, así que un solo árbol sirve para las dos mitades."""

    def test_includes_both_agents_and_tasks(self):
        items = ws.flat_items(self.root, tmp_root=self.tmproot.name)
        kinds = {e["kind"] for e in items}
        self.assertIn("workflow", kinds)
        self.assertIn("subagent", kinds)
        self.assertIn("task", kinds)

    def test_task_entries_have_taskid_and_readable_activity(self):
        items = ws.flat_items(self.root, tmp_root=self.tmproot.name)
        task_entries = [e for e in items if e["kind"] == "task"]
        ids = {e["taskid"] for e in task_entries}
        self.assertEqual(ids, {fixtures.TASK_DONE_ID, fixtures.TASK_FAILED_ID,
                               fixtures.TASK_RUNNING_ID})
        for e in task_entries:
            self.assertIsNotNone(ws.live_activity_of(e))

    def test_flat_agents_itself_is_unchanged(self):
        # flat_items no es un reemplazo: flat_agents() sigue devolviendo
        # SOLO agentes, sin 'task' colado.
        agents_only = ws.flat_agents(self.root)
        self.assertNotIn("task", {e["kind"] for e in agents_only})


# --- tarea 13: CLI --tasks / --task / --tmp-root / vista viva --------------
class CliTasksBase(unittest.TestCase):
    """build_tree(root, tmproot) YA deja las tres tareas de fixtures bajo
    tmproot -- misma pareja root/tmproot que TaskDiscoveryCase de más
    arriba, pero conducida por main() vía run_cli(), no llamando a
    discover_bg_tasks() directamente: el bug de referencia (--agent que se
    caía a la vista viva por un `if` que no lo nombraba) vivía en el
    despachador."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmproot = tempfile.TemporaryDirectory()
        self.root = fixtures.build_tree(self.tmp.name, self.tmproot.name)

    def tearDown(self):
        self.tmp.cleanup()
        self.tmproot.cleanup()

    def cli(self, *argv):
        return run_cli("--root", self.root, "--tmp-root", self.tmproot.name,
                       *argv)


class TestTasksFlag(CliTasksBase):
    def test_json_tasks_lists_all_three_with_states_and_commands(self):
        out, code = self.cli("--json", "--tasks")
        self.assertEqual(code, 0)
        data = json.loads(out)
        by_id = {t["taskid"]: t for t in data}
        self.assertEqual(set(by_id), {fixtures.TASK_DONE_ID,
                                      fixtures.TASK_FAILED_ID,
                                      fixtures.TASK_RUNNING_ID})
        self.assertEqual(by_id[fixtures.TASK_DONE_ID]["state"], "done")
        self.assertEqual(by_id[fixtures.TASK_DONE_ID]["command"],
                         fixtures.TASK_DONE_CMD)
        self.assertEqual(by_id[fixtures.TASK_DONE_ID]["exit"], 0)
        self.assertEqual(by_id[fixtures.TASK_FAILED_ID]["state"], "failed")
        self.assertEqual(by_id[fixtures.TASK_FAILED_ID]["command"],
                         fixtures.TASK_FAILED_CMD)
        self.assertEqual(by_id[fixtures.TASK_RUNNING_ID]["state"], "running")

    def test_markdown_tasks_prints_a_table_with_all_three(self):
        out, code = self.cli("--markdown", "--tasks")
        self.assertEqual(code, 0)
        self.assertIn(fixtures.TASK_DONE_ID, out)
        self.assertIn(fixtures.TASK_FAILED_ID, out)
        self.assertIn(fixtures.TASK_RUNNING_ID, out)
        self.assertIn(fixtures.TASK_DONE_CMD, out)

    def test_text_tasks_prints_all_three(self):
        out, code = self.cli("--tasks")
        self.assertEqual(code, 0)
        self.assertIn(fixtures.TASK_DONE_ID, out)
        self.assertIn(fixtures.TASK_FAILED_ID, out)
        self.assertIn(fixtures.TASK_RUNNING_ID, out)

    def test_tasks_alone_does_not_fall_through_to_the_live_view(self):
        """El bug de referencia (ver docstring del módulo de test_cli_
        subagents.py): --tasks a solas (sin --json, sin --markdown) tiene
        que dar el índice de tareas, no la vista viva de workflows."""
        out, code = self.cli("--tasks")
        self.assertEqual(code, 0)
        self.assertNotIn(LIVE_HEADER, out)
        self.assertNotIn("ACTIVO", out)  # cabecera de print_active_text


class TestEndedStateInCli(CliTasksBase):
    """'ended' (tarea 18/v0.4.x) tiene que aparecer en las TRES salidas del
    CLI -- json/markdown/texto -- exactamente igual que running/done/failed,
    y NUNCA en la vista viva por defecto (mismo criterio que
    TestTasksInLiveView: live_bg_tasks() sólo deja pasar 'running')."""

    ENDED_ID = "tendedcli1"

    def setUp(self):
        super().setUp()
        path = fixtures.task_output_path(self.tmproot.name, self.ENDED_ID,
                                         session="sess-endedcli")
        fixtures._w(path, "abandonada de verdad\n")
        fixtures.age_files(ws.TASK_RUNNING_SEC + 60, path)

    def test_json_tasks_reports_ended(self):
        out, code = self.cli("--json", "--tasks")
        self.assertEqual(code, 0)
        by_id = {t["taskid"]: t for t in json.loads(out)}
        self.assertEqual(by_id[self.ENDED_ID]["state"], "ended")

    def test_markdown_tasks_shows_the_ended_label(self):
        out, code = self.cli("--markdown", "--tasks")
        self.assertEqual(code, 0)
        self.assertIn(self.ENDED_ID, out)
        self.assertIn(ws._bg_task_state_label("ended"), out)

    def test_text_tasks_shows_the_ended_label(self):
        out, code = self.cli("--tasks")
        self.assertEqual(code, 0)
        self.assertIn(self.ENDED_ID, out)
        self.assertIn(ws._bg_task_state_label("ended"), out)

    def test_ended_task_absent_from_default_live_view(self):
        out, code = self.cli()  # sin --tasks: vista viva por defecto
        self.assertEqual(code, 0)
        self.assertNotIn(self.ENDED_ID, out)

    def test_ended_task_absent_from_json_active(self):
        out, code = self.cli("--json", "--active")
        self.assertEqual(code, 0)
        ids = {e.get("taskid") for e in json.loads(out) if "taskid" in e}
        self.assertNotIn(self.ENDED_ID, ids)


class TestHistoryLimitCapsCliTasks(unittest.TestCase):
    """history_limit (tarea 17/v0.4.0): --tasks lo respeta de verdad --
    drivea main() (run_cli) para blindar la resolución settings-file ->
    argparse, no sólo discover_bg_tasks() a solas (mismo criterio que el
    resto de settings de este plugin, ver test_settings.py)."""

    N = 8
    LIMIT = 3

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmproot = tempfile.TemporaryDirectory()
        self.cwd = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        os.makedirs(os.path.join(self.cwd.name, ".claude"), exist_ok=True)
        for i in range(self.N):
            path = fixtures.task_output_path(
                self.tmproot.name, "thist%02d" % i, session="sess-histcap")
            fixtures._w(path, "salida %d\n" % i)
            fixtures.age_files(self.N - i, path)  # todas HOY, orden estable

    def tearDown(self):
        self.tmp.cleanup()
        self.tmproot.cleanup()
        self.cwd.cleanup()

    def _write_settings(self, limit):
        path = os.path.join(self.cwd.name, ".claude", "bg-monitor.local.md")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("---\nhistory_limit: %d\n---\n" % limit)

    def _cli_from_cwd(self, *argv):
        old_cwd = os.getcwd()
        os.chdir(self.cwd.name)
        try:
            return run_cli("--root", self.root, "--tmp-root",
                           self.tmproot.name, *argv)
        finally:
            os.chdir(old_cwd)

    def test_default_limit_30_shows_all_eight(self):
        out, code = self._cli_from_cwd("--json", "--tasks")
        self.assertEqual(code, 0)
        self.assertEqual(len(json.loads(out)), self.N)  # 8 < 30, nada cortado

    def test_settings_history_limit_caps_the_json_output(self):
        self._write_settings(self.LIMIT)
        out, code = self._cli_from_cwd("--json", "--tasks")
        self.assertEqual(code, 0)
        self.assertEqual(len(json.loads(out)), self.LIMIT)

    def test_settings_history_limit_caps_the_markdown_output(self):
        self._write_settings(self.LIMIT)
        out, code = self._cli_from_cwd("--markdown", "--tasks")
        self.assertEqual(code, 0)
        shown = sum(1 for tid in
                   ("thist%02d" % i for i in range(self.N)) if tid in out)
        self.assertEqual(shown, self.LIMIT)
        self.assertIn(str(self.LIMIT), out)  # "mostrando N recientes"


class TestTaskFlag(CliTasksBase):
    def test_task_by_prefix_shows_command_state_exit_and_output_tail(self):
        out, code = self.cli("--markdown", "--task", fixtures.TASK_DONE_ID[:6])
        self.assertEqual(code, 0)
        self.assertIn(fixtures.TASK_DONE_ID, out)
        self.assertIn(fixtures.TASK_DONE_CMD, out)
        self.assertIn("hecho", out)  # contenido real del .output (fixtures)

    def test_json_task_detail_has_output_tail_and_exit(self):
        out, code = self.cli("--json", "--task", fixtures.TASK_DONE_ID)
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(len(data), 1)
        d = data[0]
        self.assertEqual(d["taskid"], fixtures.TASK_DONE_ID)
        self.assertEqual(d["command"], fixtures.TASK_DONE_CMD)
        self.assertEqual(d["exit"], 0)
        self.assertIn("hecho", d["outputTail"])
        self.assertFalse(d["outputTruncated"])

    def test_task_text_mode_shows_output_tail(self):
        out, code = self.cli("--task", fixtures.TASK_FAILED_ID)
        self.assertEqual(code, 0)
        self.assertIn(fixtures.TASK_FAILED_ID, out)
        self.assertIn(fixtures.TASK_FAILED_CMD, out)
        self.assertIn("boom", out)  # contenido real del .output (fixtures)

    def test_task_not_found_prints_message_and_exits_zero(self):
        """NUNCA exit != 0: el comando de la tarea 13 encadena los tres
        lanzadores de Python con `||`; un exit distinto de 0 re-ejecutaría
        el script entero con el siguiente intérprete."""
        out, code = self.cli("--markdown", "--task", "no-such-task-xyz")
        self.assertEqual(code, 0)
        self.assertIn("no-such-task-xyz", out)

    def test_json_task_not_found_is_an_empty_list(self):
        out, code = self.cli("--json", "--task", "no-such-task-xyz")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), [])

    def test_task_ambiguous_prefix_lists_candidates_not_a_crash(self):
        # "task" es prefijo común de las tres tareas de fixtures.
        out, code = self.cli("--markdown", "--task", "task")
        self.assertEqual(code, 0)
        self.assertIn(fixtures.TASK_DONE_ID, out)
        self.assertIn(fixtures.TASK_FAILED_ID, out)
        self.assertIn(fixtures.TASK_RUNNING_ID, out)


class TestTasksInLiveView(CliTasksBase):
    """La vista viva por defecto (y --json --active) incluye las tareas
    'running' -- nunca las 'done'/'failed', que viven bajo --tasks."""

    def test_default_markdown_view_lists_only_the_running_task(self):
        out, code = self.cli("--markdown")
        self.assertEqual(code, 0)
        self.assertIn(fixtures.TASK_RUNNING_ID, out)
        self.assertNotIn(fixtures.TASK_DONE_ID, out)
        self.assertNotIn(fixtures.TASK_FAILED_ID, out)

    def test_default_text_view_lists_only_the_running_task(self):
        out, code = self.cli()
        self.assertEqual(code, 0)
        self.assertIn(fixtures.TASK_RUNNING_ID, out)
        self.assertNotIn(fixtures.TASK_DONE_ID, out)
        self.assertNotIn(fixtures.TASK_FAILED_ID, out)

    def test_json_active_lists_only_the_running_task(self):
        out, code = self.cli("--json", "--active")
        self.assertEqual(code, 0)
        data = json.loads(out)
        task_entries = [d for d in data if d.get("kind") == "task"]
        ids = {t["taskid"] for t in task_entries}
        self.assertEqual(ids, {fixtures.TASK_RUNNING_ID})

    # --- tarea 17/v0.4.0: gate de "HOY" -- una tarea 'running' aparente
    # cuya última actividad es de AYER no debe seguir pintándose como en
    # marcha ("nada corriendo más allá de hoy", feedback del usuario). -----
    def _age_running_task_before_midnight(self):
        path = fixtures.task_output_path(self.tmproot.name,
                                         fixtures.TASK_RUNNING_ID)
        fixtures.age_files(30 * 3600, path)  # margen de sobra, ver test_tasks

    def test_markdown_view_hides_a_running_task_aged_before_midnight(self):
        self._age_running_task_before_midnight()
        out, code = self.cli("--markdown")
        self.assertEqual(code, 0)
        self.assertNotIn(fixtures.TASK_RUNNING_ID, out)

    def test_text_view_hides_a_running_task_aged_before_midnight(self):
        self._age_running_task_before_midnight()
        out, code = self.cli()
        self.assertEqual(code, 0)
        self.assertNotIn(fixtures.TASK_RUNNING_ID, out)

    def test_json_active_hides_a_running_task_aged_before_midnight(self):
        self._age_running_task_before_midnight()
        out, code = self.cli("--json", "--active")
        self.assertEqual(code, 0)
        data = json.loads(out)
        task_entries = [d for d in data if d.get("kind") == "task"]
        self.assertEqual(task_entries, [])


class TestRunningTaskImmuneToHistoryCap(unittest.TestCase):
    """Fix v0.4 (F1, review real): una tarea 'running' de verdad NUNCA puede
    desaparecer de la vista viva (CLI por defecto / --active / --json
    --active) por el tope de history_limit. Antes de este fix, la vista viva
    llamaba discover_bg_tasks(since=hoy, limit=history_limit) y DESPUÉS
    filtraba a state=='running' (live_bg_tasks()) -- pero ese `limit` se
    aplica sobre TODAS las tareas de hoy (running+done+failed) ordenadas por
    actividad, así que en una sesión concurrida >= history_limit tareas
    TERMINADAS con actividad más reciente que la que sigue corriendo la
    desplazaban fuera del top-N recortado, y la tarea viva desaparecía de
    "en curso" sin haber terminado. running_bg_tasks() (censo separado, sin
    tope -- ver su docstring en bg-monitor.py) es ahora la fuente de la
    vista viva.

    Fixture EXACTA del bug: history_limit muy pequeño (LIMIT) + LIMIT
    tareas 'done' -- con notificación real, así que su estado está FORZADO a
    'done' sin importar su edad -- todas con actividad MÁS reciente que una
    tarea 'running' de verdad (sin notificación, actividad dentro de
    task_running_sec). Bajo el tope viejo, esa running quedaba en el puesto
    LIMIT+1 por actividad y se caía del corte."""

    LIMIT = 3
    RUNNING_ID = "trunimmune1"
    RUNNING_AGE = 60  # << TASK_RUNNING_SEC (300s de fábrica) -> 'running'
    DONE_SESSION = "sess-immune-done"
    RUNNING_SESSION = "sess-immune-running"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmproot = tempfile.TemporaryDirectory()
        self.cwd = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        os.makedirs(os.path.join(self.cwd.name, ".claude"), exist_ok=True)
        settings_path = os.path.join(self.cwd.name, ".claude",
                                     "bg-monitor.local.md")
        with open(settings_path, "w", encoding="utf-8") as fh:
            fh.write("---\nhistory_limit: %d\n---\n" % self.LIMIT)

        # LIMIT tareas 'done' -- notificación real (estado forzado, pase lo
        # que pase su edad), todas con mtime MÁS reciente que la running de
        # abajo -- lo que ocupa el top del tope viejo y desplaza a la viva.
        proj = os.path.join(self.root, fixtures.CWD_ENC)
        done_recs = []
        for i in range(self.LIMIT):
            tid = "tdoneimmune%d" % i
            tool_use_id = "tu-immune-%d" % i
            out_path = fixtures.task_output_path(
                self.tmproot.name, tid, session=self.DONE_SESSION)
            fixtures._w(out_path, "hecho %d\n" % i)
            fixtures.age_files(i + 1, out_path)  # 1..LIMIT s: muy reciente
            done_recs.append({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": tool_use_id, "name": "Bash",
                 "input": {"command": "echo %d" % i,
                          "run_in_background": True,
                          "description": "filler done %d" % i}}]}})
            done_recs.append({
                "type": "queue-operation", "operation": "task-notification",
                "sessionId": self.DONE_SESSION,
                "content": (
                    "<task-notification>\n"
                    "<task-id>%s</task-id>\n"
                    "<tool-use-id>%s</tool-use-id>\n"
                    "<output-file>%s</output-file>\n"
                    "<status>completed</status>\n"
                    "<summary>Background command completed "
                    "(exit code 0)</summary>\n"
                    "</task-notification>" % (tid, tool_use_id, out_path))})
        fixtures._w(os.path.join(proj, self.DONE_SESSION + ".jsonl"),
                   fixtures.jl(*done_recs))

        # La tarea que SIGUE corriendo -- sin notificación (ausente ==
        # corriendo, ver TestSessionTaskInfo), actividad DENTRO de
        # task_running_sec (-> 'running'), pero más VIEJA que las LIMIT
        # 'done' de arriba: el escenario exacto del bug.
        self.running_path = fixtures.task_output_path(
            self.tmproot.name, self.RUNNING_ID, session=self.RUNNING_SESSION)
        fixtures._w(self.running_path, "todavia...\n")
        fixtures.age_files(self.RUNNING_AGE, self.running_path)

    def tearDown(self):
        self.tmp.cleanup()
        self.tmproot.cleanup()
        self.cwd.cleanup()

    def _cli(self, *argv):
        old_cwd = os.getcwd()
        os.chdir(self.cwd.name)
        try:
            return run_cli("--root", self.root, "--tmp-root",
                           self.tmproot.name, *argv)
        finally:
            os.chdir(old_cwd)

    def test_history_cap_really_would_have_evicted_it(self):
        # Confirma que la fixture reproduce el bug de verdad: el MISMO
        # since/limit que usaba la vista viva ANTES de este fix deja la
        # tarea running fuera del censo acotado.
        now = time.time()
        capped = ws.discover_bg_tasks(
            tmp_root=self.tmproot.name, projects_root=self.root,
            since=ws._midnight_today(now), limit=self.LIMIT, now=now)
        ids = {t["taskid"] for t in capped}
        self.assertNotIn(self.RUNNING_ID, ids,
                         "fixture mal construida: el tope no desplaza a la "
                         "tarea running -- este test no reproduce el bug")

    def test_default_markdown_view_still_shows_the_running_task(self):
        out, code = self._cli("--markdown")
        self.assertEqual(code, 0)
        self.assertIn(self.RUNNING_ID, out)

    def test_default_text_view_still_shows_the_running_task(self):
        out, code = self._cli()
        self.assertEqual(code, 0)
        self.assertIn(self.RUNNING_ID, out)

    def test_json_active_still_shows_the_running_task(self):
        out, code = self._cli("--json", "--active")
        self.assertEqual(code, 0)
        data = json.loads(out)
        ids = {e.get("taskid") for e in data if e.get("kind") == "task"}
        self.assertIn(self.RUNNING_ID, ids)

    def test_running_bg_tasks_itself_finds_it(self):
        # Unidad, sin pasar por main(): running_bg_tasks() es la fuente
        # nueva de la vista viva -- ver su docstring en bg-monitor.py.
        now = time.time()
        found = ws.running_bg_tasks(tmp_root=self.tmproot.name,
                                    projects_root=self.root, now=now)
        ids = {t["taskid"] for t in found}
        self.assertIn(self.RUNNING_ID, ids)
        self.assertTrue(all(t["state"] == "running" for t in found))


class TestTmpRootFlagPrecedence(unittest.TestCase):
    """--tmp-root explícito > tmp_root de .claude/bg-monitor.local.md >
    default (None, autodetectar) -- MISMO patrón de centinela ya probado
    para --active-window en test_settings.py, aquí a nivel de CLI completo
    (run_cli) porque lo que hay que blindar es la resolución DENTRO de
    main(), no sólo load_settings()."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmproot_explicit = tempfile.TemporaryDirectory()
        self.tmproot_settings = tempfile.TemporaryDirectory()
        self.cwd = tempfile.TemporaryDirectory()
        os.makedirs(os.path.join(self.cwd.name, ".claude"), exist_ok=True)
        self.root = fixtures.build_tree(self.tmp.name,
                                        self.tmproot_explicit.name)

    def tearDown(self):
        self.tmp.cleanup()
        self.tmproot_explicit.cleanup()
        self.tmproot_settings.cleanup()
        self.cwd.cleanup()

    def _write_settings(self, tmp_root_value):
        path = os.path.join(self.cwd.name, ".claude", "bg-monitor.local.md")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("---\ntmp_root: %s\n---\n" % tmp_root_value)

    def _cli_from_cwd(self, *argv):
        old_cwd = os.getcwd()
        os.chdir(self.cwd.name)
        try:
            return run_cli("--root", self.root, *argv)
        finally:
            os.chdir(old_cwd)

    def test_explicit_flag_beats_settings_file(self):
        # settings apunta a un tmproot VACÍO (sin las tareas de fixtures);
        # si el flag explícito no ganase, el resultado saldría vacío.
        self._write_settings(self.tmproot_settings.name)
        out, code = self._cli_from_cwd(
            "--json", "--tasks", "--tmp-root", self.tmproot_explicit.name)
        self.assertEqual(code, 0)
        ids = {t["taskid"] for t in json.loads(out)}
        self.assertEqual(ids, {fixtures.TASK_DONE_ID, fixtures.TASK_FAILED_ID,
                               fixtures.TASK_RUNNING_ID})

    def test_settings_file_used_when_no_flag(self):
        # tarea propia en el tmproot de SETTINGS, distinguible de las tres
        # de fixtures (que viven en tmproot_explicit, no en este árbol).
        fixtures._w(fixtures.task_output_path(self.tmproot_settings.name,
                                              "tviasettings1"),
                    "via settings\n")
        self._write_settings(self.tmproot_settings.name)
        out, code = self._cli_from_cwd("--json", "--tasks")
        self.assertEqual(code, 0)
        ids = {t["taskid"] for t in json.loads(out)}
        self.assertIn("tviasettings1", ids)
        self.assertNotIn(fixtures.TASK_DONE_ID, ids)  # ese vive en el OTRO tmproot


class TestTaskRunningSecEffect(unittest.TestCase):
    """task_running_sec del settings file tiene que CAMBIAR de verdad la
    clasificación running/ended de una tarea SIN notificación -- no basta
    con que load_settings() lo parsee (mismo criterio que
    TestAgentSilentSecEffect de test_settings.py, aquí para el equivalente
    de tareas). Drivea main() de verdad ('--json --tasks') sobre el MISMO
    .output en disco, envejecido a un punto FIJO (STALE_S) que cae a un lado
    u otro del umbral según qué task_running_sec esté activo."""

    STALE_S = 200  # entre el settings pequeño (50s) y el grande (3600s)
    TASK_ID = "trunsectest1"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmproot = tempfile.TemporaryDirectory()
        self.cwd = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        os.makedirs(os.path.join(self.cwd.name, ".claude"), exist_ok=True)
        path = fixtures.task_output_path(self.tmproot.name, self.TASK_ID,
                                         session="sess-runsectest")
        fixtures._w(path, "trabajando\n")
        fixtures.age_files(self.STALE_S, path)

    def tearDown(self):
        self.tmp.cleanup()
        self.tmproot.cleanup()
        self.cwd.cleanup()

    def _write_settings(self, task_running_sec):
        path = os.path.join(self.cwd.name, ".claude", "bg-monitor.local.md")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("---\ntask_running_sec: %d\n---\n" % task_running_sec)

    def _task_state(self):
        old_cwd = os.getcwd()
        os.chdir(self.cwd.name)
        try:
            out, code = run_cli("--root", self.root, "--tmp-root",
                                self.tmproot.name, "--json", "--tasks")
        finally:
            os.chdir(old_cwd)
        self.assertEqual(code, 0)
        entries = json.loads(out)
        hits = [e for e in entries if e.get("taskid") == self.TASK_ID]
        self.assertEqual(len(hits), 1,
                         "esperaba exactamente 1 entrada para %s en %r"
                         % (self.TASK_ID, entries))
        return hits[0]["state"]

    def test_default_no_settings_file_stale_task_is_running(self):
        # STALE_S (200s) < TASK_RUNNING_SEC de fábrica (300s) -> 'running'
        self.assertLess(self.STALE_S, ws.TASK_RUNNING_SEC)
        self.assertEqual(self._task_state(), "running")

    def test_settings_file_lowers_threshold_flips_to_ended(self):
        # task_running_sec MENOR que STALE_S reclasifica la MISMA tarea, con
        # el MISMO .output en disco, a 'ended' -- la prueba de que el valor
        # viaja de verdad hasta _bg_task_state(), no sólo hasta
        # load_settings().
        self._write_settings(50)
        self.assertGreater(self.STALE_S, 50)
        self.assertEqual(self._task_state(), "ended")

    def test_settings_file_raises_threshold_stays_running(self):
        # task_running_sec MAYOR que STALE_S (y que el default de fábrica)
        # también se respeta -- no sólo el sentido "hacerlo más agresivo".
        self._write_settings(3600)
        self.assertEqual(self._task_state(), "running")


class TestNoUnguardedGetuid(unittest.TestCase):
    """Guarda estática: cualquier 'os.getuid' en bg-monitor.py tiene que
    aparecer en una línea que también mencione 'hasattr(os'. Hoy no se usa en
    absoluto (el discovery es por glob), así que esto pasa con 0 apariciones
    -- pero blinda contra que alguien lo cuele sin guardia mañana."""

    def test_every_os_getuid_is_hasattr_guarded(self):
        with open(BG_MONITOR_PATH, "r", encoding="utf-8") as fh:
            for lineno, line in enumerate(fh, 1):
                if "os.getuid(" in line:
                    self.assertIn(
                        "hasattr(os", line,
                        "os.getuid() sin guardia hasattr(os, 'getuid') en "
                        "bg-monitor.py:%d: %r" % (lineno, line))


if __name__ == "__main__":
    unittest.main()
