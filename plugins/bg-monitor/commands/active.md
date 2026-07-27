---
description: Workflow(s) activo(s) en vivo — lo que corre AHORA: agentes en curso/terminados con tipo, duración, carga y acción actual; debajo, las fases
argument-hint: "[--full] [--active-window <seg>]"
allowed-tools: Bash(python3:*), Bash(py:*), Bash(python:*)
---

# Workflows activos (en vivo)

Informe del inspector (ya viene en Markdown). Por defecto muestra **solo el/los
workflow(s) que corren AHORA mismo**, reconstruido del journal vivo. Si no hay
ninguno activo, la salida es una sola línea diciéndolo.

Argumentos recibidos: `$ARGUMENTS`

!`py -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/workflow-status.py" --markdown $ARGUMENTS 2>/dev/null || python3 -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/workflow-status.py" --markdown $ARGUMENTS 2>/dev/null || python -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/workflow-status.py" --markdown $ARGUMENTS`

## Tu tarea

Muestra la salida de arriba **exactamente como sale, verbatim** — respeta tablas
y cabeceras Markdown y **no añadas resúmenes, análisis ni comentarios** salvo que
el usuario lo pida explícitamente.
