"""`--agent <id>` A SOLAS devuelve la traza de ESE agente.

El fallo que esto fija estaba en el despachador de main(), no en el buscador:

    if not (args.all or args.list or args.run or args.json):
        ...vista viva...

no nombraba `args.agent`, así que `--agent <id>` sin `--run` —que es
EXACTAMENTE lo que lanza commands/agent.md, `--markdown --agent $ARGUMENTS`—
se caía por ahí, la petición se tiraba EN SILENCIO y salía el workflow activo:
otra vista, sin un aviso. Verificado en el árbol real antes de tocar nada:
`--markdown --agent accb63076aa836a48` imprimía «## ▶ Workflow activo — …».

Por eso casi todos los tests de aquí ejecutan **main()** con sus argumentos de
verdad: un test que llamara a find_agent_hits() pasaría en verde con el bug
intacto, porque el buscador nunca llegaba a ejecutarse.

Y dos cosas más que el comando prometía y no cumplía:
  - el agente de un run VIVO no aparecía jamás (se buscaba en journals
    FINALES, y un run vivo no tiene);
  - el id había que darlo ENTERO, cuando las dos vistas vivas lo imprimen
    cortado a 15 caracteres: el id que el usuario tiene delante para copiar no
    podía casar nunca.
"""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

import fixtures

web = fixtures.load_web()
ws = web.ws

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                      "..", "scripts", "workflow-status.py")

# Un agentId REAL mide 17 caracteres y las vistas lo cortan a 15 (aid[:15]).
LONG_ID = "accb63076aa836a48"
LIVE_HEADER = "Workflow activo"


def run_cli(*argv):
    """Ejecuta main() con estos argumentos: (stdout, exit_code).

    En proceso y no por subprocess para que la suite siga siendo rápida; hay
    UN test que sí lanza el intérprete de verdad con la línea exacta del
    comando, porque el exit code sólo importa ahí.
    """
    buf = io.StringIO()
    old, code = sys.argv, 0
    sys.argv = ["workflow-status.py"] + list(argv)
    try:
        with redirect_stdout(buf):
            ws.main()
    except SystemExit as exc:                     # argparse / sys.exit
        code = exc.code if isinstance(exc.code, int) else 1
    finally:
        sys.argv = old
    return buf.getvalue(), code


class AgentBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = fixtures.build_tree(self.tmp.name)
        self.live_dir = os.path.join(self.root, "-home-user-proj", "sess-bbb",
                                     "subagents", "workflows", "wf_live01")
        # un agente vivo con id LARGO: reproduce el caso real, donde lo que el
        # usuario copia de la vista es el prefijo de 15 chars
        fixtures._w(os.path.join(self.live_dir, "agent-%s.jsonl" % LONG_ID),
                    fixtures.transcript_lines(LONG_ID))
        fixtures._wj(os.path.join(self.live_dir,
                                  "agent-%s.meta.json" % LONG_ID),
                     {"agentType": "workflow-subagent"})

    def tearDown(self):
        self.tmp.cleanup()

    def cli(self, *argv):
        return run_cli("--root", self.root, *argv)


