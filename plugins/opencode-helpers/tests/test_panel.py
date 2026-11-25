"""El visor y el panel, contra una base inventada y un tmux aparte."""
import importlib.util
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

PLUGIN = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(PLUGIN, "scripts", "oc-panel.py")
sys.dont_write_bytecode = True

SIN_CUPO = {"type": "provider.free-limit", "message": "Free usage limit reached.", "status": 429}


def carga_modulo():
    spec = importlib.util.spec_from_file_location("oc_panel", SCRIPT)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


oc = carga_modulo()


class Base:
    """Lo justo del esquema de opencode 2 que lee el visor."""

    def __init__(self, ruta):
        self.con = sqlite3.connect(ruta)
        self.con.executescript(
            "PRAGMA journal_mode=wal;"
            "CREATE TABLE session_v2 (id text, title text, directory text, parent_id text,"
            " agent text, model text, time_created int, time_updated int, time_busy int,"
            " time_idle int, idle_outcome text);"
            "CREATE TABLE session_message (id text, session_id text, type text, seq int,"
            " time_created int, time_updated int, data text);"
            "CREATE TABLE session_part (message_id text, session_id text, ordinal int, type text,"
            " call_id text, time_created int, time_updated int, data text);")
        self.n = 0

    def sesion(self, sid, titulo, carpeta, hace, padre=None, agente="lector"):
        t = int((time.time() - hace) * 1000)
        self.con.execute("INSERT INTO session_v2 VALUES (?,?,?,?,?,?,?,?,?,NULL,NULL)", (
            sid, titulo, carpeta, padre, agente,
            json.dumps({"id": "hy4-flash-free", "providerID": "opencode"}), t, t, t))
        self.con.commit()

    def mensaje(self, sid, hace, tipo="assistant", **dato):
        self.n += 1
        t = int((time.time() - hace) * 1000)
        mid = "msg%04d" % self.n
        self.con.execute("INSERT INTO session_message VALUES (?,?,?,?,?,?,?)",
                         (mid, sid, tipo, self.n, t, t, json.dumps(dato)))
        self.con.commit()
        return mid

    def parte(self, sid, mid, hace, **dato):
        self.n += 1
        t = int((time.time() - hace) * 1000)
        self.con.execute("INSERT INTO session_part VALUES (?,?,?,?,NULL,?,?,?)",
                         (mid, sid, self.n, dato.get("type"), t, t, json.dumps(dato)))
        self.con.commit()

    def lee(self, sid, mid, hace, ruta, estado="completed"):
        self.parte(sid, mid, hace, type="tool", name="read",
                   state={"status": estado, "input": {"path": ruta}})

    def acaba(self, sid, resultado="succeeded", hace=0):
        self.con.execute("UPDATE session_v2 SET time_idle=?, idle_outcome=? WHERE id=?",
                         (int((time.time() - hace) * 1000), resultado, sid))
        self.con.commit()


class TestTexto(unittest.TestCase):
    def test_un_modelo_no_puede_mandar_sobre_la_terminal(self):
        sucio = "hola\x1b[2J\x1b]0;título\x07 fin\x9b31m"
        limpio = oc.limpia(sucio)
        self.assertNotIn("\x1b", limpio)
        self.assertNotIn("\x07", limpio)
        self.assertNotIn("\x9b", limpio)

    def test_titulo_sin_formatos_de_tmux(self):
        c = {"titulo": "x #(touch /tmp/mal) #{pid}", "modelo": "hy4", "estado": oc.TRABAJANDO,
             "empezo": 0, "senal": 0, "subs": dict.fromkeys(oc.COLOR_TMUX, 0)}
        self.assertNotIn("#", oc.cabecera(c, 60))

    def test_modelo_corto(self):
        self.assertEqual(oc.modelo_corto("hy4-flash-free"), "hy4")
        self.assertEqual(oc.modelo_corto("deepseek-v4.1-flash-free"), "deepseek-v4.1")

    def test_pinta_errores(self):
        linea = oc.pinta_parte({"type": "tool", "name": "read", "state": {
            "status": "error", "input": {"path": "../x"},
            "error": {"type": "permission.rejected", "message": "Permission denied"}}}, "", "", 90)
        self.assertIn("✗ lee ../x: Permission denied", linea[0])
        self.assertIn("sin cupo", oc.pinta_parte({"type": "error", "error": SIN_CUPO}, "", "", 90)[0])


