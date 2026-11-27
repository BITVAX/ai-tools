#!/usr/bin/env python3
"""Lanza un encargo a un modelo externo con opencode, de forma que solo pueda leer.

    oc-encargo.py nuevo "Título"          crea ~/oc/FECHA_titulo/ con un ENCARGO.md por rellenar
    oc-encargo.py revisa CARPETA          solo busca datos que no deben salir
    oc-encargo.py CARPETA [opciones]      lanza el encargo y deja CARPETA/INFORME.md

La carpeta del encargo lleva el ENCARGO.md y lo que se le prepare (un diff, por ejemplo), no
copias del código: el código se lee donde está, con --leer.

Opciones del lanzamiento:
    --leer RUTA           carpeta de código que puede leer (repetible); tiene que estar dentro de
                          una de las indexadas en claude-context (RAICES)
    --titulo T            nombre en el panel (por defecto, el título de ENCARGO.md)
    --modelo M            por defecto opencode/hy4-flash-free
    --adjunto F           fichero de la carpeta que se adjunta además de ENCARGO.md (repetible)
    --minutos N           tope total (60)
    --datos-revisados     lanzar aunque el repaso haya avisado: ya se ha mirado cada aviso
    --con-permiso         usar un modelo que no es de los autorizados: el usuario ha dicho que sí
    --seguir ses_…        seguir una conversación que se quedó a medias

Lo que garantiza, porque no depende de pedírselo al modelo:
  - el agente `lector` solo tiene leer, buscar, listar y claude-context (sin consola, sin
    escritura, sin web, sin subayudantes) y no sale de la carpeta del encargo y de las de --leer;
    corre en un servidor propio (opencode 2, --standalone), no en el servicio del usuario;
  - dentro de esas carpetas, los ficheros de CERRADOS no se pueden leer ni salen al buscar;
  - no se manda ningún CLAUDE.md ni skill;
  - como mucho 4 encargos a la vez en toda la máquina; los demás esperan turno;
  - solo los modelos autorizados, salvo permiso expreso;
  - sin cupo gratuito se para y da la hora a la que el servicio dice que vuelve;
  - si un modelo se queda mudo (se relanza una vez) o falla, sigue la misma conversación con
    otro autorizado. Si no responde ninguno, prueba qué modelos gratuitos de 1M hay.

Salida: 0 informe entregado · 2 no se ha lanzado (carpeta, datos o modelo) · 3 acabó sin informe
        4 sin cupo · 5 no responde ninguno de los autorizados · 6 tope de tiempo
"""
import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata

try:
    import fcntl
except ImportError:  # Windows: sin límite de encargos simultáneos
    fcntl = None

AQUI = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(os.path.dirname(AQUI), "config", "opencode.json")
PANEL = os.path.join(AQUI, "oc-panel.py")
BASE = os.environ.get("OC_HOME") or os.path.join(os.path.expanduser("~"), "oc")

MODELO = "opencode/hy4-flash-free"
AUTORIZADOS = [MODELO, "opencode/beam-free"]  # los demás, con permiso expreso del usuario
SIMULTANEOS = 4
PRIMERA_SENAL = 120   # medido: 11 s como mucho en 40 conversaciones
SILENCIO = 360        # medido: hubo un silencio sano de 178 s
MENSAJE = ("Haz entero el encargo de ENCARGO.md, adjunto. {donde} "
           "Escribe el informe completo en tu respuesta final, en castellano.")
SIN_CODIGO = "Usa rutas relativas a esta carpeta."
CON_CODIGO = ("El código está en su sitio, sin copiar: léelo y búscalo con rutas absolutas dentro de "
              "{raices}. Fuera de ahí no tienes acceso, y algunos ficheros de claves y datos están "
              "cerrados.")

# Las carpetas de código que un encargo puede abrir: las indexadas en claude-context, que es
# hasta donde ya llega el ayudante con el buscador (decisión del usuario, 27/11/2026).
RAICES = ["/home/nacho/git/odoo120", "/home/nacho/git/odoo160", "/home/nacho/git/odoo180",
          "/home/nacho/svn/addons120", "/home/nacho/svn/addons160", "/home/nacho/svn/addons180",
          "/home/nacho/git/moodle", "/home/nacho/git/magento2/magento2"]
