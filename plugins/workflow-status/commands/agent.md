---
description: Deep-dive del journal de un agente concreto (por agentId o substring del label) — traza tool-a-tool del transcript y último texto
argument-hint: "<id|label> [--run <id>] [--full]"
allowed-tools: Bash(python3:*), Bash(py:*), Bash(python:*)
---

# Journal de un agente

Traza completa (tool-a-tool) del transcript de un agente y su último texto. Por
defecto lo busca en el run activo o el más reciente; acota con `--run <id>` si
está en uno antiguo.

Argumentos recibidos: `$ARGUMENTS`

!`py -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/workflow-status.py" --markdown --agent $ARGUMENTS 2>/dev/null || python3 -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/workflow-status.py" --markdown --agent $ARGUMENTS 2>/dev/null || python -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/workflow-status.py" --markdown --agent $ARGUMENTS`

## Tu tarea

Muestra la salida de arriba **exactamente como sale, verbatim** — respeta tablas
y cabeceras Markdown y **no añadas resúmenes, análisis ni comentarios** salvo que
el usuario lo pida explícitamente.
