"""Tests de los endpoints HTTP de bg-web.

Aparte del contrato de cada ruta, aquí se fija lo que la API NO puede fingir:
el prompt y el reloj de un run vivo salen del transcript (única fuente mientras
no hay journal final), un uid nunca se disfraza de nombre ni de etiqueta, y de
una tool se enseña su 'description' —prosa para humanos— antes que el comando.
"""
import json
import os
import tempfile
import time
import unittest
import unittest.mock

import fixtures


PROJ = "-home-user-proj"
# Una tool con 'description': la frase es para humanos, el comando no.
BASH_CMD = 'cd "C:/Users/nacho/git/ai-tools" && git status --short'
BASH_DESC = "Confirm worktree and git state"
EARLY_TS = "2026-07-23T09:00:00.000Z"     # una hora antes que fixtures.TS


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def live_dir(root, run_id="wf_live01", session="sess-bbb"):
    return os.path.join(root, PROJ, session, "subagents", "workflows", run_id)


def user_rec(agent_id, text, ts=None):
    rec = {"type": "user", "agentId": agent_id,
           "message": {"role": "user", "content": text}}
    if ts:
        rec["timestamp"] = ts
    return rec


def tool_rec(agent_id, tid, name, inp, ts):
    return {"type": "assistant", "agentId": agent_id,
            "message": {"usage": {"output_tokens": 10},
                        "content": [{"type": "tool_use", "id": tid,
                                     "name": name, "input": inp}]},
            "timestamp": ts}


class ApiTestCase(unittest.TestCase):
    """Base: árbol sintético + servidor efímero por test.

    `self.tmproot` (tarea 14) es la base de tareas BACKGROUND, aislada de
    /tmp real: build_tree(root, tmp_root) con un tmp_root no-None deja además
    las tres tareas de fixtures (TASK_DONE_ID/TASK_FAILED_ID/TASK_RUNNING_ID,
    ver fixtures._build_tasks) bajo TASK_SESSION, y start_server() se lo pasa
    al servidor para que /api/index y /api/task/<id> nunca autodetecten el
    /tmp/claude-* real de la máquina que corre los tests."""

    def setUp(self):
        self.web = fixtures.load_web()
        self.tmp = tempfile.TemporaryDirectory()
        self.tmproot = tempfile.TemporaryDirectory()
        self.root = fixtures.build_tree(self.tmp.name, self.tmproot.name)
        self.srv, self.base = fixtures.start_server(
            self.web, self.root, tmp_root=self.tmproot.name)

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()
        self.tmproot.cleanup()

    def get(self, path):
        return fixtures.get_json(self.base, path)


class TestHealth(ApiTestCase):
    def test_health(self):
        h = self.get("/api/health")
        self.assertTrue(h["ok"])
        self.assertEqual(h["version"], "0.7.0")
        self.assertEqual(h["root"], self.root)


class TestIndex(ApiTestCase):
    def test_index_merge_and_dedup(self):
        d = self.get("/api/index")
        self.assertEqual([a["runId"] for a in d["active"]], ["wf_live01"])
        a = d["active"][0]
        self.assertEqual(a["name"], "live-audit")
        # 3, no 2: el censo de un run vivo son sus transcripts en disco, y
        # agent-abroken.jsonl es uno aunque el journal no lo vea arrancar
        # nunca (es justo el agente que el censo por journal hacía invisible).
        self.assertEqual(a["agents"], 3)
        self.assertEqual(a["done"], 1)
        self.assertEqual(a["running"], 2)
        self.assertEqual(a["silent"], 0)   # recién escritos: nadie está mudo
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

    def test_index_carries_the_subagent_session(self):
        d = self.get("/api/index")
        sess = next(s for s in d["subagentSessions"]
                    if s["id"] == fixtures.SUB_SESSION)
        self.assertEqual(sess["kind"], "subagent-session")
        self.assertEqual(sess["label"], fixtures.CWD_ENC)
        self.assertEqual(sess["agentCount"], 3)
        # done=1 (asubdone1), running=1 (asubrun1), silent=1 (asubsilent1,
        # envejecido más allá de AGENT_SILENT_SEC por la fixture)
        self.assertEqual(sess["done"], 1)
        self.assertEqual(sess["running"], 1)
        self.assertEqual(sess["silent"], 1)
        self.assertIsNotNone(sess["lastActivityS"])
        # el índice no publica hasScript de un run (glob por run cada 2s):
        # una sesión de subagentes puros nunca tiene .js, así que el campo
        # ni se ofrece aquí
        self.assertNotIn("hasScript", sess)

    def test_index_carries_flat_agents_from_both_sources(self):
        d = self.get("/api/index")
        kinds = {e["kind"] for e in d["flatAgents"]}
        self.assertIn("workflow", kinds)
        self.assertIn("subagent", kinds)
        sub_units = {e["unit"] for e in d["flatAgents"]
                     if e["kind"] == "subagent"}
        self.assertIn(fixtures.SUB_SESSION, sub_units)
        wf_units = {e["unit"] for e in d["flatAgents"]
                    if e["kind"] == "workflow"}
        self.assertIn("wf_live01", wf_units)


