"""CLI surface para subagentes PUROS: --subagents / --session / --agents, y
--agent extendido para encontrarlos.

Igual que test_agent.py, casi todo aquí ejecuta main() en proceso (run_cli),
no las funciones de más abajo: el bug de referencia (--agent que se caía a la
vista viva por un `if` que no lo nombraba) vivía en el despachador, así que un
test que llamara directamente a discover_subagent_sessions()/flat_agents()
pasaría en verde con un despachador roto delante.
"""
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

import fixtures

web = fixtures.load_web()
ws = web.ws

LIVE_HEADER = "Workflow activo"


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


class CliBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = fixtures.build_tree(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def cli(self, *argv):
        return run_cli("--root", self.root, *argv)


class TestSubagentsFlag(CliBase):
    def test_json_subagents_returns_the_session_with_agent_states(self):
        out, code = self.cli("--json", "--subagents")
        self.assertEqual(code, 0)
        data = json.loads(out)
        hits = [s for s in data if s["session"] == fixtures.SUB_SESSION]
        self.assertEqual(len(hits), 1)
        s = hits[0]
        self.assertEqual(s["kind"], "subagent-session")
        self.assertEqual(s["cwd"], fixtures.CWD_ENC)
        self.assertEqual(s["counts"],
                         {"running": 1, "silent": 1, "done": 1})
        ids = {a["agentId"] for a in s["agents"]}
        self.assertEqual(ids, {fixtures.SUB_DONE_AGENT,
                               fixtures.SUB_RUNNING_AGENT,
                               fixtures.SUB_SILENT_AGENT})
        states = {a["agentId"]: a["state"] for a in s["agents"]}
        self.assertEqual(states[fixtures.SUB_DONE_AGENT], "done")
        self.assertEqual(states[fixtures.SUB_RUNNING_AGENT], "running")
        self.assertEqual(states[fixtures.SUB_SILENT_AGENT], "silent")

    def test_markdown_subagents_prints_a_session_block(self):
        out, code = self.cli("--markdown", "--subagents")
        self.assertEqual(code, 0)
        self.assertIn(fixtures.SUB_SESSION, out)
        self.assertIn(fixtures.SUB_DONE_AGENT[:15], out)
        self.assertIn(fixtures.SUB_RUNNING_AGENT[:15], out)
        self.assertIn(fixtures.SUB_SILENT_AGENT[:15], out)
        self.assertIn("En curso ahora", out)
        self.assertIn("Sin noticias", out)
        self.assertIn("Ya terminados", out)

    def test_text_subagents_prints_a_session_block(self):
        out, code = self.cli("--subagents")
        self.assertEqual(code, 0)
        self.assertIn(fixtures.SUB_SESSION, out)
        self.assertIn("SESIÓN", out)

    def test_subagents_alone_does_not_fall_through_to_the_live_view(self):
        """El bug de referencia: un flag nuevo AUSENTE del guard de la vista
        viva se cae en silencio a 'Workflow activo'. --subagents a solas
        (sin --json, sin --markdown) tiene que dar la vista de sesiones, no
        la vista viva de workflows."""
        out, code = self.cli("--subagents")
        self.assertEqual(code, 0)
        self.assertNotIn(LIVE_HEADER, out)
        self.assertNotIn("ACTIVO", out)  # cabecera de print_active_text
        self.assertIn(fixtures.SUB_SESSION, out)

    def test_dispatcher_guard_names_the_three_new_flags(self):
        """Ancla textual: el guard de la vista viva tiene que nombrar
        explícitamente subagents/session/agents, no sólo confiar en que sus
        ramas hagan return antes de llegar ahí (eso fue exactamente el bug de
        --agent en workflow-status: la rama existía, pero el guard de más
        abajo no la nombraba)."""
        src_path = os.path.join(os.path.dirname(ws.__file__)
                                 if hasattr(ws, "__file__") else "", "")
        import inspect
        src = inspect.getsource(ws.main)
        guard = [ln for ln in src.splitlines() if "not (args.all" in ln]
        self.assertTrue(guard, "no se encontró la línea del guard en main()")
        guard_block = "\n".join(src.splitlines()[
            src.splitlines().index(guard[0]):
            src.splitlines().index(guard[0]) + 3])
        self.assertIn("args.subagents", guard_block)
        self.assertIn("args.session", guard_block)
        self.assertIn("args.agents", guard_block)


class TestAgentsFlag(CliBase):
    def test_json_agents_returns_the_flat_list(self):
        out, code = self.cli("--json", "--agents")
        self.assertEqual(code, 0)
        data = json.loads(out)
        kinds = {e["kind"] for e in data}
        self.assertEqual(kinds, {"workflow", "subagent"})
        sub_ids = {e["agentId"] for e in data if e["kind"] == "subagent"}
        self.assertEqual(sub_ids, {fixtures.SUB_DONE_AGENT,
                                   fixtures.SUB_RUNNING_AGENT,
                                   fixtures.SUB_SILENT_AGENT})
        wf_ids = {e["agentId"] for e in data if e["kind"] == "workflow"}
        self.assertEqual(wf_ids, {"alive1", "alive2", "abroken"})
        for e in data:
            self.assertIn("unit", e)
            self.assertIn("state", e)
            self.assertNotIn("last_tool", e)  # tupla interna, nunca en JSON

    def test_markdown_agents_prints_every_source(self):
        out, code = self.cli("--markdown", "--agents")
        self.assertEqual(code, 0)
        self.assertIn(fixtures.SUB_DONE_AGENT[:15], out)
        self.assertIn("alive1"[:15], out)
        self.assertIn("workflow", out)
        self.assertIn("subagent", out)

    def test_agents_alone_does_not_fall_through_to_the_live_view(self):
        out, code = self.cli("--agents")
        self.assertEqual(code, 0)
        self.assertNotIn(LIVE_HEADER, out)


class TestSessionFlag(CliBase):
    def test_session_by_id_prefix_shows_one_session(self):
        out, code = self.cli("--markdown", "--session",
                             fixtures.SUB_SESSION[:6])
        self.assertEqual(code, 0)
        self.assertIn(fixtures.SUB_SESSION, out)
        self.assertIn(fixtures.SUB_DONE_AGENT[:15], out)

    def test_session_by_cwd_substring_shows_the_session(self):
        out, code = self.cli("--markdown", "--session", "user-proj")
        self.assertIn(fixtures.SUB_SESSION, out)

    def test_json_session_returns_that_session(self):
        out, code = self.cli("--json", "--session", fixtures.SUB_SESSION)
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(len(data), 1)
        self.assertEqual(data[0]["session"], fixtures.SUB_SESSION)

    def test_session_no_match_is_a_message_not_a_crash(self):
        out, code = self.cli("--markdown", "--session", "no-existe-esta-sesion")
        self.assertEqual(code, 0)
        self.assertIn("Ninguna sesión", out)

    def test_json_session_no_match_is_an_empty_list(self):
        out, code = self.cli("--json", "--session", "no-existe-esta-sesion")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), [])

    def test_session_alone_does_not_fall_through_to_the_live_view(self):
        out, code = self.cli("--session", fixtures.SUB_SESSION)
        self.assertEqual(code, 0)
        self.assertNotIn(LIVE_HEADER, out)


