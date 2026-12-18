# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Ontology-driven Cypher Tier-2 strategy against a labelled property graph.

Everything in this package is reached only by a caller that pinned
``strategy="nl_to_cypher"`` with ``tierOverride=2``. Nothing here participates in
a default chain, a sequential fallback or a ``best`` race.
"""