class TestIndexTasks(ApiTestCase):
    """/api/index gana 'tasks' (tarea 14): TODAS las tareas background del
    censo (running/done/failed), no sólo las 'running' de la vista viva del
    CLI -- el dashboard tiene su propia sección con histórico incluido."""

    def test_index_carries_the_three_fixture_tasks_with_states(self):
        by_id = {t["taskid"]: t for t in self.get("/api/index")["tasks"]}
        self.assertEqual(set(by_id), {fixtures.TASK_DONE_ID,
                                      fixtures.TASK_FAILED_ID,
                                      fixtures.TASK_RUNNING_ID})
        self.assertEqual(by_id[fixtures.TASK_DONE_ID]["state"], "done")
        self.assertEqual(by_id[fixtures.TASK_DONE_ID]["command"],
                         fixtures.TASK_DONE_CMD)
        self.assertEqual(by_id[fixtures.TASK_DONE_ID]["exit"], 0)
        self.assertEqual(by_id[fixtures.TASK_FAILED_ID]["state"], "failed")
        self.assertEqual(by_id[fixtures.TASK_FAILED_ID]["command"],
                         fixtures.TASK_FAILED_CMD)
        self.assertEqual(by_id[fixtures.TASK_RUNNING_ID]["state"], "running")
        # index card: taskid/state/command/exit/lastActivityS/sizeBytes
        for t in by_id.values():
            self.assertIsNotNone(t["lastActivityS"])
            self.assertLess(t["lastActivityS"], 60)
            self.assertGreater(t["sizeBytes"], 0)

    def test_index_tasks_is_not_filtered_to_running_only(self):
        # a diferencia de la vista viva del CLI (live_bg_tasks): el
        # dashboard enseña done/failed también, no sólo lo que corre ahora
        states = {t["state"] for t in self.get("/api/index")["tasks"]}
        self.assertEqual(states, {"done", "failed", "running"})


class TestIndexTasksBounded(unittest.TestCase):
    """/api/index (tarea 17/v0.4.0): 'tasks' YA NO es el censo completo --
    va acotado por history_limit (más el gate de "hoy", ver
    ws._midnight_today). Árbol PROPIO con más tareas que el tope, sin las
    tres de fixtures.build_tree(), para que el recuento sea inequívoco.

    Fix v0.4 (F1): history_limit sigue acotando el histórico, pero YA NO a
    una tarea 'running' de verdad (ver TestRunningTaskImmuneToHistoryCap en
    test_tasks.py) -- así que estas N tareas se envejecen más allá de
    TASK_RUNNING_SEC a propósito (sin notificación -> 'ended', nunca
    'running') para que el tope siga aplicando limpio sobre ellas, sin que
    running_bg_tasks() las readmita por la puerta de atrás."""

    N = 10
    LIMIT = 4

    def setUp(self):
        self.web = fixtures.load_web()
        self.tmp = tempfile.TemporaryDirectory()
        self.tmproot = tempfile.TemporaryDirectory()
        self.root = fixtures.build_tree(self.tmp.name)  # SIN tmp_root: 0 tareas
        base = self.web.ws.TASK_RUNNING_SEC + 100  # > running_sec -> 'ended'
        for i in range(self.N):
            path = fixtures.task_output_path(
                self.tmproot.name, "tidx%02d" % i, session="sess-idxcap")
            fixtures._w(path, "salida %d\n" % i)
            fixtures.age_files(base + (self.N - i), path)
        self.srv, self.base = fixtures.start_server(
            self.web, self.root, tmp_root=self.tmproot.name,
            history_limit=self.LIMIT)

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()
        self.tmproot.cleanup()

    def test_tasks_is_bounded_to_the_limit(self):
        tasks = fixtures.get_json(self.base, "/api/index")["tasks"]
        self.assertEqual(len(tasks), self.LIMIT)
        # las LIMIT más RECIENTES (índice alto -> mtime más nuevo, ver setUp)
        got_ids = {t["taskid"] for t in tasks}
        expected_ids = {"tidx%02d" % i
                        for i in range(self.N - self.LIMIT, self.N)}
        self.assertEqual(got_ids, expected_ids)

    def test_second_tick_does_not_reenrich_beyond_the_cap(self):
        # session_task_info() es la fase CARA (parsea la sesión padre) --
        # cada tick de /api/index debe llamarla A LO SUMO LIMIT veces,
        # nunca las N candidatas del árbol completo.
        calls = []
        real = self.web.ws.session_task_info

        def spy(path):
            calls.append(path)
            return real(path)

        with unittest.mock.patch.object(self.web.ws, "session_task_info",
                                        spy):
            fixtures.get_json(self.base, "/api/index")
            first_tick = len(calls)
            fixtures.get_json(self.base, "/api/index")
            second_tick = len(calls) - first_tick
        self.assertLessEqual(first_tick, self.LIMIT)
        self.assertLessEqual(second_tick, self.LIMIT)