# Dentro de ellas, cerrado para leer y para encontrar buscando: claves y datos sueltos, y las
# instrucciones y notas para Claude (llevan claves de las bases locales). Las plantillas de
# correo, los informes y los .sql se pueden leer: son código.
CERRADOS = (".mcp.json", "opencode.json", "opencode.jsonc", ".env", ".env.*", ".claude/",
            "scripts/sources/", "*.pem", "*.key", "*.p12", "*.pfx", "*.xlsx", "*.xls", "*.dump",
            "CLAUDE.md", "AGENTS.md", "memory-bank/")
AGENTS = ("# Reglas del ayudante\n\n- Responde en castellano.\n- Solo lees: no puedes cambiar nada.\n"
          "- Si no puedes confirmar algo leyendo, dilo; no lo des por hecho.\n")
SEGUIR = ("Sigue el encargo donde se quedó, sin repetir lo que ya está leído, y escribe el informe "
          "completo en tu respuesta final, en castellano.")

PLANTILLA = """# Encargo: {titulo}

Responde en castellano, sin adornos. Solo lectura.

## Contexto
Qué es esto, para quién y qué decisión depende del resultado.

## Dónde está el código
Rutas absolutas de lo que hay que leer (se lanza con `--leer` de esas carpetas), y qué hay en
esta carpeta además de este fichero, si hay algo (un diff, por ejemplo).

## Qué quiero
1. …

## Qué NO es un hallazgo
Estilo, nombres renombrados, código reordenado sin efecto, mejoras que nadie ha pedido.

## Cómo entregarlo
### Confirmado
Uno por punto, de más a menos grave: qué pasa, `fichero:línea`, con qué datos se nota y cómo
comprobarlo. Aquí no se escribe «parece», «probablemente» ni «debería».
### Sospechas
Lo que no se pueda confirmar leyendo, y qué falta para confirmarlo.
"""


def di(texto):
    print(texto, flush=True)


# ----------------------------------------------------- datos que no deben salir

def iban_valido(texto):
    s = re.sub(r"[ -]", "", texto).upper()
    if not re.match(r"^[A-Z]{2}\d{2}[A-Z0-9]{11,30}$", s):
        return False
    numero = "".join(str(int(c, 36)) for c in s[4:] + s[:4])
    return int(numero) % 97 == 1


def nif_valido(s):
    letras = "TRWAGMYFPDXBNJZSQVHLCKE"
    s = s.upper()
    if re.match(r"^[XYZ]\d{7}[A-Z]$", s):
        s = "XYZ".index(s[0]).__str__() + s[1:]
    if re.match(r"^\d{8}[A-Z]$", s):
        return letras[int(s[:8]) % 23] == s[8]
    if re.match(r"^[ABCDEFGHJNPQRSUVW]\d{7}[0-9A-J]$", s):
        pares = sum(int(c) for c in s[2:8:2])
        nones = sum(sum(divmod(2 * int(c), 10)) for c in s[1:8:2])
        control = (10 - (pares + nones) % 10) % 10
        return s[8] in (str(control), "JABCDEFGHI"[control])
    return False


PATRONES = (
    ("IBAN", re.compile(r"\b[A-Z]{2}\d{2}(?:[ -]?[A-Z0-9]{4}){3,7}(?:[ -]?[A-Z0-9]{1,3})?\b"),
     iban_valido),
    ("NIF/CIF", re.compile(r"\b(?:ES)?([ABCDEFGHJNPQRSUVWXYZ]\d{7}[0-9A-Z]|\d{8}[A-Z])\b"),
     nif_valido),
    ("clave privada", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), None),
    ("clave de acceso", re.compile(r"\b(?:AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{30,}|"
                                   r"sk-[A-Za-z0-9_-]{20,}|xox[abp]-[A-Za-z0-9-]{10,})"), None),
    ("contraseña escrita", re.compile(
        r"(?i)\b(?:password|passwd|contrasena|contraseña|secret|api_?key|token)\b"
        r"[\"']?\s*[:=]\s*[\"'][^\"'\s{}%$]{6,}[\"']"), None),
)
DE_DATOS = (".sql", ".dump", ".zip", ".gz", ".xlsx", ".xls", ".ods", ".pdf", ".docx", ".eml",
            ".pem", ".key", ".p12", ".pfx", ".sqlite", ".db", ".bak")


