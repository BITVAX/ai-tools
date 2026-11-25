#!/usr/bin/env python3
"""Qué modelos gratuitos de opencode hay ahora, con cuánto contexto, y cuáles responden.

    oc-modelos.py                 los gratuitos con 1M de contexto o más (no llama a ninguno)
    oc-modelos.py --probar        además les pregunta «ok» y mide si responden
    oc-modelos.py --minimo N      otro contexto mínimo, en tokens (0 = todos)
    oc-modelos.py --json          lo mismo, para otro programa

La prueba manda una frase fija desde una carpeta vacía y con el agente `lector`: no sale
código, ni CLAUDE.md, ni skills. Gasta una petición del cupo de cada modelo.

La lista se pide de nuevo en cada ejecución, porque los gratuitos aparecen y desaparecen; el
contexto y el precio salen de las fichas de models.dev que opencode tiene en su caché.
"""
import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
import threading
import time

AQUI = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("oc_encargo", os.path.join(AQUI, "oc-encargo.py"))
oc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(oc)

MINIMO = 1000000
ESPERA = 60   # s para responder una frase
A_LA_VEZ = 4

# Lo que dice opencode de cada proveedor en su documentación (console/models, leída el
# 2026-11-25). Lo que no esté aquí no se sabe: «sin dato» no quiere decir que no guarde.
DATOS = {
    "hy4-flash-free": ("no", "no guarda ni entrena"),
    "deepseek-v4.1-flash-free": ("no", "no guarda ni entrena"),
    "beam-free": ("30d", "no entrena; guarda 30 días"),
    "flint-40b-free": ("si", "puede entrenar; guarda 30 días"),
    "big-pickle": ("si", "puede entrenar"),
    "tidepool-alpha-free": ("si", "guarda y entrena"),
    "iceman-free": ("si", "guarda y entrena"),
    "nemotron-3.5-lightning-free": ("si", "recoge para mejorar el modelo"),
    "nemotron-3.5-super-vl-free": ("si", "recoge para mejorar el modelo"),
    "mimo-v2.6-flash-free": ("?", "recoge opiniones; no dice qué guarda"),
}


def lee_catalogo(nombres, catalogo_dev):
    """Los que ofrece opencode ahora (`opencode models`, solo nombres) con su ficha de
    models.dev, que es donde están el contexto y el precio. Sin ficha, contexto 0."""
    fichas = []
    for nombre in re.findall(r"^(\S+/\S+)\s*$", re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", nombres),
                             re.M):
        proveedor, _, modelo = nombre.partition("/")
        ficha = dict(((catalogo_dev.get(proveedor) or {}).get("models") or {}).get(modelo) or {})
        ficha.update(id=modelo, nombre=nombre)
        fichas.append(ficha)
    return fichas


def gratuito(f):
    coste = f.get("cost") or {}
    return coste.get("input") == 0 and coste.get("output") == 0


def elige(fichas, minimo):
    sirven = []
    for f in fichas:
        contexto = (f.get("limit") or {}).get("context") or 0
        if not gratuito(f) or contexto < minimo or f.get("status") not in (None, "active"):
            continue
        datos, explica = DATOS.get(f["id"], ("?", "sin dato"))
        sirven.append({
            "modelo": f["nombre"], "contexto": contexto,
            "salida": (f.get("limit") or {}).get("output") or 0,
            "herramientas": bool(f.get("tool_call")),
            "desde": f.get("release_date") or "", "datos": datos, "datos_texto": explica,
            "responde": None})
    orden = {"no": 0, "30d": 1, "?": 2, "si": 3}
    sirven.sort(key=lambda m: (orden[m["datos"]], -m["contexto"], m["modelo"]))
    return sirven


def catalogo():
    carpeta = vacia()
    r = subprocess.run(["opencode", "models", "--standalone"], cwd=carpeta,
                       env=oc.entorno(carpeta), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                       stderr=subprocess.DEVNULL, timeout=120)
    return lee_catalogo(r.stdout.decode("utf-8", "replace"), fichas_dev())


