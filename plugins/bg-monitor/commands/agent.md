---
description: Deep-dive del journal de UN agente, buscado en todos los runs (vivos e históricos) por agentId —basta el principio— o substring del label — traza tool-a-tool del transcript y último texto
argument-hint: "<id|label> [--run <id>] [--full]"
allowed-tools: Bash(python3:*), Bash(py:*), Bash(python:*)
---

# Journal de un agente

Traza completa (tool-a-tool) del transcript de un agente y su último texto. Lo
busca en **todos** los runs, vivos e históricos, y el id puede ir **abreviado**
(basta el principio: es lo que imprimen las vistas, cortado a 15 caracteres).
Si el id o el label casan con varios agentes, en vez de elegir uno al azar te
lista los candidatos para que acotes con `--run <id>`.

Argumentos recibidos: `$ARGUMENTS`

!`py -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/workflow-status.py" --markdown --agent $ARGUMENTS 2>/dev/null || python3 -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/workflow-status.py" --markdown --agent $ARGUMENTS 2>/dev/null || python -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/workflow-status.py" --markdown --agent $ARGUMENTS`

## Tu tarea

Muestra la salida de arriba **exactamente como sale, verbatim** — respeta tablas
y cabeceras Markdown y **no añadas resúmenes, análisis ni comentarios** salvo que
el usuario lo pida explícitamente.
