---
description: Índice de todos los workflows encontrados en disco (estado, agentes, duración, inicio, nombre), deduplicado por runId
argument-hint: "[--full]"
allowed-tools: Bash(python3:*), Bash(py:*), Bash(python:*)
---

# Índice de workflows

Tabla con todos los runs encontrados (más reciente primero), deduplicada por
`runId`.

Argumentos recibidos: `$ARGUMENTS`

!`py -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/workflow-status.py" --markdown --list $ARGUMENTS 2>/dev/null || python3 -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/workflow-status.py" --markdown --list $ARGUMENTS 2>/dev/null || python -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/workflow-status.py" --markdown --list $ARGUMENTS`

## Tu tarea

Muestra la salida de arriba **exactamente como sale, verbatim** — respeta tablas
y cabeceras Markdown y **no añadas resúmenes, análisis ni comentarios** salvo que
el usuario lo pida explícitamente.
