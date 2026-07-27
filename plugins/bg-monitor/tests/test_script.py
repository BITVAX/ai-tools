"""Tests de GET /api/run/<id>/script — el .js persistido de un workflow.

El endpoint vive aparte de /api/run/<id> porque ese se refresca cada 2 s y no
puede cargar con decenas de KB de fuente. Y tiene una regla propia: que un run
NO conservara su script es lo NORMAL (en el árbol real sólo la mitad lo
tienen), así que eso se responde 200 con el motivo en un campo, no 404. El 404
queda para lo único que de verdad no existe: un runId desconocido.

Todo corre contra un árbol sintético en un temporal y un servidor en puerto
efímero — nunca los journals reales del usuario ni su puerto 8378.
"""
import builtins
import json
import os
import tempfile
import unittest
import urllib.error
import urllib.request

import fixtures


class ScriptTestCase(unittest.TestCase):
    """Base: árbol con wf_final02 (terminado CON .js), wf_final01 (terminado
    SIN .js) y wf_live01 (vivo CON .js) + servidor efímero por test."""

    def setUp(self):
        self.web = fixtures.load_web()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = fixtures.build_tree_with_scripts(self.tmp.name)
        self.srv, self.base = fixtures.start_server(self.web, self.root)

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()

    def raw(self, path, headers=None):
        """(status, headers, body) sin que un 4xx aborte el test."""
        req = urllib.request.Request(self.base + path, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, dict(r.headers), r.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers), exc.read().decode("utf-8")

    def script(self, run_id, expect=200):
        st, _h, body = self.raw("/api/run/%s/script" % run_id)
        self.assertEqual(st, expect, body)
        return json.loads(body)

    def put_script(self, session, name, text):
        """Escribe (o sobrescribe) un .js en workflows/scripts/ de una sesión."""
        p = fixtures.script_path(self.root, session, name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        return p


class TestFinalRunWithScript(ScriptTestCase):
    """Run terminado que sí conservó su .js."""

    def test_serves_the_persisted_js(self):
        d = self.script("wf_final02")
        self.assertIsNone(d["error"])
        self.assertTrue(d["path"].endswith(fixtures.FINAL_SCRIPT_NAME),
                        d["path"])
        self.assertEqual(d["source"], fixtures.FINAL_SCRIPT_JS)
        self.assertFalse(d["truncated"])
        self.assertEqual(d["bytes"], os.path.getsize(d["path"]))
        self.assertEqual(d["runId"], "wf_final02")
        self.assertEqual(d["name"], "review-changes-2")
        self.assertTrue(d["hasName"])
        self.assertTrue(d["hasScript"])

    def test_utf8_round_trip_is_exact(self):
        # acentos, flecha y emoji: el .js viaja dentro de un JSON y tiene que
        # llegar carácter a carácter (bytes en disco > caracteres del texto)
        d = self.script("wf_final02")
        for frag in ("Revisión", "DIMENSIÓN", "→", "🔍", "${hallazgos.length}"):
            self.assertIn(frag, d["source"], frag)
        self.assertGreater(d["bytes"], len(d["source"]))

    def test_it_is_the_script_payload_not_the_run_payload(self):
        # la ruta /script se resuelve ANTES que el /api/run/<id> genérico
        d = self.script("wf_final02")
        self.assertNotIn("agents", d)
        self.assertNotIn("phases", d)

    def test_the_polled_run_payload_stays_light(self):
        # el motivo de que esto sea un endpoint aparte: /api/run se pide cada
        # 2 s y no lleva ni la fuente ni la ruta del script
        for rid in ("wf_final02", "wf_final01", "wf_live01"):
            run = fixtures.get_json(self.base, "/api/run/" + rid)
            for k in ("source", "path", "bytes", "truncated"):
                self.assertNotIn(k, run, "%s en /api/run/%s" % (k, rid))

    def test_json_headers(self):
        st, h, _b = self.raw("/api/run/wf_final02/script")
        self.assertEqual(st, 200)
        self.assertIn("application/json", h.get("Content-Type", ""))
        self.assertEqual(h.get("Cache-Control"), "no-store")


class TestRunWithoutScript(ScriptTestCase):
    """Run terminado cuya sesión no persistió el .js: 200 y el porqué."""

    def test_missing_script_is_a_field_not_a_404(self):
        st, _h, body = self.raw("/api/run/wf_final01/script")
        self.assertEqual(st, 200, body)
        d = json.loads(body)
        self.assertIsNone(d["source"])
        self.assertIsNone(d["path"])
        self.assertIsNone(d["bytes"])
        self.assertFalse(d["truncated"])
        self.assertFalse(d["hasScript"])
        self.assertIn("no conservó", d["error"])
        self.assertIn("wf_final01", d["error"])
        self.assertIn("workflows/scripts", d["error"])

    def test_the_run_is_still_identified(self):
        # sin script, pero el journal final sí tiene nombre: no se degrada.
        # Es EL caso que demuestra que hasName no es hasScript.
        d = self.script("wf_final01")
        self.assertEqual(d["runId"], "wf_final01")
        self.assertEqual(d["name"], "review-changes")
        self.assertTrue(d["hasName"])
        self.assertFalse(d["hasScript"])


class TestLiveRun(ScriptTestCase):
    """Run en marcha: el script se busca en su sesión VIVA."""

    def stale_session(self):
        return os.path.join(self.root, "-home-user-proj", "sess-ccc")

    def test_script_comes_from_the_live_session(self):
        # wf_live01 está vivo en sess-bbb (con .js) y además arrastra un
        # journal final OBSOLETO en sess-ccc (sin scripts/): si el endpoint
        # resolviera por el journal final, aquí no habría fuente
        self.assertFalse(os.path.isdir(
            os.path.join(self.stale_session(), "workflows", "scripts")))
        d = self.script("wf_live01")
        self.assertIsNone(d["error"])
        self.assertIn("live-audit", d["source"])
        self.assertIn(os.path.join("sess-bbb", "workflows", "scripts"),
                      d["path"])
        self.assertTrue(d["path"].endswith("wf-x-wf_live01.js"), d["path"])
        self.assertEqual(d["name"], "live-audit")
        self.assertTrue(d["hasName"])

    def test_live_run_without_script_degrades_without_inventing(self):
        os.remove(fixtures.script_path(self.root, "sess-bbb",
                                       "wf-x-wf_live01.js"))
        d = self.script("wf_live01")          # 200, no 404
        self.assertIsNone(d["source"])
        self.assertIn("no conservó", d["error"])
        # sin .js un run vivo tampoco tiene nombre: se pinta el uid, marcado
        self.assertEqual(d["name"], "wf_live01")
        self.assertFalse(d["hasName"])


class TestUnknownRun(ScriptTestCase):
    """El 404 se reserva para lo que de verdad no existe."""

    def test_404_with_json_body(self):
        st, h, body = self.raw("/api/run/wf_nope/script")
        self.assertEqual(st, 404)
        self.assertIn("application/json", h.get("Content-Type", ""))
        self.assertIn("run desconocido", json.loads(body)["error"])

    def test_no_path_traversal_through_the_run_id(self):
        # el runId sólo se usa tras casar con un run real del disco
        for bad in ("../../wf_final02", "..\\..\\wf_final02", "*"):
            self.assertIsNone(
                self.web.api_script(self.root, self.web.ws.ACTIVE_WINDOW_SEC,
                                    bad), bad)


class TestClipping(ScriptTestCase):
    """MAX_SCRIPT: recorte con aviso, y el límite exacto no se recorta."""

    def test_over_the_limit_is_clipped_and_flagged(self):
        size = self.web.MAX_SCRIPT + 1000
        p = self.put_script("sess-ddd", fixtures.FINAL_SCRIPT_NAME, "x" * size)
        d = self.script("wf_final02")
        self.assertTrue(d["truncated"])
        self.assertEqual(len(d["source"]), self.web.MAX_SCRIPT)
        self.assertEqual(d["bytes"], size)          # el tamaño REAL en disco
        self.assertEqual(d["bytes"], os.path.getsize(p))
        self.assertIsNone(d["error"])               # recortar no es un error

    def test_exactly_at_the_limit_is_served_whole(self):
        self.put_script("sess-ddd", fixtures.FINAL_SCRIPT_NAME,
                        "y" * self.web.MAX_SCRIPT)
        d = self.script("wf_final02")
        self.assertFalse(d["truncated"])
        self.assertEqual(len(d["source"]), self.web.MAX_SCRIPT)

    def test_empty_file_is_not_the_same_as_no_script(self):
        # "existe y está vacío" != "esta sesión no lo guardó"
        self.put_script("sess-ddd", fixtures.FINAL_SCRIPT_NAME, "")
        d = self.script("wf_final02")
        self.assertEqual(d["source"], "")
        self.assertIsNotNone(d["path"])
        self.assertEqual(d["bytes"], 0)
        self.assertIsNone(d["error"])


class TestNeverCrashes(ScriptTestCase):
    """Datos raros -> campo 'error', nunca una excepción ni un 500."""

    def test_invalid_utf8_is_replaced_not_fatal(self):
        p = fixtures.script_path(self.root, "sess-ddd",
                                 fixtures.FINAL_SCRIPT_NAME)
        with open(p, "wb") as fh:                   # latin-1 crudo
            fh.write(b"const a = 'caf\xe9'\n")
        d = self.script("wf_final02")
        self.assertIsNone(d["error"])
        self.assertIn("�", d["source"])
        self.assertTrue(d["source"].startswith("const a = 'caf"))

    def test_a_decode_error_is_a_field_not_a_dropped_connection(self):
        """UnicodeDecodeError ES un ValueError, así que capturar sólo OSError
        dejaba la promesa 'nunca lanza' colgando de que el open llevara
        errors='replace'. Quitando ese kwarg, la excepción sube por el handler
        y el cliente se queda sin respuesta. Aquí se fuerza el fallo del decode
        sin tocar el código: el .js falla al abrirse, nada más."""
        p = fixtures.script_path(self.root, "sess-ddd",
                                 fixtures.FINAL_SCRIPT_NAME)
        real_open = builtins.open

        def boom(file, *a, **kw):
            if isinstance(file, str) and file.endswith(".js"):
                raise UnicodeDecodeError("utf-8", b"\xe9", 0, 1,
                                         "invalid start byte")
            return real_open(file, *a, **kw)

        builtins.open = boom
        try:
            src, size, trunc, err = self.web._read_script(p)
            d = self.script("wf_final02")       # y por HTTP: 200, no un corte
        finally:
            builtins.open = real_open
        self.assertIsNone(src)
        self.assertEqual(size, os.path.getsize(p))   # el tamaño sí se supo
        self.assertFalse(trunc)
        self.assertIn("invalid start byte", err)
        self.assertIsNone(d["source"])
        self.assertIn("invalid start byte", d["error"])
        self.assertTrue(d["hasScript"])         # existir, existe: no se pudo leer

    def test_read_script_on_a_path_with_a_null_byte(self):
        # otro ValueError real ('stat: embedded null character in path'), éste
        # antes incluso del open: el except del getsize también lo tapa
        src, size, trunc, err = self.web._read_script("x\x00y.js")
        self.assertIsNone(src)
        self.assertIsNone(size)
        self.assertFalse(trunc)
        self.assertIn("null", err)

    def test_read_script_on_a_missing_path(self):
        src, size, trunc, err = self.web._read_script(
            os.path.join(self.root, "no-existe.js"))
        self.assertIsNone(src)
        self.assertIsNone(size)
        self.assertFalse(trunc)
        self.assertTrue(err)

    def test_read_script_on_a_directory(self):
        src, _size, trunc, err = self.web._read_script(self.root)
        self.assertIsNone(src)
        self.assertFalse(trunc)
        self.assertTrue(err)

    def test_script_deleted_between_the_glob_and_the_read(self):
        # carrera real: el .js desaparece mientras se sirve -> error, no 500
        real = self.web.ws.script_path_of
        p = fixtures.script_path(self.root, "sess-ddd",
                                 fixtures.FINAL_SCRIPT_NAME)

        def racing(session, run_id):
            path = real(session, run_id)
            if path and os.path.exists(path):
                os.remove(path)
            return path

        self.web.ws.script_path_of = racing
        try:
            d = self.script("wf_final02")
        finally:
            self.web.ws.script_path_of = real
        self.assertIsNone(d["source"])
        self.assertIsNotNone(d["path"])             # sí sabemos cuál era
        self.assertTrue(d["error"])


class TestDeterministicPick(ScriptTestCase):
    """Varios .js casan con el mismo runId: siempre el mismo, sin sorpresas."""

    def test_first_in_alphabetical_order_and_stable(self):
        self.put_script("sess-ddd", "aaa-wf_final02.js", "// primero\n")
        first = self.script("wf_final02")
        self.assertEqual(os.path.basename(first["path"]),
                         "aaa-wf_final02.js")
        self.assertEqual(self.script("wf_final02")["path"], first["path"])


class TestHostCheck(ScriptTestCase):
    """El endpoint enseña rutas absolutas y código fuente: mismo cortafuegos
    anti DNS-rebinding que el resto de la API."""

    def test_foreign_host_rejected(self):
        st, _h, _b = self.raw("/api/run/wf_final02/script",
                              {"Host": "evil.example.com"})
        self.assertEqual(st, 403)


if __name__ == "__main__":
    unittest.main()
