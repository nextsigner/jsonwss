#!/usr/bin/env python3
"""
jsonwss - Servidor WebSocket "espejo" de JSON.

Cada JSON que manda un cliente rebota a todos los clientes conectados a la
misma sala (incluido el que lo mandó, salvo que se use --solo-otros).
La sala es la ruta de la URL:  ws://servidor:8765/mi-sala
(ws://servidor:8765/ es la sala "general").

Solo usa la biblioteca estándar de Python (3.10 o superior). No hace falta pip.

Uso:
    python3 jsonwss.py                      # escucha en 0.0.0.0:8765
    python3 jsonwss.py --port 9000
    python3 jsonwss.py --solo-otros         # no devuelve el mensaje al que lo mandó

Mensajes que genera el propio servidor (siempre tienen la clave "jsonwss"):
    {"jsonwss": "bienvenida", "id": 3, "sala": "general", "clientes": 2}
    {"jsonwss": "clientes", "sala": "general", "clientes": 3, "evento": "entra", "id": 4}
    {"jsonwss": "error", "detalle": "El mensaje no es JSON válido"}
"""

import argparse
import asyncio
import base64
import hashlib
import json
import logging
import os
import struct
import subprocess
import sys
import time

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_MENSAJE = 1024 * 1024        # 1 MB por mensaje
PING_CADA = 30                   # segundos entre pings
TIEMPO_MUERTO = 90               # sin noticias del cliente en este tiempo -> se cierra

log = logging.getLogger("jsonwss")


class Cerrado(Exception):
    pass


class Cliente:
    _sig_id = 1

    def __init__(self, reader, writer, sala, ip):
        self.reader = reader
        self.writer = writer
        self.sala = sala
        self.ip = ip
        self.id = Cliente._sig_id
        Cliente._sig_id += 1
        self.ultimo = time.monotonic()
        self.lock = asyncio.Lock()
        self.cerrado = False

    # ---------- Envío ----------
    async def _enviar_frame(self, opcode, datos=b""):
        if self.cerrado and opcode != 0x8:
            return
        cab = bytearray([0x80 | opcode])
        n = len(datos)
        if n < 126:
            cab.append(n)
        elif n < 65536:
            cab.append(126)
            cab += struct.pack("!H", n)
        else:
            cab.append(127)
            cab += struct.pack("!Q", n)
        async with self.lock:
            try:
                self.writer.write(bytes(cab) + datos)
                await self.writer.drain()
            except (ConnectionError, OSError):
                self.cerrado = True

    async def enviar_texto(self, texto):
        await self._enviar_frame(0x1, texto.encode("utf-8"))

    async def enviar_json(self, obj):
        await self.enviar_texto(json.dumps(obj, ensure_ascii=False))

    async def ping(self):
        await self._enviar_frame(0x9, b"jsonwss")

    async def cerrar(self, codigo=1000, motivo=""):
        if not self.cerrado:
            await self._enviar_frame(0x8, struct.pack("!H", codigo) + motivo.encode("utf-8")[:120])
            self.cerrado = True
        try:
            self.writer.close()
        except Exception:
            pass

    # ---------- Recepción ----------
    async def _leer_frame(self):
        b1, b2 = await self.reader.readexactly(2)
        fin = bool(b1 & 0x80)
        opcode = b1 & 0x0F
        enmascarado = bool(b2 & 0x80)
        n = b2 & 0x7F
        if n == 126:
            (n,) = struct.unpack("!H", await self.reader.readexactly(2))
        elif n == 127:
            (n,) = struct.unpack("!Q", await self.reader.readexactly(8))
        if n > MAX_MENSAJE:
            raise Cerrado("mensaje demasiado grande")
        if not enmascarado:
            raise Cerrado("el cliente debe enmascarar los frames")
        mascara = await self.reader.readexactly(4)
        datos = bytearray(await self.reader.readexactly(n))
        for i in range(n):
            datos[i] ^= mascara[i & 3]
        self.ultimo = time.monotonic()
        return fin, opcode, bytes(datos)

    async def recibir(self):
        """Devuelve el próximo mensaje de texto o binario completo (str o bytes)."""
        partes = []
        tipo = None
        while True:
            fin, opcode, datos = await self._leer_frame()
            if opcode == 0x8:                       # close
                await self.cerrar()
                raise Cerrado("el cliente cerró")
            if opcode == 0x9:                       # ping -> pong
                await self._enviar_frame(0xA, datos)
                continue
            if opcode == 0xA:                       # pong
                continue
            if opcode in (0x1, 0x2):
                tipo = opcode
                partes = [datos]
            elif opcode == 0x0 and tipo is not None:
                partes.append(datos)
            else:
                raise Cerrado("frame inesperado")
            if sum(len(p) for p in partes) > MAX_MENSAJE:
                raise Cerrado("mensaje demasiado grande")
            if fin:
                mensaje = b"".join(partes)
                return mensaje.decode("utf-8", "replace") if tipo == 0x1 else mensaje


