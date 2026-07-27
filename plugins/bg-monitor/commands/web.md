---
description: Monitor web de workflows en el navegador (dashboard vivo de runs, agentes y sus mensajes) — arranca/reusa el servidor local y da la URL
argument-hint: "[stop] [--port <n>] [--root <dir>] [--tmp-root <dir>]"
allowed-tools: Bash(python3:*), Bash(py:*), Bash(python:*)
---

# Monitor web de workflows

Arranca (o reutiliza) el servidor web local de workflows y muestra la URL.
Con `stop` lo para.

Argumentos recibidos: `$ARGUMENTS`

!`py -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/bg-web.py" --ensure $ARGUMENTS 2>/dev/null || python3 -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/bg-web.py" --ensure $ARGUMENTS 2>/dev/null || python -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/bg-web.py" --ensure $ARGUMENTS`

## Tu tarea

Muestra la salida de arriba tal cual (la URL o el mensaje de parada) en una
línea, y si hay URL recuérdale al usuario que puede abrirla en el navegador.
No añadas análisis ni resúmenes.
