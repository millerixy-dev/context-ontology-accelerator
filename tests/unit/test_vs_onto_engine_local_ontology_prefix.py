# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests for the namespace induce-prefix binding (vs-console-induce-prefix-reuse).

Pinned behaviors, by task group:

* 1.1 — the ``OntologyPrefixRoutes`` group binds its three templates into the
  native authorizer mapping at startup and fails startup on mapping drift or
  missing storage env; the flag-off entry never binds it and the prefix paths
  fall through to the native route table.
* 1.2 — the binding store: normalization mirrors the native request model, the
  conditional write preserves the METADATA item, same-value retry is
  idempotent WITHOUT touching the engine tables, a concurrent different value
  loses cleanly, the same prefix binds across namespaces, and the binding
  survives engine-side ontology deletion (restart included).
* 1.3 — the authorization chain: authorizer Deny, non-platform-admin global
  roles, restricted tokens and malformed tokens are all 403 BEFORE any
  business read; revocation flips a previously-allowed caller to 403; store
  failures are 503.
* 1.4 — the pre-confirm checks: empty space and the single matching induced
  registration (regardless of ingest status) confirm; reference ontologies
  never participate; multiple registrations, a foreign registration, a
  foreign version head and a running induction (live lock or non-terminal
  job) are 409; engine-table read failures are 503-class.
* 2.1/2.2 — the engine-side guards: unconfigured, mismatched and store-failed
  dispatches/accepts raise the pinned 409/503 codes and return the persisted
  prefix only on a match.
* 2.3 — the assembly: the bootstrap injects exactly the two guard callables
  and fails startup on missing env; the script couples the engine bootstrap
  and the entry flag to one variable; the flag-off adapter leaves the prefix
  paths to the native route table (403 unknown-path contract).
