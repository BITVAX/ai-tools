---
name: review-pdf
description: Use when closing an Odoo task whose screen change was reviewed with the user in the Playwright browser under the info layer, and the review has to reach the task as a PDF attachment — before taking the screenshots of the reviewed tabs, writing the task's PDF data file, showing the PDF or uploading it. Also when the user says «el PDF de la tarea», «monta el PDF», «sube el PDF», «PDF de la revisión», «PDF de cierre», or asks for the same format as earlier task PDFs.
version: 0.1.0
---

# PDF de la revisión de una tarea

Cuando una tarea ha tenido revisión de pantalla con el usuario (pestañas del navegador de
Playwright con la capa de información de la skill `info-layer`), al cerrarla esa revisión
va a la tarea como **un único PDF adjunto**: una portada y una página por pestaña, con la
captura tal como la revisó y, al lado, cada punto explicado. Las capturas **no** van en
las notas del chatter; la nota de usuario se escribe aparte, sin imágenes.

El formato es siempre el mismo. Lo fija [`generar_pdf.py`](generar_pdf.py), en este
directorio, y **no se toca por tarea**: cada tarea solo escribe su fichero de datos.

## Las capturas

Se sacan **en cuanto el usuario da las pestañas por buenas**, no al cerrar la tarea: un
reinicio del servidor después obliga a recargarlas y la capa se pierde. Si unos arreglos
cambian alguna pantalla, se repiten solo esas.

Por cada pestaña revisada, en el orden en que se revisaron:

1. `browser_tabs` con `action: "select"` y su índice. **Sin navegar ni volver a pintar la
   capa**: la captura es lo que el usuario vio.
2. Ocultar la leyenda y el botón amarillo, que no van en la captura (la explicación va en
   las tarjetas del PDF). La leyenda es el primer hijo de la capa:

   ```js
   () => {
     const leyenda = document.querySelector('#tvx-layer > div:first-child');
     const boton = document.getElementById('tvx-layer-btn');
     [leyenda, boton].forEach(e => e && (e.style.display = 'none'));
     return [!!leyenda, !!boton];
   }
   ```

   Tiene que devolver `[true, true]`. Un `false` es una pestaña que ha perdido la capa
   (se recargó): díselo al usuario antes de volver a pintarla con los mismos puntos.
3. `browser_take_screenshot` con `filename: "taskNNNN_<n>_<qué>.png"` (p. ej.
   `task4089_2_tipo_devoluciones.png`). Cae en el directorio de trabajo de la sesión.
4. Devolver la pestaña a como estaba: la misma función con `e.style.display = ''`.

**El recorte.** Mira cada captura (`Read` del PNG) y apunta la caja `(izquierda, arriba,
derecha, abajo)` en píxeles que deja solo la ficha: fuera la barra superior de la
aplicación y el blanco sobrante de abajo. El ancho suele quedarse entero. `None` deja la
captura entera.

## El fichero de datos

Copia [`ejemplo_datos.py`](ejemplo_datos.py) a la carpeta `scripts/` del proyecto como
`pdf_taskNNNN_revision.py` y rellénalo. El ejemplo explica cada campo; lo esencial:

| Campo | Qué lleva |
|-------|-----------|
| `TAREA` | `"Tarea #NNNN · CLIENTE"`, con el cliente en mayúsculas |
| `TITULO` | qué cambia, en una frase del usuario |
| `FECHA` | el día de la revisión, `dd/mm/aaaa` |
| `QUE_CAMBIA` | tres o cuatro frases para la portada |
| `AVISOS` | lo que el usuario tiene que saber (datos viejos que no cambian, pasos manuales); vacío, la tarjeta no sale |
| `PANTALLAS` | una entrada por pestaña: `(captura, recorte, título, subtítulo, puntos)` |
| `VARIANTE` | opcional, `"ancha"` para capturas que son tiras anchas |
| `CSS_EXTRA` | opcional, retoques de esta tarea al final de la hoja de estilos |

Cada punto es `(número, color, título, texto, antes, ahora)`:

- **El mismo número, color y orden que la marca de la capa** en esa pestaña: cópialos de
  la llamada con la que se pintó.
- **`título`**: qué es, en palabras del usuario.
- **`texto`**: el valor que se ve (en `<b>`), de dónde sale y qué hace. Los valores se leen
  de la pantalla o de los datos, nunca se suponen.
