"""Render dedicated classless PVs and verify administrator-created claim bindings."""

import argparse
import copy
import hashlib
import json
import re
import subprocess
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

DIRECTORY = Path(__file__).resolve().parent / "static-storage"
PLAN_ANNOTATION = "coa.semanticfabric.io/storage-plan"


def load_plan(path: Path) -> dict[str, Any]:
    """Validate a single-worker local plan or the legacy mixed storage plan."""
    plan = json.loads(path.read_text())
    if not isinstance(plan, dict):
        raise ValueError("storage plan must be an object")
    version = plan.get("version")
    if version == 2 and set(plan) == {"version", "local"}:
        sections = [plan["local"]]
        addresses = [plan["local"].get("node")] if isinstance(plan["local"], dict) else []
    elif version == 1 and set(plan) == {"version", "nfs", "local"}:
        nfs = plan["nfs"]
        if not isinstance(nfs, dict) or set(nfs) != {"server", "root", "mountOptions"}:
            raise ValueError("legacy nfs requires server, root and mountOptions")
        sections = [nfs, plan["local"]]
        addresses = [nfs["server"], plan["local"].get("node")] if isinstance(plan["local"], dict) else []
    else:
        raise ValueError("use version=2 with local, or legacy version=1 with nfs and local")
    local = plan["local"]
    if not isinstance(local, dict) or set(local) != {"node", "root"}:
        raise ValueError("local requires node and root")
    for value in addresses:
        if not isinstance(value, str) or len(value) > 253 or not re.fullmatch(r"[a-z0-9][a-z0-9.-]*", value):
            raise ValueError("storage addresses/hostname labels must be real values without placeholders")
    for section in sections:
        value = section["root"]
        if not isinstance(value, str) or any(char in value for char in ("\n", "\r", "\0")):
            raise ValueError("storage root must be an absolute dedicated yypt-dev path")
        path_value = PurePosixPath(value)
        if not path_value.is_absolute() or ".." in path_value.parts or path_value.name != "yypt-dev":
            raise ValueError("storage root must be an absolute dedicated directory ending in yypt-dev")
        if str(path_value) != value:
            raise ValueError("storage root must be normalized without a trailing slash")
    if version == 2:
        return plan
    options = plan["nfs"]["mountOptions"]
    allowed = {"hard", "proto=tcp", "nfsvers=3", "nfsvers=4", "nfsvers=4.1", "nfsvers=4.2"}
    if not isinstance(options, list) or not all(isinstance(item, str) and item in allowed for item in options):
        raise ValueError("only hard, proto=tcp and one verified nfsvers option are allowed")
    if "hard" not in options or "proto=tcp" not in options or len(options) != len(set(options)):
        raise ValueError("NFS requires hard and proto=tcp without duplicate options")
    if sum(option.startswith("nfsvers=") for option in options) > 1:
        raise ValueError("select at most one NFS protocol version")
    return plan


def storage_manifests(plan: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Return six reserved PVs and the matching namespace-scoped claims."""
    pvs = list(yaml.safe_load_all((DIRECTORY / "pvs.yaml").read_text()))
    claims = list(yaml.safe_load_all((DIRECTORY / "claims.yaml").read_text()))
    fingerprint = hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()
    for pv in pvs:
        spec = pv["spec"]
        role = pv["metadata"]["labels"]["coa.semanticfabric.io/storage-role"]
        if plan["version"] == 1 and role in {"ttl-releases", "ttl-revisions", "sdm-state"}:
            del spec["local"]
            del spec["nodeAffinity"]
            spec["nfs"] = {"server": plan["nfs"]["server"], "path": plan["nfs"]["root"] + "/" + role, "readOnly": False}
            spec["mountOptions"] = plan["nfs"]["mountOptions"]
        else:
            spec["local"]["path"] = plan["local"]["root"] + "/" + role
            spec["nodeAffinity"]["required"]["nodeSelectorTerms"][0]["matchExpressions"][0]["values"] = [
                plan["local"]["node"]
            ]
    for claim in claims:
        claim["metadata"]["annotations"] = {PLAN_ANNOTATION: fingerprint}
    return pvs, {claim["metadata"]["name"]: claim for claim in claims}


def bind_claim(claim: dict[str, Any], expected: dict[str, Any]) -> None:
    """Pre-bind a PVC or StatefulSet claim template without replacing its identity."""
    claim["spec"].update(copy.deepcopy(expected["spec"]))
    claim["metadata"].setdefault("annotations", {}).update(expected["metadata"]["annotations"])


def verify_bound_claims(plan: dict[str, Any], kubectl: str) -> None:
    """Refuse incomplete or mismatched storage before application resources change."""
    _, expected = storage_manifests(plan)
    response = subprocess.check_output(
        [kubectl, "--namespace", "yypt-dev", "get", "pvc", *expected, "-o", "json"], text=True
    )
    actual = {item["metadata"]["name"]: item for item in json.loads(response)["items"]}
    if set(actual) != set(expected):
        raise ValueError("all six administrator-created storage claims are required")
    for name, claim in actual.items():
        spec, reference = claim["spec"], expected[name]
        if claim.get("status", {}).get("phase") != "Bound":
            raise ValueError(f"storage claim {name} is not Bound")
        if spec.get("storageClassName") != "" or spec.get("volumeName") != reference["spec"]["volumeName"]:
            raise ValueError(f"storage claim {name} is not bound to its dedicated classless PV")
        if spec.get("accessModes") != ["ReadWriteOnce"] or spec.get("volumeMode", "Filesystem") != "Filesystem":
            raise ValueError(f"storage claim {name} has incompatible access or volume mode")
        if spec["resources"]["requests"]["storage"] != reference["spec"]["resources"]["requests"]["storage"]:
            raise ValueError(f"storage claim {name} has an unexpected storage request")
        if (
            claim["metadata"].get("annotations", {}).get(PLAN_ANNOTATION)
            != reference["metadata"]["annotations"][PLAN_ANNOTATION]
        ):
            raise ValueError(f"storage plan differs for {name}; administrator review is required")
    print("All six dedicated static claims are Bound and match the rendered storage plan")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--kubectl", default="kubectl")
    arguments = parser.parse_args()
    verify_bound_claims(load_plan(arguments.config), arguments.kubectl)
