# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""SQS-compatible endpoint for the self-hosted bulk review assembly.

Replaces the AWS SQS queue that ``coa_sources.api.database_routes._enqueue_bulk_review``
and ``coa_sources.database.bulk_review.worker._enqueue_continuation`` publish to.
Native code is untouched: both clients are ``boto3.client("sqs")`` and point here
through ``AWS_ENDPOINT_URL_SQS``, while ``REVIEW_QUEUE_URL`` names the queue URL.

Supports both the modern SQS JSON protocol (``X-Amz-Target`` header, botocore
>= 1.36) and the legacy Query protocol (form-encoded ``Action``, XML response),
so any installed SDK version works. Implements ``SendMessage``,
``ReceiveMessage``, ``DeleteMessage``, ``GetQueueAttributes`` and ``GetQueueUrl``.
Messages live in process memory with an SQS-like visibility timeout:
``ReceiveMessage`` hides a message for ``VisibilityTimeout`` seconds and
``DeleteMessage`` removes it. No message is ever sent to AWS. Binds only loopback.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
import uuid
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs
from xml.sax.saxutils import escape

LISTEN_HOST = os.getenv("SQS_ENDPOINT_HOST", "127.0.0.1")
LISTEN_PORT = int(os.getenv("SQS_ENDPOINT_PORT", "8342"))
QUEUE_NAME = os.getenv("SQS_ENDPOINT_QUEUE_NAME", "vs-onto-engine-local-bulk-review")
DEFAULT_VISIBILITY_TIMEOUT = 30.0

_XMLNS = "http://queue.amazonaws.com/doc/2012-11-05/"
_REQUEST_ID = "request-id"

logger = logging.getLogger("sqs_endpoint")


class SqsError(Exception):
    """A client-visible SQS protocol error."""

    def __init__(self, code: str, message: str) -> None:
        """Record the SQS error code and client-safe message."""
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class Message:
    """One queued message with its visibility lease."""

    message_id: str
    body: str
    receipt_handle: str
    visible_at: float


class QueueStore:
    """Thread-safe in-memory queue with visibility timeout and delete-on-ack."""

    def __init__(self, *, visibility_timeout: float = DEFAULT_VISIBILITY_TIMEOUT) -> None:
        """Create an empty queue with the given message visibility lease."""
        self._visibility_timeout = visibility_timeout
        self._lock = threading.Lock()
        self._messages: dict[str, Message] = {}

    def send(self, body: str) -> Message:
        """Append one message and make it immediately visible."""
        message = Message(
            message_id=str(uuid.uuid4()),
            body=body,
            receipt_handle=str(uuid.uuid4()),
            visible_at=time.monotonic(),
        )
        with self._lock:
            self._messages[message.message_id] = message
        return message

    def receive(self, *, max_number: int = 1, visibility_timeout: float | None = None) -> list[Message]:
        """Return up to ``max_number`` visible messages and hide them for a lease."""
        lease = self._visibility_timeout if visibility_timeout is None else visibility_timeout
        now = time.monotonic()
        picked: list[Message] = []
        with self._lock:
            for message in self._messages.values():
                if len(picked) >= max_number:
                    break
                if message.visible_at > now:
                    continue
                message.receipt_handle = str(uuid.uuid4())
                message.visible_at = now + lease
                picked.append(message)
        return picked

    def delete(self, receipt_handle: str) -> bool:
        """Remove the message holding ``receipt_handle``; return False if unknown."""
        with self._lock:
            for message_id, message in list(self._messages.items()):
                if message.receipt_handle == receipt_handle:
                    del self._messages[message_id]
                    return True
        return False

    def approximate_number_of_messages(self) -> int:
        """Count currently visible messages."""
        now = time.monotonic()
        with self._lock:
            return sum(1 for m in self._messages.values() if m.visible_at <= now)


def _handle_action(store: QueueStore, action: str, params: dict[str, Any], *, queue_url: str) -> dict[str, Any]:
    """Execute one SQS action, returning its result fields."""
    if action == "SendMessage":
        body = str(params.get("MessageBody") or "")
        message = store.send(body)
        return {"MessageId": message.message_id, "MD5OfMessageBody": hashlib.md5(body.encode("utf-8")).hexdigest()}

    if action == "ReceiveMessage":
        max_number = min(max(int(params.get("MaxNumberOfMessages") or 1), 1), 10)
        raw_timeout = params.get("VisibilityTimeout")
        timeout = float(raw_timeout) if raw_timeout is not None else None
        messages = [
            {
                "MessageId": m.message_id,
                "ReceiptHandle": m.receipt_handle,
                "MD5OfBody": hashlib.md5(m.body.encode("utf-8")).hexdigest(),
                "Body": m.body,
            }
            for m in store.receive(max_number=max_number, visibility_timeout=timeout)
        ]
        return {"Messages": messages} if messages else {}

    if action == "DeleteMessage":
        if not store.delete(str(params.get("ReceiptHandle") or "")):
            raise SqsError("ReceiptHandleIsInvalid", "Receipt handle not found")
        return {}

    if action == "GetQueueAttributes":
        return {"Attributes": {"ApproximateNumberOfMessages": str(store.approximate_number_of_messages())}}

    if action == "GetQueueUrl":
        return {"QueueUrl": queue_url}

    raise SqsError("InvalidAction", f"Unsupported action: {action}")


