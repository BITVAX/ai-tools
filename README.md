# ai-tools

Repositorio que **es** un marketplace de **plugins para
[Claude Code](https://code.claude.com)** con herramientas internas (Bitvax /
Nacho). El marketplace se llama **`bitvax-ai`**: se añade a Claude Code y desde
él se instalan sus plugins. La filosofía es **una utilidad = un plugin**, así que
el marketplace irá creciendo con plugins independientes.

## Plugins incluidos

| Plugin | Comandos | Qué hace |
|--------|----------|----------|
| [`workflow-status`](plugins/workflow-status/) | `/workflow-status:active` · `:list` · `:all` · `:run` · `:agent` · `:web` | Inspecciona el estado de los workflows del `Workflow` tool: progreso por fase (hechas/pendientes), tareas terminadas con su acción, qué queda, qué se está haciendo y el journal del agente en curso. En la vista en vivo, cada agente muestra tipo, duración, carga (tool-calls + tokens) y acción actual. Con `:web`, además, un monitor web local en el navegador (dashboard de runs, transcript de cada agente y el script del workflow). |
| [`info-layer`](plugins/info-layer/) | — (un skill que se usa solo) | Pinta una capa de información sobre una página real del navegador de Playwright para enseñar un cambio de pantalla: marco de color numerado sobre cada elemento, leyenda arrastrable que explica cada punto y botón para ocultar o mostrar la capa. Se instala con `claude plugin install info-layer@bitvax-ai`; necesita el MCP de Playwright. Anexo para Odoo incluido. |
| [`opencode-helpers`](plugins/opencode-helpers/) | `/opencode-helpers:panel` (y un skill que se usa solo) | Encargos de lectura a modelos externos con opencode, sin que salga lo que no debe: agente que solo lee y busca, repaso de IBAN, NIF y claves antes de mandar nada, y corte de los encargos mudos o sin cupo. Con un panel tmux único para todas las sesiones, una división por conversación. Se instala con `claude plugin install opencode-helpers@bitvax-ai`; necesita `opencode` y, para el panel, `tmux`. |
| [`review-pdf`](plugins/review-pdf/) | — (un skill que se usa solo) | PDF de cierre de una tarea de Odoo con revisión de pantalla: portada y una página por pestaña revisada, en A4 apaisado, con la captura de la capa de `info-layer` y cada punto explicado al lado con su número y color. Trae el generador que fija el formato y el script que lo sube a la tarea. Se instala con `claude plugin install review-pdf@bitvax-ai`; necesita Chrome y Pillow. |

## Requisitos

- **Claude Code** (CLI o extensión) con soporte de plugins.
- **Python 3** en el PATH (los scripts son de **stdlib pura, sin dependencias**
  — nada de `pip install`). La excepción es el generador de `review-pdf`, que
  necesita Pillow para recortar las capturas.

## Instalación

### Opción A — desde la UI de Claude Code (recomendada)

```text
/plugin marketplace add BITVAX/ai-tools
/plugin install workflow-status@bitvax-ai
```

### Opción B — desde la terminal (CLI)

```bash
claude plugin marketplace add BITVAX/ai-tools      # o la URL completa:
# claude plugin marketplace add https://github.com/BITVAX/ai-tools
claude plugin install workflow-status@bitvax-ai
```

`marketplace add` acepta el atajo `owner/repo` (el repo es `BITVAX/ai-tools`),
una URL `https://…` o una ruta local. `install` usa la forma
`<plugin>@<marketplace>` → `workflow-status@bitvax-ai` (el marketplace se llama
`bitvax-ai`, no como el repo).

> **Repo privado / otra máquina:** si el repositorio fuese privado, la máquina
> destino necesita `git`/`gh` autenticado (ssh o token) para que
> `marketplace add` pueda clonarlo. Siendo **público**, no hace falta auth.

Tras instalar, los comandos quedan disponibles **sin reiniciar** (se cargan al
instalar el plugin).

## Uso

Los comandos de plugin van **namespaced** como `/<plugin>:<comando>`. El prefijo
es siempre el nombre del plugin (`workflow-status`); los parámetros van **después**
del subcomando:

```text
/workflow-status:active            # workflow(s) activo(s) en vivo (o "nada activo")
/workflow-status:list              # índice de todos los runs (dedup por runId)
/workflow-status:all               # informe completo del histórico
/workflow-status:run <id|nombre>   # detalle de un run concreto
/workflow-status:agent <id|label>  # deep-dive del journal de UN agente, buscado
                                   # en todos los runs (el id puede ir abreviado)
/workflow-status:web               # monitor web local: arranca (o reutiliza) el
                                   # servidor y devuelve la URL

/workflow-status:active --full                # no truncar previews largos
/workflow-status:run wf_91ca6e12 --full
/workflow-status:agent verify --run wf_91ca6e12
/workflow-status:web stop                     # parar el monitor web
/workflow-status:web --port 9000              # puerto alternativo (def: 8377)
```

