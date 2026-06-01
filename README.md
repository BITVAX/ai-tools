# ai-tools

Marketplace de plugins de [Claude Code](https://code.claude.com) con
herramientas internas (Bitvax / Nacho).

## Plugins

| Plugin | Comando | Qué hace |
|--------|---------|----------|
| [`workflow-tools`](plugins/workflow-tools/) | `/workflow-status` | Inspecciona el estado de los workflows del `Workflow` tool: progreso por fase, tareas terminadas, qué queda, qué se está haciendo y el journal del agente en curso. |

## Instalación

Este repo **es** un marketplace de Claude Code. Desde Claude Code:

```
/plugin marketplace add /home/nacho/git/ai-tools
/plugin install workflow-tools@ai-tools
```

O desde la terminal con el CLI:

```bash
claude plugin marketplace add /home/nacho/git/ai-tools
claude plugin install workflow-tools@ai-tools
```

Tras instalar, el comando `/workflow-status` queda disponible en tus sesiones.

> El comando ejecuta `python3` sobre el script empaquetado vía
> `${CLAUDE_PLUGIN_ROOT}` — sólo requiere Python 3 (stdlib, sin dependencias).

## Validación

```bash
claude plugin validate /home/nacho/git/ai-tools --strict
```

## Estructura

```
ai-tools/
├── .claude-plugin/
│   └── marketplace.json          # marketplace "ai-tools"
└── plugins/
    └── workflow-tools/
        ├── .claude-plugin/plugin.json
        ├── commands/workflow-status.md
        ├── scripts/workflow-status.py
        └── README.md
```
