# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""EventBridge PutEvents-compatible endpoint for vs-ontology-engine-local-backend.

Process-EXTERNAL to the Engine (design.md Decision 3, EventBridgePutEventsAdapter
conditional addition): the native deployer calls ``boto3 events put_events``
(deploy.py:769) with SigV4 auth against ``AWS_ENDPOINT_URL_EVENTBRIDGE``. This
service accepts that wire contract and forwards each accepted entry to the VKG
reload consumer, preserving ``ontology.deployed`` detail fields (namespace,
version, deploymentId, s3Bucket, s3Prefix).

    POST /          X-Amz-Target: AmazonEventBridge.PutEvents
                    body {"Entries": [{Source, DetailType, Detail(JSON str), ...}]}
                    -> {"Entries": [{"EventId": ...}], "FailedEntryCount": 0}

A configured endpooint failure (e.g. the consumer is down) is reported per-entry
through FailedEntryCount so the native notify step retries (deploy.py:793).

Runs as the compose `eventbridge` service on 127.0.0.1:8334. Stdlib only.
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.request import Request, urlopen

LISTEN_HOST = os.getenv("EVENTBRIDGE_HOST", "0.0.0.0")
LISTEN_PORT = int(os.getenv("EVENTBRIDGE_PORT", "8334"))
CONSUMER_URL = os.getenv("VKG_CONSUMER_URL", "http://vkg-consumer:8335/events")
FORWARD_TIMEOUT = float(os.getenv("EVENTBRIDGE_FORWARD_TIMEOUT", "30"))


class Handler(BaseHTTPRequestHandler):
    """Accept EventBridge PutEvents calls and forward entries to the VKG consumer."""

    protocol_version = "HTTP/1.1"
    server_version = "EventBridgeAdapter/1.0"

    def log_message(self, fmt: str, *args: object) -> None:
        """Suppress the default per-request stderr logging."""

    def _send(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/x-amz-json-1.1")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        """Answer /ping with ok and reject any other path."""
        if self.path == "/ping":
            self._send(200, {"ok": True})
            return
        self._send(404, {"error": "not found"})

    def do_POST(self) -> None:
        """Validate a PutEvents call and relay each entry to the consumer."""
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            self._send(400, {"error": "bad json"})
            return
        entries = payload.get("Entries") or []
        out_entries: list[dict] = []
        failed = 0
        for entry in entries:
            forwarded = self._forward(entry)
            if forwarded:
                out_entries.append({"EventId": uuid.uuid4().hex})
            else:
                failed += 1
                out_entries.append(
                    {"EventId": "", "ErrorCode": "EndpointConnectionError", "ErrorMessage": "consumer unreachable"}
                )
        self._send(200, {"Entries": out_entries, "FailedEntryCount": failed})

    def _forward(self, entry: dict) -> bool:
        detail = entry.get("Detail")
        if isinstance(detail, str):
            try:
                detail = json.loads(detail)
            except json.JSONDecodeError:
                detail = {"raw": detail}
        event = {
            "source": entry.get("Source"),
            "detailType": entry.get("DetailType"),
            "detail": detail,
            "receivedAt": datetime.now(UTC).isoformat(),
        }
        try:
            req = Request(
                CONSUMER_URL,
                data=json.dumps(event).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(req, timeout=FORWARD_TIMEOUT) as resp:
                return 200 <= resp.status < 300
        except Exception:
            return False


def main() -> None:
    """Start the PutEvents endpoint and serve until interrupted."""
    server = ThreadingHTTPServer((LISTEN_HOST, LISTEN_PORT), Handler)
    server.daemon_threads = True
    print(f"eventbridge adapter: :{LISTEN_PORT} -> consumer {CONSUMER_URL}")
    server.serve_forever()


if __name__ == "__main__":
    main()