`:web` abre un dashboard en el navegador (`http://127.0.0.1:8377` por defecto)
con los runs activos e históricos —con filtro por nombre/uid y estado—, el
transcript completo de cada agente y el script `.js` del workflow. Es un servidor
local de stdlib: sin red hacia fuera, sin build y sin dependencias.

El autocompletado te ofrece `workflow-status:…` al teclear `/workflow…`, así que
no hace falta escribir el prefijo entero.

El script subyacente también se puede ejecutar a mano (útil para depurar o en CI):

```bash
python3 plugins/workflow-status/scripts/workflow-status.py --markdown --list
python3 plugins/workflow-status/scripts/workflow-status.py --json --run <id>
```

## Mantenimiento de los plugins

```bash
claude plugin update workflow-status          # actualizar a la última versión del repo
claude plugin marketplace update bitvax-ai    # refrescar el marketplace desde GitHub
claude plugin list                            # ver instalados
claude plugin uninstall workflow-status       # desinstalar
```

Para publicar cambios (mantenedores):

```bash
claude plugin validate . --strict             # valida marketplace + plugins
python3 -m unittest discover -s plugins/workflow-status/tests   # suite (stdlib)
git commit -am "..." && git push              # actualiza el repo; los clientes hacen 'plugin update'
```

La suite (281 tests) es de stdlib puro salvo por un extra **opcional**: los tests
de la SPA ejecutan su JavaScript en `node` si lo encuentran en el PATH, y se
saltan si no está (sin `node` la suite acaba en `Ran 281 tests … OK
(skipped=20)`: en verde, con el mismo recuento, pero sin haber probado la
interfaz web). El plugin nunca necesita `node`; sólo esos 20 tests.

## Estructura del repositorio

```text
ai-tools/                              # repo (GitHub: BITVAX/ai-tools)
├── .claude-plugin/
│   └── marketplace.json               # marketplace "bitvax-ai" (lista los plugins)
└── plugins/
    └── workflow-status/               # un plugin = una utilidad
        ├── .claude-plugin/
        │   └── plugin.json            # manifest del plugin
        ├── commands/                  # un .md por subcomando → /workflow-status:<cmd>
        │   ├── active.md
        │   ├── list.md
        │   ├── all.md
        │   ├── run.md
        │   ├── agent.md
        │   └── web.md
        ├── scripts/
        │   ├── workflow-status.py     # el inspector (Python 3 stdlib)
        │   └── workflow-web.py        # el monitor web (API + SPA embebida)
        ├── tests/                     # unittest de stdlib (fixtures + API + SPA)
        └── README.md                  # doc específica del plugin
```

Un plugin que solo trae un skill, como `info-layer`, se queda en esto:

```text
plugins/info-layer/
├── .claude-plugin/
│   └── plugin.json                    # manifest del plugin
├── skills/
│   └── info-layer/
│       ├── SKILL.md                   # el procedimiento (cuándo se usa y cómo)
│       ├── layer.js                   # el inyector que pinta la capa
│       └── references/
│           └── odoo.md                # anexo que el skill lee solo en páginas Odoo
└── README.md
```

## Cómo funciona `workflow-status` (resumen)

Cada comando ejecuta, vía `${CLAUDE_PLUGIN_ROOT}`, un script empaquetado y
muestra su salida Markdown: los cinco modos del inspector llaman a
`workflow-status.py` con el flag de su modo, y `:web` a `workflow-web.py`, que
importa al inspector y sirve los mismos datos por HTTP. Se lee —sin red ni
dependencias— lo que Claude Code persiste por sesión en
`~/.claude/projects/<cwd>/<session>/`:

| Fichero | Contenido |
|---------|-----------|
| `workflows/wf_<runId>.json` | journal final: estado global + `workflowProgress[]` |
| `subagents/workflows/<runId>/journal.jsonl` | journal **vivo** (eventos `started`/`result`, sin fechas); sólo dice quién terminó — no es el censo del run |
| `subagents/workflows/<runId>/agent-<id>.jsonl` | transcript tool-a-tool de cada agente: **el censo y el reloj** de un run vivo |
| `workflows/scripts/*<runId>.js` | el script del workflow tal cual se persistió (no todos los runs lo conservan) |

Funciona igual con workflows **vivos** (con agentes escribiendo) que **inactivos**
(`completed` / `aborted` / `failed`). Más detalle en
[`plugins/workflow-status/README.md`](plugins/workflow-status/README.md).

## Licencia

Uso interno Bitvax. Sin garantía.
