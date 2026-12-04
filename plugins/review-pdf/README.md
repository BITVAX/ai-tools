# review-pdf

Monta el **PDF de cierre** de una tarea de Odoo cuyo cambio de pantalla se revisó en el
navegador del MCP de Playwright con la capa de [`info-layer`](../info-layer/), y lo sube
como adjunto de la tarea:

- una **portada**: la tarea, el título, qué cambia, lo que hay que tener en cuenta y qué
  pantallas siguen;
- una **página por pestaña revisada**: la captura con la capa (marcos y números de color)
  y, al lado, cada punto con su mismo número y color, en letra grande, con «Antes» y
  «Ahora» donde hay cambio;
- todo en **A4 apaisado**, con las páginas iguales.

El plugin es **un skill** que Claude usa solo al cerrar una tarea con revisión de
pantalla, más dos scripts:

- [`skills/review-pdf/generar_pdf.py`](skills/review-pdf/generar_pdf.py) fija el formato:
  lee un fichero de datos de la tarea (textos, capturas, puntos), maqueta en HTML e
  imprime con Chrome. Deja el PDF y el HTML juntos.
- [`skills/review-pdf/subir_pdf.py`](skills/review-pdf/subir_pdf.py) sube el PDF a la
  tarea por XML-RPC con las credenciales del MCP `odoo-tareas`, sin imprimirlas, y
  comprueba el checksum.
- [`skills/review-pdf/ejemplo_datos.py`](skills/review-pdf/ejemplo_datos.py) es el
  fichero de datos de ejemplo, con cada campo explicado.

## Requisitos

- El plugin [`info-layer`](../info-layer/) y el **MCP de Playwright**, para las capturas.
- **Google Chrome** (o Chromium) en el PATH, que imprime el PDF.
- **Pillow** en el Python con que se lance `generar_pdf.py`, para recortar las capturas.
  Es la única dependencia fuera de la biblioteca estándar del marketplace: sin ella la
  captura recortada no sale igual byte a byte que en los PDF anteriores. `subir_pdf.py`
  solo usa la biblioteca estándar.
- Un `.mcp.json` con el servidor `odoo-tareas` (`ODOO_URL`, `ODOO_DB`, `ODOO_USER`,
  `ODOO_PASSWORD`) en el directorio desde el que se sube.

## Instalación

```bash
claude plugin marketplace update bitvax-ai
claude plugin install review-pdf@bitvax-ai
```

Si la skill no aparece en la sesión en curso, reinicia Claude Code.

## Uso

Al cerrar una tarea con revisión de pantalla, pide «el PDF de la tarea» o «monta el PDF
de la revisión». [`SKILL.md`](skills/review-pdf/SKILL.md) contiene el procedimiento
completo: capturas, fichero de datos, generar, enseñarlo y subirlo.

## Actualizar

```bash
claude plugin marketplace update bitvax-ai
claude plugin update review-pdf@bitvax-ai
```
