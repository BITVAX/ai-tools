"""Datos del PDF de la revisión en pantalla de una tarea (ejemplo inventado).

Se copia a la carpeta scripts/ del proyecto como pdf_taskNNNN_revision.py y se
rellena. Solo lleva datos: la maquetación está en generar_pdf.py.

Los textos admiten HTML (<b> para el valor que se ve en pantalla); los títulos y
subtítulos van tal cual. Se escriben como la nota de usuario: sin nombres de
modelo, de campo, de método ni rutas.
"""

TAREA = "Tarea #1234 · CLIENTE"
TITULO = "El plazo de entrega, en cada línea del presupuesto"
FECHA = "04/12/2026"  # día de la revisión, dd/mm/aaaa

# Portada, tarjeta «Qué cambia»: tres o cuatro frases.
QUE_CAMBIA = [
    "Cada línea del presupuesto enseña su <b>plazo de entrega</b> en días, tomado "
    "del producto.",
    "El plazo se puede cambiar a mano en la línea y sale en el presupuesto impreso.",
    "Los pedidos ya confirmados no cambian.",
]

# Portada, tarjeta naranja «A tener en cuenta». Si se deja vacía, no sale.
AVISOS = [
    "Un producto sin plazo puesto sale con <b>0 días</b>: conviene rellenarlo antes "
    "de usarlo en un presupuesto.",
]

# Opcional. "ancha": captura a lo ancho de la página y los puntos debajo, en fila;
# para capturas que son tiras anchas (una lista de líneas, una tabla de un impreso).
# VARIANTE = "ancha"

# Opcional. Retoques de esta tarea, que se añaden al final de la hoja de estilos.
# Por ejemplo, con seis puntos o más en una pantalla:
# CSS_EXTRA = ".points { gap: 2.6mm; }"

# Una entrada por pestaña revisada, en el orden en que se revisaron:
#   (captura, recorte, título, subtítulo, puntos)
# - captura: el PNG que dejó browser_take_screenshot (taskNNNN_<n>_<qué>.png).
# - recorte: (izquierda, arriba, derecha, abajo) en píxeles, para dejar solo la
#   ficha; None, la captura entera.
# - puntos: uno por marca de la capa, con su MISMO número y color:
#   (número, color, título, texto, antes, ahora). «antes» y «ahora» van vacíos
#   ("", "") cuando el punto no cambia nada; si no, salen en rojo y en verde.
PANTALLAS = [
    (
        "task1234_1_presupuesto.png",
        (0, 70, 1221, 925),
        "Un presupuesto con dos líneas",
        "S00042, en la copia de pruebas.",
        [
            (
                1, "#e8590c", "Plazo de entrega",
                "Columna nueva: <b>15 días</b> en la primera línea, que es el plazo "
                "del producto.",
                "no se veía en el presupuesto; había que abrir el producto.",
                "sale en cada línea y se puede cambiar.",
            ),
            (
                2, "#1c7ed6", "Plazo cambiado a mano",
                "<b>30 días</b> en la segunda línea, escrito en el propio presupuesto. "
                "El producto sigue con su plazo.",
                "", "",
            ),
        ],
    ),
    (
        "task1234_2_impreso.png",
        None,
        "El presupuesto impreso",
        "El mismo S00042, impreso en el momento.",
        [
            (
                1, "#2b8a3e", "Plazo en el impreso",
                "Cada línea lleva debajo «Plazo de entrega: <b>15 días</b>».",
                "", "",
            ),
        ],
    ),
]