def repasa(carpeta):
    """[(ruta, línea, qué)] de lo que no debería salir. Nunca devuelve el valor."""
    avisos = []
    for raiz, dirs, ficheros in os.walk(carpeta):
        for d in list(dirs):
            if d in (".git", ".svn", ".hg", "filestore", "data_dir"):
                avisos.append((os.path.relpath(os.path.join(raiz, d), carpeta), 0,
                               "carpeta que no es solo código"))
                dirs.remove(d)
        for nombre in ficheros:
            ruta = os.path.join(raiz, nombre)
            rel = os.path.relpath(ruta, carpeta)
            if raiz == carpeta and nombre == "INFORME.md":
                continue
            if os.path.islink(ruta):
                avisos.append((rel, 0, "enlace simbólico"))
                continue
            if nombre == ".env" or nombre.startswith(".env.") or \
                    nombre.lower().endswith(DE_DATOS):
                avisos.append((rel, 0, "fichero de datos o de claves"))
                continue
            try:
                with open(ruta, encoding="utf-8") as f:
                    for n, linea in enumerate(f, 1):
                        for que, patron, vale in PATRONES:
                            for m in patron.finditer(linea):
                                valor = m.group(1) if patron.groups else m.group(0)
                                if vale is None or vale(valor):
                                    avisos.append((rel, n, que))
                                    break
            except (UnicodeDecodeError, OSError):
                continue  # binario: las imágenes de un módulo no dicen nada
    return avisos


def pinta_avisos(avisos):
    for rel, n, que in avisos[:40]:
        di("  %s%s  %s" % (rel, ":%d" % n if n else "", que))
    if len(avisos) > 40:
        di("  … y %d más" % (len(avisos) - 40))


# ----------------------------------------------------------------- carpeta

def nuevo(titulo):
    plano = unicodedata.normalize("NFKD", titulo).encode("ascii", "ignore").decode().lower()
    plano = re.sub(r"[^a-z0-9]+", "_", plano).strip("_")[:50] or "encargo"
    carpeta = os.path.join(BASE, "%s_%s" % (time.strftime("%Y-%m-%d"), plano))
    os.makedirs(carpeta, exist_ok=False)
    with open(os.path.join(carpeta, "ENCARGO.md"), "w", encoding="utf-8") as f:
        f.write(PLANTILLA.format(titulo=titulo))
    di(carpeta)


def carpeta_mala(carpeta):
    casa = os.path.realpath(os.path.expanduser("~"))
    if not os.path.isdir(carpeta):
        return "no existe la carpeta"
    if not os.path.isfile(os.path.join(carpeta, "ENCARGO.md")):
        return "falta ENCARGO.md"
    if carpeta == casa or casa.startswith(carpeta + os.sep):
        return "no se lanza sobre la carpeta personal ni por encima de ella"
    arriba = carpeta
    while arriba != os.path.dirname(arriba):
        if any(os.path.isdir(os.path.join(arriba, d)) for d in (".git", ".svn")):
            return "está dentro de un repositorio (%s): copia el código a una carpeta aparte" % arriba
        arriba = os.path.dirname(arriba)
    return None


def titulo_de(carpeta):
    with open(os.path.join(carpeta, "ENCARGO.md"), encoding="utf-8") as f:
        for linea in f:
            if linea.startswith("# "):
                return re.sub(r"^Encargo:\s*", "", linea[2:].strip())[:80]
    return os.path.basename(carpeta)


# ------------------------------------------------------------- lanzamiento

