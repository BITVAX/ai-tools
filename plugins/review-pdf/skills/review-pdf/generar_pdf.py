#!/usr/bin/env python3
"""PDF de la revisión en pantalla de una tarea: una portada y una página por
pestaña revisada, en A4 apaisado.

Cada página lleva la captura con la capa de información puesta (marcos y números
de color) y, al lado, cada punto con el mismo número y color, en letra grande,
con «Antes / Ahora» donde hay cambio. Se maqueta en HTML y lo imprime a PDF el
Chrome de la máquina. El HTML se queda junto al PDF, con el mismo nombre: es lo
que se enseña en el navegador de revisiones, que no pinta PDFs.

Los textos y las capturas de cada tarea van en un fichero de datos aparte (ver
ejemplo_datos.py). La maquetación vive solo aquí y no se toca por tarea: los
retoques de una tarea van en CSS_EXTRA, dentro de su fichero de datos.

Uso (las capturas, por defecto, en el directorio actual):

    python3 generar_pdf.py DATOS.py SALIDA.pdf [--capturas DIR]

Necesita Pillow, para recortar las capturas, y Google Chrome.
"""
import argparse
import base64
import html
import io
import runpy
import shutil
import subprocess
import sys
from pathlib import Path

try:
    from PIL import Image
except ImportError:  # pragma: no cover - depende del Python con que se lance
    sys.exit("generar_pdf.py necesita Pillow: lánzalo con un Python que lo tenga "
             "(en addons180, .venv/bin/python3).")

CSS = """
@page { size: A4 landscape; margin: 0; }
* { box-sizing: border-box; }
html, body { margin: 0; padding: 0; }
body { font-family: "Noto Sans", "DejaVu Sans", "Liberation Sans", sans-serif;
       color: #1d2433; -webkit-print-color-adjust: exact; print-color-adjust: exact; }
.page { width: 297mm; height: 210mm; position: relative; overflow: hidden;
        page-break-after: always; background: #f6f7fb; }
.page:last-child { page-break-after: auto; }
.band { background: #2f3a56; color: #fff; padding: 9mm 14mm 7mm; }
.band .tag { font-size: 10.5pt; letter-spacing: .08em; text-transform: uppercase;
             opacity: .75; }
.band h1 { font-size: 24pt; margin: 2mm 0 0; font-weight: 700; line-height: 1.15; }
.band h2 { font-size: 18pt; margin: 1.5mm 0 0; font-weight: 700; }
.band .sub { font-size: 11pt; opacity: .85; margin-top: 1.5mm; }
.step { display: inline-flex; width: 10mm; height: 10mm; border-radius: 50%;
        background: #ffd43b; color: #2f3a56; font-weight: 800; font-size: 14pt;
        align-items: center; justify-content: center; margin-right: 3mm;
        vertical-align: middle; }
.foot { position: absolute; left: 14mm; right: 14mm; bottom: 5mm; font-size: 8.5pt;
        color: #6b7385; display: flex; justify-content: space-between; }
.cover { padding: 7mm 14mm 10mm; display: grid; grid-template-columns: 1.35fr 1fr;
         gap: 9mm; }
.card { background: #fff; border-radius: 4mm; padding: 6mm 7mm;
        box-shadow: 0 .6mm 2.5mm rgba(31, 42, 68, .12); }
.card h3 { margin: 0 0 3mm; font-size: 13pt; color: #2f3a56; }
.card ol, .card ul { margin: 0; padding-left: 6mm; }
.card li { font-size: 11.5pt; line-height: 1.45; margin: 0 0 1.5mm; }
.card p { font-size: 11pt; line-height: 1.45; margin: 0 0 2mm; }
.card.warn { border-left: 2mm solid #e8590c; }
.screen { padding: 7mm 10mm 0; display: grid; grid-template-columns: 172mm 1fr;
          gap: 7mm; align-items: start; }
.shot { background: #fff; border-radius: 3mm; padding: 2mm;
        box-shadow: 0 .6mm 2.5mm rgba(31, 42, 68, .15); }
.shot img { width: 100%; max-height: 148mm; object-fit: contain; display: block;
            border-radius: 1.5mm; }
.points { display: flex; flex-direction: column; gap: 3.2mm; }
.point { background: #fff; border-radius: 3mm; padding: 3.2mm 4mm 3.2mm 3.2mm;
         display: flex; gap: 3mm; border-left: 1.6mm solid var(--c);
         box-shadow: 0 .4mm 1.8mm rgba(31, 42, 68, .1); }
.num { flex: none; width: 8.5mm; height: 8.5mm; border-radius: 50%;
       background: var(--c); color: #fff; font-weight: 800; font-size: 12.5pt;
       display: flex; align-items: center; justify-content: center; }
.point b.t { display: block; font-size: 12pt; margin-bottom: .8mm; }
.point .x { font-size: 10.2pt; line-height: 1.4; }
.ba { margin-top: 1.8mm; display: grid; grid-template-columns: auto 1fr;
      gap: .8mm 2mm; font-size: 9.6pt; line-height: 1.35; }
.ba .k { font-weight: 700; border-radius: 1mm; padding: 0 1.6mm; height: fit-content; }
.ba .k.a { background: #ffe3e3; color: #c92a2a; }
.ba .k.n { background: #d3f9d8; color: #2b8a3e; }
"""

