# workflow-tools

Plugin de Claude Code para **inspeccionar el estado de los workflows** lanzados
con el `Workflow` tool (multi-agente). Aporta el comando **`/workflow-status`**.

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

```
/workflow-status                 # workflow activo si lo hay, si no el más reciente
/workflow-status --list          # índice de todos los runs
/workflow-status --active        # sólo los que están corriendo
/workflow-status --run <id|nombre>
/workflow-status --agent <id|label>   # deep-dive del journal de un agente
/workflow-status --all
/workflow-status --full          # no truncar previews largos
```

El script subyacente también es ejecutable directamente:

```bash
python3 scripts/workflow-status.py --markdown --list
python3 scripts/workflow-status.py --json --run <id>      # salida machine-readable
```

## Cómo funciona (origen de datos)

Lee, sin dependencias externas (Python 3 stdlib), los ficheros que el CLI
persiste por sesión bajo `~/.claude/projects/<cwd>/<session>/`:

| Fichero | Contenido |
|---------|-----------|
| `workflows/wf_<runId>.json` | journal: estado global + `workflowProgress[]` (un entry por agente) |
| `subagents/workflows/<runId>/agent-<id>.jsonl` | transcript tool-a-tool de cada agente |

El discriminador de "journal real" es el contenido (`runId` + `workflowProgress`),
no el nombre del fichero.

## Modos de salida

- `--markdown` (el que usa `/workflow-status`): tablas y cabeceras que la UI de
  Claude Code renderiza.
- por defecto: salida de terminal con cajas/colores ANSI.
- `--json`: estructura completa para consumo programático.