def turno():
    """Ocupa uno de los puestos; se libera solo al morir este proceso."""
    if not fcntl:
        return None
    os.makedirs(BASE, exist_ok=True)
    avisado = False
    while True:
        for n in range(SIMULTANEOS):
            f = open(os.path.join(BASE, ".turno-%d" % n), "w")
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return f
            except OSError:
                f.close()
        if not avisado:
            di("esperando turno: hay %d encargos en marcha" % SIMULTANEOS)
            avisado = True
        time.sleep(2)


def entorno(carpeta, config=None, xdg_config=None):
    env = dict(os.environ)
    for clave in ("OPENCODE_PERMISSION", "OPENCODE_CONFIG_CONTENT", "OPENCODE_CONFIG_DIR"):
        env.pop(clave, None)  # podrían reabrir lo que cierra el agente lector
    env.update(PWD=carpeta,  # opencode toma la carpeta de aquí, no del directorio real
               OPENCODE_CONFIG=config or CONFIG, OPENCODE_DISABLE_CLAUDE_CODE="1",
               OPENCODE_DISABLE_PROJECT_CONFIG="1", OPENCODE_DISABLE_AUTOUPDATE="1",
               OPENCODE_DISABLE_TERMINAL_TITLE="1")
    if xdg_config:
        env["XDG_CONFIG_HOME"] = xdg_config
    return env


def raiz_valida(ruta):
    """La ruta real si cae dentro de una de las carpetas indexadas; si no, None."""
    real = os.path.realpath(os.path.expanduser(ruta))
    for raiz in RAICES:
        raiz = os.path.realpath(raiz)
        if (real == raiz or real.startswith(raiz + os.sep)) and os.path.isdir(real):
            return real
    return None


def reglas_cerradas():
    """CERRADOS como permisos de opencode. Su comodín `*` también salta `/`, así que cada
    nombre va suelto (dentro de la carpeta del encargo) y con `*/` delante (rutas absolutas)."""
    reglas = []
    for c in CERRADOS:
        if c.endswith("/"):
            patrones = [c + "*", "*/" + c + "*"]
        elif c.startswith("*"):
            patrones = [c]
        else:
            patrones = [c, "*/" + c]
        reglas += [{"action": "read", "resource": p, "effect": "deny"} for p in patrones]
    return reglas


def lineas_ignore():
    """CERRADOS para el ignore global de git, que es lo que respeta el buscador de opencode
    (ripgrep). Una barra en medio ancla el patrón a la raíz: se le pone `**/` delante."""
    return ["**/" + c if "/" in c.rstrip("/") else c for c in CERRADOS]


def prepara(raices, temporal):
    """Configuración de este lanzamiento: el agente lector de siempre, más las carpetas que
    abre y los ficheros cerrados. Devuelve (config, XDG_CONFIG_HOME)."""
    with open(CONFIG, encoding="utf-8") as f:
        config = json.load(f)
    lector = config.setdefault("agents", {}).setdefault("lector", {})
    reglas = lector.setdefault("permissions", [])
    for raiz in raices:
        reglas += [{"action": "external_directory", "resource": r, "effect": "allow"}
                   for r in (raiz, raiz + "/*")]
    # las denegaciones van al final: en opencode gana la última regla que casa
    reglas += reglas_cerradas()
    ruta = os.path.join(temporal, "opencode.json")
    with open(ruta, "w", encoding="utf-8") as f:
        json.dump(config, f, ensure_ascii=False, indent=1)
    xdg = os.path.join(temporal, "config")
    os.makedirs(os.path.join(xdg, "git"))
    os.makedirs(os.path.join(xdg, "opencode"))
    with open(os.path.join(xdg, "git", "ignore"), "w") as f:
        f.write("\n".join(lineas_ignore()) + "\n")
    with open(os.path.join(xdg, "opencode", "AGENTS.md"), "w", encoding="utf-8") as f:
        f.write(AGENTS)
    return ruta, xdg


