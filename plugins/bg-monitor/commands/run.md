---
description: Informe detallado de UN workflow concreto (por runId o substring del nombre) — fases, tareas, qué queda, en curso y journal del agente activo
argument-hint: "<id|nombre> [--full]"
allowed-tools: Bash(python3:*), Bash(py:*), Bash(python:*)
---

# Informe de un workflow

Detalle de un único run identificado por su `runId` o un trozo de su nombre.

Argumentos recibidos: `$ARGUMENTS`

!`py -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/workflow-status.py" --markdown --run $ARGUMENTS 2>/dev/null || python3 -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/workflow-status.py" --markdown --run $ARGUMENTS 2>/dev/null || python -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/workflow-status.py" --markdown --run $ARGUMENTS`

## Tu tarea

Muestra la salida de arriba **exactamente como sale, verbatim** — respeta tablas
y cabeceras Markdown y **no añadas resúmenes, análisis ni comentarios** salvo que
el usuario lo pida explícitamente.