class Servidor:
    def __init__(self, solo_otros=False):
        self.salas = {}
        self.solo_otros = solo_otros

    def clientes_de(self, sala):
        return self.salas.get(sala, set())

    async def difundir(self, sala, texto, excepto=None):
        for c in list(self.clientes_de(sala)):
            if c is not excepto:
                await c.enviar_texto(texto)

    async def avisar_cantidad(self, sala, evento, cliente):
        aviso = json.dumps({
            "jsonwss": "clientes",
            "sala": sala,
            "clientes": len(self.clientes_de(sala)),
            "evento": evento,
            "id": cliente.id,
        }, ensure_ascii=False)
        await self.difundir(sala, aviso)

    async def handshake(self, reader, writer):
        datos = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=10)
        lineas = datos.decode("latin-1").split("\r\n")
        partes = lineas[0].split(" ")
        if len(partes) < 2 or partes[0] != "GET":
            raise Cerrado("pedido inválido")
        ruta = partes[1]
        cabeceras = {}
        for linea in lineas[1:]:
            if ":" in linea:
                k, v = linea.split(":", 1)
                cabeceras[k.strip().lower()] = v.strip()
        clave = cabeceras.get("sec-websocket-key")
        if "websocket" not in cabeceras.get("upgrade", "").lower() or not clave:
            cuerpo = b"jsonwss: servidor WebSocket. Conectate con ws://\n"
            writer.write(b"HTTP/1.1 426 Upgrade Required\r\nContent-Type: text/plain\r\n"
                         b"Content-Length: " + str(len(cuerpo)).encode() + b"\r\nConnection: close\r\n\r\n" + cuerpo)
            await writer.drain()
            raise Cerrado("no es WebSocket")
        acepta = base64.b64encode(hashlib.sha1((clave + GUID).encode()).digest()).decode()
        respuesta = ("HTTP/1.1 101 Switching Protocols\r\n"
                     "Upgrade: websocket\r\n"
                     "Connection: Upgrade\r\n"
                     f"Sec-WebSocket-Accept: {acepta}\r\n")
        protocolos = cabeceras.get("sec-websocket-protocol")
        if protocolos:
            respuesta += f"Sec-WebSocket-Protocol: {protocolos.split(',')[0].strip()}\r\n"
        writer.write((respuesta + "\r\n").encode())
        await writer.drain()
        sala = ruta.split("?", 1)[0].strip("/") or "general"
        return sala

    async def atender(self, reader, writer):
        ip = writer.get_extra_info("peername")
        ip = ip[0] if ip else "?"
        log.info("Conexión entrante desde %s", ip)
        try:
            sala = await self.handshake(reader, writer)
        except Exception as e:
            log.warning("Handshake fallido desde %s: %s", ip, e or type(e).__name__)
            writer.close()
            return

        c = Cliente(reader, writer, sala, ip)
        self.salas.setdefault(sala, set()).add(c)
        log.info("Entra #%d (%s) a la sala '%s' (%d en la sala)", c.id, ip, sala, len(self.salas[sala]))
        await c.enviar_json({"jsonwss": "bienvenida", "id": c.id, "sala": sala,
                             "clientes": len(self.salas[sala])})
        await self.avisar_cantidad(sala, "entra", c)

        try:
            while True:
                msg = await c.recibir()
                if isinstance(msg, bytes):
                    await c.enviar_json({"jsonwss": "error", "detalle": "Solo se aceptan mensajes de texto JSON"})
                    continue
                try:
                    json.loads(msg)
                except ValueError:
                    await c.enviar_json({"jsonwss": "error", "detalle": "El mensaje no es JSON válido"})
                    continue
                await self.difundir(sala, msg, excepto=c if self.solo_otros else None)
        except (Cerrado, asyncio.IncompleteReadError, ConnectionError, OSError) as e:
            log.debug("Cliente #%d: %s", c.id, e)
        finally:
            self.salas.get(sala, set()).discard(c)
            if not self.salas.get(sala):
                self.salas.pop(sala, None)
            await c.cerrar()
            log.info("Sale #%d de la sala '%s' (%d en la sala)", c.id, sala, len(self.clientes_de(sala)))
            await self.avisar_cantidad(sala, "sale", c)

    async def vigilar(self):
        """Manda pings y cierra a los clientes que dejaron de responder."""
        while True:
            await asyncio.sleep(PING_CADA)
            ahora = time.monotonic()
            for sala in list(self.salas.values()):
                for c in list(sala):
                    if ahora - c.ultimo > TIEMPO_MUERTO:
                        log.info("Cliente #%d no responde, se cierra", c.id)
                        await c.cerrar(1001, "sin respuesta")
                    else:
                        await c.ping()