# VARIANTE = "ancha": para capturas que son tiras anchas (una lista de líneas, una
# tabla de un impreso), que a la izquierda salen diminutas. La captura va a lo
# ancho de la página y los puntos debajo, en fila.
CSS_ANCHA = """
.screen { grid-template-columns: 1fr; gap: 5mm; }
.shot img { max-height: 112mm; }
.points { flex-direction: row; align-items: stretch; }
.point { flex: 1 1 0; }
"""


class DatosMal(Exception):
    """El fichero de datos no tiene la forma que espera el generador."""


def cargar_datos(ruta):
    """Lee el fichero de datos de una tarea y devuelve sus constantes."""
    g = runpy.run_path(str(ruta))
    faltan = [k for k in ("TAREA", "TITULO", "FECHA", "QUE_CAMBIA", "PANTALLAS")
              if k not in g]
    if faltan:
        raise DatosMal(f"{ruta}: faltan {', '.join(faltan)}")
    return {
        "TAREA": g["TAREA"],
        "TITULO": g["TITULO"],
        "FECHA": g["FECHA"],
        "QUE_CAMBIA": list(g["QUE_CAMBIA"]),
        "AVISOS": list(g.get("AVISOS") or []),
        "PANTALLAS": list(g["PANTALLAS"]),
        "VARIANTE": g.get("VARIANTE"),
        "CSS_EXTRA": g.get("CSS_EXTRA") or "",
    }


def comprobar(datos, capturas):
    """Para antes de imprimir si una pantalla o un punto viene mal o falta una captura."""
    errores = []
    if datos["VARIANTE"] not in (None, "ancha"):
        errores.append(f"VARIANTE {datos['VARIANTE']!r}: solo vale None o \"ancha\"")
    for i, p in enumerate(datos["PANTALLAS"], start=1):
        if len(p) != 5:
            errores.append(f"pantalla {i}: son 5 campos (captura, recorte, título, "
                           f"subtítulo, puntos) y trae {len(p)}")
            continue
        nombre, caja, _titulo, _sub, puntos = p
        if not (Path(capturas) / nombre).is_file():
            errores.append(f"pantalla {i}: no está la captura {Path(capturas) / nombre}")
        if caja is not None and len(caja) != 4:
            errores.append(f"pantalla {i}: el recorte es (izq, arriba, der, abajo) o None")
        for punto in puntos:
            if len(punto) != 6:
                errores.append(f"pantalla {i}: cada punto son 6 campos (número, color, "
                               f"título, texto, antes, ahora); uno trae {len(punto)}")
    if errores:
        raise DatosMal("\n".join(errores))


def recorte(capturas, nombre, caja):
    """La captura (recortada si hace falta), como data URI PNG."""
    imagen = Image.open(Path(capturas) / nombre).convert("RGB")
    if caja:
        imagen = imagen.crop(caja)
    salida = io.BytesIO()
    imagen.save(salida, format="PNG", optimize=True)
    return "data:image/png;base64," + base64.b64encode(salida.getvalue()).decode()


def pie(datos, numero, total):
    return (
        f'<div class="foot"><span>{html.escape(datos["TAREA"])} · '
        f'{html.escape(datos["TITULO"])}</span>'
        f"<span>Revisado en la copia de pruebas · {datos['FECHA']} · {numero}/{total}</span></div>"
    )


