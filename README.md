# ai-tools

Marketplace de **plugins para [Claude Code](https://code.claude.com)** con
herramientas internas (Bitvax / Nacho). Este repositorio **es** un marketplace:
se añade a Claude Code y desde él se instalan sus plugins.

## Plugins incluidos

| Plugin | Comando | Qué hace |
|--------|---------|----------|
| [`workflow-tools`](plugins/workflow-tools/) | `/workflow-tools:workflow-status` | Inspecciona el estado de los workflows del `Workflow` tool: progreso por fase (hechas/pendientes), tareas terminadas con su acción, qué queda, qué se está haciendo y el journal del agente en curso. |

## Requisitos

- **Claude Code** (CLI o extensión) con soporte de plugins.
- **Python 3** en el PATH (el plugin `workflow-tools` ejecuta un script Python
  de **stdlib pura, sin dependencias** — nada de `pip install`).

## Instalación

### Opción A — desde la UI de Claude Code (recomendada)

```text
/plugin marketplace add BITVAX/ai-tools
/plugin install workflow-tools@ai-tools
```

### Opción B — desde la terminal (CLI)

```bash
claude plugin marketplace add BITVAX/ai-tools      # o la URL completa:
# claude plugin marketplace add https://github.com/BITVAX/ai-tools
claude plugin install workflow-tools@ai-tools
```

`marketplace add` acepta el atajo `owner/repo`, una URL `https://…` o una ruta
local. `install` usa la forma `<plugin>@<marketplace>` →
`workflow-tools@ai-tools`.

> **Repo privado / otra máquina:** si el repositorio fuese privado, la máquina
> destino necesita `git`/`gh` autenticado (ssh o token) para que
> `marketplace add` pueda clonarlo. Siendo **público**, no hace falta auth.

Tras instalar, el comando queda disponible **sin reiniciar** (los comandos se
cargan al instalar el plugin).

## Uso

Los comandos de plugin van **namespaced** como `/<plugin>:<comando>`:

```text
/workflow-tools:workflow-status                  # workflow activo, o el más reciente
/workflow-tools:workflow-status --list           # índice de todos los runs
/workflow-tools:workflow-status --active         # sólo los que están corriendo
/workflow-tools:workflow-status --run <id|nombre>
/workflow-tools:workflow-status --agent <id|label>   # deep-dive del journal de un agente
/workflow-tools:workflow-status --all
/workflow-tools:workflow-status --full           # no truncar previews largos
```

El autocompletado te ofrece `workflow-tools:workflow-status` al teclear
`/workflow…`, así que no hace falta escribir el prefijo entero.

El script subyacente también se puede ejecutar a mano (útil para depurar o en
CI):

```bash
python3 plugins/workflow-tools/scripts/workflow-status.py --markdown --list
python3 plugins/workflow-tools/scripts/workflow-status.py --json --run <id>
```

## Mantenimiento del plugin

```bash
claude plugin update workflow-tools           # actualizar a la última versión del repo
claude plugin marketplace update ai-tools     # refrescar el marketplace desde GitHub
claude plugin list                            # ver instalados
claude plugin uninstall workflow-tools        # desinstalar
```

Para publicar cambios (mantenedores):

```bash
claude plugin validate . --strict             # valida marketplace + plugins
git commit -am "..." && git push              # actualiza el repo; los clientes hacen 'plugin update'
```

## Estructura del repositorio

```text
ai-tools/
├── .claude-plugin/
│   └── marketplace.json          # marketplace "ai-tools" (lista los plugins)
└── plugins/
    └── workflow-tools/
        ├── .claude-plugin/
        │   └── plugin.json        # manifest del plugin
        ├── commands/
        │   └── workflow-status.md # slash command (inyecta la salida del script)
        ├── scripts/
        │   └── workflow-status.py # el inspector (Python 3 stdlib)
        └── README.md              # doc específica del plugin
```

## Cómo funciona `workflow-tools` (resumen)

El comando ejecuta, vía `${CLAUDE_PLUGIN_ROOT}`, el script empaquetado y muestra
su salida Markdown. El script lee —sin red ni dependencias— los ficheros que
Claude Code persiste por sesión en `~/.claude/projects/<cwd>/<session>/`:

| Fichero | Contenido |
|---------|-----------|
| `workflows/wf_<runId>.json` | journal: estado global + `workflowProgress[]` (un entry por agente) |
| `subagents/workflows/<runId>/agent-<id>.jsonl` | transcript tool-a-tool de cada agente |

Funciona igual con workflows **vivos** (journal actualizándose) que **inactivos**
(`completed` / `aborted` / `failed`). Más detalle en
[`plugins/workflow-tools/README.md`](plugins/workflow-tools/README.md).

## Licencia

Uso interno Bitvax. Sin garantía.