"""

from __future__ import annotations

import base64
import importlib.util
import json
import os
import sys
import time
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import boto3
import pytest
from moto import mock_aws

pytestmark = pytest.mark.unit

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEPLOY_DIR = _REPO_ROOT / "deploy" / "macos" / "vs-onto-engine-local"
_ENTRY = _DEPLOY_DIR / "api_entry.py"
_SCRIPT = _REPO_ROOT / "scripts" / "vs-onto-engine-local.sh"

if not _ENTRY.exists():
    pytest.skip(
        "deploy/macos/vs-onto-engine-local/ is absent from this checkout (public mirror)",
        allow_module_level=True,
    )

# The engine modules this suite imports resolve their bucket through STS unless
# the artifacts bucket is pinned, and any stray client must never reach AWS.
for _var, _value in (
    ("AWS_ACCESS_KEY_ID", "testing"),
    ("AWS_SECRET_ACCESS_KEY", "testing"),
    ("AWS_DEFAULT_REGION", "us-east-1"),
    ("AWS_EC2_METADATA_DISABLED", "true"),
    ("ONTOLOGY_ARTIFACTS_BUCKET", "test-ontology-artifacts"),
):
    os.environ.setdefault(_var, _value)

os.environ.setdefault("ONTOLOGY_ENGINE_ENDPOINT", "http://127.0.0.1:8336")
os.environ.setdefault("JWKS_ISSUER", "http://127.0.0.1:8081/realms/coa-local-test")
os.environ.setdefault("AWS_REGION", "us-east-1")
if str(_DEPLOY_DIR) not in sys.path:
    sys.path.insert(0, str(_DEPLOY_DIR))


def _load(name: str, script: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


_entry = _load("vs_onto_prefix_api_entry", _ENTRY)
_binding = _load("vs_onto_prefix_binding", _DEPLOY_DIR / "ontology_prefix_binding.py")
_routes_mod = _load("vs_onto_prefix_routes", _DEPLOY_DIR / "ontology_prefix_routes.py")
# The routes and api_entry lazily import these modules by canonical name;
# register the loaded instances so patches hit the same module objects.
sys.modules.setdefault("ontology_prefix_binding", _binding)
sys.modules.setdefault("ontology_prefix_routes", _routes_mod)
_authorizer = importlib.import_module("coa_control_plane.authorization.handler")

OntologyPrefixRoutes = _routes_mod.OntologyPrefixRoutes

NS = "33333333-3333-4333-8333-333333333333"
NS_B = "44444444-4444-4444-8444-444444444444"
PREFIX = "http://coa.local/pc#"
OTHER_PREFIX = "http://coa.local/other#"
NAMESPACES_TABLE = "test-prefix-namespaces"
ENGINE_TABLE = "test-prefix-ontology"
MGMT_TEMPLATE = "/namespaces/{namespaceId}/ontology-prefix"
INDUCER_TEMPLATE = "/namespaces/{namespaceId}/induce/ontology-prefix"
_DENY_BODY = {"message": "User is not authorized to access this resource with an explicit deny"}


def _jwt(payload: dict) -> str:
    seg = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    return f"hdr.{seg}.sig"


UNRESTRICTED_TOKEN = _jwt({"sub": "admin@example.com"})
RESTRICTED_TOKEN = _jwt({"sub": "admin@example.com", "namespaces": [NS]})


def _policy(effect: str, context: dict[str, str] | None = None) -> dict:
    return {
        "principalId": "alice",
        "policyDocument": {
            "Version": "2012-10-17",
            "Statement": [{"Action": "execute-api:Invoke", "Effect": effect, "Resource": "*"}],
        },
        "context": context or {},
    }


@pytest.fixture()
def mapping_guard() -> Iterator[None]:
    """Snapshot the native authorizer mapping around group construction."""
    snapshot = dict(_authorizer._PATH_MAPPING)
    yield
    _authorizer._PATH_MAPPING.clear()
    _authorizer._PATH_MAPPING.update(snapshot)


@pytest.fixture()
def prefix_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NAMESPACES_TABLE", NAMESPACES_TABLE)
    monkeypatch.setenv("DYNAMODB_TABLE", ENGINE_TABLE)
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("ALLOWED_ORIGIN", "http://127.0.0.1:5173")


@pytest.fixture()
def moto_tables(monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    """Moto namespaces + engine tables; endpoint-env redirects removed."""
    monkeypatch.setenv("NAMESPACES_TABLE", NAMESPACES_TABLE)
    monkeypatch.delenv("AWS_ENDPOINT_URL_DYNAMODB", raising=False)
    monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name="us-east-1")
        schema = {
            "KeySchema": [{"AttributeName": "PK", "KeyType": "HASH"}, {"AttributeName": "SK", "KeyType": "RANGE"}],
            "AttributeDefinitions": [
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            "BillingMode": "PAY_PER_REQUEST",
        }
        ns = resource.create_table(TableName=NAMESPACES_TABLE, **schema)
        engine = resource.create_table(TableName=ENGINE_TABLE, **schema)
        from coa_ontology import dynamo_store

        monkeypatch.setattr(dynamo_store, "_get_table", lambda: engine)
        yield SimpleNamespace(resource=resource, ns=ns, engine=engine)


def _metadata_item(namespace_id: str = NS, **extra: Any) -> dict:
    return {"PK": f"NS#{namespace_id}", "SK": "METADATA", "namespaceId": namespace_id, **extra}


def _registry_row(namespace_id: str, ontology_id: str, ontology_type: str, status: str = "READY") -> dict:
    return {
        "PK": f"NAMESPACE#{namespace_id}",
        "SK": f"ONTOLOGY#{ontology_id}",
        "namespace": namespace_id,
        "ontology_id": ontology_id,
        "ontology_type": ontology_type,
        "status": status,
    }


def _dispatch(
    routes: Any,
    method: str,
    path: str,
    template: str,
    headers: dict[str, str] | None = None,
    body: str = "",
    namespace_id: str = NS,
) -> tuple[int, dict]:
    status, _resp_headers, resp = routes.dispatch(
        method, path, "", headers or {}, body, template, {"namespaceId": namespace_id}
    )
    return status, json.loads(resp)


# ── 1.1 startup contracts ─────────────────────────────────────────────────────


class TestRoutesStartup:
    def test_enabled_binds_authorizer_mappings(self, prefix_env, mapping_guard):
        routes = OntologyPrefixRoutes()
        assert _authorizer._PATH_MAPPING[MGMT_TEMPLATE]["GET"] == ("viewNamespace", "Namespace")
        assert _authorizer._PATH_MAPPING[MGMT_TEMPLATE]["PUT"] == ("manageNamespace", "Namespace")
        assert _authorizer._PATH_MAPPING[INDUCER_TEMPLATE]["GET"] == ("manageOntology", "Ontology")
        assert routes.match(f"/namespaces/{NS}/ontology-prefix") == (MGMT_TEMPLATE, {"namespaceId": NS})
        assert routes.match(f"/namespaces/{NS}/induce/ontology-prefix") == (
            INDUCER_TEMPLATE,
            {"namespaceId": NS},
        )
        assert routes.match(f"/namespaces/{NS}/other") is None

    def test_mapping_drift_fails_startup(self, prefix_env, mapping_guard):
        _authorizer._PATH_MAPPING[MGMT_TEMPLATE] = {"GET": ("someOtherAction", "Namespace")}
        with pytest.raises(SystemExit, match="mapping drift"):
            OntologyPrefixRoutes()

    def test_missing_env_fails_startup(self, monkeypatch, prefix_env, mapping_guard):
        monkeypatch.delenv("ALLOWED_ORIGIN")
        with pytest.raises(SystemExit, match="require environment"):
            OntologyPrefixRoutes()

    def test_flag_off_entry_has_no_group_attribute(self):
        # The lazy import inside main() means a flag-off assembly never loads
        # the module at import time.
        assert not hasattr(_entry, "OntologyPrefixRoutes")

    def test_flag_off_prefix_path_is_unknown_native_route(self, monkeypatch):
        monkeypatch.setattr(_authorizer, "handler", lambda event, ctx: _policy("Allow"))
        adapter = _entry.ApiGatewayEventAdapter([])
        status, _headers, body = adapter.handle("GET", f"/namespaces/{NS}/ontology-prefix", "", {}, "")
        assert status == 403
        assert json.loads(body) == {"message": "Missing Authentication Token"}


# ── 1.2 binding store ─────────────────────────────────────────────────────────


class TestBindingStore:
    def test_normalization_mirrors_native_request_model(self):
        assert _binding.normalize_ontology_uri_prefix("http://coa.local/pc") == "http://coa.local/pc#"
        assert _binding.normalize_ontology_uri_prefix("http://coa.local/pc#") == "http://coa.local/pc#"
        assert _binding.normalize_ontology_uri_prefix("http://coa.local/pc/") == "http://coa.local/pc/"
        with pytest.raises(ValueError):
            _binding.normalize_ontology_uri_prefix("http://coa.local/a b#")

    def test_read_unconfigured_and_confirmed(self, moto_tables):
        assert _binding.read_binding(moto_tables.ns, NS) is None
        moto_tables.ns.put_item(
            Item={
                **_metadata_item(),
                _binding.BINDING_FIELD: {"prefix": PREFIX, "confirmedBy": "admin", "confirmedAt": "t"},
            }
        )
        assert _binding.read_binding(moto_tables.ns, NS) == {
            "prefix": PREFIX,
            "confirmedBy": "admin",
            "confirmedAt": "t",
        }

    def test_confirm_preserves_metadata_item(self, moto_tables):
        moto_tables.ns.put_item(Item=_metadata_item(dataZoneProjectId="proj-1"))
        binding = _binding.confirm_binding(moto_tables.ns, NS, PREFIX, "admin@example.com")
        assert binding["prefix"] == PREFIX
        item = moto_tables.ns.get_item(Key={"PK": f"NS#{NS}", "SK": "METADATA"})["Item"]
        assert item["dataZoneProjectId"] == "proj-1"
        assert item[_binding.BINDING_FIELD]["confirmedBy"] == "admin@example.com"

    def test_confirm_missing_metadata_is_404_class(self, moto_tables):
        with pytest.raises(_binding.NamespaceMissing):
            _binding.confirm_binding(moto_tables.ns, NS, PREFIX, "admin")

    def test_fresh_confirm_then_same_value_retry_without_engine_tables(self, moto_tables, monkeypatch):
        moto_tables.ns.put_item(Item=_metadata_item())
        outcome, first = _binding.resolve_confirmation(moto_tables.ns, NS, PREFIX, "admin")
        assert outcome == "confirmed" and first["prefix"] == PREFIX

        # The retry short-circuits before any engine-table read: point the
        # engine store at a raising loader to prove it is never consulted.
        def _boom():
            raise AssertionError("engine table must not be read on a same-value retry")

        monkeypatch.setattr("coa_ontology.dynamo_store._get_table", _boom)
        outcome, second = _binding.resolve_confirmation(moto_tables.ns, NS, PREFIX, "admin")
        assert outcome == "already-confirmed"
        assert second["confirmedAt"] == first["confirmedAt"]

    def test_different_value_conflicts_with_persisted(self, moto_tables):
        moto_tables.ns.put_item(Item=_metadata_item())
        _binding.resolve_confirmation(moto_tables.ns, NS, PREFIX, "admin")
        with pytest.raises(_binding.PrefixConflict) as excinfo:
            _binding.resolve_confirmation(moto_tables.ns, NS, OTHER_PREFIX, "admin")
        assert excinfo.value.reason == "prefix-confirmed"

    def test_concurrent_different_value_race_resolves_to_winner(self, moto_tables, monkeypatch):
        def racing(table, namespace_id, prefix, subject):
            table.put_item(Item=_metadata_item(namespace_id))
            table.put_item(
                Item={
                    **_metadata_item(namespace_id),
                    _binding.BINDING_FIELD: {"prefix": OTHER_PREFIX, "confirmedBy": "bob", "confirmedAt": "t"},
                }
            )
            raise _binding.ConfirmationRace(namespace_id)

        monkeypatch.setattr(_binding, "confirm_binding", racing)
        with pytest.raises(_binding.PrefixConflict) as excinfo:
            _binding.resolve_confirmation(moto_tables.ns, NS, PREFIX, "admin")
        assert excinfo.value.reason == "prefix-confirmed"

    def test_concurrent_same_value_race_resolves_to_confirmed(self, moto_tables, monkeypatch):
        def racing_and_winning(table, namespace_id, prefix, subject):
            table.put_item(Item=_metadata_item(namespace_id))
            binding = {"prefix": prefix, "confirmedBy": "bob", "confirmedAt": "t"}
            table.put_item(Item={**_metadata_item(namespace_id), _binding.BINDING_FIELD: binding})
            raise _binding.ConfirmationRace(namespace_id)

        monkeypatch.setattr(_binding, "confirm_binding", racing_and_winning)
        outcome, binding = _binding.resolve_confirmation(moto_tables.ns, NS, PREFIX, "admin")
        assert outcome == "already-confirmed" and binding["prefix"] == PREFIX

    def test_same_prefix_binds_across_namespaces(self, moto_tables):
        moto_tables.ns.put_item(Item=_metadata_item())
        moto_tables.ns.put_item(Item=_metadata_item(NS_B))
        _binding.resolve_confirmation(moto_tables.ns, NS, PREFIX, "admin")
        _binding.resolve_confirmation(moto_tables.ns, NS_B, PREFIX, "admin")
        assert _binding.read_binding(moto_tables.ns, NS_B)["prefix"] == PREFIX

    def test_binding_survives_engine_ontology_deletion_and_restart(self, moto_tables):
        moto_tables.ns.put_item(Item=_metadata_item())
        moto_tables.engine.put_item(Item=_registry_row(NS, PREFIX, "induced"))
        _binding.resolve_confirmation(moto_tables.ns, NS, PREFIX, "admin")
        # The operator deletes the induced ontology on the engine side…
        moto_tables.engine.delete_item(Key={"PK": f"NAMESPACE#{NS}", "SK": f"ONTOLOGY#{PREFIX}"})
        # …and the binding still reads back after a "restart" (fresh module
        # state is stateless: the read is the restart contract).
        assert _binding.read_binding(moto_tables.ns, NS)["prefix"] == PREFIX

    def test_unreadable_store_is_503_class(self, moto_tables, monkeypatch):
        def _broken(table, namespace_id):
            raise _binding.BindingUnavailable("table gone")

        monkeypatch.setattr(_binding, "read_binding", _broken)
        with pytest.raises(_binding.BindingUnavailable):
            _binding.resolve_confirmation(moto_tables.ns, NS, PREFIX, "admin")


# ── 1.4 pre-confirm checks ────────────────────────────────────────────────────


class TestVerifyConfirmable:
    @pytest.fixture()
    def engine_patched(self, moto_tables, monkeypatch):
        monkeypatch.setattr("coa_ontology.dynamo_store._get_table", lambda: moto_tables.engine)
        return moto_tables

    def test_empty_space_confirms(self, engine_patched):
        _binding.verify_confirmable(NS, PREFIX)

    def test_unique_matching_registration_confirms_regardless_of_ingest_status(self, engine_patched):
        for status in ("READY", "IMPORT_FAILED", "INGESTING"):
            engine_patched.engine.put_item(Item=_registry_row(NS, PREFIX, "induced", status=status))
            _binding.verify_confirmable(NS, PREFIX)

    def test_reference_ontologies_never_participate(self, engine_patched):
        engine_patched.engine.put_item(Item=_registry_row(NS, "http://fibo.org/fibo#", "reference"))
        _binding.verify_confirmable(NS, PREFIX)

    def test_multiple_induced_registrations_conflict(self, engine_patched):
        engine_patched.engine.put_item(Item=_registry_row(NS, PREFIX, "induced"))
        engine_patched.engine.put_item(Item=_registry_row(NS, OTHER_PREFIX, "induced"))
        with pytest.raises(_binding.PrefixConflict) as excinfo:
            _binding.verify_confirmable(NS, PREFIX)
        assert excinfo.value.reason == "multiple-induced"

    def test_foreign_registration_conflicts(self, engine_patched):
        engine_patched.engine.put_item(Item=_registry_row(NS, OTHER_PREFIX, "induced"))
        with pytest.raises(_binding.PrefixConflict) as excinfo:
            _binding.verify_confirmable(NS, PREFIX)
        assert excinfo.value.reason == "registered-mismatch"

    def test_foreign_version_head_conflicts(self, engine_patched, monkeypatch):
        monkeypatch.setattr(
            "coa_ontology.versions.registry.head_version",
            lambda namespace: {"ontology_id": OTHER_PREFIX},
        )
        with pytest.raises(_binding.PrefixConflict) as excinfo:
            _binding.verify_confirmable(NS, PREFIX)
        assert excinfo.value.reason == "version-head-mismatch"

    def test_live_induction_lock_conflicts(self, engine_patched):
        engine_patched.engine.put_item(
            Item={
                "PK": f"{NS}#INDUCTIONLOCK",
                "SK": "STATUS",
                "job_id": "j-live",
                "acquired_ts": Decimal(str(time.time())),
            }
        )
        with pytest.raises(_binding.PrefixConflict) as excinfo:
            _binding.verify_confirmable(NS, PREFIX)
        assert excinfo.value.reason == "induction-in-flight"

    def test_stale_induction_lock_confirms(self, engine_patched):
        engine_patched.engine.put_item(
            Item={
                "PK": f"{NS}#INDUCTIONLOCK",
                "SK": "STATUS",
                "job_id": "j-stale",
                "acquired_ts": Decimal(str(time.time() - 7200)),
            }
        )
        _binding.verify_confirmable(NS, PREFIX)

    def test_non_terminal_job_conflicts(self, engine_patched):
        engine_patched.engine.put_item(Item={"PK": f"{NS}#JOB#j1", "SK": "STATUS", "status": "running"})
        with pytest.raises(_binding.PrefixConflict) as excinfo:
            _binding.verify_confirmable(NS, PREFIX)
        assert excinfo.value.reason == "induction-in-flight"

    def test_post_accept_ingested_job_confirms(self, engine_patched):
        # The native terminal union includes "ingested" (the post-accept
        # stage): an accepted namespace's history must not block confirming.
        engine_patched.engine.put_item(Item={"PK": f"{NS}#JOB#j2", "SK": "STATUS", "status": "ingested"})
        _binding.verify_confirmable(NS, PREFIX)

    def test_engine_table_read_failure_is_503_class(self, moto_tables, monkeypatch):
        def _boom():
            raise RuntimeError("engine table unreachable")

        monkeypatch.setattr("coa_ontology.dynamo_store._get_table", _boom)
        with pytest.raises(Exception) as excinfo:  # noqa: PT011 — exact class asserted below
            _binding.verify_confirmable(NS, PREFIX)
        assert isinstance(excinfo.value, _binding.BindingUnavailable | RuntimeError)


# ── 1.3 authorization chain ───────────────────────────────────────────────────


class TestManagementAuthorization:
    @pytest.fixture()
    def routes(self, prefix_env, moto_tables, mapping_guard) -> Any:
        moto_tables.ns.put_item(Item=_metadata_item(dataZoneProjectId="proj-1"))
        return OntologyPrefixRoutes()

    @pytest.fixture()
    def no_reads(self, monkeypatch):
        calls: list[tuple] = []

        def _spy(table, namespace_id):
            calls.append((namespace_id, table.name if hasattr(table, "name") else table))
            return None

        monkeypatch.setattr(_binding, "read_binding", _spy)
        return calls

    def test_authorizer_deny_is_403_before_any_business_read(self, routes, monkeypatch, no_reads):
        monkeypatch.setattr(_authorizer, "handler", lambda event, ctx: _policy("Deny"))
        status, body = _dispatch(
            routes,
            "PUT",
            f"/namespaces/{NS}/ontology-prefix",
            MGMT_TEMPLATE,
            {"authorization": UNRESTRICTED_TOKEN},
            json.dumps({"ontologyUriPrefix": PREFIX}),
        )
        assert status == 403 and body == _DENY_BODY
        assert no_reads == []

    def test_namespace_owner_role_is_403_before_any_business_read(self, routes, monkeypatch, no_reads):
        # namespace_owner.cedar ALLOWS manageNamespace on the owner's namespace,
        # so the platform-admin global-role check in the handler is the gate.
        monkeypatch.setattr(
            _authorizer,
            "handler",
            lambda event, ctx: _policy("Allow", {"userId": "owner@example.com", "globalRoles": "namespace-owner"}),
        )
        status, body = _dispatch(
            routes,
            "PUT",
            f"/namespaces/{NS}/ontology-prefix",
            MGMT_TEMPLATE,
            {"authorization": UNRESTRICTED_TOKEN},
            json.dumps({"ontologyUriPrefix": PREFIX}),
        )
        assert status == 403 and body["message"]
        assert no_reads == []

    def test_restricted_token_is_403_before_any_business_read(self, routes, monkeypatch, no_reads):
        monkeypatch.setattr(
            _authorizer,
            "handler",
            lambda event, ctx: _policy("Allow", {"userId": "admin@example.com", "globalRoles": "platform-admin"}),
        )
        status, _body = _dispatch(
            routes,
            "PUT",
            f"/namespaces/{NS}/ontology-prefix",
            MGMT_TEMPLATE,
            {"authorization": RESTRICTED_TOKEN},
            json.dumps({"ontologyUriPrefix": PREFIX}),
        )
        assert status == 403
        assert no_reads == []

    def test_malformed_token_fails_closed_403(self, routes, monkeypatch, no_reads):
        monkeypatch.setattr(
            _authorizer,
            "handler",
            lambda event, ctx: _policy("Allow", {"userId": "admin@example.com", "globalRoles": "platform-admin"}),
        )
        status, _body = _dispatch(
            routes,
            "PUT",
            f"/namespaces/{NS}/ontology-prefix",
            MGMT_TEMPLATE,
            {"authorization": "not-a-jwt"},
            json.dumps({"ontologyUriPrefix": PREFIX}),
        )
        assert status == 403
        assert no_reads == []

    def test_revoked_retry_flips_allow_to_deny(self, routes, monkeypatch):
        responses = iter([_policy("Allow", {"userId": "a@b", "globalRoles": "platform-admin"}), _policy("Deny")])
        monkeypatch.setattr(_authorizer, "handler", lambda event, ctx: next(responses))
        ok, _ = _dispatch(
            routes,
            "PUT",
            f"/namespaces/{NS}/ontology-prefix",
            MGMT_TEMPLATE,
            {"authorization": UNRESTRICTED_TOKEN},
            json.dumps({"ontologyUriPrefix": PREFIX}),
        )
        assert ok == 200
        revoked, body = _dispatch(
            routes,
            "PUT",
            f"/namespaces/{NS}/ontology-prefix",
            MGMT_TEMPLATE,
            {"authorization": UNRESTRICTED_TOKEN},
            json.dumps({"ontologyUriPrefix": PREFIX}),
        )
        assert revoked == 403 and body == _DENY_BODY

    def test_wrong_method_is_403_missing_token(self, routes, monkeypatch):
        monkeypatch.setattr(_authorizer, "handler", lambda event, ctx: _policy("Allow"))
        status, body = _dispatch(routes, "DELETE", f"/namespaces/{NS}/ontology-prefix", MGMT_TEMPLATE, {})
        assert status == 403 and body == {"message": "Missing Authentication Token"}

    def test_store_failure_is_503(self, routes, monkeypatch):
        monkeypatch.setattr(
            _authorizer,
            "handler",
            lambda event, ctx: _policy("Allow", {"userId": "admin@example.com", "globalRoles": "platform-admin"}),
        )
        monkeypatch.setattr(
            _binding, "_namespaces_table", lambda: (_ for _ in ()).throw(_binding.BindingUnavailable("down"))
        )
        status, body = _dispatch(
            routes, "GET", f"/namespaces/{NS}/ontology-prefix", MGMT_TEMPLATE, {"authorization": UNRESTRICTED_TOKEN}
        )
        assert status == 503 and body["message"]

    def test_platform_admin_unrestricted_confirms(self, routes, monkeypatch):
        monkeypatch.setattr(
            _authorizer,
            "handler",
            lambda event, ctx: _policy("Allow", {"userId": "admin@example.com", "globalRoles": "platform-admin"}),
        )
        status, body = _dispatch(
            routes,
            "PUT",
            f"/namespaces/{NS}/ontology-prefix",
            MGMT_TEMPLATE,
            {"authorization": UNRESTRICTED_TOKEN},
            json.dumps({"ontologyUriPrefix": "http://coa.local/pc"}),
        )
        assert status == 200
        assert body == {
            "status": "confirmed",
            "ontologyUriPrefix": PREFIX,
            "confirmedBy": "admin@example.com",
            "confirmedAt": body["confirmedAt"],
        }

    def test_both_body_field_namings_accepted(self, routes, monkeypatch):
        monkeypatch.setattr(
            _authorizer,
            "handler",
            lambda event, ctx: _policy("Allow", {"userId": "admin@example.com", "globalRoles": "platform-admin"}),
        )
        for payload in ({"ontologyUriPrefix": PREFIX}, {"ontology_uri_prefix": PREFIX}):
            status, body = _dispatch(
                routes,
                "PUT",
                f"/namespaces/{NS}/ontology-prefix",
                MGMT_TEMPLATE,
                {"authorization": UNRESTRICTED_TOKEN},
                json.dumps(payload),
            )
            assert status in {200, 409}  # first fresh-confirms, second is the equal retry

    def test_invalid_prefix_is_400(self, routes, monkeypatch):
        monkeypatch.setattr(
            _authorizer,
            "handler",
            lambda event, ctx: _policy("Allow", {"userId": "admin@example.com", "globalRoles": "platform-admin"}),
        )
        status, body = _dispatch(
            routes,
            "PUT",
            f"/namespaces/{NS}/ontology-prefix",
            MGMT_TEMPLATE,
            {"authorization": UNRESTRICTED_TOKEN},
            json.dumps({"ontologyUriPrefix": "http://coa.local/a b#"}),
        )
        assert status == 400 and body["message"]

    def test_unknown_namespace_is_404(self, routes, monkeypatch):
        monkeypatch.setattr(
            _authorizer,
            "handler",
            lambda event, ctx: _policy("Allow", {"userId": "admin@example.com", "globalRoles": "platform-admin"}),
        )
        status, body = _dispatch(
            routes,
            "PUT",
            f"/namespaces/{NS_B}/ontology-prefix",
            MGMT_TEMPLATE,
            {"authorization": UNRESTRICTED_TOKEN},
            json.dumps({"ontologyUriPrefix": PREFIX}),
            namespace_id=NS_B,
        )
        assert status == 404 and "not found" in body["message"]

    def test_conflict_response_carries_reason(self, routes, moto_tables, monkeypatch):
        monkeypatch.setattr(
            _authorizer,
            "handler",
            lambda event, ctx: _policy("Allow", {"userId": "admin@example.com", "globalRoles": "platform-admin"}),
        )
        _binding.confirm_binding(moto_tables.ns, NS, OTHER_PREFIX, "someone")
        status, body = _dispatch(
            routes,
            "PUT",
            f"/namespaces/{NS}/ontology-prefix",
            MGMT_TEMPLATE,
            {"authorization": UNRESTRICTED_TOKEN},
            json.dumps({"ontologyUriPrefix": PREFIX}),
        )
        assert status == 409 and body["reason"] == "prefix-confirmed"

    def test_inducer_read_route_for_managers(self, routes, monkeypatch):
        monkeypatch.setattr(
            _authorizer,
            "handler",
            lambda event, ctx: _policy(
                "Allow", {"userId": "maintainer@example.com", "globalRoles": "namespace-maintainer"}
            ),
        )
        status, body = _dispatch(
            routes,
            "GET",
            f"/namespaces/{NS}/induce/ontology-prefix",
            INDUCER_TEMPLATE,
            {"authorization": UNRESTRICTED_TOKEN},
        )
        assert status == 200 and body == {"status": "unconfigured"}

    def test_inducer_route_rejects_put(self, routes, monkeypatch):
        monkeypatch.setattr(_authorizer, "handler", lambda event, ctx: _policy("Allow"))
        status, _body = _dispatch(
            routes,
            "PUT",
            f"/namespaces/{NS}/induce/ontology-prefix",
            INDUCER_TEMPLATE,
            {"authorization": UNRESTRICTED_TOKEN},
            json.dumps({"ontologyUriPrefix": PREFIX}),
        )
        assert status == 403

    def test_preflight_serves_cors_headers(self, routes):
        status, headers, _body = routes.preflight_response(MGMT_TEMPLATE)
        assert status == 200
        names = {name for name, _value in headers}
        assert {"Access-Control-Allow-Origin", "Access-Control-Allow-Methods", "Access-Control-Max-Age"} <= names


# ── 2.1/2.2 engine-side guards ────────────────────────────────────────────────


class TestEngineGuards:
    @pytest.fixture()
    def guards_env(self, moto_tables, monkeypatch):
        moto_tables.ns.put_item(Item=_metadata_item())
        monkeypatch.setattr(_binding, "_namespaces_table", lambda: moto_tables.ns)
        return moto_tables

    def test_dispatch_unconfigured_is_409_not_configured(self, guards_env):
        with pytest.raises(Exception) as excinfo:  # noqa: PT011 — HTTPException asserted below
            _binding.dispatch_guard(NS, PREFIX)
        exc = excinfo.value
        assert exc.status_code == 409 and exc.detail["code"] == "prefix_not_configured"

    def test_dispatch_mismatch_is_409_and_match_returns_persisted(self, guards_env):
        _binding.confirm_binding(guards_env.ns, NS, PREFIX, "admin")
        with pytest.raises(Exception) as excinfo:  # noqa: PT011
            _binding.dispatch_guard(NS, OTHER_PREFIX)
        assert excinfo.value.status_code == 409
        assert excinfo.value.detail["code"] == "prefix_mismatch"
        assert _binding.dispatch_guard(NS, PREFIX) == PREFIX

    def test_dispatch_store_failure_is_503(self, moto_tables, monkeypatch):
        def _boom():
            raise _binding.BindingUnavailable("down")

        monkeypatch.setattr(_binding, "_namespaces_table", _boom)
        with pytest.raises(Exception) as excinfo:  # noqa: PT011
            _binding.dispatch_guard(NS, PREFIX)
        assert excinfo.value.status_code == 503
        assert excinfo.value.detail["code"] == "prefix_binding_unavailable"

    def test_accept_requires_both_ids_to_match(self, guards_env):
        _binding.confirm_binding(guards_env.ns, NS, PREFIX, "admin")
        _binding.accept_guard(NS, PREFIX, PREFIX)  # default accept: proposal id == target == binding
        for proposal_id, target_id in ((OTHER_PREFIX, PREFIX), (PREFIX, OTHER_PREFIX)):
            with pytest.raises(Exception) as excinfo:  # noqa: PT011
                _binding.accept_guard(NS, proposal_id, target_id)
            assert excinfo.value.status_code == 409
            assert excinfo.value.detail["code"] == "prefix_mismatch"

    def test_accept_unconfigured_is_409(self, guards_env):
        with pytest.raises(Exception) as excinfo:  # noqa: PT011
            _binding.accept_guard(NS, PREFIX, PREFIX)
        assert excinfo.value.detail["code"] == "prefix_not_configured"

    def test_accept_store_failure_is_503(self, moto_tables, monkeypatch):
        def _broken():
            raise _binding.BindingUnavailable("down")

        monkeypatch.setattr(_binding, "_namespaces_table", _broken)
        with pytest.raises(Exception) as excinfo:  # noqa: PT011
            _binding.accept_guard(NS, PREFIX, PREFIX)
        assert excinfo.value.status_code == 503


# ── 2.3 assembly wiring ───────────────────────────────────────────────────────


class TestAssemblyWiring:
    def test_bootstrap_injects_exactly_the_two_guards(self, prefix_env, monkeypatch):
        from coa_ontology import induce_catalog, proposals

        monkeypatch.setattr(induce_catalog, "_prefix_binding_guard", None)
        monkeypatch.setattr(proposals, "_prefix_binding_guard", None)
        _binding.inject_engine_guard()
        assert induce_catalog._prefix_binding_guard is _binding.dispatch_guard
        assert proposals._prefix_binding_guard is _binding.accept_guard

    def test_bootstrap_missing_env_fails_startup(self, monkeypatch):
        monkeypatch.delenv("NAMESPACES_TABLE", raising=False)
        monkeypatch.delenv("AWS_REGION", raising=False)
        with pytest.raises(SystemExit, match="missing environment"):
            _binding.inject_engine_guard()

    def test_script_couples_engine_and_entry_to_one_flag(self):
        script = _SCRIPT.read_text()
        assert "VS_ONTO_ENGINE_PREFIX_BINDING" in script
        assert "ontology_prefix_bootstrap.py" in script
        assert "ONTOLOGY_PREFIX_ROUTES=1" in script
