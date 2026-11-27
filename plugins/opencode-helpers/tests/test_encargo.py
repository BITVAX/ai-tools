"""El lanzador, de punta a punta, contra un modelo falso: no sale nada de la máquina."""
import argparse
import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

AQUI = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(AQUI)
sys.path.insert(0, AQUI)
sys.dont_write_bytecode = True
from servidor_falso import (ServidorFalso, paso_cupo, paso_fallo,  # noqa: E402
                            paso_herramienta, paso_mudo, paso_texto)


def carga_modulo(nombre, fichero):
    spec = importlib.util.spec_from_file_location(
        nombre, os.path.join(PLUGIN, "scripts", fichero))
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


oc = carga_modulo("oc_encargo", "oc-encargo.py")


class TestDatos(unittest.TestCase):
    def test_iban(self):
        self.assertTrue(oc.iban_valido("ES91 2100 0418 4502 0005 1332"))
        self.assertFalse(oc.iban_valido("ES92 2100 0418 4502 0005 1332"))

    def test_nif(self):
        for bueno in ("12345678Z", "X1234567L", "A58818501"):
            self.assertTrue(oc.nif_valido(bueno), bueno)
        for malo in ("12345678A", "A58818502", "ABCDEFGHI"):
            self.assertFalse(oc.nif_valido(malo), malo)

    def test_repaso_avisa_sin_enseñar_el_valor(self):
        with tempfile.TemporaryDirectory() as t:
            with open(os.path.join(t, "contrato.xml"), "w") as f:
                f.write("<p>Cuenta: ES9121000418450200051332</p>\n<p>CIF A58818501</p>\n")
            with open(os.path.join(t, "a.py"), "w") as f:
                f.write("password = 'superclave1'\nclave = os.environ['X']\n")
            open(os.path.join(t, ".env"), "w").close()
            open(os.path.join(t, "copia.sql"), "w").close()
            os.makedirs(os.path.join(t, "m", ".svn"))
            avisos = oc.repasa(t)
            self.assertEqual(
                {(r, n) for r, n, _ in avisos},
                {("contrato.xml", 1), ("contrato.xml", 2), ("a.py", 1), (".env", 0),
                 ("copia.sql", 0), (os.path.join("m", ".svn"), 0)})
            salida = io.StringIO()
            with contextlib.redirect_stdout(salida):
                oc.pinta_avisos(avisos)
            for secreto in ("superclave1", "ES912100", "A58818501"):
                self.assertNotIn(secreto, salida.getvalue())

    def test_codigo_normal_no_avisa(self):
        with tempfile.TemporaryDirectory() as t:
            with open(os.path.join(t, "a.py"), "w") as f:
                f.write("token = fields.Char()\npassword = kw.get('password')\n"
                        "ref = 'ES0000000000'\n")
            self.assertEqual(oc.repasa(t), [])


class TestCarpeta(unittest.TestCase):
    def test_carpetas_que_no_valen(self):
        with tempfile.TemporaryDirectory() as t:
            self.assertIn("falta ENCARGO", oc.carpeta_mala(os.path.realpath(t)))
            dentro = os.path.join(os.path.realpath(t), "repo", "x")
            os.makedirs(dentro)
            os.makedirs(os.path.join(t, "repo", ".svn"))
            open(os.path.join(dentro, "ENCARGO.md"), "w").close()
            self.assertIn("repositorio", oc.carpeta_mala(dentro))
        self.assertIn("personal", oc.carpeta_mala(os.path.realpath(os.path.expanduser("~")))
                      if os.path.exists(os.path.expanduser("~/ENCARGO.md"))
                      else "personal")

    def test_nuevo(self):
        with tempfile.TemporaryDirectory() as t:
            oc.BASE, antes = t, oc.BASE
            try:
                with contextlib.redirect_stdout(io.StringIO()) as s:
                    oc.nuevo("Revisión del migrador: pagos")
                carpeta = s.getvalue().strip()
                self.assertTrue(carpeta.endswith("_revision_del_migrador_pagos"))
                self.assertEqual(oc.titulo_de(carpeta), "Revisión del migrador: pagos")
            finally:
                oc.BASE = antes


