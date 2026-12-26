# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""``coa-auth`` administrative CLI for local identity and authorization data."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
from typing import Any

from . import endpoint, fixtures, identity
from .fixtures import GrantSpec
from .grants import GrantAdmin, principal_key_for
from .oidc_binding import BindingStore, ensure_binding_table
from .oidc_config import load_trusted_config
from .table_bootstrap import ensure_tables

DEFAULT_TRUST_CONFIG = "coa-auth-trust.json"
DEFAULT_OIDC_TRUST_CONFIG = "coa-auth-oidc-trust.json"


def _seed_dir() -> Path:
    """Locate the built-in seed policy directory from the installed coa_authorization package."""
    import coa_authorization.policy_evaluator as evaluator

    return Path(evaluator.__file__).parent / "seed"


def _client() -> Any:
    import boto3
    from botocore.config import Config

    return boto3.client(
        "dynamodb",
        region_name=os.environ["AWS_REGION"],
        endpoint_url=os.environ["AWS_ENDPOINT_URL_DYNAMODB"],
        config=Config(connect_timeout=2, read_timeout=8, retries={"max_attempts": 0}),
    )


def _trust_path() -> Path:
    return Path(os.environ.get("COA_AUTH_TRUST_CONFIG", DEFAULT_TRUST_CONFIG))


def _load_trust() -> identity.TrustConfig:
    path = _trust_path()
    if not path.exists():
        return identity.TrustConfig()
    return identity.load_config(path)


def _save_trust(config: identity.TrustConfig) -> None:
    identity.atomic_save(config, _trust_path())


def init(config: endpoint.EndpointConfig) -> dict[str, Any]:
    """Initialize tables, indexes, enabled policies and fixture grants; idempotent."""
    endpoint.install(config)
    client = _client()
    statuses = ensure_tables(client, config.roles_table, config.rrm_table)

    policy_items = fixtures.build_policy_items(_seed_dir())
    for item in policy_items:
        client.put_item(TableName=config.roles_table, Item=_serialize(item))
    grants = GrantAdmin(client, config.rrm_table, registered_domains=frozenset(fixtures.DOMAINS.values()))
    for grant in fixtures.GRANTS:
        grants.grant(grant)

    digest = hashlib.sha256(
        "\n".join(item["cedarPolicy"] for item in sorted(policy_items, key=lambda i: i["SK"])).encode("utf-8")
    ).hexdigest()
    return {
        "tables": statuses,
        "policies": len(policy_items),
        "grants": len(fixtures.GRANTS),
        "policy_digest": digest,
    }


def _serialize(item: dict[str, str]) -> dict[str, dict[str, str]]:
    """Convert plain string values to DynamoDB low-level AttributeValue maps."""
    return {key: {"S": value} for key, value in item.items()}


def _setup_admin(config: endpoint.EndpointConfig) -> GrantAdmin:
    endpoint.install(config)
    return GrantAdmin(_client(), config.rrm_table, registered_domains=frozenset(fixtures.DOMAINS.values()))


def _binding_dao(config: endpoint.EndpointConfig) -> Any:
    """Build one binding-table DAO on the explicitly bound endpoint; never share across requests."""
    from coa_common.aws_config import sync_boto_config
    from coa_common.dao import DynamoDBDAO

    return DynamoDBDAO(
        config.binding_table,
        region=config.region,
        config=sync_boto_config(),
        endpoint_url=config.url,
        aws_access_key_id=config.access_key_id,
        aws_secret_access_key=config.secret_access_key,
    )


def oidc_init(config: endpoint.EndpointConfig) -> dict[str, Any]:
    """Initialize only the OIDC binding table; roles, policies and grants stay untouched."""
    endpoint.install(config)
    client = _client()
    status = ensure_binding_table(
        client,
        config.binding_table,
        forbidden_names=frozenset({config.roles_table, config.rrm_table}),
    )
    return {
        "binding_table": config.binding_table,
        "status": status,
        "roles_table_untouched": config.roles_table,
        "rrm_table_untouched": config.rrm_table,
    }