DIR = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(DIR, "jsonwss.sh")


async def git(*argumentos, timeout=60):
    """Ejecuta git en la carpeta del servidor y devuelve (código, salida)."""
    # git usa las bibliotecas del sistema, no las del Python compilado.
    env = {k: v for k, v in os.environ.items() if k not in ("LD_LIBRARY_PATH", "LD_LIBRARY")}
    env["GIT_TERMINAL_PROMPT"] = "0"
    proc = await asyncio.create_subprocess_exec(
        "git", *argumentos, cwd=DIR, env=env,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        salida, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        return 1, "tiempo agotado"
    return proc.returncode, salida.decode("utf-8", "replace").strip()


async def vigilar_repo(cada):
    """Cada `cada` segundos compara el commit local con el de GitHub.
    Si hay uno nuevo, lanza 'jsonwss.sh actualizar' (detiene, git pull, reinicia)."""
    try:
        cod, rama = await git("rev-parse", "--abbrev-ref", "HEAD")
    except FileNotFoundError:
        log.warning("Auto-actualización desactivada: git no está instalado")
        return
    if cod != 0:
        log.warning("Auto-actualización desactivada: %s no es un repositorio git", DIR)
        return
    if not os.path.exists(SCRIPT):
        log.warning("Auto-actualización desactivada: falta %s", SCRIPT)
        return
    log.info("Auto-actualización activa: se revisa GitHub (rama %s) cada %d s", rama, cada)
    while True:
        await asyncio.sleep(cada)
        cod, local = await git("rev-parse", "HEAD")
        cod2, remoto = await git("ls-remote", "origin", f"refs/heads/{rama}")
        if cod != 0 or cod2 != 0 or not remoto:
            log.debug("No se pudo consultar GitHub: %s", remoto)
            continue
        remoto = remoto.split()[0]
        if remoto == local:
            continue
        log.info("Hay cambios en GitHub (%s -> %s). Actualizando...", local[:7], remoto[:7])
        # En una sesión aparte, para que el script siga vivo cuando detenga a este proceso.
        subprocess.Popen(["bash", SCRIPT, "actualizar", *sys.argv[1:]], cwd=DIR,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        return


async def principal(args):
    srv = Servidor(solo_otros=args.solo_otros)
    server = await asyncio.start_server(srv.atender, args.host, args.port)
    log.info("jsonwss escuchando en ws://%s:%d/  (sala = ruta de la URL)", args.host, args.port)
    try:
        import socket
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        log.info("IP local de este equipo: %s  ->  los clientes usan ws://%s:%d/general", s.getsockname()[0], s.getsockname()[0], args.port)
        s.close()
    except OSError:
        pass
    asyncio.create_task(srv.vigilar())
    if args.revisar_cada > 0:
        asyncio.create_task(vigilar_repo(args.revisar_cada))
    async with server:
        await server.serve_forever()


def main():
    p = argparse.ArgumentParser(description="Servidor WebSocket espejo de JSON")
    p.add_argument("--host", default="0.0.0.0", help="dirección donde escuchar (por defecto 0.0.0.0)")
    p.add_argument("--port", type=int, default=8765, help="puerto (por defecto 8765)")
    p.add_argument("--solo-otros", action="store_true", help="no devolver el mensaje al cliente que lo mandó")
    p.add_argument("--debug", action="store_true", help="mostrar más detalles en el registro")
    p.add_argument("--revisar-cada", type=int, default=60, metavar="SEG",
                   help="cada cuántos segundos buscar cambios en GitHub y auto-actualizarse (0 = nunca; por defecto 60)")
    args = p.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.debug else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    try:
        asyncio.run(principal(args))
    except KeyboardInterrupt:
        log.info("Servidor detenido")


if __name__ == "__main__":
    main()