class TestAgentFindsPureSubagents(CliBase):
    """El otro lado del arreglo: --agent, que hasta ahora sólo buscaba en
    runs de Workflow, tiene que encontrar también un subagente PURO."""

    def test_agent_by_id_prefix_finds_a_pure_subagent(self):
        out, code = self.cli("--markdown", "--agent",
                             fixtures.SUB_DONE_AGENT[:8])
        self.assertEqual(code, 0)
        self.assertIn(fixtures.SUB_DONE_AGENT, out)
        self.assertIn(fixtures.SUB_SESSION, out)

    def test_agent_by_label_substring_finds_a_pure_subagent(self):
        out, code = self.cli("--markdown", "--agent", "sin noticias")
        self.assertEqual(code, 0)
        self.assertIn(fixtures.SUB_SILENT_AGENT, out)

    def test_json_agent_finds_a_pure_subagent(self):
        out, code = self.cli("--json", "--agent", fixtures.SUB_RUNNING_AGENT)
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(len(data), 1)
        self.assertEqual(data[0]["agentId"], fixtures.SUB_RUNNING_AGENT)
        self.assertTrue(data[0]["live"])
        self.assertEqual(data[0]["runId"], fixtures.SUB_SESSION)

    def test_existing_workflow_agent_lookup_still_works(self):
        """No-regresión: --agent sobre un agente de Workflow (el caso que ya
        cubría test_agent.py) sigue funcionando tras añadir el censo de
        subagentes a find_agent_hits."""
        out, code = self.cli("--markdown", "--agent", "alive1")
        self.assertEqual(code, 0)
        self.assertIn("alive1", out)
        self.assertNotIn(LIVE_HEADER, out)


class TestFinderIncludesSubagents(unittest.TestCase):
    """El buscador por debajo, sin pasar por main()."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = fixtures.build_tree(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_find_agent_hits_includes_pure_subagents(self):
        hits = ws.find_agent_hits(self.root, fixtures.SUB_DONE_AGENT)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["agentId"], fixtures.SUB_DONE_AGENT)
        self.assertTrue(hits[0]["live"])

    def test_run_filter_narrows_to_the_matching_session(self):
        hits = ws.find_agent_hits(self.root, fixtures.SUB_DONE_AGENT,
                                  run_filter=fixtures.SUB_SESSION)
        self.assertEqual(len(hits), 1)
        hits_none = ws.find_agent_hits(self.root, fixtures.SUB_DONE_AGENT,
                                       run_filter="wf_final01")
        self.assertEqual(hits_none, [])


if __name__ == "__main__":
    unittest.main()
