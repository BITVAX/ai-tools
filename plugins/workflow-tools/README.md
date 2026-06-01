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

Por defecto muestra **solo el/los workflow(s) activos en vivo** — lo que está
corriendo AHORA mismo, reconstruido desde el journal vivo. Si no hay ninguno
activo, una sola línea lo dice; el histórico de runs terminados queda detrás de
`--all` / `--list`.

```
/workflow-status                 # SOLO lo activo en vivo (o "nada activo")
/workflow-status --all           # informe completo de todos los runs (histórico)
/workflow-status --list          # índice de todos los runs (deduplicado por runId)
/workflow-status --active        # igual que el default: lo que corre ahora
/workflow-status --run <id|nombre>
/workflow-status --agent <id|label>     # deep-dive del journal de un agente
/workflow-status --full          # no truncar previews largos
/workflow-status --active-window <seg>  # antigüedad máx. del journal vivo para
                                        # contar un run como activo (def: 1800)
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
| `workflows/wf_<runId>.json` | journal FINAL: estado global + `workflowProgress[]` (se escribe al **terminar/abortar**) |
| `subagents/workflows/<runId>/journal.jsonl` | journal **VIVO** (eventos `started`/`result`) — base de la vista en vivo de los runs activos |
| `subagents/workflows/<runId>/agent-<id>.jsonl` | transcript tool-a-tool de cada agente |

El histórico (`--all`/`--list`) deduplica por `runId` quedándose con el journal
escrito más recientemente, así un run reanudado reemplaza al registro viejo en
vez de duplicar o mostrar el estado obsoleto. El discriminador de "journal real"
es el contenido (`runId` + `workflowProgress`), no el nombre del fichero.

## Modos de salida

- `--markdown` (el que usa `/workflow-status`): tablas y cabeceras que la UI de
  Claude Code renderiza.
- por defecto: salida de terminal con cajas/colores ANSI.
- `--json`: estructura completa para consumo programático.
