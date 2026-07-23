# workflow-web — monitor visual de workflows (spec)

Fecha: 2026-07-23 · Plugin: `workflow-status` (repo `BITVAX/ai-tools`) · Aprobado por Nacho.

## Objetivo

Ver los workflows del Workflow tool de Claude Code (vivos e históricos) en un
navegador: runs, fases, agentes y **todos los mensajes** de cada agente, con
refresco en vivo, en una UI oscura, densa y usable. Complementa (no sustituye)
los comandos de terminal `/workflow-status:*`.

## Decisiones cerradas

| Decisión | Valor |
| --- | --- |
| Ubicación | `plugins/workflow-status/scripts/workflow-web.py` (un solo fichero) |
| Stack | Python stdlib (`http.server.ThreadingHTTPServer`), cero deps pip |
| UI | HTML/CSS/JS vanilla embebidos en el `.py`, sin CDNs ni frameworks |
| Parsing | Importa `workflow-status.py` (mismo dir, via `importlib`) — no duplica |
| Refresco | Polling HTTP cada 2 s + re-render condicional en cliente |
| Bind / puerto | `127.0.0.1`, puerto **8377** (`--port` para cambiar) |
| Lanzamiento | Nuevo comando `/workflow-status:web` (`commands/web.md`) |
| Datos | `~/.claude/projects/*/*/workflows/…` + `subagents/workflows/…` (`--root` override) |

## Arquitectura

```text
workflow-web.py
├── importlib-load de workflow-status.py  → discover(), discover_active(),
│                                            run_to_dict(), _live_model(),
│                                            read_json_retry(), fmt_*…
├── parse_transcript_full(path)           → NUEVO: transcript mensaje a mensaje
├── TranscriptCache                       → cache en memoria por (path, mtime, size)
├── Handler(BaseHTTPRequestHandler)       → API JSON + HTML embebido
└── main()                                → argparse (--port, --root), pidless:
                                            la detección de "ya corre" es /api/health
```

### API (todo JSON, `Cache-Control: no-store`)

- `GET /` — la SPA (HTML embebido).
- `GET /api/index` — runs **activos** (reconstruidos del `journal.jsonl` vivo,
  ventana `ACTIVE_WINDOW_SEC=1800`) + **histórico** (journals finales
  `wf_*.json`), deduplicados por `runId` (el vivo gana; entre finales, mayor
  mtime gana, como en `discover()`).
- `GET /api/run/<runId>` — detalle de un run: estado, fases con progreso por
  bucket, agentes (estado, tipo, rol, carga, última tool, resultPreview,
  promptPreview), narrador (logs), resultado final. Vivo → modelo live;
  terminado → journal final.
- `GET /api/run/<runId>/agent/<agentId>` — transcript completo: meta
  (agentType, model, tokens totales) + lista ordenada de eventos:
  `{ts, kind: prompt | assistant_text | tool_use | tool_result,
     tool?, input?, output?, tokens?}`.
- `GET /api/health` — `{ok, version, root}`; el comando lo usa para no lanzar
  duplicados.
- `POST /api/shutdown` — apaga el servidor (solo escucha en localhost).

Errores de datos (fichero corrupto, transcript ausente) se devuelven como campo
`error` en el JSON del recurso afectado; la respuesta HTTP sigue siendo 200 y
la UI lo pinta como aviso. 404 solo para rutas/ids inexistentes.

### parse_transcript_full — mapeo de registros del `.jsonl`

| Registro origen | Evento emitido |
| --- | --- |
| 1er `type:user` con content texto | `prompt` |
| `type:assistant` → blocks `tool_use` | `tool_use` (name + input completo) |
| `type:user` posteriores → blocks `tool_result` | `tool_result` (output, truncado a 8 KB con flag `truncated`) |
| `type:assistant` → blocks `text` | `assistant_text` |
| resto (attachments, deltas, meta) | ignorado |

