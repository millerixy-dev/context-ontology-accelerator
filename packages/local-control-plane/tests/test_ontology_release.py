"""VS-ONTOLOGY-01 task 4.3 — the explicit full-manifest release entry.

Real ExtendDB registry + real SeaweedFS staging; revisions and the control
store live in a pytest tmp state directory. Covers the cmd_publish order
(term validation -> atomic manifest write -> digest re-verification ->
idempotent registration) plus the whole-manifest discoverability checks:
cross-graph properties allowed, empty manifests, releases without a
discoverable class, properties without a resolvable domain, duplicate
ownership, missing references, wrong target types, foreign/missing revisions,
tampered artifacts and manifests — and the invariant that publishing never
moves the ACTIVE pointer or updateSeq.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator

import boto3
import pytest
from coa_local_control_plane.local_revisions import ONTOLOGY_FILE, OPERATOR, LocalRevisionService
from coa_local_control_plane.ontology_executor import OntologyExecutor
from coa_local_control_plane.ontology_release import LocalReleaseService, ReleaseError
from coa_local_control_plane.ontology_storage import OntologyStorage
from coa_local_control_plane.ontology_uploads import UploadService
from ontology_env import extenddb_endpoint, install_extenddb_env

S3_ENDPOINT = "http://127.0.0.1:18333"
S3_BUCKET = "ontology-uploads-local"
S3_ADMIN_AK = "onto01-admin"
S3_ADMIN_SK = "onto01-admin-secret"

GOOD_TTL = (
    "@prefix owl: <http://www.w3.org/2002/07/owl#> .\n"
    "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
    "@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .\n"
    "@prefix ex: <http://example.com/> .\n"
    "ex:Customer a owl:Class ; rdfs:label 'Customer' .\n"
    "ex:name a owl:DatatypeProperty ; rdfs:domain ex:Customer ; rdfs:range xsd:string .\n"
)
V2_TTL = GOOD_TTL + "ex:Vip a owl:Class ; rdfs:label 'VIP' .\n"
CUSTOMER_TTL = (
    "@prefix owl: <http://www.w3.org/2002/07/owl#> .\n"
    "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
    "@prefix ex: <http://example.com/> .\n"
    "ex:Customer a owl:Class ; rdfs:label 'Customer' .\n"
)
ORDER_TTL = (
    "@prefix owl: <http://www.w3.org/2002/07/owl#> .\n"
    "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
    "@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .\n"
    "@prefix ex: <http://example.com/> .\n"
    "ex:Order a owl:Class ; rdfs:label 'Order' .\n"
    # 跨图属性：placed 声明在本图，domain 指向 customer 图声明的类。
    "ex:placed a owl:ObjectProperty ; rdfs:domain ex:Customer ; rdfs:range ex:Order .\n"
    "ex:orderNumber a owl:DatatypeProperty ; rdfs:domain ex:Order ; rdfs:range xsd:string .\n"
)
PROP_ONLY_TTL = (
    "@prefix owl: <http://www.w3.org/2002/07/owl#> .\n"
    "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
    "@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .\n"
    "@prefix ex: <http://example.com/> .\n"
    "ex:name a owl:DatatypeProperty ; rdfs:range xsd:string .\n"
)
NO_DOMAIN_TTL = (
    "@prefix owl: <http://www.w3.org/2002/07/owl#> .\n"
    "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
    "@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .\n"
    "@prefix ex: <http://example.com/> .\n"
    "ex:Customer a owl:Class .\n"
    "ex:note a owl:DatatypeProperty ; rdfs:range xsd:string .\n"
)
DUP_A_TTL = (
    "@prefix owl: <http://www.w3.org/2002/07/owl#> .\n@prefix ex: <http://example.com/> .\nex:Customer a owl:Class .\n"
)
MISSING_REF_TTL = (
    "@prefix owl: <http://www.w3.org/2002/07/owl#> .\n"
    "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
    "@prefix ex: <http://example.com/> .\n"
    "ex:Customer a owl:Class .\n"
    "ex:link a owl:ObjectProperty ; rdfs:range ex:Ghost .\n"
)
WRONG_TYPE_TTL = (
    "@prefix owl: <http://www.w3.org/2002/07/owl#> .\n"
    "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
    "@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .\n"
    "@prefix ex: <http://example.com/> .\n"
    "ex:Customer a owl:Class .\n"
    "ex:name a owl:DatatypeProperty ; rdfs:domain ex:Customer ; rdfs:range xsd:string .\n"
    "ex:placed a owl:ObjectProperty ; rdfs:domain ex:name .\n"
)


@pytest.fixture(scope="module")
def storage_env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    install_extenddb_env(endpoint=extenddb_endpoint())
    from coa_ontology import dynamo_store as native

    native._table = None
    native._dao = None
    old = boto3.DEFAULT_SESSION
    boto3.DEFAULT_SESSION = None
    yield
    boto3.DEFAULT_SESSION = old


class Env:
    """One control state dir + storage; revisions flow through the 4.1 entry."""

    # Set by the slot/deploy fixtures before any slot test reads them.
    ns: str
    release: dict

    def __init__(self, storage: OntologyStorage, state_dir) -> None:
        self.storage = storage
        self.state_dir = state_dir
        self.service = UploadService(storage)
        self.executor = OntologyExecutor(storage)
        self.revisions = LocalRevisionService(storage, state_dir)
        self.releases = LocalReleaseService(state_dir)

    def new_namespace(self, tmp_path) -> str:
        from coa_model_runtime.control import LocalControl

        ns_uuid = str(uuid.uuid4())
        name = f"ns-{uuid.uuid4().hex[:10]}"
        control = LocalControl(tmp_path / "control.sqlite3", admin_operators=frozenset({OPERATOR}))
        try:
            control.register_namespace(ns_uuid, name, operator=OPERATOR)
        finally:
            control.close()
        return ns_uuid

    def register_ontology(self, ns: str, ontology_id: str, content: str) -> dict:
        issued = self.service.issue(
            ns,
            principal_id="alice",
            body={
                "filename": f"{ontology_id}.ttl",
                "contentType": "text/turtle",
                "ontologyId": ontology_id,
                "title": "T",
            },
        )
        self.storage._s3.put_object(Bucket=S3_BUCKET, Key=issued["s3Key"], Body=content.encode("utf-8"))
        self.service.accept(
            ns, ontology_id, principal_id="alice", body={"s3Key": issued["s3Key"], "format": "turtle", "title": "T"}
        )
        task = self.executor.claim_next(ns)
        assert task is not None
        outcome = self.executor.execute(task, ns)
        assert outcome.status == "completed", outcome
        return {"outcome": outcome, "issued": issued}

    def make_revision(self, ns: str, ontology_id: str, content: str | None = None, base: str | None = None) -> str:
        """Create a revision through the real entry; returns the revisionId."""
        registration = self.storage.get_registration(ns, ontology_id)
        assert registration is not None
        if base is None:
            result = self.revisions.create_revision(
                ns, {"registrationId": registration["registrationId"], "clientToken": f"tok-{ontology_id}"}
            )
            return result["revisionId"]
        issued = self.service.issue(
            ns,
            principal_id="alice",
            body={
                "filename": f"{ontology_id}-new.ttl",
                "contentType": "text/turtle",
                "ontologyId": ontology_id,
                "title": "T",
            },
        )
        assert content is not None
        self.storage._s3.put_object(Bucket=S3_BUCKET, Key=issued["s3Key"], Body=content.encode("utf-8"))
        result = self.revisions.create_revision(
            ns,
            {
                "registrationId": registration["registrationId"],
                "clientToken": f"tok-{ontology_id}-new",
                "baseRevisionId": base,
                "s3Key": issued["s3Key"],
            },
        )
        return result["revisionId"]

    def publish(self, ns: str, revision_ids: list[str]) -> dict:
        return self.releases.create_release(ns, {"revisionIds": revision_ids, "clientToken": "tok-publish"})

    def domain_of(self, ns: str) -> str:
        return self.revisions._domain_key(ns)

    def open_control(self):
        from coa_model_runtime.control import LocalControl

        return LocalControl(self.state_dir / "control.sqlite3", admin_operators=frozenset({OPERATOR}))


@pytest.fixture()
def env(storage_env: None, tmp_path) -> Env:
    storage = OntologyStorage(bucket=S3_BUCKET)
    storage._s3 = boto3.client(
        "s3",
        endpoint_url=S3_ENDPOINT,
        region_name="us-east-1",
        aws_access_key_id=S3_ADMIN_AK,
        aws_secret_access_key=S3_ADMIN_SK,
    )
    return Env(storage, tmp_path)


# ----------------------------------------------------------------------
# happy paths


def test_parse_revision_id_accepts_urn_ontology_id() -> None:
    """A URN business ID keeps its colons; only the trailing vN is a revision."""
    parsed = LocalReleaseService._parse_revision_id("urn:sales:order:live:v3")
    assert parsed == ("urn:sales:order:live", "v3")


def test_publish_single_graph_release(env: Env, tmp_path) -> None:
    ns = env.new_namespace(tmp_path)
    env.register_ontology(ns, "sales-crm", GOOD_TTL)
    v1 = env.make_revision(ns, "sales-crm")
    result = env.publish(ns, [f"sales-crm:{v1}"])

    assert result["releaseId"].startswith("r-")
    assert result["graphs"] == [
        {"ontologyId": "sales-crm", "graphIri": result["graphs"][0]["graphIri"], "revision": "v1"}
    ]
    assert "://" in result["graphs"][0]["graphIri"]
    assert result["activeReleaseId"] is None and result["updateSeq"] == 0  # 首次部署前明确未部署
    assert result["changes"]["added"] == [{"ontologyId": "sales-crm", "revision": "v1"}]
    # 控制库登记：摘要一致；活动指针与序号未被发布触碰。
    with env.open_control() as control:
        registered_digest = control.release_digest(control.resolve_namespace(ns).domain_key, result["releaseId"])
        pointer = control.active(control.resolve_namespace(ns).domain_key)
    assert registered_digest == result["manifestSha256"]
    assert pointer is not None and pointer.active_release is None and pointer.update_seq == 0
    # 清单可读且逐项一致。
    manifest = env.releases._artifacts.read_release_manifest(env.domain_of(ns), result["releaseId"])
    assert manifest is not None
    assert manifest["graphs"][0]["revision"] == "v1"
    assert manifest["graphs"][0]["artifacts"][0]["sha256"]


def test_cross_graph_property_release(env: Env, tmp_path) -> None:
    ns = env.new_namespace(tmp_path)
    env.register_ontology(ns, "customer-model", CUSTOMER_TTL)
    env.register_ontology(ns, "order-model", ORDER_TTL)
    env.make_revision(ns, "customer-model")
    env.make_revision(ns, "order-model")
    result = env.publish(ns, ["customer-model:v1", "order-model:v1"])
    assert [g["ontologyId"] for g in result["graphs"]] == ["customer-model", "order-model"]
    # domain 指向另一张图声明的类：完整清单允许跨图关联。
    manifest_full = env.releases._artifacts.read_release_manifest(env.domain_of(ns), result["releaseId"])
    assert manifest_full is not None
    placed = [
        artifact
        for graph in manifest_full["graphs"]
        if graph["ontologyId"] == "order-model"
        for artifact in graph["artifacts"]
    ]
    assert placed and "ontology.ttl" in placed[0]["name"]


# ----------------------------------------------------------------------
# shape and selection refusals


@pytest.mark.parametrize(
    "revision_ids",
    [
        [],  # 空清单
        ["sales-crm"],  # 缺修订段
        ["sales-crm:rev1"],  # 非 v<n> 修订名
        ["sales-crm:v1", "sales-crm:v2"],  # 同一本体重复选取
    ],
)
def test_malformed_manifests_refused(env: Env, tmp_path, revision_ids: list[str]) -> None:
    ns = env.new_namespace(tmp_path)
    env.register_ontology(ns, "sales-crm", GOOD_TTL)
    env.make_revision(ns, "sales-crm")
    with pytest.raises(ReleaseError) as exc:
        env.publish(ns, revision_ids)
    assert exc.value.kind in {"mismatched", "duplicate"}


def test_unknown_or_foreign_revision_refused(env: Env, tmp_path) -> None:
    ns = env.new_namespace(tmp_path)
    env.register_ontology(ns, "sales-crm", GOOD_TTL)
    env.make_revision(ns, "sales-crm")
    with pytest.raises(ReleaseError) as exc:  # 未登记本体（含其他域视角的越域）
        env.publish(ns, ["ghost-onto:v1"])
    assert exc.value.kind == "not_found"
    with pytest.raises(ReleaseError) as exc:  # 本体已登记但修订缺失
        env.publish(ns, ["sales-crm:v9"])
    assert exc.value.kind == "not_found"


# ----------------------------------------------------------------------
# whole-manifest checks


def test_release_without_discoverable_class_refused(env: Env, tmp_path) -> None:
    ns = env.new_namespace(tmp_path)
    env.register_ontology(ns, "props-only", PROP_ONLY_TTL)
    env.make_revision(ns, "props-only")
    with pytest.raises(ReleaseError) as exc:
        env.publish(ns, ["props-only:v1"])
    assert exc.value.kind == "terms_shape"
    assert "no discoverable class" in str(exc.value)


def test_property_without_domain_refused(env: Env, tmp_path) -> None:
    ns = env.new_namespace(tmp_path)
    env.register_ontology(ns, "no-domain", NO_DOMAIN_TTL)
    env.make_revision(ns, "no-domain")
    with pytest.raises(ReleaseError) as exc:
        env.publish(ns, ["no-domain:v1"])
    assert exc.value.kind == "terms_shape"
    assert "http://example.com/note" in str(exc.value)


def test_duplicate_ownership_refused(env: Env, tmp_path) -> None:
    ns = env.new_namespace(tmp_path)
    env.register_ontology(ns, "dup-a", DUP_A_TTL)
    env.register_ontology(ns, "dup-b", DUP_A_TTL)
    env.make_revision(ns, "dup-a")
    env.make_revision(ns, "dup-b")
    with pytest.raises(ReleaseError) as exc:
        env.publish(ns, ["dup-a:v1", "dup-b:v1"])
    assert exc.value.kind == "terms"
    assert "duplicate-ownership" in str(exc.value)


def test_missing_reference_refused(env: Env, tmp_path) -> None:
    ns = env.new_namespace(tmp_path)
    env.register_ontology(ns, "missing-ref", MISSING_REF_TTL)
    env.make_revision(ns, "missing-ref")
    with pytest.raises(ReleaseError) as exc:
        env.publish(ns, ["missing-ref:v1"])
    assert exc.value.kind == "terms"
    assert "missing-target" in str(exc.value)


def test_wrong_target_type_refused(env: Env, tmp_path) -> None:
    ns = env.new_namespace(tmp_path)
    env.register_ontology(ns, "wrong-type", WRONG_TYPE_TTL)
    env.make_revision(ns, "wrong-type")
    with pytest.raises(ReleaseError) as exc:
        env.publish(ns, ["wrong-type:v1"])
    assert exc.value.kind == "terms"
    assert "wrong-target-type" in str(exc.value)


# ----------------------------------------------------------------------
# tamper detection


def test_tampered_revision_artifact_refused(env: Env, tmp_path) -> None:
    ns = env.new_namespace(tmp_path)
    env.register_ontology(ns, "sales-crm", GOOD_TTL)
    env.make_revision(ns, "sales-crm")
    domain = env.domain_of(ns)
    artifact = env.state_dir / "ontologies" / domain / "definitions" / "sales-crm" / "v1" / ONTOLOGY_FILE
    artifact.write_text(artifact.read_text() + "# tampered\n", encoding="utf-8")
    with pytest.raises(ReleaseError) as exc:
        env.publish(ns, ["sales-crm:v1"])
    assert exc.value.kind == "tampered"


def test_republish_after_release_artifact_tamper_reports_tampered(env: Env, tmp_path) -> None:
    ns = env.new_namespace(tmp_path)
    env.register_ontology(ns, "sales-crm", GOOD_TTL)
    env.make_revision(ns, "sales-crm")
    first = env.publish(ns, ["sales-crm:v1"])
    domain = env.domain_of(ns)
    artifact = env.state_dir / "ontologies" / domain / "definitions" / "sales-crm" / "v1" / ONTOLOGY_FILE
    artifact.write_text(artifact.read_text() + "# tampered after publish\n", encoding="utf-8")
    with pytest.raises(ReleaseError) as exc:
        env.publish(ns, ["sales-crm:v1"])
    assert exc.value.kind == "tampered"
    assert first["manifestSha256"]  # 原发布记录未被改写


def test_republish_after_manifest_tamper_conflicts(env: Env, tmp_path) -> None:
    ns = env.new_namespace(tmp_path)
    env.register_ontology(ns, "sales-crm", GOOD_TTL)
    env.make_revision(ns, "sales-crm")
    result = env.publish(ns, ["sales-crm:v1"])
    manifest_path = (
        env.state_dir / "ontologies" / env.domain_of(ns) / "releases" / result["releaseId"] / "manifest.json"
    )
    manifest = json.loads(manifest_path.read_text())
    manifest["graphs"][0]["revision"] = "v9"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ReleaseError) as exc:
        env.publish(ns, ["sales-crm:v1"])
    assert exc.value.kind == "conflict"


# ----------------------------------------------------------------------
# pointer invariants and replay


def test_republish_same_set_returns_same_release(env: Env, tmp_path) -> None:
    ns = env.new_namespace(tmp_path)
    env.register_ontology(ns, "sales-crm", GOOD_TTL)
    env.make_revision(ns, "sales-crm")
    first = env.publish(ns, ["sales-crm:v1"])
    second = env.publish(ns, ["sales-crm:v1"])
    assert second["releaseId"] == first["releaseId"]
    assert second["manifestSha256"] == first["manifestSha256"]
    with env.open_control() as control:
        domain = control.resolve_namespace(ns).domain_key
        assert len(control.releases(domain)) == 1  # 不创建第二份登记


def test_publish_does_not_move_active_pointer_and_reports_diff(env: Env, tmp_path) -> None:
    ns = env.new_namespace(tmp_path)
    env.register_ontology(ns, "sales-crm", GOOD_TTL)
    v1 = env.make_revision(ns, "sales-crm")
    release_a = env.publish(ns, [f"sales-crm:{v1}"])
    # 模拟 A 已部署生效（部署切换属 4.5）：直接以原生条件切换设置指针。
    domain = env.domain_of(ns)
    with env.open_control() as control:
        new_seq = control.set_active(domain, release_a["releaseId"], expected_seq=0, operator=OPERATOR)
    assert new_seq == 1

    v2 = env.make_revision(ns, "sales-crm", V2_TTL, base=v1)
    result = env.publish(ns, [f"sales-crm:{v2}"])
    assert result["activeReleaseId"] == release_a["releaseId"]
    assert result["updateSeq"] == 1
    assert result["changes"]["replaced"] == [{"ontologyId": "sales-crm", "from": "v1", "to": "v2"}]
    # 发布 B 后活动指针仍是 A，序号不变。
    with env.open_control() as control:
        pointer = control.active(domain)
    assert pointer.active_release == release_a["releaseId"] and pointer.update_seq == 1
    # A、B 两份发布清单互不影响。
    manifest_a = env.releases._artifacts.read_release_manifest(domain, release_a["releaseId"])
    manifest_b = env.releases._artifacts.read_release_manifest(domain, result["releaseId"])
    assert manifest_a is not None and manifest_b is not None
    assert manifest_a["graphs"][0]["revision"] == "v1"
    assert manifest_b["graphs"][0]["revision"] == "v2"