def oidc_bind(args: argparse.Namespace, config: endpoint.EndpointConfig) -> dict[str, Any]:
    """Bind one verified external identity to an enabled local principal."""
    endpoint.install(config)
    trusted = load_trusted_config(Path(args.oidc_config))
    issuer_cfg = trusted.issuer_config(args.issuer)
    if issuer_cfg is None:
        raise ValueError(f"issuer is not in the trusted configuration: {args.issuer}")
    if not args.subject or not args.subject.strip():
        raise ValueError("subject must be a non-empty string")

    trust = _load_trust()
    record = trust.principals.get(args.user_id)
    if record is None:
        raise ValueError(f"unknown local principal: {args.user_id}")
    if not record.enabled:
        raise ValueError(f"local principal is disabled: {args.user_id}")

    store = BindingStore(_binding_dao(config))
    binding, idempotent = store.bind(
        issuer=args.issuer,
        subject=args.subject,
        principal_id=args.user_id,
        bound_by=args.operator,
    )
    return {
        "issuer": binding.issuer,
        "subject": binding.subject,
        "principal_id": binding.principal_id,
        "bound_by": binding.bound_by,
        "created_at": binding.created_at,
        "idempotent": idempotent,
        "binding_table": config.binding_table,
    }


def user_add(args: argparse.Namespace) -> dict[str, Any]:
    """Add or update a principal, optionally binding a verified email."""
    config = _load_trust()
    email = identity.normalize_email(args.email) if args.email else ""
    record = identity.PrincipalRecord(
        user_id=args.user_id,
        email=email,
        email_verified=bool(email) and not args.unverified,
        enabled=True,
    )
    updated = identity.TrustConfig(
        principals={**config.principals, args.user_id: record},
        groups=config.groups,
    )
    errors = identity.validate_config(updated)
    if errors:
        raise ValueError("identity binding rejected: " + ", ".join(errors))
    _save_trust(updated)
    return {"user_id": args.user_id, "email": email, "email_verified": record.email_verified}


def user_set_email(args: argparse.Namespace, config: endpoint.EndpointConfig) -> dict[str, Any]:
    """Change a principal verified email, refusing to strand a still-granted old key."""
    current = _load_trust()
    record = current.principals.get(args.user_id)
    if record is None:
        raise ValueError("unknown user")
    old_email = identity.normalize_email(record.email) if record.email_verified and record.email else ""
    new_email = identity.normalize_email(args.email)
    admin = _setup_admin(config)
    if old_email and old_email != new_email:
        old_key = principal_key_for("User", old_email)
        # The old key may still be granted; rebinding it to another principal is forbidden.
        if any(g.get("principalId") == old_email for g in admin.grants(old_key)):
            raise ValueError("old email still has direct grants; handle grants before rebinding")
    updated_record = identity.PrincipalRecord(
        user_id=record.user_id, email=new_email, email_verified=not args.unverified, enabled=record.enabled
    )
    updated = identity.TrustConfig(
        principals={**current.principals, args.user_id: updated_record},
        groups=current.groups,
    )
    errors = identity.validate_config(updated)
    if errors:
        raise ValueError("identity binding rejected: " + ", ".join(errors))
    _save_trust(updated)
    return {"user_id": args.user_id, "email": new_email, "email_verified": updated_record.email_verified}


def user_disable(args: argparse.Namespace) -> dict[str, Any]:
    """Disable or enable a principal without deleting its record."""
    config = _load_trust()
    record = config.principals.get(args.user_id)
    if record is None:
        raise ValueError("unknown user")
    updated_record = identity.PrincipalRecord(
        user_id=record.user_id, email=record.email, email_verified=record.email_verified, enabled=args.enabled
    )
    _save_trust(
        identity.TrustConfig(principals={**config.principals, args.user_id: updated_record}, groups=config.groups)
    )
    return {"user_id": args.user_id, "enabled": args.enabled}


