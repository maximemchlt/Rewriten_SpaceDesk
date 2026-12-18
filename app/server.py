"""Mini serveur HTTP + WebSocket (asyncio, sans dépendance).

N'écoute que sur 127.0.0.1 : la tablette y accède par le tunnel `adb reverse`.
Les connexions WebSocket dont l'en-tête Origin n'est pas la page de l'app sont refusées,
pour qu'un site web ouvert sur le PC ne puisse pas voir l'écran ni piloter la souris.
"""
import asyncio
import base64
import hashlib
import logging
import os
import socket
import struct

log = logging.getLogger("server")
WS_MAGIC = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".json": "application/manifest+json",
         ".svg": "image/svg+xml", ".png": "image/png"}


def _unmask(data, key):
    n = len(data)
    k = (key * (n // 4 + 1))[:n]
    return (int.from_bytes(data, "little") ^ int.from_bytes(k, "little")).to_bytes(n, "little")


class WebSocket:
    def __init__(self, reader, writer, peer):
        self.reader, self.writer, self.peer = reader, writer, peer
        self.alive = True
        self.lock = asyncio.Lock()
        self.inflight = 0
        self.ack = asyncio.Event()
        self.info = {}

    async def recv(self):
        """Renvoie str (texte), bytes (binaire) ou None (fermé)."""
        parts, kind = [], None
        try:
            while True:
                h = await self.reader.readexactly(2)
                fin, op = h[0] & 0x80, h[0] & 0x0F
                masked, ln = h[1] & 0x80, h[1] & 0x7F
                if ln == 126:
                    ln = struct.unpack(">H", await self.reader.readexactly(2))[0]
                elif ln == 127:
                    ln = struct.unpack(">Q", await self.reader.readexactly(8))[0]
                if ln > 4 * 1024 * 1024:
                    raise ConnectionError("message trop gros")
                key = await self.reader.readexactly(4) if masked else None
                data = await self.reader.readexactly(ln) if ln else b""
                if key:
                    data = _unmask(data, key)
                if op == 0x8:
                    await self.close()
                    return None
                if op == 0x9:
                    await self._send(0xA, data)
                    continue
                if op == 0xA:
                    continue
                if op in (0x1, 0x2):
                    kind, parts = op, [data]
                else:
                    parts.append(data)
                if fin:
                    payload = b"".join(parts)
                    return payload.decode("utf-8", "replace") if kind == 0x1 else payload
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            self.alive = False
            return None

    async def _send(self, op, data):
        n = len(data)
        if n < 126:
            hdr = bytes((0x80 | op, n))
        elif n < 65536:
            hdr = bytes((0x80 | op, 126)) + struct.pack(">H", n)
        else:
            hdr = bytes((0x80 | op, 127)) + struct.pack(">Q", n)
        async with self.lock:
            self.writer.write(hdr)
            self.writer.write(data)
            await self.writer.drain()

    async def send_text(self, s):
        try:
            await self._send(0x1, s.encode("utf-8"))
        except (ConnectionError, OSError):
            self.alive = False

    async def send_bytes(self, b):
        try:
            await self._send(0x2, b)
        except (ConnectionError, OSError):
            self.alive = False

    async def close(self):
        if not self.alive:
            return
        self.alive = False
        try:
            await asyncio.wait_for(self._send(0x8, b""), 1)
        except (asyncio.TimeoutError, ConnectionError, OSError):
            pass
        try:
            self.writer.close()
        except OSError:
            pass


class WebServer:
    def __init__(self, web_dir, port, on_ws):
        self.web_dir = web_dir
        self.port = port
        self.on_ws = on_ws
        self.server = None

    async def start(self):
        if self.server:
            return
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", self.port)
        log.info("serveur sur http://127.0.0.1:%d", self.port)

    async def stop(self):
        if self.server:
            self.server.close()
            try:
                await asyncio.wait_for(self.server.wait_closed(), 2)
            except asyncio.TimeoutError:
                pass
            self.server = None

    def _allowed_origin(self, origin):
        return origin in (f"http://localhost:{self.port}", f"http://127.0.0.1:{self.port}")

    async def _handle(self, reader, writer):
        peer = writer.get_extra_info("peername")
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, OSError):
            writer.close()
            return
        lines = head.decode("latin-1").split("\r\n")
        try:
            method, target, _ = lines[0].split(" ", 2)
        except ValueError:
            writer.close()
            return
        headers = {}
        for ln in lines[1:]:
            if ":" in ln:
                k, v = ln.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        path = target.split("?", 1)[0]

        if path == "/ws" and headers.get("upgrade", "").lower() == "websocket":
            if not self._allowed_origin(headers.get("origin", "")):
                log.warning("WebSocket refusé (origine %r)", headers.get("origin"))
                await self._respond(writer, 403, b"Forbidden", "text/plain")
                return
            key = headers.get("sec-websocket-key", "")
            accept = base64.b64encode(hashlib.sha1((key + WS_MAGIC).encode()).digest()).decode()
            writer.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                          f"Sec-WebSocket-Accept: {accept}\r\n\r\n").encode())
            sock = writer.get_extra_info("socket")
            if sock is not None:
                try:
                    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                except OSError:
                    pass
            ws = WebSocket(reader, writer, peer)
            try:
                await self.on_ws(ws)
            except Exception:  # noqa: BLE001
                log.exception("erreur WebSocket")
            finally:
                await ws.close()
            return

        if method != "GET":
            await self._respond(writer, 405, b"Method Not Allowed", "text/plain")
            return
        name = "index.html" if path in ("/", "") else path.lstrip("/")
        if "/" in name or "\\" in name or name.startswith("."):
            await self._respond(writer, 404, b"Not found", "text/plain")
            return
        fp = os.path.join(self.web_dir, name)
        ext = os.path.splitext(name)[1].lower()
        if ext not in TYPES or not os.path.isfile(fp):
            await self._respond(writer, 404, b"Not found", "text/plain")
            return
        with open(fp, "rb") as f:
            body = f.read()
        await self._respond(writer, 200, body, TYPES[ext])

    async def _respond(self, writer, code, body, ctype):
        reason = {200: "OK", 403: "Forbidden", 404: "Not Found", 405: "Method Not Allowed"}.get(code, "OK")
        writer.write((f"HTTP/1.1 {code} {reason}\r\nContent-Type: {ctype}\r\nContent-Length: {len(body)}\r\n"
                      "Cache-Control: no-cache\r\nConnection: close\r\n\r\n").encode() + body)
        try:
            await writer.drain()
        except OSError:
            pass
        writer.close()
