#!/usr/bin/env python3
"""Panel tmux de las conversaciones de opencode: una división por conversación.

Hay UN solo tmux para toda la máquina (socket propio, `tmux -L oc`), lo lance la
sesión de Claude que lo lance. La ventana «resumen» ejecuta el vigilante, que lee la
base local de opencode en solo lectura, abre una división por cada conversación que
aparece, le pone su estado en el título y la cierra un rato después de acabar.

No manda nada a ningún sitio ni toca los encargos: cerrar una división no corta nada.

    oc-panel.py              entra en el panel (lo crea si no existe)
    oc-panel.py asegurar     lo crea en segundo plano si no existe
    oc-panel.py lista        estado de las conversaciones, sin tmux
    oc-panel.py cerrar       cierra el panel (no los encargos)
    oc-panel.py vigilar      [interno] el vigilante; corre en la ventana «resumen»
    oc-panel.py seguir ID    [interno] una conversación; corre en cada división

Solo usa la biblioteca estándar. El panel necesita tmux (Linux/macOS).
"""
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import textwrap
import time

try:
    import fcntl
except ImportError:  # Windows: `lista` funciona igual, el panel no
    fcntl = None

SOCKET = os.environ.get("OC_SOCKET") or "oc"  # uno para toda la máquina; otro solo en pruebas
SESION = "oc"
VENTANA = "encargos"
AQUI = os.path.abspath(__file__)
CONF = os.path.join(os.path.dirname(os.path.dirname(AQUI)), "config", "tmux.conf")
BASE = os.environ.get("OC_HOME") or os.path.join(os.path.expanduser("~"), "oc")

SILENCIO = 360       # s sin señal con el proceso vivo → ATASCADO
CERRAR_TRAS = 600    # s que sigue a la vista una conversación acabada
MAX_DIVISIONES = 6   # por ventana de tmux
CADA = 2             # s entre vueltas del vigilante

TRABAJANDO, ATASCADO, SIN_CUPO, TERMINADO, ERROR, CORTADO = (
    "TRABAJANDO", "ATASCADO", "SIN CUPO", "TERMINADO", "ERROR", "CORTADO")
COLOR_TMUX = {TRABAJANDO: "cyan", ATASCADO: "red", SIN_CUPO: "red", TERMINADO: "green",
              ERROR: "red", CORTADO: "yellow"}
COLOR_ANSI = {TRABAJANDO: "36", ATASCADO: "1;31", SIN_CUPO: "1;31", TERMINADO: "32",
              ERROR: "1;31", CORTADO: "33"}
ABIERTOS = (TRABAJANDO, ATASCADO)
ID_VALIDO = re.compile(r"^ses_[A-Za-z0-9]+$")


# ------------------------------------------------------------------ texto

def limpia(texto):
    """Quita caracteres de control: lo que escribe un modelo externo no debe poder
    mover el cursor ni cambiar el título de esta terminal."""
    texto = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", str(texto or ""))
    return "".join(c for c in texto if c in "\n\t" or 32 <= ord(c) < 127 or ord(c) > 159)


def una_linea(texto, ancho):
    texto = re.sub(r"\s+", " ", limpia(texto)).strip()
    return texto if len(texto) <= ancho else texto[:max(0, ancho - 1)] + "…"


def color(codigo, texto):
    return "\x1b[%sm%s\x1b[0m" % (codigo, texto)


