# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Self-hosted restart/proxy adapter around the unmodified native VKG entrypoint.

One instance serves one configured namespace. Restarting the process group is
the Compose equivalent of replacing an ECS task: artifacts are loaded afresh.
Only the native facade supplies health, ontologyVersion, and translated SQL.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

NAMESPACE = os.environ["NAMESPACE"]
NATIVE_URL = "http://127.0.0.1:8080"
_process: subprocess.Popen | None = None
_lock = threading.Lock()


def native_request(path: str, data: bytes | None = None) -> tuple[int, dict]:
    """Return native JSON, preserving native error status codes."""
    try:
        request = Request(NATIVE_URL + path, data=data, headers={"Content-Type": "application/json"})
        with urlopen(request, timeout=30) as response:
            return response.status, json.loads(response.read())
    except HTTPError as error:
        return error.code, json.loads(error.read())
    except (URLError, TimeoutError, ConnectionError):
        return 503, {"error": "native VKG unavailable"}


def start_native() -> None:
    """Replace both native processes; never leave an old Ontop process serving."""
    global _process
    if _process is not None:
        try:
            os.killpg(_process.pid, signal.SIGTERM)
            _process.wait(timeout=10)
        except ProcessLookupError:
            pass
        except subprocess.TimeoutExpired:
            os.killpg(_process.pid, signal.SIGKILL)
            _process.wait()
        # The shell execs the facade, while Ontop is another group member.
        # Ensure the old JVM is gone even if the leader already exited.
        with contextlib.suppress(ProcessLookupError):
            os.killpg(_process.pid, signal.SIGKILL)
    shutil.rmtree("/app/ontology", ignore_errors=True)
    os.makedirs("/app/ontology", exist_ok=True)
    _process = subprocess.Popen(["/app/entrypoint.sh"], start_new_session=True)


def reload_native(namespace: str, version: str | None) -> tuple[int, dict]:
    """Confirm actual reformulation readiness and version after a restart."""
    if namespace != NAMESPACE:
        return 409, {"reloaded": False, "reason": "namespace does not match this VKG instance"}
    with _lock:
        start_native()
        started = time.monotonic()
        deadline = started + float(os.getenv("VKG_READY_TIMEOUT", "210"))
        while time.monotonic() < deadline:
            status, health = native_request("/health")
            if status == 200 and (version is None or health.get("ontologyVersion") == version):
                return 200, {**health, "namespace": NAMESPACE, "reloaded": True}
            if _process is not None and _process.poll() is not None:
                break
            if time.monotonic() - started > 15 and "HTTP Error 500" in str(health.get("reason", "")):
                break
            time.sleep(1)
        return 503, {"reloaded": False, "reason": "native translation readiness/version check failed"}


class Handler(BaseHTTPRequestHandler):
    """Expose native translation plus the private restart operation."""

    def log_message(self, fmt: str, *args: object) -> None:
        """Avoid logging query text."""

    def send_json(self, status: int, body: dict) -> None:
        """Return a bounded JSON response."""
        payload = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:
        """Report readiness measured by the native facade."""
        if self.path != "/health":
            self.send_json(404, {"error": "not found"})
            return
        status, body = native_request("/health")
        self.send_json(status, {**body, "namespace": NAMESPACE})

    def do_POST(self) -> None:
        """Proxy translations unchanged and serialize reloads."""
        try:
            data = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            body = json.loads(data)
            if not isinstance(body, dict):
                raise ValueError("expected object")
        except (ValueError, json.JSONDecodeError):
            self.send_json(400, {"error": "invalid JSON object"})
            return
        if self.path == "/reload":
            self.send_json(*reload_native(body.get("namespace", ""), body.get("version")))
        elif self.path == "/sparql/translate":
            if body.get("namespace") != NAMESPACE:
                self.send_json(409, {"error": "namespace does not match this VKG instance"})
                return
            self.send_json(*native_request(self.path, data))
        else:
            self.send_json(404, {"error": "not found"})


if __name__ == "__main__":
    start_native()
    ThreadingHTTPServer(("0.0.0.0", 8336), Handler).serve_forever()
