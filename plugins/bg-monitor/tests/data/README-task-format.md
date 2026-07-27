# Formato real de las tareas en background (verificado 2026-07-27)

Fuente empírica: barrido de **1313 `task-notification` reales** en
`~/.claude/projects/-home-*/<session>.jsonl` de este equipo. Esta nota es el
contrato contra el que se escriben el parser (Task 11) y sus tests. El layout es
**empírico, no un contrato público** — puede cambiar con versiones del CLI.

## Dónde vive una tarea

- **Salida:** `/tmp/claude-<uid>/<cwd-encoded>/<session-id>/tasks/<taskid>.output`
  — un único fichero de texto (stdout+stderr combinados). **Sin sidecar** de
  metadata. `<uid>` = uid del usuario (`os.getuid()`), p.ej. `claude-1000`.
- **Estado/nombre:** en el `.jsonl` de la sesión padre
  (`~/.claude/projects/<cwd-encoded>/<session-id>.jsonl`), como eventos de
  notificación (ver abajo). El `taskid` NO está en el nombre de ningún fichero
  del `.jsonl`; se cruza por el contenido.

## El evento de notificación

Un record del `.jsonl` de la sesión con un campo **`content` de tipo string**
que contiene un bloque `<task-notification>`. (En los dumps observados el record
es `type:"queue-operation"`, pero el discriminante FIABLE es «`content` es str y
contiene `<task-notification>`», no el `type`.) Estructura:

```
<task-notification>
<task-id>bvj9kgbqx</task-id>
<tool-use-id>toolu_01LgB1UWS6x8q24zbQGuiQR5</tool-use-id>
<output-file>/tmp/claude-1000/-home-nacho-git-bitvax-monitor/<session>/tasks/bvj9kgbqx.output</output-file>
<status>completed</status>
<summary>Background command "Get web root disk usage" completed (exit code 0)</summary>
</task-notification>
```

Campos (extraer por regex sobre el texto, NO son JSON):
- `<task-id>` — el taskid (= basename del `.output` sin extensión).
- `<tool-use-id>` — el id del `tool_use` de `Bash` que lanzó la tarea. Cruzarlo
  con ese `tool_use` en la misma sesión da `input.command` (el comando crudo) y
  `input.description`. **Puede faltar** (ver `stopped`).
- `<output-file>` — ruta absoluta del `.output` (redundante con la ubicación).
- `<status>` — ver vocabulario abajo.
- `<summary>` — texto humano `Background command "<description>" <...>`. El
  texto entre comillas es el `description` del tool Bash (buen label de display).

## Vocabulario de `<status>` (conteos reales)

| status | n | exit code en el summary | mapear a estado |
|--------|---|-------------------------|-----------------|
| `completed` | 945 | sí: `completed (exit code N)` | `done` |
| `failed` | 197 | sí: `failed with exit code N` | `failed` |
| `killed` | 158 | **no**: `was stopped` | `failed` (o `killed`) |
| `stopped` | 1 | **no**: summary largo explicativo | `failed` (o `stopped`) |

**Sin ninguna notificación para un `.output`** → la tarea sigue `running`
(o quedó huérfana; si su `.output` no crece hace rato, es silencio, no fin —
mismo principio que los subagentes).

## Exit code: dos fraseos, no uno

El parser debe cubrir AMBOS (y aceptar negativos):
- `completed`: `... (exit code 0)`  → regex `\(exit code (-?\d+)\)`
- `failed`:    `... failed with exit code 1` → regex `exit code (-?\d+)`

Un regex único `exit code (-?\d+)` captura los dos casos (con o sin paréntesis).
Exit codes vistos: `0, 1, 2, 127, 255`. `killed`/`stopped` **no traen exit code**
→ `exit = None`.

Ejemplos verbatim (para asserts de tests):
- completed: `Background command "Get web root disk usage" completed (exit code 0)`
- failed:    `Background command "Install module and run tests on bonart_copia" failed with exit code 1`
- killed:    `Background command "Start Odoo for UI verification" was stopped`
- stopped:   `No completion record was found for this background shell command from the previous session. It may have been stopped (via the UI, Monitor timeout, or agent teardown — these leave no transcript marker)…`

## Texto de lanzamiento (alternativa al cruce por tool-use-id)

El `tool_result` del `Bash(run_in_background=true)` contiene el texto
`Command running in background with ID: <taskid>` → su `tool_use_id` → el `Bash`
tool_use → `input.command`. Es una segunda vía para taskid→comando, pero como la
`task-notification` YA trae `<tool-use-id>`, el cruce directo notification→tool_use
es el camino primario; esta vía es el fallback si falta el `<tool-use-id>`.
