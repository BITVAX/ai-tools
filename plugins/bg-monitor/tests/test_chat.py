"""`--chat <ruta>`: resumir una SESIÓN de chat sin volcarla entera.

Un `.jsonl` de sesión pesa megas y no cabe en un contexto; lo que hace falta
para identificarla son cuatro cosas: cuánto abarca, con qué se pidió, cómo
acabó y cuánto se habló. Es la vista que resuelve el caso real de este repo —
una sesión que entró en un worktree se archiva bajo el slug de ESE cwd y
desaparece del `--resume` del proyecto principal: se encuentra el fichero,
pero no se sabe cuál es sin abrirlo.

Contrato:
  - el primer mensaje de usuario que se enseña es el primero ESCRITO POR UN
    HUMANO: en un transcript real los primeros `type: user` son `tool_result`,
    `<command-name>` y `<system-reminder>` — quedarse con el literal primero
    es enseñar fontanería del CLI en vez de lo que se pidió.
  - los timestamps son del fichero; sin ninguno legible se dice «—», no se
    inventa una fecha.
  - nunca sale con código != 0.
"""
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

import fixtures

ws = fixtures.load_web().ws


def run_cli(*argv):
    buf = io.StringIO()
    old, code = sys.argv, 0
    sys.argv = ["bg-monitor.py"] + list(argv)
    try:
        with redirect_stdout(buf):
            ws.main()
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 0
    finally:
        sys.argv = old
    return buf.getvalue(), code


def user(text, ts="2026-08-01T10:00:00.000Z"):
    return {"type": "user", "timestamp": ts,
            "message": {"role": "user", "content": text}}


def assistant(text, ts="2026-08-01T10:00:05.000Z"):
    return {"type": "assistant", "timestamp": ts,
            "message": {"role": "assistant",
                        "content": [{"type": "text", "text": text}]}}


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def write(self, *objs):
        p = os.path.join(self.dir, "sesion.jsonl")
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(fixtures.jl(*objs))
        return p


class TestSummary(Base):
    def test_span_and_counts(self):
        p = self.write(user("arregla el binder", "2026-08-01T10:00:00.000Z"),
                       assistant("hecho", "2026-08-01T11:30:00.000Z"))
        s = ws.summarize_chat_file(p)
        self.assertEqual(s["messages"], 2)
        self.assertEqual(s["firstTs"], "2026-08-01T10:00:00.000Z")
        self.assertEqual(s["lastTs"], "2026-08-01T11:30:00.000Z")

    def test_first_human_message_skips_the_cli_plumbing(self):
        """Los tres primeros `user` de un transcript real no los escribió
        nadie: un tool_result, la expansión de un slash command y un
        system-reminder. El primero de verdad es el cuarto."""
        p = self.write(
            {"type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "content": "ok"}]}},
            user("<command-name>/loop</command-name> arg"),
            user("<system-reminder>recuerda esto</system-reminder>"),
            user("updata el plugin bg-monitor"),
            assistant("voy"))
        s = ws.summarize_chat_file(p)
        self.assertEqual(s["firstUser"], "updata el plugin bg-monitor")

    def test_falls_back_to_the_first_user_when_none_looks_human(self):
        """Si TODO es fontanería, mejor enseñar la primera que nada: 'no hay
        mensaje humano' sería una conclusión, no un dato."""
        p = self.write(user("<system-reminder>solo esto</system-reminder>"))
        s = ws.summarize_chat_file(p)
        self.assertIn("system-reminder", s["firstUser"])

    def test_tail_is_the_last_n(self):
        p = self.write(*[user(f"mensaje {i}") for i in range(10)])
        s = ws.summarize_chat_file(p, tail=3)
        self.assertEqual(len(s["tail"]), 3)
        self.assertIn("mensaje 9", s["tail"][-1]["text"])

    def test_blocks_are_rendered_not_dumped(self):
        p = self.write({"type": "assistant", "timestamp": None,
                        "message": {"role": "assistant", "content": [
                            {"type": "thinking", "thinking": "mmm"},
                            {"type": "tool_use", "name": "Bash",
                             "input": {"command": "npm test"}},
                            {"type": "text", "text": "listo"}]}})
        s = ws.summarize_chat_file(p)
        text = s["tail"][-1]["text"]
        self.assertIn("Bash", text)
        self.assertIn("listo", text)

    def test_no_timestamps_is_a_dash_not_a_lie(self):
        p = self.write({"type": "user",
                        "message": {"role": "user", "content": "sin fecha"}})
        s = ws.summarize_chat_file(p)
        self.assertIsNone(s["firstTs"])

    def test_odd_records_cost_one_record(self):
        p = os.path.join(self.dir, "roto.jsonl")
        with open(p, "w", encoding="utf-8") as fh:
            fh.write("no es json\n" + json.dumps(user("bien")) + "\n[]\n")
        s = ws.summarize_chat_file(p)
        self.assertEqual(s["messages"], 1)

    def test_missing_file_is_an_error_field(self):
        s = ws.summarize_chat_file(os.path.join(self.dir, "no-existe"))
        self.assertTrue(s["error"])
        self.assertEqual(s["tail"], [])


class TestChatCli(Base):
    def setUp(self):
        super().setUp()
        self.p = self.write(user("arregla el binder"), assistant("hecho"))

    def test_markdown_is_dispatched(self):
        out, code = run_cli("--markdown", "--chat", self.p)
        self.assertEqual(code, 0)
        self.assertIn("arregla el binder", out)
        self.assertNotIn("Workflow activo", out)

    def test_text_mode(self):
        out, code = run_cli("--chat", self.p)
        self.assertEqual(code, 0)
        self.assertIn("arregla el binder", out)

    def test_json_parity(self):
        out, code = run_cli("--json", "--chat", self.p)
        self.assertEqual(code, 0)
        d = json.loads(out)
        self.assertEqual(d["kind"], "chat-file")
        self.assertEqual(d["messages"], 2)

    def test_tail_flag(self):
        out, code = run_cli("--json", "--chat", self.p, "--tail", "1")
        self.assertEqual(len(json.loads(out)["tail"]), 1)

    def test_missing_file_never_exits_nonzero(self):
        out, code = run_cli("--markdown", "--chat",
                            os.path.join(self.dir, "no-existe"))
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
