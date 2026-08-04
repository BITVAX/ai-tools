"""`--recover <journal.jsonl>`: rescatar lo que un workflow YA produjo.

Un run que muere a medias (límite de sesión, kill, la sesión cambia de cwd)
pierde sólo las fases que no llegaron a ejecutarse: cada agente que terminó ya
escribió su valor de retorno en el journal. Esto lo lee y lo devuelve, para
que la investigación cara no haya que repetirla.

Contrato:
  - se rescatan los eventos `result`; el journal REAL no lleva label ni fase
    (sólo `type`/`key`/`agentId`/`result`), así que el nombre sale del
    transcript hermano — que es donde de verdad está — y es None cuando no
    hay transcript. Inventarse una etiqueta sería peor que no darla.
  - `--schema` enseña las formas de los eventos: cuando el journal cambie de
    formato, esa vista es la que lo dice sin tener que leerlo a mano.
  - una última línea partida (el fichero se estaba escribiendo) cuesta esa
    línea, nunca el rescate entero.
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


STARTED = {"type": "started", "key": "v2:aaa", "agentId": "a111"}
RESULT = {"type": "result", "key": "v2:aaa", "agentId": "a111",
          "result": {"conclusion": "el coste de medir es despreciable"}}
RESULT2 = {"type": "result", "key": "v2:bbb", "agentId": "a222",
           "result": "un string también vale"}


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def journal(self, *objs, torn=""):
        p = os.path.join(self.dir, "journal.jsonl")
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(fixtures.jl(*objs) + torn)
        return p

    def transcript(self, agent_id, prompt):
        p = os.path.join(self.dir, f"agent-{agent_id}.jsonl")
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(fixtures.jl({"type": "user", "message": {
                "role": "user", "content": [{"type": "text",
                                             "text": prompt}]}}))
        return p


class TestRecover(Base):
    def test_results_are_recovered_with_their_agent(self):
        r = ws.recover_journal(self.journal(STARTED, RESULT, RESULT2))
        self.assertEqual(r["events"], 3)
        self.assertEqual([x["agentId"] for x in r["results"]],
                         ["a111", "a222"])
        self.assertEqual(r["results"][0]["value"]["conclusion"],
                         "el coste de medir es despreciable")
        self.assertEqual(r["results"][1]["value"], "un string también vale")

    def test_label_comes_from_the_sibling_transcript(self):
        """El journal no lleva label: el nombre honesto es lo que se le pidió
        al agente, y eso está en su transcript, al lado."""
        self.transcript("a111", "Mide el coste de statear los transcripts")
        r = ws.recover_journal(self.journal(RESULT))
        self.assertIn("Mide el coste", r["results"][0]["label"])

    def test_no_transcript_means_no_label_not_a_made_up_one(self):
        r = ws.recover_journal(self.journal(RESULT))
        self.assertIsNone(r["results"][0]["label"])

    def test_torn_last_line_costs_one_line(self):
        p = self.journal(RESULT, torn='{"type":"result","agen')
        r = ws.recover_journal(p)
        self.assertEqual(len(r["results"]), 1)

    def test_started_only_journal_recovers_nothing_and_says_so(self):
        r = ws.recover_journal(self.journal(STARTED))
        self.assertEqual(r["results"], [])
        self.assertEqual(r["events"], 1)

    def test_missing_file_is_an_error_field(self):
        r = ws.recover_journal(os.path.join(self.dir, "no-existe"))
        self.assertTrue(r["error"])
        self.assertEqual(r["results"], [])


class TestSchema(Base):
    def test_types_counts_and_keys(self):
        s = ws.journal_schema(self.journal(STARTED, RESULT, RESULT2))
        by = {t["type"]: t for t in s["types"]}
        self.assertEqual(by["started"]["count"], 1)
        self.assertEqual(by["result"]["count"], 2)
        self.assertIn("agentId", by["result"]["keys"])
        self.assertTrue(by["result"]["sample"])

    def test_untyped_events_are_grouped_not_dropped(self):
        s = ws.journal_schema(self.journal({"foo": 1}))
        self.assertEqual(s["types"][0]["count"], 1)


class TestRecoverCli(Base):
    def setUp(self):
        super().setUp()
        self.p = self.journal(STARTED, RESULT)

    def test_markdown_is_dispatched(self):
        out, code = run_cli("--markdown", "--recover", self.p)
        self.assertEqual(code, 0)
        self.assertIn("a111", out)
        self.assertIn("despreciable", out)
        self.assertNotIn("Workflow activo", out)

    def test_schema_flag_switches_the_view(self):
        out, code = run_cli("--markdown", "--recover", self.p, "--schema")
        self.assertEqual(code, 0)
        self.assertIn("started", out)
        self.assertIn("agentId", out)

    def test_json_parity(self):
        out, code = run_cli("--json", "--recover", self.p)
        d = json.loads(out)
        self.assertEqual(d["kind"], "journal-recovery")
        self.assertEqual(d["results"][0]["agentId"], "a111")

    def test_out_writes_the_digest_where_it_is_told(self):
        dest = os.path.join(self.dir, "rescate.md")
        out, code = run_cli("--markdown", "--recover", self.p, "--out", dest)
        self.assertEqual(code, 0)
        self.assertTrue(os.path.exists(dest))
        with open(dest, "r", encoding="utf-8") as fh:
            body = fh.read()
        self.assertIn("despreciable", body)
        self.assertIn(dest, out)          # dice dónde lo dejó

    def test_unwritable_out_is_reported_not_raised(self):
        dest = os.path.join(self.dir, "no", "existe", "dir", "x.md")
        out, code = run_cli("--markdown", "--recover", self.p, "--out", dest)
        self.assertEqual(code, 0)
        self.assertIn("no se pudo escribir", out)

    def test_missing_file_never_exits_nonzero(self):
        out, code = run_cli("--markdown", "--recover",
                            os.path.join(self.dir, "no-existe"))
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
