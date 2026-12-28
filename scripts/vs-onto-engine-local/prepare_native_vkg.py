# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Seed a synthetic v2 proposal via native SDK, edit and publish via native HTTP.

Removes an inconsistent property from the new designer draft; existing snapshots
remain unchanged. Intended only for this dedicated self-hosted demo namespace.
"""

import os
import sys
import uuid

os.environ.update(
    AWS_ENDPOINT_URL_DYNAMODB="http://127.0.0.1:18080",
    DYNAMODB_TABLE="vs-onto-engine-local-ontology",
    DYNAMODB_REGION="us-east-1",
    AWS_DEFAULT_REGION="us-east-1",
    AWS_EC2_METADATA_DISABLED="true",
    AWS_ACCESS_KEY_ID="AKIAIOSFODNN7EXAMPLE",
    AWS_SECRET_ACCESS_KEY="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
    ONTOLOGY_ARTIFACTS_BUCKET="coa-ontology-artifacts-local",
    AWS_ENDPOINT_URL_S3="http://127.0.0.1:8333",
    NO_PROXY="*",
    no_proxy="*",
)
sys.path.insert(0, "scripts/vs-onto-engine-local")
import case_e2e as e  # noqa: E402
from coa_ontology import dynamo_store  # noqa: E402
from coa_ontology.versions import storage  # noqa: E402
from rdflib import OWL, RDF, Graph, Namespace  # noqa: E402

rr = Namespace("http://www.w3.org/ns/r2rml#")
ttl = storage.require_version_file(e.NS_A, 2, "ontology.ttl")
mp = storage.require_version_file(e.NS_A, 2, "mappings.r2rml")
g = Graph().parse(data=ttl, format="turtle")
m = Graph().parse(data=mp, format="turtle")
bad = set()
for pom, pred in m.subject_objects(rr.predicate):
    if (pred, RDF.type, OWL.ObjectProperty) in g:
        for obj in m.objects(pom, rr.objectMap):
            if (obj, rr.termType, rr.Literal) in m or list(m.objects(obj, rr.datatype)):
                bad.add(str(pred))
print("mismatched properties", sorted(bad), flush=True)
pid = "native-vkg-" + uuid.uuid4().hex
# Seed a synthetic proposal with the original native SDK; all edits and publish
# below go through authenticated native HTTP routes.
dynamo_store.create_proposal(
    pid,
    pid,
    e.NS_A,
    e.ONTOLOGY_URI,
    "structured",
    ttl,
    mp,
    metadata={"label": "Native VKG valid mapping fixture", "datasource_ids": ["ds-pc-insurance-mock"]},
)
token = e.login("onto-steward")
r = e.entry_request("POST", f"/namespaces/{e.NS_A}/proposals/{pid}/studio", token, {})
r.raise_for_status()
rev = r.json()["revision"]
r = e.entry_request(
    "POST",
    f"/namespaces/{e.NS_A}/proposals/{pid}/studio/changes",
    token,
    {"expectedRevision": rev, "ops": [{"op": "delete_property", "iri": p} for p in sorted(bad)]},
)
r.raise_for_status()
e.accept_proposal(token, pid)
r = e.entry_request("GET", f"/namespaces/{e.NS_A}/proposals/{pid}", token)
print("published fixture", pid, e.dig(r.json(), "published_version", "publishedVersion"), flush=True)
