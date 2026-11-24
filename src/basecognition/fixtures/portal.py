"""Mock enterprise portal (stdlib HTTP server on loopback) for the offboarding demo/tests."""

from __future__ import annotations

import html
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


class MockPortal:
    def __init__(self, dataset: dict[str, Any]) -> None:
        self.dataset = dataset
        self.requests: list[str] = []
        portal = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:  # keep test output quiet
                return

            def do_GET(self) -> None:
                portal.requests.append(self.path)
                status, body = portal.render(self.path)
                self.send_response(status)
                self.send_header("content-type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(body.encode())

            def do_POST(self) -> None:
                portal.requests.append(f"POST {self.path}")
                self.send_response(405)
                self.end_headers()

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def __enter__(self) -> MockPortal:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()

    def render(self, path: str) -> tuple[int, str]:
        if self.dataset.get("down"):
            return 503, "<h1>maintenance</h1>"
        prefix = "/employees/"
        if not path.startswith(prefix):
            return 404, "<h1>not found</h1>"
        emp = self.dataset.get("employees", {}).get(path[len(prefix) :])
        if emp is None:
            return 404, "<h1>no such employee</h1>"
        drift = self.dataset.get("drift", False)
        status_id = "acct-state" if drift else "account-status"
        rows = "".join(
            f'<tr class="app" data-app="{html.escape(a)}"><td>{html.escape(a)}</td>'
            f'<td class="access">{html.escape(v)}</td></tr>'
            for a, v in emp["apps"].items()
        )
        body = (
            "<html><body><main>"
            f'<h1 id="employee" data-employee-id="{html.escape(emp["id"])}">'
            f"{html.escape(emp['name'])}</h1>"
            f'<p>Account: <span id="{status_id}">{html.escape(emp["status"])}</span></p>'
            f'<table id="access"><tbody>{rows}</tbody></table>'
            '<img src="https://tracker.example.test/pixel.gif" alt="">'
            "</main></body></html>"
        )
        return 200, body