class Intento:
    def __init__(self, orden, carpeta, config=None, xdg_config=None):
        self.senal = time.time()
        self.eventos = 0
        self.avances = 0      # lecturas y textos; un paso que solo se abre no es avance
        self.pasos = []       # textos del mensaje en curso
        self.informe = ""
        self.fin = None
        self.sin_cupo = False
        self.vuelve = None    # cuándo dice el servicio que vuelve el cupo
        self.errores = []
        self.sesion = None
        self.p = subprocess.Popen(orden, cwd=carpeta, env=entorno(carpeta, config, xdg_config),
                                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, start_new_session=True)
        self.hilos = [threading.Thread(target=self._sale, daemon=True),
                      threading.Thread(target=self._error, daemon=True)]
        for h in self.hilos:
            h.start()

    def _sale(self):
        for cruda in iter(self.p.stdout.readline, b""):
            try:
                e = json.loads(cruda.decode("utf-8", "replace"))
            except ValueError:
                continue
            self.senal = time.time()
            self.eventos += 1
            if not self.sesion and e.get("sessionID"):
                self.sesion = e["sessionID"]
                di("conversación %s" % self.sesion)
            parte = e.get("part") or {}
            tipo = e.get("type")
            if tipo == "step_start":
                self.pasos = []
            elif tipo == "text":
                self.avances += 1
                self.pasos.append(parte.get("text") or "")
            elif tipo == "tool_use":
                self.avances += 1
                estado = parte.get("state") or {}
                entrada = estado.get("input") or {}
                detalle = next((str(entrada[k]) for k in ("pattern", "query", "path", "command")
                                if entrada.get(k)), "")
                marca = "✗" if estado.get("status") == "error" else "→"
                di("%s %s %s" % (marca, parte.get("tool"), detalle[:140]))
            elif tipo == "step_finish":
                self.fin = parte.get("reason")
                if self.fin == "stop":
                    self.informe = "\n\n".join(t for t in self.pasos if t.strip())
            elif tipo == "error":
                fallo = e.get("error") if isinstance(e.get("error"), dict) else {}
                clase = str(fallo.get("type") or "error")
                self.errores.append("%s: %s" % (clase, str(
                    fallo.get("message") or e.get("error"))[:200]))
                if clase == "provider.free-limit" or "usage limit reached" in self.errores[-1]:
                    self.sin_cupo = True
                    if isinstance(fallo.get("retryAfterMs"), (int, float)):
                        self.vuelve = time.time() + fallo["retryAfterMs"] / 1000.0

    def _error(self):
        for cruda in iter(self.p.stderr.readline, b""):
            linea = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", cruda.decode("utf-8", "replace")).strip()
            if linea and not self.eventos:  # solo interesa si no llega a arrancar
                self.errores.append(linea[:200])

    def corta(self):
        for s in (signal.SIGTERM, signal.SIGKILL):
            if self.p.poll() is None:
                try:
                    os.killpg(self.p.pid, s)
                except (OSError, AttributeError):
                    self.p.kill()
                try:
                    self.p.wait(5)
                except subprocess.TimeoutExpired:
                    continue

    def cierra(self):
        for h in self.hilos:
            h.join(5)
        for tubo in (self.p.stdout, self.p.stderr):
            tubo.close()

    def espera(self, limite):
        """'fin', 'error', 'cupo', 'mudo' o 'tiempo'"""
        while True:
            # con un rechazo opencode 2 termina solo: se le deja cerrar para que lo guarde
            if self.p.poll() is not None:
                for h in self.hilos:
                    h.join(5)
                if self.informe:
                    return "fin"
                return "cupo" if self.sin_cupo else "error" if self.errores else "fin"
            ahora = time.time()
            if self.sin_cupo and ahora - self.senal > 10:
                return "cupo"
            if ahora > limite:
                return "tiempo"
            if ahora - self.senal > (SILENCIO if self.eventos else PRIMERA_SENAL):
                return "mudo"
            time.sleep(0.3)


def reanaliza():
    """El modelo que se estaba usando ha dejado de responder: cuáles hay ahora y cuáles contestan.
    Solo lo enseña; cambiar de modelo es decisión del usuario (otra empresa lee el código)."""
    if os.environ.get("OC_SIN_REANALISIS"):
        return
    di("modelos gratuitos de 1M o más, probados ahora:")
    sys.stdout.flush()
    subprocess.run([sys.executable, os.path.join(AQUI, "oc-modelos.py"), "--probar"],
                   stdin=subprocess.DEVNULL)
    di("cambiar a uno que el usuario no haya autorizado se pregunta antes")