class TestIndexRunningTaskImmuneToCap(unittest.TestCase):
    """/api/index -- Fix v0.4 (F1, review real): el mismo bug que
    TestRunningTaskImmuneToHistoryCap de test_tasks.py, aquí contra el
    dashboard. api_index() calculaba 'tasks' con discover_bg_tasks(since=
    hoy, limit=history_limit) SOBRE TODAS las tareas de hoy -- así que en
    una sesión concurrida, LIMIT tareas TERMINADAS con actividad más
    reciente que una que sigue corriendo la desplazaban fuera del payload
    entero (ni siquiera llegaba a 'tasks' para que el filtro client-side
    'state===running' del lane «en curso» la mostrase). Ahora 'tasks' es la
    unión de running_bg_tasks() (completo) + el histórico acotado, dedupe
    por taskid -- ver el docstring de api_index() en bg-web.py."""

    LIMIT = 3
    RUNNING_ID = "tapiimmune1"
    RUNNING_AGE = 60  # << TASK_RUNNING_SEC (300s de fábrica) -> 'running'
    DONE_SESSION = "sess-api-immune-done"
    RUNNING_SESSION = "sess-api-immune-running"

    def setUp(self):
        self.web = fixtures.load_web()
        self.tmp = tempfile.TemporaryDirectory()
        self.tmproot = tempfile.TemporaryDirectory()
        self.root = fixtures.build_tree(self.tmp.name)  # SIN tmp_root

        proj = os.path.join(self.root, fixtures.CWD_ENC)
        done_recs = []
        for i in range(self.LIMIT):
            tid = "tdoneapi%d" % i
            tool_use_id = "tu-api-immune-%d" % i
            out_path = fixtures.task_output_path(
                self.tmproot.name, tid, session=self.DONE_SESSION)
            fixtures._w(out_path, "hecho %d\n" % i)
            fixtures.age_files(i + 1, out_path)  # 1..LIMIT s: muy reciente
            done_recs.append({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": tool_use_id, "name": "Bash",
                 "input": {"command": "echo %d" % i,
                          "run_in_background": True,
                          "description": "filler done %d" % i}}]}})
            done_recs.append({
                "type": "queue-operation", "operation": "task-notification",
                "sessionId": self.DONE_SESSION,
                "content": (
                    "<task-notification>\n"
                    "<task-id>%s</task-id>\n"
                    "<tool-use-id>%s</tool-use-id>\n"
                    "<output-file>%s</output-file>\n"
                    "<status>completed</status>\n"
                    "<summary>Background command completed "
                    "(exit code 0)</summary>\n"
                    "</task-notification>" % (tid, tool_use_id, out_path))})
        fixtures._w(os.path.join(proj, self.DONE_SESSION + ".jsonl"),
                   fixtures.jl(*done_recs))

        self.running_path = fixtures.task_output_path(
            self.tmproot.name, self.RUNNING_ID, session=self.RUNNING_SESSION)
        fixtures._w(self.running_path, "todavia...\n")
        fixtures.age_files(self.RUNNING_AGE, self.running_path)

        self.srv, self.base = fixtures.start_server(
            self.web, self.root, tmp_root=self.tmproot.name,
            history_limit=self.LIMIT)

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()
        self.tmproot.cleanup()

    def test_history_cap_really_would_have_evicted_it(self):
        # Confirma que la fixture reproduce el bug: el MISMO since/limit que
        # usaba api_index() ANTES de este fix deja la running fuera.
        now = time.time()
        capped = self.web.ws.discover_bg_tasks(
            tmp_root=self.tmproot.name, projects_root=self.root,
            since=self.web.ws._midnight_today(now), limit=self.LIMIT,
            now=now)
        ids = {t["taskid"] for t in capped}
        self.assertNotIn(self.RUNNING_ID, ids,
                         "fixture mal construida: el tope no desplaza a la "
                         "tarea running -- este test no reproduce el bug")

    def test_index_tasks_still_includes_the_running_task(self):
        tasks = fixtures.get_json(self.base, "/api/index")["tasks"]
        by_id = {t["taskid"]: t for t in tasks}
        self.assertIn(self.RUNNING_ID, by_id)
        self.assertEqual(by_id[self.RUNNING_ID]["state"], "running")

    def test_history_tasks_still_capped_and_no_duplication(self):
        # El fix no vuelve 'tasks' ilimitado: el histórico (done/failed/
        # ended) sigue acotado por LIMIT, y la running no aparece duplicada.
        tasks = fixtures.get_json(self.base, "/api/index")["tasks"]
        ids = [t["taskid"] for t in tasks]
        self.assertEqual(len(ids), len(set(ids)))  # sin duplicados
        done_ids = [tid for tid in ids if tid.startswith("tdoneapi")]
        self.assertLessEqual(len(done_ids), self.LIMIT)


