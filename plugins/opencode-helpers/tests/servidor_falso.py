#!/usr/bin/env python3
"""Modelo de mentira para probar opencode sin mandar nada fuera.

Habla el protocolo de OpenAI (`/v1/chat/completions`, en streaming) en 127.0.0.1 y
guarda cada petición recibida: es la única forma de ver EXACTAMENTE qué sale hacia un
modelo externo. Las respuestas salen de un guion: una lista de pasos, cada uno un texto
o una llamada a herramienta.
"""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def paso_texto(texto):
    return {"texto": texto}


def paso_herramienta(nombre, **argumentos):
    return {"herramienta": nombre, "argumentos": argumentos}


def paso_cupo():
    return {"estado": 429, "error": {
        "type": "FreeUsageLimitError",
        "message": "Free usage limit reached. Free models work in OpenCode "
                   "(https://opencode.ai); subscribe to OpenCode Go to keep going: "
                   "https://opencode.ai/go"}}


def paso_fallo():
    """Un fallo del servicio que no es de cupo y que opencode no reintenta."""
    return {"estado": 400, "error": {"type": "invalid_request_error", "message": "modelo roto"}}


def paso_mudo(segundos):
    return {"mudo": segundos}


class ServidorFalso:
    def __init__(self, guion):
        self.guion = list(guion)
        self.peticiones = []
        falso = self

        class Manejador(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_POST(self):
                cuerpo = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                peticion = json.loads(cuerpo or b"{}")
                falso.peticiones.append(peticion)
                # la petición del título no lleva herramientas: no consume guion
                if not peticion.get("tools"):
                    return self._texto("Título de prueba")
                paso = falso.guion.pop(0) if falso.guion else paso_texto("fin del guion")
                if paso.get("mudo"):
                    time.sleep(paso["mudo"])
                    return self._texto("tarde")
                if paso.get("estado"):
                    dato = json.dumps({"error": paso["error"]}).encode()
                    self.send_response(paso["estado"])
                    self.send_header("Content-Type", "application/json")
                    self.send_header("retry-after", "3600")
                    self.send_header("Content-Length", str(len(dato)))
                    self.end_headers()
                    return self.wfile.write(dato)
                if paso.get("herramienta"):
                    return self._envia([{"tool_calls": [{
                        "index": 0, "id": "call_%d" % len(falso.peticiones),
                        "type": "function", "function": {
                            "name": paso["herramienta"],
                            "arguments": json.dumps(paso["argumentos"])}}]}], "tool_calls")
                return self._texto(paso["texto"])

            def _texto(self, texto):
                self._envia([{"content": texto}], "stop")

            def _envia(self, deltas, fin):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Connection", "close")
                self.end_headers()
                trozos = [{"role": "assistant"}] + deltas
                for d in trozos:
                    self._trozo({"delta": d, "index": 0, "finish_reason": None})
                self._trozo({"delta": {}, "index": 0, "finish_reason": fin})
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
                self.close_connection = True

            def _trozo(self, eleccion):
                self.wfile.write(b"data: " + json.dumps({
                    "id": "falso", "object": "chat.completion.chunk", "created": 1,
                    "model": "falso", "choices": [eleccion],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1,
                              "total_tokens": 2}}).encode() + b"\n\n")
                self.wfile.flush()

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Manejador)
        self.http.daemon_threads = True
        self.url = "http://127.0.0.1:%d/v1" % self.http.server_address[1]
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def proveedor(self):
        """Trozo de configuración de opencode que lo da de alta como `falso/falso`."""
        return {"falso": {"npm": "@ai-sdk/openai-compatible", "name": "falso",
                          "options": {"baseURL": self.url, "apiKey": "nada"},
                          "models": {n: {"name": n, "tool_call": True,
                                         "limit": {"context": 200000, "output": 8000}}
                                     for n in ("falso", "otro")}}}

    def sistema(self, n=0):
        """Todo lo que se mandó como instrucciones en la petición n con herramientas."""
        con = [p for p in self.peticiones if p.get("tools")]
        return "\n".join(json.dumps(m.get("content"), ensure_ascii=False)
                         for m in con[n]["messages"] if m["role"] == "system")

    def herramientas(self, n=0):
        con = [p for p in self.peticiones if p.get("tools")]
        return sorted(t["function"]["name"] for t in con[n]["tools"])

    def cierra(self):
        self.http.shutdown()
        self.http.server_close()
