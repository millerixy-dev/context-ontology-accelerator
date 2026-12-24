# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Local-only HTTP bridge: port 8912 -> ApiGatewayEventAdapter (:8337) + coa-local-api (:8940).

Task 3.2: the console launcher's vite proxy forwards the console's
``/local-api`` requests to the HARDCODED ``http://127.0.0.1:8912``
(packages/web-app/vite.local.ts) and strips the prefix.

Dispatch (local demo convenience only; neither upstream's protocol surface is
changed here):
- native ontology routes (``/namespaces/{id}/ontology|induce|...`` and
  everything else) -> the ApiGatewayEventAdapter on 8337, the acceptance
  entry with the untouched native authorizer + proxy chain;
- control-plane namespace reads (``/namespaces`` list/create, namespace
  detail, sources/permissions subtrees) -> coa-local-api on 8940 started with
  ``--enable-namespace-management`` only and this assembly's own tables, so
  the console can resolve the preset namespaces (name + ``canAccess``) that
  Explorer and the breadcrumbs need. The ontology lifecycle itself never
  passes through coa-local-api.

Each request is forwarded with ``Connection: close`` and the upstream
response is relayed until EOF, so no response framing is parsed here and no
connection reuse is multiplexed across the two upstreams.
"""

from __future__ import annotations

import asyncio
import contextlib
import re

LISTEN = ("127.0.0.1", 8912)
ENTRY = ("127.0.0.1", 8337)
CONTROL = ("127.0.0.1", 8940)

# control-plane namespace space (coa-local-api): list/create, detail, and the
# namespace-child subtrees it owns. Everything else (ontology/induce/graph
# routes, health, ...) belongs to the native entry.
_CONTROL_PLANE = re.compile(
    r"^/namespaces/?$"
    r"|^/namespaces/[^/]+/?$"
    r"|^/namespaces/[^/]+/(?:sources|permissions|grants|audit)(?:/|$)"
)

_HOP_HEADERS = (b"connection:", b"keep-alive:", b"proxy-connection:", b"transfer-encoding:")


def _target_for(path: str) -> tuple[str, int]:
    return CONTROL if _CONTROL_PLANE.match(path) else ENTRY


async def _relay(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while chunk := await reader.read(65536):
            writer.write(chunk)
            await writer.drain()
    except (ConnectionError, asyncio.IncompleteReadError):
        pass
    finally:
        with contextlib.suppress(Exception):
            writer.close()


async def _handle(client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter) -> None:
    try:
        head = bytearray()
        while b"\r\n\r\n" not in head:
            chunk = await asyncio.wait_for(client_reader.read(65536), timeout=30)
            if not chunk:
                return
            head += chunk
        header_part, _, rest = bytes(head).partition(b"\r\n\r\n")
        lines = header_part.split(b"\r\n")
        request_line = lines[0].decode("latin1")
        try:
            _, path, _version = request_line.split(" ", 2)
        except ValueError:
            client_writer.close()
            return

        content_length = 0
        for line in lines[1:]:
            if line.lower().startswith(b"content-length:"):
                content_length = int(line.split(b":", 1)[1].strip())
        body = bytearray(rest)
        while len(body) < content_length:
            body += await asyncio.wait_for(client_reader.read(65536), timeout=30)

        target = _target_for(path)
        upstream_reader, upstream_writer = await asyncio.open_connection(*target)
        forwarded = [lines[0]]
        forwarded += [line for line in lines[1:] if not line.lower().startswith(_HOP_HEADERS)]
        forwarded.append(b"Connection: close")
        payload = b"\r\n".join(forwarded) + b"\r\n\r\n" + bytes(body)
        upstream_writer.write(payload)
        await upstream_writer.drain()
        await _relay(upstream_reader, client_writer)
    except (TimeoutError, ConnectionError, asyncio.IncompleteReadError):
        with contextlib.suppress(Exception):
            client_writer.close()


async def main() -> None:
    """Start the bridge listener and serve until interrupted."""
    server = await asyncio.start_server(_handle, *LISTEN)
    print(
        f"api bridge: {LISTEN[0]}:{LISTEN[1]} -> entry {ENTRY[1]} / control-plane {CONTROL[1]} (console /local-api)",
        flush=True,
    )
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