class TestSituacion(unittest.TestCase):
    def test_estados(self):
        ahora = 100000

        def s(ocupada, libre=None, resultado=None):
            return {"time_busy": ocupada, "time_idle": libre, "idle_outcome": resultado}
        casos = (
            (s(1), {}, ahora - 10, True, oc.TRABAJANDO),
            (s(1), {}, ahora - 10, None, oc.TRABAJANDO),
            (s(1), {}, ahora - 500, True, oc.ATASCADO),
            (s(1), {}, ahora - 500, False, oc.CORTADO),
            (s(1, 2, "succeeded"), {}, ahora - 500, False, oc.TERMINADO),
            (s(1, 2, "failed"), SIN_CUPO, ahora, False, oc.SIN_CUPO),
            (s(1, 2, "failed"), {"type": "otro"}, ahora, False, oc.ERROR),
            (s(1, 2, "interrupted"), {}, ahora, False, oc.CORTADO),
            # ocupada otra vez después de un rechazo: sigue
            (s(3, 2, "failed"), SIN_CUPO, ahora - 5, True, oc.TRABAJANDO),
            # sin estrenar, o traída de opencode 1
            (s(None), {}, ahora - 900, None, oc.TERMINADO),
        )
        for sesion, error, senal, vivo, espera in casos:
            self.assertEqual(oc.situacion(sesion, error, senal, vivo, ahora), espera,
                             (sesion, vivo))

    def test_vive(self):
        sesion = {"directory": "/x", "title": "uno", "agent": "lector"}
        a_mano = dict(sesion, agent="build")
        suelto = ("/x", ["opencode", "run", "--standalone", "--title", "uno", "hola"])
        servicio = ("/otra", ["/a/opencode", "serve", "--service"])
        hijo = ("/x", ["opencode", "serve", "--stdio", "--port", "0"])
        self.assertIs(oc.vive(sesion, [suelto]), True)
        self.assertIs(oc.vive(dict(sesion, title="dos"), [suelto]), False)
        self.assertIs(oc.vive(sesion, [servicio]), False)   # un encargo lleva su proceso
        self.assertIsNone(oc.vive(a_mano, [servicio]))      # a mano puede llevarla el servicio
        self.assertIs(oc.vive(a_mano, [hijo]), False)
        self.assertIs(oc.vive(a_mano, [("/x", ["opencode"])]), True)
        self.assertIsNone(oc.vive(sesion, None))


class ConBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        ruta = os.path.join(self.tmp.name, "opencode.db")
        self.base = Base(ruta)
        self.addCleanup(self.base.con.close)
        antes = os.environ.get("OPENCODE_DB")
        os.environ["OPENCODE_DB"] = ruta
        self.addCleanup(lambda: os.environ.pop("OPENCODE_DB") if antes is None
                        else os.environ.__setitem__("OPENCODE_DB", antes))

    def lista(self, procesos=()):
        real, oc.procesos_opencode = oc.procesos_opencode, lambda: list(procesos)
        con = oc.abre()
        try:
            return {c["id"]: c for c in oc.conversaciones(con)}
        finally:
            con.close()
            oc.procesos_opencode = real


class TestConversaciones(ConBase):
    def test_subayudantes_cuentan_como_señal(self):
        self.base.sesion("ses_P", "principal", "/x", 900)
        m = self.base.mensaje("ses_P", 890)
        self.base.parte("ses_P", m, 880, type="text", text="reparto")
        self.base.sesion("ses_H", "hija", "/x", 870, padre="ses_P")
        self.base.lee("ses_H", self.base.mensaje("ses_H", 860), 5, "a.py")
        cs = self.lista([("/x", ["opencode", "run"])])
        self.assertEqual(set(cs), {"ses_P"})
        self.assertEqual(cs["ses_P"]["estado"], oc.TRABAJANDO)
        self.assertEqual(cs["ses_P"]["subs"][oc.TRABAJANDO], 1)
        self.assertEqual(cs["ses_P"]["modelo"], "hy4")
        self.assertEqual(self.lista()["ses_P"]["estado"], oc.CORTADO)

    def test_sin_cupo(self):
        self.base.sesion("ses_S", "rechazada", "/x", 20)
        self.base.mensaje("ses_S", 10, finish="error", error=SIN_CUPO, time={"completed": 1})
        self.base.mensaje("ses_S", 9, tipo="idle", outcome="failed", error=SIN_CUPO)
        self.base.acaba("ses_S", "failed", 9)
        c = self.lista()["ses_S"]
        self.assertEqual(c["estado"], oc.SIN_CUPO)
        self.assertIsNone(c["vuelve"])

    def test_sin_cupo_dice_cuando_vuelve(self):
        self.base.sesion("ses_S", "rechazada", "/x", 20)
        self.base.mensaje("ses_S", 9, tipo="idle", outcome="failed",
                          error=dict(SIN_CUPO, retryAfterMs=3600000))
        self.base.acaba("ses_S", "failed", 9)
        c = self.lista()["ses_S"]
        self.assertAlmostEqual(c["vuelve"], time.time() + 3591, delta=3)
        self.assertIn("SIN CUPO hasta las " + time.strftime(
            "%H:%M", time.localtime(c["vuelve"])), oc.cabecera(c, time.time()))

    def test_las_pruebas_de_modelos_no_salen(self):
        vacia = os.path.realpath(os.path.join(oc.BASE, ".vacia"))
        self.base.sesion("ses_V", "prueba", vacia, 5)
        self.assertEqual(self.lista(), {})

    def test_lo_acabado_se_va_al_rato(self):
        self.base.sesion("ses_T", "acabada", "/x", 2000)
        self.base.parte("ses_T", self.base.mensaje("ses_T", 1900), 100, type="text", text="fin")
        self.base.con.execute("UPDATE session_message SET time_updated=time_created")
        self.base.acaba("ses_T", hace=100)
        ahora = time.time()
        c = self.lista()["ses_T"]
        self.assertEqual(c["estado"], oc.TERMINADO)
        self.assertTrue(oc.a_la_vista(c, ahora))
        self.assertFalse(oc.a_la_vista(c, ahora + oc.CERRAR_TRAS))

    def test_partes(self):
        self.base.sesion("ses_A", "a", "/x", 60)
        hecho = self.base.mensaje("ses_A", 50, time={"completed": 1})
        self.base.lee("ses_A", hecho, 49, "a.py")
        abierto = self.base.mensaje("ses_A", 10)
        self.base.lee("ses_A", abierto, 9, "b.py")
        self.base.parte("ses_A", abierto, 5, type="text", text="a medio escr")
        viejo = self.base.mensaje("ses_A", 70, time={"completed": 1}, content=[
            {"type": "text", "text": "de opencode 1"}], error=SIN_CUPO)
        con = oc.abre()
        try:
            filas, hechos = oc.partes(con, ["ses_A"])
            self.assertEqual(hechos, {hecho, viejo})
            vistas = [(f[4].get("type"), f[5]) for f in filas]
            self.assertEqual(vistas, [("text", True), ("error", True), ("tool", True),
                                      ("tool", True), ("text", False)])
            self.assertEqual(len(oc.partes(con, ["ses_A"], hechos)[0]), 2)
        finally:
            con.close()


