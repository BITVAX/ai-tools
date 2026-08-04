---
description: Lee un transcript (.jsonl) o un .output DONDE ESTÉ, por su ruta, y lo pinta como intercambios legibles — para cuando lo que tienes es el fichero y no un agentId
argument-hint: "<ruta> [--tail <n>] [--full]"
allowed-tools: Bash(python3:*), Bash(py:*), Bash(python:*)
---

# Transcript por ruta

Informe del inspector (ya viene en Markdown). Rinde el fichero como
intercambios: 💬 lo que dijo el agente, → cada llamada a una tool, ← su
resultado.

Complementa a `/bg-monitor:agent`, que busca por **id** dentro de
`~/.claude/projects`. Este toma la **ruta** — te la dio otra vista, la
encontraste a mano, está en un árbol ajeno — sin inventarse un id.

Dos respuestas que no son la lista de intercambios y también son información:
un fichero de **0 bytes** lo dice explícitamente (el `.output` de un subagente
o una tarea se trunca a 0 al terminar: vacío **no** es «no hizo nada»), y un
fichero que no es JSONL enseña su **cola en crudo**.

Argumentos recibidos: `$ARGUMENTS`

!`py -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/bg-monitor.py" --markdown --file $ARGUMENTS 2>/dev/null || python3 -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/bg-monitor.py" --markdown --file $ARGUMENTS 2>/dev/null || python -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/bg-monitor.py" --markdown --file $ARGUMENTS`

## Tu tarea

Muestra la salida de arriba **exactamente como sale, verbatim** — respeta tablas
y cabeceras Markdown y **no añadas resúmenes, análisis ni comentarios** salvo que
el usuario lo pida explícitamente.
