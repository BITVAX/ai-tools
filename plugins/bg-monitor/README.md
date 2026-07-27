# bg-monitor

Plugin de Claude Code para **inspeccionar el estado de los workflows** lanzados
con el `Workflow` tool (multi-agente). Aporta los comandos
**`/bg-monitor:active`**, **`:list`**, **`:all`**, **`:run`**, **`:agent`**
y **`:web`**.

## Qué muestra

- **Índice** de todos los runs (estado, agentes, duración, inicio, nombre).
- **Progreso por fase** — siempre todas las fases, con hechas/total y estado
  (✅ completa · ▶ en curso · ⏳ pendiente · ◐ parcial).
- **Tareas terminadas** + la acción/resultado de cada agente.
- **Qué queda** (en cola / bloqueados) y **qué se está haciendo** (en curso).
- **Resumen del transcript** del agente en curso (traza tool-a-tool + último
  texto). Si no hay ninguno vivo, resume el último agente finalizado.

Funciona igual con workflows **vivos** (agentes escribiendo su transcript) que
**inactivos** (`completed` / `aborted` / `failed`).

## Uso

Cada subcomando es un modo del inspector (salvo `:web`, que levanta el monitor en
el navegador — ver más abajo). `:active` muestra **solo el/los
workflow(s) activos en vivo** — lo que corre AHORA mismo, reconstruido de los
**transcripts** de sus agentes; si no hay ninguno, una sola línea lo dice. El
histórico queda en `:all` / `:list`.

En `:active`, **cada agente** muestra su **tipo** (`agentType`), su **duración**
(los terminados el total; los en curso el tiempo transcurrido), la **carga** (nº
de tool-calls + out-tokens), su **última tool / acción en curso** y la **tarea
que se le encargó**. La duración se reconstruye del transcript del agente porque
el journal vivo no lleva timestamps. Debajo se listan las **fases** del workflow
como plan; los agentes aún no arrancados no se listan (se crean dinámicamente).

Los agentes de un run vivo se cuentan **por su transcript en disco**
(`agent-<id>.jsonl`), no por el journal, y salen en **tres** estados:

- **✅ terminado** — el journal registró su `result`.
- **▶ en curso** — está escribiendo.
- **💤 sin noticias** — tiene transcript, nadie anotó su `result` y lleva más de
  10 min sin escribir. **No** significa que haya muerto: puede llevar 12 min
  dentro de una sola tool-call, o haber terminado sin que nadie lo apuntase. Se
  dice lo que consta («sin escribir hace X»), no un diagnóstico; y no cuenta
  como terminado ni empuja la barra de progreso.

Un run con **0 en curso y N sin noticias** delata casi siempre un journal
congelado: quien lo escribe es la sesión que lanzó el workflow, y deja de
escribir para siempre si esa sesión cambia de directorio (p.ej. al entrar o
salir de un worktree de git). Antes, enumerar los agentes desde ese journal
pintaba agentes fantasma «activo 3h08m» que en realidad habían terminado hacía
horas, y escondía a los que arrancaron después de la congelación.

```text
/bg-monitor:active            # SOLO lo activo en vivo (o "nada activo")
/bg-monitor:list              # índice de todos los runs (dedup por runId)
/bg-monitor:all               # informe completo de todos los runs (histórico)
/bg-monitor:run <id|nombre>   # detalle de un run concreto
/bg-monitor:agent <id|label>  # deep-dive del journal de UN agente
/bg-monitor:web               # monitor web local (ver más abajo)
```

**`:agent` busca en todos los runs, vivos e históricos**, y el id puede ir
**abreviado**: basta el principio, que es justo lo que puedes copiar de las
vistas (imprimen el agentId cortado a 15 caracteres). `--run` sólo *acota* la
búsqueda; no hace falta. Si lo que escribes casa con varios agentes, en vez de
elegir uno te lista los candidatos con su run y su estado.

Los parámetros van **después** del subcomando, p.ej.:

```text
/bg-monitor:active --full                # no truncar previews largos
/bg-monitor:active --active-window 3600  # segundos desde la última ESCRITURA
                                          # del run para seguir contándolo
                                          # como activo (def: 1800)
/bg-monitor:run wf_91ca6e12 --full
/bg-monitor:agent verify --run wf_91ca6e12
```

**Qué mide la ventana de `--active-window`:** la última vez que el run
**escribió algo** — lo más nuevo entre el journal vivo y los transcripts de sus
agentes —, no el mtime del journal. El journal vivo sólo se toca en los
*hand-off* entre agentes (`started`/`result`), así que un run con un único agente
trabajando lleva horas sin tocarlo aunque esté a pleno rendimiento (medido en
el árbol real: journal parado 3634 s mientras el run escribía hacía 2 s). Con la
escritura real como señal, esos runs ya no desaparecen de `:active`. Límite
conocido: un agente atascado dentro de **una sola** tool-call no escribe nada y
sí acaba cayéndose de la lista.

El script subyacente también es ejecutable directamente (acepta los flags
`--active`/`--list`/`--all`/`--run`/`--agent`/`--full`/`--json`):

```bash
python3 scripts/bg-monitor.py --markdown --list
python3 scripts/bg-monitor.py --json --run <id>      # salida machine-readable
```

### `/bg-monitor:web` — monitor en el navegador

Servidor web local (stdlib, sin dependencias) con dashboard en vivo:
runs activos e históricos, fases, agentes y el transcript completo de cada
agente (tools, argumentos, resultados y textos), refrescado cada 2 s.

- `/bg-monitor:web` — arranca (o reutiliza) el servidor y da la URL
  (por defecto `http://127.0.0.1:8378`).
