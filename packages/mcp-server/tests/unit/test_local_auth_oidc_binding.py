# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for the external identity binding store and trusted OIDC config."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from botocore.exceptions import ClientError
from coa_mcp.local_auth.cli import build_parser
from coa_mcp.local_auth.oidc_binding import (
    DEFAULT_BINDING_TABLE,
    BindingConflictError,
    BindingStore,
    BindingUnavailableError,
    BindingValidationError,
    ensure_binding_table,
)
from coa_mcp.local_auth.oidc_config import (
    IssuerConfig,
    TrustedConfigError,
    TrustedOidcConfig,
    load_trusted_config,
)

ISSUER = "http://127.0.0.1:8081/realms/coa-local-test"
SUBJECT = "user-abc-123"
PRINCIPAL = "bob"
OTHER_PRINCIPAL = "alice"


def _conditional_failure() -> ClientError:
    return ClientError(
        {"Error": {"Code": "ConditionalCheckFailedException", "Message": "the conditional request failed"}},
        "PutItem",
    )


def _missing_table() -> ClientError:
    return ClientError(
        {"Error": {"Code": "ResourceNotFoundException", "Message": "Requested resource not found"}},
        "GetItem",
    )


class FakeBindingDAO:
    """In-memory stand-in reproducing the DAO conditional write and strict read."""

    def __init__(
        self,
        items: dict[tuple[str, str], dict[str, str]] | None = None,
        *,
        forced_failures: int = 0,
        missing_table: bool = False,
        read_error: Exception | None = None,
    ) -> None:
        self.items = dict(items or {})
        self.forced_failures = forced_failures
        self.missing_table = missing_table
        self.read_error = read_error
        self.strong_reads = 0

    def put(self, item: dict[str, str], *, condition: object = None, auto_timestamp: bool = True) -> None:
        key = (item["PK"], item["SK"])
        if (condition is not None and key in self.items) or self.forced_failures > 0:
            if self.forced_failures > 0:
                self.forced_failures -= 1
            raise _conditional_failure()
        self.items[key] = dict(item)

    def get(
        self,
        key: dict[str, str],
        *,
        consistent_read: bool = False,
        raise_on_missing_table: bool = False,
        projection: list[str] | None = None,
    ) -> dict[str, str] | None:
        del raise_on_missing_table
        if consistent_read:
            self.strong_reads += 1
        if self.missing_table:
            raise _missing_table()
        if self.read_error is not None:
            raise self.read_error
        return self.items.get((key["PK"], key["SK"]))


class FakeTableClient:
    """Low-level client stand-in reporting one always-ACTIVE table."""

    def __init__(self, existing: set[str] | None = None) -> None:
        self.existing = existing or set()
        self.created: list[str] = []

    def describe_table(self, TableName: str) -> dict[str, object]:  # noqa: N803
        if TableName not in self.existing and TableName not in self.created:
            raise _missing_table()
        return {"Table": {"TableStatus": "ACTIVE"}}

    def create_table(self, TableName: str, **kwargs: object) -> None:  # noqa: N803
        self.created.append(TableName)


def _store(items: dict[tuple[str, str], dict[str, str]] | None = None, **kwargs: object) -> BindingStore:
    return BindingStore(FakeBindingDAO(items, **kwargs))  # type: ignore[arg-type]


def _row(principal: str) -> dict[str, str]:
    return {"PK": ISSUER, "SK": SUBJECT, "principal_id": principal, "bound_by": "op", "createdAt": "t"}