class TestAgentAloneIsTheAgent(AgentBase):
    """El bug, de frente: --agent sin --run tiene que dar ESE agente."""

    def test_markdown_agent_alone_renders_that_agent_not_the_live_view(self):
        out, code = self.cli("--markdown", "--agent", "alive1")
        self.assertEqual(code, 0)
        self.assertIn("alive1", out)
        self.assertNotIn(LIVE_HEADER, out)          # <- la vista equivocada
        self.assertIn("Traza de acciones", out)
        self.assertIn("Grep", out)                  # su traza, no la de otro
        self.assertIn("Conclusión final.", out)     # su último texto

    def test_text_agent_alone_renders_that_agent(self):
        out, code = self.cli("--agent", "alive1")
        self.assertEqual(code, 0)
        self.assertIn("AGENTE  alive1", out)
        self.assertNotIn("ACTIVO", out)
        self.assertIn("traza de acciones", out)

    def test_agent_beats_the_other_views(self):
        """Pedir un agente es más específico que pedir una vista: si llegan
        los dos, gana el agente. Da igual en qué orden se lea el despachador
        —lo que no puede volver a pasar es que un modo se pierda por el
        camino."""
        for extra in (["--active"], ["--all"], ["--list"]):
            out, _ = self.cli("--markdown", "--agent", "alive1", *extra)
            self.assertIn("Agente", out, extra)
            self.assertNotIn(LIVE_HEADER, out, extra)
            self.assertNotIn("Workflows encontrados", out, extra)

    def test_the_exact_command_line_of_the_slash_command(self):
        """`--markdown --agent <id>` por subprocess, tal cual lo lanza
        commands/agent.md. El exit code TIENE que ser 0 aunque no haya
        coincidencia: la línea del comando encadena los tres lanzadores de
        Python con `||`, así que un código != 0 re-ejecuta el script entero
        con el siguiente intérprete y el usuario vería el mensaje dos veces."""
        for query, needle in (("alive1", "Agente"), ("nadie", "No hay ningún")):
            p = subprocess.run(
                [sys.executable, "-X", "utf8", SCRIPT, "--root", self.root,
                 "--markdown", "--agent", query],
                capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn(needle, p.stdout)
            self.assertNotIn(LIVE_HEADER, p.stdout)


class TestWhereItLooks(AgentBase):
    def test_a_live_agent_is_found_without_any_final_journal(self):
        """wf_live01 no tiene journal final propio (el que hay en sess-ccc es
        el obsoleto de un resume, con workflowProgress VACÍO). Buscando sólo
        en journals finales, sus agentes no existen."""
        out, _ = self.cli("--markdown", "--agent", "alive2")
        self.assertIn("alive2", out)
        self.assertIn("▶ VIVO", out)
        self.assertIn("en curso", out)

    def test_a_finished_agent_is_found_too(self):
        out, _ = self.cli("--markdown", "--agent", "afinal1")
        self.assertIn("afinal1", out)
        self.assertIn("wf_final01", out)
        self.assertIn("review:bugs", out)           # su label

    def test_label_substring_matches(self):
        out, _ = self.cli("--markdown", "--agent", "review:bugs")
        self.assertIn("afinal1", out)

    def test_a_prefix_of_the_truncated_id_matches(self):
        """Las vistas imprimen aid[:15]: ese prefijo TIENE que valer."""
        out, _ = self.cli("--markdown", "--agent", LONG_ID[:15])
        self.assertIn(LONG_ID, out)                 # resuelto al id entero
        self.assertNotIn(LIVE_HEADER, out)

    def test_an_agent_with_no_transcript_still_exists(self):
        """afinal2 está en el journal y no tiene transcript en disco: es un
        agente REAL con un agujero, no un 'no encontrado'."""
        out, _ = self.cli("--markdown", "--agent", "afinal2")
        self.assertIn("afinal2", out)
        self.assertIn("sin transcript en disco", out)

    def test_run_only_narrows_the_search(self):
        ok, _ = self.cli("--markdown", "--agent", "afinal1",
                         "--run", "wf_final01")
        self.assertIn("Traza de acciones", ok)
        # el mismo agente, acotado al run que NO es: no está
        ko, _ = self.cli("--markdown", "--agent", "afinal1",
                         "--run", "wf_live01")
        self.assertIn("No hay ningún agente", ko)


class TestAmbiguityAndNoMatch(AgentBase):
    def test_several_matches_list_candidates_and_render_none(self):
        """'afinal' casa con afinal1 y afinal2. Elegir uno «el más reciente»
        sería repetir el pecado del bug: hacer algo distinto de lo pedido sin
        decirlo. Se listan y se explica cómo acotar."""
        out, code = self.cli("--markdown", "--agent", "afinal")
        self.assertEqual(code, 0)
        self.assertIn("2 agentes casan", out)
        self.assertIn("afinal1", out)
        self.assertIn("afinal2", out)
        self.assertIn("--run", out)
        self.assertNotIn("Traza de acciones", out)  # no se pinta ninguna
        self.assertNotIn(LIVE_HEADER, out)

    def test_candidates_carry_run_and_state(self):
        out, _ = self.cli("--markdown", "--agent", "a")   # casa con todos
        self.assertIn("wf_live01", out)
        self.assertIn("wf_final01", out)
        self.assertIn("en curso", out)
        self.assertIn("completed", out)

    def test_no_match_is_a_message_not_another_view(self):
        out, code = self.cli("--markdown", "--agent", "zzzz")
        self.assertEqual(code, 0)
        self.assertIn("No hay ningún agente", out)
        self.assertIn("zzzz", out)
        self.assertNotIn(LIVE_HEADER, out)
        self.assertNotIn("Workflows encontrados", out)   # ni el índice

    def test_no_match_inside_a_run_lists_that_runs_agents(self):
        out, _ = self.cli("--markdown", "--agent", "zzzz", "--run", "wf_live01")
        self.assertIn("alive1", out)
        self.assertIn("alive2", out)

    def test_a_run_filter_that_matches_nothing_says_so(self):
        out, _ = self.cli("--markdown", "--agent", "alive1",
                          "--run", "no-existe-este-run")
        self.assertIn("ningún run", out)


class TestJsonParity(AgentBase):
    def test_json_agent_returns_that_agent_not_the_run_index(self):
        """`--json --agent X` caía en «json sin selección -> índice completo»:
        el --agent se ignoraba igual que en texto."""
        out, code = self.cli("--json", "--agent", "alive1")
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(len(data), 1)
        d = data[0]
        self.assertEqual(d["agentId"], "alive1")
        self.assertEqual(d["runId"], "wf_live01")
        self.assertTrue(d["live"])
        self.assertIsNone(d["transcriptError"])
        self.assertEqual([t["name"] for t in d["tools"]], ["Grep", "Read"])
        self.assertIn("Conclusión", d["lastText"])
        self.assertNotIn("workflowProgress", d)      # no es un run

    def test_json_lists_every_candidate(self):
        data = json.loads(self.cli("--json", "--agent", "afinal")[0])
        self.assertEqual(sorted(d["agentId"] for d in data),
                         ["afinal1", "afinal2"])

    def test_json_agent_beats_json_active(self):
        """`--json --active` tiene su propia rama (la vista viva en json):
        con --agent delante, gana el agente."""
        data = json.loads(self.cli("--json", "--active", "--agent",
                                   "alive1")[0])
        self.assertEqual([d["agentId"] for d in data], ["alive1"])

    def test_json_no_match_is_an_empty_list(self):
        self.assertEqual(json.loads(self.cli("--json", "--agent", "zz")[0]), [])

    def test_json_reports_a_missing_transcript_as_a_field(self):
        d = json.loads(self.cli("--json", "--agent", "afinal2")[0])[0]
        self.assertIn("sin transcript", d["transcriptError"])
        self.assertEqual(d["tools"], [])


class TestFinder(unittest.TestCase):
    """El buscador por debajo, sin pasar por main()."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = fixtures.build_tree(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_live_hits_come_first(self):
        hits = ws.find_agent_hits(self.root, "a")
        live = [h["live"] for h in hits]
        self.assertTrue(live[0])
        self.assertEqual(live, sorted(live, reverse=True))

    def test_the_obsolete_final_journal_of_a_live_run_adds_nothing(self):
        """wf_live01 tiene un journal final obsoleto en sess-ccc. Igual que
        /api/index, si el runId está vivo el final no vuelve a aportar."""
        hits = ws.find_agent_hits(self.root, "alive")
        self.assertEqual({h["runId"] for h in hits}, {"wf_live01"})
        self.assertTrue(all(h["live"] for h in hits))

    def test_empty_query_matches_nothing(self):
        self.assertEqual(ws.find_agent_hits(self.root, "   "), [])

    def test_matching_is_case_insensitive(self):
        self.assertTrue(ws.find_agent_hits(self.root, "ALIVE1"))
        self.assertTrue(ws.find_agent_hits(self.root, "REVIEW:BUGS"))

    def test_a_longer_query_than_the_id_does_not_match(self):
        """El prefijo vale al revés: 'alive1x' NO es alive1."""
        self.assertEqual(ws.find_agent_hits(self.root, "alive1x"), [])

    def test_hits_have_one_shape_live_or_not(self):
        keys = {frozenset(h) for h in ws.find_agent_hits(self.root, "a")}
        self.assertEqual(len(keys), 1)


if __name__ == "__main__":
    unittest.main()
