"""La caché de lecturas de disco: rápida, nunca rancia, acotada y thread-safe.

El dashboard se repinta cada 2 s y /api/index re-parseaba, en CADA petición,
el transcript entero de cada agente de cada run vivo (6,6 MB medidos en el
árbol real) más los journals finales (2 MB). La TranscriptCache de la web no
cubría nada de eso: sólo la usa /api/run/<id>/agent/<id>.

La caché vive en el INSPECTOR porque el parser caro es suyo y la web lo alcanza
siempre por dentro (discover_active -> _live_model -> _live_agent_detail): no
hay dónde interceptarlo desde fuera. Lo que se fija aquí es que eso no se pagó
con datos rancios (los tests de crecimiento y de mtime), ni con una fuga en un
proceso que vive días (el tope LRU), ni con una carrera en un
ThreadingHTTPServer (el test de hilos).
"""
import json
import os
import tempfile
import threading
import time
import unittest

import fixtures

web = fixtures.load_web()
ws = web.ws


def _touch(path, text):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def _append(path, text):
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(text)


class TestFileCache(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = os.path.join(self.tmp.name, "a.txt")
        _touch(self.p, "uno\n")
        self.calls = 0

    def tearDown(self):
        self.tmp.cleanup()

    def read(self, path=None):
        self.calls += 1
        with open(path or self.p, encoding="utf-8") as fh:
            return {"text": fh.read()}

    def test_the_same_bytes_are_read_once(self):
        c = ws.FileCache(8)
        a = c.get(self.p, "v", self.read)
        self.assertIs(a, c.get(self.p, "v", self.read))
        self.assertEqual(self.calls, 1)
        self.assertEqual(c.stats()["hits"], 1)

    def test_a_file_that_grows_is_read_again(self):
        """El requisito que prohíbe cachear «por N segundos»: un transcript
        vivo crece cada pocos segundos y el monitor tiene que verlo."""
        c = ws.FileCache(8)
        self.assertEqual(c.get(self.p, "v", self.read)["text"], "uno\n")
        _append(self.p, "dos\n")
        self.assertEqual(c.get(self.p, "v", self.read)["text"], "uno\ndos\n")
        self.assertEqual(self.calls, 2)

    def test_a_rewrite_of_the_same_size_is_caught_by_the_mtime(self):
        """Mismo tamaño, contenido distinto: el sello lleva mtime_ns además
        del tamaño, así que tampoco cuela."""
        c = ws.FileCache(8)
        c.get(self.p, "v", self.read)
        time.sleep(0.01)
        _touch(self.p, "DOS\n")
        self.assertEqual(c.get(self.p, "v", self.read)["text"], "DOS\n")

    def test_variants_of_the_same_file_do_not_collide(self):
        c = ws.FileCache(8)
        a = c.get(self.p, ("x", True), self.read)
        b = c.get(self.p, ("x", False), self.read)
        self.assertIsNot(a, b)
        self.assertIs(a, c.get(self.p, ("x", True), self.read))

    def test_a_file_written_while_being_read_is_not_stored(self):
        """Si el fichero cambia MIENTRAS lo parseamos, lo leído no es ni lo de
        antes ni lo de después: guardarlo dejaría una lectura a medias sellada
        como definitiva hasta la siguiente escritura."""
        c = ws.FileCache(8)

        def racing():
            data = self.read()
            _append(self.p, "mientras\n")     # el escritor gana la carrera
            return data

        c.get(self.p, "v", racing)
        self.assertEqual(c.stats()["entries"], 0)
        self.assertEqual(c.get(self.p, "v", self.read)["text"],
                         "uno\nmientras\n")

    def test_the_lru_is_bounded(self):
        """Un proceso que vive días no puede acumular una entrada por cada
        agente que haya existido nunca."""
        c = ws.FileCache(2)
        paths = []
        for i in range(3):
            p = os.path.join(self.tmp.name, "f%d.txt" % i)
            _touch(p, "x%d" % i)
            paths.append(p)
            c.get(p, "v", lambda p=p: self.read(p))
        self.assertEqual(c.stats()["entries"], 2)
        before = self.calls
        c.get(paths[0], "v", lambda: self.read(paths[0]))   # el desalojado
        self.assertEqual(self.calls, before + 1)
        c.get(paths[2], "v", lambda: self.read(paths[2]))   # éste sigue dentro
        self.assertEqual(self.calls, before + 1)

    def test_the_lru_evicts_the_least_recently_USED_not_the_oldest(self):
        c = ws.FileCache(2)
        ps = []
        for i in range(3):
            p = os.path.join(self.tmp.name, "g%d.txt" % i)
            _touch(p, "y%d" % i)
            ps.append(p)
        c.get(ps[0], "v", lambda: self.read(ps[0]))
        c.get(ps[1], "v", lambda: self.read(ps[1]))
        c.get(ps[0], "v", lambda: self.read(ps[0]))   # ps[0] vuelve a usarse
        c.get(ps[2], "v", lambda: self.read(ps[2]))   # desaloja a ps[1]
        before = self.calls
        c.get(ps[0], "v", lambda: self.read(ps[0]))
        self.assertEqual(self.calls, before)          # sigue cacheado

    def test_an_unstampable_path_falls_back_to_the_producer(self):
        """Una ruta con un NUL sube «embedded null character» desde os.stat,
        que es ValueError y NO OSError. Sin sello no se cachea: se produce y
        ya. (En la web, dejar subir esa excepción mataba el hilo del handler y
        el cliente se quedaba sin respuesta.)"""
        c = ws.FileCache(8)
        out = c.get("x\x00y", "v", lambda: {"ok": True})
        self.assertEqual(out, {"ok": True})
        self.assertEqual(c.stats()["entries"], 0)
        out2 = c.get(os.path.join(self.tmp.name, "no-existe"), "v",
                     lambda: {"ok": 2})
        self.assertEqual(out2, {"ok": 2})

    def test_clear_empties_it(self):
        c = ws.FileCache(8)
        c.get(self.p, "v", self.read)
        c.clear()
        self.assertEqual(c.stats(), {"entries": 0, "maxsize": 8,
                                     "hits": 0, "misses": 0})

    def test_concurrent_readers_never_crash_and_agree(self):
        """El servidor es ThreadingHTTPServer: varios hilos pueden pedir el
        mismo fichero a la vez. El parseo va FUERA del lock a propósito (dos
        hilos pueden parsear lo mismo: trabajo desperdiciado, nunca
        corrupción) para no serializar el servidor detrás de una lectura."""
        c = ws.FileCache(4)
        paths = []
        for i in range(4):
            p = os.path.join(self.tmp.name, "t%d.txt" % i)
            _touch(p, "contenido %d" % i)
            paths.append(p)
        errors, seen = [], []
        lock = threading.Lock()

        def worker(n):
            try:
                for i in range(40):
                    p = paths[(n + i) % len(paths)]
                    got = c.get(p, "v", lambda p=p: self.read(p))
                    with lock:
                        seen.append((p, got["text"]))
            except Exception as exc:                     # noqa: BLE001
                errors.append(exc)

        ths = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
        for t in ths:
            t.start()
        for t in ths:
            t.join()
        self.assertEqual(errors, [])
        for p, text in seen:
            self.assertEqual(text, "contenido %s" % p[-5])
        self.assertLessEqual(c.stats()["entries"], 4)


class TestTranscriptSummaryCache(unittest.TestCase):
    """El parser caro del inspector, que es el que paga el dashboard."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = fixtures.build_tree(self.tmp.name)
        self.live = os.path.join(self.root, "-home-user-proj", "sess-bbb",
                                 "subagents", "workflows", "wf_live01")
        self.t = os.path.join(self.live, "agent-alive1.jsonl")
        ws.TRANSCRIPT_CACHE.clear()
        ws.JSON_CACHE.clear()

    def tearDown(self):
        ws.TRANSCRIPT_CACHE.clear()
        ws.JSON_CACHE.clear()
        self.tmp.cleanup()

    def test_two_summaries_of_an_untouched_transcript_are_one_read(self):
        a = ws.summarize_agent_transcript(self.t)
        self.assertIs(a, ws.summarize_agent_transcript(self.t))
        self.assertEqual(ws.TRANSCRIPT_CACHE.stats()["hits"], 1)

    def test_a_growing_transcript_is_reparsed(self):
        n = len(ws.summarize_agent_transcript(self.t)["tools"])
        _append(self.t, fixtures.jl(
            {"type": "assistant", "agentId": "alive1",
             "message": {"usage": {"output_tokens": 5},
                         "content": [{"type": "tool_use", "id": "tz",
                                      "name": "Bash",
                                      "input": {"command": "ls"}}]},
             "timestamp": "2026-07-23T10:00:30.000Z"}))
        tools = ws.summarize_agent_transcript(self.t)["tools"]
        self.assertEqual(len(tools), n + 1)
        self.assertEqual(tools[-1][0], "Bash")

    def test_a_missing_transcript_is_still_None(self):
        self.assertIsNone(ws.summarize_agent_transcript(
            os.path.join(self.live, "agent-nope.jsonl")))
        self.assertIsNone(ws.summarize_agent_transcript(None))

    def test_a_corrupt_transcript_still_reports_its_error(self):
        summ = ws.summarize_agent_transcript(
            os.path.join(self.live, "agent-abroken.jsonl"))
        self.assertIsInstance(summ, dict)

    def test_journals_are_cached_but_a_rewrite_wins(self):
        p = os.path.join(self.root, "-home-user-proj", "sess-aaa",
                         "workflows", "wf_final01.json")
        a = ws.read_json_retry(p)
        self.assertIs(a, ws.read_json_retry(p))
        obj = dict(a)
        obj["workflowName"] = "otro-nombre"
        time.sleep(0.01)
        with open(p, "w", encoding="utf-8") as fh:
            json.dump(obj, fh)
        self.assertEqual(ws.read_json_retry(p)["workflowName"], "otro-nombre")


class TestIndexDoesNotReparseEveryTick(unittest.TestCase):
    """La medida que motiva todo esto, en pequeño: el dashboard pide
    /api/index cada 2 s y no puede releer lo que no ha cambiado."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = fixtures.build_tree(self.tmp.name)
        # tmp_root propio, VACÍO y aislado (tarea 14): api_index() ahora
        # también censa tareas background. Sin esto, tmp_root=None hace que
        # discover_bg_tasks() autodetecte el /tmp/claude-* REAL de la máquina
        # que corre los tests -- y con tareas reales de verdad en marcha, su
        # 'lastActivityS' cambia entre dos llamadas (segundos de reloj real),
        # rompiendo la comparación byte-a-byte de este test de abajo incluso
        # sin ningún bug de caché. Un tmp_root vacío da 'tasks': [] siempre.
        self.tmproot = tempfile.TemporaryDirectory()
        self.live = os.path.join(self.root, "-home-user-proj", "sess-bbb",
                                 "subagents", "workflows", "wf_live01")
        ws.TRANSCRIPT_CACHE.clear()
        ws.JSON_CACHE.clear()
        self.parses = []
        self.real = ws._summarize_agent_transcript

        def counting(path, full=False):
            self.parses.append(path)
            return self.real(path, full)

        ws._summarize_agent_transcript = counting

    def tearDown(self):
        ws._summarize_agent_transcript = self.real
        ws.TRANSCRIPT_CACHE.clear()
        ws.JSON_CACHE.clear()
        self.tmp.cleanup()
        self.tmproot.cleanup()

    def index(self):
        return web.api_index(self.root, ws.ACTIVE_WINDOW_SEC,
                             tmp_root=self.tmproot.name)

    def test_the_second_tick_parses_nothing(self):
        first = self.index()
        self.assertTrue(self.parses)                 # el primero sí lee
        n = len(self.parses)
        second = self.index()
        self.assertEqual(len(self.parses), n)        # el segundo, cero
        self.assertEqual(first, second)              # y dice lo mismo

    def test_only_the_transcript_that_grew_is_reparsed(self):
        self.index()
        self.parses.clear()
        t = os.path.join(self.live, "agent-alive2.jsonl")
        _append(t, fixtures.jl(
            {"type": "assistant", "agentId": "alive2",
             "message": {"usage": {"output_tokens": 9},
                         "content": [{"type": "tool_use", "id": "tq",
                                      "name": "Write",
                                      "input": {"file_path": "/z.py"}}]},
             "timestamp": "2026-07-23T10:00:40.000Z"}))
        idx = self.index()
        self.assertEqual(self.parses, [t])
        live = [a for a in idx["active"] if a["runId"] == "wf_live01"][0]
        self.assertTrue(live["agents"])

    def test_the_agent_view_sees_the_growth_too(self):
        """La otra caché (parse_transcript_full, en la web) sobre el mismo
        fichero: mismo contrato, y ahora también acotada."""
        a = web.api_agent(self.root, ws.ACTIVE_WINDOW_SEC, "wf_live01",
                          "alive1")
        n = len(a["events"])
        _append(os.path.join(self.live, "agent-alive1.jsonl"), fixtures.jl(
            {"type": "assistant", "agentId": "alive1",
             "message": {"usage": {"output_tokens": 4},
                         "content": [{"type": "text", "text": "y otra cosa"}]},
             "timestamp": "2026-07-23T10:00:50.000Z"}))
        b = web.api_agent(self.root, ws.ACTIVE_WINDOW_SEC, "wf_live01",
                          "alive1")
        self.assertEqual(len(b["events"]), n + 1)
        self.assertEqual(b["events"][-1]["text"], "y otra cosa")


class TestApiIndexDoesNotDoubleDiscoverSubagents(unittest.TestCase):
    """api_index() calculaba discover_subagent_sessions() DOS veces por
    tick: una vez directa (para 'subs') y otra vez dentro de
    flat_agents(root, ...) (para 'flat'), que internamente vuelve a
    descubrir. Se cuenta cuántas veces se llama a
    ws.discover_subagent_sessions() durante UNA sola api_index(): debe ser
    exactamente 1."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = fixtures.build_tree(self.tmp.name)
        self.tmproot = tempfile.TemporaryDirectory()
        self.real = ws.discover_subagent_sessions
        self.calls = []

        def counting(*a, **kw):
            self.calls.append((a, kw))
            return self.real(*a, **kw)

        ws.discover_subagent_sessions = counting

    def tearDown(self):
        ws.discover_subagent_sessions = self.real
        self.tmp.cleanup()
        self.tmproot.cleanup()

    def test_index_calls_it_exactly_once(self):
        web.api_index(self.root, ws.ACTIVE_WINDOW_SEC,
                      tmp_root=self.tmproot.name)
        self.assertEqual(len(self.calls), 1)


if __name__ == "__main__":
    unittest.main()
