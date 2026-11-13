# info-layer

Pinta una **capa de información** encima de una página real abierta en el navegador del
MCP de Playwright, para enseñar un cambio de pantalla y que quien lo revisa lo vea a su
ritmo:

- un **marco de color numerado** sobre cada elemento que importa, que sigue al scroll;
- una **leyenda arrastrable** que explica cada punto: qué es, qué valor tiene, qué cambia;
- un **botón «Capa de información: ON/OFF»** que oculta y vuelve a mostrar la capa entera.

El plugin es **un solo skill** más el inyector JavaScript que pinta la capa. No tiene
comandos, hooks, scripts ni dependencias. Claude lo usa solo cuando va a enseñar algo en
el navegador; no hace falta invocarlo.

## Instalación

En un solo paso, desde una sesión de Claude Code 2.1.275 o posterior:

```text
/plugin install info-layer --marketplace BITVAX/ai-tools
```

O desde la terminal, añadiendo antes el marketplace si esa máquina no lo tiene:

```bash
claude plugin marketplace add BITVAX/ai-tools     # solo la primera vez en cada máquina
claude plugin install info-layer@bitvax-ai
```

Si la skill no aparece en la sesión en curso, reinicia Claude Code.

Requisito: el **MCP de Playwright** configurado en Claude Code (las herramientas
`browser_*`).

## Uso

Pide a Claude que te enseñe un cambio («enséñamelo en el navegador», «prepárame las
pestañas para revisar»). Abrirá una pestaña por cosa, ya preparada y con la capa puesta.
También puedes nombrarla: «pon la capa de información».

## Cómo funciona

- [`skills/info-layer/layer.js`](skills/info-layer/layer.js) es una sola expresión
  `(title, items) => …`. Cada `item` es `{n, color, title, text, target}`, donde `target`
  es una función que devuelve el elemento a marcar. Devuelve `[[n, encontrado], …]` para
  comprobar que cada marca tiene su elemento.
- Se carga **una vez por web** en el `localStorage` de esa web y cada pestaña lo
  recupera de ahí, así no hay que reenviarlo entero en cada pestaña.
- [`skills/info-layer/SKILL.md`](skills/info-layer/SKILL.md) contiene el procedimiento
  completo: carga, pintado, qué poner en cada punto, normas de las pestañas y capturas.
- [`skills/info-layer/references/odoo.md`](skills/info-layer/references/odoo.md) recoge lo
  propio de Odoo: selectores, etiquetas en el idioma del usuario y la trampa del TPV.

## Actualizar

```bash
claude plugin marketplace update bitvax-ai
claude plugin update info-layer@bitvax-ai
```

Con el nombre sin `@bitvax-ai`, `update` responde que no encuentra el plugin.
