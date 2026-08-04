"""Done-detection de subagentes PUROS (Agent/Task tool, sin Workflow tool).

Un subagente puro no tiene journal ni 'result' propio: lo único que dice si
ya terminó es que su toolUseId aparezca como tool_result dentro del jsonl de
la SESIÓN PADRE que lo lanzó. session_tool_results() indexa ese jsonl una vez
(cacheado por (mtime, size) via FileCache, igual que read_json_retry) y
devuelve el set de toolUseIds ya resueltos.
"""
import glob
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


class TestSubagentAgentFiles(SubagentTreeCase):
    """subagent_agent_files(): los tres transcripts puros, nunca el de
    subagents/workflows/<runId>/ (Task tool con Workflow, no Agent/Task)."""

    def test_lists_the_three_pure_transcripts(self):
        se = os.path.join(self.root, fixtures.CWD_ENC, fixtures.SUB_SESSION)
        got = {os.path.basename(p) for p in ws.subagent_agent_files(se)}
        self.assertEqual(got, {
            "agent-%s.jsonl" % fixtures.SUB_DONE_AGENT,
            "agent-%s.jsonl" % fixtures.SUB_RUNNING_AGENT,
            "agent-%s.jsonl" % fixtures.SUB_SILENT_AGENT,
        })

    def test_excludes_the_workflow_subtree(self):
        se = os.path.join(self.root, fixtures.CWD_ENC, fixtures.SUB_SESSION)
        got = ws.subagent_agent_files(se)
        self.assertTrue(
            all(fixtures.SUB_WF_AGENT_ID not in p for p in got))

    def test_session_with_no_subagents_dir_is_empty(self):
        se = os.path.join(self.root, fixtures.CWD_ENC, "no-such-session")
        self.assertEqual(ws.subagent_agent_files(se), [])


class TestDiscoverSubagentSessions(SubagentTreeCase):
    """discover_subagent_sessions(): censo agrupado por sesión, análogo de
    discover_active() pero para subagentes PUROS (Agent/Task tool)."""

    def _session(self):
        sessions = ws.discover_subagent_sessions(self.root)
        hits = [s for s in sessions if s["session"] == fixtures.SUB_SESSION]
        self.assertEqual(len(hits), 1,
                          "esperaba exactamente 1 sesión %r, encontró %r" %
                          (fixtures.SUB_SESSION, [s["session"] for s in sessions]))
        return hits[0]

    def test_session_census_splits_states(self):
        s = self._session()
        self.assertEqual(len(s["done"]), 1)
        self.assertEqual(len(s["running"]), 1)
        self.assertEqual(len(s["silent"]), 1)

    def test_excludes_workflow_agents(self):
        s = self._session()
        ids = {a["agentId"] for a in s["agents"]}
        self.assertNotIn(fixtures.SUB_WF_AGENT_ID, ids)
        self.assertEqual(len(s["agents"]), 3)

    def test_shape_has_the_expected_top_level_keys(self):
        s = self._session()
        self.assertEqual(s["kind"], "subagent-session")
        self.assertEqual(s["cwd"], fixtures.CWD_ENC)
        self.assertEqual(s["session"], fixtures.SUB_SESSION)
        for key in ("path", "agents", "running", "silent", "done",
                    "activity", "elapsedS"):
            self.assertIn(key, s)

    def test_done_agent_is_marked_done_by_tooluseid_membership(self):
        s = self._session()
        self.assertIn(fixtures.SUB_DONE_AGENT, s["done"])
        self.assertNotIn(fixtures.SUB_DONE_AGENT, s["running"])
        self.assertNotIn(fixtures.SUB_DONE_AGENT, s["silent"])

    def test_done_is_a_dict_like_live_model(self):
        # _live_model() da 'done' como dict {agentId: result}, consultado con
        # .get(aid); un renderer/web compartido que siga ese precedente sobre
        # el modelo de sesión no puede reventar con AttributeError.
        s = self._session()
        self.assertIsInstance(s["done"], dict)
        self.assertTrue(s["done"].get(fixtures.SUB_DONE_AGENT))
        self.assertIsNone(s["done"].get(fixtures.SUB_RUNNING_AGENT))
        self.assertIsNone(s["done"].get(fixtures.SUB_SILENT_AGENT))

    def test_silent_agent_is_not_running(self):
        s = self._session()
        self.assertIn(fixtures.SUB_SILENT_AGENT, s["silent"])
        self.assertNotIn(fixtures.SUB_SILENT_AGENT, s["running"])

    def test_description_from_meta_is_the_label(self):
        s = self._session()
        by_id = {a["agentId"]: a for a in s["agents"]}
        self.assertEqual(by_id[fixtures.SUB_DONE_AGENT]["label"],
                          "busca campos")
        self.assertEqual(by_id[fixtures.SUB_RUNNING_AGENT]["label"],
                          "en marcha")
        self.assertEqual(by_id[fixtures.SUB_SILENT_AGENT]["label"],
                          "sin noticias")

    def test_order_is_stable_across_two_consecutive_calls(self):
        s1 = self._session()
        s2 = self._session()
        order1 = [a["agentId"] for a in s1["agents"]]
        order2 = [a["agentId"] for a in s2["agents"]]
        self.assertEqual(order1, order2)

    def test_ties_break_by_agentid(self):
        # Desde v0.7.0 el orden es por ÚLTIMA escritura, lo más nuevo arriba.
        # Para ejercitar el DESEMPATE hace falta un empate de verdad: los
        # transcripts de la fixture se escriben en una tacada pero no en el
        # mismo instante (sus mtimes se diferencian en microsegundos), así que
        # se igualan aquí a propósito. Con el empate, manda el agentId.
        files = glob.glob(os.path.join(self.root, fixtures.CWD_ENC,
                                       fixtures.SUB_SESSION, "subagents",
                                       "agent-*.jsonl"))
        fixtures.age_files(1, *files)
        s = self._session()
        order = [a["agentId"] for a in s["agents"]]
        self.assertEqual(order, sorted(order))

    def test_a_session_with_zero_pure_subagents_is_absent(self):
        sessions = ws.discover_subagent_sessions(self.root)
        # sess-bbb / sess-aaa sólo tienen agentes bajo subagents/workflows/:
        # no deben aparecer en el censo de subagentes puros.
        self.assertNotIn("sess-bbb", [s["session"] for s in sessions])
        self.assertNotIn("sess-aaa", [s["session"] for s in sessions])


