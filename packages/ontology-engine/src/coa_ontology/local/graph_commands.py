# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Offline management commands for the optional VS01 Neo4j verification path."""

import argparse
import json
import os
import sqlite3
from pathlib import Path
from typing import Any

from .artifacts import LocalArtifacts, ManifestIncompleteError, ManifestTamperedError
from .cli import CommandError, _emit, _state_dir
from .control import LocalControl
from .graph_binding import VerificationRecord, activate, resolve, save_verification
from .graph_source import (
    GraphSourceError,
    GraphTarget,
    ReadOnlyProof,
    load_registry,
    read_graph,
    verify_read_only_proof,
)
from .graph_verification import ImportHandoff, S2Snapshot, check_handoff, read_s2, sha256
from .initialize import CONTROL_DB_NAME
from .lpg import GraphSchema, ImportMapping, OntologyMapping, validate_import_mapping, validate_mapping


def _proof_digest(proof: ReadOnlyProof) -> str:
    data = proof.model_dump(mode="json")
    data["roles"] = sorted(proof.roles)
    return sha256(json.dumps(data, sort_keys=True).encode())


def _target(args: argparse.Namespace) -> tuple[GraphTarget, ReadOnlyProof]:
    registry = load_registry(args.registry)
    target = registry.resolve(args.domain, args.graph_source, args.generation)
    if args.proof is None:
        raise GraphSourceError("graph_source.read_only_proof")
    proof = ReadOnlyProof.model_validate_json(args.proof.read_bytes())
    verify_read_only_proof(target, proof)
    return target, proof


def _verify(args: argparse.Namespace, state: Path, target: GraphTarget, proof: ReadOnlyProof) -> VerificationRecord:
    handoff = ImportHandoff.model_validate_json(args.handoff.read_bytes())
    snapshot_data = args.snapshot.read_bytes()
    schema_data = args.schema.read_bytes()
    import_data = args.import_mapping.read_bytes()
    mapping_data = args.mapping.read_bytes()
    check_handoff(handoff, target, snapshot_data, schema_data, import_data)
    snapshot = S2Snapshot.model_validate_json(snapshot_data)
    schema = GraphSchema.model_validate_json(schema_data)
    mapping = OntologyMapping.model_validate_json(mapping_data)
    importer = ImportMapping.model_validate_json(import_data)
    if (handoff.schema_version, handoff.import_mapping_version) != (schema.version, importer.version):
        raise GraphSourceError("handoff.version")
    validate_import_mapping(schema, importer)
    with LocalControl(state / CONTROL_DB_NAME, read_only=True) as control:
        evidence = validate_mapping(control, LocalArtifacts(state), args.domain, args.graph_source, schema, mapping)
    facts = read_graph(target, proof, os.environ.get, lambda tx: read_s2(tx, schema, snapshot))
    return VerificationRecord(
        mapping=evidence,
        facts=facts,
        schema_sha256=sha256(schema_data),
        mapping_sha256=sha256(mapping_data),
        import_mapping_version=importer.version,
        import_mapping_sha256=sha256(import_data),
        snapshot=handoff.snapshot,
        snapshot_sha256=sha256(snapshot_data),
        generation=handoff.generation,
        batch=handoff.batch,
        proof_sha256=_proof_digest(proof),
        seal_sha256=sha256(handoff.seal_ref.encode()),
    )


def run_graph_command(args: argparse.Namespace) -> int:
    """Probe, verify, activate or resolve one independently registered graph."""
    try:
        target, proof = _target(args)
        if args.command == "probe-graph":
            read_graph(target, proof, os.environ.get, lambda tx: None)
            _emit({"graph_source": target.graph_source, "database": target.database, "read_only": True})
            return 0
        state = _state_dir(args)
        database = state / CONTROL_DB_NAME
        if args.command == "resolve-graph":
            record = resolve(database, args.domain, args.graph_source)
            if (record.generation, record.proof_sha256) != (target.generation, _proof_digest(proof)):
                raise GraphSourceError("binding.proof_or_generation_changed")
            artifacts = LocalArtifacts(state)
            if artifacts.manifest_sha256(args.domain, record.mapping.release) != record.mapping.manifest_sha256:
                raise GraphSourceError("binding.manifest_changed")
            artifacts.verify_release(args.domain, record.mapping.release)
        else:
            record = _verify(args, state, target, proof)
            if args.command == "activate-graph":
                activate(database, args.report, record, args.expected_report)
            else:
                save_verification(database, record)
        _emit({"report": record.digest(), **record.model_dump()})
        return 2 if record.facts.findings else 0
    except GraphSourceError as exc:
        raise CommandError(str(exc)) from exc
    except (ValueError, OSError, sqlite3.Error, ManifestIncompleteError, ManifestTamperedError):
        raise CommandError("graph verification input is invalid or unavailable") from None


def add_graph_commands(sub: Any) -> None:
    """Add local management commands, with no graph tools on the MCP surface."""
    for action in ("probe", "verify", "activate", "resolve"):
        cmd = sub.add_parser(f"{action}-graph", help=f"{action} a local VS01 graph candidate")
        for name in ("domain", "graph-source", "generation"):
            cmd.add_argument(f"--{name}", required=True)
        cmd.add_argument("--registry", type=Path)
        cmd.add_argument("--proof", type=Path)
        if action in {"verify", "activate"}:
            for name in ("handoff", "snapshot", "schema", "mapping", "import-mapping"):
                cmd.add_argument(f"--{name}", required=True, type=Path)
        if action == "activate":
            cmd.add_argument("--report", required=True)
            cmd.add_argument("--expected-report")
        cmd.set_defaults(func=run_graph_command)
