# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Local management commands for the VS01 ontology lifecycle.

Design step 1 ("导入与导出") and task 2.5's "记录可执行的本地命令与恢复步骤":
import, publish, export, deploy, rollback, rebuild, retire and status are
**local commands only**. They are never registered as MCP tools, so a discovery
caller can read a deployment but can never change one.

Every graph name is resolved by the server from the registered domain key and
the ontology ID; no command accepts a graph IRI. Credentials are read from the
environment, never from the command line, so they stay out of shell history and
process listings.

Run it as ``python -m coa_ontology.local <command> --help``.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from .artifacts import GraphEntry, LocalArtifacts, ManifestIncompleteError, ManifestTamperedError
from .control import LocalControl, ReleaseGraphRecord, validate_revision_name
from .deploy import ONTOLOGY_FILE, ReleaseDeployer, resolve_read_endpoint
from .graphs import graph_iri_for, parse_single_graph
from .initialize import CONTROL_DB_NAME, initialize_state
from .jena import SlotEndpoint, build_jena_adapter
from .terms import collect_terms, validate_release_terms

STATE_ENV = "COA_VS01_STATE"
OPERATOR_ENV = "COA_VS01_OPERATOR"
DEPLOY_USER_ENV = "COA_VS01_DEPLOY_USER"
DEPLOY_PASSWORD_ENV = "COA_VS01_DEPLOY_PASSWORD"
READER_USER_ENV = "COA_VS01_READER_USER"
READER_PASSWORD_ENV = "COA_VS01_READER_PASSWORD"


class CommandError(Exception):
    """A command refused its input; the message is shown to the operator."""


def _state_dir(args: argparse.Namespace) -> Path:
    """Return the state directory from ``--state`` or the environment."""
    raw = getattr(args, "state", None) or os.environ.get(STATE_ENV)
    if not raw:
        raise CommandError(f"No state directory: pass --state or set {STATE_ENV}")
    return Path(raw).expanduser()


def _operator(args: argparse.Namespace) -> str:
    """Return the operator name from ``--operator`` or the environment."""
    raw = getattr(args, "operator", None) or os.environ.get(OPERATOR_ENV)
    if not raw:
        raise CommandError(f"No operator: pass --operator or set {OPERATOR_ENV}")
    return raw


def _open_control(state_dir: Path, operator: str) -> LocalControl:
    """Open the control library, authorizing exactly this operator."""
    return LocalControl(state_dir / CONTROL_DB_NAME, admin_operators=frozenset({operator}))


def _slot_endpoint(args: argparse.Namespace, *, write: bool) -> SlotEndpoint:
    """Build a slot endpoint, taking the identity from the environment only.

    Args:
        args: parsed arguments carrying ``slot_url``.
        write: True for the deploy identity, False for the reader identity.

    Raises:
        CommandError: the slot URL or the identity is missing.
    """
    base_url = getattr(args, "slot_url", None)
    if not base_url:
        raise CommandError("No slot URL: pass --slot-url")
    user_env, password_env = (DEPLOY_USER_ENV, DEPLOY_PASSWORD_ENV) if write else (READER_USER_ENV, READER_PASSWORD_ENV)
    username = os.environ.get(user_env, "")
    password = os.environ.get(password_env, "")
    if not username or not password:
        raise CommandError(f"Slot identity missing: set {user_env} and {password_env}")
    return SlotEndpoint(base_url=base_url, username=username, password=password)


def _parse_graph_spec(spec: str) -> tuple[str, str]:
    """Parse one ``<ontology_id>:<revision>`` publish argument."""
    ontology_id, separator, revision = spec.partition(":")
    if not separator or not ontology_id or not revision:
        raise CommandError(f"Invalid --graph {spec!r}: expected <ontology-id>:<revision>")
    validate_revision_name(revision)
    return ontology_id, revision


def _emit(payload: dict) -> None:
    """Print one command result as JSON on stdout."""
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2))


# ── commands ─────────────────────────────────────────────────────────────────


def cmd_init(args: argparse.Namespace) -> int:
    """Register the public UUID ↔ domain-key pair and create the state directory."""
    result = initialize_state(_state_dir(args), args.uuid, args.domain, operator=_operator(args))
    _emit(
        {
            "command": "init",
            "domain": result.namespace.domain_key,
            "uuid": result.namespace.uuid,
            "created": result.created,
            "alreadyRegistered": result.already_registered,
            "controlPath": str(result.control_path),
        }
    )
    return 0


