"""Tests del inspector (workflow-status.py): resumen de args de tool,
detalle de agente vivo (rol/prompt) y localización del script persistido."""
import os
import tempfile
import unittest

import fixtures

# El inspector ya está cargado dentro de workflow-web (que lo importa por
# importlib porque su nombre lleva guion): reutilizamos ese módulo.
ws = fixtures.load_web().ws


class TestToolArgSummary(unittest.TestCase):
    """La descripción manda: es prosa para humanos, no un argumento."""

    def test_description_wins_over_command_and_has_no_prefix(self):
        s = ws._tool_arg_summary({
            "command": 'cd "C:/Users/nacho/git/ai-tools" && git status',
            "description": "Confirm worktree and git state"})
        self.assertEqual(s, "Confirm worktree and git state")

    def test_description_wins_over_prompt(self):
        s = ws._tool_arg_summary({"prompt": "haz X", "description": "Lanza revisor"})
        self.assertEqual(s, "Lanza revisor")

    def test_description_is_truncated_without_prefix(self):
        s = ws._tool_arg_summary({"description": "d" * 200})
        self.assertLessEqual(len(s), 90)
        self.assertTrue(s.endswith("…"))
        self.assertFalse(s.startswith("description="))

    def test_falls_back_to_command_when_no_description(self):
        s = ws._tool_arg_summary({"command": "git status"})
        self.assertEqual(s, "command=git status")

    def test_blank_or_non_string_description_falls_back(self):
        self.assertEqual(ws._tool_arg_summary({"description": "   ",
                                               "command": "ls"}),
                         "command=ls")
        self.assertEqual(ws._tool_arg_summary({"description": 7,
                                               "command": "ls"}),
                         "command=ls")

    def test_other_keys_keep_their_prefix(self):
        self.assertEqual(ws._tool_arg_summary({"query": "foo"}), "query=foo")
        self.assertEqual(ws._tool_arg_summary({"pattern": "def x"}),
                         "pattern=def x")

    def test_path_fallback_and_non_dict_never_raise(self):
        self.assertEqual(ws._tool_arg_summary({"file_path": "/tmp/f.py"}),
                         "/tmp/f.py")
        self.assertEqual(ws._tool_arg_summary(["raro"]), '["raro"]')
        self.assertEqual(ws._tool_arg_summary({}), "{}")


class TestRoleAndPrompt(unittest.TestCase):
    def test_role_none_when_prompt_declares_no_role(self):
        # Los workflows reales empiezan por 'PROJECT: …' y no traen ROLE:
        self.assertIsNone(ws._role_from_text("PROJECT: ai-tools\nHaz esto"))
        self.assertIsNone(ws._role_from_text(""))
        self.assertIsNone(ws._role_from_text(None))

    def test_role_extracted_when_present(self):
        self.assertEqual(ws._role_from_text("ROLE: buscador de campos\nx"),
                         "buscador de campos")

    def test_prompt_preview_collapses_and_truncates(self):
        self.assertIsNone(ws._prompt_preview(None))
        self.assertIsNone(ws._prompt_preview("   "))
        self.assertEqual(ws._prompt_preview("  hola\n  mundo  "), "hola mundo")
        long = ws._prompt_preview("p" * 500)
        self.assertEqual(len(long), ws.PROMPT_PREVIEW_CHARS)
        self.assertTrue(long.endswith("…"))


class TestLiveDetail(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = fixtures.build_tree(self.tmp.name)
        self.proj = os.path.join(self.root, "-home-user-proj")
        self.live_dir = os.path.join(self.proj, "sess-bbb", "subagents",
                                     "workflows", "wf_live01")

    def tearDown(self):
        self.tmp.cleanup()

    def test_detail_carries_prompt_preview(self):
        det = ws._live_agent_detail(self.live_dir, "alive1", None)
        self.assertEqual(det["role"], "buscador de campos")
        self.assertEqual(det["prompt"], "ROLE: buscador de campos Busca X")
        self.assertEqual(det["type"], "Explore")

    def test_prompt_none_on_broken_or_missing_transcript(self):
        for aid in ("abroken", "nope"):
            det = ws._live_agent_detail(self.live_dir, aid, None)
            self.assertIsNone(det["prompt"], aid)
            self.assertIsNone(det["role"], aid)

    def test_live_model_exposes_prompt_for_every_agent(self):
        models = ws.discover_active(self.root)
        m = next(x for x in models if x["runId"] == "wf_live01")
        for aid in m["order"]:
            self.assertIn("prompt", m["details"][aid])
        self.assertTrue(m["details"]["alive1"]["prompt"].startswith("ROLE:"))


class TestScriptPathOf(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = fixtures.build_tree(self.tmp.name)
        self.proj = os.path.join(self.root, "-home-user-proj")

    def tearDown(self):
        self.tmp.cleanup()

    def test_finds_persisted_script(self):
        p = ws.script_path_of(os.path.join(self.proj, "sess-bbb"), "wf_live01")
        self.assertIsNotNone(p)
        self.assertTrue(p.endswith("wf-x-wf_live01.js"))
        self.assertTrue(os.path.isfile(p))

    def test_missing_script_is_none_not_error(self):
        # caso NORMAL: la mayoría de runs no conservan su .js
        self.assertIsNone(ws.script_path_of(os.path.join(self.proj, "sess-aaa"),
                                            "wf_final01"))
        self.assertIsNone(ws.script_path_of(os.path.join(self.proj, "no-existe"),
                                            "wf_live01"))
        self.assertIsNone(ws.script_path_of(None, "wf_live01"))
        self.assertIsNone(ws.script_path_of(os.path.join(self.proj, "sess-bbb"),
                                            None))

    def test_script_meta_still_reads_name_and_phases(self):
        name, phases = ws._script_meta(os.path.join(self.proj, "sess-bbb"),
                                       "wf_live01")
        self.assertEqual(name, "live-audit")
        self.assertEqual(phases, ["Scan", "Fix"])

    def test_script_meta_falls_back_to_run_id_without_script(self):
        name, phases = ws._script_meta(os.path.join(self.proj, "sess-aaa"),
                                       "wf_final01")
        self.assertEqual(name, "wf_final01")
        self.assertEqual(phases, [])