class TestTaskDetail(ApiTestCase):
    """/api/task/<taskid> (tarea 14) -- comando/estado/exit/actividad/tamaño
    + la cola clipeada del .output, vía read_task_output_tail (nunca un
    lector nuevo). ?full=1 la devuelve entera."""

    def test_task_detail_returns_command_state_exit_and_clipped_tail(self):
        d = self.get("/api/task/%s" % fixtures.TASK_DONE_ID)
        self.assertIsNone(d["error"])
        self.assertEqual(d["taskid"], fixtures.TASK_DONE_ID)
        self.assertEqual(d["command"], fixtures.TASK_DONE_CMD)
        self.assertEqual(d["state"], "done")
        self.assertEqual(d["exit"], 0)
        self.assertIn("hecho", d["outputTail"])
        self.assertFalse(d["outputTruncated"])
        self.assertIsNotNone(d["lastActivityS"])
        self.assertGreater(d["sizeBytes"], 0)

    def test_task_detail_of_the_failed_task(self):
        d = self.get("/api/task/%s" % fixtures.TASK_FAILED_ID)
        self.assertEqual(d["state"], "failed")
        self.assertIn("boom", d["outputTail"])

    def test_task_detail_of_the_running_task_has_no_notification_fields(self):
        d = self.get("/api/task/%s" % fixtures.TASK_RUNNING_ID)
        self.assertEqual(d["state"], "running")
        self.assertIsNone(d["command"])   # sin notificación -> sin comando
        self.assertIsNone(d["exit"])
        self.assertIn("todavia", d["outputTail"])

    def test_full_unclips_a_truncated_output(self):
        path = fixtures.task_output_path(self.tmproot.name,
                                         fixtures.TASK_DONE_ID)
        big = "x" * (self.web.ws.TASK_TAIL_MAX_CHARS + 1000)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(big)
        clipped = self.get("/api/task/%s" % fixtures.TASK_DONE_ID)
        self.assertTrue(clipped["outputTruncated"])
        self.assertEqual(len(clipped["outputTail"]),
                         self.web.ws.TASK_TAIL_MAX_CHARS)
        full = self.get("/api/task/%s?full=1" % fixtures.TASK_DONE_ID)
        self.assertFalse(full["outputTruncated"])
        self.assertEqual(len(full["outputTail"]), len(big))

    def test_unknown_taskid_is_404(self):
        import urllib.error
        with self.assertRaises(urllib.error.HTTPError) as cm:
            self.get("/api/task/no-such-task-xyz")
        self.assertEqual(cm.exception.code, 404)

    def test_unreadable_output_is_an_error_field_not_a_crash(self):
        # el .output SIGUE en el censo (discover_bg_tasks lo encuentra), pero
        # su lectura falla -- carrera/permisos -- entre el censo y la cola:
        # eso es un dato que falta (campo 'error'), nunca un 404, porque el
        # taskid SÍ es conocido.
        import unittest.mock
        with unittest.mock.patch.object(
                self.web.ws, "read_task_output_tail",
                lambda *a, **k: (None, False)):
            d = self.web.api_task(self.root, self.tmproot.name,
                                  self.web.ws.ACTIVE_WINDOW_SEC,
                                  fixtures.TASK_DONE_ID)
        self.assertIsNone(d["outputTail"])
        self.assertIn("no se pudo leer", d["error"])
        self.assertEqual(d["taskid"], fixtures.TASK_DONE_ID)  # el resto sigue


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