def portada(datos, total):
    cambios = "".join(f"<li>{texto}</li>" for texto in datos["QUE_CAMBIA"])
    # Solo los títulos: cada página lleva su subtítulo, y con muchas pantallas
    # los subtítulos desbordan la portada.
    pantallas = "".join(
        f"<li>{html.escape(titulo)}</li>"
        for _img, _caja, titulo, _sub, _puntos in datos["PANTALLAS"]
    )
    avisos = ""
    if datos["AVISOS"]:
        lista = "".join(f"<li>{texto}</li>" for texto in datos["AVISOS"])
        avisos = (
            '\n      <div class="card warn" style="margin-top:4mm"><h3>A tener en cuenta</h3>'
            f"\n        <ul>{lista}</ul></div>"
        )
    return f"""
<section class="page">
  <div class="band">
    <div class="tag">{html.escape(datos["TAREA"])}</div>
    <h1>{html.escape(datos["TITULO"])}</h1>
  </div>
  <div class="cover">
    <div>
      <div class="card"><h3>Qué cambia</h3><ol>{cambios}</ol></div>{avisos}
    </div>
    <div class="card"><h3>Qué se ve en las páginas siguientes</h3>
      <ol>{pantallas}</ol>
      <p style="margin-top:2mm">Cada punto numerado de la captura se explica al lado,
      con el mismo número y el mismo color.</p></div>
  </div>
  {pie(datos, 1, total)}
</section>"""


def punto(numero, color, titulo, texto, antes, ahora):
    ba = ""
    if antes or ahora:
        ba = (
            '<div class="ba">'
            f'<span class="k a">Antes</span><span>{antes}</span>'
            f'<span class="k n">Ahora</span><span>{ahora}</span></div>'
        )
    return (
        f'<div class="point" style="--c:{color}"><span class="num">{numero}</span>'
        f'<div><b class="t">{html.escape(titulo)}</b><div class="x">{texto}</div>{ba}</div></div>'
    )


def pantalla(datos, capturas, indice, pagina, total):
    nombre, caja, titulo, sub, puntos = pagina
    lista = "".join(punto(*p) for p in puntos)
    return f"""
<section class="page">
  <div class="band">
    <h2><span class="step">{indice}</span>{html.escape(titulo)}</h2>
    <div class="sub">{html.escape(sub)}</div>
  </div>
  <div class="screen">
    <div class="shot"><img src="{recorte(capturas, nombre, caja)}"></div>
    <div class="points">{lista}</div>
  </div>
  {pie(datos, indice + 1, total)}
</section>"""


def documento(datos, capturas):
    """El HTML entero del PDF."""
    total = len(datos["PANTALLAS"]) + 1
    paginas = [portada(datos, total)] + [
        pantalla(datos, capturas, i, p, total)
        for i, p in enumerate(datos["PANTALLAS"], start=1)
    ]
    css = CSS + (CSS_ANCHA if datos["VARIANTE"] == "ancha" else "") + datos["CSS_EXTRA"]
    return (
        '<!doctype html><html lang="es"><head><meta charset="utf-8">'
        f"<title>{html.escape(datos['TITULO'])}</title><style>{css}</style></head>"
        f"<body>{''.join(paginas)}</body></html>"
    ), total


def chrome():
    for nombre in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        ruta = shutil.which(nombre)
        if ruta:
            return ruta
    sys.exit("No encuentro Google Chrome (ni Chromium) en el PATH.")


def generar(datos, salida, capturas="."):
    """Escribe SALIDA.html y SALIDA.pdf. Devuelve (pdf, html, páginas)."""
    comprobar(datos, capturas)
    salida = Path(salida).resolve()
    texto, total = documento(datos, capturas)
    pagina_html = salida.with_suffix(".html")
    pagina_html.write_text(texto, encoding="utf-8")
    subprocess.run(
        [
            chrome(), "--headless=new", "--disable-gpu", "--no-pdf-header-footer",
            "--print-to-pdf-no-header", f"--print-to-pdf={salida}",
            pagina_html.as_uri(),
        ],
        check=True,
        capture_output=True,
    )
    return salida, pagina_html, total


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("datos", help="fichero .py con los textos y las capturas de la tarea")
    parser.add_argument("salida", help="ruta del PDF; el HTML se deja al lado")
    parser.add_argument("--capturas", default=".",
                        help="carpeta de las capturas (por defecto, la actual)")
    args = parser.parse_args(argv)
    try:
        pdf, pagina_html, total = generar(cargar_datos(args.datos), args.salida, args.capturas)
    except DatosMal as error:
        sys.exit(f"Datos mal:\n{error}")
    print(f"{pdf}: {total} páginas")
    print(f"{pagina_html}: el mismo contenido, para enseñarlo en el navegador")


if __name__ == "__main__":
    main()
