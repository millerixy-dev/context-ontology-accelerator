# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Deployment-provided client stubs the VS-SDM-07 assembly tests inject by env.

``build_sql_serve_runtime`` resolves ``SDM_SQL_LLM_FACTORY`` and
``SDM_SQL_VECTOR_FACTORY`` as ``module:callable`` strings; the runtime
assembly test points both at this module so startup needs no real LLM or
vector service.
"""

from __future__ import annotations


class StubClient:
    """A placeholder client; the runtime tests never drive generation.

    The SQL generator (vs-ontology-011) admits vector retrieval only for an
    LLM client that also embeds, so the stub carries a no-op ``embed``: the
    runtime assembly names both factories and never calls either.
    """

    async def embed(self, text: str) -> list[float]:
        return []


def sql_llm_client() -> StubClient:
    return StubClient()


def sql_vector_client() -> StubClient:
    return StubClient()