class TestSubagentSessionRun(ApiTestCase):
    """/api/run/<id> resuelve <id> como runId de workflow O como session id
    de una sesión de subagentes PUROS — la misma ruta sirve las dos cosas."""

    def test_run_serves_the_subagent_session(self):
        d = self.get("/api/run/%s" % fixtures.SUB_SESSION)
        self.assertEqual(d["kind"], "subagent-session")
        self.assertTrue(d["live"])
        self.assertEqual(d["runId"], fixtures.SUB_SESSION)
        self.assertEqual(d["status"], "running")
        self.assertIsNone(d["durationMs"])
        self.assertEqual(d["agentCount"], 3)
        # nunca hay .js de un subagente puro: hecho, no dato ausente
        self.assertFalse(d["hasScript"])
        self.assertEqual(d["phases"], [])
        by_id = {a["agentId"]: a for a in d["agents"]}
        self.assertEqual(by_id[fixtures.SUB_DONE_AGENT]["bucket"], "done")
        self.assertEqual(by_id[fixtures.SUB_RUNNING_AGENT]["bucket"], "running")
        self.assertEqual(by_id[fixtures.SUB_SILENT_AGENT]["bucket"], "silent")
        self.assertIsNotNone(
            by_id[fixtures.SUB_RUNNING_AGENT]["activeForS"])
        self.assertIsNotNone(
            by_id[fixtures.SUB_SILENT_AGENT]["silentForS"])

    def test_run_404_for_a_session_out_of_the_active_window(self):
        import urllib.error
        with self.assertRaises(urllib.error.HTTPError) as cm:
            self.get("/api/run/no-such-session")
        self.assertEqual(cm.exception.code, 404)


class TestSubagentSessionAgent(ApiTestCase):
    """/api/run/<session>/agent/<aid> — mismo endpoint que un agente de
    workflow, extendido para encontrar el transcript de un subagente puro."""

    def test_agent_transcript_of_a_subagent_is_served(self):
        # el subagente YA terminó (toolUseId con tool_result en la sesión
        # padre) -> 'live' tiene que decir False, no fingir "en curso"
        d = self.get("/api/run/%s/agent/%s"
                     % (fixtures.SUB_SESSION, fixtures.SUB_DONE_AGENT))
        self.assertIsNone(d["error"])
        self.assertFalse(d["live"])
        self.assertEqual(d["label"], "busca campos")
        kinds = [e["kind"] for e in d["events"]]
        self.assertIn("tool_use", kinds)
        self.assertIn("tool_result", kinds)

    def test_agent_transcript_of_a_running_subagent_is_live(self):
        # el mismo endpoint, pero para el subagente que SÍ sigue en marcha:
        # 'live' tiene que decir True. Las dos direcciones pinnean la misma
        # regla (live = bucket=="running", nunca "pertenece a una sesión
        # viva").
        d = self.get("/api/run/%s/agent/%s"
                     % (fixtures.SUB_SESSION, fixtures.SUB_RUNNING_AGENT))
        self.assertIsNone(d["error"])
        self.assertTrue(d["live"])
        self.assertEqual(d["label"], "en marcha")

    def test_agent_transcript_of_a_silent_subagent_is_not_live(self):
        # y el callado tampoco es "en curso": tiene transcript pero no ha
        # escrito hace rato y nadie ha visto su resultado
        d = self.get("/api/run/%s/agent/%s"
                     % (fixtures.SUB_SESSION, fixtures.SUB_SILENT_AGENT))
        self.assertIsNone(d["error"])
        self.assertFalse(d["live"])

    def test_agent_of_unknown_id_in_a_known_session_is_an_error_field(self):
        # sesión real, agentId que no existe: 200 con error, no 404 — la API
        # no puede distinguir "nunca existió" de "aún no ha escrito"
        d = self.get("/api/run/%s/agent/no-such-agent" % fixtures.SUB_SESSION)
        self.assertIn("sin transcript", d["error"])

    def test_agent_404_for_unknown_session(self):
        import urllib.error
        with self.assertRaises(urllib.error.HTTPError) as cm:
            self.get("/api/run/no-such-session/agent/x")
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

    def test_a_null_byte_in_the_agent_id_is_an_answer_not_a_dead_socket(self):
        """El NUL no llega por urllib (http.client rechaza la URL): hay que
        mandarlo en crudo. `os.stat` de una ruta con NUL sube ValueError —no
        OSError—, así que TranscriptCache.get lo dejaba subir hasta do_GET: el
        hilo del handler moría y el cliente se quedaba SIN respuesta, ni
        siquiera un 500. Es el mismo defecto que _read_script ya blindaba."""
        import socket
        s = socket.create_connection(("127.0.0.1", self.srv.server_address[1]),
                                     timeout=5)
        try:
            s.sendall(b"GET /api/run/wf_live01/agent/a\x00b HTTP/1.1\r\n"
                      b"Host: 127.0.0.1\r\nConnection: close\r\n\r\n")
            head = s.recv(64)
        finally:
            s.close()
        self.assertTrue(head.startswith(b"HTTP/"),
                        "sin respuesta: el handler murió (%r)" % head)

    def test_a_null_byte_never_raises_out_of_the_api(self):
        d = self.web.api_agent(self.root, self.web.ws.ACTIVE_WINDOW_SEC,
                               "wf_live01", "a\x00b")
        self.assertIsInstance(d, dict)
        self.assertIn("transcript", d["error"])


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


