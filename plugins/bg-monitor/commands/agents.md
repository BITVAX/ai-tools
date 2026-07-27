---
description: Lista plana de TODOS los agentes activos ahora, cruzando runs de Workflow y sesiones de subagentes puros — una fila por agente, más actividad primero
argument-hint: "[--full] [--active-window <seg>]"
allowed-tools: Bash(python3:*), Bash(py:*), Bash(python:*)
---

# Agentes activos (todas las fuentes)

Informe del inspector (ya viene en Markdown). Lista **plana** de todos los
agentes que están corriendo ahora mismo, sin agrupar por run ni por sesión:
mezcla los agentes de workflows (`Workflow` tool) con los de subagentes puros
(`Agent`/`Task` tool sin `Workflow`), ordenados por actividad. Si no hay
ninguno, la salida es una sola línea diciéndolo.

Argumentos recibidos: `$ARGUMENTS`

!`py -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/bg-monitor.py" --markdown --agents $ARGUMENTS 2>/dev/null || python3 -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/bg-monitor.py" --markdown --agents $ARGUMENTS 2>/dev/null || python -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/bg-monitor.py" --markdown --agents $ARGUMENTS`

## Tu tarea

Muestra la salida de arriba **exactamente como sale, verbatim** — respeta tablas
y cabeceras Markdown y **no añadas resúmenes, análisis ni comentarios** salvo que
el usuario lo pida explícitamente.
