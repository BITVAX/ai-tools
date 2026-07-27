"""Done-detection de subagentes PUROS (Agent/Task tool, sin Workflow tool).

Un subagente puro no tiene journal ni 'result' propio: lo único que dice si
ya terminó es que su toolUseId aparezca como tool_result dentro del jsonl de
la SESIÓN PADRE que lo lanzó. session_tool_results() indexa ese jsonl una vez
(cacheado por (mtime, size) via FileCache, igual que read_json_retry) y
devuelve el set de toolUseIds ya resueltos.
"""
import os
import tempfile
import unittest

import fixtures

ws = fixtures.load_web().ws


class SubagentTreeCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = fixtures.build_tree(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def parent_path(self):
        return ws.parent_session_path(self.root, fixtures.CWD_ENC,
                                       fixtures.SUB_SESSION)


class TestParentSessionPath(SubagentTreeCase):
    def test_shape_matches_the_real_layout(self):
        p = ws.parent_session_path(self.root, fixtures.CWD_ENC,
                                    fixtures.SUB_SESSION)
        self.assertEqual(
            p, os.path.join(self.root, fixtures.CWD_ENC,
                             fixtures.SUB_SESSION + ".jsonl"))

    def test_the_fixture_actually_wrote_it(self):
        self.assertTrue(os.path.isfile(self.parent_path()))


class TestToolResults(SubagentTreeCase):
    def test_finished_tooluseid_is_in_the_set(self):
        got = ws.session_tool_results(self.parent_path())
        self.assertIn(fixtures.SUB_DONE_TOOLUSEID, got)

    def test_unfinished_tooluseid_is_absent(self):
        got = ws.session_tool_results(self.parent_path())
        self.assertNotIn(fixtures.SUB_RUNNING_TOOLUSEID, got)

    def test_silent_tooluseid_is_also_absent(self):
        # sin tool_result: "silencioso" y "en marcha" se distinguen sólo por
        # el reloj de su transcript, nunca por este índice
        got = ws.session_tool_results(self.parent_path())
        self.assertNotIn(fixtures.SUB_SILENT_TOOLUSEID, got)

    def test_unreadable_parent_is_empty_set_not_crash(self):
        self.assertEqual(ws.session_tool_results("/no/such/parent.jsonl"),
                         set())

    def test_missing_parent_under_a_real_root_is_empty_set(self):
        p = ws.parent_session_path(self.root, fixtures.CWD_ENC,
                                    "no-such-session")
        self.assertEqual(ws.session_tool_results(p), set())


class TestRobustnessAgainstOddRecords(unittest.TestCase):
    """Guarda el TIPO, no sólo el valor: estos jsonl están escritos por otro
    proceso y cualquier campo puede llegar como null / string / lista."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def _write(self, *lines):
        path = os.path.join(self.tmp.name, "parent.jsonl")
        with open(path, "w", encoding="utf-8") as fh:
            for ln in lines:
                fh.write(ln + "\n")
        return path

    def test_a_corrupt_line_costs_only_that_line(self):
        import json
        good = json.dumps({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "tu-good"}]}})
        p = self._write("{esto no es json", good)
        self.assertEqual(ws.session_tool_results(p), {"tu-good"})

    def test_non_string_tool_use_id_is_ignored(self):
        import json
        bad = json.dumps({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": 12345}]}})
        p = self._write(bad)
        self.assertEqual(ws.session_tool_results(p), set())

    def test_message_as_non_dict_does_not_raise(self):
        import json
        p = self._write(json.dumps({"type": "user", "message": "raro"}))
        self.assertEqual(ws.session_tool_results(p), set())

    def test_content_as_non_list_does_not_raise(self):
        import json
        p = self._write(json.dumps(
            {"type": "user", "message": {"content": "raro"}}))
        self.assertEqual(ws.session_tool_results(p), set())

    def test_missing_file_is_empty_set(self):
        self.assertEqual(
            ws.session_tool_results(os.path.join(self.tmp.name, "no.jsonl")),
            set())


class TestSubagentFixtureShape(SubagentTreeCase):
    """La sesión con subagentes puros que Task 4 añade a build_tree()."""

    def sub_dir(self):
        return os.path.join(self.root, fixtures.CWD_ENC, fixtures.SUB_SESSION,
                             "subagents")

    def test_three_pure_subagent_transcripts_on_disk(self):
        d = self.sub_dir()
        for aid in (fixtures.SUB_DONE_AGENT, fixtures.SUB_RUNNING_AGENT,
                    fixtures.SUB_SILENT_AGENT):
            self.assertTrue(
                os.path.isfile(os.path.join(d, "agent-%s.jsonl" % aid)))
            self.assertTrue(
                os.path.isfile(os.path.join(d, "agent-%s.meta.json" % aid)))

    def test_meta_carries_the_tooluseid(self):
        meta_path = os.path.join(
            self.sub_dir(), "agent-%s.meta.json" % fixtures.SUB_DONE_AGENT)
        meta = ws.read_json_retry(meta_path)
        self.assertEqual(meta["toolUseId"], fixtures.SUB_DONE_TOOLUSEID)
        self.assertIn("agentType", meta)
        self.assertIn("description", meta)
        self.assertIn("spawnDepth", meta)

    def test_silent_agent_transcript_is_aged_past_the_silent_window(self):
        import time
        p = os.path.join(self.sub_dir(),
                         "agent-%s.jsonl" % fixtures.SUB_SILENT_AGENT)
        age = time.time() - os.path.getmtime(p)
        self.assertGreater(age, ws.AGENT_SILENT_SEC)

    def test_running_agent_transcript_is_not_aged(self):
        import time
        p = os.path.join(self.sub_dir(),
                         "agent-%s.jsonl" % fixtures.SUB_RUNNING_AGENT)
        age = time.time() - os.path.getmtime(p)
        self.assertLess(age, ws.AGENT_SILENT_SEC)

    def test_workflow_subtree_exists_alongside_for_the_exclusion_test(self):
        # subagents/workflows/<runId>/ pertenece a un run del Workflow tool,
        # NO a un subagente puro: la tarea 5 debe excluirlo del censo.
        p = os.path.join(self.sub_dir(), "workflows", fixtures.SUB_WF_RUN_ID,
                         "agent-%s.jsonl" % fixtures.SUB_WF_AGENT_ID)
        self.assertTrue(os.path.isfile(p))


if __name__ == "__main__":
    unittest.main()
