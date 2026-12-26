# SPDX-License-Identifier: GPL-3.0-or-later
"""A deliberately small HTTP server: static page, JSON API, live events.

Standard library only (asyncio), one request per connection.  Live data is
pushed with Server-Sent Events, which browsers support natively and which the
KlipperScreen panel can read with nothing but ``urllib``.

The server is meant for a trusted local network, like Moonraker itself.  It
accepts no G-code from clients: the only printer actions are the fixed ones
in ``tuner.py``.  State-changing requests must be JSON and same-origin, which
stops other web pages from driving the printer through a visitor's browser.
"""
from __future__ import annotations

import asyncio
import json
import logging
import mimetypes
import os
from typing import Dict, Optional, Tuple
from urllib.parse import unquote, urlsplit

from . import __version__
from .tuner import Tuner, TunerError

log = logging.getLogger(__name__)

MAX_BODY = 64 * 1024
REASONS = {200: "OK", 204: "No Content", 400: "Bad Request", 403: "Forbidden",
           404: "Not Found", 405: "Method Not Allowed", 409: "Conflict",
           413: "Payload Too Large", 500: "Internal Server Error"}


class HttpError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class Request:
    def __init__(self, method: str, target: str, headers: Dict[str, str],
                 body: bytes):
        self.method = method
        parts = urlsplit(target)
        self.path = unquote(parts.path)
        self.query = parts.query
        self.headers = headers
        self.body = body

    def json(self) -> dict:
        ctype = self.headers.get("content-type", "").split(";")[0].strip()
        if ctype != "application/json":
            raise HttpError(400, "Content-Type must be application/json")
        try:
            data = json.loads(self.body.decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            raise HttpError(400, "Body is not valid JSON")
        if not isinstance(data, dict):
            raise HttpError(400, "Body must be a JSON object")
        return data


class HttpServer:
    def __init__(self, tuner: Tuner, host: str, port: int,
                 web_dir: Optional[str] = None):
        self.tuner = tuner
        self.host = host
        self.port = port
        self.web_dir = os.path.realpath(
            web_dir or os.path.join(os.path.dirname(__file__), "web"))
        self._server: Optional[asyncio.AbstractServer] = None
        self._conns: set = set()

    async def start(self) -> None:
        self._server = await asyncio.start_server(
            self._client, self.host or None, self.port, reuse_address=True,
            limit=MAX_BODY)
        if self.port == 0:
            self.port = self._server.sockets[0].getsockname()[1]
        log.info("listening on http://%s:%d", self.host or "*", self.port)

    async def stop(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            server.close()
        # Open event streams must go first: since Python 3.12
        # wait_closed() also waits for active connections.
        for task in list(self._conns):
            task.cancel()
        if server is not None:
            try:
                await asyncio.wait_for(server.wait_closed(), 2.0)
            except asyncio.TimeoutError:
                pass

    # ------------------------------------------------------------------
    async def _client(self, reader: asyncio.StreamReader,
                      writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        self._conns.add(task)
        try:
            try:
                req = await asyncio.wait_for(self._read(reader), 15.0)
            except HttpError as e:
                await self._json(writer, e.status, {"error": str(e)})
                return
            except (asyncio.TimeoutError, asyncio.IncompleteReadError,
                    asyncio.LimitOverrunError, ConnectionError, ValueError):
                return
            try:
                await self._dispatch(req, writer)
            except HttpError as e:
                await self._json(writer, e.status, {"error": str(e)})
            except TunerError as e:
                await self._json(writer, 409, {"error": str(e)})
            except (ConnectionError, OSError):
                pass
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("error handling %s %s", req.method, req.path)
                await self._json(writer, 500, {"error": "Internal error"})
        finally:
            self._conns.discard(task)
            try:
                writer.close()
            except Exception:
                pass

    @staticmethod
    async def _read(reader: asyncio.StreamReader) -> Request:
        head = await reader.readuntil(b"\r\n\r\n")
        lines = head.decode("latin-1").split("\r\n")
        try:
            method, target, _ = lines[0].split(" ", 2)
        except ValueError:
            raise HttpError(400, "Malformed request line")
        headers: Dict[str, str] = {}
        for line in lines[1:]:
            if ":" in line:
                name, value = line.split(":", 1)
                headers[name.strip().lower()] = value.strip()
        try:
            length = int(headers.get("content-length", "0") or 0)
        except ValueError:
            raise HttpError(400, "Bad Content-Length")
        if length < 0 or length > MAX_BODY:
            raise HttpError(413, "Request body too large")
        body = await reader.readexactly(length) if length else b""
        return Request(method.upper(), target, headers, body)

    @staticmethod
    async def _send(writer: asyncio.StreamWriter, status: int, body: bytes,
                    ctype: str, extra: Optional[Dict[str, str]] = None) -> None:
        headers = {"Content-Type": ctype, "Content-Length": str(len(body)),
                   "Connection": "close", "Cache-Control": "no-store",
                   "X-Content-Type-Options": "nosniff",
                   "Referrer-Policy": "no-referrer",
                   "Server": "belt-tuner/%s" % __version__}
        headers.update(extra or {})
        head = "HTTP/1.1 %d %s\r\n" % (status, REASONS.get(status, "OK"))
        head += "".join("%s: %s\r\n" % kv for kv in headers.items()) + "\r\n"
        writer.write(head.encode("latin-1") + body)
        await writer.drain()

    async def _json(self, writer: asyncio.StreamWriter, status: int,
                    obj) -> None:
        try:
            await self._send(writer, status, json.dumps(obj).encode("utf-8"),
                             "application/json")
        except (ConnectionError, OSError):
            pass

    # ------------------------------------------------------------------
    def _check_origin(self, req: Request) -> None:
        """Refuse state-changing requests that come from another web site."""
        origin = req.headers.get("origin")
        if not origin or origin == "null":
            if origin == "null":
                raise HttpError(403, "Cross-origin request refused")
            return
        host = req.headers.get("host", "")
        if urlsplit(origin).netloc.lower() != host.lower():
            raise HttpError(403, "Cross-origin request refused")

    async def _dispatch(self, req: Request, writer: asyncio.StreamWriter) -> None:
        path = req.path
        if req.method in ("GET", "HEAD"):
            if path == "/api/events":
                await self._events(writer)
            elif path == "/api/state":
                self.tuner.touch()
                await self._json(writer, 200, self.tuner.state())
            elif path == "/api/frame":
                self.tuner.touch()
                await self._json(writer, 200, self.tuner.frame() or {})
            elif path == "/api/diagnostics":
                self.tuner.touch()
                await self._json(writer, 200, self.tuner.diagnostics())
            elif path.startswith("/api/captures/"):
                await self._capture(writer, path[len("/api/captures/"):])
            elif path.startswith("/api/"):
                raise HttpError(404, "Unknown endpoint")
            else:
                await self._static(writer, path)
            return
        if req.method != "POST":
            raise HttpError(405, "Method not allowed")
        self._check_origin(req)
        data = req.json()
        self.tuner.touch()
        await self._json(writer, 200, await self._post(path, data))

    async def _post(self, path: str, d: dict) -> dict:
        t = self.tuner
        if path == "/api/session":
            action = d.get("action")
            if action == "start":
                await t.session_start()
            elif action == "stop":
                await t.session_stop("")
            elif action == "recalibrate":
                t.recalibrate()
            else:
                raise HttpError(400, "action must be start, stop or recalibrate")
        elif path == "/api/select":
            t.select(belt=d.get("belt"), mode=d.get("mode"),
                     stage=d.get("stage"))
        elif path == "/api/belt":
            belt = d.get("belt") or t.state()["selected"]
            if "target" in d or "span" in d or d.get("reset"):
                t.set_belt(belt, target=d.get("target"), span=d.get("span"),
                           reset=bool(d.get("reset")))
            if d.get("save"):
                t.save_measurement(belt)
            if d.get("clear_saved"):
                t.clear_saved(None if d.get("all") else belt)
            if d.get("clear_plucks"):
                t.clear_plucks(None if d.get("all") else belt)
        elif path == "/api/park":
            await t.refresh()
            t.set_park(str(d.get("kind", "")), d.get("x"), d.get("y"),
                       d.get("z"), use_current=bool(d.get("use_current")),
                       clear=bool(d.get("clear")))
        elif path == "/api/printer":
            steps = await t.request_action(
                str(d.get("action", "")), confirm=d.get("confirm") is True,
                motors_off=d.get("motors_off"))
            return {"ok": True, "steps": steps}
        elif path == "/api/detector":
            t.set_detector(d.get("values"), reset=bool(d.get("reset")))
        elif path == "/api/capture":
            t.start_capture(d.get("seconds", 10))
        else:
            raise HttpError(404, "Unknown endpoint")
        return {"ok": True}

    # ------------------------------------------------------------------
    async def _events(self, writer: asyncio.StreamWriter) -> None:
        t = self.tuner
        queue = t.subscribe()
        try:
            head = ("HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
                    "Cache-Control: no-store\r\nConnection: close\r\n"
                    "X-Accel-Buffering: no\r\n\r\n")
            writer.write(head.encode("latin-1"))
            self._write_event(writer, "state", t.state())
            if t.frame():
                self._write_event(writer, "frame", t.frame())
            await writer.drain()
            while True:
                try:
                    event, data = await asyncio.wait_for(queue.get(), 10.0)
                except asyncio.TimeoutError:
                    writer.write(b": ping\n\n")
                else:
                    self._write_event(writer, event, data)
                await writer.drain()
        except (ConnectionError, OSError):
            pass
        finally:
            t.unsubscribe(queue)

    @staticmethod
    def _write_event(writer: asyncio.StreamWriter, event: str, data) -> None:
        writer.write(("event: %s\ndata: %s\n\n"
                      % (event, json.dumps(data))).encode("utf-8"))

    async def _capture(self, writer: asyncio.StreamWriter, name: str) -> None:
        path = self.tuner.capture_path(name)
        if path is None:
            raise HttpError(404, "No such capture")
        with open(path, "rb") as f:
            body = f.read()
        await self._send(writer, 200, body, "application/octet-stream", {
            "Content-Disposition": 'attachment; filename="%s"' % name})

    def _resolve(self, path: str) -> Optional[Tuple[str, str]]:
        if path in ("", "/"):
            path = "/index.html"
        full = os.path.realpath(os.path.join(self.web_dir, path.lstrip("/")))
        if os.path.commonpath([full, self.web_dir]) != self.web_dir:
            return None
        if not os.path.isfile(full):
            return None
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript",
                                                  "image/svg+xml"):
            ctype += "; charset=utf-8"
        return full, ctype

    async def _static(self, writer: asyncio.StreamWriter, path: str) -> None:
        found = self._resolve(path)
        if found is None:
            raise HttpError(404, "Not found")
        full, ctype = found
        with open(full, "rb") as f:
            body = f.read()
        await self._send(writer, 200, body, ctype,
                         {"Cache-Control": "no-cache"})
