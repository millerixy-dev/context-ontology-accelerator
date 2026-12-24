# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Neptune protocol adapter for vs-ontology-engine-local-backend.

Process-EXTERNAL to the Engine (design.md Decision 3): the native
``NeptuneDBGraphStore`` (packages/ontology-engine/src/coa_ontology/stores/
neptune_db_graph.py) keeps its Neptune DB paths and SigV4-off configuration,
and this adapter rewrites only the transport:

    POST {NDB_ENDPOINT}/sparql          form query=...   -> POST {FUSEKI}/coa/query
    POST {NDB_ENDPOINT}/sparql          form update=...  -> POST {FUSEKI}/coa/update
    {NDB_ENDPOINT}/sparql/gsp/?graph=X  any method       -> {FUSEKI}/coa/data?graph=X

It also injects the Fuseki basic-auth deploy identity, because the Engine
sends no credentials when ``NDB_IAM_AUTH=false`` (``_sign`` returns empty
headers). Status codes, headers and bodies pass through unchanged so the
Engine's error classification (``_raise_for_neptune_status``) sees Fuseki's
own responses.

SPARQL ``MOVE`` is REWRITTEN. Measured on Jena Fuseki 6.2.0 / TDB2 (this
deployment's dataset engine), a native ``MOVE GRAPH a TO GRAPH b`` loses
data under concurrent readers — and even in later serial runs — leaving the
source emptied and the destination unpopulated; Neptune guarantees MOVE in
one update, TDB2 demonstrably does not (evidence: storage-cases F2, case
storage-cases.jsonl). The adapter therefore rewrites every MOVE into one
Jena update request containing three operations — ``DROP SILENT <dest>;
INSERT DATA { <dest> {turtle read from <src> via GSP} }; DROP SILENT <src>»
— which Fuseki executes as a SINGLE transaction (one update request = one
TDB2 transaction), restoring Neptune's swap semantics. Reading the source
before the swap is safe: the native deploy lock makes the deployer the only
writer during a deployment.

Usage:
    docker compose runs this as the `neptune-adapter` service (python:3.12-slim,
    stdlib only) listening on 0.0.0.0:8182, published on 127.0.0.1:8182 — the
    port the Engine's NDB_ENDPOINT points at.
"""

from __future__ import annotations

import base64
import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, urlsplit
from urllib.request import Request, urlopen

FUSEKI_ENDPOINT = os.getenv("FUSEKI_ENDPOINT", "http://127.0.0.1:3035").rstrip("/")
FUSEKI_DEPLOY_USER = os.getenv("FUSEKI_DEPLOY_USER", "coa-deploy")
FUSEKI_DEPLOY_PASSWORD = os.getenv("FUSEKI_DEPLOY_PASSWORD", "")
LISTEN_HOST = os.getenv("NEPTUNE_ADAPTER_HOST", "127.0.0.1")
LISTEN_PORT = int(os.getenv("NEPTUNE_ADAPTER_PORT", "8182"))
DATASET = os.getenv("FUSEKI_DATASET", "coa")

UPSTREAM_TIMEOUT = float(os.getenv("NEPTUNE_ADAPTER_TIMEOUT", "150"))  # > Engine's max(NDB_TIMEOUT, 120)

_hop_by_hop = {
    "connection",
    "keep-alive",
    "transfer-encoding",
    "te",
    "trailer",
    "upgrade",
    "proxy-authenticate",
    "proxy-authorization",
}


def _upstream_headers(headers: dict[str, str], body: bytes) -> dict[str, str]:
    out = {
        k: v
        for k, v in headers.items()
        if k.lower() not in _hop_by_hop and k.lower() != "host" and k.lower() != "authorization"
    }
    out.update(_upstream_auth())
    out["Content-Length"] = str(len(body))
    return out


def _upstream_auth() -> dict[str, str]:
    return {
        "Authorization": "Basic " + base64.b64encode(f"{FUSEKI_DEPLOY_USER}:{FUSEKI_DEPLOY_PASSWORD}".encode()).decode()
    }


def _gsp_read(graph_uri: str) -> str:
    """GSP-GET one named graph's turtle (with deploy auth), raising on failure."""
    url = f"{FUSEKI_ENDPOINT}/{DATASET}/data?graph={quote(graph_uri, safe='')}"
    req = Request(url, headers={**_upstream_auth(), "Accept": "text/turtle"}, method="GET")
    try:
        with urlopen(req, timeout=UPSTREAM_TIMEOUT) as resp:
            return resp.read().decode("utf-8")
    except HTTPError as e:
        if e.code == 404:
            return ""  # absent graph: nothing to move
        raise


_MOVE_RE = re.compile(r"MOVE\s+GRAPH\s+<([^>]+)>\s+TO\s+GRAPH\s+<([^>]+)>")
# Jena's GSP read-back emits prefix declarations on their own lines — measured
# on this Fuseki 6.2.0 image in BOTH spellings: Turtle "@prefix x: <...> ." and
# SPARQL-style "PREFIX x: <...>". Either way they are valid only as a SPARQL
# prologue, never inside INSERT DATA's triple block (measured gap, 2026-12-23:
# "Encountered \" \"prefix\" \"PREFIX \"" at parse time on real ontology data;
# the single-triple case-suite graphs, which serialize without directives,
# never exposed it).
_PREFIX_DIRECTIVE_RE = re.compile(r"@prefix\s+([A-Za-z_][\w.-]*?)\s*:\s*<([^>]*)>\s*\.\s*$")
_PREFIX_SPARQL_RE = re.compile(r"PREFIX\s+([A-Za-z_][\w.-]*?)\s*:\s*<([^>]*)>\s*$")
_BASE_DIRECTIVE_RE = re.compile(r"@base\s+<[^>]*>\s*\.\s*$")


def _turtle_to_sparql_fragment(turtle: str) -> tuple[str, str]:
    """Split the read-back into (hoisted PREFIX prologue, remaining body)."""
    prologue: list[str] = []
    body: list[str] = []
    for line in turtle.splitlines():
        stripped = line.strip()
        if not stripped:
            body.append(line)
            continue
        directive = _PREFIX_DIRECTIVE_RE.match(stripped) or _PREFIX_SPARQL_RE.match(stripped)
        if directive:
            prologue.append(f"PREFIX {directive.group(1)}: <{directive.group(2)}>")
            continue
        if _BASE_DIRECTIVE_RE.match(stripped):
            # Fuseki serializes absolute IRIs, so a @base directive carries no
            # information the INSERT DATA block still needs.
            continue
        body.append(line)
    return (" ".join(prologue) + " " if prologue else ""), "\n".join(body).strip()


def _rewrite_move(update_text: str) -> str:
    """Replace every native MOVE with a single-request atomic equivalent.

    Jena executes the operations of one update request inside one TDB2
    transaction, so ``DROP dest; INSERT dest{src content}; DROP src`` swaps
    atomically — the concurrent-reader guarantee Neptune's MOVE provides.
    The PREFIX prologue is hoisted to the very start of the request: the
    SPARQL grammar only allows PREFIX/BASE declarations before the first
    operation, never between `;`-separated updates.
    """
    prologues: list[str] = []

    def _sub(m: re.Match) -> str:
        src, dest = m.group(1), m.group(2)
        prologue, body = _turtle_to_sparql_fragment(_gsp_read(src).strip())
        if prologue:
            prologues.append(prologue)
        ops = [f"DROP SILENT GRAPH <{dest}>"]
        if body:
            ops.append(f"INSERT DATA {{ GRAPH <{dest}> {{ {body} }} }}")
        ops.append(f"DROP SILENT GRAPH <{src}>")
        return "; ".join(ops)

    rewritten = _MOVE_RE.sub(_sub, update_text)
    if prologues:
        rewritten = " ".join(prologues) + rewritten
    return rewritten


def _rewrite(method: str, path_qs: str, body: bytes) -> tuple[str, bytes]:
    """Return (upstream path+query, body). Maps Neptune DB paths to Fuseki."""
    split = urlsplit(path_qs)
    path, query = split.path, split.query
    if path.rstrip("/") == "/sparql" and method == "POST":
        fields = parse_qs(body.decode("utf-8", "replace"), keep_blank_values=True)
        if "update" in fields:
            rewritten = _rewrite_move(fields["update"][0])
            if rewritten != fields["update"][0]:
                body = urlencode_form({"update": rewritten})
            return f"/{DATASET}/update", body
        return f"/{DATASET}/query", body
    if path.startswith("/sparql/gsp"):
        # Native GSP: /sparql/gsp/ with ?graph= or ?default; Fuseki: /{ds}/data
        return f"/{DATASET}/data" + (f"?{query}" if query else ""), body
    raise LookupError(f"no mapping for {method} {path}")


def urlencode_form(fields: dict[str, str]) -> bytes:
    """Encode fields as an application/x-www-form-urlencoded request body."""
    from urllib.parse import urlencode

    return urlencode(fields).encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    """Proxy Neptune DB traffic to Fuseki, rewriting unsafe SPARQL MOVE updates."""

    protocol_version = "HTTP/1.1"
    server_version = "NeptuneAdapter/1.0"

    def log_message(self, fmt: str, *args: object) -> None:  # quieter default logs
        """Suppress the default per-request stderr logging."""

    def _proxy(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        try:
            up_path, up_body = _rewrite(self.command, self.path, body)
        except LookupError as e:
            payload = f'{{"error": "{e}"}}'.encode()
            self.send_response(404)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        url = FUSEKI_ENDPOINT + up_path
        req = Request(
            url,
            data=up_body if up_body else None,
            headers=_upstream_headers(dict(self.headers.items()), up_body),
            method=self.command,
        )
        try:
            with urlopen(req, timeout=UPSTREAM_TIMEOUT) as resp:
                status, resp_body = resp.status, resp.read()
                resp_headers = dict(resp.headers.items())
        except HTTPError as e:
            status, resp_body, resp_headers = e.code, e.read(), dict(e.headers.items())
        except URLError as e:
            payload = (
                f'{{"error": "upstream unavailable: {type(e.reason).__name__ if e.reason else type(e).__name__}"}}'
            ).encode()
            self.send_response(502)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        self.send_response(status)
        for k, v in resp_headers.items():
            if k.lower() in _hop_by_hop or k.lower() == "content-length":
                continue
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(resp_body)))
        self.end_headers()
        self.wfile.write(resp_body)

    do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = _proxy


def main() -> None:
    """Require the Fuseki deploy password, then serve the Neptune proxy."""
    if not FUSEKI_DEPLOY_PASSWORD:
        raise SystemExit("FUSEKI_DEPLOY_PASSWORD is required (the adapter authenticates to Fuseki)")
    server = ThreadingHTTPServer((LISTEN_HOST, LISTEN_PORT), Handler)
    server.daemon_threads = True
    print(f"neptune adapter: {LISTEN_HOST}:{LISTEN_PORT} -> {FUSEKI_ENDPOINT}/{DATASET} (deploy identity)")
    server.serve_forever()


if __name__ == "__main__":
    main()
