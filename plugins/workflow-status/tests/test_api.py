"""Tests de los endpoints HTTP de workflow-web."""
import json
import os
import tempfile
import time
import unittest

import fixtures


class ApiTestCase(unittest.TestCase):
    """Base: árbol sintético + servidor efímero por test."""

    def setUp(self):
        self.web = fixtures.load_web()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = fixtures.build_tree(self.tmp.name)
        self.srv, self.base = fixtures.start_server(self.web, self.root)

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()

    def get(self, path):
        return fixtures.get_json(self.base, path)


class TestHealth(ApiTestCase):
    def test_health(self):
        h = self.get("/api/health")
        self.assertTrue(h["ok"])
        self.assertEqual(h["version"], "0.4.0")
        self.assertEqual(h["root"], self.root)


class TestIndex(ApiTestCase):
    def test_index_merge_and_dedup(self):
        d = self.get("/api/index")
        self.assertEqual([a["runId"] for a in d["active"]], ["wf_live01"])
        a = d["active"][0]
        self.assertEqual(a["name"], "live-audit")
        self.assertEqual(a["agents"], 2)
        self.assertEqual(a["done"], 1)
        self.assertEqual(a["running"], 1)
        self.assertEqual(a["phases"], ["Scan", "Fix"])
        self.assertLess(a["lastActivityS"], 60)
        self.assertEqual([h["runId"] for h in d["history"]], ["wf_final01"])
        # dedup: wf_live01 tiene un journal final obsoleto (sess-ccc) pero
        # está vivo → NO debe aparecer en history
        self.assertNotIn("wf_live01", [h["runId"] for h in d["history"]])
        h = d["history"][0]
        self.assertEqual(h["status"], "completed")
        self.assertEqual(h["name"], "review-changes")
        self.assertEqual(h["agentCount"], 2)


class TestRun(ApiTestCase):
    def test_run_final(self):
        d = self.get("/api/run/wf_final01")
        self.assertFalse(d["live"])
        self.assertEqual(d["status"], "completed")
        self.assertEqual(d["name"], "review-changes")
        self.assertEqual(len(d["phases"]), 2)
        self.assertEqual(d["phases"][0]["title"], "Review")
        self.assertEqual(d["phases"][0]["counts"]["done"], 1)
        self.assertEqual(len(d["agents"]), 2)
        a1 = d["agents"][0]
        self.assertEqual(a1["agentId"], "afinal1")
        self.assertEqual(a1["label"], "review:bugs")
        self.assertEqual(a1["bucket"], "done")
        self.assertEqual(a1["calls"], 8)
        self.assertEqual(a1["result"], "2 bugs")
        self.assertEqual(d["result"], {"confirmed": 1})

    def test_run_live(self):
        d = self.get("/api/run/wf_live01")
        self.assertTrue(d["live"])
        self.assertEqual(d["status"], "running")
        self.assertEqual(d["name"], "live-audit")
        self.assertEqual([p["title"] for p in d["phases"]], ["Scan", "Fix"])
        self.assertIsNone(d["phases"][0]["counts"])
        by_id = {a["agentId"]: a for a in d["agents"]}
        self.assertEqual(by_id["alive1"]["bucket"], "done")
        self.assertEqual(by_id["alive2"]["bucket"], "running")
        self.assertEqual(by_id["alive1"]["type"], "Explore")
        self.assertIsNotNone(by_id["alive2"]["activeForS"])
        self.assertIn("área analizada", by_id["alive1"]["result"])

    def test_run_404(self):
        import urllib.error
        with self.assertRaises(urllib.error.HTTPError) as cm:
            self.get("/api/run/wf_nope")
        self.assertEqual(cm.exception.code, 404)


class TestAgent(ApiTestCase):
    def test_agent_of_final_run(self):
        d = self.get("/api/run/wf_final01/agent/afinal1")
        self.assertEqual(d["label"], "review:bugs")
        self.assertFalse(d["live"])
        self.assertEqual(d["agentType"], "workflow")
        kinds = [e["kind"] for e in d["events"]]
        self.assertIn("tool_use", kinds)
        self.assertIn("tool_result", kinds)

    def test_agent_live_and_full(self):
        d = self.get("/api/run/wf_live01/agent/alive2")
        self.assertTrue(d["live"])
        big = [e for e in d["events"] if e["kind"] == "tool_result"][0]
        self.assertTrue(big["truncated"])
        d2 = self.get("/api/run/wf_live01/agent/alive2?full=1")
        big2 = [e for e in d2["events"] if e["kind"] == "tool_result"][0]
        self.assertFalse(big2["truncated"])

    def test_agent_errors_as_field(self):
        d = self.get("/api/run/wf_final01/agent/afinal2")
        self.assertIn("sin transcript", d["error"])       # HTTP 200
        d = self.get("/api/run/wf_live01/agent/abroken")
        self.assertIn("ilegible", d["error"])

    def test_agent_404_run(self):
        import urllib.error
        with self.assertRaises(urllib.error.HTTPError) as cm:
            self.get("/api/run/wf_nope/agent/x")
        self.assertEqual(cm.exception.code, 404)


