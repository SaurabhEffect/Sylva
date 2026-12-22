"""A stand-in for the Tauri shell, so the real front end can be driven in a real browser.

The page is served exactly as the app serves it (same files, same Content-Security-Policy as
``tauri.conf.json``). ``window.__TAURI__.core.invoke`` is replaced by a ``fetch`` to this server, which
hands ``engine_command`` to a *real* ``IPCServer`` (with a fake speech model). So these tests check the
front end against the real protocol, answers and error codes, not against a hand-written mock.
"""

from __future__ import annotations

import json
import mimetypes
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

ROOT = Path(__file__).resolve().parents[2]
UI_DIR = ROOT / "src-ui"
CSP = json.loads((ROOT / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))["app"]["security"]["csp"]

INIT_SCRIPT = """
(() => {
  const call = async (cmd, args) => {
    const response = await fetch("/__tauri/invoke", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ cmd, args: args || {} }),
    });
    const body = await response.json();
    if (!body.ok) throw body.error;
    return body.result;
  };
  window.__TAURI__ = {
    core: { invoke: call, convertFileSrc: (path) => "/__audio?path=" + encodeURIComponent(path) },
  };
})();
"""

MIME = {".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8", ".html": "text/html; charset=utf-8"}


class Shell:
    """Serves ``src-ui`` and relays ``engine_command`` to an in-process engine."""

    def __init__(self, engine, data_root: Path):
        self.engine = engine
        self.data_root = Path(data_root)
        self.broken = False  # pretend the engine process is gone
        self.restarts = 0
        self.calls: list[tuple[str, dict]] = []
        self._lock = threading.Lock()  # the real engine answers one request at a time
        self._next = 0
        shell = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):  # keep test output quiet
                pass

            def _send(self, status: int, body: bytes, content_type: str, extra: dict | None = None):
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Content-Security-Policy", CSP)
                self.send_header("Cache-Control", "no-store")
                for key, value in (extra or {}).items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                parsed = urlparse(self.path)
                if parsed.path == "/__audio":
                    return self._audio(unquote(parse_qs(parsed.query).get("path", [""])[0]))
                relative = parsed.path.lstrip("/") or "index.html"
                target = (UI_DIR / relative).resolve()
                if UI_DIR.resolve() not in target.parents and target != UI_DIR.resolve() or not target.is_file():
                    return self._send(404, b"not found", "text/plain")
                kind = MIME.get(target.suffix) or mimetypes.guess_type(target.name)[0] or "application/octet-stream"
                return self._send(200, target.read_bytes(), kind)

            def _audio(self, path: str):
                audio_dir = (shell.data_root / "audio").resolve()
                target = Path(path).resolve()
                if audio_dir not in target.parents or not target.is_file():
                    return self._send(404, b"not found", "text/plain")
                data = target.read_bytes()
                kind = mimetypes.guess_type(target.name)[0] or "audio/wav"
                header = self.headers.get("Range")
                if header and header.startswith("bytes="):
                    start_text, _, end_text = header[6:].partition("-")
                    start = int(start_text or 0)
                    end = int(end_text) if end_text else len(data) - 1
                    chunk = data[start : end + 1]
                    return self._send(
                        206,
                        chunk,
                        kind,
                        {
                            "Content-Range": f"bytes {start}-{start + len(chunk) - 1}/{len(data)}",
                            "Accept-Ranges": "bytes",
                        },
                    )
                return self._send(200, data, kind, {"Accept-Ranges": "bytes"})

            def do_POST(self):
                if urlparse(self.path).path != "/__tauri/invoke":
                    return self._send(404, b"not found", "text/plain")
                size = int(self.headers.get("Content-Length", "0"))
                request = json.loads(self.rfile.read(size) or b"{}")
                body = json.dumps(shell.invoke(request.get("cmd", ""), request.get("args") or {}), ensure_ascii=False)
                return self._send(200, body.encode("utf-8"), "application/json; charset=utf-8")

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    # Tauri commands used by the front end.
    def invoke(self, cmd: str, args: dict) -> dict:
        if cmd == "engine_status":
            return {"ok": True, "result": self.status()}
        if cmd == "engine_restart":
            self.broken = False
            self.restarts += 1
            return {"ok": True, "result": self.status()}
        if cmd != "engine_command":
            return {
                "ok": False,
                "error": {"code": "UNKNOWN_COMMAND", "message": f"No such shell command: {cmd}", "details": {}},
            }
        command, payload = args.get("command", ""), args.get("payload") or {}
        if self.broken:
            return {
                "ok": False,
                "error": {
                    "code": "ENGINE_UNAVAILABLE",
                    "message": "The engine stopped before it could answer (exit code 3).",
                    "details": {
                        "stderr_tail": [
                            "Traceback (most recent call last):",
                            "ModuleNotFoundError: No module named 'numpy'",
                        ]
                    },
                },
            }
        with self._lock:
            self._next += 1
            self.calls.append((command, payload))
            line = json.dumps({"id": self._next, "command": command, "params": payload})
            answer = json.loads(self.engine.handle_request(line))
        if answer.get("ok"):
            return {"ok": True, "result": answer["result"]}
        return {
            "ok": False,
            "error": {
                "code": answer.get("error_code", "ENGINE_ERROR"),
                "message": answer.get("error", ""),
                "details": answer.get("details") or {},
            },
        }

    def status(self) -> dict:
        return {
            "running": not self.broken,
            "pid": None if self.broken else os.getpid(),
            "restarts": self.restarts,
            "last_error": "The engine stopped unexpectedly (exit code 3)." if self.broken else None,
            "stderr_tail": [],
            "data_root": str(self.data_root),
        }

    def commands(self, name: str) -> list[dict]:
        return [payload for command, payload in self.calls if command == name]

    def start(self) -> Shell:
        self._thread.start()
        return self

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