def _order_transcript(aid, minute):
    """Transcript mínimo con un primer timestamp propio ('minute' separa a
    unos agentes de otros) — mismo patrón que test_censo.py::transcript()."""
    ts = "2026-07-23T10:%02d:00.000Z" % minute
    return fixtures.jl(
        {"type": "user", "agentId": aid,
         "message": {"role": "user", "content": "Busca " + aid},
         "timestamp": ts},
        {"type": "assistant", "agentId": aid,
         "message": {"usage": {"output_tokens": 10},
                     "content": [{"type": "text", "text": "hecho"}]},
         "timestamp": ts})


class TestSubagentOrderByTimestamp(unittest.TestCase):
    """Árbol propio (NO fixtures.build_tree(), que da a los tres subagentes
    puros el MISMO primer timestamp): aquí cada agente arranca en un minuto
    distinto, así que el nivel principal de orden (timestamp) queda
    realmente ejercitado y no sólo el desempate por agentId."""

    CWD = "-home-user-proj-order"
    SESSION = "sess-order"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.sub = os.path.join(self.root, self.CWD, self.SESSION,
                                 "subagents")
        # escritos en disco en orden "equivocado" (c, a, b): si el censo
        # saliera del directorio en vez del timestamp, esto lo delataría.
        specs = [("aid-c", 10), ("aid-a", 0), ("aid-b", 5),
                  # mismo minuto: el desempate por agentId sigue cubierto
                  ("aid-z", 20), ("aid-y", 20)]
        for aid, minute in specs:
            fixtures._w(os.path.join(self.sub, "agent-%s.jsonl" % aid),
                        _order_transcript(aid, minute))
            fixtures._wj(os.path.join(self.sub, "agent-%s.meta.json" % aid),
                         {"agentType": "general-purpose",
                          "description": aid, "toolUseId": "tu-" + aid,
                          "spawnDepth": 0})
        # sesión padre sin ningún tool_result: estado irrelevante para este
        # test, sólo hace falta que exista y no rompa session_tool_results().
        fixtures._w(os.path.join(self.root, self.CWD,
                                 self.SESSION + ".jsonl"), "")

    def tearDown(self):
        self.tmp.cleanup()

    def test_order_is_newest_first_then_agentid(self):
        # v0.7.0: manda la ÚLTIMA escritura y lo más nuevo va arriba. El
        # 'minute' del fixture sólo separa relojes si el mtime lo acompaña
        # (last_write es max(último timestamp, mtime), y escribir los cinco
        # ficheros seguidos los deja todos con mtime "ahora"), así que se
        # envejecen aquí para que cada agente tenga el reloj que dice tener.
        for aid, minute in [("aid-c", 10), ("aid-a", 0), ("aid-b", 5),
                            ("aid-z", 20), ("aid-y", 20)]:
            fixtures.age_files(20 - minute,
                               os.path.join(self.sub, "agent-%s.jsonl" % aid))
        sessions = ws.discover_subagent_sessions(self.root)
        s = next(x for x in sessions if x["session"] == self.SESSION)
        order = [a["agentId"] for a in s["agents"]]
        # minuto 20 los dos primeros (empate -> agentId), luego 10, 5 y 0
        self.assertEqual(order,
                          ["aid-y", "aid-z", "aid-c", "aid-b", "aid-a"])