def cmd_register_ontology(args: argparse.Namespace) -> int:
    """Bind one ontology ID to the graph IRI the server derives for it."""
    state_dir = _state_dir(args)
    operator = _operator(args)
    graph_iri = graph_iri_for(args.domain, args.ontology)
    with _open_control(state_dir, operator) as control:
        control.register_ontology(args.domain, args.ontology, graph_iri, operator=operator)
    _emit({"command": "register-ontology", "domain": args.domain, "ontology": args.ontology, "graphIri": graph_iri})
    return 0


def cmd_import(args: argparse.Namespace) -> int:
    """Parse one single-graph Turtle file and save it as an immutable revision."""
    state_dir = _state_dir(args)
    source = Path(args.file).expanduser()
    if not source.is_file():
        raise CommandError(f"No such file: {source}")
    turtle = source.read_text(encoding="utf-8")
    # Parsing is hermetic and offline; a malformed document or a remote import
    # never reaches the revision directory.
    parse_single_graph(turtle)
    artifacts = LocalArtifacts(state_dir)
    artifacts.save_revision(args.domain, args.ontology, args.revision, {ONTOLOGY_FILE: turtle})
    _emit(
        {
            "command": "import",
            "domain": args.domain,
            "ontology": args.ontology,
            "revision": args.revision,
            "bytes": len(turtle.encode("utf-8")),
        }
    )
    return 0


def cmd_publish(args: argparse.Namespace) -> int:
    """Validate every graph's terms, then write and register one release."""
    state_dir = _state_dir(args)
    operator = _operator(args)
    specs = [_parse_graph_spec(spec) for spec in args.graph]
    if not specs:
        raise CommandError("A release needs at least one --graph <ontology-id>:<revision>")

    artifacts = LocalArtifacts(state_dir)
    with _open_control(state_dir, operator) as control:
        registered = {record.ontology_id: record.graph_iri for record in control.ontologies(args.domain)}
        entries: list[GraphEntry] = []
        collected = []
        for ontology_id, revision in specs:
            if ontology_id not in registered:
                raise CommandError(
                    f"Ontology {ontology_id!r} is not registered in {args.domain!r}; run register-ontology first"
                )
            turtle = artifacts.read_revision_file(args.domain, ontology_id, revision, ONTOLOGY_FILE)
            if turtle is None:
                raise CommandError(f"Revision {ontology_id}/{revision} has no {ONTOLOGY_FILE}; run import first")
            graph_iri = registered[ontology_id]
            entries.append(GraphEntry(ontology_id=ontology_id, graph_iri=graph_iri, revision=revision))
            collected.append(collect_terms(ontology_id, graph_iri, parse_single_graph(turtle)))

        # Release-time term validation: an invalid candidate is never published,
        # so it can never be loaded into a slot.
        validate_release_terms(collected)

        artifacts.write_release(args.domain, args.release, entries)
        digest = artifacts.manifest_sha256(args.domain, args.release)
        if digest is None:  # pragma: no cover - write_release would have raised
            raise CommandError(f"Release {args.release!r} was written without a readable manifest")
        control.register_release(
            args.domain,
            args.release,
            digest,
            operator=operator,
            graphs=[
                ReleaseGraphRecord(
                    domain_key=args.domain,
                    release=args.release,
                    ontology_id=entry.ontology_id,
                    graph_iri=entry.graph_iri,
                    revision=entry.revision,
                )
                for entry in entries
            ],
        )

    _emit(
        {
            "command": "publish",
            "domain": args.domain,
            "release": args.release,
            "manifestSha256": digest,
            "graphs": [{"ontologyId": e.ontology_id, "graphIri": e.graph_iri, "revision": e.revision} for e in entries],
        }
    )
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    """Export one graph of a release as Turtle, with its graph name and revision."""
    state_dir = _state_dir(args)
    artifacts = LocalArtifacts(state_dir)
    with _open_control(state_dir, _operator(args)) as control:
        entries = control.release_graphs(args.domain, args.release)
    match = [entry for entry in entries if entry.ontology_id == args.ontology]
    if not match:
        raise CommandError(f"Release {args.release!r} of {args.domain!r} has no ontology {args.ontology!r}")
    entry = match[0]
    turtle = artifacts.read_revision_file(args.domain, entry.ontology_id, entry.revision, ONTOLOGY_FILE)
    if turtle is None:
        raise CommandError(f"Revision {entry.ontology_id}/{entry.revision} has no {ONTOLOGY_FILE}")
    if args.output:
        target = Path(args.output).expanduser()
        target.write_text(turtle, encoding="utf-8")
        _emit(
            {
                "command": "export",
                "domain": args.domain,
                "release": args.release,
                "ontology": entry.ontology_id,
                "graphIri": entry.graph_iri,
                "revision": entry.revision,
                "output": str(target),
            }
        )
        return 0
    # Single graph only: no other graph's content may be mixed in.
    sys.stdout.write(turtle)
    return 0


