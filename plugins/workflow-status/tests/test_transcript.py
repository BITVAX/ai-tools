"""Tests de parse_transcript_full y TranscriptCache."""
import os
import tempfile
import unittest

import fixtures


class TestParseTranscript(unittest.TestCase):
    def setUp(self):
        self.web = fixtures.load_web()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = fixtures.build_tree(self.tmp.name)
        self.live = os.path.join(self.root, "-home-user-proj", "sess-bbb",
                                 "subagents", "workflows", "wf_live01")

    def tearDown(self):
        self.tmp.cleanup()

    def test_event_order_and_kinds(self):
        t = self.web.parse_transcript_full(
            os.path.join(self.live, "agent-alive1.jsonl"))
        self.assertIsNone(t["error"])
        kinds = [e["kind"] for e in t["events"]]
        self.assertEqual(kinds, ["prompt", "tool_use", "tool_result",
                                 "tool_use", "tool_result",
                                 "assistant_text"])
        self.assertEqual(t["agentType"], "Explore")
        self.assertEqual(t["outTokens"], 250)          # 100+100+50
        self.assertTrue(t["prompt"].startswith("ROLE:"))
        self.assertEqual(t["events"][1]["tool"], "Grep")
        self.assertEqual(t["events"][2]["tool"], "Grep")   # via tool_use_id
        self.assertEqual(t["events"][-1]["text"], "Conclusión final.")
        self.assertTrue(all(e["ts"] for e in t["events"]))

    def test_truncation_and_full(self):
        p = os.path.join(self.live, "agent-alive2.jsonl")
        t = self.web.parse_transcript_full(p)
        big = [e for e in t["events"] if e["kind"] == "tool_result"][0]
        self.assertTrue(big["truncated"])
        self.assertEqual(len(big["output"]), self.web.MAX_BLOB)
        t2 = self.web.parse_transcript_full(p, full=True)
        big2 = [e for e in t2["events"] if e["kind"] == "tool_result"][0]
        self.assertFalse(big2["truncated"])
        self.assertEqual(len(big2["output"]), 20000)

    def test_missing_and_corrupt(self):
        t = self.web.parse_transcript_full(
            os.path.join(self.live, "agent-nope.jsonl"))
        self.assertIn("sin transcript", t["error"])
        t = self.web.parse_transcript_full(
            os.path.join(self.live, "agent-abroken.jsonl"))
        self.assertIn("ilegible", t["error"])
        self.assertEqual(t["events"], [])

    def test_cache_by_mtime(self):
        cache = self.web.TranscriptCache()
        p = os.path.join(self.live, "agent-alive1.jsonl")
        a = cache.get(p)
        self.assertIs(a, cache.get(p))                 # hit: mismo objeto
        st = os.stat(p)
        os.utime(p, (st.st_atime, st.st_mtime + 5))    # tocar mtime
        self.assertIsNot(a, cache.get(p))              # miss: re-parsea

    def test_malformed_shapes_never_raise(self):
        import json as _json
        p = os.path.join(self.live, "agent-aweird.jsonl")
        lines = [
            {"type": "user", "message": "just a string",
             "timestamp": "2026-07-23T10:00:00.000Z"},
            {"type": "assistant",
             "message": {"usage": {"output_tokens": 7}, "content": 5},
             "timestamp": "2026-07-23T10:00:01.000Z"},
            {"type": "assistant",
             "message": {"usage": {"output_tokens": 3},
                         "content": [{"type": "text", "text": "ok"}]},
             "timestamp": "2026-07-23T10:00:02.000Z"},
        ]
        with open(p, "w", encoding="utf-8") as fh:
            for rec in lines:
                fh.write(_json.dumps(rec) + "\n")
        t = self.web.parse_transcript_full(p)   # no debe lanzar
        self.assertIsNone(t["error"])
        self.assertEqual([e["kind"] for e in t["events"]],
                         ["assistant_text"])
        self.assertEqual(t["events"][0]["text"], "ok")

    def test_truncated_multibyte_never_raises(self):
        import json as _json
        p = os.path.join(self.live, "agent-amultibyte.jsonl")
        rec = {"type": "assistant",
               "message": {"usage": {"output_tokens": 3},
                           "content": [{"type": "text", "text": "hola"}]},
               "timestamp": "2026-07-23T10:00:00.000Z"}
        with open(p, "wb") as fh:
            fh.write(_json.dumps(rec).encode("utf-8") + b"\n")
            fh.write(b'{"type": "user", "message": "corte a mitad: \xc3')
        t = self.web.parse_transcript_full(p)   # no debe lanzar
        self.assertIsNone(t["error"])
        self.assertEqual([e["kind"] for e in t["events"]],
                         ["assistant_text"])
