# SPDX-License-Identifier: Apache-2.0
"""Deterministic mock comparison. Requires the isolated 010 SDM acceptance scope."""

import argparse
import asyncio
import json
from pathlib import Path

import httpx
from coa_model_runtime.ttl import read_release
from coa_serve.clients.openai_compatible import create_client
from sdm_connector.credentials import SdmCredentialResolver
from vs_ontology_010_acceptance import NS, baseline

parser = argparse.ArgumentParser()
parser.add_argument("--manifest", type=Path, required=True)
parser.add_argument("--evidence", type=Path, required=True)
args = parser.parse_args()
c = dict(
    line.partition("=")[::2]
    for line in (Path.home() / ".config/coa/regression/sdm/credentials.env").read_text().replace('"', "").splitlines()
    if line.startswith("SDM_")
)
snapshot = read_release(args.manifest, NS)
semantic = "sdm_gz.item_impl_detail handle_type item_key " + json.dumps(snapshot.classes, ensure_ascii=False)
physical = (
    "Table: item_impl_detail | Database: sdm_gz (sdm_gz.item_impl_detail) | "
    "Columns: id:bigint, item_key:varchar, handle_type:varchar"
)
expected = baseline()
questions = [
    "按主键列出前五条明细",
    "列出前五条明细",
    "事项总数计数",
    "查询事项总数",
    "按办理类型分组统计",
    "办理类型计数",
]


async def run():
    key = SdmCredentialResolver().api_key_for("sdm-query")
    with httpx.Client(trust_env=False, timeout=60) as http:
        for label, ctx in [("full", semantic), ("physical", physical)]:
            for i, q in enumerate(questions):
                for rep in range(3):
                    out = await create_client().converse(ctx, system="Return read-only Trino SQL.", guard_content=q)
                    response = http.post(
                        c["SDM_ENDPOINT"].rstrip("/") + "/v1/sql/query",
                        headers={"X-API-Key": key},
                        json={"sql": out.text.replace("sdm_gz.item_impl_detail", "item_impl_detail")},
                    )
                    if response.status_code in (502, 503):
                        await asyncio.sleep(2)
                        response = http.post(
                            c["SDM_ENDPOINT"].rstrip("/") + "/v1/sql/query",
                            headers={"X-API-Key": key},
                            json={"sql": out.text.replace("sdm_gz.item_impl_detail", "item_impl_detail")},
                        )
                    response.raise_for_status()
                    doc = response.json()
                    want = expected[i // 2]
                    actual = doc["rows"]

                    def norm(rows):
                        return sorted(
                            json.dumps(list(row.values()) if isinstance(row, dict) else row, sort_keys=True)
                            for row in rows
                        )

                    assert norm(actual) == norm(want), label
                    with args.evidence.open("a") as f:
                        print(
                            json.dumps(dict(condition=label, question=i, repeat=rep, matched=True, rows=len(actual))),
                            file=f,
                        )
    print("36/36 context comparisons matched independent baseline")


asyncio.run(run())