def group_add(args: argparse.Namespace) -> dict[str, Any]:
    """Create a trusted group (disabled by default until members are assigned)."""
    config = _load_trust()
    group = config.groups.get(args.group)
    if group is None:
        group = identity.GroupRecord(name=args.group, enabled=True, members=frozenset())
    _save_trust(identity.TrustConfig(principals=config.principals, groups={**config.groups, args.group: group}))
    return {"group": args.group, "enabled": group.enabled}


def group_member(args: argparse.Namespace) -> dict[str, Any]:
    """Add or remove a member from a trusted group."""
    config = _load_trust()
    group = config.groups.get(args.group)
    if group is None:
        raise ValueError("unknown group")
    members = set(group.members)
    if args.remove:
        members.discard(args.user_id)
    else:
        members.add(args.user_id)
    updated = identity.GroupRecord(name=group.name, enabled=group.enabled, members=frozenset(members))
    _save_trust(identity.TrustConfig(principals=config.principals, groups={**config.groups, args.group: updated}))
    return {"group": args.group, "members": sorted(members)}


def group_disable(args: argparse.Namespace) -> dict[str, Any]:
    """Disable or enable a trusted group."""
    config = _load_trust()
    group = config.groups.get(args.group)
    if group is None:
        raise ValueError("unknown group")
    updated = identity.GroupRecord(name=group.name, enabled=args.enabled, members=group.members)
    _save_trust(identity.TrustConfig(principals=config.principals, groups={**config.groups, args.group: updated}))
    return {"group": args.group, "enabled": args.enabled}


def grant(args: argparse.Namespace, admin: GrantAdmin) -> dict[str, Any]:
    """Grant an assignable role to a principal on a namespace or the platform."""
    spec = GrantSpec(
        principal_type=args.principal_type,
        principal_id=args.principal_id,
        role=args.role,
        resource_type=args.resource_type,
        resource_id=args.resource_id,
    )
    return admin.grant(spec)


def grants(args: argparse.Namespace, admin: GrantAdmin) -> dict[str, Any]:
    """List grants for a principal key."""
    key = principal_key_for(args.principal_type, args.principal_id)
    items = admin.grants(key)
    return {"principal_key": key, "count": len(items), "roles": [item.get("role") for item in items]}


def revoke(args: argparse.Namespace, admin: GrantAdmin) -> dict[str, Any]:
    """Revoke one exact grant by its full primary key."""
    removed = admin.revoke(
        principal_type=args.principal_type,
        principal_id=args.principal_id,
        role=args.role,
        resource_type=args.resource_type,
        resource_id=args.resource_id,
    )
    return {"removed": removed}


def check(args: argparse.Namespace, config: endpoint.EndpointConfig) -> dict[str, Any]:
    """Management-only authorization diagnostic for a bound subject."""
    from .runtime import build_service
    from .service import VIEW_ONTOLOGY

    endpoint.install(config)
    trusted_identity = identity.FileIdentityProvider(_trust_path(), args.user_id).resolve()
    decision = build_service().require(trusted_identity, VIEW_ONTOLOGY, args.namespace_id)
    return {
        "user_id": args.user_id,
        "namespace_id": args.namespace_id,
        "code": decision.code,
        "allowed": decision.allowed,
        "global_roles": decision.global_roles,
        "resource_roles": decision.resource_roles,
        "candidate_count": decision.candidate_count,
        "base_reads": decision.base_reads,
        "skipped_deleted": decision.skipped_deleted,
    }


