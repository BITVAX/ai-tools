#!/usr/bin/env python3
"""Sube el PDF de la revisión en pantalla como adjunto de una tarea de Odoo
(project.task).

    python3 subir_pdf.py TAREA RUTA_DEL_PDF [--nombre NOMBRE] [--mcp-json RUTA]

Va por XML-RPC con las credenciales del MCP «odoo-tareas» del .mcp.json (por
defecto, el del directorio actual), que no se imprimen: un PDF con capturas no
cabe en la llamada del MCP. El adjunto se llama como el fichero salvo que se
pase --nombre. No pone nota en el chatter. No lo vuelve a subir si ya está con
el mismo contenido, y comprueba el checksum de lo subido. Solo usa la
biblioteca estándar.
"""
import argparse
import base64
import hashlib
import json
import sys
import xmlrpc.client
from pathlib import Path


def credenciales(mcp_json):
    try:
        env = json.loads(Path(mcp_json).read_text(encoding="utf-8"))["mcpServers"][
            "odoo-tareas"]["env"]
        return tuple(env[k] for k in ("ODOO_URL", "ODOO_DB", "ODOO_USER", "ODOO_PASSWORD"))
    except (OSError, ValueError, KeyError, TypeError) as error:
        sys.exit(f"No leo las credenciales de odoo-tareas en {mcp_json}: "
                 f"{type(error).__name__}")


def subir(tarea, ruta, nombre, mcp_json):
    url, db, usuario, clave = credenciales(mcp_json)
    uid = xmlrpc.client.ServerProxy(f"{url}/xmlrpc/2/common").authenticate(
        db, usuario, clave, {}
    )
    if not uid:
        sys.exit("Odoo no acepta las credenciales de odoo-tareas.")
    modelos = xmlrpc.client.ServerProxy(f"{url}/xmlrpc/2/object")

    def rpc(modelo, metodo, *args, **kw):
        return modelos.execute_kw(db, uid, clave, modelo, metodo, list(args), kw)

    contenido = Path(ruta).read_bytes()
    suma = hashlib.sha1(contenido).hexdigest()
    ya = rpc(
        "ir.attachment",
        "search_read",
        [("res_model", "=", "project.task"), ("res_id", "=", tarea), ("name", "=", nombre)],
        fields=["id", "checksum"],
    )
    if any(a["checksum"] == suma for a in ya):
        print("ya estaba subido", ya)
        return
    adjunto = rpc(
        "ir.attachment",
        "create",
        {
            "name": nombre,
            "res_model": "project.task",
            "res_id": tarea,
            "type": "binary",
            "mimetype": "application/pdf",
            "datas": base64.b64encode(contenido).decode(),
        },
    )
    [leido] = rpc(
        "ir.attachment", "read", [adjunto], fields=["name", "file_size", "checksum", "res_id"]
    )
    print(leido, "correcto" if leido["checksum"] == suma else "DISTINTO")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("tarea", type=int, help="id de la tarea (project.task)")
    parser.add_argument("pdf", help="ruta del PDF")
    parser.add_argument("--nombre", help="nombre del adjunto (por defecto, el del fichero)")
    parser.add_argument("--mcp-json", default=".mcp.json",
                        help="fichero con el MCP odoo-tareas (por defecto, ./.mcp.json)")
    args = parser.parse_args(argv)
    if not Path(args.pdf).is_file():
        sys.exit(f"No existe {args.pdf}")
    subir(args.tarea, args.pdf, args.nombre or Path(args.pdf).name, args.mcp_json)


if __name__ == "__main__":
    main()