def _perf_transcript(aid):
    ts = "2026-07-23T10:00:00.000Z"
    return fixtures.jl(
        {"type": "user", "agentId": aid,
         "message": {"role": "user", "content": "Busca " + aid},
         "timestamp": ts},
        {"type": "assistant", "agentId": aid,
         "message": {"usage": {"output_tokens": 10},
                     "content": [{"type": "text", "text": "hecho"}]},
         "timestamp": ts})


class TestSubagentSessionsMtimePrefilter(unittest.TestCase):
    """discover_subagent_sessions() salta el summarize CARO de una sesión
    que el pre-filtro de mtime (sólo os.stat, sin abrir ni parsear el
    transcript) ya puede ver vieja -- mismo criterio que el gate de
    actividad de más abajo, sólo que aplicado ANTES de pagar la lectura.

    Árbol propio (no fixtures.build_tree(), que escribe todo con el mismo
    reloj): dos sesiones de subagentes puros bajo el mismo cwd, una viva
    (mtime recién escrito) y otra vieja (envejecida más allá de la ventana
    con fixtures.age_files())."""

    CWD = "-home-user-proj-perf"
    WINDOW = 300  # ventana pequeña para no depender de ACTIVE_WINDOW_SEC

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.live_dir = os.path.join(self.root, self.CWD, "sess-live",
                                     "subagents")
        self.stale_dir = os.path.join(self.root, self.CWD, "sess-stale",
                                      "subagents")
        self.stale_paths = []
        for session_dir, prefix in ((self.live_dir, "live"),
                                     (self.stale_dir, "stale")):
            for i in (1, 2):
                aid = "%s-%d" % (prefix, i)
                tpath = os.path.join(session_dir, "agent-%s.jsonl" % aid)
                fixtures._w(tpath, _perf_transcript(aid))
                fixtures._wj(os.path.join(session_dir,
                                          "agent-%s.meta.json" % aid),
                             {"agentType": "general-purpose",
                              "description": aid, "toolUseId": "tu-" + aid,
                              "spawnDepth": 0})
                if prefix == "stale":
                    self.stale_paths.append(tpath)
        # sesiones padre vacías (sin tool_results): no afecta a este test
        fixtures._w(os.path.join(self.root, self.CWD, "sess-live.jsonl"), "")
        fixtures._w(os.path.join(self.root, self.CWD, "sess-stale.jsonl"), "")
        # la sesión "stale" queda fuera de la ventana de 300 s
        fixtures.age_files(self.WINDOW + 3600,
                           *[os.path.join(self.stale_dir, n)
                             for n in os.listdir(self.stale_dir)])

    def tearDown(self):
        self.tmp.cleanup()

    def _sessions_here(self, sessions):
        return [s for s in sessions if s["cwd"] == self.CWD]

    def test_unbounded_window_sees_both_sessions(self):
        # con una ventana enorme el pre-filtro nunca dispara: ambas sesiones
        # deben seguir ahí -- confirma que la fixture está bien construida.
        sessions = ws.discover_subagent_sessions(self.root, window_sec=10**9)
        ids = {s["session"] for s in self._sessions_here(sessions)}
        self.assertEqual(ids, {"sess-live", "sess-stale"})

    def test_real_window_drops_only_the_stale_session(self):
        sessions = ws.discover_subagent_sessions(self.root,
                                                  window_sec=self.WINDOW)
        ids = {s["session"] for s in self._sessions_here(sessions)}
        self.assertEqual(ids, {"sess-live"})

    def test_live_session_model_is_identical_with_or_without_the_prefilter(self):
        # MISMO resultado tanto si el pre-filtro pudo aplicarse (ventana real,
        # la sesión stale existe al lado) como si nunca dispara (ventana
        # gigante): la sesión viva no cambia de forma. Esto es la prueba de
        # que el pre-filtro es un early-out, no un cambio de comportamiento.
        unbounded = ws.discover_subagent_sessions(self.root, window_sec=10**9)
        bounded = ws.discover_subagent_sessions(self.root,
                                                 window_sec=self.WINDOW)
        live_unbounded = next(s for s in unbounded if s["session"] == "sess-live")
        live_bounded = next(s for s in bounded if s["session"] == "sess-live")
        self.assertEqual(live_unbounded["agents"], live_bounded["agents"])
        self.assertEqual(live_unbounded["running"], live_bounded["running"])
        self.assertEqual(live_unbounded["done"], live_bounded["done"])
        self.assertEqual(live_unbounded["activity"], live_bounded["activity"])

    def test_stale_session_transcripts_are_never_summarized(self):
        # el punto del pre-filtro: ni un solo agent-*.jsonl de la sesión
        # vieja llega a summarize_agent_transcript() -- se descarta por
        # mtime ANTES del parse caro.
        real = ws.summarize_agent_transcript
        calls = []

        def counting(path, full=False):
            calls.append(path)
            return real(path, full)

        ws.summarize_agent_transcript = counting
        try:
            ws.discover_subagent_sessions(self.root, window_sec=self.WINDOW)
        finally:
            ws.summarize_agent_transcript = real

        for p in self.stale_paths:
            self.assertNotIn(p, calls,
                             "%r se summarizó pese a estar fuera de la "
                             "ventana (pre-filtro de mtime roto)" % p)
        # y la sesión viva sí se sigue leyendo -- si esto fallara también,
        # el test de arriba estaría "pasando" por casualidad (0 llamadas
        # en total, no sólo 0 para la stale)
        self.assertTrue(calls, "ninguna sesión se summarizó -- la viva "
                                "también debería haberlo sido")


