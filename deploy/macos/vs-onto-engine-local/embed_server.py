# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Bedrock Runtime invoke_model-compatible embedding server (demo only).

The native ``BedrockEmbedder`` (libs/common/src/coa_common/embeddings.py) calls
``boto3 bedrock-runtime invoke_model`` with the Titan single-text body:

    POST /model/{modelId}/invoke     {"inputText": ..., "dimensions": N, "normalize": true}
    -> {"embedding": [floats], "inputTextTokenCount": int}

This server answers that contract with deterministic hash-based vectors: the
same text always yields the same vector, different texts differ, and the
dimension honours the request. It ignores the SigV4 Authorization header (and
any credentials), which is what ``AWS_ENDPOINT_URL_BEDROCK`` points at.

Not a semantic model — acceptance checks index writes/deletes/searchability
and dimension consistency, not embedding quality.

Usage:
    python3 deploy/macos/vs-onto-engine-local/embed_server.py
    # listens on 127.0.0.1:8183; Engine env: AWS_ENDPOINT_URL_BEDROCK=http://127.0.0.1:8183
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import struct
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LISTEN_HOST = os.getenv("EMBED_SERVER_HOST", "127.0.0.1")
LISTEN_PORT = int(os.getenv("EMBED_SERVER_PORT", "8183"))
DEFAULT_DIMENSIONS = 1024


def _determinant_vector(text: str, dimensions: int) -> list[float]:
    """Deterministic pseudo-embedding: hash bytes -> seeded uniform vector, L2-normalized."""
    seed = hashlib.sha256(text.encode("utf-8")).digest()
    # Expand the seed deterministically to dimensions*4 bytes via a simple counter hash.
    values: list[float] = []
    counter = 0
    while len(values) < dimensions:
        chunk = hashlib.sha256(seed + counter.to_bytes(4, "little")).digest()
        # map bytes to [-1, 1] via fixed-point ints to avoid inf/nan from raw floats
        ints = struct.unpack("<" + "i" * (len(chunk) // 4), chunk)
        values.extend((i / (2**31)) for i in ints)
        counter += 1
    vec = values[:dimensions]
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


class Handler(BaseHTTPRequestHandler):
    """Serve the Bedrock invoke_model contract with deterministic vectors."""

    protocol_version = "HTTP/1.1"
    server_version = "EmbedServer/1.0"

    def log_message(self, fmt: str, *args: object) -> None:
        """Suppress the default per-request stderr logging."""

    def _send(self, status: int, payload: bytes, content_type: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:
        """Answer /ping with ok and reject any other path."""
        if self.path == "/ping":
            self._send(200, b'{"ok": true}')
            return
        self._send(404, b'{"error": "not found"}')

    def do_POST(self) -> None:
        """Serve the Titan single-text and Cohere multi-text embedding contracts."""
        if not self.path.startswith("/model/"):
            self._send(404, b'{"error": "not found"}')
            return
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw or b"{}")
        except (json.JSONDecodeError, TypeError, ValueError) as e:
            self._send(400, json.dumps({"error": f"bad request: {e}"}).encode())
            return
        if (
            "texts" in body
        ):  # Cohere embed-v4 contract: {"texts":[...], "input_type", "output_dimension", "embedding_types"}
            texts = [str(t) for t in body["texts"]]
            if not texts:
                self._send(400, b'{"error": "texts must be non-empty"}')
                return
            dimensions = int(body.get("output_dimension") or DEFAULT_DIMENSIONS)
            vecs = [_determinant_vector(t, dimensions) for t in texts]
            resp = {
                "embeddings": {"float": vecs},
                "inputTextTokenCount": max(1, sum(math.ceil(len(t) / 4) for t in texts)),
            }
            self._send(200, json.dumps(resp).encode())
            return
        # Titan single-text contract: {"inputText": ..., "dimensions": ..., "normalize": ...}
        try:
            text = str(body.get("inputText") or body.get("input_text") or "")
            dimensions = int(body.get("dimensions") or DEFAULT_DIMENSIONS)
        except (TypeError, ValueError) as e:
            self._send(400, json.dumps({"error": f"bad request: {e}"}).encode())
            return
        if not text:
            self._send(400, b'{"error": "inputText is required"}')
            return
        vec = _determinant_vector(text, dimensions)
        resp = {"embedding": vec, "inputTextTokenCount": max(1, math.ceil(len(text) / 4))}
        self._send(200, json.dumps(resp).encode())


def main() -> None:
    """Start the embedding server and serve until interrupted."""
    server = ThreadingHTTPServer((LISTEN_HOST, LISTEN_PORT), Handler)
    server.daemon_threads = True
    print(f"embed server: http://{LISTEN_HOST}:{LISTEN_PORT}/model/<modelId>/invoke (deterministic, demo)")
    server.serve_forever()


if __name__ == "__main__":
    main()