@unittest.skipUnless(shutil.which("tmux"), "sin tmux")
class TestPanel(ConBase):
    def setUp(self):
        super().setUp()
        self.socket = "oc-prueba-%d" % os.getpid()
        self.env = dict(os.environ, OC_SOCKET=self.socket, OC_HOME=self.tmp.name)
        self.addCleanup(subprocess.run, ["tmux", "-L", self.socket, "kill-server"],
                        stderr=subprocess.DEVNULL)

    def tmux(self, *args):
        r = subprocess.run(["tmux", "-L", self.socket] + list(args), stdout=subprocess.PIPE)
        return r.stdout.decode()

    def divisiones(self):
        salida = self.tmux("list-panes", "-s", "-t", "oc", "-F", "#{pane_id} #{@oc_id}")
        return {l.split()[1]: l.split()[0] for l in salida.splitlines() if len(l.split()) == 2}

    def hasta(self, condicion, segundos=15):
        fin = time.time() + segundos
        while time.time() < fin:
            if condicion():
                return True
            time.sleep(0.3)
        return False

    def test_una_division_por_conversacion_y_un_solo_panel(self):
        for _ in range(2):  # dos sesiones de Claude que lo aseguran a la vez
            subprocess.run([sys.executable, "-B", SCRIPT, "asegurar"], env=self.env, check=True,
                           stdout=subprocess.DEVNULL)
        self.assertEqual(self.tmux("list-windows", "-t", "oc", "-F", "#{window_name}").split(),
                         ["resumen"])
        for n in range(8):  # más de las que caben en una ventana
            sid = "ses_%d" % n
            self.base.sesion(sid, "encargo %d" % n, "/x", 20)
            m = self.base.mensaje(sid, 10, time={"completed": 1})
            self.base.lee(sid, m, 5, "/x/fichero%d.py" % n)
            self.base.acaba(sid)
        self.assertTrue(self.hasta(lambda: len(self.divisiones()) == 8), self.divisiones())
        ventanas = self.tmux("list-windows", "-t", "oc", "-F", "#{window_name} #{window_panes}")
        self.assertIn("encargos 6", ventanas)
        self.assertIn("encargos-2 2", ventanas)
        pane = self.divisiones()["ses_3"]
        self.assertTrue(self.hasta(lambda: "lee fichero3.py" in self.tmux(
            "capture-pane", "-p", "-t", pane)), self.tmux("capture-pane", "-p", "-t", pane))
        self.assertIn("encargo 3 · hy4", self.tmux("display-message", "-p", "-t", pane,
                                                   "#{pane_title}"))
        # cerrar una división a mano no tumba nada: vuelve a salir sola
        self.tmux("kill-pane", "-t", pane)
        self.assertTrue(self.hasta(lambda: self.divisiones().get("ses_3") not in (None, pane)))
        # y las viejas se retiran
        for tabla in ("session_part", "session_message"):
            self.base.con.execute("UPDATE %s SET time_updated=time_updated-700000" % tabla)
        self.base.con.execute("UPDATE session_v2 SET time_created=time_created-700000")
        self.base.con.commit()
        self.assertTrue(self.hasta(lambda: not self.divisiones()), self.divisiones())
        self.assertIn("resumen", self.tmux("list-windows", "-t", "oc", "-F", "#{window_name}"))


if __name__ == "__main__":
    unittest.main()
