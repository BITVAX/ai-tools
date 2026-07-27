# bg-monitor — diseño

> Monitor de **toda la actividad de background de Claude Code**, leída de disco.
> Superset de `workflow-status` que **acabará sustituyéndolo por completo**.

- **Fecha:** 2026-07-27
- **Estado:** diseño aprobado, pendiente de plan de implementación
- **Plugin:** `bg-monitor` (marketplace `bitvax-ai`) → comandos `/bg-monitor:<cmd>`
- **Reemplaza a:** `workflow-status` (congelado durante la transición, retirado al final)

## 1. Motivación

`workflow-status` inspecciona **solo** los runs lanzados con el tool `Workflow`.
Pero Claude Code produce más actividad asíncrona en disco que un usuario querría
vigilar en un mismo sitio:

1. **Workflow runs** (lo que ya cubre `workflow-status`).
2. **Subagentes puros** — spawns del tool `Agent`/`Task` **sin** workflow.
3. **Tareas en background** — comandos `Bash(run_in_background=true)`.

`bg-monitor` es el superset que cubre las tres bajo un modelo unificado, con las
mismas capacidades que hoy tiene `workflow-status` (vista viva, histórico, deep-dive
de un agente, dashboard web) más las dos fuentes nuevas.

**Es una migración, no un hermano permanente.** `workflow-status` no se toca
(queda congelado y funcional); `bg-monitor` coexiste hasta alcanzar paridad + extras;
entonces `workflow-status` se retira y vuelve a haber un solo plugin. Por eso la
duplicación de código durante la transición es temporal y aceptable — no es el drift
que la "single-parser rule" del repo evita, es el paso intermedio de reemplazarlo.

## 2. Restricción de arquitectura que lo justifica

Los plugins **no pueden importar el código Python de otro de forma portable**:
`${CLAUDE_PLUGIN_ROOT}` apunta solo al propio dir y no se puede asumir que el
plugin hermano esté instalado. Por tanto un plugin nuevo e independiente que **no
dependa de** `workflow-status` debe **llevar su propia copia** del núcleo
reutilizable. Como el objetivo final es *sustituir* a `workflow-status`, se porta su
código entero como base de `bg-monitor` y sobre esa base se añaden las fuentes nuevas.

## 3. Modelo de datos: las tres fuentes

Las tres comparten el mismo patrón: **un transcript por agente/tarea en disco**
(la fuente de verdad de qué existe y cuándo pasó algo) **+ un cruce con el `.jsonl`
de la sesión padre** para el estado terminal y el nombre. Ninguna depende de un
reloj externo; la actividad se mide por el mtime/timestamps de los transcripts.

### 3.1 Workflow runs (ya resuelto por workflow-status)

Sin cambios respecto a lo que hace hoy `workflow-status`. Ver su `CLAUDE.md` para el
detalle (censo por `agent-*.jsonl`, `journal.jsonl` solo para `result` y orden,
`wf_*.json` final, script `.js` best-effort).

| Fichero | Rol |
|---------|-----|
| `subagents/workflows/<runId>/agent-<id>.jsonl` | censo + actividad + duración |
| `subagents/workflows/<runId>/journal.jsonl` | quién emitió `result`; orden de llegada |
| `workflows/wf_<runId>.json` | journal final (run terminado) |
| `workflows/scripts/*<runId>.js` | nombre + fases, best-effort |

### 3.2 Subagentes puros (fuente nueva) — verificado empíricamente

Ubicación: `~/.claude/projects/<cwd-encoded>/<session-id>/subagents/agent-<id>.jsonl`
**directamente bajo `subagents/`** (hay que **excluir** el subárbol
`subagents/workflows/**`, que es de los workflow runs).

- `agent-<id>.jsonl` — **formato idéntico** al de los agentes de workflow: records con
  `timestamp` ISO-8601, `agentId`, `type`, `message`, `cwd`, `sessionId`, `gitBranch`,
  `spawnDepth`. Todo el parser de transcripts, el reloj de actividad, los estados
  `running`/`silent`/`done`, el `FileCache` y el visor web **se reutilizan tal cual**.
