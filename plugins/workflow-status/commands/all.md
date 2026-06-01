---
description: Informe completo de TODOS los runs (histórico) — fases, tareas terminadas, qué queda, qué se hace y el journal del agente en curso de cada uno
argument-hint: "[--full]"
allowed-tools: Bash(python3:*), Bash(py:*), Bash(python:*)
---

# Informe completo (histórico)

Informe del inspector para **todos** los runs (vivos e inactivos): progreso por
fase, tareas terminadas con su acción, pendientes, en curso y el resumen del
journal del agente activo de cada run.

Argumentos recibidos: `$ARGUMENTS`

!`py -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/workflow-status.py" --markdown --all $ARGUMENTS 2>/dev/null || python3 -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/workflow-status.py" --markdown --all $ARGUMENTS 2>/dev/null || python -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/workflow-status.py" --markdown --all $ARGUMENTS`

## Tu tarea

Muestra la salida de arriba **exactamente como sale, verbatim** — respeta tablas
y cabeceras Markdown y **no añadas resúmenes, análisis ni comentarios** salvo que
el usuario lo pida explícitamente.