class TestToolSummaryEndToEnd(ApiTestCase):
    """Lo que se enseña de una tool es su 'description' cuando la trae: es la
    frase que el agente escribió para humanos, no el argumento en crudo. Y el
    argumento no se pierde: sigue entero en los args del evento."""

    def setUp(self):
        super(TestToolSummaryEndToEnd, self).setUp()
        write(os.path.join(live_dir(self.root), "agent-alive2.jsonl"),
              fixtures.jl(
                  user_rec("alive2", "ROLE: revisor\nRevisa X",
                           fixtures.TS.format(0)),
                  tool_rec("alive2", "t1", "Read", {"file_path": "/tmp/a.py"},
                           fixtures.TS.format(1)),
                  tool_rec("alive2", "t2", "Bash",
                           {"command": BASH_CMD, "description": BASH_DESC},
                           fixtures.TS.format(3))))

    def test_last_tool_summary_is_the_description_not_the_command(self):
        by_id = {a["agentId"]: a
                 for a in self.get("/api/run/wf_live01")["agents"]}
        a = by_id["alive2"]
        self.assertEqual(a["lastTool"], "Bash")
        self.assertEqual(a["lastToolSummary"], BASH_DESC)
        self.assertNotIn("command=", a["lastToolSummary"])
        self.assertNotIn("git status", a["lastToolSummary"])

    def test_event_summary_is_the_description_and_the_command_survives(self):
        uses = [e for e in self.get("/api/run/wf_live01/agent/alive2")["events"]
                if e["kind"] == "tool_use"]
        self.assertEqual([e["tool"] for e in uses], ["Read", "Bash"])
        self.assertEqual(uses[1]["inputSummary"], BASH_DESC)
        # el comando no desaparece: sigue en los args desplegables
        self.assertIn("git status --short", uses[1]["inputJson"])

    def test_tools_without_description_keep_their_argument(self):
        # Read/Grep no definen 'description' -> se sigue viendo la ruta
        uses = [e for e in
                self.get("/api/run/wf_final01/agent/afinal1")["events"]
                if e["kind"] == "tool_use"]
        self.assertEqual([e["inputSummary"] for e in uses],
                         ["/tmp/f0.py", "/tmp/f1.py"])
        self.assertEqual(self.get("/api/run/wf_live01/agent/alive2")
                         ["events"][1]["inputSummary"], "/tmp/a.py")


class TestLivePrompts(ApiTestCase):
    """El prompt de un agente vivo sólo existe en su transcript (no hay journal
    final que lo traiga), y la etiqueta no finge ser un nombre."""

    def test_prompt_preview_is_one_line_and_capped(self):
        long_prompt = "PROJECT: ai-tools\n" + "\n".join(
            "  línea %d con relleno de sobra" % i for i in range(40))
        write(os.path.join(live_dir(self.root), "agent-alive2.jsonl"),
              fixtures.jl(user_rec("alive2", long_prompt,
                                   fixtures.TS.format(0))))
        p = {a["agentId"]: a for a in
             self.get("/api/run/wf_live01")["agents"]}["alive2"]["promptPreview"]
        self.assertTrue(p.startswith("PROJECT: ai-tools línea 0"), p)
        self.assertNotIn("\n", p)
        self.assertEqual(len(p), self.web.ws.PROMPT_PREVIEW_CHARS)
        self.assertTrue(p.endswith("…"))

    def test_without_role_the_label_is_null_and_never_the_uid(self):
        for aid in ("alive1", "alive2"):
            write(os.path.join(live_dir(self.root), "agent-%s.jsonl" % aid),
                  fixtures.jl(user_rec(aid, "PROJECT: ai-tools\n  Haz X",
                                       fixtures.TS.format(0))))
        # sólo los dos reescritos: el censo trae además a 'abroken', cuyo
        # transcript es ilegible y por tanto no tiene prompt que enseñar
        by_id = {a["agentId"]: a
                 for a in self.get("/api/run/wf_live01")["agents"]}
        for aid in ("alive1", "alive2"):
            a = by_id[aid]
            self.assertIsNone(a["label"], a["agentId"])
            self.assertNotEqual(a["label"], a["agentId"])
            self.assertEqual(a["promptPreview"], "PROJECT: ai-tools Haz X")
        for aid in ("alive1", "alive2"):
            d = self.get("/api/run/wf_live01/agent/%s" % aid)
            self.assertIsNone(d["label"])
            self.assertEqual(d["agentId"], aid)

    def test_illegible_transcript_gives_no_prompt_and_no_label(self):
        # agente con 'started' en el journal vivo pero transcript corrupto:
        # ni prompt ni rol inventados, y el run sigue contestando
        with open(os.path.join(live_dir(self.root), "journal.jsonl"),
                  "a", encoding="utf-8") as fh:
            fh.write(fixtures.jl({"type": "started", "key": "k3",
                                  "agentId": "abroken"}))
        d = self.get("/api/run/wf_live01")
        by_id = {a["agentId"]: a for a in d["agents"]}
        self.assertIn("abroken", by_id)
        self.assertIsNone(by_id["abroken"]["promptPreview"])
        self.assertIsNone(by_id["abroken"]["label"])
        self.assertIsNotNone(d["elapsedS"])   # los otros dos sí tienen reloj

    def test_final_run_agents_carry_the_prompt_of_the_journal(self):
        d = self.get("/api/run/wf_final01")
        self.assertEqual([a["promptPreview"] for a in d["agents"]],
                         ["Busca bugs", "Verifica"])

    def test_agent_without_transcript_falls_back_to_the_journal_prompt(self):
        d = self.get("/api/run/wf_final01/agent/afinal2")
        self.assertIn("sin transcript", d["error"])   # HTTP 200
        self.assertEqual(d["prompt"], "Verifica")