- **`antes` / `ahora`**: solo cuando el punto cambia algo; si no, `"", ""`.
- Se escribe como la nota de usuario: sin nombres de modelo, campo, método, rutas ni
  revisiones.

## Generar

Con un Python que tenga Pillow (en addons180, el `.venv`), desde la copia de trabajo donde
están las capturas:

```bash
.venv/bin/python3 <directorio de esta skill>/generar_pdf.py \
    scripts/pdf_taskNNNN_revision.py <scratchpad>/NNNN-<tema>-revision.pdf
```

- El nombre `NNNN-<tema-con-guiones>-revision.pdf` es también el del adjunto en la tarea.
- Deja el PDF y, al lado, el `.html` del que se imprime. Si sale «Datos mal», arréglalos y
  vuelve a lanzarlo.
- **Cada página es una hoja A4 fija que corta lo que no cabe, sin avisar**: la última
  tarjeta o el pie pueden desaparecer. Mira el HTML página a página antes de enseñarlo.
  Si algo no cabe, por este orden: acortar los textos; `CSS_EXTRA = ".points { gap:
  2.6mm; }"`; `VARIANTE = "ancha"` si la captura es una tira; partir la pantalla en dos
  páginas (la misma captura, con los puntos repartidos).

## Enseñarlo

El navegador de revisiones (perfil aislado) **no tiene visor de PDF**: la pestaña sale en
blanco. Se enseña el `.html`, que es el mismo contenido página a página:

1. `python3 -m http.server 8765 --bind 127.0.0.1 --directory <carpeta del PDF>`, en
   segundo plano.
2. Pestaña **nueva** en el navegador de revisiones con
   `http://127.0.0.1:8765/NNNN-<tema>-revision.html`.
3. Enséñalo junto con el texto de la nota de usuario y **espera el OK** antes de subirlo.
4. Para el servidor al acabar.

## Subirlo

```bash
.venv/bin/python3 <directorio de esta skill>/subir_pdf.py NNNN <ruta del PDF>
```

Lee las credenciales del MCP `odoo-tareas` del `.mcp.json` del directorio actual sin
imprimirlas (`upload_attachment` del MCP no sirve: el base64 de un PDF con capturas no
cabe en la llamada). Tiene que acabar en `correcto`; `ya estaba subido` es que ese mismo
contenido ya estaba. No pone nota en el chatter.

Después, **borra** las capturas `taskNNNN_*.png`, el PDF y el HTML. El fichero de datos
se queda en `scripts/`.

## El formato

| Parte | Cómo es |
|-------|---------|
| Papel | A4 apaisado, todas las páginas iguales, sin cabecera ni pie del navegador |
| Portada | franja azul oscuro con «Tarea #NNNN · CLIENTE» y el título; a la izquierda «Qué cambia» y, con borde naranja, «A tener en cuenta»; a la derecha «Qué se ve en las páginas siguientes» |
| Página de pantalla | franja con círculo amarillo numerado, título y subtítulo; la captura a la izquierda y, a la derecha, una tarjeta por punto con su número y color, «Antes» en rojo y «Ahora» en verde |
| Pie | tarea · título, «Revisado en la copia de pruebas · fecha · n/total» |
| Variante ancha | la captura a lo ancho y las tarjetas debajo, en fila |

## Lo que ya salió mal

| Qué se vio | Por qué | Lo correcto |
|------------|---------|-------------|
| Texto pintado sobre la imagen | se explicó encima de la captura | la explicación va en las tarjetas, al lado |
| Capturas sin capa, o de pestañas nuevas «más bonitas» | se sacaron de otra pestaña | las mismas pestañas revisadas, tal cual |
| La leyenda o el botón amarillo en la captura | no se ocultaron | ocultarlos antes de capturar |
| Leyenda ilegible | se capturó la leyenda pequeña de la capa | la leyenda no va; van las tarjetas en letra grande |
| Páginas de tamaños distintos | maquetación hecha a mano por tarea | este generador; los retoques, en `CSS_EXTRA` |
| Una tarjeta o el pie no salen | la hoja corta lo que no cabe | ver «Generar» |
| Las capturas en la nota de usuario | era la costumbre anterior | solo en el PDF; la nota va sin imágenes |
