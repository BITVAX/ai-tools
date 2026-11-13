---
name: info-layer
description: Use when about to show the user a UI change, a screen or a concept in the Playwright MCP browser so they can review it — before preparing the review tabs, paint an information layer over the live page: numbered colored frames on each element that matters, a draggable legend explaining every point (what it is, its value, what changed) and a button that hides or shows the whole layer. Also when the user says «enséñamelo», «muéstramelo en el navegador», «prepárame las pestañas», «pon la capa», «capa de información», or wants screenshots of an already reviewed screen for a task note or a document.
version: 0.1.0
---

# Capa de información sobre la pantalla

Cuando hay que enseñar al usuario un cambio de interfaz, una explicación con palabras
(«abre la URL tal y mira el campo X») no le sirve: tiene que buscarlo, adivinar qué ha
cambiado y fiarse de la jerga. Lo que funciona es la página **real**, ya preparada, con
cada cosa que importa **marcada y explicada encima**, y que él pueda quitar las marcas
para verla limpia.

Esta skill trae el inyector que pinta esa capa (`layer.js`, en este mismo directorio) y
el procedimiento para usarlo con el MCP de Playwright.

## Qué pinta

- Un **marco de color** alrededor de cada elemento, con su **número en un círculo** en la
  esquina. Se recoloca cada 250 ms: sigue al scroll, a los cambios de tamaño y a los
  elementos que aparecen más tarde.
- Una **leyenda** arriba a la derecha con el título de la pantalla y, por cada punto, su
  número, un título en negrita y la explicación. Se **arrastra por su barra «⠿»** para que
  no tape lo que se enseña.
- Un **botón amarillo abajo a la derecha, «Capa de información: ON/OFF»**, que oculta y
  vuelve a mostrar la capa entera.

Volver a llamar al inyector en la misma pestaña sustituye la capa anterior: no se
acumulan.

## Cargar el inyector — una vez por web

`layer.js` es **una sola expresión** `(title, items) => { … }`. Para no reenviar sus
líneas en cada pestaña, se guarda en el `localStorage` de la web y cada pestaña lo
recupera de ahí.

1. Lee `layer.js` de este directorio (el *base directory* que Claude Code indica al
   cargar la skill).
2. Llama a `browser_evaluate` con esta función, pegando el contenido de `layer.js`
   **tal cual, como código**, donde dice `PEGAR AQUÍ`:

   ```js
   () => {
     const f = PEGAR AQUÍ;
     localStorage.setItem('infoLayerSrc', f.toString());
     return typeof new Function('return ' + localStorage.getItem('infoLayerSrc'))();
   }
   ```

   Tiene que devolver `"function"`.

Se pega como código y no como texto entre comillas a propósito: `toString()` de una
función devuelve exactamente su texto fuente, así que no hay nada que escapar.

`localStorage` va **por origen** (esquema + host + puerto): otra web exige cargarlo otra
vez. Y si el MCP de Playwright arranca con perfil aislado (`--isolated`), el
`localStorage` se pierde al reiniciar el navegador. En los dos casos, al pintar sale un
error del tipo *«… is not a function»*: se repite la carga y se vuelve a pintar.

## Pintar la capa en una pestaña

```js
() => new Function('return ' + localStorage.getItem('infoLayerSrc'))()(
  'Título de la pantalla',
  [
    {n: 1, color: '#e8590c', title: 'Qué es', text: 'Vale <b>…</b>. Antes …; ahora …',
     target: () => document.querySelector('…')},
    {n: 2, color: '#1c7ed6', title: '…', text: '…',
     target: () => document.querySelector('…')},
  ])
```

Devuelve `[[n, encontrado], …]`. **Comprueba que todas las marcas tienen su elemento**:
un `false` es un selector malo o un elemento que aún no está en pantalla (una pestaña
interna sin abrir, una ventana sin desplegar). Arréglalo antes de dar la pestaña por
lista; una marca que no aparece es un punto que el usuario no verá.

`target` es una función y no un elemento a propósito: se vuelve a evaluar cada 250 ms,
así que si el elemento se repinta o aparece después, la marca lo encuentra sola.

## Qué poner en cada punto

- **Un color por punto**, bien distintos entre sí: `#e8590c` naranja, `#1c7ed6` azul,
  `#2b8a3e` verde, `#9c36b5` morado, `#c92a2a` rojo, `#0c8599` turquesa, `#e67700` ámbar,
  `#5f3dc4` violeta.
- **Numera en el orden en que conviene mirarlos.**
- **`title`**: qué es, en palabras del usuario y no con nombres técnicos.
- **`text`**: qué valor tiene, de dónde sale y **qué cambia respecto a antes**. Admite
  HTML: `<b>` para el valor puesto, `<ul><li>` para la lista de opciones.
- **Los valores se leen de la página o de su fuente de datos**, nunca se suponen. Un texto
  de la capa que no coincide con lo que se ve debajo destruye la confianza en todo lo
  demás.

## Las pestañas

- **Una pestaña nueva por cada cosa a revisar** (`browser_tabs` con `action: "new"`), ya
  preparada: navegada, con el estado que hay que ver a la vista (pestaña interna abierta,
  campo visible, datos de ejemplo si hace falta que algo se vea) y con la capa puesta.
- **Nunca cierres, navegues ni reutilices pestañas de revisión que ya existan**: el
  usuario puede estar mirándolas. Una ronda nueva son pestañas nuevas al final.
- Al terminar, di qué pestaña es cada cosa y en qué orden mirarlas.

## Capturas para una nota o un documento

Solo si el usuario las pide. Se sacan de **las mismas pestañas que revisó, tal como las
vio**: `browser_tabs` con `action: "select"` y después `browser_take_screenshot`, sin
navegar ni volver a pintar la capa. No se abren pestañas nuevas «más bonitas» para la
foto. Conviene sacarlas en cuanto da las pestañas por buenas, porque un reinicio del
servidor obliga después a recargarlas. Si tras unos arreglos cambia alguna pantalla, se
repiten solo esas.

Para comprobar que la capa está bien no hacen falta capturas: basta el `[[n,
encontrado]]` que devuelve el inyector y `browser_snapshot`.

## Cuando algo se cuelga

Ante un *timeout* de navegación o de captura, **lo primero es mirar si hay un diálogo
abierto**. El caso típico es un formulario con cambios sin guardar, que levanta un
`beforeunload` y bloquea toda navegación posterior. La propia respuesta de la herramienta
lo dice (`Modal state: ["beforeunload" dialog]`), y se resuelve con
`browser_handle_dialog` con `accept: true`.

## Páginas de Odoo

Si la página es un Odoo, lee [references/odoo.md](references/odoo.md) antes de escribir
los puntos: selectores de campos, columnas y pestañas, etiquetas en el idioma del
usuario y la trampa del TPV.