class TestLabelParity(ApiTestCase):
    """La etiqueta vale lo mismo en la fila del run que en la cabecera de su
    transcript: si el journal no aporta más que el uid, es null en las dos."""

    def journal_with_label(self, label):
        write(os.path.join(self.root, PROJ, "sess-aaa", "workflows",
                           "wf_lab01.json"),
              json.dumps({"runId": "wf_lab01", "workflowName": "labels",
                          "status": "completed", "startTime": 1753254000000,
                          "agentCount": 1, "workflowProgress": [
                              {"type": "workflow_agent", "index": 1,
                               "agentId": "alab1", "label": label,
                               "state": "completed",
                               "promptPreview": "Haz X"}]},
                         ensure_ascii=False))

    def labels(self):
        return (self.get("/api/run/wf_lab01")["agents"][0]["label"],
                self.get("/api/run/wf_lab01/agent/alab1")["label"])

    def test_label_equal_to_the_agent_id_is_no_label_in_either_view(self):
        self.journal_with_label("alab1")
        self.assertEqual(self.labels(), (None, None))

    def test_empty_label_is_null_not_empty_string(self):
        self.journal_with_label("")
        self.assertEqual(self.labels(), (None, None))

    def test_missing_label_is_null(self):
        self.journal_with_label(None)
        self.assertEqual(self.labels(), (None, None))

    def test_a_real_label_survives_in_both_views(self):
        self.journal_with_label("review:bugs")
        self.assertEqual(self.labels(), ("review:bugs", "review:bugs"))


class TestElapsedClock(ApiTestCase):
    """El reloj de un run vivo son los transcripts de sus agentes: ni el mtime
    del journal ni una duración final que todavía no existe."""

    def test_elapsed_starts_at_the_earliest_agent(self):
        before = self.get("/api/run/wf_live01")["elapsedS"]
        write(os.path.join(live_dir(self.root), "agent-alive2.jsonl"),
              fixtures.jl(user_rec("alive2", "PROJECT: x", EARLY_TS)))
        after = self.get("/api/run/wf_live01")["elapsedS"]
        self.assertAlmostEqual(after - before, 3600, delta=5)

    def test_elapsed_is_not_the_journal_mtime(self):
        d = self.get("/api/run/wf_live01")
        self.assertLess(d["lastActivityS"], 60)    # journal recién escrito
        self.assertGreater(d["elapsedS"], 3600)    # transcripts del 23-jul

    def test_live_run_without_dated_transcripts_has_no_clock(self):
        run = live_dir(self.root, "wf_live02", "sess-ddd")
        write(os.path.join(run, "journal.jsonl"),
              fixtures.jl({"type": "started", "key": "k1",
                           "agentId": "amudo"}))
        write(os.path.join(run, "agent-amudo.jsonl"),
              fixtures.jl(user_rec("amudo", "PROJECT: sin fechas")))
        d = self.get("/api/run/wf_live02")
        self.assertTrue(d["live"])
        self.assertIsNone(d["elapsedS"])       # sin fechas no se inventa
        self.assertIsNone(d["durationMs"])
        self.assertEqual(d["agents"][0]["promptPreview"], "PROJECT: sin fechas")
        card = next(a for a in self.get("/api/index")["active"]
                    if a["runId"] == "wf_live02")
        self.assertIsNone(card["elapsedS"])
        self.assertLess(card["lastActivityS"], 60)