- `/bg-monitor:web stop` — lo para.
- `/bg-monitor:web --port 9000 --root /otro/projects` — puerto/datos
  alternativos.

Cuatro vistas, cada una con su URL (el hash es navegable y compartible):

| Vista | Ruta | Qué enseña |
|-------|------|------------|
| dashboard | `#/` | tarjetas de los runs activos (tiempo en curso, última actividad, chips de fases) + tabla del histórico |
| run | `#/run/<id>` | las fases como stepper —o, si el workflow no declara ninguna, el progreso por agentes— y la fila de cada agente con tipo, carga, última tool y su tarea asignada; los que llevan rato sin escribir salen como «sin noticias» |
| agente | `#/run/<id>/agent/<aid>` | transcript completo tool a tool, con auto-scroll para seguirlo en vivo |
| script | `#/run/<id>/script` | el `.js` del workflow tal cual se persistió, numerado y con resaltado |

**Visor del script.** El enlace «📜 ver script» de la cabecera del run abre el
fichero `workflows/scripts/*<runId>.js` que Claude Code guardó: es la fuente real
de las fases y del nombre del workflow. No todos los runs lo conservan; cuando
falta, en vez del enlace aparece la etiqueta «sin script» explicando por qué (y
no se inventa nada). Esta vista **no** entra en el refresco de 2 s —un `.js`
puede ocupar decenas de KB—: se carga una vez al entrar.

**Filtro del histórico.** Encima de la tabla hay una caja de búsqueda (por nombre
o por uid) y un desplegable de estados; filtran en el cliente, sin recargar, y el
contador dice cuántos runs quedan a la vista («7 de 18»).

También se puede lanzar a mano:
`python3 scripts/bg-web.py` (foreground) o `--ensure` (background).

## Cómo funciona (origen de datos)

Lee, sin dependencias externas (Python 3 stdlib), los ficheros que el CLI
persiste por sesión bajo `~/.claude/projects/<cwd>/<session>/`:

| Fichero | Contenido |
|---------|-----------|
| `workflows/wf_<runId>.json` | journal FINAL: estado global + `workflowProgress[]` (se escribe al **terminar/abortar**) |
| `subagents/workflows/<runId>/journal.jsonl` | journal **VIVO** (eventos `started`/`result`, **sin fechas**); sólo se escribe en los hand-off entre agentes y lo escribe la sesión que lanzó el run, así que **ni es el censo ni sirve de reloj**: aporta quién dio `result` y poco más |
| `subagents/workflows/<runId>/agent-<id>.jsonl` | transcript tool-a-tool de cada agente. Un fichero = un agente: es **el censo** de un run vivo, y como crece cada pocos segundos, también **el reloj** (la señal real de que el run sigue trabajando) |
| `workflows/scripts/*<runId>.js` | el script del workflow (nombre y fases) — lo que enseña el visor de `:web` cuando el run lo conservó |

El histórico (`--all`/`--list`) deduplica por `runId` quedándose con el journal
escrito más recientemente, así un run reanudado reemplaza al registro viejo en
vez de duplicar o mostrar el estado obsoleto. El discriminador de "journal real"
es el contenido (`runId` + `workflowProgress`), no el nombre del fichero.

## Configuración — `.claude/bg-monitor.local.md`

El plugin admite settings por-proyecto siguiendo el patrón estándar de Claude
Code: un fichero `.claude/bg-monitor.local.md` en la raíz del proyecto desde el
que se lanza el CLI o el servidor web, con frontmatter YAML entre `---`. Es
**gestionado a mano por el usuario y nunca se versiona** (el repo lo ignora en
`.gitignore`, `.claude/*.local.md`).

Plantilla (todos los campos son opcionales; falta uno o el fichero entero →
valor por defecto de fábrica):

```markdown
---
port: 8378
active_window_sec: 1800
agent_silent_sec: 600
tmp_root: /ruta/opcional/a/un/tmp-root-alternativo
---

Notas propias del usuario (opcional, no se procesan).
```

| Campo | Qué controla | Por defecto |
|-------|--------------|-------------|
| `port` | Puerto de `/bg-monitor:web` (`bg-web.py`) | `8378` |
| `active_window_sec` | Ventana de "actividad reciente" para contar un run/sesión como activo | `1800` (30 min) |
| `agent_silent_sec` | Segundos sin escribir para que un agente pase a "sin noticias" | `600` (10 min) |
| `tmp_root` | Base alternativa de las tareas background (`/tmp/claude-*`); un valor con `..` (path traversal) se rechaza y cae al autodetectado | autodetectar |

**Precedencia: un flag de línea de comandos explícito SIEMPRE gana al settings
file, y el settings file gana al valor de fábrica.** `bg-monitor.py
--active-window 60` o `/bg-monitor:active --active-window 60` anulan lo que
diga `active_window_sec` en el fichero, aunque exista; el fichero sólo entra
en juego cuando no se pasa el flag.

**El servidor web (`/bg-monitor:web`) sólo lee el fichero de settings al
ARRANCAR — los CUATRO campos, no sólo `port`.** Editar `port`,
`active_window_sec` o `agent_silent_sec` no mueve un servidor ya en marcha
(el CLI, en cambio, relee el fichero en cada invocación: no hace falta
reiniciar nada para que `/bg-monitor:active` recoja un cambio). Para que el
servidor web recoja cualquier cambio del fichero hay que pararlo
(`/bg-monitor:web stop`) y volver a arrancarlo (`/bg-monitor:web`).

## Modos de salida

- `--markdown` (el que usan los comandos `/bg-monitor:*`): tablas y
  cabeceras que la UI de Claude Code renderiza.
- por defecto: salida de terminal con cajas/colores ANSI.
- `--json`: estructura completa para consumo programático.
