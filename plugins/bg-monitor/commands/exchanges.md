---
description: La conversación de TODOS los agentes de un workflow run, entrelazada por tiempo — quién hizo qué y en qué orden, sin abrir cinco transcripts a mano
argument-hint: "[<runId|substr>] [--tail <n>] [--full]"
allowed-tools: Bash(python3:*), Bash(py:*), Bash(python:*)
---

# Conversación de un run

Informe del inspector (ya viene en Markdown). Cada línea lleva delante el
agente al que pertenece: 💬 lo que dijo, → cada llamada a una tool, ← su
resultado.

Es la vista de en medio: `/bg-monitor:agent` enseña **un** agente entero y
`/bg-monitor:active` la **última** acción de cada uno; esto es el run completo
en orden cronológico, que es como se sigue un fan-out mientras trabaja.

Sin argumentos coge el run que ha **escrito más recientemente**. El orden es el
reloj de los registros, nunca el del directorio.

Argumentos recibidos: `$ARGUMENTS`

!`py -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/bg-monitor.py" --markdown --exchanges $ARGUMENTS 2>/dev/null || python3 -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/bg-monitor.py" --markdown --exchanges $ARGUMENTS 2>/dev/null || python -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/bg-monitor.py" --markdown --exchanges $ARGUMENTS`

## Tu tarea

Muestra la salida de arriba **exactamente como sale, verbatim** — respeta tablas
y cabeceras Markdown y **no añadas resúmenes, análisis ni comentarios** salvo que
el usuario lo pida explícitamente.
