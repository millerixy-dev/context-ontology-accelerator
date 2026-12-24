# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VKG demo service: the artifact hand-over contract of the native VKG entrypoint.

The real VKG task reads ``ontologies/{ns}/latest/`` once at start
(packages/vkg entrypoint semantics; vkg-stack.ts scales services per
namespace). This stand-in reproduces exactly that contract for the reload
acceptance (task 2.5 / 4.1): it serves the ontologyVersion of whatever
``latest/manifest.json`` holds, reloading only when told to.

    GET  /health   -> {"namespace": ..., "ontologyVersion": "vN"|null, "digest": ...}
    POST /reload   -> re-reads latest/, returns {"reloaded": true, "ontologyVersion": ...}

Runs as the compose `vkg-demo` service on 127.0.0.1:8336. Stdlib + boto3 for S3.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import boto3
from botocore.config import Config

HOST = os.getenv("VKG_DEMO_HOST", "0.0.0.0")
PORT = int(os.getenv("VKG_DEMO_PORT", "8336"))
BUCKET = os.getenv("ONTOLOGY_ARTIFACTS_BUCKET", "")
S3_ENDPOINT = os.getenv("AWS_ENDPOINT_URL_S3", "")
PREFIX = "ontologies"

_state: dict = {"ontologyVersion": None, "digest": None}
_lock = threading.Lock()
_current_ns: str = os.getenv("VKG_DEMO_NAMESPACE", "")


def _s3():
    return boto3.client(
        "s3",
        region_name=os.getenv("AWS_DEFAULT_REGION", "us-east-1"),
        endpoint_url=S3_ENDPOINT or None,
        aws_access_key_id=os.getenv("AWS_ACCESS_KEY_ID", "demo"),
        aws_secret_access_key=os.getenv("AWS_SECRET_ACCESS_KEY", "demo"),
        config=Config(s3={"addressing_style": "path"}, retries={"max_attempts": 2}),
    )


def _read_latest(namespace: str) -> dict:
    """Mirror the VKG entrypoint: load latest/ontology.ttl (+mappings) once per reload."""
    s3 = _s3()
    try:
        ttl = s3.get_object(Bucket=BUCKET, Key=f"{PREFIX}/{namespace}/latest/ontology.ttl")["Body"].read().decode()
        s3.head_object(Bucket=BUCKET, Key=f"{PREFIX}/{namespace}/latest/mappings.r2rml")
    except s3.exceptions.NoSuchKey:
        return {"ontologyVersion": None, "digest": None, "reason": "no latest/ontology.ttl"}
    m = re.search(r'<[^>]+>\s+<http://www\.w3\.org/2002/07/owl#versionInfo>\s+"([^"]+)"', ttl)
    return {"ontologyVersion": m.group(1) if m else None, "digest": hashlib.sha256(ttl.encode()).hexdigest()[:16]}


def health() -> dict:
    """Return the served namespace, ontologyVersion and digest under the lock."""
    with _lock:
        return {"namespace": _current_ns or None, **_state}


def reload_now(namespace: str | None = None) -> dict:
    """Re-read latest/ for the given (or current) namespace and serve its version."""
    global _current_ns
    ns = namespace or _current_ns
    if not ns:
        return {"reloaded": False, "reason": "no namespace given (pass it in the /reload body)"}
    result = _read_latest(ns)
    with _lock:
        _current_ns = ns
        _state.update({k: result.get(k) for k in ("ontologyVersion", "digest")})
    return {"reloaded": True, "namespace": ns, "ontologyVersion": _state["ontologyVersion"], "digest": _state["digest"]}


class Handler(BaseHTTPRequestHandler):
    """Serve /health reads and /reload triggers for the VKG hand-over contract."""

    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: object) -> None:
        """Suppress the default per-request stderr logging."""

    def _send(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        """Answer /health with the current state; reject other paths."""
        if self.path == "/health":
            self._send(200, health())
            return
        self._send(404, {"error": "not found"})

    def do_POST(self) -> None:
        """Reload on /reload (namespace taken from the body); reject other paths."""
        if self.path == "/reload":
            length = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except json.JSONDecodeError:
                body = {}
            self._send(200, reload_now(body.get("namespace")))
            return
        self._send(404, {"error": "not found"})


def main() -> None:
    """Start the VKG demo server and serve until interrupted."""
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    server.daemon_threads = True
    print(f"vkg demo service: :{PORT} bucket={BUCKET} (serves latest/ like the VKG entrypoint)")
    server.serve_forever()


if __name__ == "__main__":
    main()
