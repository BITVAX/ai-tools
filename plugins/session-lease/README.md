# session-lease

Varias sesiones de Claude Code corriendo a la vez en la misma máquina comparten cosas
que ninguna posee: un navegador de Playwright, un checkout principal, un puerto, una
GPU, un usuario. Nada impide que dos las usen al mismo tiempo, y el daño casi siempre es
invisible para quien lo causa — recargas una página y la escena que otra sesión tenía
montada ya no está, y esa sesión nunca se entera de por qué.

Este plugin es **un solo skill**: el protocolo para preguntar antes.

## Qué NO es

**No es un mutex.** No hay lockfile, no hay verdad central, no hay nada atómico. Dos
sesiones que pregunten en el mismo instante pueden concluir las dos que está libre y
cogerlo las dos. Está aceptado a propósito.

Su valor no es que el otro *no pueda*, sino que el otro *se entere*.

Tampoco hay hooks, ni comandos, ni scripts, ni estado en disco. El artefacto entero es
un `SKILL.md`.

## Los seis mensajes

Se mandan con `SendMessage`; los destinatarios salen de `ListAgents`.

```
LEASE ASK      <recurso> — <qué abarca> — voy a <la acción concreta> — lo necesito ~<N>
LEASE HELD     <recurso> — <qué tengo montado> — libre en ~<N>
LEASE SHARE    <recurso> — lo tengo, pero <esa acción> no me pisa: adelante
LEASE FREE     <recurso>
LEASE RELEASED <recurso> — <prueba medida de que está libre>, luego <en qué estado lo dejo>
LEASE OUT      — no tengo nada ni dependo de nada: no me metas en tus ASK hasta que pregunte yo
```

El recurso es **texto libre, definido por quien lo pide**. No hay vocabulario ni
registro: sirve para el navegador, para `main`, para el puerto 5173, para un fichero
largo a medio reescribir o para el presupuesto de tokens de la hora.

El `ASK` nombra **la acción concreta**, no solo el recurso: "un screenshot, sin navegar"
y "voy a recargar y reconfigurar" son peticiones distintas sobre la misma cosa, y la
primera no pisa a casi nadie. Sin la acción, el que lo tiene no puede contestar `SHARE`.

## Las reglas que lo hacen barato

- **Si eres la única sesión, no preguntas.** `ListAgents` primero; si estás solo, usas
  el recurso y ya. El caso normal no puede pagar peaje.
- **El que contesta lo hace al momento y sin investigar nada** — ni comandos, ni
  ficheros, ni mirar el navegador. Con lo que ya sabe de su propia sesión. Responder a
  un peer no puede costarte un turno.
- **La estimación de tiempo es obligatoria** en un `HELD`. No saberla no exime: das un
  rango generoso. Un "lo tengo yo" pelado no deja decidir nada al otro.
- **Nunca se espera.** ≤15 min: te apartas y sigues con otra cosa; más, o "no sé": paras
  y se lo cuentas al usuario, que es quien decide si se pisa a otra sesión.
- **En la duda sobre si solapa, se contesta `HELD`.** Un `HELD` falso cuesta un rodeo;
  un `FREE` falso cuesta el estado vivo de alguien.
- **Apoyarse en algo también se pide.** Quien va a usar sin tocarlo algo que montó otra
  sesión (navegar contra un servidor ajeno) lo pide con un `ASK` que lo dice; quien lo
  tiene contesta `SHARE`, sabe que hay alguien encima y le avisa antes de pararlo. Desde
  entonces, a quien pregunte por ese recurso se le contesta `HELD`.
- **Quien no tiene nada se sale de la lista con `OUT`.** Cada `ASK` despierta a quien lo
  recibe, aunque sea para decir `FREE`. La sesión que no tiene nada cogido ni depende de
  nada contesta `OUT` en vez de `FREE`, y quien preguntó deja de incluirla en sus `ASK`.
  Nunca se anuncia a todas (despertarlas para decir «no me despertéis» gasta lo que
  ahorra), y salir no necesita mensaje: su próximo `ASK` es su vuelta. Cubre los
  recursos, no el contexto: los `CTX?` le siguen llegando. Y no es el `idle` de
  `ListAgents`, que solo dice que la sesión está entre turnos.

## Instalación

El marketplace `bitvax-ai` ya está registrado (apunta a `BITVAX/ai-tools`),
así que basta con:

```
/plugin install session-lease@bitvax-ai
```
