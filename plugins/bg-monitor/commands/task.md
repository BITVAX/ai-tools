---
description: Detalle de UNA tarea background (por prefijo de su taskid) — comando, estado, exit code, actividad, tamaño y la cola de su .output
argument-hint: "<taskid|prefijo> [--tmp-root <dir>]"
allowed-tools: Bash(python3:*), Bash(py:*), Bash(python:*)
---

# Detalle de una tarea background

Detalle de una única tarea lanzada con `Bash(run_in_background=true)`,
identificada por un **prefijo** de su taskid — el análogo de `/bg-monitor:run`
pero para tareas background. Incluye el comando que la lanzó, su estado
actual, el exit code (si ya terminó) y una **cola recortada de su salida**
(`.output`). Si el prefijo no coincide con ninguna, se explica; si coincide
con varias, se listan para acotar.

Argumentos recibidos: `$ARGUMENTS`

!`py -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/bg-monitor.py" --markdown --task $ARGUMENTS 2>/dev/null || python3 -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/bg-monitor.py" --markdown --task $ARGUMENTS 2>/dev/null || python -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/bg-monitor.py" --markdown --task $ARGUMENTS`

## Tu tarea

Muestra la salida de arriba **exactamente como sale, verbatim** — respeta tablas
y cabeceras Markdown y **no añadas resúmenes, análisis ni comentarios** salvo que
el usuario lo pida explícitamente.