class TestNameFlagParity(ApiTestCase):
    """hasName dice lo mismo en el índice, en el run y en su script."""

    def views(self, run_id):
        return (next(a for a in self.get("/api/index")["active"]
                     if a["runId"] == run_id),
                self.get("/api/run/" + run_id),
                self.get("/api/run/%s/script" % run_id))

    def test_a_named_run_is_flagged_in_every_view(self):
        for d in self.views("wf_live01"):
            self.assertEqual(d["name"], "live-audit")
            self.assertTrue(d["hasName"])

    def test_a_run_that_loses_its_only_name_source_is_flagged_everywhere(self):
        # el .js era la ÚNICA fuente de nombre de este run vivo; sin él no hay
        # nombre. Ojo: eso es una coincidencia de este caso, no una regla —
        # ver TestScriptFlagIsNotTheNameFlag.
        os.remove(os.path.join(self.root, PROJ, "sess-bbb", "workflows",
                               "scripts", "wf-x-wf_live01.js"))
        for d in self.views("wf_live01"):
            self.assertEqual(d["name"], "wf_live01")   # pintable, de relleno
            self.assertFalse(d["hasName"])

    def test_workflow_name_equal_to_the_run_id_is_not_a_name(self):
        write(os.path.join(self.root, PROJ, "sess-aaa", "workflows",
                           "wf_eq01.json"),
              json.dumps({"runId": "wf_eq01", "workflowName": "wf_eq01",
                          "status": "completed", "startTime": 1753250001000,
                          "workflowProgress": []}))
        row = next(h for h in self.get("/api/index")["history"]
                   if h["runId"] == "wf_eq01")
        self.assertEqual(row["name"], "wf_eq01")
        self.assertFalse(row["hasName"])
        self.assertFalse(self.get("/api/run/wf_eq01")["hasName"])


class TestScriptFlagIsNotTheNameFlag(ApiTestCase):
    """hasName ('¿sabemos cómo se llama?') y hasScript ('¿está el .js?') son
    hechos DISTINTOS. La UI pintaba «sin script» leyendo hasName, y en el árbol
    real los dos divergen en los dos sentidos: éstos son esos dos casos."""

    def scripts_dir(self, session):
        return os.path.join(self.root, PROJ, session, "workflows", "scripts")

    def test_a_named_run_can_have_no_script(self):
        d = self.get("/api/run/wf_final01")     # workflowName sí, scripts/ no
        self.assertTrue(d["hasName"])
        self.assertFalse(d["hasScript"])

    def test_a_finished_run_without_name_can_keep_its_script(self):
        # (A) journal final SIN workflowName + .js guardado en su sesión
        write(os.path.join(self.root, PROJ, "sess-aaa", "workflows",
                           "wf_anon.json"),
              json.dumps({"runId": "wf_anon", "status": "completed",
                          "startTime": 1753250002000, "workflowProgress": []}))
        write(os.path.join(self.scripts_dir("sess-aaa"), "algo-wf_anon.js"),
              "// el script sí se conservó\n")
        d = self.get("/api/run/wf_anon")
        self.assertFalse(d["hasName"])          # de esto no sabemos el nombre
        self.assertTrue(d["hasScript"])         # ...pero sí hay fuente
        s = self.get("/api/run/wf_anon/script")
        self.assertTrue(s["hasScript"])
        self.assertIsNone(s["error"])
        self.assertIn("sí se conservó", s["source"])

    def test_a_live_script_that_declares_no_name(self):
        # (B) el .js existe pero no trae name: sin nombre y CON script
        write(os.path.join(self.scripts_dir("sess-bbb"), "wf-x-wf_live01.js"),
              "export const meta = { description: 'sin name',"
              " phases: [ { title: 'Scan' } ] }\n")
        d = self.get("/api/run/wf_live01")
        self.assertEqual(d["name"], "wf_live01")
        self.assertFalse(d["hasName"])
        self.assertTrue(d["hasScript"])
        self.assertEqual([p["title"] for p in d["phases"]], ["Scan"])

    def test_the_two_endpoints_never_disagree(self):
        # el run lo deduce con un glob y /script lo sabe por la ruta: si se
        # separan, la cabecera y la vista de script se contradicen
        for rid in ("wf_live01", "wf_final01"):
            self.assertEqual(self.get("/api/run/" + rid)["hasScript"],
                             self.get("/api/run/%s/script" % rid)["hasScript"],
                             rid)

    def test_a_live_run_that_loses_its_js_loses_both(self):
        os.remove(os.path.join(self.scripts_dir("sess-bbb"),
                               "wf-x-wf_live01.js"))
        d = self.get("/api/run/wf_live01")
        self.assertFalse(d["hasName"])          # el nombre venía del .js
        self.assertFalse(d["hasScript"])
        self.assertFalse(self.get("/api/run/wf_live01/script")["hasScript"])

    def test_the_index_stays_out_of_it(self):
        # el dashboard no publica hasScript a propósito: serían tantos globs
        # como runs cada 2 s para un dato que no pinta
        idx = self.get("/api/index")
        for row in idx["active"] + idx["history"]:
            self.assertNotIn("hasScript", row)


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
        self.assertIn("bg-web", body)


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
