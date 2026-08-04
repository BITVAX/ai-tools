"""`--file <ruta>`: leer un transcript que está DONDE ESTÁ.

`--agent` busca por id dentro del layout de `~/.claude/projects`. Eso cubre el
caso normal y deja fuera el que aparece justo cuando algo va mal: tienes la
RUTA de un `.jsonl`/`.output` (te la ha dado otra vista, la has encontrado a
mano, está en un árbol copiado con `--root` que no es el tuyo) y quieres ver
qué hay dentro sin inventarte un id ni montar un árbol falso alrededor.

Contrato:
  - render de intercambios: 💬 texto del agente, → tool_use, ← tool_result.
  - 0 bytes NO es "no hizo nada": el `.output` de un subagente terminado se
    trunca a 0. Se dice explícitamente en vez de pintar una lista vacía, que
    se lee como un hecho ("no hizo nada") cuando es una ausencia de datos.
  - un fichero que no parsea como JSONL no es un error: se enseña su cola en
    crudo, que es justo lo que se quería mirar.
  - nunca sale con código != 0 (los comandos encadenan intérpretes con `||`).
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


def rec(*parts):
    return {"type": "assistant", "message": {"role": "assistant",
                                             "content": list(parts)}}


TEXT = {"type": "text", "text": "he mirado el binder y el bug está en el cast"}
TOOL = {"type": "tool_use", "name": "Bash",
        "input": {"description": "Run the unit suite"}}
RESULT = {"type": "user",
          "message": {"role": "user",
                      "content": [{"type": "tool_result",
                                   "content": [{"type": "text",
                                                "text": "538 tests OK"}]}]}}


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def write(self, name, text):
        p = os.path.join(self.dir, name)
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(text)
        return p


class TestRender(Base):
    def test_the_three_kinds_in_order(self):
        p = self.write("agent-a.jsonl", fixtures.jl(rec(TEXT, TOOL), RESULT))
        r = ws.render_transcript_file(p)
        self.assertEqual([e["kind"] for e in r["exchanges"]],
                         ["text", "tool", "result"])
        self.assertIn("binder", r["exchanges"][0]["text"])
        self.assertEqual(r["exchanges"][1]["tool"], "Bash")
        self.assertIn("Run the unit suite", r["exchanges"][1]["text"])
        self.assertIn("538 tests OK", r["exchanges"][2]["text"])

    def test_tail_keeps_the_last_ones(self):
        p = self.write("agent-a.jsonl", fixtures.jl(
            *[rec({"type": "text", "text": f"paso {i}"}) for i in range(10)]))
        r = ws.render_transcript_file(p, tail=3)
        self.assertEqual(len(r["exchanges"]), 3)
        self.assertIn("paso 9", r["exchanges"][-1]["text"])
        self.assertEqual(r["total"], 10)   # cuántos había de verdad

    def test_content_as_a_plain_string(self):
        """Un registro puede traer `content` como string en vez de lista."""
        p = self.write("agent-a.jsonl", fixtures.jl(
            {"type": "assistant", "message": {"role": "assistant",
                                              "content": "texto suelto"}}))
        r = ws.render_transcript_file(p)
        self.assertEqual(r["exchanges"][0]["text"], "texto suelto")

    def test_odd_records_cost_one_record(self):
        p = self.write("agent-a.jsonl",
                       "no es json\n" + json.dumps(rec(TEXT)) + "\n[]\n")
        r = ws.render_transcript_file(p)
        self.assertEqual(len(r["exchanges"]), 1)

    def test_empty_file_says_why(self):
        p = self.write("task.output", "")
        r = ws.render_transcript_file(p)
        self.assertEqual(r["bytes"], 0)
        self.assertEqual(r["exchanges"], [])
        self.assertTrue(r["note"])
        self.assertIn("trunca", r["note"])

    def test_non_jsonl_falls_back_to_the_raw_tail(self):
        p = self.write("task.output", "npm ERR! algo se rompió\nlínea dos\n")
        r = ws.render_transcript_file(p)
        self.assertEqual(r["exchanges"], [])
        self.assertIn("npm ERR!", r["rawTail"])

    def test_missing_file_is_an_error_field(self):
        r = ws.render_transcript_file(os.path.join(self.dir, "no-existe"))
        self.assertTrue(r["error"])
        self.assertEqual(r["exchanges"], [])


class TestFileCli(Base):
    def setUp(self):
        super().setUp()
        self.p = self.write("agent-a.jsonl", fixtures.jl(rec(TEXT, TOOL),
                                                         RESULT))

    def test_markdown_is_dispatched(self):
        out, code = run_cli("--markdown", "--file", self.p)
        self.assertEqual(code, 0)
        self.assertIn("binder", out)
        self.assertNotIn("Workflow activo", out)

    def test_text_mode(self):
        out, code = run_cli("--file", self.p)
        self.assertEqual(code, 0)
        self.assertIn("Bash", out)

    def test_json_parity(self):
        out, code = run_cli("--json", "--file", self.p)
        self.assertEqual(code, 0)
        d = json.loads(out)
        self.assertEqual(d["kind"], "transcript-file")
        self.assertEqual([e["kind"] for e in d["exchanges"]],
                         ["text", "tool", "result"])

    def test_tail_flag(self):
        out, code = run_cli("--json", "--file", self.p, "--tail", "1")
        self.assertEqual(len(json.loads(out)["exchanges"]), 1)

    def test_missing_file_never_exits_nonzero(self):
        out, code = run_cli("--markdown", "--file",
                            os.path.join(self.dir, "no-existe"))
        self.assertEqual(code, 0)
        self.assertIn("no-existe", out)


if __name__ == "__main__":
    unittest.main()