class TestBindingStore:
    def test_bind_creates_row(self) -> None:
        store = _store()
        record, idempotent = store.bind(issuer=ISSUER, subject=SUBJECT, principal_id=PRINCIPAL, bound_by="op")
        assert idempotent is False
        assert record.issuer == ISSUER
        assert record.subject == SUBJECT
        assert record.principal_id == PRINCIPAL
        assert record.bound_by == "op"
        assert record.created_at

    def test_bind_same_target_is_idempotent(self) -> None:
        store = _store({(ISSUER, SUBJECT): _row(PRINCIPAL)}, forced_failures=1)
        record, idempotent = store.bind(issuer=ISSUER, subject=SUBJECT, principal_id=PRINCIPAL, bound_by="op2")
        assert idempotent is True
        assert record.principal_id == PRINCIPAL

    def test_bind_conflict_other_target_keeps_existing_row(self) -> None:
        items = {(ISSUER, SUBJECT): _row(OTHER_PRINCIPAL)}
        store = _store(items, forced_failures=1)
        with pytest.raises(BindingConflictError):
            store.bind(issuer=ISSUER, subject=SUBJECT, principal_id=PRINCIPAL, bound_by="op")
        assert items[(ISSUER, SUBJECT)]["principal_id"] == OTHER_PRINCIPAL

    def test_bind_conflict_with_unreadable_row_reports_unavailable(self) -> None:
        store = _store(read_error=RuntimeError("network down"), forced_failures=1)
        with pytest.raises(BindingUnavailableError):
            store.bind(issuer=ISSUER, subject=SUBJECT, principal_id=PRINCIPAL, bound_by="op")

    @pytest.mark.parametrize(
        ("issuer", "subject", "principal"),
        [("", SUBJECT, PRINCIPAL), (ISSUER, "", PRINCIPAL), (ISSUER, SUBJECT, "")],
    )
    def test_bind_rejects_blank_fields(self, issuer: str, subject: str, principal: str) -> None:
        with pytest.raises(BindingValidationError):
            _store().bind(issuer=issuer, subject=subject, principal_id=principal, bound_by="op")

    def test_resolve_hits_strong_read(self) -> None:
        dao = FakeBindingDAO({(ISSUER, SUBJECT): _row(PRINCIPAL)})
        assert BindingStore(dao).resolve(issuer=ISSUER, subject=SUBJECT) == PRINCIPAL
        assert dao.strong_reads == 1

    def test_resolve_missing_row_returns_none(self) -> None:
        assert _store().resolve(issuer=ISSUER, subject=SUBJECT) is None

    def test_resolve_missing_table_is_unavailable(self) -> None:
        store = _store(missing_table=True)
        with pytest.raises(BindingUnavailableError):
            store.resolve(issuer=ISSUER, subject=SUBJECT)

    def test_resolve_read_error_is_unavailable(self) -> None:
        store = _store(read_error=RuntimeError("timeout"))
        with pytest.raises(BindingUnavailableError):
            store.resolve(issuer=ISSUER, subject=SUBJECT)

    @pytest.mark.parametrize(
        "damaged",
        [
            {"PK": ISSUER, "SK": SUBJECT},
            {"PK": ISSUER, "SK": SUBJECT, "principal_id": ""},
            {"PK": ISSUER, "SK": SUBJECT, "principal_id": 42},
        ],
    )
    def test_resolve_damaged_record_is_unavailable(self, damaged: dict[str, object]) -> None:
        store = _store({(ISSUER, SUBJECT): damaged})  # type: ignore[dict-item]
        with pytest.raises(BindingUnavailableError):
            store.resolve(issuer=ISSUER, subject=SUBJECT)

    def test_resolve_rejects_blank_identity(self) -> None:
        with pytest.raises(BindingValidationError):
            _store().resolve(issuer="", subject=SUBJECT)


class TestEnsureBindingTable:
    def test_rejects_authorization_table_collision(self) -> None:
        client = FakeTableClient(existing={"coa-poc-roles"})
        with pytest.raises(BindingValidationError):
            ensure_binding_table(client, "coa-poc-roles", forbidden_names=frozenset({"coa-poc-roles"}))

    def test_rejects_blank_table_name(self) -> None:
        with pytest.raises(BindingValidationError):
            ensure_binding_table(FakeTableClient(), "")

    def test_creates_and_waits_for_active(self) -> None:
        client = FakeTableClient()
        status = ensure_binding_table(client, DEFAULT_BINDING_TABLE)
        assert status == "ACTIVE"
        assert client.created == [DEFAULT_BINDING_TABLE]

    def test_repeats_are_idempotent(self) -> None:
        client = FakeTableClient(existing={DEFAULT_BINDING_TABLE})
        assert ensure_binding_table(client, DEFAULT_BINDING_TABLE) == "ACTIVE"
        assert client.created == []


