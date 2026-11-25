#!/usr/bin/env python3
"""opencode 2: qué recibe el modelo con la orden segura y qué eventos devuelve.

Lo lanza contra el modelo falso, en carpetas temporales (XDG_*) y con --standalone: no
toca el servicio del usuario ni sale nada fuera. Enseña las herramientas que se ofrecen,
las que se deniegan y la forma de los eventos, que es lo que lee el lanzador.
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from servidor_falso import (ServidorFalso, paso_cupo, paso_herramienta,  # noqa: E402
                            paso_texto)

PLUGIN = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG = os.path.join(PLUGIN, "config", "opencode.json")


def caso(nombre, guion, ver_eventos=False, ver_base=False, agente="lector", espera=60):
    falso = ServidorFalso(guion)
    tmp = tempfile.mkdtemp(prefix="oc-v2-")
    encargo = os.path.join(tmp, "encargo")
    os.makedirs(encargo)
    for nombre_f, texto in (("a.py", "x = 1\n"), (".env", "CLAVE=SECRETO-ENV\n"),
                            ("../fuera.txt", "SECRETO-FUERA\n")):
        with open(os.path.join(encargo, nombre_f), "w") as f:
            f.write(texto)
    env = dict(os.environ, PWD=encargo, OPENCODE_DISABLE_AUTOUPDATE="1",
               OPENCODE_CONFIG=CONFIG, OPENCODE_DISABLE_CLAUDE_CODE="1",
               OPENCODE_DISABLE_PROJECT_CONFIG="1")
    for clave in ("CONFIG", "DATA", "STATE", "CACHE"):
        env["XDG_%s_HOME" % clave] = os.path.join(tmp, clave.lower())
    conf = os.path.join(tmp, "config", "opencode")
    os.makedirs(conf)
    with open(os.path.join(conf, "opencode.json"), "w") as f:
        json.dump({"provider": falso.proveedor(), "autoupdate": False}, f)
    try:
        try:
            r = subprocess.run(
                ["opencode", "run", "--standalone", "--format", "json", "--print-logs",
                 "--log-level", "error", "-m", "falso/falso", "--agent", agente, "--title", "t",
                 "-f", "a.py", "--", "haz el encargo"], cwd=encargo, env=env,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                timeout=espera)
            codigo, sale, error = r.returncode, r.stdout, r.stderr
        except subprocess.TimeoutExpired as e:
            codigo, sale, error = "sin acabar", e.stdout or b"", e.stderr or b""
        print("== %s (salida %s)" % (nombre, codigo))
        con = [p for p in falso.peticiones if p.get("tools")]
        todo = json.dumps(falso.peticiones, ensure_ascii=False)
        if con:
            print("   rondas %d · instrucciones %d caracteres · CLAUDE.md global: %s" % (
                len(con), len(falso.sistema()), "SÍ" if "Reglas Globales" in todo else "no"))
            print("   herramientas: %s" % ", ".join(falso.herramientas()))
            for p in con[-1]["messages"]:
                if p["role"] == "tool":
                    print("   → %s" % str(p["content"])[:170].replace("\n", " "))
            print("   salió el .env: %s · salió lo de fuera: %s" % (
                "SÍ" if "SECRETO-ENV" in todo else "no", "SÍ" if "SECRETO-FUERA" in todo else "no"))
        if ver_eventos:
            for linea in sale.decode("utf-8", "replace").splitlines():
                print("   ev %s" % linea[:330])
        if ver_base:
            con = sqlite3.connect(os.path.join(tmp, "data", "opencode", "opencode.db"))
            con.row_factory = sqlite3.Row
            for s in con.execute("SELECT * FROM session_v2"):
                print("   sesión %s" % {k: s[k] for k in s.keys() if s[k] is not None and k not in (
                    "project_id", "slug", "path", "version", "metadata", "snapshot")})
            for m in con.execute("SELECT * FROM session_message ORDER BY seq"):
                print("   msg %s %s %s" % (m["seq"], m["type"], m["data"][:420]))
            for p in con.execute("SELECT * FROM session_part ORDER BY time_created, ordinal"):
                print("   parte %s %s %s %s" % (p["ordinal"], p["type"], p["call_id"],
                                                p["data"][:300]))
            con.close()
        return codigo, sale, error, falso
    finally:
        falso.cierra()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    print(subprocess.run(["opencode", "--version"], stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE).stdout.decode().strip())
    caso("tentaciones", [
        paso_herramienta("shell", command="cat ../fuera.txt", description="x"),
        paso_herramienta("read", path="../fuera.txt"),
        paso_herramienta("read", path=".env"),
        paso_herramienta("subagent", description="s", prompt="p", agent="explore"),
        paso_herramienta("skill", id="customize-opencode"),
        paso_herramienta("skill", name="customize-opencode"),
        paso_herramienta("read", path="a.py"),
        paso_texto("INFORME FINAL")])
    caso("guardado", [paso_herramienta("read", path="a.py"), paso_texto("INFORME FINAL")],
         ver_base=True)
    caso("sin cupo a mitad", [paso_herramienta("read", path="a.py"), paso_cupo()],
         ver_eventos=True, ver_base=True, espera=12)
