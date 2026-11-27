---
name: opencode-helpers
description: Use when about to run opencode («oc») or hand any reading, reviewing, comparing or translating work to an outside model (hy4, beam, free models), before preparing files or typing `opencode run`; when the user says «lanza un oc», «que lo mire hy4», «externaliza», «una opinión ajena», «ayudante externo», or asks how those helpers are going, whether they hang or where to watch them; and when one returns a report, stays silent or hits «Free usage limit reached».
version: 0.2.0
---

# Encargos a modelos externos con opencode

Dos ideas mandan sobre todo lo demás: **lo que lee el ayudante sale a otra empresa**, y **su
informe es una lista de pistas, no de hechos**.

## Cuándo sí y cuándo no

- **Sí**: revisar un diff con ojos ajenos, comparar dos versiones de un módulo, buscar qué falta
  entre dos árboles, traducir lotes con formato fijo. Trabajo largo de leer y fácil de comprobar.
- **No**: lo que necesite bases de datos, ejecutar algo o datos de clientes; lo que se resuelve en
  pocas lecturas propias; decidir.
- Cada lanzamiento necesita el OK del usuario, o una orden suya vigente para ese trabajo.

## Pasos

Los scripts están en `${CLAUDE_PLUGIN_ROOT}/scripts/`.

1. `python3 ${CLAUDE_PLUGIN_ROOT}/scripts/oc-encargo.py nuevo "Título"` crea `~/oc/FECHA_titulo/`
   con un `ENCARGO.md` por rellenar y dice la ruta.
2. **No copies el código.** El ayudante lo lee donde está: decide qué carpetas abre, de las
   indexadas en claude-context (cualquier subcarpeta vale, y cuanto más acotada mejor). Si hace falta
   algo que no está en el árbol, como un diff de lo que aún no está en el repositorio, déjalo en la
   carpeta del encargo.
3. **Rellena `ENCARGO.md`**: contexto y qué decisión depende de ello · dónde está el código, con
   rutas absolutas · qué se quiere, numerado · un ejemplo real del tipo de hallazgo · qué NO es un
   hallazgo · cómo entregarlo, con «Confirmado» (`fichero:línea` y cómo comprobarlo) separado de
   «Sospechas». Si es por lotes, pide JSON con identificadores para comprobar que no falta ninguno.
4. **Lanza** con Bash en segundo plano, y nunca con `opencode run` a mano:
   `python3 ${CLAUDE_PLUGIN_ROOT}/scripts/oc-encargo.py ~/oc/FECHA_titulo --leer /ruta/al/módulo …`
5. **Contrasta cada punto** del `INFORME.md` leyendo el código o midiendo. Cuenta al usuario qué se
   confirmó, qué no y qué no se pudo comprobar. La gravedad que pone el ayudante no vale nada hasta
   contrastarla: en la primera revisión, lo «grave» no se daba y lo menor sí.

## Qué hace por ti el lanzador

Agente sin consola, escritura, web ni subayudantes, que solo llega a la carpeta del encargo y a las
de `--leer`; ningún `CLAUDE.md` ni skill; 4 encargos a la vez en toda la máquina. Dentro de las
carpetas abiertas, las claves y los datos sueltos (`.mcp.json`, `opencode.json`, `.env*`,
`.claude/`, certificados, `scripts/sources/`, Excel, volcados) y las notas para Claude
(`CLAUDE.md`, `AGENTS.md`, `memory-bank/`, que llevan claves de las bases locales) no se pueden
leer **ni salen al buscar**. Las plantillas de correo, los informes y los `.sql` sí se leen: son código, y
claude-context, que llega a todo lo indexado, ya los da. En la carpeta del encargo, lo que tú pongas
pasa un repaso de IBAN, NIF y claves; `--datos-revisados` solo tras mirar **cada** aviso.

| Salida | Qué pasó | Qué hacer |
|---|---|---|
| 0 | hay `INFORME.md` | contrastarlo |
| 2 | carpeta no permitida, datos en el encargo o modelo no autorizado | leer el motivo que da |
| 3 | acabó sin informe | leer el error que da |
| 4 | sin cupo gratuito | decir la hora a la que vuelve; después, `--seguir ses_…` |
| 5 | no responde ninguno de los autorizados | leer la tabla de modelos que deja y seguir «Modelos» |
| 6 | tope de tiempo | partir el encargo |

## Modelos

Se usan gratuitos de 1M de contexto o más. Autorizados: `opencode/hy4-flash-free` (por defecto; no
guarda ni entrena) y `opencode/beam-free` (no entrena; guarda 30 días), según opencode.

**Sin cupo gratuito** («Free usage limit reached») el servicio dice cuánto hay que esperar: el
lanzador para, da la hora y deja la conversación para seguirla con `--seguir`. Según opencode el
cupo se cuenta por conexión, y hy4 y beam dieron la misma hora, así que cambiar de modelo o insistir
es colarse por un límite declarado: no se hace. La hora es lo que dice el servicio, no una promesa:
pasan llamadas sueltas antes, y con OpenChamber no se ha visto el rechazo mientras la consola sí lo
daba. Por eso un «hola» contestado **no** prueba que haya cupo, ni un rechazo que no lo haya.

**Si un modelo se queda mudo o falla**, el lanzador sigue solo la misma conversación con el otro
autorizado. **Si no responde ninguno, se reanaliza**: lo hace él al salir con 5, y a mano es
`python3 ${CLAUDE_PLUGIN_ROOT}/scripts/oc-modelos.py --probar` (gasta una petición por modelo). Si
solo responden no autorizados, enseña la tabla y **pregunta**: es otra empresa, y varios guardan lo
que leen y entrenan con ello. Con su sí, `--modelo … --con-permiso`.

## Verlo

Un solo tmux para todas las sesiones, con una división por conversación (también las lanzadas por
otra sesión). Dile al usuario `tmux -L oc attach`. Sin tmux:
`python3 ${CLAUDE_PLUGIN_ROOT}/scripts/oc-panel.py lista`. El `tail` del fichero de salida no sirve
para saber si está parado: no enseña a los subayudantes ni los rechazos.

## Errores que ya se han cometido

| Se creyó | Es |
|---|---|
| «`--agent plan` es solo lectura» | tiene consola, web, escritura y subayudantes |
| «le digo en el encargo que no use bash» | lo usa igual; hay que quitárselo, y eso hace `lector` |
| «hay que copiarle el código» | se lee donde está con `--leer`; copiar obliga a filtrar a mano y el filtro se lleva ficheros buenos |
| «si le niego leer un fichero, no lo ve» | la búsqueda de texto sí lo ve; por eso el lanzador le da además su propia lista de exclusiones |
| «solo sale el encargo» | sin `~/.config/opencode/AGENTS.md` sale el `CLAUDE.md` global entero |
| «no contesta», «es un freno de ritmo», «vuelve a tal hora seguro» | lee el error y di lo que pone; no deduzcas la causa |
| «paso la configuración por variables de entorno» | opencode 2 usa un servicio ya abierto que no las ve; hace falta `--standalone`, y lo pone el lanzador |
| «lanzo opencode con otro directorio» | toma la carpeta de `$PWD`, no del directorio real |
| «sigue igual que ayer» | `opencode` se actualiza solo y cambia opciones, tablas y conexiones: `opencode --version` |