- `agent-<id>.meta.json` — `{agentType, description, toolUseId, spawnDepth}`.
  **Más rico** que el meta de workflow: trae la `description` del Task (buen nombre
  para mostrar) y el `toolUseId` (clave para el done-detection).

**Unidad de agrupación: la sesión.** No hay `runId`. Cada sesión de Claude Code con
al menos un `subagents/agent-*.jsonl` (fuera de `workflows/`) es una "unidad", con
sus N subagentes dentro — el análogo del "run".

**Done-detection (análogo del `result` del journal):** un subagente puro está `done`
cuando existe un `tool_result` para su `toolUseId` (del `meta.json`) en el `.jsonl`
de la sesión padre (`~/.claude/projects/<cwd-encoded>/<session-id>.jsonl`).
Verificado 2026-07-27: los 4 subagentes de una sesión real tenían su `toolUseId`
presente en el `.jsonl` padre al terminar. Fallback si el padre no es legible o el
agente no ha terminado: `silent`/`running` por edad del transcript (mecánica ya
existente).

**No hay:** `journal.jsonl`, `wf_*.json`, ni script `.js`. Menos ficheros que un
workflow, no más.

### 3.3 Tareas en background (fuente nueva) — verificado empíricamente

Ubicación: `/tmp/claude-1000/<cwd-encoded>/<session-id>/tasks/<taskid>.output`.

- **Solo el `.output` crudo** (stdout+stderr combinados). **Sin sidecar** de
  metadata: no hay fichero de estado, comando ni exit code junto al `.output`.
- Info directa disponible: `taskid` (nombre de fichero), **mtime** (señal de
  actividad), tamaño, y el contenido.
- **Enriquecimiento vía la sesión padre:** el `taskid` aparece en el `.jsonl` de la
  sesión (verificado: `bta7m3awd`×16, `b7pcbg798`×2 apariciones). De ahí se saca el
  **comando** (el `tool_use` de `Bash` con `run_in_background`) y el **estado + exit
  code** (los eventos `task-notification` con `<status>completed|failed</status>` y el
  exit code). Mismo patrón de cruce que el done-detection de subagentes.

**Unidad:** la tarea es su propia unidad atómica (no agrupa sub-elementos). Se listan
por sesión y en la vista plana. Estado: `running` (sin notification de fin) / `done`
(con `completed`) / `failed` (con `failed` / exit≠0), por edad si no hay cruce.

## 4. Modelo unificado y vistas

Las tres fuentes se normalizan a un modelo común de "elemento de background" con:
`kind` (`workflow`/`subagent-session`/`task`), id, nombre/label, estado
(`running`/`silent`/`done`/`failed`), reloj de última actividad, carga (para
agentes: tool-calls + tokens), y — cuando aplica — hijos (agentes de un run/sesión).

**Las dos visiones (para las tres fuentes):**

- **Agrupado por unidad** — runs, sesiones de subagentes, y tareas, cada uno con su
  detalle. Es la vista por defecto/`:active` (lo vivo) y la del histórico.
- **Listado plano** — todos los agentes + tareas recientes cruzando sesiones/runs,
  ordenados por actividad. Cross-source.

## 5. Superficie de comandos

Prefijo fijo `/bg-monitor:` (el namespacing va atado al nombre del plugin).

| Comando | Qué hace |
|---------|----------|
| `:active` | Todo lo **vivo** ahora: runs + sesiones de subagentes + tareas con actividad reciente. Vista por defecto. |
| `:web` | Dashboard web superset (las tres fuentes, ambas visiones). |
| `:agent <id>` | Deep-dive del transcript de un agente (workflow **o** subagente puro), por id-prefix o substring de label. |
| `:workflows` | Solo los workflow runs (paridad con el `workflow-status` actual). |
| `:subagents` | Sesiones de subagentes puros (agrupado) + acceso a la plana. |
| `:tasks` | Tareas en background. |
| `:run <id>` / `:session <id>` / `:task <id>` | Detalle de una unidad concreta. |
| `:list` / `:all` | Índice / informe completo del histórico (las tres fuentes). |

