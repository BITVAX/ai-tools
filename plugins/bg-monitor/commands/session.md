---
description: Detalle de UNA sesión con subagentes puros (por prefijo del session-id o substring de su cwd) — sus agentes en curso/sin noticias/terminados
argument-hint: "<session-id|cwd> [--full]"
allowed-tools: Bash(python3:*), Bash(py:*), Bash(python:*)
---

# Detalle de una sesión con subagentes

Detalle de una única sesión con subagentes puros (`Agent`/`Task` tool sin
`Workflow`), identificada por un **prefijo** de su session-id o un substring
de su cwd — el análogo de `/bg-monitor:run` pero para subagentes. Si ninguna
sesión coincide, se explica y se lista lo que sí hay.

Argumentos recibidos: `$ARGUMENTS`

!`py -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/bg-monitor.py" --markdown --session $ARGUMENTS 2>/dev/null || python3 -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/bg-monitor.py" --markdown --session $ARGUMENTS 2>/dev/null || python -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/bg-monitor.py" --markdown --session $ARGUMENTS`

## Tu tarea

Muestra la salida de arriba **exactamente como sale, verbatim** — respeta tablas
y cabeceras Markdown y **no añadas resúmenes, análisis ni comentarios** salvo que
el usuario lo pida explícitamente.
