---
description: Sesiones con subagentes PUROS activas ahora (Agent/Task tool, sin Workflow) — agrupadas por sesión, con sus agentes en curso/sin noticias/terminados
argument-hint: "[--full] [--active-window <seg>]"
allowed-tools: Bash(python3:*), Bash(py:*), Bash(python:*)
---

# Sesiones con subagentes (en vivo)

Informe del inspector (ya viene en Markdown). Censo de las **sesiones que
tienen subagentes puros activos ahora mismo** — lanzados con la tool
Agent/Task, sin pasar por el `Workflow` tool (ese caso lo cubre
`/bg-monitor:active`). Si no hay ninguna, la salida es una sola línea
diciéndolo.

Argumentos recibidos: `$ARGUMENTS`

!`py -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/bg-monitor.py" --markdown --subagents $ARGUMENTS 2>/dev/null || python3 -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/bg-monitor.py" --markdown --subagents $ARGUMENTS 2>/dev/null || python -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/bg-monitor.py" --markdown --subagents $ARGUMENTS`

## Tu tarea

Muestra la salida de arriba **exactamente como sale, verbatim** — respeta tablas
y cabeceras Markdown y **no añadas resúmenes, análisis ni comentarios** salvo que
el usuario lo pida explícitamente.