def orden_de(modelo, titulo, adjuntos, sesion, mensaje=None):
    # el título se repite al seguir: el panel reconoce por él al proceso
    # --standalone: sin él, opencode 2 habla con un servicio de fondo que no ve este entorno
    orden = ["opencode", "run", "--standalone", "--format", "json", "-m", modelo,
             "--agent", "lector", "--title", titulo]
    if sesion:
        return orden + ["-s", sesion, "--", SEGUIR]
    for f in adjuntos:
        orden += ["-f", f]
    return orden + ["--", mensaje or MENSAJE.format(donde=SIN_CODIGO)]


def persigue(modelo, titulo, adjuntos, carpeta, limite, sesion=None, mensaje=None, config=None,
             xdg_config=None):
    """Lleva el encargo hasta el final. Si el modelo se queda mudo o falla, sigue la MISMA
    conversación con otro autorizado; para cuando ninguno avanza. Un rechazo por cupo lo para
    en seco: opencode lo cuenta por conexión, y alternar sería colarse por un límite declarado."""
    mudo_antes = False
    descartados = set()  # los que han fallado desde la última vez que algo avanzó
    while True:
        di("%s «%s» con %s" % ("sigue" if sesion else "lanzado", titulo, modelo))
        intento = Intento(orden_de(modelo, titulo, adjuntos, sesion, mensaje), carpeta, config,
                          xdg_config)
        try:
            como = intento.espera(limite)
        except KeyboardInterrupt:
            intento.corta()
            raise
        if como != "fin":
            intento.corta()
        intento.cierra()
        if como in ("fin", "tiempo"):
            return como, intento, modelo, sesion
        if intento.avances:
            # ha leído algo: se sigue desde ahí. Sin avance no hay nada que seguir
            sesion = intento.sesion or sesion
            descartados.clear()
            mudo_antes = False
        if como == "cupo":
            return como, intento, modelo, sesion
        if como == "mudo" and not mudo_antes:
            mudo_antes = True
            di("sin señal: lo corto y lo relanzo una vez")
            continue
        di("%s: %s" % ("MUDO dos veces" if como == "mudo" else
                       "FALLO (%s)" % intento.errores[-1][:160], modelo))
        mudo_antes = False
        descartados.add(modelo)
        otros = [m for m in AUTORIZADOS if m not in descartados]
        if not otros:
            return como, intento, modelo, sesion
        modelo = otros[0]


