---
description: Qué trabajo hay sin commitear en un árbol y desde cuándo nadie lo toca — la fuente que no depende de que un agente escriba sobre sí mismo, y que distingue "trabajando" de "todos terminaron o murieron"
argument-hint: "[<dir>] [--idle-warn <seg>]"
allowed-tools: Bash(python3:*), Bash(py:*), Bash(python:*)
---

# Trabajo sin commitear

Informe del inspector (ya viene en Markdown). Lista los ficheros que el árbol
tiene sin commitear, ordenados por **última escritura**, y cierra con un
**veredicto**: si nadie ha escrito nada desde hace un rato, quien estuviera
trabajando ahí ha terminado o está muerto.

Es la cuarta fuente y la única que **no** lee `~/.claude/projects`: las otras
tres (workflows, subagentes, tareas) leen lo que los agentes escriben sobre sí
mismos, y comparten el mismo punto ciego — el `.output` de una tarea terminada
se trunca a 0 bytes, así que «vacío y viejo» y «corriendo en silencio» se ven
igual. El trabajo en disco no miente.

Sin argumentos mira el **directorio actual**; con un directorio, ese árbol
(típicamente un worktree donde corren los agentes).

Argumentos recibidos: `$ARGUMENTS`

!`py -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/bg-monitor.py" --markdown --work $ARGUMENTS 2>/dev/null || python3 -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/bg-monitor.py" --markdown --work $ARGUMENTS 2>/dev/null || python -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/bg-monitor.py" --markdown --work $ARGUMENTS`

## Tu tarea

Muestra la salida de arriba **exactamente como sale, verbatim** — respeta tablas
y cabeceras Markdown y **no añadas resúmenes, análisis ni comentarios** salvo que
el usuario lo pida explícitamente.
