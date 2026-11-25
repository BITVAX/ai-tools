# opencode-helpers

Encargos de lectura a modelos externos con [opencode](https://opencode.ai): revisar un
diff, comparar dos versiones, buscar lo que falta, traducir por lotes. Con dos
garantías: que no salga lo que no debe y que se vea cómo van.

- **Skill** `opencode-helpers`: el método. Claude la usa sola al ir a externalizar algo.
- **`scripts/oc-encargo.py`**, el lanzador.
- **`scripts/oc-modelos.py`**, qué modelos gratuitos grandes hay y cuáles responden.
- **`scripts/oc-panel.py`**, el panel tmux; también `/opencode-helpers:panel`.

## Instalación

```bash
claude plugin marketplace update bitvax-ai
claude plugin install opencode-helpers@bitvax-ai
```

Requisitos: Python 3.8 o posterior (solo biblioteca estándar), **opencode 2** en el PATH
(probado con la 2.4.1; la 1 no sirve) y `tmux` para el panel. El buscador claude-context
se espera en `http://localhost:8001/mcp`, porque la 2 no habla SSE
([`config/opencode.json`](config/opencode.json)).

Conviene además un `~/.config/opencode/AGENTS.md`, aunque sea de dos líneas: si no
existe, opencode carga `~/.claude/CLAUDE.md` y lo manda al modelo, también cuando
alguien lo lanza a mano. El lanzador lo evita por su cuenta.

## El lanzador

```bash
python3 scripts/oc-encargo.py nuevo "Revisión de los pagos"   # crea ~/oc/FECHA_…/ENCARGO.md
python3 scripts/oc-encargo.py revisa ~/oc/FECHA_…             # qué no debería salir
python3 scripts/oc-encargo.py ~/oc/FECHA_…                    # lo lanza → INFORME.md
```

- El agente `lector` solo tiene leer, buscar, listar y claude-context. Sin consola,
  escritura, web ni subayudantes, y sin salir de la carpeta. Una herramienta denegada
  no corta el encargo. (opencode 2 ofrece siempre `skill`, pero denegada.)
- Va con `--standalone`: un servidor propio por encargo. El servicio de fondo que abre la
  2 no ve la configuración de quien lanza, así que por ahí no habría garantía ninguna.
- No se lanza dentro de un repositorio ni sobre la carpeta personal, ni si encuentra
  IBAN o NIF válidos, claves, `.env` o ficheros de datos (enseña dónde, nunca el valor).
- Como mucho 4 a la vez en la máquina.
- Solo usa los modelos de `AUTORIZADOS` (hy4 y beam); otro exige `--con-permiso`.
- Sin cupo gratuito para y da la hora que dice el servicio. No prueba con otro modelo:
  según opencode el cupo se cuenta por conexión. Con `--seguir ses_…` se retoma después.
- Corta si no hay primera señal en 2 minutos o hay 6 de silencio, y relanza una vez. Si
  el modelo sigue mudo o falla, sigue la misma conversación con otro autorizado; si no
  responde ninguno, para y enseña qué modelos hay.

## Los modelos

```bash
python3 scripts/oc-modelos.py              # gratuitos con 1M de contexto o más
python3 scripts/oc-modelos.py --probar     # y cuáles responden ahora
```

Pide la lista de nuevo en cada ejecución (el contexto y el precio salen de las fichas de
models.dev que opencode tiene en su caché) y dice qué hace cada proveedor con los datos,
según la documentación de opencode (tabla `DATOS` del script, con su fecha; lo que no está
sale como «sin dato»). La prueba manda una frase fija desde una carpeta vacía. Se han visto
pasar llamadas sueltas entre rechazos: que un modelo la conteste no prueba que haya cupo.

## El panel

Un solo tmux, con socket propio, para todas las sesiones de Claude:

```bash
tmux -L oc attach        # o: python3 scripts/oc-panel.py
```

Una división por conversación, que aparece sola y se retira a los 10 minutos de acabar.
El título lleva el estado: TRABAJANDO, ATASCADO, SIN CUPO, TERMINADO, ERROR o CORTADO.
La ventana «resumen» los lista todos. `Ctrl-b n` cambia de ventana, `Ctrl-b z` amplía
una división y `Ctrl-b d` sale. Cerrar una división no corta el encargo.

Lee en solo lectura la base local de opencode (`opencode.db`, tablas `session_v2`,
`session_message` y `session_part`). Ese formato **no está documentado** (visto en la
2.4.1): si una actualización lo cambia, se rompe el panel, no los encargos. Pasó al saltar
de la 1 a la 2.

## Pruebas

```bash
python3 -m unittest discover -s tests       # modelo falso en 127.0.0.1: no sale nada
python3 tests/mide_lo_que_sale.py           # qué recibe el modelo y qué se guarda
```

Van en carpetas temporales y con `--standalone`: no tocan el servicio de opencode abierto.
Tras una actualización de opencode, son lo primero que hay que pasar.