class TestFlatAgents(SubagentTreeCase):
    """flat_agents(): unión de discover_active() (workflows vivos) y
    discover_subagent_sessions() (subagentes puros) en una lista PLANA, cada
    entrada etiquetada con su 'kind' y ordenada por actividad de su unidad
    (leída vía live_activity_of, nunca un mtime crudo)."""

    def test_contains_agents_from_both_sources(self):
        flat = ws.flat_agents(self.root)
        kinds = {e["kind"] for e in flat}
        self.assertEqual(kinds, {"workflow", "subagent"})

    def test_workflow_agents_are_present_with_their_unit(self):
        flat = ws.flat_agents(self.root)
        wf_entries = [e for e in flat if e["kind"] == "workflow"]
        # censo de wf_live01: alive1, alive2 (journal) + abroken (transcript
        # en disco sin evento 'started', ver build_tree())
        self.assertEqual({e["agentId"] for e in wf_entries},
                          {"alive1", "alive2", "abroken"})
        self.assertEqual({e["unit"] for e in wf_entries}, {"wf_live01"})

    def test_subagent_agents_are_present_with_their_unit(self):
        flat = ws.flat_agents(self.root)
        sub_entries = [e for e in flat if e["kind"] == "subagent"]
        self.assertEqual({e["agentId"] for e in sub_entries}, {
            fixtures.SUB_DONE_AGENT, fixtures.SUB_RUNNING_AGENT,
            fixtures.SUB_SILENT_AGENT})
        self.assertEqual({e["unit"] for e in sub_entries},
                          {fixtures.SUB_SESSION})

    def test_each_entry_carries_a_readable_state(self):
        flat = ws.flat_agents(self.root)
        for e in flat:
            self.assertIn(e["state"], ("running", "silent", "done"))

    def test_sorted_by_activity_descending(self):
        # build_tree() escribe el run de workflow y la sesión de subagentes en
        # la misma tacada: sin envejecer una de las dos a propósito, las dos
        # unidades comparten la MISMA actividad y el sort por activity queda
        # indistinguible de un sort que sólo mirase el desempate por
        # agentId (ver review de Task 6). Envejecemos aquí, dentro del test
        # -- self.root es un tmp dir propio de este test, no la fixture
        # compartida -- los ficheros del run de workflow (wf_live01) para que
        # su actividad quede GENUINAMENTE por detrás de la de la sesión de
        # subagentes (sess-eee), que no se toca y se queda "recién escrita".
        d = os.path.join(self.root, fixtures.CWD_ENC, "sess-bbb",
                          "subagents", "workflows", "wf_live01")
        wf_files = [os.path.join(d, "journal.jsonl"),
                    os.path.join(d, "agent-alive1.jsonl"),
                    os.path.join(d, "agent-alive2.jsonl"),
                    os.path.join(d, "agent-abroken.jsonl")]
        fixtures.age_files(300, *wf_files)
        # Y los de la sesión de subagentes se igualan entre sí (v0.7.0: el
        # orden dentro de un bloque lo decide el reloj DE CADA AGENTE, no ya
        # el de su unidad, y escribirlos "a la vez" no les da el mismo mtime
        # al microsegundo). Con el empate dentro de cada bloque, el desempate
        # por agentId que este test comprueba abajo vuelve a ser el que manda.
        fixtures.age_files(1, *glob.glob(os.path.join(
            self.root, fixtures.CWD_ENC, fixtures.SUB_SESSION, "subagents",
            "agent-*.jsonl")))

        flat = ws.flat_agents(self.root)
        activities = [ws.live_activity_of(e) for e in flat]
        self.assertEqual(activities, sorted(activities, reverse=True))
        # el sort es genuino, no un empate: hay una diferencia real entre el
        # bloque más nuevo (subagent) y el más viejo (workflow, envejecido)
        self.assertGreater(activities[0], activities[-1])

        # el bloque ENTERO de la sesión de subagentes (más reciente) va antes
        # que el bloque ENTERO del run de workflow (envejecido) -- ninguna
        # entrada se intercala entre fuentes distintas
        kinds_in_order = [e["kind"] for e in flat]
        self.assertEqual(kinds_in_order, ["subagent"] * 3 + ["workflow"] * 3)

        # DENTRO de cada bloque (misma actividad de unidad, un genuino
        # empate) el desempate sigue siendo el agentId, alfabético
        sub_ids = [e["agentId"] for e in flat if e["kind"] == "subagent"]
        self.assertEqual(sub_ids, sorted(sub_ids))
        wf_ids = [e["agentId"] for e in flat if e["kind"] == "workflow"]
        self.assertEqual(wf_ids, sorted(wf_ids))

    def test_activity_is_always_readable_through_the_accessor(self):
        # sólo entran unidades que pasaron el gate de discover_active()/
        # discover_subagent_sessions(), así que su actividad nunca es 0/None.
        flat = ws.flat_agents(self.root)
        for e in flat:
            self.assertGreater(ws.live_activity_of(e), 0.0)

    def test_stable_across_two_consecutive_calls(self):
        f1 = [e["agentId"] for e in ws.flat_agents(self.root)]
        f2 = [e["agentId"] for e in ws.flat_agents(self.root)]
        self.assertEqual(f1, f2)

    def test_done_state_marks_the_finished_workflow_agent(self):
        flat = ws.flat_agents(self.root)
        by_id = {e["agentId"]: e for e in flat if e["kind"] == "workflow"}
        self.assertEqual(by_id["alive1"]["state"], "done")

    def test_done_state_marks_the_finished_subagent(self):
        flat = ws.flat_agents(self.root)
        by_id = {e["agentId"]: e for e in flat if e["kind"] == "subagent"}
        self.assertEqual(by_id[fixtures.SUB_DONE_AGENT]["state"], "done")


