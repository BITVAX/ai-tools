---
description: Rescata de un journal.jsonl lo que los agentes de un workflow YA devolvieron — un run muerto a medias no pierde lo que sí terminó; con --schema enseña las formas de los eventos
argument-hint: "<ruta/journal.jsonl> [--schema] [--out <fichero.md>]"
allowed-tools: Bash(python3:*), Bash(py:*), Bash(python:*)
---

# Rescate de un journal

Informe del inspector (ya viene en Markdown). Un run que muere a medias
(límite de sesión, kill, la sesión cambia de cwd y congela el journal) pierde
**sólo las fases que no llegaron a ejecutarse**: cada agente que terminó ya
escribió su valor de retorno. Esto lo saca, para no repetir la investigación
cara.

El journal real no guarda ni label ni fase — sólo `type`/`key`/`agentId`/
`result` —, así que el nombre de cada agente sale de **lo que se le pidió**,
leído de su transcript hermano; si no hay transcript, no hay label (mejor que
inventarlo).

- `--schema` — las **formas** de los eventos (tipo, cuántos, qué claves) en
  vez de los resultados. Es la vista que avisa cuando el formato cambie.
- `--out <fichero.md>` — escribe el digest ahí en vez de por pantalla. Es la
  única escritura de todo el inspector, y sólo a la ruta que se le pida.

La ruta suele ser
`~/.claude/projects/<cwd>/<sesión>/subagents/workflows/<runId>/journal.jsonl`.

Argumentos recibidos: `$ARGUMENTS`

!`py -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/bg-monitor.py" --markdown --recover $ARGUMENTS 2>/dev/null || python3 -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/bg-monitor.py" --markdown --recover $ARGUMENTS 2>/dev/null || python -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/bg-monitor.py" --markdown --recover $ARGUMENTS`

## Tu tarea

Muestra la salida de arriba **exactamente como sale, verbatim** — respeta tablas
y cabeceras Markdown y **no añadas resúmenes, análisis ni comentarios** salvo que
el usuario lo pida explícitamente.