def _run_switch(args: argparse.Namespace, action: str) -> int:
    """Shared body of deploy / rollback / rebuild."""
    state_dir = _state_dir(args)
    operator = _operator(args)
    endpoint = _slot_endpoint(args, write=True)
    adapter = build_jena_adapter(endpoint, args.domain)
    with _open_control(state_dir, operator) as control:
        deployer = ReleaseDeployer(control, LocalArtifacts(state_dir))
        method = {"deploy": deployer.deploy, "rollback": deployer.rollback, "rebuild": deployer.rebuild}[action]
        result = method(
            args.domain,
            args.release,
            adapter,
            operator=operator,
            dataset=args.dataset,
            read_endpoint=resolve_read_endpoint(args.slot_url),
            expected_seq=args.expected_seq,
        )
        current = control.current_deployment(args.domain)
    _emit(
        {
            "command": action,
            "domain": result.domain_key,
            "release": result.release,
            "updateSeq": result.update_seq,
            "dataset": result.dataset,
            "readEndpoint": result.read_endpoint,
            "graphsLoaded": list(result.graphs_loaded),
            "activeRelease": None if current is None else current.release,
        }
    )
    return 0


def cmd_deploy(args: argparse.Namespace) -> int:
    """Deploy one registered release into a candidate slot and switch the pointer."""
    return _run_switch(args, "deploy")


def cmd_rollback(args: argparse.Namespace) -> int:
    """Roll the whole domain back to an earlier, still-enabled release."""
    return _run_switch(args, "rollback")


def cmd_rebuild(args: argparse.Namespace) -> int:
    """Rebuild one release from its snapshots into an empty isolated slot."""
    return _run_switch(args, "rebuild")


def cmd_retire(args: argparse.Namespace) -> int:
    """Retire a release so it can no longer become ACTIVE."""
    state_dir = _state_dir(args)
    operator = _operator(args)
    with _open_control(state_dir, operator) as control:
        control.retire_release(args.domain, args.release, operator=operator)
        retired = control.is_retired(args.domain, args.release)
    _emit({"command": "retire", "domain": args.domain, "release": args.release, "retired": retired})
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    """Report the domain's registrations, releases, pointer and deployment history."""
    state_dir = _state_dir(args)
    operator = _operator(args)
    with _open_control(state_dir, operator) as control:
        pointer = control.active(args.domain)
        current = control.current_deployment(args.domain)
        releases = [
            {"release": release, "retired": control.is_retired(args.domain, release)}
            for release in control.releases(args.domain)
        ]
        _emit(
            {
                "command": "status",
                "domain": args.domain,
                "ontologies": [
                    {"ontologyId": o.ontology_id, "graphIri": o.graph_iri} for o in control.ontologies(args.domain)
                ],
                "releases": releases,
                "activeRelease": None if pointer is None else pointer.active_release,
                "updateSeq": None if pointer is None else pointer.update_seq,
                "dataset": None if current is None else current.dataset,
                "readEndpoint": None if current is None else current.read_endpoint,
                "history": [
                    {"release": h.release, "updateSeq": h.update_seq, "dataset": h.dataset, "deployedAt": h.deployed_at}
                    for h in control.deployment_history(args.domain)
                ],
            }
        )
    return 0


# ── argument parsing ─────────────────────────────────────────────────────────


