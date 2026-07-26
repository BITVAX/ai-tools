"""Los journals son UTF-8 aunque el proceso no lo sea.

El CLI escribe emojis y flechas (✅ ▶ → 🎯) en logs y resultados. Si una lectura
no fija encoding="utf-8", en Windows open() usa cp1252 y un solo emoji lanza
UnicodeDecodeError; como es subclase de ValueError, read_json_retry lo tragaba,
agotaba los reintentos y devolvía __error__, con lo que is_journal() descartaba
el journal EN SILENCIO y el run desaparecía del histórico.

Sólo se veía en el monitor web: los comandos lanzan el inspector con
`py -X utf8`, pero el servidor de --ensure arrancaba sin ese flag. En el árbol
real del usuario eran 5 de 16 runs, invisibles en la web y visibles en el CLI.
"""
import ast
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
WS_PATH = os.path.join(_HERE, "..", "scripts", "workflow-status.py")
WEB_PATH = os.path.join(_HERE, "..", "scripts", "workflow-web.py")

# Emoji y flecha reales de los journals del CLI. Ninguno existe en cp1252, así
# que cualquiera de los dos basta para reventar una lectura mal codificada.
EMOJI = "✅ hecho → \U0001f3af"


def _tree(root):
    """Árbol mínimo con UN journal final que contiene caracteres no-cp1252."""
    d = os.path.join(root, "-proj", "sess", "workflows")
    os.makedirs(d)
    with open(os.path.join(d, "wf_emoji01.json"), "w", encoding="utf-8") as fh:
        json.dump({"runId": "wf_emoji01", "workflowName": "con-emoji",
                   "status": "completed", "startTime": 1785000000000,
                   "durationMs": 1000, "agentCount": 1, "totalTokens": 10,
                   "totalToolCalls": 1, "phases": [], "logs": [EMOJI],
                   "workflowProgress": [], "result": {"ok": EMOJI}},
                  fh, ensure_ascii=False)
    return root


def _run_without_utf8(snippet, root):
    """Ejecuta snippet en un intérprete SIN modo UTF-8 y devuelve su stdout.

    PYTHONUTF8=0 desactiva el modo UTF-8 en Windows; LC_ALL=C hace lo propio en
    Linux/macOS, donde la locale por defecto suele ser UTF-8 y el fallo no se
    reproduciría. Así el test es efectivo en las tres plataformas.
    """
    env = dict(os.environ)
    env["PYTHONUTF8"] = "0"
    env["LC_ALL"] = "C"
    env["PYTHONCOERCECLOCALE"] = "0"
    env.pop("PYTHONIOENCODING", None)
    proc = subprocess.run([sys.executable, "-c", snippet, root],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          env=env, timeout=60)
    return proc


class TestJournalsSeLeenSinModoUtf8(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = _tree(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_discover_encuentra_un_journal_con_emoji(self):
        """EL test del bug: sin el encoding explícito, discover() devuelve 0."""
        snippet = (
            "import importlib.util,sys,locale\n"
            "spec=importlib.util.spec_from_file_location('ws',%r)\n"
            "m=importlib.util.module_from_spec(spec)\n"
            "spec.loader.exec_module(m)\n"
            "print(locale.getpreferredencoding(False))\n"
            "print(len(m.discover(sys.argv[1])))\n" % os.path.abspath(WS_PATH))
        proc = _run_without_utf8(snippet, self.root)
        out = proc.stdout.decode("utf-8", "replace").split()
        self.assertEqual(proc.returncode, 0,
                         proc.stderr.decode("utf-8", "replace"))
        # out[0] es la codificación del hijo — informativa, no se afirma nada
        # sobre ella: en un Linux con locale UTF-8 el bug no se reproduce y el
        # test sigue siendo válido (comprueba que NO se pierde el journal).
        self.assertEqual(out[-1], "1",
                         "discover() perdió el journal con emoji leyéndolo en "
                         "%s: falta encoding='utf-8' en alguna lectura" % out[0])

    def test_read_json_retry_devuelve_el_contenido_intacto(self):
        """No basta con no petar: el emoji tiene que llegar entero."""
        snippet = (
            "import importlib.util,sys,os,json\n"
            "spec=importlib.util.spec_from_file_location('ws',%r)\n"
            "m=importlib.util.module_from_spec(spec)\n"
            "spec.loader.exec_module(m)\n"
            "p=os.path.join(sys.argv[1],'-proj','sess','workflows',"
            "'wf_emoji01.json')\n"
            "o=m.read_json_retry(p)\n"
            "print(json.dumps({'err':'__error__' in o,"
            "'log':o.get('logs',[None])[0]}))\n" % os.path.abspath(WS_PATH))
        proc = _run_without_utf8(snippet, self.root)
        self.assertEqual(proc.returncode, 0,
                         proc.stderr.decode("utf-8", "replace"))
        got = json.loads(proc.stdout.decode("utf-8").strip().splitlines()[-1])
        self.assertFalse(got["err"], "read_json_retry devolvió __error__")
        self.assertEqual(got["log"], EMOJI)


class TestContratoDeLecturas(unittest.TestCase):
    """Guardas de contrato: baratas y atrapan la regresión en el sitio exacto."""

    def test_ningun_open_de_texto_sin_encoding(self):
        """Recorre el AST, no el texto: un open() citado en un docstring o en
        un comentario no es una llamada, y buscarlo con grep daba un falso
        positivo justo en el docstring que documenta este mismo bug."""
        for path in (WS_PATH, WEB_PATH):
            with open(path, "r", encoding="utf-8") as fh:
                tree = ast.parse(fh.read(), filename=path)
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                if not (isinstance(node.func, ast.Name)
                        and node.func.id == "open"):
                    continue
                modo = ""
                if len(node.args) > 1 and isinstance(node.args[1], ast.Constant):
                    modo = str(node.args[1].value)
                if "b" in modo:          # binario: encoding no aplica
                    continue
                kwargs = {k.arg for k in node.keywords}
                self.assertIn(
                    "encoding", kwargs,
                    "%s:%d abre un fichero de texto sin encoding explícito: en "
                    "Windows usaría cp1252 y perdería los journals con emoji"
                    % (os.path.basename(path), node.lineno))

    def test_ensure_arranca_el_servidor_en_modo_utf8(self):
        """El servidor detached debe heredar el -X utf8 que usan los comandos."""
        spec = importlib.util.spec_from_file_location("web", WEB_PATH)
        web = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(web)
        with open(WEB_PATH, "r", encoding="utf-8") as fh:
            src = fh.read()
        m = re.search(r"cmd\s*=\s*\[sys\.executable[^\]]*\]", src, re.S)
        self.assertIsNotNone(m, "no encuentro el cmd de --ensure")
        self.assertIn('"-X", "utf8"', m.group(0).replace("'", '"'),
                      "--ensure lanza el servidor sin -X utf8: arrancaría con "
                      "la codificación local y volvería a perder journals")


if __name__ == "__main__":
    unittest.main()
