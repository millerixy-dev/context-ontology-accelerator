# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Start the loopback verify probe for the live VS-AUTH-02 acceptance run.

All configuration comes from the ``COA_AUTH_*`` environment plus the two
trusted files; the audit trail is one JSONL line per request with sanitized
fields only (no tokens, claims or stack traces).
"""

from __future__ import annotations

import argparse
import json
import signal
import sys
import threading
from pathlib import Path

from .local_auth.cli import _binding_dao
from .local_auth.endpoint import from_process_env, install
from .local_auth.oidc_binding import BindingStore
from .local_auth.oidc_config import load_trusted_config
from .local_auth.oidc_probe import VerifyProbe, VerifyProbeServer
from .local_auth.oidc_token import LocalAccessTokenValidator
from .local_auth.runtime import build_service

RETAIL_UUID = "11111111-1111-4111-8111-111111111111"
LOGISTICS_UUID = "22222222-2222-4222-8222-222222222222"


def main() -> None:
    """Run the loopback verify probe from process environment configuration."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8911)
    parser.add_argument("--oidc-config", type=Path, required=True)
    parser.add_argument("--trust-config", type=Path, required=True)
    parser.add_argument("--audit-jsonl", type=Path, required=True)
    args = parser.parse_args()

    install(from_process_env())
    trusted = load_trusted_config(args.oidc_config)
    service = build_service()
    lock = threading.Lock()

    def audit_sink(audit: object) -> None:
        payload = json.dumps(audit.__dict__, ensure_ascii=False, sort_keys=True)
        with lock, args.audit_jsonl.open("a", encoding="utf-8") as handle:
            handle.write(payload + "\n")

    def binding_store_factory() -> BindingStore:
        return BindingStore(_binding_dao(from_process_env()))

    probe = VerifyProbe(
        validator=LocalAccessTokenValidator(trusted),
        authorization_service=service,
        binding_store_factory=binding_store_factory,
        identity_config_path=args.trust_config,
        allowed_namespaces=frozenset({RETAIL_UUID, LOGISTICS_UUID}),
        allowed_clients=trusted.client_ids(),
    )
    server = VerifyProbeServer(probe, host="127.0.0.1", port=args.port, audit_sink=audit_sink)
    signal.signal(signal.SIGTERM, lambda *_: server.shutdown())
    signal.signal(signal.SIGINT, lambda *_: server.shutdown())
    print(f"probe listening on http://127.0.0.1:{args.port}", flush=True)
    print(f"audit: {args.audit_jsonl}", flush=True)
    dao = sys.modules.get("coa_common.dao.dynamodb")
    native = {"dao": str(dao.__file__)} if dao else {}
    print(f"native modules: {json.dumps(native)}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
