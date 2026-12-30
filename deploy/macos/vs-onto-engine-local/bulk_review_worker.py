# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Local bulk review worker for the self-hosted JDBC source assembly.

Replaces the AWS SQS-triggered Lambda for ``Approve source`` / ``Reject source``
and re-scan finalization. Polls the loopback SQS-compatible endpoint and calls
the UNMODIFIED native ``coa_sources.database.bulk_review.worker.handler`` with
the exact Lambda SQS event shape, so parse/validation, transient-state
idempotency, cascade review, re-scan backup handling, paging continuation and
scan-job audit rows all remain native behavior.

A message is deleted only after ``handler`` returns; an exception leaves it for
redelivery after the queue endpoint's visibility timeout. Runs in the foreground;
Ctrl-C is the operator's stop.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable
from contextlib import suppress
from typing import Any

import boto3

POLL_INTERVAL_SECONDS = float(os.getenv("BULK_REVIEW_WORKER_POLL_INTERVAL", "2"))
AWS_REGION = os.getenv("AWS_REGION", "us-east-1")
REVIEW_QUEUE_URL = os.getenv("REVIEW_QUEUE_URL", "")

logger = logging.getLogger("bulk_review_worker")

NativeHandler = Callable[[dict[str, Any], Any], None]


class BulkReviewWorker:
    """Poll one queue and dispatch each message to the native worker."""

    def __init__(
        self,
        *,
        queue_url: str = REVIEW_QUEUE_URL,
        sqs: Any = None,
        handler: NativeHandler | None = None,
    ) -> None:
        """Bind the queue URL and optional SQS client / native handler overrides."""
        self._queue_url = queue_url
        self._sqs = sqs
        self._handler = handler

    @property
    def sqs(self) -> Any:
        """Return the lazily created boto3 SQS client."""
        if self._sqs is None:
            self._sqs = boto3.client("sqs", region_name=AWS_REGION)
        return self._sqs

    def native_handler(self) -> NativeHandler:
        """Import the unmodified native bulk review Lambda entry point lazily."""
        if self._handler is None:
            from coa_sources.database.bulk_review import worker as native_worker  # type: ignore[import-untyped]

            self._handler = native_worker.handler
        return self._handler

    def poll_once(self) -> bool:
        """Receive, handle and ack at most one message; True when one ran."""
        if not self._queue_url:
            raise RuntimeError("REVIEW_QUEUE_URL not configured")
        response = self.sqs.receive_message(
            QueueUrl=self._queue_url,
            MaxNumberOfMessages=1,
            WaitTimeSeconds=2,
        )
        messages = response.get("Messages") or []
        if not messages:
            return False
        message = messages[0]
        logger.info("bulk_review_message_received message_id=%s", message.get("MessageId"))
        self.native_handler()(
            {"Records": [{"messageId": message.get("MessageId", "unknown"), "body": message["Body"]}]},
            None,
        )
        self.sqs.delete_message(QueueUrl=self._queue_url, ReceiptHandle=message["ReceiptHandle"])
        logger.info("bulk_review_message_acked message_id=%s", message.get("MessageId"))
        return True

    def run_forever(self) -> None:
        """Poll until interrupted, backing off on infrastructure errors."""
        while True:
            try:
                if self.poll_once():
                    continue
            except KeyboardInterrupt:
                raise
            except Exception:
                logger.exception("bulk_review_poll_failed")
                time.sleep(POLL_INTERVAL_SECONDS)


def main() -> None:
    """Start the foreground bulk review worker."""
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(name)s %(levelname)s %(message)s")
    if not REVIEW_QUEUE_URL:
        raise SystemExit("REVIEW_QUEUE_URL not configured; enable VS_ONTO_ENGINE_BULK_REVIEW=1 on entry")
    print(f"bulk review worker: {REVIEW_QUEUE_URL}")
    with suppress(KeyboardInterrupt):
        BulkReviewWorker().run_forever()


if __name__ == "__main__":
    main()
