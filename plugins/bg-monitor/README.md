# bg-monitor

Plugin de Claude Code para **inspeccionar toda la actividad de background**
que Claude Code deja escrita en disco, sin relanzar ni parar nada
(monitor de solo lectura). Es el **superset** de `workflow-status`: cubre
las mismas capacidades (vista viva, histórico, deep-dive de un agente,
dashboard web) más dos fuentes que `workflow-status` no ve. Ver
[«Reemplaza a `workflow-status`»](#reemplaza-a-workflow-status) más abajo.

## Las cuatro fuentes

- **Workflow runs** — lo que ya cubría `workflow-status`: runs lanzados con
  el tool `Workflow`, agrupados por `runId`, con sus agentes.
- **Subagentes puros** — spawns del tool `Agent`/`Task` **sin** pasar por
  `Workflow`. Se agrupan por la **sesión** que los lanzó (no hay `runId`);
  cada sesión con al menos un subagente es una "unidad", análoga a un run.
- **Tareas en background** — comandos `Bash(run_in_background=true)`. Cada
  tarea es su propia unidad (no agrupa nada dentro).
- **El trabajo en disco** (`:work`) — los ficheros sin commitear de un árbol.
  No es una unidad de ejecución: es lo que las otras tres **producen**.

Las tres primeras se leen del mismo sitio y con el mismo criterio: el **censo
es siempre lo que hay en disco** (transcript de agente / `.output` de tarea),
nunca el journal ni la sesión padre — esos solo aportan el estado terminal
(`result`, `task-notification`) y algo de metadata (nombre, comando). Un
agente o tarea es **silencioso** cuando tiene transcript pero lleva un rato
sin escribir y nadie registró su fin — se reporta como tal («sin noticias
hace X»), nunca como terminado por defecto.

**Y un `result` registrado tampoco es definitivo** (v0.7.0). Un agente se
puede retomar —un mensaje en cola, un `SendMessage`— y seguir escribiendo
después de que su result conste. Dar «hubo result» por veredicto permanente
lo dejaba `done` para siempre: en el árbol real, un agente que había escrito
hace **4,8 s** y seguía creciendo salía `done`, y su sesión, `0 en curso` —
el punto verde que no parpadea aunque la «última actividad» sí se actualice.
Un result deja de valer sólo si el agente ha escrito **hace poco** *y*
**después** de registrarse — las dos cosas: medido sobre esa misma sesión,
los ocho agentes habían escrito después de su result (de +12 s a +1220 s) y
seis llevaban horas terminados, porque el `tool_result` de la sesión padre se
apunta con retraso.

**Las listas se leen como un log: lo más nuevo arriba** (v0.7.0), por la
última escritura de cada agente, y cada fila lleva **su** reloj, no el de su
unidad.

**La cuarta existe porque las tres primeras comparten un punto ciego**: leen
lo que los agentes escriben *sobre sí mismos*, y ahí el silencio es ambiguo —
el `.output` de una tarea terminada se **trunca a 0 bytes**, así que «vacío y
viejo» y «corriendo en silencio» se leen igual. El trabajo producido no tiene
esa ambigüedad: si nadie ha escrito un fichero en diez minutos, nadie está
trabajando. Es también la única vista que **no** depende del layout empírico
de `~/.claude/projects`.

## Las dos vistas

Para las tres fuentes hay siempre dos maneras de mirarlas:

- **Agrupada por unidad** — un run con sus agentes, una sesión con sus
  subagentes, una tarea con su detalle. Es la vista de `:active` (lo vivo) y
  la del histórico (`:all`/`:list`).
- **Listado plano** — todos los agentes de todas las fuentes en una sola
  tabla, cruzando runs de workflow y sesiones de subagentes, ordenados por
  actividad (`:agents`).

## Comandos

| Comando | Qué hace |
|---------|----------|
| `/bg-monitor:active` | Todo lo **vivo** ahora: workflows + sesiones de subagentes + tareas con actividad reciente. |
| `/bg-monitor:list` | Índice de todos los workflow runs (histórico, dedup por `runId`). |
| `/bg-monitor:all` | Informe completo de todos los workflow runs (histórico). |
| `/bg-monitor:run <id\|nombre>` | Detalle de UN workflow run. |
| `/bg-monitor:agent <id\|label>` | Deep-dive del transcript de UN agente (workflow **o** subagente puro), vivo o histórico. |
| `/bg-monitor:subagents` | Sesiones con subagentes puros activas ahora, agrupadas por sesión. |
| `/bg-monitor:session <id\|cwd>` | Detalle de UNA sesión de subagentes puros. |
| `/bg-monitor:agents` | Listado **plano** de todos los agentes activos ahora (workflows + subagentes). |
| `/bg-monitor:tasks` | Índice de las tareas background más RECIENTES (cualquier estado), acotado a hoy y a `history_limit` (ver settings) — una tarea más antigua sigue siendo alcanzable con `:task <id>`. |
| `/bg-monitor:task <id>` | Detalle de UNA tarea background: comando, estado, exit code, cola de su `.output`. |
| `/bg-monitor:work [dir]` | Qué hay **sin commitear** en un árbol y desde cuándo nadie lo toca, con veredicto (¿trabajando o todos muertos?). |
| `/bg-monitor:exchanges [run]` | La **conversación** de todos los agentes de un run, entrelazada por tiempo. |
| `/bg-monitor:file <ruta>` | Un transcript/`.output` leído **por su ruta**, pintado como intercambios. |
| `/bg-monitor:chat <ruta>` | Resumen de una **sesión de chat**: span, primer mensaje humano, últimos N. |
| `/bg-monitor:recover <journal>` | Rescata lo que los agentes de un run muerto **ya devolvieron** (`--schema`, `--out`). |
| `/bg-monitor:web` | Monitor web (ver más abajo). |

Cada subcomando es un modo del inspector (salvo `:web`, que arranca el
servidor). Los parámetros van **después** del subcomando:

```text
/bg-monitor:active --full                # no truncar previews largos
/bg-monitor:active --active-window 3600  # seg. desde la última ESCRITURA
                                          # del run/sesión para seguir
                                          # contándolo como activo (def: 1800)
/bg-monitor:run wf_91ca6e12 --full
/bg-monitor:agent verify --run wf_91ca6e12
/bg-monitor:session a1b2c3
/bg-monitor:task bta7m3awd
```

**`:agent` busca en todos los orígenes** — workflows vivos e históricos y
sesiones con subagentes puros — y el id puede ir **abreviado** (basta el
principio, que es justo lo que imprimen las vistas: los ids salen cortados a
15 caracteres). `--run` sólo *acota* la búsqueda dentro de un run de
workflow; no hace falta. Si lo que escribes casa con varios agentes, en vez
de elegir uno te lista los candidatos con su origen y su estado.

**`:session`/`:task` funcionan igual que `:run`**: un prefijo del id (o, para
`:session`, un substring del cwd) basta; ninguna coincidencia lo explica y
lista lo que sí hay, varias coincidencias piden acotar.

El script subyacente también es ejecutable directamente (acepta los flags de
arriba más `--full`/`--json`/`--markdown`/`--root`/`--tmp-root`):

```bash
python3 scripts/bg-monitor.py --markdown --list
python3 scripts/bg-monitor.py --json --active
python3 scripts/bg-monitor.py --json --tasks
python3 scripts/bg-monitor.py --markdown --agent <id-prefix|label>
python3 scripts/bg-monitor.py --markdown --work [dir] [--idle-warn 120]
python3 scripts/bg-monitor.py --markdown --exchanges [runId] [--tail 40]
python3 scripts/bg-monitor.py --markdown --file <ruta> [--tail 24]
python3 scripts/bg-monitor.py --markdown --chat <ruta.jsonl> [--tail 6]
python3 scripts/bg-monitor.py --markdown --recover <journal.jsonl> [--schema]
```

### Las cinco vistas absorbidas de los scripts sueltos

`:work`, `:exchanges`, `:file`, `:chat` y `:recover` vienen de cinco helpers
`.mjs` que vivían sueltos en un proyecto (`watch-work`, `watch-agents`,
`peek-agent`, `peek-chat`, `recover-workflow-journal`). Al traerlos aquí se
dejó fuera **el bucle de polling** de los dos primeros: el inspector es
one-shot a propósito y el papel de «en vivo» lo hace el dashboard web, que ya
refresca solo. Lo que se conserva de cada uno es lo que ninguna otra vista
sabía hacer.

### `/bg-monitor:web` — monitor en el navegador

Servidor web local (stdlib, sin dependencias) con dashboard en vivo, superset
de las tres fuentes: runs de workflow, sesiones de subagentes puros y tareas
background, con ambas vistas (agrupada + plana) y el transcript completo de
cada agente, refrescado cada 2 s.

- `/bg-monitor:web` — arranca (o reutiliza) el servidor y da la URL (por
  defecto **`http://127.0.0.1:8378`**).
- `/bg-monitor:web stop` — lo para.
- `/bg-monitor:web --port 9000 --root /otro/projects --tmp-root /otro/tmp` —
  puerto/datos alternativos.

También se puede lanzar a mano: `python3 scripts/bg-web.py` (foreground) o
`--ensure` (background).

**Puerto :8378, no :8377.** `workflow-status` sigue sirviendo en `:8377`; los
dos monitores pueden convivir arrancados a la vez sin pisarse.

## El skill

El plugin trae un skill (`skills/bg-monitor/SKILL.md`) que Claude invoca solo
cuando detecta preguntas del tipo «¿qué hay corriendo en background?», «¿sigue
vivo mi workflow?», «qué agentes hay activos» — sin que haga falta teclear el
slash command. Prioriza los comandos como interfaz; solo cae al script
directo (`bg-monitor.py`) para scripting, un flag no cubierto por ningún
comando, o parsear JSON.

## Cómo funciona (origen de datos)

Lee, sin dependencias externas (Python 3 stdlib), los ficheros que el CLI
persiste por sesión bajo `~/.claude/projects/<cwd-encoded>/<session-id>/`
(y, para las tareas background, `tasks/<taskid>.output` bajo el tmp del SO):

| Fichero | Fuente | Contenido |
|---------|--------|-----------|
| `workflows/wf_<runId>.json` | workflow | journal FINAL: estado global + `workflowProgress[]` (se escribe al **terminar/abortar**) |
| `subagents/workflows/<runId>/journal.jsonl` | workflow | journal VIVO (`started`/`result`, **sin fechas**); solo hand-offs, escrito por la sesión que lanzó el run — **ni es el censo ni sirve de reloj**: aporta quién dio `result` y el orden de llegada, poco más |
| `subagents/workflows/<runId>/agent-<id>.jsonl` | workflow | transcript tool-a-tool de cada agente — **el censo** de un run vivo (un fichero = un agente) y **el reloj** (crece cada pocos segundos mientras trabaja) |
| `workflows/scripts/*<runId>.js` | workflow | el script del workflow (nombre y fases), best-effort |
| `subagents/agent-<id>.jsonl` (fuera de `subagents/workflows/`) | subagente puro | mismo formato que el de workflow — mismo parser, mismo reloj, mismos estados |
| `subagents/agent-<id>.meta.json` | subagente puro | `agentType`, `description` (la tarea encargada) y `toolUseId` — la clave para el done-detection |
| `<session-id>.jsonl` (la sesión padre) | subagente puro / tarea | se cruza para el done-detection: un subagente está terminado si su `toolUseId` tiene `tool_result` ahí; una tarea saca su comando y su `task-notification` (estado + exit code) del mismo fichero |
| `tasks/<taskid>.output` | tarea background | stdout+stderr crudo de un `Bash(run_in_background=true)`; sin sidecar de estado — el estado se cruza con la sesión padre de arriba |

Un subagente puro también deja su `.output` bajo ese mismo `tasks/`, pero con
el `agentId` completo como nombre (`a` + 16 hex = 17 caracteres, frente a los
ids cortos de una tarea Bash real) — `:tasks`/`:task` lo excluyen del censo:
no es una tarea, y `:subagents`/`:agents` ya lo enseñan.

El histórico de workflows (`--all`/`--list`) deduplica por `runId` quedándose
con el journal escrito más recientemente, así un run reanudado reemplaza al
registro viejo en vez de duplicar o mostrar el estado obsoleto.

**Este layout es empírico, no un contrato público.** Nadie lo documenta como
API estable del CLI — se descubrió leyendo lo que Claude Code escribe hoy en
disco, y puede cambiar con versiones futuras del CLI sin aviso. Es la pieza
más frágil del plugin: si algo deja de encajar tras actualizar Claude Code,
empezar por comparar contra un árbol real bajo `~/.claude/projects/`.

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
history_limit: 30
task_running_sec: 300
---

Notas propias del usuario (opcional, no se procesan).
```

| Campo | Qué controla | Por defecto |
|-------|--------------|-------------|
| `port` | Puerto de `/bg-monitor:web` (`bg-web.py`) | `8378` |
| `active_window_sec` | Ventana de "actividad reciente" para contar un run/sesión/tarea como activo | `1800` (30 min) |
| `agent_silent_sec` | Segundos sin escribir para que un agente pase a "sin noticias" | `600` (10 min) |
| `tmp_root` | Base alternativa de las tareas background (`/tmp/claude-*`); un valor con `..` (path traversal) se rechaza y cae al autodetectado | autodetectar |
| `history_limit` | Tope de tareas background que `:tasks` y el dashboard enriquecen/enseñan a la vez (las más recientes; una tarea fuera del tope sigue alcanzable por id vía `:task`) | `30` |
| `task_running_sec` | Segundos sin escribir su `.output` para que una tarea SIN `<task-notification>` deje de contarse como "▶ en curso" y pase a "◌ finalizada" (estado neutro: terminó o se abandonó, no sabemos cómo) | `300` (5 min) |

**Precedencia: un flag de línea de comandos explícito SIEMPRE gana al settings
file, y el settings file gana al valor de fábrica.** `bg-monitor.py
--active-window 60` o `/bg-monitor:active --active-window 60` anulan lo que
diga `active_window_sec` en el fichero, aunque exista; el fichero sólo entra
en juego cuando no se pasa el flag.

**El servidor web (`/bg-monitor:web`) sólo lee el fichero de settings al
ARRANCAR — los SEIS campos, no sólo `port`.** Editar `port`,
`active_window_sec`, `agent_silent_sec`, `history_limit` o
`task_running_sec` no mueve un servidor ya en marcha
(el CLI, en cambio, relee el fichero en cada invocación: no hace falta
reiniciar nada para que `/bg-monitor:active` recoja un cambio). Para que el
servidor web recoja cualquier cambio del fichero hay que pararlo
(`/bg-monitor:web stop`) y volver a arrancarlo (`/bg-monitor:web`).

## Modos de salida

- `--markdown` (el que usan los comandos `/bg-monitor:*`): tablas y
  cabeceras que la UI de Claude Code renderiza.
- por defecto: salida de terminal con cajas/colores ANSI.
- `--json`: estructura completa para consumo programático.

## Multiplataforma

Todo el acceso a rutas usa `os.path` (nunca separadores a mano) y la base de
las tareas background se localiza haciendo glob de `claude-*` bajo el tmp del
sistema operativo (nunca un `/tmp` fijo ni `os.getuid()`, que no existe en
Windows) — `--tmp-root`/`tmp_root` son la vía para apuntarlo a otro sitio si
el autodetectado falla. Funciona igual en Linux y Windows; pura stdlib de
Python 3, sin dependencias externas.

## Reemplaza a `workflow-status`

`bg-monitor` nace como el **superset** que sustituye a `workflow-status`: es
literalmente su código portado (mismo `FileCache`, mismo `ThreadingHTTPServer`,
mismas convenciones defensivas de lectura) más las dos fuentes nuevas.
`workflow-status` queda **congelado** durante la transición — sigue instalado
y funcional, pero sin desarrollo nuevo — y ambos plugins conviven a propósito
en el marketplace mientras se confirma que `bg-monitor` tiene paridad más los
extras en uso real. La retirada de `workflow-status` (quitarlo de
`marketplace.json` y borrar `plugins/workflow-status/`) queda a criterio de
Nacho — no está automatizada ni es parte de este cambio.