Cada evento lleva `ts` (campo `timestamp` ISO del registro). Los `usage.output_tokens`
de cada assistant se acumulan y se exponen en meta.

## UI — 3 niveles con hash-routing

Rutas: `#/` · `#/run/<runId>` · `#/run/<runId>/agent/<agentId>` (enlazables,
botón atrás del navegador funciona).

1. **Dashboard** — tarjetas de runs activos arriba (punto pulsante, nº agentes
   en curso con su acción actual, "última actividad hace Xs"); tabla de
   histórico debajo (estado, agentes, duración, inicio, nombre) ordenada por
   inicio desc.
2. **Run** — cabecera (nombre, estado, duración, tokens, modelo, taskId);
   stepper horizontal de fases con hechas/total y color por estado; agentes
   agrupados por fase, una fila por agente (estado ▶ pulsante /✅/✖/⏳/⊘, tipo,
   carga `calls · tok`, última tool, preview de resultado) → click abre el
   agente; sección narrador (logs) y resultado final JSON colapsable.
3. **Agente** — prompt asignado colapsable; traza cronológica completa:
   tool calls (resumen inline, JSON de args expandible), tool results
   (colapsados por defecto), textos del asistente, cada uno con hora y delta
   respecto al anterior; auto-scroll al final si el agente está vivo (toggle).

Comportamiento en vivo: la vista activa hace poll de SU endpoint cada 2 s,
compara el cuerpo con el anterior y solo re-renderiza si cambió (sin
parpadeo, preserva estados expandidos por id de evento). Runs con estado final
dejan de refrescar.

Estética: dark theme tipo monitor (fondo casi negro, monoespaciada para ids y
tools, acentos por estado: verde=running, azul=done, rojo=error, gris=queued).
Responsive básico; sin dependencias externas (CSP-safe, funciona offline).

## Comando `/workflow-status:web`

`commands/web.md`, mismo patrón `py -X utf8 … || python3 … || python …` que los
comandos existentes:

- Sin args: si `/api/health` responde → informa URL; si no, arranca el server
  en background y responde `http://127.0.0.1:8377`.
- `stop`: llama `POST /api/shutdown` y confirma.
- `--port N` / `--root DIR`: se pasan tal cual al script.

## Bordes

- JSON a medio escribir → `read_json_retry` (ya existe).
- Runs zombie → ventana de actividad 1800 s (ya existe, `--active-window`).
- Transcripts grandes → `TranscriptCache` por `(path, mtime, size)`: un poll no
  re-parsea lo no cambiado; tool_results enormes se truncan en servidor con
  flag para que la UI ofrezca "ver completo" (endpoint con `?full=1`).
- Windows: sin paths hardcoded, `os.path` en todo; el reconfigure UTF-8 vive en
  el módulo importado.
- Seguridad: bind exclusivo 127.0.0.1; sin auth (local); shutdown solo local.

## Testing (pytest, `plugins/workflow-status/tests/`)

Fixtures sintéticos: árbol `projects/<proj>/<sess>/` con un run terminado
(journal final), un run vivo (journal.jsonl + transcripts) y un transcript
malformado. Tests contra los handlers (sin socket, o con servidor efímero en
puerto 0):

1. `parse_transcript_full`: orden de eventos, mapeo de kinds, tokens, truncado.
2. `/api/index`: merge vivo+histórico, dedup por runId, orden.
3. `/api/run/<id>`: vivo vs terminado, fases, buckets.
4. `/api/run/<id>/agent/<aid>`: transcript completo + error como campo si el
   fichero está corrupto.

UI: verificación manual en navegador (sin tests E2E).

## Fuera de alcance

- WebSockets/SSE, auth, HTTPS, multi-usuario.
- Modificar `workflow-status.py` salvo que un import lo exija (y sería mínimo).
- Acciones sobre los workflows (parar/reanudar) — es un visor de solo lectura.