def duracion(segundos):
    segundos = max(0, int(segundos))
    if segundos < 60:
        return "%d s" % segundos
    if segundos < 3600:
        return "%d min" % (segundos // 60)
    return "%d h %02d min" % (segundos // 3600, segundos % 3600 // 60)


def modelo_corto(modelo):
    return re.sub(r"(-flash|-free|-lightning|-alpha)+$", "", modelo or "") or "?"


# ------------------------------------------------------- base de opencode

def ruta_base():
    if os.environ.get("OPENCODE_DB"):
        ruta = os.environ["OPENCODE_DB"]
        if os.path.isabs(ruta):
            return ruta
    datos = os.environ.get("XDG_DATA_HOME") or os.path.join(
        os.path.expanduser("~"), ".local", "share")
    return os.path.join(datos, "opencode", "opencode.db")


def abre():
    con = sqlite3.connect("file:%s?mode=ro" % ruta_base(), uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    return con


def carga(texto):
    try:
        dato = json.loads(texto)
        return dato if isinstance(dato, dict) else {}
    except (TypeError, ValueError):
        return {}


def procesos_opencode():
    """[(cwd, argv)] de los opencode vivos. Solo Linux; en otro sitio, None."""
    if not os.path.isdir("/proc"):
        return None
    vivos = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open("/proc/%s/cmdline" % pid, "rb") as f:
                argv = [a.decode("utf-8", "replace") for a in f.read().split(b"\0")[:-1]]
            if argv and os.path.basename(argv[0]) == "opencode":
                vivos.append((os.readlink("/proc/%s/cwd" % pid), argv))
        except OSError:
            continue
    return vivos


def vive(sesion, procesos):
    """True/False si se sabe que su proceso vive o no; None si la lleva un servicio de fondo,
    que atiende a cualquier carpeta."""
    if procesos is None:
        return None
    servicio = False
    for cwd, argv in procesos:
        if "serve" in argv:
            servicio = servicio or "--stdio" not in argv  # --stdio: el de un `run` suelto
            continue
        if cwd != sesion["directory"]:
            continue
        if "--title" in argv:
            titulo = argv[argv.index("--title") + 1:][:1]
            if titulo and titulo[0] != sesion["title"]:
                continue
        return True
    # los del agente lector van siempre con su propio proceso
    return None if servicio and sesion["agent"] != "lector" else False


def ultima_senal(con, sid):
    fila = con.execute(
        "SELECT max(t) t FROM (SELECT max(time_updated) t FROM session_part WHERE session_id=? "
        "UNION ALL SELECT max(time_updated) FROM session_message WHERE session_id=?)",
        (sid, sid)).fetchone()
    return (fila["t"] or 0) / 1000.0


def ultimo_error(con, sid):
    fila = con.execute("SELECT data FROM session_message WHERE session_id=? "
                       "ORDER BY seq DESC LIMIT 1", (sid,)).fetchone()
    error = carga(fila["data"]).get("error") if fila else None
    return error if isinstance(error, dict) else {}


def es_cupo(error):
    return error.get("type") == "provider.free-limit" or \
        "usage limit reached" in str(error.get("message") or "")


def situacion(sesion, error, senal, vivo, ahora):
    """Estado de UNA conversación. `vivo` None = no se puede saber."""
    ocupada, libre = sesion["time_busy"] or 0, sesion["time_idle"] or 0
    if not ocupada and not libre:
        return TERMINADO  # sin estrenar, o traída de opencode 1
    if libre >= ocupada:
        if sesion["idle_outcome"] == "succeeded":
            return TERMINADO
        if es_cupo(error):
            return SIN_CUPO
        return ERROR if sesion["idle_outcome"] == "failed" else CORTADO
    if vivo is False:
        return CORTADO
    return ATASCADO if ahora - senal > SILENCIO else TRABAJANDO


def conversaciones(con, ahora=None, desde=None):
    """Conversaciones principales con actividad reciente, con sus subayudantes."""
    ahora = ahora or time.time()
    desde = ahora - 4 * 3600 if desde is None else desde
    procesos = procesos_opencode()
    filas = con.execute(
        "SELECT id, title, directory, parent_id, agent, model, time_created, time_updated, "
        "time_busy, time_idle, idle_outcome FROM session_v2 "
        "WHERE time_created >= ? OR time_updated >= ? ORDER BY time_created",
        (int(desde * 1000), int(desde * 1000))).fetchall()
    hijas = {}
    for f in filas:
        if f["parent_id"]:
            hijas.setdefault(f["parent_id"], []).append(f)
    salida = []
    for f in filas:
        if f["parent_id"] or f["directory"] == os.path.realpath(os.path.join(BASE, ".vacia")):
            continue  # la segunda: pruebas de oc-modelos.py, no son encargos
        senal = max(ultima_senal(con, f["id"]), f["time_created"] / 1000.0)
        vivo = vive(f, procesos)
        subs = dict.fromkeys(COLOR_TMUX, 0)
        ids = [f["id"]]
        for h in hijas.get(f["id"], []):
            s = max(ultima_senal(con, h["id"]), h["time_created"] / 1000.0)
            senal = max(senal, s)
            ids.append(h["id"])
            subs[situacion(h, ultimo_error(con, h["id"]), s, vivo, ahora)] += 1
        salida.append({
            "id": f["id"], "ids": ids, "titulo": f["title"] or "(sin título)",
            "carpeta": f["directory"], "empezo": f["time_created"] / 1000.0,
            "senal": senal, "modelo": modelo_corto(carga(f["model"]).get("id")),
            "vivo": vivo, "subs": subs, "vuelve": None})
        error = ultimo_error(con, f["id"])
        salida[-1]["estado"] = situacion(f, error, senal, vivo, ahora)
        if salida[-1]["estado"] == SIN_CUPO and isinstance(
                error.get("retryAfterMs"), (int, float)):
            salida[-1]["vuelve"] = (f["time_idle"] + error["retryAfterMs"]) / 1000.0
    return salida


def partes(con, ids, saltar=()):
    """Las partes de los mensajes del modelo, en orden: (clave, mensaje, conversación, título,
    dato, si está cerrada, cuándo empezó). `saltar`: mensajes ya enseñados enteros."""
    marcas = ",".join("?" * len(ids))
    mensajes = [m for m in con.execute(
        "SELECT m.id, m.session_id, m.time_created, s.title, "
        "json_extract(m.data,'$.time.completed') hecho FROM session_message m "
        "JOIN session_v2 s ON s.id = m.session_id WHERE m.type='assistant' "
        "AND m.session_id IN (%s) ORDER BY m.time_created, m.seq" % marcas, ids).fetchall()
        if m["id"] not in saltar]
    salida = []
    for m in mensajes:
        dato = carga(con.execute("SELECT data FROM session_message WHERE id=?",
                                 (m["id"],)).fetchone()["data"])
        lista = [(carga(p["data"]), p["time_created"]) for p in con.execute(
            "SELECT data, time_created FROM session_part WHERE message_id=? ORDER BY ordinal",
            (m["id"],))]
        # los mensajes traídos de opencode 1 llevan las partes dentro
        lista = lista or [(p, m["time_created"]) for p in dato.get("content") or []
                          if isinstance(p, dict)]
        for n, (p, creada) in enumerate(lista):
            if p.get("type") == "tool":
                lista_ya = (p.get("state") or {}).get("status") in ("completed", "error")
            else:
                lista_ya = bool(m["hecho"]) or n < len(lista) - 1
            salida.append(("%s/%d" % (m["id"], n), m["id"], m["session_id"], m["title"], p,
                           lista_ya, creada))
        if isinstance(dato.get("error"), dict):
            salida.append((m["id"] + "/e", m["id"], m["session_id"], m["title"],
                           {"type": "error", "error": dato["error"]}, True, m["time_created"]))
    return salida, set(m["id"] for m in mensajes if m["hecho"])


def a_la_vista(c, ahora):
    if c["estado"] in ABIERTOS:
        return True
    return ahora - c["senal"] < CERRAR_TRAS


def resumen_subs(subs):
    nombres = ((TERMINADO, "hechos"), (TRABAJANDO, "en marcha"), (ATASCADO, "parados"),
               (SIN_CUPO, "sin cupo"),
               (ERROR, "con error"), (CORTADO, "cortados"))
    partes = ["%d %s" % (subs[k], n) for k, n in nombres if subs[k]]
    return "subayudantes: " + ", ".join(partes) if partes else ""


def cabecera(c, ahora):
    fin = ahora if c["estado"] in ABIERTOS else c["senal"]
    trozos = [c["titulo"], c["modelo"], duracion(fin - c["empezo"])]
    if c["estado"] == ATASCADO:
        trozos.append("%s (sin señal hace %s)" % (c["estado"], duracion(ahora - c["senal"])))
    elif c.get("vuelve"):
        trozos.append("%s hasta las %s" % (
            c["estado"], time.strftime("%H:%M", time.localtime(c["vuelve"]))))
    else:
        trozos.append(c["estado"])
    parados = c["subs"][ATASCADO] + c["subs"][SIN_CUPO]
    if parados and c["estado"] == TRABAJANDO:
        trozos.append("%d subayudantes parados" % parados)
    # sin «#»: tmux lo usa para sus formatos
    return una_linea(" · ".join(trozos), 110).replace("#", "")


# -------------------------------------------------------- una conversación

def linea_herramienta(dato):
    estado = dato.get("state") or {}
    entrada = estado.get("input") or {}
    nombre = dato.get("name") or "?"
    detalle = ""
    for clave in ("pattern", "query", "path", "filePath", "command", "description", "url"):
        if isinstance(entrada, dict) and entrada.get(clave):
            detalle = str(entrada[clave])
            break
    verbo = {"read": "lee", "grep": "busca", "glob": "lista", "shell": "CONSOLA",
             "bash": "CONSOLA", "execute": "CÓDIGO", "write": "ESCRIBE", "edit": "EDITA",
             "patch": "EDITA", "subagent": "subayudante", "task": "subayudante",
             "webfetch": "WEB", "websearch": "WEB"}.get(nombre, nombre)
    return verbo, detalle, estado


def pinta_parte(dato, prefijo, carpeta, ancho):
    """Líneas que se enseñan de una parte ya cerrada (o de una herramienta)."""
    tipo = dato.get("type")
    util = max(20, ancho - len(prefijo))
    if tipo == "tool":
        verbo, detalle, estado = linea_herramienta(dato)
        if carpeta:
            detalle = detalle.replace(carpeta.rstrip("/") + "/", "")
        linea = "→ %s %s" % (verbo, detalle)
        if estado.get("status") == "error":
            error = estado.get("error")
            error = error.get("message") if isinstance(error, dict) else error
            return [prefijo + color("31", una_linea(
                "✗ %s %s: %s" % (verbo, detalle, error or ""), util))]
        tono = "1;33" if verbo.isupper() else "36"
        return [prefijo + color(tono, una_linea(linea, util))]
    if tipo == "text":
        lineas = []
        for parrafo in limpia(dato.get("text")).splitlines():
            lineas += textwrap.wrap(parrafo, util, replace_whitespace=False,
                                    drop_whitespace=False) or [""]
        return [prefijo + l for l in lineas]
    if tipo == "reasoning":
        texto = una_linea(dato.get("text"), util - 2)
        return [prefijo + color("2", "· " + texto)] if texto else []
    if tipo == "error":
        return [prefijo + color("1;31", una_linea("✗ %s" % (
            "sin cupo" if es_cupo(dato["error"]) else dato["error"].get("message")), util))]
    return []


def en_curso(dato, creada, ahora):
    hace = duracion(ahora - creada / 1000.0)
    tipo = dato.get("type")
    if tipo == "text":
        return "escribiendo… %s" % hace
    if tipo == "reasoning":
        return "pensando… %s" % hace
    if tipo == "tool":
        verbo, detalle, _ = linea_herramienta(dato)
        return "%s %s… %s" % (verbo, detalle, hace)
    return ""


def seguir(sid, ultimas=60):
    if not ID_VALIDO.match(sid):
        sys.exit("identificador no válido")
    vistas, enteros, primera, final_dicho, previa = set(), set(), True, False, ""
    while True:
        ahora = time.time()
        ancho = max(30, shutil.get_terminal_size((100, 30)).columns - 1)
        try:
            con = abre()
            caso = [c for c in conversaciones(con, ahora, desde=0) if c["id"] == sid] \
                if primera else [c for c in conversaciones(con, ahora) if c["id"] == sid]
            if not caso:
                con.close()
                time.sleep(CADA)
                continue
            c = caso[0]
            filas, hechos = partes(con, c["ids"], enteros)
            con.close()
        except sqlite3.Error as e:
            print(color("31", "no puedo leer la base de opencode: %s" % e), flush=True)
            time.sleep(10)
            continue
        bloques, curso = [], ""
        for clave, mensaje, de, titulo, dato, lista_ya, creada in filas:
            if clave in vistas:
                continue
            if not lista_ya:
                hechos.discard(mensaje)  # queda algo por enseñar de ese mensaje
                curso = en_curso(dato, creada, ahora) or curso
                continue
            vistas.add(clave)
            hija = de != sid
            # de un subayudante interesa qué hace; su texto vuelve a la principal
            if hija and dato.get("type") in ("text", "reasoning"):
                continue
            prefijo = color("35", "  └ %s │ " % una_linea(
                re.sub(r"\s*\(@.*$", "", titulo or ""), 22)) if hija else ""
            bloques += pinta_parte(dato, prefijo, c["carpeta"], ancho)
        enteros |= hechos
        if previa:
            sys.stdout.write("\r\x1b[K")
        if primera and len(bloques) > ultimas:
            print(color("2", "… (%d líneas anteriores)" % (len(bloques) - ultimas)))
            bloques = bloques[-ultimas:]
        for linea in bloques:
            print(linea)
        primera = False
        if c["estado"] in ABIERTOS:
            final_dicho = False
            subs = resumen_subs(c["subs"])
            texto = " · ".join(t for t in (c["estado"], curso, subs) if t)
            previa = una_linea(texto, ancho)
            sys.stdout.write(color(COLOR_ANSI[c["estado"]], previa))
        else:
            previa = ""
            if not final_dicho:
                final_dicho = True
                print(color(COLOR_ANSI[c["estado"]], "── %s en %s · %s" % (
                    c["estado"], duracion(c["senal"] - c["empezo"]), c["carpeta"])))
        sys.stdout.flush()
        time.sleep(1)


# ------------------------------------------------------------------- tmux

def tmux(*args, **kw):
    r = subprocess.run(["tmux", "-L", SOCKET, "-f", CONF] + list(args),
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if kw.get("falla") and r.returncode:
        raise RuntimeError(r.stderr.decode("utf-8", "replace").strip())
    return r.returncode, r.stdout.decode("utf-8", "replace").rstrip("\n")


def divisiones():
    """{id de conversación: id de división}"""
    _, salida = tmux("list-panes", "-s", "-t", SESION, "-F", "#{pane_id} #{@oc_id}")
    d = {}
    for linea in salida.splitlines():
        trozos = linea.split(" ", 1)
        if len(trozos) == 2 and ID_VALIDO.match(trozos[1]):
            d[trozos[1]] = trozos[0]
    return d


def ventanas():
    _, salida = tmux("list-windows", "-t", SESION, "-F",
                     "#{window_id} #{window_panes} #{window_name}")
    v = []
    for linea in salida.splitlines():
        wid, n, nombre = linea.split(" ", 2)
        if nombre.startswith(VENTANA):
            v.append((wid, int(n)))
    return v


def recoloca(ventana):
    tmux("select-layout", "-t", ventana, "tiled")


def anade(c):
    orden = [sys.executable or "python3", AQUI, "seguir", c["id"]]
    libre = [w for w, n in ventanas() if n < MAX_DIVISIONES]
    if libre:
        recoloca(libre[0])
        rc, pane = tmux("split-window", "-d", "-t", libre[0], "-P", "-F", "#{pane_id}", *orden)
        if rc == 0:
            recoloca(libre[0])
        else:
            libre = []
    if not libre:
        nombre = VENTANA if not ventanas() else "%s-%d" % (VENTANA, len(ventanas()) + 1)
        _, pane = tmux("new-window", "-a", "-t", SESION + ":$", "-n", nombre,
                       "-P", "-F", "#{pane_id}", *orden, falla=True)
    tmux("set-option", "-p", "-t", pane, "@oc_id", c["id"])
    return pane


def titula(pane, c, ahora):
    tmux("set-option", "-p", "-t", pane, "@oc_color", COLOR_TMUX[c["estado"]])
    tmux("select-pane", "-t", pane, "-T", cabecera(c, ahora))


def tabla(cs, ahora):
    ancho = max(40, shutil.get_terminal_size((120, 30)).columns - 1)
    if not cs:
        return [color("2", "No hay encargos de opencode ahora mismo. "
                           "En cuanto se lance uno, aparece aquí solo.")]
    lineas = []
    for c in sorted(cs, key=lambda x: -x["senal"]):
        fin = ahora if c["estado"] in ABIERTOS else c["senal"]
        texto = "%-10s  %-9s  %-10s  " % (
            c["estado"], c["modelo"][:9], duracion(fin - c["empezo"]))
        subs = resumen_subs(c["subs"])
        lineas.append(color(COLOR_ANSI[c["estado"]], texto + una_linea(
            c["titulo"] + (" · " + subs if subs else ""), ancho - len(texto))))
    return lineas


def vigilar():
    if fcntl:
        os.makedirs(BASE, exist_ok=True)
        cerrojo = open(os.path.join(BASE, ".panel.lock"), "w")
        try:
            fcntl.flock(cerrojo, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("ya hay un vigilante en marcha; este no hace falta")
            time.sleep(5)
            return
    while True:
        ahora = time.time()
        try:
            con = abre()
            cs = conversaciones(con, ahora)
            con.close()
            vistas = [c for c in cs if a_la_vista(c, ahora)]
            abiertas = divisiones()
            for c in vistas:
                if c["id"] not in abiertas:
                    abiertas[c["id"]] = anade(c)
                titula(abiertas[c["id"]], c, ahora)
            a_mostrar = set(c["id"] for c in vistas)
            for sid, pane in abiertas.items():
                if sid not in a_mostrar:
                    tmux("kill-pane", "-t", pane)
                    for w, _ in ventanas():
                        recoloca(w)
            cuenta = {}
            for c in vistas:
                cuenta[c["estado"]] = cuenta.get(c["estado"], 0) + 1
            tmux("set-option", "-g", "@oc_resumen", " · ".join(
                "%d %s" % (cuenta[e], e.lower()) for e in COLOR_TMUX if cuenta.get(e))
                or "sin encargos")
            salida = [color("1", "Encargos de opencode") + "   " + time.strftime("%H:%M:%S"), ""]
            salida += tabla(vistas, ahora)
            salida += ["", color("2", "Ctrl-b n: ver las divisiones · Ctrl-b z: ampliar una · "
                                      "Ctrl-b d: salir sin cerrar nada")]
            sys.stdout.write("\x1b[H\x1b[2J" + "\n".join(salida) + "\n")
            sys.stdout.flush()
        except Exception as e:  # el vigilante no se muere por una vuelta mala
            print(color("31", "vigilante: %s: %s" % (type(e).__name__, e)), flush=True)
        time.sleep(CADA)


def asegurar():
    if not shutil.which("tmux"):
        return "no hay tmux en esta máquina; el estado se ve con `oc-panel.py lista`"
    orden = [sys.executable or "python3", AQUI, "vigilar"]
    if tmux("has-session", "-t", SESION)[0]:
        # otra sesión puede estar creándolo a la vez: «duplicate session» no es un fallo
        tmux("new-session", "-d", "-s", SESION, "-n", "resumen", "-x", "220", "-y", "60", *orden)
    else:
        _, nombres = tmux("list-windows", "-t", SESION, "-F", "#{window_name}")
        if "resumen" not in nombres.splitlines():
            tmux("new-window", "-d", "-t", SESION + ":0", "-n", "resumen", *orden)
    return "panel en marcha; para verlo: tmux -L %s attach" % SOCKET


def main(argv):
    orden = argv[0] if argv else "ver"
    if orden in ("-h", "--help", "ayuda"):
        print(__doc__)
    elif orden == "asegurar":
        print(asegurar())
    elif orden == "vigilar":
        vigilar()
    elif orden == "seguir" and len(argv) == 2:
        seguir(argv[1])
    elif orden == "lista":
        ahora = time.time()
        con = abre()
        print("\n".join(tabla([c for c in conversaciones(con, ahora) if a_la_vista(c, ahora)],
                              ahora)))
    elif orden == "cerrar":
        tmux("kill-server")
        print("panel cerrado; los encargos siguen")
    elif orden == "ver":
        mensaje = asegurar()
        if not sys.stdout.isatty() or not shutil.which("tmux"):
            print(mensaje)
        else:
            os.execvp("tmux", ["tmux", "-L", SOCKET, "attach", "-t", SESION])
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except KeyboardInterrupt:
        pass
