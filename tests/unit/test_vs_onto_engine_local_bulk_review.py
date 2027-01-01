# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for the self-hosted bulk review queue and worker (vs-jdbc-bulk-review).

Drive a real ``boto3.client("sqs")`` against an ephemeral loopback instance of the
compat endpoint, because native ``database_routes._enqueue_bulk_review`` and
``bulk_review.worker._enqueue_continuation`` use that exact wire protocol.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import threading
import time
from pathlib import Path
from types import ModuleType
from typing import Any

import boto3
import pytest

pytestmark = pytest.mark.unit

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEPLOY_DIR = _REPO_ROOT / "deploy" / "macos" / "vs-onto-engine-local"
_SQS_SCRIPT = _DEPLOY_DIR / "sqs_endpoint.py"
_WORKER_SCRIPT = _DEPLOY_DIR / "bulk_review_worker.py"

if not (_SQS_SCRIPT.exists() and _WORKER_SCRIPT.exists()):
    pytest.skip(
        "deploy/macos/vs-onto-engine-local/ is absent from this checkout (public mirror)",
        allow_module_level=True,
    )


def _load(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


_sqs_mod = _load("vs_onto_sqs_endpoint", _SQS_SCRIPT)
_worker_mod = _load("vs_onto_bulk_review_worker", _WORKER_SCRIPT)

QUEUE_NAME = "vs-onto-engine-local-bulk-review"
PAYLOAD = {
    "namespaceId": "33333333-3333-4333-8333-333333333333",
    "sourceId": "eb372608-373d-4010-ad6d-ed048937cdee",
    "decision": "APPROVED",
    "isRescan": False,
}


@pytest.fixture()
def sqs_server():
    """Real ThreadingHTTPServer on an ephemeral loopback port with a short lease."""
    httpd = _sqs_mod.ThreadingHTTPServer(("127.0.0.1", 0), _sqs_mod.Handler)
    httpd.daemon_threads = True
    httpd.store = _sqs_mod.QueueStore(visibility_timeout=0.3)
    httpd.queue_url = f"http://127.0.0.1:{httpd.server_address[1]}/000000000000/{QUEUE_NAME}"
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield httpd.queue_url
    finally:
        httpd.shutdown()
        httpd.server_close()


@pytest.fixture()
def sqs_client(sqs_server):
    return boto3.client(
        "sqs",
        region_name="us-east-1",
        endpoint_url=sqs_server,
        aws_access_key_id="local",
        aws_secret_access_key="local",
    )


def test_send_receive_delete_roundtrip(sqs_client, sqs_server) -> None:
    sent = sqs_client.send_message(QueueUrl=sqs_server, MessageBody=json.dumps(PAYLOAD))
    assert sent["MessageId"]
    assert sent["MD5OfMessageBody"]

    received = sqs_client.receive_message(QueueUrl=sqs_server, MaxNumberOfMessages=1)
    assert len(received["Messages"]) == 1
    message = received["Messages"][0]
    assert json.loads(message["Body"]) == PAYLOAD
    assert sqs_client.receive_message(QueueUrl=sqs_server, MaxNumberOfMessages=1).get("Messages") is None

    attrs = sqs_client.get_queue_attributes(QueueUrl=sqs_server, AttributeNames=["ApproximateNumberOfMessages"])
    assert attrs["Attributes"]["ApproximateNumberOfMessages"] == "0"

    sqs_client.delete_message(QueueUrl=sqs_server, ReceiptHandle=message["ReceiptHandle"])
    assert sqs_client.get_queue_url(QueueName=QUEUE_NAME)["QueueUrl"] == sqs_server


def test_redelivery_after_visibility_timeout(sqs_client, sqs_server) -> None:
    sqs_client.send_message(QueueUrl=sqs_server, MessageBody=json.dumps(PAYLOAD))
    first = sqs_client.receive_message(QueueUrl=sqs_server, MaxNumberOfMessages=1)["Messages"][0]
    assert sqs_client.receive_message(QueueUrl=sqs_server, MaxNumberOfMessages=1).get("Messages") is None

    time.sleep(0.35)
    second = sqs_client.receive_message(QueueUrl=sqs_server, MaxNumberOfMessages=1)["Messages"]
    assert len(second) == 1
    assert second[0]["MessageId"] == first["MessageId"]
    assert json.loads(second[0]["Body"]) == PAYLOAD


def test_worker_dispatches_native_sqs_event_and_acks(sqs_client, sqs_server) -> None:
    captured: list[dict[str, Any]] = []
    sqs_client.send_message(QueueUrl=sqs_server, MessageBody=json.dumps(PAYLOAD))
    worker = _worker_mod.BulkReviewWorker(
        queue_url=sqs_server,
        sqs=sqs_client,
        handler=lambda event, context: captured.append(event),  # noqa: ARG005
    )
    assert worker.poll_once() is True
    assert len(captured) == 1
    assert json.loads(captured[0]["Records"][0]["body"]) == PAYLOAD
    assert captured[0]["Records"][0]["messageId"]
    assert worker.poll_once() is False


def test_worker_does_not_ack_on_handler_error(sqs_client, sqs_server) -> None:
    def fail(_event: dict[str, Any], _context: object) -> None:
        raise RuntimeError("native handler crashed")

    sqs_client.send_message(QueueUrl=sqs_server, MessageBody=json.dumps(PAYLOAD))
    worker = _worker_mod.BulkReviewWorker(queue_url=sqs_server, sqs=sqs_client, handler=fail)
    with pytest.raises(RuntimeError, match="native handler crashed"):
        worker.poll_once()

    time.sleep(0.35)
    assert len(sqs_client.receive_message(QueueUrl=sqs_server, MaxNumberOfMessages=1)["Messages"]) == 1


def test_process_advertises_cluster_queue_url_and_configured_visibility(tmp_path):
    """Exercise the actual K8s entrypoint with a fast redelivery lease."""
    import os
    import socket
    import subprocess
    from urllib.request import urlopen

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    endpoint = f"http://127.0.0.1:{port}"
    advertised = "http://coa-sdm-sqs.yypt-dev.svc.cluster.local:8342/000000000000/coa-bulk-review"
    with (tmp_path / "queue.log").open("w") as output:
        process = subprocess.Popen(
            [sys.executable, str(_SQS_SCRIPT)],
            env={
                **os.environ,
                "SQS_ENDPOINT_HOST": "127.0.0.1",
                "SQS_ENDPOINT_PORT": str(port),
                "SQS_ENDPOINT_QUEUE_URL": advertised,
                "SQS_ENDPOINT_VISIBILITY_TIMEOUT": "0.1",
            },
            stdout=output,
            stderr=output,
        )
        try:
            deadline = time.monotonic() + 10
            while True:
                try:
                    with urlopen(endpoint + "/ping", timeout=1) as response:
                        assert response.status == 200
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        pytest.fail("queue did not start")
                    time.sleep(0.05)
            client = boto3.client(
                "sqs",
                endpoint_url=endpoint,
                region_name="us-east-1",
                aws_access_key_id="fixture",
                aws_secret_access_key="fixture",
            )
            assert client.get_queue_url(QueueName="coa-bulk-review")["QueueUrl"] == advertised
            queue = endpoint + "/000000000000/coa-bulk-review"
            client.send_message(QueueUrl=queue, MessageBody="fixture")
            first = client.receive_message(QueueUrl=queue)["Messages"][0]
            assert not client.receive_message(QueueUrl=queue).get("Messages")
            time.sleep(0.15)
            second = client.receive_message(QueueUrl=queue)["Messages"][0]
            assert first["MessageId"] == second["MessageId"]
            client.delete_message(QueueUrl=queue, ReceiptHandle=second["ReceiptHandle"])
            assert not client.receive_message(QueueUrl=queue).get("Messages")
        finally:
            process.terminate()
            process.wait(timeout=10)
