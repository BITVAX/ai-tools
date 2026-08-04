"""`--exchanges <run>`: lo que se están diciendo TODOS los agentes de un run.

`--agent` enseña un agente entero; `--active` enseña la última acción de cada
uno. Falta la vista de en medio: la conversación del run completo, entrelazada
por tiempo, que es como se sigue un fan-out mientras trabaja — quién hizo qué
y en qué orden, sin abrir cinco transcripts a mano.

Contrato:
  - el orden es el RELOJ de los registros, no el del directorio: los ficheros
    se listan en orden arbitrario y leerlos seguidos contaría la historia de
    cada agente por separado, que es justo lo que ya hace --agent.
  - un registro sin timestamp hereda el último de SU fichero (se escriben en
    orden), en vez de irse todos juntos al principio o al final.
  - sin run que case, se dice y se listan los que hay: nunca se elige uno.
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


def msg(text, ts):
    return {"type": "assistant", "timestamp": ts,
            "message": {"role": "assistant",
                        "content": [{"type": "text", "text": text}]}}


class Base(unittest.TestCase):
    """Un árbol mínimo: <root>/<cwd>/<sesión>/subagents/workflows/<run>/."""

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.run_id = "wf_abc123def45"
        self.dir = os.path.join(self.root, "-home-user-proj", "sess-1",
                                "subagents", "workflows", self.run_id)
        os.makedirs(self.dir)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def agent(self, agent_id, *objs):
        p = os.path.join(self.dir, f"agent-{agent_id}.jsonl")
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(fixtures.jl(*objs))
        return p


class TestInterleaving(Base):
    def test_ordered_by_the_clock_across_agents(self):
        self.agent("a111", msg("primero", "2026-08-01T10:00:00.000Z"),
                   msg("tercero", "2026-08-01T10:00:20.000Z"))
        self.agent("a222", msg("segundo", "2026-08-01T10:00:10.000Z"),
                   msg("cuarto", "2026-08-01T10:00:30.000Z"))
        r = ws.run_exchanges(self.root, self.run_id)
        self.assertEqual([e["text"] for e in r["exchanges"]],
                         ["primero", "segundo", "tercero", "cuarto"])
        self.assertEqual(r["agents"], 2)

    def test_each_line_says_whose_it_is(self):
        self.agent("a111", msg("mío", "2026-08-01T10:00:00.000Z"))
        r = ws.run_exchanges(self.root, self.run_id)
        self.assertEqual(r["exchanges"][0]["agentId"], "a111")

    def test_a_record_without_a_clock_keeps_its_place(self):
        """Sin timestamp hereda el último de SU fichero: se escriben en orden,
        así que su sitio real es justo detrás del anterior."""
        self.agent("a111", msg("con reloj", "2026-08-01T10:00:00.000Z"),
                   msg("sin reloj", None))
        self.agent("a222", msg("posterior", "2026-08-01T10:00:30.000Z"))
        r = ws.run_exchanges(self.root, self.run_id)
        self.assertEqual([e["text"] for e in r["exchanges"]],
                         ["con reloj", "sin reloj", "posterior"])

    def test_tail_keeps_the_last_ones(self):
        self.agent("a111", *[msg(f"paso {i}", f"2026-08-01T10:00:{i:02d}.000Z")
                             for i in range(10)])
        r = ws.run_exchanges(self.root, self.run_id, tail=2)
        self.assertEqual(len(r["exchanges"]), 2)
        self.assertEqual(r["total"], 10)
        self.assertEqual(r["exchanges"][-1]["text"], "paso 9")

    def test_no_query_takes_the_most_recent_run(self):
        self.agent("a111", msg("viejo", "2026-08-01T10:00:00.000Z"))
        other = os.path.join(self.root, "-home-user-proj", "sess-1",
                             "subagents", "workflows", "wf_zzz999")
        os.makedirs(other)
        with open(os.path.join(other, "agent-a999.jsonl"), "w",
                  encoding="utf-8") as fh:
            fh.write(fixtures.jl(msg("nuevo", "2026-08-01T12:00:00.000Z")))
        fixtures.age_files(-5, os.path.join(other, "agent-a999.jsonl"))
        r = ws.run_exchanges(self.root, None)
        self.assertEqual(r["runId"], "wf_zzz999")

    def test_unknown_run_lists_what_there_is(self):
        self.agent("a111", msg("hola", "2026-08-01T10:00:00.000Z"))
        r = ws.run_exchanges(self.root, "wf_no_existe")
        self.assertTrue(r["error"])
        self.assertIn(self.run_id, r["candidates"])

    def test_empty_run_dir_is_not_an_error(self):
        r = ws.run_exchanges(self.root, self.run_id)
        self.assertIsNone(r["error"])
        self.assertEqual(r["exchanges"], [])


class TestExchangesCli(Base):
    def setUp(self):
        super().setUp()
        self.agent("a111", msg("he mirado el binder", "2026-08-01T10:00:00Z"))

    def test_markdown_is_dispatched(self):
        out, code = run_cli("--root", self.root, "--markdown", "--exchanges",
                            self.run_id)
        self.assertEqual(code, 0)
        self.assertIn("binder", out)
        self.assertNotIn("Workflow activo", out)

    def test_text_mode(self):
        out, code = run_cli("--root", self.root, "--exchanges", self.run_id)
        self.assertEqual(code, 0)
        self.assertIn("binder", out)

    def test_json_parity(self):
        out, code = run_cli("--root", self.root, "--json", "--exchanges",
                            self.run_id)
        d = json.loads(out)
        self.assertEqual(d["kind"], "run-exchanges")
        self.assertEqual(d["exchanges"][0]["agentId"], "a111")

    def test_unknown_run_never_exits_nonzero(self):
        out, code = run_cli("--root", self.root, "--markdown", "--exchanges",
                            "wf_no_existe")
        self.assertEqual(code, 0)
        self.assertIn(self.run_id, out)


if __name__ == "__main__":
    unittest.main()