VALID_ISSUER = IssuerConfig(
    issuer=ISSUER,
    jwks_uri=f"{ISSUER}/protocol/openid-connect/certs",
    clients=("coa-local-web", "coa-local-mcp"),
    audience="coa-local-api",
)


class TestTrustedOidcConfig:
    def test_exact_issuer_lookup(self) -> None:
        config = TrustedOidcConfig(issuers=(VALID_ISSUER,))
        assert config.issuer_config(ISSUER) is VALID_ISSUER
        assert config.issuer_config(ISSUER + "/x") is None
        assert config.client_ids() == frozenset({"coa-local-web", "coa-local-mcp"})

    def test_roundtrip(self) -> None:
        config = TrustedOidcConfig(issuers=(VALID_ISSUER,))
        assert TrustedOidcConfig.from_dict(config.to_dict()) == config

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"issuer": "https://evil.example.com/realms/x"},
            {"jwks_uri": "http://10.0.0.1/certs"},
            {"jwks_uri": f"{ISSUER}/certs?inject=1"},
            {"clients": ()},
            {"clients": ("",)},
            {"audience": ""},
        ],
    )
    def test_issuer_validation_rejects(self, kwargs: dict[str, object]) -> None:
        values: dict[str, object] = {
            "issuer": ISSUER,
            "jwks_uri": f"{ISSUER}/certs",
            "clients": ("c",),
            "audience": "a",
        }
        values.update(kwargs)
        entry = IssuerConfig(
            issuer=str(values["issuer"]),
            jwks_uri=str(values["jwks_uri"]),
            clients=tuple(values["clients"]),  # type: ignore[arg-type]
            audience=str(values["audience"]),
        )
        assert entry.validate(), f"expected validation errors for {kwargs}"

    def test_config_rejects_duplicates_and_blanks(self) -> None:
        errors = TrustedOidcConfig(issuers=(VALID_ISSUER, VALID_ISSUER)).validate()
        assert any("duplicate_issuer" in error for error in errors)
        errors = TrustedOidcConfig(issuers=()).validate()
        assert "issuers_blank" in errors

    def test_load_missing_file(self, tmp_path: Path) -> None:
        with pytest.raises(TrustedConfigError):
            load_trusted_config(tmp_path / "absent.json")

    def test_load_invalid_shape(self, tmp_path: Path) -> None:
        path = tmp_path / "bad.json"
        path.write_text(json.dumps({"version": 99, "issuers": []}), encoding="utf-8")
        with pytest.raises(TrustedConfigError):
            load_trusted_config(path)

    def test_load_rejects_non_loopback(self, tmp_path: Path) -> None:
        path = tmp_path / "remote.json"
        payload = TrustedOidcConfig(
            issuers=(
                IssuerConfig(
                    issuer="https://sso.corp/realms/x", jwks_uri="https://sso.corp/certs", clients=("c",), audience="a"
                ),
            )
        ).to_dict()
        path.write_text(json.dumps(payload), encoding="utf-8")
        with pytest.raises(TrustedConfigError):
            load_trusted_config(path)


class TestOidcCliParser:
    def test_init_is_distinct_from_authorization_init(self) -> None:
        args = build_parser().parse_args(["oidc", "init"])
        assert args.command == "oidc"
        assert args.oidc_command == "init"
        legacy = build_parser().parse_args(["init"])
        assert legacy.command == "init"

    def test_bind_arguments(self) -> None:
        args = build_parser().parse_args(
            [
                "oidc",
                "bind",
                "--issuer",
                ISSUER,
                "--subject",
                SUBJECT,
                "--user-id",
                PRINCIPAL,
                "--operator",
                "op",
                "--oidc-config",
                "trust.json",
            ]
        )
        assert args.command == "oidc"
        assert args.oidc_command == "bind"
        assert args.subject == SUBJECT
        assert args.user_id == PRINCIPAL
        assert args.operator == "op"
        assert args.oidc_config == "trust.json"
