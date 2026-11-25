"""El analizador de modelos, con un catálogo inventado y un modelo falso."""
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest

AQUI = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(AQUI)
sys.path.insert(0, AQUI)
sys.dont_write_bytecode = True
from servidor_falso import ServidorFalso, paso_cupo, paso_mudo, paso_texto  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "oc_modelos", os.path.join(PLUGIN, "scripts", "oc-modelos.py"))
om = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(om)


def ficha(contexto, entrada=0, salida=0, estado=None, herramientas=True):
    f = {"cost": {"input": entrada, "output": salida},
         "limit": {"context": contexto, "output": 65536}, "tool_call": herramientas,
         "release_date": "2026-11-16"}
    return dict(f, status=estado) if estado else f


class TestCatalogo(unittest.TestCase):
    def test_elige_gratuitos_activos_y_grandes(self):
        dev = {"opencode": {"models": {
            "hy4-flash-free": ficha(1048576), "tidepool-alpha-free": ficha(1048576),
            "beam-free": ficha(1048576), "pequeno-free": ficha(200000),
            "de-pago": ficha(2000000, 1, 2), "retirado-free": ficha(1048576, estado="deprecated"),
            "nuevo-free": ficha(2000000), "ya-no-se-ofrece-free": ficha(2000000)}}}
        nombres = "\x1b[0m" + "".join("opencode/%s\n" % n for n in dev["opencode"]["models"]
                                      if n != "ya-no-se-ofrece-free") + "opencode/sin-ficha\n"
        fichas = om.lee_catalogo(nombres, dev)
        self.assertEqual(len(fichas), 8)
        elegidos = om.elige(fichas, om.MINIMO)
        # primero quien no guarda; lo que no se sabe va antes que quien dice que entrena
        self.assertEqual([m["modelo"] for m in elegidos], [
            "opencode/hy4-flash-free", "opencode/beam-free", "opencode/nuevo-free",
            "opencode/tidepool-alpha-free"])
        self.assertEqual(elegidos[2]["datos_texto"], "sin dato")
        self.assertEqual(len(om.elige(fichas, 0)), 5)

    def test_sin_fichas_no_rompe(self):
        fichas = om.lee_catalogo("opencode/hy4-flash-free\n", {})
        self.assertEqual([f["id"] for f in fichas], ["hy4-flash-free"])
        self.assertEqual(om.elige(fichas, 0), [])  # sin precio no se da por gratuito


@unittest.skipUnless(shutil.which("opencode"), "sin opencode")
class TestPrueba(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        raiz = os.path.realpath(self.tmp.name)
        antes = (om.oc.CONFIG, om.oc.BASE, dict(os.environ))
        om.oc.BASE = os.path.join(raiz, "base")
        om.oc.CONFIG = os.path.join(raiz, "opencode.json")
        os.environ.update(("XDG_%s_HOME" % c, os.path.join(raiz, "xdg", c.lower()))
                          for c in ("CONFIG", "DATA", "STATE", "CACHE"))

        def deshaz():
            om.oc.CONFIG, om.oc.BASE = antes[:2]
            os.environ.clear()
            os.environ.update(antes[2])
        self.addCleanup(deshaz)

    def prueba(self, paso, espera=30):
        falso = ServidorFalso([paso])
        self.addCleanup(falso.cierra)
        with open(os.path.join(PLUGIN, "config", "opencode.json"), encoding="utf-8") as f:
            config = json.load(f)
        config["provider"] = falso.proveedor()
        config.pop("mcp")
        with open(om.oc.CONFIG, "w", encoding="utf-8") as f:
            json.dump(config, f)
        m = om.prueba({"modelo": "falso/falso"}, espera)
        return m["responde"], falso

    def test_responde_y_no_sale_nada(self):
        estado, falso = self.prueba(paso_texto("ok"))
        self.assertEqual(estado, "RESPONDE")
        todo = json.dumps(falso.peticiones, ensure_ascii=False)
        self.assertNotIn("Reglas Globales", todo)
        self.assertEqual(falso.herramientas(), ["glob", "grep", "read", "skill"])

    def test_sin_cupo(self):
        self.assertEqual(self.prueba(paso_cupo())[0], "SIN CUPO")

    def test_mudo(self):
        self.assertEqual(self.prueba(paso_mudo(60), espera=6)[0], "MUDO")


if __name__ == "__main__":
    unittest.main()