def build_parser() -> argparse.ArgumentParser:
    """Build the coa-auth argument parser."""
    parser = argparse.ArgumentParser(prog="coa-auth", description="Local authorization administration")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="initialize tables, policies and grants")

    sub.add_parser("install-discovery-role", help="install only the optional local ontology-viewer policy")

    oidc = sub.add_parser("oidc", help="manage external OIDC identity bindings").add_subparsers(
        dest="oidc_command", required=True
    )
    oidc.add_parser("init", help="initialize the OIDC binding table only (roles, policies and grants untouched)")
    oidc_bind_p = oidc.add_parser(
        "bind", help="bind a verified external identity to a local principal (trusted operators only)"
    )
    oidc_bind_p.add_argument("--issuer", required=True)
    oidc_bind_p.add_argument("--subject", required=True)
    oidc_bind_p.add_argument("--user-id", required=True)
    oidc_bind_p.add_argument("--operator", required=True)
    oidc_bind_p.add_argument("--oidc-config", default=DEFAULT_OIDC_TRUST_CONFIG)

    user = sub.add_parser("user", help="manage principals").add_subparsers(dest="user_command", required=True)
    user_add_p = user.add_parser("add", help="add or update a principal")
    user_add_p.add_argument("--user-id", required=True)
    user_add_p.add_argument("--email", default="")
    user_add_p.add_argument("--unverified", action="store_true")
    user_email_p = user.add_parser("set-email", help="change a verified email")
    user_email_p.add_argument("--user-id", required=True)
    user_email_p.add_argument("--email", required=True)
    user_email_p.add_argument("--unverified", action="store_true")
    user_disable_p = user.add_parser("disable", help="disable or enable a principal")
    user_disable_p.add_argument("--user-id", required=True)
    user_disable_p.add_argument("--enabled", action="store_true")

    group = sub.add_parser("group", help="manage trusted groups").add_subparsers(dest="group_command", required=True)
    group_add_p = group.add_parser("add", help="create a group")
    group_add_p.add_argument("--group", required=True)
    group_member_p = group.add_parser("member", help="add or remove a member")
    group_member_p.add_argument("--group", required=True)
    group_member_p.add_argument("--user-id", required=True)
    group_member_p.add_argument("--remove", action="store_true")
    group_disable_p = group.add_parser("disable", help="disable or enable a group")
    group_disable_p.add_argument("--group", required=True)
    group_disable_p.add_argument("--enabled", action="store_true")

    check_p = sub.add_parser("check", help="management-only authorization diagnostic")
    check_p.add_argument("--user-id", required=True)
    check_p.add_argument("--namespace-id", required=True)

    grant_p = sub.add_parser("grant", help="grant a role")
    grants_p = sub.add_parser("grants", help="list grants")
    revoke_p = sub.add_parser("revoke", help="revoke a grant")
    for cmd in (grant_p, grants_p, revoke_p):
        cmd.add_argument("--principal-type", choices=sorted({"User", "Group"}), required=True)
        cmd.add_argument("--principal-id", required=True)
    for cmd in (grant_p, revoke_p):
        cmd.add_argument("--resource-type", choices=sorted({"Namespace", "Platform"}), required=True)
        cmd.add_argument("--resource-id", required=True)
        cmd.add_argument("--role", required=True)

    return parser


def main(argv: list[str] | None = None) -> None:
    """Run the coa-auth CLI."""
    parser = build_parser()
    args = parser.parse_args(argv)
    config = endpoint.from_process_env()

    result: dict[str, Any]
    if args.command == "init":
        result = init(config)
    elif args.command == "install-discovery-role":
        item = fixtures.discovery_policy_item()
        endpoint.install(config)
        _client().put_item(TableName=config.roles_table, Item=_serialize(item))
        result = {"installed": fixtures.DISCOVERY_ROLE}
    elif args.command == "oidc":
        result = oidc_init(config) if args.oidc_command == "init" else oidc_bind(args, config)
    elif args.command == "user":
        if args.user_command == "add":
            result = user_add(args)
        elif args.user_command == "set-email":
            result = user_set_email(args, config)
        else:
            result = user_disable(args)
    elif args.command == "group":
        if args.group_command == "add":
            result = group_add(args)
        elif args.group_command == "member":
            result = group_member(args)
        else:
            result = group_disable(args)
    elif args.command == "check":
        result = check(args, config)
    elif args.command in {"grant", "grants", "revoke"}:
        admin = _setup_admin(config)
        if args.command == "grant":
            result = grant(args, admin)
        elif args.command == "grants":
            result = grants(args, admin)
        else:
            result = revoke(args, admin)
    else:
        parser.error(f"unknown command: {args.command}")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