def fichas_dev():
    """Las fichas de models.dev que opencode guarda en su caché."""
    cache = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    ruta = os.path.join(cache, "opencode", "models.json")
    try:
        with open(ruta, encoding="utf-8") as f:
            datos = json.load(f)
        dias = (time.time() - os.path.getmtime(ruta)) / 86400
    except (OSError, ValueError):
        print("aviso: no hay caché de models.dev en %s; no se sabe el contexto" % ruta)
        return {}
    if dias > 2:
        print("aviso: las fichas de los modelos son de hace %d días" % dias)
    return datos


def vacia():
    carpeta = os.path.join(oc.BASE, ".vacia")
    os.makedirs(carpeta, exist_ok=True)
    return os.path.realpath(carpeta)


def prueba(m, espera=ESPERA):
    empezo = time.time()
    intento = oc.Intento(
        ["opencode", "run", "--standalone", "--format", "json", "-m", m["modelo"],
         "--agent", "lector", "--title", "prueba " + m["modelo"],
         "--", "Responde solo con la palabra: ok"], vacia())
    try:
        while True:
            if intento.informe or intento.sin_cupo or intento.p.poll() is not None:
                break
            if time.time() - empezo > espera:
                break
            time.sleep(0.2)
        if intento.p.poll() is not None:
            for h in intento.hilos:
                h.join(5)
    finally:
        intento.corta()
        intento.cierra()
    m["segundos"] = round(time.time() - empezo, 1)
    errores = " ".join(intento.errores)
    if intento.informe:
        m["responde"] = "RESPONDE"
    elif intento.sin_cupo:
        m["responde"] = "SIN CUPO"
        m["vuelve"] = intento.vuelve and time.strftime("%d/%m %H:%M",
                                                       time.localtime(intento.vuelve))
    elif "overloaded" in errores:
        m["responde"] = "SATURADO"
    elif errores:
        m["responde"] = "ERROR"
        m["error"] = intento.errores[-1][:160]
    else:
        m["responde"] = "MUDO"
    return m


def prueba_todos(modelos):
    pendientes = list(modelos)
    cerrojo = threading.Lock()

    def trabaja():
        while True:
            with cerrojo:
                if not pendientes:
                    return
                m = pendientes.pop(0)
            prueba(m)

    hilos = [threading.Thread(target=trabaja) for _ in range(A_LA_VEZ)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join()


def miles(n):
    return "%.2fM" % (n / 1e6) if n >= 1000000 else "%dk" % (n // 1000)


def main(argv):
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--minimo", type=int, default=MINIMO)
    p.add_argument("--probar", action="store_true")
    p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    modelos = elige(catalogo(), a.minimo)
    if a.probar:
        prueba_todos(modelos)
    if a.json:
        print(json.dumps(modelos, ensure_ascii=False, indent=1))
        return 0
    if not modelos:
        print("ningún modelo gratuito con %s de contexto o más" % miles(a.minimo))
        return 1
    print("%-38s %8s %8s  %-9s %-30s %s" % (
        "modelo", "contexto", "salida", "desde", "respuesta", "datos (según opencode)"))
    for m in modelos:
        estado = "sin probar"
        if m["responde"]:
            estado = "%s (%s)" % (m["responde"], "vuelve " + m["vuelve"] if m.get("vuelve")
                                  else "%s s" % m["segundos"])
        print("%-38s %8s %8s  %-9s %-30s %s%s%s" % (
            m["modelo"], miles(m["contexto"]), miles(m["salida"]), m["desde"][2:], estado,
            m["datos_texto"], " · AUTORIZADO" if m["modelo"] in oc.AUTORIZADOS else "",
            "" if m["herramientas"] else " · SIN HERRAMIENTAS: no sirve"))
        if m.get("error"):
            print("    " + m["error"])
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        sys.exit(130)
