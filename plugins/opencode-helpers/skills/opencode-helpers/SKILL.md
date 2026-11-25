---
name: opencode-helpers
description: Use when about to run opencode («oc») or hand any reading, reviewing, comparing or translating work to an outside model (hy4, beam, free models), before preparing files or typing `opencode run`; when the user says «lanza un oc», «que lo mire hy4», «externaliza», «una opinión ajena», «ayudante externo», or asks how those helpers are going, whether they hang or where to watch them; and when one returns a report, stays silent or hits «Free usage limit reached».
version: 0.1.0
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
2. **Copia solo el código** que hace falta: sin `.svn`/`.git`, datos, informes ni Excel. En los
   módulos de cliente, mira plantillas de contratos, informes y correos: llevan IBAN, NIF y teléfonos.
3. **Rellena `ENCARGO.md`**: contexto y qué decisión depende de ello · qué hay en cada carpeta · qué
   se quiere, numerado · un ejemplo real del tipo de hallazgo · qué NO es un hallazgo · cómo
   entregarlo, con «Confirmado» (`fichero:línea` y cómo comprobarlo) separado de «Sospechas».
   Si es por lotes, pide JSON con identificadores para comprobar que no falta ninguno.
4. **Lanza** con Bash en segundo plano, y nunca con `opencode run` a mano:
   `python3 ${CLAUDE_PLUGIN_ROOT}/scripts/oc-encargo.py ~/oc/FECHA_titulo`
5. **Contrasta cada punto** del `INFORME.md` leyendo el código o midiendo. Cuenta al usuario qué se
   confirmó, qué no y qué no se pudo comprobar. La gravedad que pone el ayudante no vale nada hasta
   contrastarla: en la primera revisión, lo «grave» no se daba y lo menor sí.

## Qué hace por ti el lanzador

Agente sin consola, escritura, web ni subayudantes, encerrado en su carpeta; ningún `CLAUDE.md` ni
skill; aviso de IBAN, NIF, claves y ficheros de datos antes de lanzar; 4 encargos a la vez en toda
la máquina. `--datos-revisados` solo tras mirar **cada** aviso. El único buscador externo es
claude-context, que llega a **todo** el código indexado: dilo al usuario si el encargo es delicado.

| Salida | Qué pasó | Qué hacer |
|---|---|---|
| 0 | hay `INFORME.md` | contrastarlo |
| 2 | carpeta o datos que no deben salir | limpiar la copia |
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
| «solo sale el encargo» | sin `~/.config/opencode/AGENTS.md` sale el `CLAUDE.md` global entero |
| «no contesta», «es un freno de ritmo», «vuelve a tal hora seguro» | lee el error y di lo que pone; no deduzcas la causa |
| «paso la configuración por variables de entorno» | opencode 2 usa un servicio ya abierto que no las ve; hace falta `--standalone`, y lo pone el lanzador |
| «lanzo opencode con otro directorio» | toma la carpeta de `$PWD`, no del directorio real |
| «sigue igual que ayer» | `opencode` se actualiza solo y cambia opciones, tablas y conexiones: `opencode --version` |