class TestLiveHonesty(ApiTestCase):
    """Un run vivo no puede fingir: sin duración final pero con el tiempo real
    que lleva, con el prompt de cada agente y sin repetir el uid como nombre."""

    def live_dir(self):
        return os.path.join(self.root, "-home-user-proj", "sess-bbb",
                            "subagents", "workflows", "wf_live01")

    def test_elapsed_from_transcript_timestamps(self):
        ws = self.web.ws
        d = self.get("/api/run/wf_live01")
        self.assertIsNone(d["durationMs"])     # vivo: aún no hay duración final
        expected = time.time() - ws.parse_ts(fixtures.TS.format(0))
        self.assertIsNotNone(d["elapsedS"])
        self.assertAlmostEqual(d["elapsedS"], expected, delta=30)
        self.assertAlmostEqual(self.get("/api/index")["active"][0]["elapsedS"],
                               d["elapsedS"], delta=5)

    def test_elapsed_is_none_without_timestamps(self):
        # ni un solo transcript fechado -> no lo inventamos
        self.assertIsNone(self.web._live_elapsed_s({"details": {}}))
        self.assertIsNone(self.web._live_elapsed_s(
            {"details": {"a": {"start_ts": None}, "b": "raro"}}))
        now = 1000.0
        self.assertEqual(self.web._live_elapsed_s(
            {"details": {"a": {"start_ts": 940.0}, "b": {"start_ts": 990.0}}},
            now), 60)

    def test_final_run_keeps_duration_and_has_no_elapsed(self):
        d = self.get("/api/run/wf_final01")
        self.assertEqual(d["durationMs"], 300000)
        self.assertIsNone(d["elapsedS"])

    def test_prompt_preview_and_label_of_live_agents(self):
        # alive2 sin 'ROLE:' en el prompt (el caso habitual de los workflows
        # reales, que empiezan por 'PROJECT:') -> label null, no el agentId
        with open(os.path.join(self.live_dir(), "agent-alive2.jsonl"),
                  "w", encoding="utf-8") as fh:
            fh.write(fixtures.jl(
                {"type": "user", "agentId": "alive2",
                 "message": {"role": "user",
                             "content": "PROJECT: ai-tools\n  Haz X"},
                 "timestamp": fixtures.TS.format(0)},
                {"type": "assistant", "agentId": "alive2",
                 "message": {"usage": {"output_tokens": 10},
                             "content": [{"type": "text", "text": "ok"}]},
                 "timestamp": fixtures.TS.format(2)}))
        by_id = {a["agentId"]: a for a in self.get("/api/run/wf_live01")["agents"]}
        self.assertEqual(by_id["alive1"]["label"], "buscador de campos")
        self.assertTrue(by_id["alive1"]["promptPreview"].startswith("ROLE:"))
        self.assertIsNone(by_id["alive2"]["label"])
        self.assertEqual(by_id["alive2"]["promptPreview"],
                         "PROJECT: ai-tools Haz X")
        self.assertIsNone(
            self.get("/api/run/wf_live01/agent/alive2")["label"])

    def test_agent_label_null_when_only_the_id_is_known(self):
        d = self.get("/api/run/wf_final01/agent/aghost")   # no está en el journal
        self.assertIsNone(d["label"])
        self.assertEqual(d["agentId"], "aghost")


class TestNameHonesty(ApiTestCase):
    """hasName distingue un título real del runId de relleno."""

    def test_real_names_are_flagged(self):
        idx = self.get("/api/index")
        self.assertTrue(idx["active"][0]["hasName"])
        self.assertEqual(idx["active"][0]["name"], "live-audit")
        self.assertTrue(idx["history"][0]["hasName"])
        self.assertTrue(self.get("/api/run/wf_final01")["hasName"])

    def test_history_without_workflow_name(self):
        with open(os.path.join(self.root, "-home-user-proj", "sess-aaa",
                               "workflows", "wf_noname.json"),
                  "w", encoding="utf-8") as fh:
            json.dump({"runId": "wf_noname", "status": "completed",
                       "startTime": 1753250000000, "workflowProgress": []}, fh)
        row = next(h for h in self.get("/api/index")["history"]
                   if h["runId"] == "wf_noname")
        self.assertEqual(row["name"], "wf_noname")   # pintable, pero de relleno
        self.assertFalse(row["hasName"])
        d = self.get("/api/run/wf_noname")
        self.assertEqual(d["name"], "wf_noname")
        self.assertFalse(d["hasName"])

    def test_live_run_without_persisted_script(self):
        os.remove(os.path.join(self.root, "-home-user-proj", "sess-bbb",
                               "workflows", "scripts", "wf-x-wf_live01.js"))
        a = self.get("/api/index")["active"][0]
        self.assertEqual(a["name"], "wf_live01")
        self.assertFalse(a["hasName"])
        self.assertFalse(self.get("/api/run/wf_live01")["hasName"])


