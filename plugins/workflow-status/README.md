# workflow-status

Plugin de Claude Code para **inspeccionar el estado de los workflows** lanzados
con el `Workflow` tool (multi-agente). Aporta los comandos
**`/workflow-status:active`**, **`:list`**, **`:all`**, **`:run`**, **`:agent`**
y **`:web`**.

## Qué muestra

- **Índice** de todos los runs (estado, agentes, duración, inicio, nombre).
- **Progreso por fase** — siempre todas las fases, con hechas/total y estado
  (✅ completa · ▶ en curso · ⏳ pendiente · ◐ parcial).
- **Tareas terminadas** + la acción/resultado de cada agente.
- **Qué queda** (en cola / bloqueados) y **qué se está haciendo** (en curso).
- **Resumen del journal** del agente en curso (traza tool-a-tool + último
  texto). Si no hay ninguno vivo, resume el último agente finalizado.

Funciona igual con workflows **vivos** (journal actualizándose) que
**inactivos** (`completed` / `aborted` / `failed`).

## Uso

Cada subcomando es un modo del inspector. `:active` muestra **solo el/los
workflow(s) activos en vivo** — lo que corre AHORA mismo, reconstruido del journal
vivo; si no hay ninguno, una sola línea lo dice. El histórico queda en `:all` /
`:list`.

En `:active`, **cada agente** (terminado o en curso) muestra su **tipo**
(`agentType`), su **duración** (los terminados el total; los en curso el tiempo
transcurrido), la **carga** (nº de tool-calls + out-tokens) y su **última tool /
acción en curso**. La duración se reconstruye del transcript del agente porque el
journal vivo no lleva timestamps. Debajo se listan las **fases** del workflow
como plan; los agentes aún no arrancados no se listan (se crean dinámicamente).

```text
/workflow-status:active            # SOLO lo activo en vivo (o "nada activo")
/workflow-status:list              # índice de todos los runs (dedup por runId)
/workflow-status:all               # informe completo de todos los runs (histórico)
/workflow-status:run <id|nombre>   # detalle de un run concreto
/workflow-status:agent <id|label>  # deep-dive del journal de un agente
```

Los parámetros van **después** del subcomando, p.ej.:

```text
/workflow-status:active --full                # no truncar previews largos
/workflow-status:active --active-window 3600  # antigüedad máx. (seg) para contar
                                              # un run como activo (def: 1800)
/workflow-status:run wf_91ca6e12 --full
/workflow-status:agent verify --run wf_91ca6e12
```

El script subyacente también es ejecutable directamente (acepta los flags
`--active`/`--list`/`--all`/`--run`/`--agent`/`--full`/`--json`):

```bash
python3 scripts/workflow-status.py --markdown --list
python3 scripts/workflow-status.py --json --run <id>      # salida machine-readable
```

### `/workflow-status:web` — monitor en el navegador

Servidor web local (stdlib, sin dependencias) con dashboard en vivo:
runs activos e históricos, fases, agentes y el transcript completo de cada
agente (tools, argumentos, resultados y textos), refrescado cada 2 s.

- `/workflow-status:web` — arranca (o reutiliza) el servidor y da la URL
  (por defecto `http://127.0.0.1:8377`).
- `/workflow-status:web stop` — lo para.
- `/workflow-status:web --port 9000 --root /otro/projects` — puerto/datos
  alternativos.

También se puede lanzar a mano:
`python3 scripts/workflow-web.py` (foreground) o `--ensure` (background).

## Cómo funciona (origen de datos)

Lee, sin dependencias externas (Python 3 stdlib), los ficheros que el CLI
persiste por sesión bajo `~/.claude/projects/<cwd>/<session>/`:

| Fichero | Contenido |
|---------|-----------|
| `workflows/wf_<runId>.json` | journal FINAL: estado global + `workflowProgress[]` (se escribe al **terminar/abortar**) |
| `subagents/workflows/<runId>/journal.jsonl` | journal **VIVO** (eventos `started`/`result`) — base de la vista en vivo de los runs activos |
| `subagents/workflows/<runId>/agent-<id>.jsonl` | transcript tool-a-tool de cada agente |

El histórico (`--all`/`--list`) deduplica por `runId` quedándose con el journal
escrito más recientemente, así un run reanudado reemplaza al registro viejo en
vez de duplicar o mostrar el estado obsoleto. El discriminador de "journal real"
es el contenido (`runId` + `workflowProgress`), no el nombre del fichero.

## Modos de salida

- `--markdown` (el que usan los comandos `/workflow-status:*`): tablas y
  cabeceras que la UI de Claude Code renderiza.
- por defecto: salida de terminal con cajas/colores ANSI.
- `--json`: estructura completa para consumo programático.
