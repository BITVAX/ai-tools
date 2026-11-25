---
description: Panel tmux de los encargos de opencode, uno para todas las sesiones — lo arranca si hace falta y enseña cómo van
allowed-tools: Bash(python3:*)
---

# Panel de encargos de opencode

!`python3 -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/oc-panel.py" asegurar && python3 -X utf8 "${CLAUDE_PLUGIN_ROOT}/scripts/oc-panel.py" lista`

## Tu tarea

Muestra la salida de arriba tal cual y recuerda que se ve con `tmux -L oc attach` y se
sale con `Ctrl-b d` sin cerrar nada. No añadas análisis ni resúmenes.
