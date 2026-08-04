---
description: Resume el .jsonl de UNA SESIÓN de chat sin volcarla entera — span de fechas, primer mensaje escrito por un humano y los últimos N mensajes; para identificar una sesión archivada bajo otro cwd
argument-hint: "<ruta.jsonl> [--tail <n>] [--full]"
allowed-tools: Bash(python3:*), Bash(py:*), Bash(python:*)
---

# Resumen de una sesión

Informe del inspector (ya viene en Markdown). Un `.jsonl` de sesión pesa megas
y no cabe en un contexto; esto saca lo que hace falta para **identificarla**:
cuánto abarca, con qué se pidió, cómo acabó y cuánto se habló.

El caso que lo motiva: una sesión que entró en un **worktree** se archiva bajo
el slug de *ese* cwd y desaparece del `--resume` del proyecto principal. El
fichero se encuentra; lo que no se sabe es cuál es sin abrirlo.

El «primer mensaje del usuario» es el primero que parece **escrito por una
persona** — en un transcript real los primeros `user` son `tool_result`,
expansiones de slash commands y `system-reminder`.

Argumentos recibidos: `$ARGUMENTS`

!`py -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/bg-monitor.py" --markdown --chat $ARGUMENTS 2>/dev/null || python3 -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/bg-monitor.py" --markdown --chat $ARGUMENTS 2>/dev/null || python -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/bg-monitor.py" --markdown --chat $ARGUMENTS`

## Tu tarea

Muestra la salida de arriba **exactamente como sale, verbatim** — respeta tablas
y cabeceras Markdown y **no añadas resúmenes, análisis ni comentarios** salvo que
el usuario lo pida explícitamente.