(La lista exacta se afina en el plan; el principio es paridad con `workflow-status`
+ las dos fuentes nuevas + las dos visiones.)

## 6. Web (dashboard superset)

- Mismo servidor `ThreadingHTTPServer` + SPA embebida que `workflow-status`, portado.
- **Puerto :8378** durante la coexistencia (workflow-status sigue en :8377 intacto).
  Puede reclamar :8377 cuando se retire el viejo.
- Tres secciones: **workflows · sesiones de subagentes · tareas background**, más la
  vista plana. Reusa el visor de transcript por agente, el cache y el reloj de
  actividad de una capa abajo (dentro del inspector), igual que hoy.
- Se mantienen los contratos actuales: bind localhost-only + check de `Host`,
  ciclo de vida pid-less por `/api/health`, errores de datos como campo (no status),
  clipping de blobs, `?full=1`.

## 7. Alcance: solo-lectura (monitor)

`bg-monitor` es un **monitor read-only**, como `workflow-status`. No para ni mata
nada. Razón técnica: parar un workflow/subagente **no es posible desde fuera del
harness** (lo controla Claude Code con `TaskStop`, no un proceso de plugin externo);
lo único "gestionable" desde fuera sería matar una tarea `Bash` por PID. Esa acción
queda **fuera del scope inicial**, como posible fase 4 opcional. El nombre lleva
"monitor" precisamente para reflejarlo.

## 8. Testing

- Se porta la suite de `workflow-status` (281 tests) como base — sigue verde tras el
  rename (fase 0).
- `fixtures.build_tree()` se extiende con: una sesión con subagentes puros (con y sin
  `tool_result` en el padre → `done` vs `running`), un subagente `silent`, y tareas
  en background (`.output` con y sin `task-notification` en el padre → `done`/`failed`/
  `running`). Nuevas fixtures, no mocks.
- Nuevos ficheros de test por fuente (subagentes, tareas) y por vista (plana).
- Se mantiene el extra opcional `node` para los tests de la SPA (`@skipUnless`).
- Regla que se hereda: **nunca crashear con datos parciales/raros**; guardar el TIPO,
  no solo el valor; readers con `errors="replace"` + `except (OSError, ValueError)`;
  el journal/sesión padre nunca es fuente de verdad ni de reloj ni de censo — el
  censo es el transcript.

## 9. Fases (un spec global, plan por fase)

- **Fase 0 — Portar + renombrar.** Copiar `workflow-status` a `plugins/bg-monitor/`,
  renombrar plugin/comandos/constantes/tests, ajustar puerto :8378 y `VERSION`.
  **Criterio de salida:** `claude plugin validate . --strict` pasa y los 281 tests
  portados están verdes bajo el nombre nuevo. `workflow-status` intacto.
- **Fase 1 — Subagentes puros.** Discovery por sesión (excl. `workflows/`),
  done-detection por `toolUseId`→`tool_result`, ambas visiones, sección web, tests.
- **Fase 2 — Tareas background.** Discovery de `tasks/<id>.output`, enriquecimiento
  (comando/estado/exit) por cruce con la sesión, sección web, tests.
- **Fase 3 — Deprecar `workflow-status`.** Documentar el reemplazo; retirada del
  plugin viejo cuando Nacho lo decida.
- **Fase 4 (opcional, fuera de scope inicial)** — matar una tarea `Bash` por PID.

## 10. Riesgos / cosas a vigilar

- **El layout de disco es un contrato empírico, no público** (igual que hoy en
  `workflow-status`): las tres fuentes pueden cambiar con versiones del CLI. Tratar
  como lo más frágil.
- **`/tmp/claude-1000` es efímero:** las tareas background desaparecen al limpiar
  `/tmp`. El histórico de tareas es best-effort; no asumir persistencia larga.
- **Coexistencia de dos servidores web** (:8377 y :8378): el reuse por `/api/health`
  no compara versiones → puertos distintos evitan que uno sirva el dashboard del otro.
- **Duplicación temporal** del núcleo entre `workflow-status` y `bg-monitor`: aceptada
  como paso de migración; los fixes que toquen el núcleo durante la coexistencia van a
  `bg-monitor` (el viejo está congelado).