def lanza(a):
    if a.modelo not in AUTORIZADOS and not a.con_permiso:
        di("NO SE LANZA: %s no está entre los autorizados (%s). Es otra empresa leyendo el código: "
           "pregúntalo y, con el sí del usuario, usa --con-permiso" % (
               a.modelo, ", ".join(AUTORIZADOS)))
        return 2
    carpeta = os.path.realpath(a.carpeta)
    mal = carpeta_mala(carpeta)
    if mal:
        di("NO SE LANZA: %s" % mal)
        return 2
    avisos = repasa(carpeta)
    if avisos and not a.datos_revisados:
        di("NO SE LANZA: esto de la carpeta del encargo saldría hacia un servicio externo. Quítalo o, "
           "si cada aviso es inofensivo (datos de prueba), usa --datos-revisados:")
        pinta_avisos(avisos)
        return 2
    raices = []
    if a.leer and subprocess.run(["git", "config", "--global", "--get", "core.excludesFile"],
                                 stdout=subprocess.DEVNULL).returncode == 0:
        # el buscador usaría ese fichero en vez de la lista de CERRADOS, y los vería
        di("NO SE LANZA: git tiene core.excludesFile en la configuración global, y con él el "
           "buscador del ayudante no respetaría los ficheros cerrados")
        return 2
    for ruta in a.leer or []:
        real = raiz_valida(ruta)
        if not real:
            di("NO SE LANZA: %s no está dentro de las carpetas de código que se pueden abrir (%s)"
               % (ruta, ", ".join(RAICES)))
            return 2
        raices.append(real)
    titulo = a.titulo or titulo_de(carpeta)
    adjuntos = ["ENCARGO.md"] + (a.adjunto or [])
    for f in adjuntos:
        if not os.path.isfile(os.path.join(carpeta, f)):
            di("NO SE LANZA: no existe el adjunto %s" % f)
            return 2
    if not os.environ.get("OC_SIN_PANEL"):
        r = subprocess.run([sys.executable, PANEL, "asegurar"], stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT)
        di(r.stdout.decode("utf-8", "replace").strip())
    if raices:
        di("lee el código de: %s" % ", ".join(raices))
    mensaje = MENSAJE.format(donde=CON_CODIGO.format(raices=", ".join(raices)) if raices
                             else SIN_CODIGO)
    temporal = tempfile.mkdtemp(prefix="oc-encargo-")
    puesto = turno()
    empezo = time.time()
    try:
        config, xdg_config = prepara(raices, temporal)
        como, intento, modelo, sesion = persigue(a.modelo, titulo, adjuntos, carpeta,
                                                 empezo + a.minutos * 60, a.seguir, mensaje,
                                                 config, xdg_config)
    finally:
        if puesto:
            puesto.close()
        shutil.rmtree(temporal, ignore_errors=True)
    seguir = "--seguir %s%s" % (sesion, "".join(" --leer %s" % r for r in raices))
    minutos = (time.time() - empezo) / 60
    if como == "tiempo":
        di("TOPE DE TIEMPO (%d min) sin acabar" % a.minutos)
        return 6
    if como == "cupo":
        di("SIN CUPO gratuito en %s. " % modelo
           + (time.strftime("Según el servicio vuelve a las %H:%M del %d/%m.",
                            time.localtime(intento.vuelve)) if intento.vuelve
              else "El servicio no dice cuándo vuelve."))
        if sesion:
            di("Lo leído queda guardado; para seguir desde ahí: %s" % seguir)
        return 4
    if como in ("mudo", "error"):
        di("NO RESPONDE NINGUNO de los autorizados (%s).%s" % (
            ", ".join(AUTORIZADOS),
            " Lo leído queda guardado; para seguir: %s" % seguir if sesion else ""))
        reanaliza()
        return 5
    if not intento.informe.strip():
        di("ACABÓ SIN INFORME (código %s, último paso %s)" % (intento.p.returncode, intento.fin))
        for e in intento.errores[-3:]:
            di("  %s" % e)
        return 3
    ruta = os.path.join(carpeta, "INFORME.md")
    if os.path.exists(ruta):
        os.replace(ruta, os.path.join(carpeta, "INFORME.%s.md" % time.strftime(
            "%H%M%S", time.localtime(os.path.getmtime(ruta)))))
    with open(ruta, "w", encoding="utf-8") as f:
        f.write(intento.informe.rstrip() + "\n")
    di("INFORME en %s (%d caracteres, %.1f min). Contrástalo punto por punto antes de usarlo." % (
        ruta, len(intento.informe), minutos))
    return 0


def main(argv):
    if argv[:1] == ["nuevo"] and len(argv) == 2:
        return nuevo(argv[1])
    if argv[:1] == ["revisa"] and len(argv) == 2:
        avisos = repasa(os.path.realpath(argv[1]))
        pinta_avisos(avisos)
        di("%d avisos" % len(avisos))
        return 2 if avisos else 0
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("carpeta")
    p.add_argument("--titulo")
    p.add_argument("--modelo", default=MODELO)
    p.add_argument("--adjunto", action="append")
    p.add_argument("--minutos", type=int, default=60)
    p.add_argument("--datos-revisados", action="store_true")
    p.add_argument("--con-permiso", action="store_true")
    p.add_argument("--seguir")
    p.add_argument("--leer", action="append")
    a = p.parse_args(argv)
    if a.seguir and not re.match(r"^ses_[A-Za-z0-9]+$", a.seguir):
        p.error("--seguir espera un identificador ses_…")
    return lanza(a)


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        sys.exit(130)