def _render_xml(action: str, result: dict[str, Any], *, error: SqsError | None = None) -> bytes:
    if error is not None:
        inner = (
            "<Error>"
            f"<Type>Sender</Type><Code>{escape(error.code)}</Code><Message>{escape(error.message)}</Message>"
            "</Error>"
        )
        action = action or "Unknown"
    else:
        inner = _dict_to_xml(action + "Result", result)
    return (
        f'<?xml version="1.0"?>'
        f'<{action}Response xmlns="{_XMLNS}">'
        f"{inner}"
        f"<ResponseMetadata><RequestId>{_REQUEST_ID}</RequestId></ResponseMetadata>"
        f"</{action}Response>"
    ).encode()


def _dict_to_xml(tag: str, value: Any) -> str:
    if isinstance(value, dict):
        return f"<{tag}>" + "".join(_dict_to_xml(k, v) for k, v in value.items()) + f"</{tag}>"
    if isinstance(value, list):
        return "".join(_dict_to_xml("Message" if tag == "Messages" else tag, item) for item in value)
    return f"<{tag}>{escape(str(value))}</{tag}>"


def dispatch(
    store: QueueStore,
    action: str,
    params: dict[str, Any],
    *,
    queue_url: str,
    json_protocol: bool = False,
) -> tuple[int, bytes, str]:
    """Handle one SQS action and return (status, body, content_type)."""
    try:
        result = _handle_action(store, action, params, queue_url=queue_url)
    except SqsError as exc:
        if json_protocol:
            body = json.dumps({"__type": exc.code, "message": exc.message}).encode()
            return 400, body, "application/x-amz-json-1.0"
        return 400, _render_xml(action, {}, error=exc), "text/xml"

    if json_protocol:
        return 200, json.dumps(result).encode(), "application/x-amz-json-1.0"
    return 200, _render_xml(action, result), "text/xml"


class Handler(BaseHTTPRequestHandler):
    """Serve the SQS JSON and Query protocols on the configured interface."""

    protocol_version = "HTTP/1.1"
    server_version = "LocalSQS/1.0"

    def log_message(self, fmt: str, *args: object) -> None:
        """Suppress the default per-request stderr logging."""

    @property
    def store(self) -> QueueStore:
        """Return the in-memory queue attached to this HTTP server."""
        return self.server.store  # type: ignore[attr-defined,no-any-return]

    @property
    def queue_url(self) -> str:
        """Return the local queue URL advertised to clients."""
        return self.server.queue_url  # type: ignore[attr-defined,no-any-return]

    def _send(self, status: int, body: bytes, *, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        """Answer /ping for readiness probes."""
        if self.path == "/ping":
            self._send(200, b'{"ok": true}', content_type="application/json")
            return
        self._send(404, b'{"error": "not found"}', content_type="application/json")

    def do_POST(self) -> None:
        """Decode a JSON or Query-protocol POST and dispatch by action."""
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        target = self.headers.get("X-Amz-Target") or ""
        json_protocol = bool(target)
        if json_protocol:
            action = target.rsplit(".", 1)[-1]
            try:
                params = json.loads(raw or b"{}")
            except json.JSONDecodeError:
                body = b'{"__type": "InvalidRequest", "message": "bad json"}'
                self._send(400, body, content_type="application/x-amz-json-1.0")
                return
        else:
            form = parse_qs(raw.decode("utf-8"), keep_blank_values=True)
            action = (form.get("Action") or [""])[0]
            params = {k: v[0] for k, v in form.items()}
        status, body, content_type = dispatch(
            self.store,
            action,
            params,
            queue_url=self.queue_url,
            json_protocol=json_protocol,
        )
        self._send(status, body, content_type=content_type)


def main() -> None:
    """Serve the configured queue until interrupted."""
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(name)s %(levelname)s %(message)s")
    queue_url = os.getenv("SQS_ENDPOINT_QUEUE_URL", f"http://{LISTEN_HOST}:{LISTEN_PORT}/000000000000/{QUEUE_NAME}")
    visibility = float(os.getenv("SQS_ENDPOINT_VISIBILITY_TIMEOUT", str(DEFAULT_VISIBILITY_TIMEOUT)))
    if not 0 <= visibility <= 43200:
        raise SystemExit("SQS_ENDPOINT_VISIBILITY_TIMEOUT must be between 0 and 43200 seconds")
    server = ThreadingHTTPServer((LISTEN_HOST, LISTEN_PORT), Handler)
    server.daemon_threads = True
    server.store = QueueStore(visibility_timeout=visibility)  # type: ignore[attr-defined]
    server.queue_url = queue_url  # type: ignore[attr-defined]
    print(f"sqs endpoint: {queue_url}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.shutdown()


if __name__ == "__main__":
    main()
