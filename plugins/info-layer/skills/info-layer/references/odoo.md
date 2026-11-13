# Capa de información sobre un Odoo

Comprobado sobre el cliente web de Odoo 18.

## Dónde se enseña

En una **copia local o de pruebas**, nunca en producción. Si hace falta que algo se vea
(un valor puesto, un registro de ejemplo), se prepara en esa copia.

## Selectores

| Qué marcar | Selector |
|------------|----------|
| Campo de un formulario (el widget entero) | `.o_field_widget[name="campo"]` |
| Etiqueta de ese campo | `.o_form_label[for="<id del input>"]`, o el `label` que lo precede en su fila |
| Pestaña de un notebook | `.o_notebook .nav-link[name="nombre_de_la_página"]` |
| Botón de cabecera o de objeto | `button[name="nombre_del_método"]` |
| Cabecera de columna en una lista | `th[data-name="campo"]` |
| Celda de una columna en una lista | `td.o_data_cell[name="campo"]` |

Un campo que vive en una pestaña del notebook no existe en el DOM hasta que esa pestaña
se abre: ábrela (un clic en su `.nav-link`) antes de pintar la capa, o la marca saldrá
como no encontrada.

## Etiquetas y opciones en el idioma del usuario

Los textos que van en la leyenda (nombres de campo, opciones de un desplegable) se leen
del DOM o por JSON-RPC desde la propia pestaña, con la sesión ya autenticada:

```js
fetch('/web/dataset/call_kw', {method: 'POST', headers: {'Content-Type': 'application/json'},
  body: JSON.stringify({jsonrpc: '2.0', method: 'call', params: {
    model: 'sale.order', method: 'fields_get', args: [['state']],
    kwargs: {attributes: ['string', 'selection'], context: {lang: 'es_ES'}}}})})
  .then(r => r.json())
```

**Sin `context: {lang: …}` el JSON-RPC devuelve las etiquetas en inglés**, aunque la
interfaz salga en español.

## Formularios sin guardar

Pulsar «Nuevo» y dejar el formulario a medias levanta un `beforeunload` que bloquea toda
navegación posterior de esa pestaña. Guarda o descarta antes de seguir, y ante un
*timeout*, mira primero si hay un diálogo (`browser_handle_dialog` con `accept: true`).

## El TPV, en una sola pestaña

Un mismo TPV (`/pos/ui?config_id=N`) solo puede estar abierto en **una** pestaña del
navegador: al abrirlo en una segunda, la primera se va sola al backend y pierde lo que
tuviera preparado, capa incluida. Con el TPV se prepara un único estado por caja en una
sola pestaña y lo demás se explica en la leyenda, o se usa otra caja (otro `config_id`).

## Sesión

Con el MCP de Playwright en perfil aislado no se conservan cookies entre reinicios del
navegador: hay que volver a autenticarse en cada sesión, y volver a cargar el inyector
(su `localStorage` también se pierde).
