# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Consume deployment events and restart the native VKG via its outer adapter.

The native service reads artifacts once at startup. Reload confirmation comes
from its functional translation health endpoint, never from S3 metadata alone.
"""

from __future__ import annotations

import json
import os
import threading
import time
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.request import Request, urlopen

CONSUMER_HOST = os.getenv("VKG_CONSUMER_HOST", "0.0.0.0")
CONSUMER_PORT = int(os.getenv("VKG_CONSUMER_PORT", "8335"))
VKG_RELOAD_URL = os.getenv("VKG_RELOAD_URL", "http://vkg:8336")
RELOAD_ATTEMPTS = int(os.getenv("VKG_RELOAD_ATTEMPTS", "3"))
RELOAD_BACKOFF_S = float(os.getenv("VKG_RELOAD_BACKOFF_S", "1"))

# Registry check env (same table as the Engine in this assembly). The import sits
# here on purpose: these defaults must be set before boto3 reads the environment.
import os as _os  # noqa: E402

_os.environ.setdefault("AWS_EC2_METADATA_DISABLED", "true")
_os.environ.setdefault("DYNAMODB_TABLE", "vs-onto-engine-local-ontology")
_os.environ.setdefault("DYNAMODB_REGION", "us-east-1")
_os.environ.setdefault("AWS_ACCESS_KEY_ID", "AKIAIOSFODNN7EXAMPLE")
_os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY")

events_seen: dict[str, dict] = {}
events_lock = threading.Lock()
_reload_lock = threading.Lock()
_consumer_log: list[dict] = []


def _latest_artifacts_ok(namespace: str) -> tuple[bool, str]:
    """The VKG entrypoint files must exist in latest/ (otherwise it would load nothing)."""
    import boto3
    from botocore.config import Config

    s3 = boto3.client(
        "s3",
        region_name=_os.environ.get("AWS_DEFAULT_REGION", "us-east-1"),
        endpoint_url=_os.environ.get("AWS_ENDPOINT_URL_S3") or None,
        aws_access_key_id=_os.environ.get("AWS_ACCESS_KEY_ID", "demo"),
        aws_secret_access_key=_os.environ.get("AWS_SECRET_ACCESS_KEY", "demo"),
        config=Config(s3={"addressing_style": "path"}, retries={"max_attempts": 2}),
    )
    bucket = _os.environ.get("ONTOLOGY_ARTIFACTS_BUCKET", "")
    for name in ("ontology.ttl", "mappings.r2rml"):
        try:
            s3.head_object(Bucket=bucket, Key=f"ontologies/{namespace}/latest/{name}")
        except s3.exceptions.ClientError as e:
            code = e.response.get("Error", {}).get("Code", "")
            if code in ("404", "NoSuchKey", "NotFound"):
                return False, f"latest/{name} missing (VKG would have nothing to load)"
            return False, f"latest/{name} read failed: {code}"
    return True, "latest/ artifacts present"


def _check_native_state(namespace: str, deployment_id: str, version: str | None = None) -> tuple[bool, str]:
    """True when the event still matches the namespace's most recent native deployment.

    Reads the Engine's OWN table layout (PK=NAMESPACE#{ns}, SK=DEPLOY#{id},
    newest SK first) directly via the SDK — the consumer is an external
    component and must not import the Engine package. ConsistentRead matches
    the native serving_deployment() read semantics.
    """
    import boto3
    from botocore.config import Config

    try:
        ddb = boto3.resource(
            "dynamodb",
            region_name=_os.environ.get("DYNAMODB_REGION", "us-east-1"),
            endpoint_url=_os.environ.get("AWS_ENDPOINT_URL_DYNAMODB") or None,
            aws_access_key_id=_os.environ.get("AWS_ACCESS_KEY_ID", "demo"),
            aws_secret_access_key=_os.environ.get("AWS_SECRET_ACCESS_KEY", "demo"),
            config=Config(retries={"max_attempts": 2}),
        ).Table(_os.environ.get("DYNAMODB_TABLE", "ontology-engine"))
        resp = ddb.query(
            KeyConditionExpression="#pk = :ns AND begins_with(#sk, :prefix)",
            ExpressionAttributeNames={"#pk": "PK", "#sk": "SK"},
            ExpressionAttributeValues={":ns": f"NAMESPACE#{namespace}", ":prefix": "DEPLOY#"},
            ScanIndexForward=False,
            ConsistentRead=True,
            Limit=1,
        )
        items = resp.get("Items") or []
    except Exception as e:  # registry unavailable -> refuse to act on a guess
        return False, f"registry read failed: {type(e).__name__}: {e}"
    if not items:
        return False, "no deployment records for namespace"
    latest = items[0]
    if latest.get("deployment_id") != deployment_id:
        return False, f"event is stale: latest deployment is {latest.get('deployment_id')}"
    if latest.get("status") != "DEPLOYED":
        return False, f"event deployment status is {latest.get('status')}, not DEPLOYED"
    if version is not None and str(latest.get("version")).removeprefix("v") != str(version).removeprefix("v"):
        return False, "event version does not match deployment"
    manifest_ok, manifest_reason = _latest_artifacts_ok(namespace)
    if not manifest_ok:
        return False, f"latest/ check: {manifest_reason}"
    return True, "ok"


def _reload_vkg(namespace: str, version: str, deployment_id: str) -> tuple[bool, str | None]:
    """Trigger the reload action; return (ok, ontologyVersion)."""
    for attempt in range(RELOAD_ATTEMPTS):
        if not _check_native_state(namespace, deployment_id, version)[0]:
            return False, None
        try:
            req = Request(
                f"{VKG_RELOAD_URL}/reload",
                data=json.dumps({"namespace": namespace, "version": version}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(req, timeout=240) as resp:
                body = json.loads(resp.read())
            if resp.status == 200 and body.get("reloaded") and body.get("ontologyVersion") == version:
                return True, body.get("ontologyVersion")
            last_error = f"reload response {resp.status}: {body}"
        except Exception as e:  # noqa: BLE001 — retried, then recorded
            last_error = f"{type(e).__name__}: {e}"
        time.sleep(RELOAD_BACKOFF_S * (attempt + 1))
    print(f"    reload failed after {RELOAD_ATTEMPTS} attempts: {last_error}")
    return False, None


def handle_event(event: dict) -> dict:
    """Serialize validation and reload so a late event cannot overtake a new one."""
    with _reload_lock:
        return _handle_event(event)


def _handle_event(event: dict) -> dict:
    """Dedupe one ontology.deployed event, verify native state, then reload VKG."""
    source = event.get("source")
    detail = event.get("detail") or {}
    if source and not source.endswith(".ontology") or event.get("detailType") != "ontology.deployed":
        return {"action": "ignored", "reason": "not ontology.deployed"}
    namespace = detail.get("namespace")
    deployment_id = detail.get("deploymentId")
    version = detail.get("version")
    if not namespace or not deployment_id:
        return {"action": "ignored", "reason": "missing namespace/deploymentId"}

    key = f"{namespace}/{deployment_id}"
    with events_lock:
        if key in events_seen:
            return {
                "action": "duplicate-dropped",
                "reason": "already processed",
                "ontologyVersion": events_seen[key].get("ontologyVersion"),
            }

    ok, reason = _check_native_state(namespace, deployment_id, version)
    if not ok:
        record: dict[str, object] = {
            "key": key,
            "action": "stale-dropped",
            "reason": reason,
            "at": datetime.now(UTC).isoformat(),
        }
        _consumer_log.append(record)
        return record

    reloaded, ontology_version = _reload_vkg(namespace, f"v{str(version).removeprefix('v')}", deployment_id)
    action = "reloaded" if reloaded else "reload-failed"
    if reloaded:
        with events_lock:
            events_seen[key] = {"ontologyVersion": ontology_version}
    record = {
        "key": key,
        "action": action,
        "version": version,
        "ontologyVersion": ontology_version,
        "at": datetime.now(UTC).isoformat(),
    }
    _consumer_log.append(record)
    return record


def process_queued_event(event: dict) -> None:
    """Wait for native notify -> DEPLOYED commit before checking the event.

    PutEvents must acknowledge intake before the Engine can commit DEPLOYED.
    Waiting inside the HTTP response would deadlock that ordering.
    """
    detail = event.get("detail") or {}
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        ok, reason = _check_native_state(
            str(detail.get("namespace", "")), str(detail.get("deploymentId", "")), detail.get("version")
        )
        if not ok and ("not DEPLOYED" in reason or "registry read failed" in reason):
            if "DEPLOY_FAILED" in reason:
                break
            time.sleep(1)
            continue
        break
    handle_event(event)


class ConsumerHandler(BaseHTTPRequestHandler):
    """Serve the /events intake and the /log introspection endpoint."""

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
        """Expose the processed-event log and seen keys; reject other paths."""
        if self.path == "/log":
            self._send(200, {"events": _consumer_log, "seen": list(events_seen)})
            return
        self._send(404, {"error": "not found"})

    def do_POST(self) -> None:
        """Accept one event at /events, process it, and echo the record."""
        if self.path != "/events":
            self._send(404, {"error": "not found"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        try:
            event = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            self._send(400, {"error": "bad json"})
            return
        if event.get("detailType") == "ontology.deployed" and (event.get("detail") or {}).get("deploymentId"):
            threading.Thread(target=process_queued_event, args=(event,), daemon=True).start()
            self._send(202, {"action": "queued"})
            return
        result = handle_event(event)
        print(
            f"    consumer: {result.get('action')} {result.get('key', '')} {result.get('reason', '')} "
            f"{result.get('ontologyVersion', '')}"
        )
        self._send(503 if result.get("action") == "reload-failed" else 200, result)


def main() -> None:
    """Start the consumer HTTP server and serve until interrupted."""
    server = ThreadingHTTPServer((CONSUMER_HOST, CONSUMER_PORT), ConsumerHandler)
    server.daemon_threads = True
    print(f"vkg consumer (KubernetesVkgReloadConsumer local form): :{CONSUMER_PORT}, reload target {VKG_RELOAD_URL}")
    server.serve_forever()


if __name__ == "__main__":
    main()
