"""`--work`: la CUARTA fuente — el trabajo sin commitear en un árbol.

Las tres fuentes que ya cubre el plugin (runs, subagentes, tareas) leen lo que
los agentes ESCRIBEN SOBRE SÍ MISMOS. Esta lee lo que producen: los ficheros
del working tree. Es la fuente que no miente cuando las otras callan — el
`.output` de una tarea terminada se trunca a 0 bytes, así que «vacío y viejo»
y «corriendo en silencio» se ven igual; el trabajo en disco no.

Contrato que fijan estos tests:
  - el veredicto es de la EDAD del fichero más reciente, no del número de
    ficheros: 'clean' (nada tocado), 'working' (alguien escribió hace poco),
    'stalled' (nadie escribe desde hace > idle_warn) y 'unknown' (no se pudo
    preguntar a git, que NO es lo mismo que 'clean' — decir «árbol limpio»
    cuando en realidad no hubo respuesta es justo la mentira que este monitor
    existe para no contar).
  - nunca revienta ni sale con código != 0: los comandos encadenan los tres
    lanzadores de Python con `||` y un exit != 0 re-ejecutaría el script
    entero con el siguiente intérprete.
"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from contextlib import redirect_stdout

import fixtures

ws = fixtures.load_web().ws

GIT = shutil.which("git")


def run_cli(*argv):
    """main() en proceso -> (stdout, exit_code). Igual que en test_agent."""
    buf = io.StringIO()
    old, code = sys.argv, 0
    sys.argv = ["bg-monitor.py"] + list(argv)
    try:
        with redirect_stdout(buf):
            ws.main()
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 0
    finally:
        sys.argv = old
    return buf.getvalue(), code


class TestGitStatusParsing(unittest.TestCase):
    """El formato porcelain=v1 tiene tres trampas: el estado son las DOS
    primeras columnas (con espacios significativos), un rename trae dos rutas
    y una ruta con espacios/no-ASCII viene entrecomillada."""

    def test_status_and_path(self):
        got = ws.parse_git_status_lines([" M src/a.ts", "?? nuevo.md"])
        self.assertEqual([(e["status"], e["path"]) for e in got],
                         [("M", "src/a.ts"), ("??", "nuevo.md")])

    def test_rename_keeps_the_destination(self):
        """`R  viejo -> nuevo`: el fichero que existe en disco (y cuyo mtime
        vamos a mirar) es el DESTINO. Quedarse con el origen daría un mtime
        ausente y un agente vivo parecería muerto."""
        got = ws.parse_git_status_lines(['R  viejo.ts -> src/nuevo.ts'])
        self.assertEqual(got[0]["path"], "src/nuevo.ts")

    def test_quoted_path_is_unquoted(self):
        got = ws.parse_git_status_lines(['?? "con espacio.md"'])
        self.assertEqual(got[0]["path"], "con espacio.md")

    def test_odd_lines_cost_one_line(self):
        """Una línea corta/vacía no puede tumbar el listado entero."""
        got = ws.parse_git_status_lines(["", "M", " M ok.ts"])
        self.assertEqual([e["path"] for e in got], ["ok.ts"])


class TestVerdict(unittest.TestCase):
    """El veredicto es lo único que aporta esta vista sobre un `git status`."""

    def _collect(self, entries, ages, now=1000000.0, idle=120):
        """collect_work() con git y los mtimes simulados."""
        d = tempfile.mkdtemp()
        try:
            paths = []
            for i, e in enumerate(entries):
                p = os.path.join(d, e["path"])
                os.makedirs(os.path.dirname(p), exist_ok=True)
                with open(p, "w", encoding="utf-8") as fh:
                    fh.write("x")
                os.utime(p, (now - ages[i], now - ages[i]))
                paths.append(p)
            with unittest.mock.patch.object(ws, "_git_status_entries",
                                            return_value=entries):
                return ws.collect_work(d, idle_warn=idle, now=now)
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_clean_tree(self):
        with unittest.mock.patch.object(ws, "_git_status_entries",
                                        return_value=[]):
            w = ws.collect_work(tempfile.gettempdir(), now=1000.0)
        self.assertEqual(w["verdict"], "clean")
        self.assertIsNone(w["idleS"])

    def test_recent_write_is_working(self):
        w = self._collect([{"status": "M", "path": "a.ts"}], [5])
        self.assertEqual(w["verdict"], "working")
        self.assertLess(w["idleS"], 120)

    def test_everything_old_is_stalled(self):
        """DOS ficheros, uno tocado hace 10 min y otro hace una hora: manda el
        MÁS RECIENTE (10 min) y aun así está parado."""
        w = self._collect([{"status": "M", "path": "a.ts"},
                           {"status": "??", "path": "b.ts"}], [600, 3600])
        self.assertEqual(w["verdict"], "stalled")
        self.assertAlmostEqual(w["idleS"], 600, delta=2)

    def test_newest_first(self):
        w = self._collect([{"status": "M", "path": "viejo.ts"},
                           {"status": "??", "path": "nuevo.ts"}], [900, 3])
        self.assertEqual([f["path"] for f in w["files"]],
                         ["nuevo.ts", "viejo.ts"])

    def test_deleted_file_has_no_clock(self):
        """Un fichero borrado (status D) no está en disco: mtime None, y ni
        revienta ni cuenta como actividad."""
        with unittest.mock.patch.object(
                ws, "_git_status_entries",
                return_value=[{"status": "D", "path": "se-fue.ts"}]):
            w = ws.collect_work(tempfile.gettempdir(), now=1000.0)
        self.assertIsNone(w["files"][0]["mtime"])
        self.assertEqual(w["verdict"], "unknown")

    def test_git_unavailable_is_unknown_not_clean(self):
        with unittest.mock.patch.object(ws, "_git_status_entries",
                                        return_value=None):
            w = ws.collect_work(tempfile.gettempdir(), now=1000.0)
        self.assertEqual(w["verdict"], "unknown")
        self.assertTrue(w["error"])
        self.assertEqual(w["files"], [])


@unittest.skipUnless(GIT, "git no está en el PATH")
class TestAgainstRealGit(unittest.TestCase):
    """Un repo de verdad: el parser tiene que casar con el git de la máquina,
    no con lo que creemos recordar de su formato."""

    def test_untracked_and_modified(self):
        d = tempfile.mkdtemp()
        try:
            env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull,
                       GIT_CONFIG_SYSTEM=os.devnull)
            run = lambda *a: subprocess.run([GIT] + list(a), cwd=d, env=env,
                                            capture_output=True)
            run("init", "-q")
            run("config", "user.email", "t@t")
            run("config", "user.name", "t")
            with open(os.path.join(d, "commiteado.txt"), "w",
                      encoding="utf-8") as fh:
                fh.write("uno\n")
            run("add", "-A")
            run("commit", "-qm", "base")
            with open(os.path.join(d, "commiteado.txt"), "a",
                      encoding="utf-8") as fh:
                fh.write("dos\n")
            with open(os.path.join(d, "nuevo.txt"), "w",
                      encoding="utf-8") as fh:
                fh.write("x\n")
            w = ws.collect_work(d)
            self.assertIsNone(w["error"])
            self.assertEqual({f["path"] for f in w["files"]},
                             {"commiteado.txt", "nuevo.txt"})
            self.assertEqual(w["verdict"], "working")
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_outside_a_repo_is_an_error_field(self):
        """Fuera de un repo: 'unknown' + error, nunca una excepción."""
        d = tempfile.mkdtemp()
        try:
            w = ws.collect_work(d)
            self.assertEqual(w["verdict"], "unknown")
            self.assertTrue(w["error"])
        finally:
            shutil.rmtree(d, ignore_errors=True)


class TestWorkCli(unittest.TestCase):
    """--work es un MODO del despachador: la misma clase de bug que --agent
    (una flag que no aparece en el `if` de la vista viva se cae en silencio y
    imprime otra vista) tiene aquí su test."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        p = os.path.join(self.dir, "a.ts")
        with open(p, "w", encoding="utf-8") as fh:
            fh.write("x")
        self.entries = [{"status": "M", "path": "a.ts"}]

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_markdown_mode_is_dispatched(self):
        with unittest.mock.patch.object(ws, "_git_status_entries",
                                        return_value=self.entries):
            out, code = run_cli("--markdown", "--work", self.dir)
        self.assertEqual(code, 0)
        self.assertIn("Trabajo sin commitear", out)
        self.assertIn("a.ts", out)
        self.assertNotIn("Workflow activo", out)   # no cae a la vista viva

    def test_text_mode(self):
        with unittest.mock.patch.object(ws, "_git_status_entries",
                                        return_value=self.entries):
            out, code = run_cli("--work", self.dir)
        self.assertEqual(code, 0)
        self.assertIn("a.ts", out)

    def test_json_parity(self):
        with unittest.mock.patch.object(ws, "_git_status_entries",
                                        return_value=self.entries):
            out, code = run_cli("--json", "--work", self.dir)
        self.assertEqual(code, 0)
        d = json.loads(out)
        self.assertEqual(d["kind"], "work")
        self.assertEqual(d["files"][0]["path"], "a.ts")
        self.assertIn(d["verdict"], ("working", "stalled"))

    def test_work_without_a_dir_uses_cwd(self):
        """`--work` a secas mira el directorio actual: es como se usa desde el
        comando, sin argumentos."""
        old = os.getcwd()
        os.chdir(self.dir)
        try:
            with unittest.mock.patch.object(ws, "_git_status_entries",
                                            return_value=self.entries):
                out, code = run_cli("--json", "--work")
        finally:
            os.chdir(old)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["files"][0]["path"], "a.ts")

    def test_error_never_exits_nonzero(self):
        with unittest.mock.patch.object(ws, "_git_status_entries",
                                        return_value=None):
            out, code = run_cli("--markdown", "--work", self.dir)
        self.assertEqual(code, 0)
        self.assertIn("git", out.lower())


if __name__ == "__main__":
    unittest.main()
