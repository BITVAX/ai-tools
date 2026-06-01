---
description: Estado de los workflows del Workflow tool — progreso por fase (hechas/pendientes), tareas terminadas, qué queda, qué se está haciendo y el journal del agente en curso
argument-hint: "[--list | --active | --run <id|nombre> | --agent <id|label> | --all] [--full]"
allowed-tools: Bash(python3:*), Bash(py:*), Bash(python:*)
---

# Estado de los workflows

A continuación tienes el informe del inspector de workflows (ya viene en
Markdown con tablas: índice de runs, progreso por fase, tareas terminadas con
su acción, pendientes, en curso y el resumen del journal del agente activo).

Argumentos recibidos: `$ARGUMENTS`

!`py -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/workflow-status.py" --markdown $ARGUMENTS 2>/dev/null || python3 -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/workflow-status.py" --markdown $ARGUMENTS 2>/dev/null || python -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/workflow-status.py" --markdown $ARGUMENTS`

## Tu tarea

Muestra al usuario el informe de arriba **tal cual** (respeta tablas y
cabeceras Markdown). No lo reinterpretes ni añadas análisis salvo que el
usuario lo pida explícitamente.

- Si no se encontró ningún workflow, dilo en una sola línea.
- Si el usuario no pasó argumentos, el informe muestra el workflow **activo**
  si lo hay, y si no el más reciente. Recuérdale brevemente que puede afinar
  con `--list`, `--active`, `--run <id>`, `--agent <id>` o `--all`.