def cmd_validate_lpg(args: argparse.Namespace) -> int:
    """Validate local LPG artifacts against the active ontology without contacting Neo4j."""
    from sqlite3 import Error as SQLiteError

    from .lpg import GraphSchema, ImportMapping, OntologyMapping, validate_import_mapping, validate_mapping

    state = _state_dir(args)
    try:
        schema = GraphSchema.model_validate_json(args.schema.read_bytes())
        mapping = OntologyMapping.model_validate_json(args.mapping.read_bytes())
        import_mapping = ImportMapping.model_validate_json(args.import_mapping.read_bytes())
        validate_import_mapping(schema, import_mapping)
        with LocalControl(state / CONTROL_DB_NAME, read_only=True) as control:
            evidence = validate_mapping(control, LocalArtifacts(state), args.domain, args.graph_source, schema, mapping)
    except (ValueError, OSError, SQLiteError, ManifestIncompleteError, ManifestTamperedError) as exc:
        raise CommandError(str(exc)) from exc
    _emit({"command": "validate-lpg", "import_mapping_version": import_mapping.version, **evidence.model_dump()})
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line parser for the local management commands."""
    parser = argparse.ArgumentParser(
        prog="python -m coa_ontology.local",
        description="Local VS01 ontology lifecycle commands. Never exposed through MCP.",
    )
    parser.add_argument("--state", help=f"state directory (default: ${STATE_ENV})")
    parser.add_argument("--operator", help=f"operator name (default: ${OPERATOR_ENV})")
    sub = parser.add_subparsers(dest="command", required=True)

    init = sub.add_parser("init", help="register the UUID ↔ domain-key pair")
    init.add_argument("--uuid", required=True, help="public namespace UUID v4")
    init.add_argument("--domain", required=True, help="local single-segment domain key")
    init.set_defaults(func=cmd_init)

    register = sub.add_parser("register-ontology", help="bind an ontology ID to its server-resolved graph IRI")
    register.add_argument("--domain", required=True)
    register.add_argument("--ontology", required=True)
    register.set_defaults(func=cmd_register_ontology)

    import_cmd = sub.add_parser("import", help="parse one single-graph Turtle file into an immutable revision")
    import_cmd.add_argument("--domain", required=True)
    import_cmd.add_argument("--ontology", required=True)
    import_cmd.add_argument("--revision", required=True, help="revision name of the form v<n>")
    import_cmd.add_argument("--file", required=True, help="path to the Turtle document")
    import_cmd.set_defaults(func=cmd_import)

    publish = sub.add_parser("publish", help="validate terms, then write and register one release")
    publish.add_argument("--domain", required=True)
    publish.add_argument("--release", required=True)
    publish.add_argument(
        "--graph",
        action="append",
        required=True,
        metavar="ONTOLOGY:REVISION",
        help="one graph of the release; repeat for every graph",
    )
    publish.set_defaults(func=cmd_publish)

    export = sub.add_parser("export", help="export one graph of a release as Turtle")
    export.add_argument("--domain", required=True)
    export.add_argument("--release", required=True)
    export.add_argument("--ontology", required=True)
    export.add_argument("--output", help="write to this file instead of stdout")
    export.set_defaults(func=cmd_export)

    for name, handler, help_text in (
        ("deploy", cmd_deploy, "deploy a release into a candidate slot and switch the pointer"),
        ("rollback", cmd_rollback, "roll the whole domain back to an earlier release"),
        ("rebuild", cmd_rebuild, "rebuild a release from its snapshots into an empty isolated slot"),
    ):
        switch = sub.add_parser(name, help=help_text)
        switch.add_argument("--domain", required=True)
        switch.add_argument("--release", required=True)
        switch.add_argument("--slot-url", required=True, help="candidate slot base URL, e.g. http://127.0.0.1:3032")
        switch.add_argument("--dataset", required=True, help="identifier of the isolated candidate dataset")
        switch.add_argument(
            "--expected-seq", type=int, required=True, help="update sequence the caller believes is current"
        )
        switch.set_defaults(func=handler)

    retire = sub.add_parser("retire", help="retire a release so it can no longer become ACTIVE")
    retire.add_argument("--domain", required=True)
    retire.add_argument("--release", required=True)
    retire.set_defaults(func=cmd_retire)

    status = sub.add_parser("status", help="report registrations, releases, pointer and history")
    status.add_argument("--domain", required=True)
    status.set_defaults(func=cmd_status)

    lpg = sub.add_parser("validate-lpg", help="check a local LPG schema and its mappings against the active release")
    lpg.add_argument("--domain", required=True)
    lpg.add_argument("--graph-source", required=True)
    for option in ("--schema", "--mapping", "--import-mapping"):
        lpg.add_argument(option, required=True, type=Path)
    lpg.set_defaults(func=cmd_validate_lpg)

    from .graph_commands import add_graph_commands

    add_graph_commands(sub)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run one local management command.

    Args:
        argv: argument list; defaults to ``sys.argv[1:]``.

    Returns:
        The process exit code: 0 on success, 2 when the command refused its input.
    """
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except CommandError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


__all__ = [
    "DEPLOY_PASSWORD_ENV",
    "DEPLOY_USER_ENV",
    "OPERATOR_ENV",
    "READER_PASSWORD_ENV",
    "READER_USER_ENV",
    "STATE_ENV",
    "CommandError",
    "build_parser",
    "main",
]
