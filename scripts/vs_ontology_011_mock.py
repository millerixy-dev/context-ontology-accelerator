# SPDX-License-Identifier: Apache-2.0
"""Coding Agent authored deterministic HTTP fixture. Never install in production."""

from __future__ import annotations

import argparse
import hashlib
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

SQL = {
    "detail": "SELECT id, item_key FROM sdm_gz.item_impl_detail ORDER BY id, item_key LIMIT 5",
    "count": "SELECT COUNT(*) AS n FROM sdm_gz.item_impl_detail",
    "group": (
        "SELECT handle_type, COUNT(*) AS n FROM sdm_gz.item_impl_detail "
        "GROUP BY handle_type ORDER BY handle_type LIMIT 20"
    ),
}


def answer(messages: list[dict[str, str]]) -> tuple[str, bool]:
    """Validate schema before choosing one of the explicitly bounded fixture queries."""
    schema = messages[-2]["content"]
    question = messages[-1]["content"]
    if not all(x in schema for x in ("sdm_gz.item_impl_detail", "handle_type", "item_key")):
        raise ValueError("missing schema")
    semantic = "XMLSchema#" in schema
    kind = (
        "group"
        if any(x in question for x in ("分组", "办理类型"))
        else "count"
        if any(x in question for x in ("计数", "总数"))
        else "detail"
    )
    return SQL[kind], semantic


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--key-file", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--port", type=int, default=18893)
    args = parser.parse_args()
    key = args.key_file.read_text().strip()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            pass

        def do_POST(self) -> None:
            if self.path != "/v1/chat/completions" or self.headers.get("Authorization") != "Bearer " + key:
                self.send_error(401)
                return
            mode_path = args.evidence.with_suffix(".mode")
            mode = mode_path.read_text().strip() if mode_path.exists() else "normal"
            if mode == "http401":
                self.send_error(401)
                return
            try:
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                sql, semantic = answer(data["messages"])
                if mode == "illegal":
                    sql = "DELETE FROM sdm_gz.item_impl_detail"
                with args.evidence.open("a") as f:
                    print(
                        json.dumps(
                            dict(
                                model=data["model"],
                                semantic=semantic,
                                inputDigest=hashlib.sha256(json.dumps(data["messages"]).encode()).hexdigest(),
                                sql=sql,
                            )
                        ),
                        file=f,
                    )
                body = json.dumps(
                    {"choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": sql}}]}
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (ValueError, KeyError):
                self.send_error(400)

    HTTPServer(("127.0.0.1", args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