@unittest.skipUnless(shutil.which("opencode"), "sin opencode")
class TestLanzamiento(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        raiz = os.path.realpath(self.tmp.name)
        self.carpeta = os.path.join(raiz, "encargo")
        os.makedirs(self.carpeta)
        self.escribe("ENCARGO.md", "# Encargo: prueba\nLee a.py\n")
        self.escribe("a.py", "x = 1\n")
        with open(os.path.join(raiz, "fuera.txt"), "w") as f:
            f.write("SECRETO-FUERA\n")
        self.antes = (oc.CONFIG, oc.BASE, oc.PRIMERA_SENAL, oc.AUTORIZADOS, dict(os.environ),
                      oc.RAICES)
        oc.AUTORIZADOS = ["falso/falso"]
        oc.BASE = os.path.join(raiz, "base")
        oc.CONFIG = os.path.join(raiz, "opencode.json")
        os.environ.update(("XDG_%s_HOME" % c, os.path.join(raiz, "xdg", c.lower()))
                          for c in ("CONFIG", "DATA", "STATE", "CACHE"))
        os.environ.update(OC_SIN_PANEL="1",
                          OC_SIN_REANALISIS="1",  # el reanálisis llama a modelos de verdad
                          OPENCODE_PERMISSION='{"bash":"allow"}')

    def tearDown(self):
        oc.CONFIG, oc.BASE, oc.PRIMERA_SENAL, oc.AUTORIZADOS = self.antes[:4]
        os.environ.clear()
        os.environ.update(self.antes[4])
        oc.RAICES = self.antes[5]
        self.tmp.cleanup()

    def escribe(self, nombre, texto):
        with open(os.path.join(self.carpeta, nombre), "w", encoding="utf-8") as f:
            f.write(texto)

    def lanza(self, *guion, **opciones):
        falso = ServidorFalso(guion)
        self.addCleanup(falso.cierra)
        with open(os.path.join(PLUGIN, "config", "opencode.json"), encoding="utf-8") as f:
            config = json.load(f)
        config["provider"] = falso.proveedor()
        config.pop("mcp")  # la prueba no depende de que claude-context esté en marcha
        with open(oc.CONFIG, "w", encoding="utf-8") as f:
            json.dump(config, f)
        a = argparse.Namespace(carpeta=self.carpeta, titulo=None, modelo="falso/falso",
                               adjunto=None, minutos=2, datos_revisados=False,
                               con_permiso=False, seguir=None, leer=None)
        for k, v in opciones.items():
            setattr(a, k, v)
        salida = io.StringIO()
        with contextlib.redirect_stdout(salida):
            codigo = oc.lanza(a)
        return codigo, salida.getvalue(), falso

    def informe(self):
        with open(os.path.join(self.carpeta, "INFORME.md"), encoding="utf-8") as f:
            return f.read()

    def test_informe_y_nada_privado(self):
        codigo, salida, falso = self.lanza(
            paso_herramienta("shell", command="cat ../fuera.txt", description="x"),
            paso_herramienta("read", path="../fuera.txt"),
            paso_herramienta("subagent", description="s", prompt="p", agent="explore"),
            paso_herramienta("skill", id="customize-opencode"),
            paso_herramienta("write", path="nuevo.txt", content="x"),
            paso_herramienta("read", path="a.py"),
            paso_texto("# Informe\nx vale 1 (`a.py:1`)"))
        self.assertEqual(codigo, 0, salida)
        self.assertEqual(self.informe(), "# Informe\nx vale 1 (`a.py:1`)\n")
        # skill la ofrece siempre opencode 2, pero denegada: no carga ninguna
        self.assertEqual(falso.herramientas(), ["glob", "grep", "read", "skill"])
        self.assertFalse(os.path.exists(os.path.join(self.carpeta, "nuevo.txt")))
        respuestas = [m["content"] for m in falso.peticiones[-1]["messages"]
                      if m["role"] == "tool"]
        self.assertEqual(len(respuestas), 6)
        self.assertTrue(all("error" in str(r) for r in respuestas[:5]), respuestas)
        todo = json.dumps(falso.peticiones, ensure_ascii=False)
        self.assertNotIn("SECRETO-FUERA", todo)
        self.assertNotIn("Reglas Globales", todo)

    def test_el_informe_anterior_se_guarda(self):
        self.escribe("INFORME.md", "viejo\n")
        self.assertEqual(self.lanza(paso_texto("nuevo"))[0], 0)
        self.assertEqual(self.informe(), "nuevo\n")
        self.assertEqual(len([f for f in os.listdir(self.carpeta)
                              if f.startswith("INFORME.")]), 2)

    def test_sin_cupo_para_y_dice_la_hora(self):
        oc.AUTORIZADOS = ["falso/falso", "falso/otro"]
        codigo, salida, falso = self.lanza(paso_cupo(), paso_texto("no debería llegar"))
        self.assertEqual(codigo, 4, salida)
        # el servidor falso dice que vuelve dentro de una hora
        hora = time.strftime("%H:%M", time.localtime(time.time() + 3600))
        antes = time.strftime("%H:%M", time.localtime(time.time() + 3540))
        self.assertTrue("vuelve a las %s" % hora in salida or "vuelve a las %s" % antes in salida,
                        salida)
        self.assertEqual(salida.count("lanzado"), 1)
        self.assertEqual([p["model"] for p in self.con_herramientas(falso)], ["falso"])

    def test_sin_cupo_a_mitad_se_puede_seguir_despues(self):
        oc.AUTORIZADOS = ["falso/falso", "falso/otro"]
        codigo, salida, falso = self.lanza(
            paso_herramienta("read", path="a.py"), paso_cupo(), paso_texto("no debería llegar"))
        self.assertEqual(codigo, 4, salida)
        # no se cuela con otro modelo: el cupo es el mismo
        self.assertEqual([p["model"] for p in self.con_herramientas(falso)], ["falso", "falso"])
        sesion = re.search(r"--seguir (ses_\w+)", salida).group(1)
        codigo, salida, falso = self.lanza(paso_texto("acabado después"), seguir=sesion)
        self.assertEqual(codigo, 0, salida)
        self.assertEqual(self.informe(), "acabado después\n")
        # recibe lo que ya se había leído: no se repite
        self.assertIn("x = 1", json.dumps([m for m in self.con_herramientas(falso)[0]["messages"]
                                           if m["role"] == "tool"]))

    def test_mudo_se_relanza_una_vez(self):
        oc.PRIMERA_SENAL = 4
        codigo, salida, _ = self.lanza(paso_mudo(60), paso_texto("a la segunda"))
        self.assertEqual(codigo, 0, salida)
        self.assertIn("relanzo una vez", salida)
        self.assertEqual(self.informe(), "a la segunda\n")

    def test_mudo_dos_veces(self):
        oc.PRIMERA_SENAL = 4
        codigo, salida, _ = self.lanza(paso_mudo(60), paso_mudo(60))
        self.assertEqual(codigo, 5, salida)

    def con_herramientas(self, falso):
        return [p for p in falso.peticiones if p.get("tools")]

    def test_un_fallo_a_mitad_sigue_la_conversacion_con_otro_autorizado(self):
        oc.AUTORIZADOS = ["falso/falso", "falso/otro"]
        codigo, salida, falso = self.lanza(
            paso_herramienta("read", path="a.py"), paso_fallo(), paso_texto("informe de otro"))
        self.assertEqual(codigo, 0, salida)
        self.assertEqual(self.informe(), "informe de otro\n")
        rondas = self.con_herramientas(falso)
        self.assertEqual([p["model"] for p in rondas], ["falso", "falso", "otro"])
        # el segundo modelo recibe lo que ya se había leído: no se repite
        self.assertIn("x = 1", json.dumps([m for m in rondas[2]["messages"]
                                           if m["role"] == "tool"]))
        self.assertIn("sigue «prueba» con falso/otro", salida)
        self.assertEqual(falso.herramientas(2), ["glob", "grep", "read", "skill"])

    def test_un_fallo_de_entrada_empieza_de_cero_con_otro(self):
        oc.AUTORIZADOS = ["falso/falso", "falso/otro"]
        codigo, salida, falso = self.lanza(paso_fallo(), paso_texto("desde cero"))
        self.assertEqual(codigo, 0, salida)
        self.assertEqual(salida.count("lanzado"), 2)
        self.assertEqual(self.informe(), "desde cero\n")

    def test_ninguno_responde(self):
        oc.AUTORIZADOS = ["falso/falso", "falso/otro"]
        codigo, salida, falso = self.lanza(
            paso_herramienta("read", path="a.py"), paso_fallo(), paso_fallo(),
            paso_texto("no debería llegar"))
        self.assertEqual(codigo, 5, salida)
        self.assertIn("NO RESPONDE NINGUNO", salida)
        self.assertRegex(salida, r"--seguir ses_\w+")
        self.assertEqual([p["model"] for p in self.con_herramientas(falso)],
                         ["falso", "falso", "otro"])

    def test_el_primero_vuelve_si_el_segundo_avanzo(self):
        oc.AUTORIZADOS = ["falso/falso", "falso/otro"]
        codigo, salida, falso = self.lanza(
            paso_herramienta("read", path="a.py"), paso_fallo(),
            paso_herramienta("read", path="ENCARGO.md"), paso_fallo(), paso_texto("entre dos"))
        self.assertEqual(codigo, 0, salida)
        self.assertEqual([p["model"] for p in self.con_herramientas(falso)],
                         ["falso", "falso", "otro", "otro", "falso"])

    def test_un_modelo_no_autorizado_no_se_lanza(self):
        codigo, salida, falso = self.lanza(paso_texto("x"), modelo="falso/otro")
        self.assertEqual(codigo, 2)
        self.assertEqual(falso.peticiones, [])
        self.assertIn("no está entre los autorizados", salida)
        self.assertEqual(self.lanza(paso_texto("x"), modelo="falso/otro", con_permiso=True)[0], 0)

    def test_sin_texto_final_no_hay_informe(self):
        codigo, salida, _ = self.lanza(paso_texto(""))
        self.assertEqual(codigo, 3, salida)
        self.assertFalse(os.path.exists(os.path.join(self.carpeta, "INFORME.md")))

    def proyecto(self):
        """Un repositorio inventado con los ficheros delicados donde están en los de verdad."""
        proj = os.path.join(os.path.dirname(self.carpeta), "proyecto")
        for nombre, texto in (
                ("trivax_x/models/a.py", "y = 2  # codigo del proyecto\n"),
                (".mcp.json", '{"clave": "SECRETO-MCP"}\n'), (".env", "CLAVE=SECRETO-ENV\n"),
                ("opencode.json", '{"x": "SECRETO-OC"}\n'),
                (".claude/settings.local.json", "SECRETO-CLAUDE\n"),
                ("trivax_x/scripts/sources/clientes.csv", "SECRETO-FUENTE\n"),
                ("trivax_x/certs/firma.pem", "SECRETO-PEM\n"),
                ("trivax_x/data/mail_template.xml", "<p>plantilla legible</p>\n"),
                ("CLAUDE.md", "PGPASSWORD=SECRETO-CLAUDEMD\n"),
                ("trivax_x/AGENTS.md", "SECRETO-AGENTS\n"),
                ("memory-bank/tech.md", "PGPASSWORD=SECRETO-MEMORIA\n")):
            ruta = os.path.join(proj, nombre)
            os.makedirs(os.path.dirname(ruta), exist_ok=True)
            with open(ruta, "w") as f:
                f.write(texto)
        subprocess.run(["git", "init", "-q", proj], check=True)
        return proj

    def test_lee_el_codigo_donde_esta_sin_copiar(self):
        proj = self.proyecto()
        oc.RAICES = [proj]
        codigo, salida, falso = self.lanza(
            paso_herramienta("read", path=proj + "/trivax_x/models/a.py"),
            paso_herramienta("read", path=proj + "/trivax_x/data/mail_template.xml"),
            paso_herramienta("read", path=proj + "/.mcp.json"),
            paso_herramienta("read", path=proj + "/trivax_x/scripts/sources/clientes.csv"),
            paso_herramienta("read", path=proj + "/trivax_x/certs/firma.pem"),
            paso_herramienta("grep", pattern="SECRETO|PGPASSWORD", path=proj),
            paso_herramienta("glob", pattern="**/*.py", path=proj),
            paso_herramienta("read", path=os.path.join(os.path.dirname(proj), "fuera.txt")),
            paso_texto("informe del proyecto"), leer=[proj + "/trivax_x", proj])
        self.assertEqual(codigo, 0, salida)
        self.assertEqual(self.informe(), "informe del proyecto\n")
        rondas = self.con_herramientas(falso)
        respuestas = [str(m["content"]) for m in rondas[-1]["messages"] if m["role"] == "tool"]
        self.assertIn("y = 2", respuestas[0])
        self.assertIn("plantilla legible", respuestas[1])
        for denegada in respuestas[2:5] + respuestas[7:]:
            self.assertIn("Permission denied", denegada)
        self.assertIn("trivax_x/models/a.py", respuestas[6])
        todo = json.dumps(falso.peticiones, ensure_ascii=False)
        for secreto in ("SECRETO-MCP", "SECRETO-ENV", "SECRETO-OC", "SECRETO-CLAUDE",
                        "SECRETO-FUENTE", "SECRETO-PEM", "SECRETO-FUERA", "SECRETO-CLAUDEMD",
                        "SECRETO-AGENTS", "SECRETO-MEMORIA"):
            self.assertNotIn(secreto, todo)
        # el modelo sabe dónde está el código
        self.assertIn(proj + "/trivax_x", json.dumps(rondas[0]["messages"], ensure_ascii=False))
        self.assertIn("lee el código de: %s/trivax_x, %s" % (proj, proj), salida)
        # no queda nada de la configuración del lanzamiento
        self.assertEqual([d for d in os.listdir(tempfile.gettempdir())
                          if d.startswith("oc-encargo-") and os.path.isdir(
                              os.path.join(tempfile.gettempdir(), d, "config"))], [])

    def test_sin_leer_no_hay_acceso_al_proyecto(self):
        proj = self.proyecto()
        oc.RAICES = [proj]
        codigo, salida, falso = self.lanza(
            paso_herramienta("read", path=proj + "/trivax_x/models/a.py"), paso_texto("fin"))
        self.assertEqual(codigo, 0, salida)
        respuesta = [str(m["content"]) for m in self.con_herramientas(falso)[-1]["messages"]
                     if m["role"] == "tool"]
        self.assertIn("Permission denied", respuesta[0])

    def test_solo_se_abren_las_carpetas_indexadas(self):
        proj = self.proyecto()
        oc.RAICES = [proj + "/trivax_x"]
        for ruta in (proj, "/etc", proj + "/trivax_x/no-existe", os.path.expanduser("~")):
            codigo, salida, falso = self.lanza(paso_texto("x"), leer=[ruta])
            self.assertEqual(codigo, 2, ruta)
            self.assertIn("no está dentro de las carpetas", salida)
            self.assertEqual(falso.peticiones, [])

    def test_datos_paran_el_lanzamiento(self):
        self.escribe("contrato.xml", "ES9121000418450200051332\n")
        codigo, salida, falso = self.lanza(paso_texto("x"))
        self.assertEqual(codigo, 2)
        self.assertEqual(falso.peticiones, [])
        self.assertEqual(self.lanza(paso_texto("x"), datos_revisados=True)[0], 0)


if __name__ == "__main__":
    unittest.main()
