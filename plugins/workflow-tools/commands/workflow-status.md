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

Muestra al usuario la salida de arriba **exactamente como sale, verbatim** —
respeta tablas y cabeceras Markdown y **no añadas resúmenes, análisis ni
comentarios** salvo que el usuario lo pida explícitamente.

- Por defecto el informe muestra **solo el/los workflow(s) activos en vivo** —
  lo que está corriendo AHORA mismo, reconstruido desde el journal vivo. Si no
  hay ninguno activo, la salida es una sola línea diciéndolo: muéstrala y nada
  más (no vuelques el histórico).
- El histórico de runs terminados queda detrás de `--all` (informe completo) y
  `--list` (índice); `--run <id>` o `--agent <id>` para uno concreto.
