---
description: Índice de todas las tareas BACKGROUND (Bash run_in_background=true) encontradas en disco — comando, estado, exit code, actividad y tamaño, cualquier estado
argument-hint: "[--tmp-root <dir>] [--active-window <seg>]"
allowed-tools: Bash(python3:*), Bash(py:*), Bash(python:*)
---

# Tareas background

Informe del inspector (ya viene en Markdown). Censo de **todas las tareas
lanzadas con `Bash(run_in_background=true)` encontradas en disco**, sea cual
sea su estado (en curso / terminada / fallida) — el histórico completo. Para
sólo las que corren AHORA mismo usa `/bg-monitor:active`; para el detalle de
UNA tarea concreta (con la cola de su salida) usa `/bg-monitor:task <id>`.

Argumentos recibidos: `$ARGUMENTS`

!`py -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/bg-monitor.py" --markdown --tasks $ARGUMENTS 2>/dev/null || python3 -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/bg-monitor.py" --markdown --tasks $ARGUMENTS 2>/dev/null || python -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/bg-monitor.py" --markdown --tasks $ARGUMENTS`

## Tu tarea

Muestra la salida de arriba **exactamente como sale, verbatim** — respeta tablas
y cabeceras Markdown y **no añadas resúmenes, análisis ni comentarios** salvo que
el usuario lo pida explícitamente.