class TestScript(ApiTestCase):
    """/api/run/<id>/script — el .js persistido, fuera del payload que se
    refresca cada 2 s."""

    def test_script_of_live_run(self):
        d = self.get("/api/run/wf_live01/script")
        self.assertIsNone(d["error"])
        self.assertTrue(d["path"].endswith("wf-x-wf_live01.js"))
        self.assertIn("live-audit", d["source"])
        self.assertFalse(d["truncated"])
        self.assertEqual(d["bytes"], os.path.getsize(d["path"]))
        self.assertEqual(d["runId"], "wf_live01")
        self.assertEqual(d["name"], "live-audit")

    def test_script_of_final_run_when_present(self):
        p = os.path.join(self.root, "-home-user-proj", "sess-aaa",
                         "workflows", "scripts", "wf-y-wf_final01.js")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as fh:
            fh.write("export const meta = { name: 'review-changes' }\n")
        d = self.get("/api/run/wf_final01/script")
        self.assertIsNone(d["error"])
        self.assertIn("review-changes", d["source"])

    def test_missing_script_is_a_field_not_a_404(self):
        d = self.get("/api/run/wf_final01/script")   # sess-aaa no guardó el .js
        self.assertIsNone(d["source"])
        self.assertIsNone(d["path"])
        self.assertIn("no conservó", d["error"])
        self.assertEqual(d["runId"], "wf_final01")

    def test_huge_script_is_clipped_and_flagged(self):
        p = os.path.join(self.root, "-home-user-proj", "sess-aaa",
                         "workflows", "scripts", "big-wf_final01.js")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        size = self.web.MAX_SCRIPT + 1000
        with open(p, "w", encoding="utf-8") as fh:
            fh.write("x" * size)
        d = self.get("/api/run/wf_final01/script")
        self.assertTrue(d["truncated"])
        self.assertEqual(len(d["source"]), self.web.MAX_SCRIPT)
        self.assertEqual(d["bytes"], size)
        self.assertIsNone(d["error"])

    def test_script_404_for_unknown_run(self):
        import urllib.error
        with self.assertRaises(urllib.error.HTTPError) as cm:
            self.get("/api/run/wf_nope/script")
        self.assertEqual(cm.exception.code, 404)

    def test_script_is_not_in_the_polled_run_payload(self):
        for path in ("/api/run/wf_live01", "/api/run/wf_final01"):
            self.assertNotIn("source", self.get(path))


class TestShutdown(ApiTestCase):
    def test_shutdown_stops_server(self):
        import urllib.request
        req = urllib.request.Request(self.base + "/api/shutdown",
                                     data=b"", method="POST")
        with urllib.request.urlopen(req, timeout=5) as r:
            self.assertTrue(json.loads(r.read().decode())["ok"])
        deadline = time.time() + 5
        while time.time() < deadline:
            if fixtures.load_web()._health_at(self.base) is None:
                break
            time.sleep(0.1)
        self.assertIsNone(fixtures.load_web()._health_at(self.base))


class TestPage(ApiTestCase):
    def test_root_serves_html(self):
        import urllib.request
        with urllib.request.urlopen(self.base + "/", timeout=5) as r:
            self.assertEqual(r.status, 200)
            self.assertIn("text/html", r.headers.get("Content-Type", ""))
            body = r.read().decode("utf-8")
        self.assertIn('id="app"', body)
        self.assertIn("workflow-web", body)


class TestHostCheck(ApiTestCase):
    def test_foreign_host_rejected(self):
        import urllib.error
        import urllib.request
        req = urllib.request.Request(self.base + "/api/health",
                                     headers={"Host": "evil.example.com"})
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(cm.exception.code, 403)


class TestEnsureCli(unittest.TestCase):
    def test_ensure_fails_cleanly_when_port_busy(self):
        import socket
        import subprocess
        import sys as _sys
        blocker = socket.socket()
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)          # puerto ocupado por un no-HTTP
        port = blocker.getsockname()[1]
        try:
            proc = subprocess.run(
                [_sys.executable, fixtures.WEB_PATH, "--ensure",
                 "--port", str(port), "--ensure-tries", "3"],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                timeout=30)
            out = proc.stdout.decode("utf-8", "replace")
            self.assertEqual(proc.returncode, 1, out)
            self.assertIn("ERROR", out)
            self.assertNotIn("arrancado:", out)
        finally:
            blocker.close()