class TestFlatAgentsFrom(SubagentTreeCase):
    """flat_agents_from(active_models, sessions) -- el mismo transform que
    flat_agents(root, ...) pero tomando las dos listas ya descubiertas, sin
    volver a tocar disco. Existe para que api_index() reutilice
    discover_active()/discover_subagent_sessions() en vez de dejar que
    flat_agents() los recalcule por dentro (pagando el censo de subagentes
    puros DOS veces por tick del dashboard)."""

    def test_same_output_as_flat_agents_end_to_end(self):
        active = ws.discover_active(self.root)
        sessions = ws.discover_subagent_sessions(self.root)
        via_from = ws.flat_agents_from(active, sessions)
        via_root = ws.flat_agents(self.root)
        self.assertEqual(via_from, via_root)

    def test_flat_agents_delegates_to_flat_agents_from_not_a_second_impl(self):
        # si alguien reintroduce una copia del transform dentro de
        # flat_agents(), este test detecta la divergencia sin depender del
        # árbol: discover_subagent_sessions() nunca se llama DOS veces desde
        # dentro de un único flat_agents(root, ...).
        real = ws.discover_subagent_sessions
        calls = []

        def counting(*a, **kw):
            calls.append((a, kw))
            return real(*a, **kw)

        ws.discover_subagent_sessions = counting
        try:
            ws.flat_agents(self.root)
        finally:
            ws.discover_subagent_sessions = real
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
