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
"""
import os
import tempfile
import unittest

import fixtures

ws = fixtures.load_web().ws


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


if __name__ == "__main__":
    unittest.main()
