"""Подставные серверы для тестов A11 (без сети): API GitHub/GitLab и git по HTTP с входом по токену.

`FakeApi`: маршруты `(метод, путь) -> функция(запрос) -> (код, JSON, заголовки)`, все запросы записываются.
`GitHttpServer`: настоящий `git http-backend` за проверкой Basic-входа (пароль должен быть токеном); так проверяется,
что git получает токен от помощника `mkga vcs credential get`, а не из адреса или аргументов.
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit


class _QuietServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):     # клиент оборвал соединение: в тестах это не ошибка
        pass


class Request:
    def __init__(self, method: str, path: str, query: str, headers: dict, body: bytes):
        self.method, self.path, self.query, self.headers, self.body = method, path, query, headers, body

    def json(self):
        return json.loads(self.body.decode("utf-8")) if self.body else None

    def form(self) -> dict:
        from urllib.parse import parse_qsl
        return dict(parse_qsl(self.body.decode("ascii")))


class FakeApi:
    """HTTP-сервер на 127.0.0.1 со своими маршрутами. Запускается в потоке; `close()` останавливает."""

    def __init__(self):
        self.routes: dict[tuple[str, str], object] = {}
        self.requests: list[Request] = []
        api = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _handle(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                parts = urlsplit(self.path)
                req = Request(self.command, parts.path, parts.query, dict(self.headers.items()), body)
                api.requests.append(req)
                fn = api.routes.get((self.command, parts.path))
                if fn is None:
                    status, data, headers = 404, {"message": "Not Found"}, {}
                else:
                    result = fn(req)
                    status, data, headers = (result + ({},))[:3] if len(result) == 2 else result
                raw = json.dumps(data).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                for k, v in headers.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(raw)

            do_GET = do_POST = do_PUT = do_DELETE = _handle

        self.server = _QuietServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def route(self, method: str, path: str, fn) -> None:
        self.routes[(method, path)] = fn

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class GitHttpServer:
    """git по HTTP (`git http-backend`) с Basic-входом: принимается любой логин и только пароль `token`."""

    def __init__(self, root: Path, token: str, git: Path):
        self.root, self.token, self.git = Path(root), token, Path(git)
        self.auth_seen: list[str] = []          # логины, с которыми пришли (пароль не храним)
        self.denied = 0
        srv = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _handle(self):
                header = self.headers.get("Authorization") or ""
                user = None
                if header.startswith("Basic "):
                    raw = base64.b64decode(header[6:]).decode("utf-8", "replace")
                    name, _sep, password = raw.partition(":")
                    if password == srv.token:
                        user = name or "user"
                if user is None:
                    srv.denied += 1
                    self.send_response(401)
                    self.send_header("WWW-Authenticate", 'Basic realm="mkga-test"')
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                srv.auth_seen.append(user)
                length = int(self.headers.get("Content-Length") or 0)
                if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
                    body = b""
                    while True:
                        size = int(self.rfile.readline().strip(), 16)
                        if size == 0:
                            self.rfile.readline()
                            break
                        body += self.rfile.read(size)
                        self.rfile.readline()
                else:
                    body = self.rfile.read(length) if length else b""
                parts = urlsplit(self.path)
                env = {**os.environ, "GIT_PROJECT_ROOT": str(srv.root), "GIT_HTTP_EXPORT_ALL": "1",
                       "PATH_INFO": parts.path, "QUERY_STRING": parts.query, "REQUEST_METHOD": self.command,
                       "CONTENT_TYPE": self.headers.get("Content-Type", ""), "CONTENT_LENGTH": str(len(body)),
                       "REMOTE_USER": user, "REMOTE_ADDR": "127.0.0.1",
                       "HTTP_CONTENT_ENCODING": self.headers.get("Content-Encoding", ""),
                       "GIT_PROTOCOL": self.headers.get("Git-Protocol", "")}
                proc = subprocess.run([str(srv.git), "http-backend"], input=body, capture_output=True, env=env,
                                      creationflags=0x08000000 if os.name == "nt" else 0)
                head, _sep, payload = proc.stdout.partition(b"\r\n\r\n")
                if not _sep:
                    head, _sep, payload = proc.stdout.partition(b"\n\n")
                status = 200
                headers = []
                for line in head.decode("latin-1").splitlines():
                    key, _s, value = line.partition(":")
                    if key.lower() == "status":
                        status = int(value.strip().split()[0])
                    elif key:
                        headers.append((key.strip(), value.strip()))
                self.send_response(status)
                for k, v in headers:
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = do_POST = _handle

        self.server = _QuietServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.host = f"127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
