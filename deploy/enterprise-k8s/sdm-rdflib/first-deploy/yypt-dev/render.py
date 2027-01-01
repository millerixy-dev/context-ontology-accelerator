"""Render first-install phases with internal images and explicit dynamic or static storage."""

import argparse
import re
import subprocess
from pathlib import Path
from typing import Any

import yaml
from static_storage import bind_claim, load_plan, storage_manifests

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--tag", required=True)
parser.add_argument("--storage-mode", choices=("dynamic", "static"), default="dynamic")
parser.add_argument("--storage-class")
parser.add_argument("--static-storage-config", type=Path)
parser.add_argument("--output", type=Path, required=True)
args = parser.parse_args()
if not re.fullmatch(r"[0-9a-fA-F]{40}", args.tag):
    parser.error("tag must be the full SHA of successfully built and pushed business images")
if args.storage_mode == "dynamic":
    if not args.storage_class or not re.fullmatch(r"[a-z0-9][a-z0-9.-]*", args.storage_class):
        parser.error("dynamic storage requires an existing Kubernetes storage-class name")
    if args.static_storage_config:
        parser.error("static-storage-config cannot be combined with dynamic storage")
elif not args.static_storage_config or args.storage_class:
    parser.error("static storage requires static-storage-config and no storage-class")
root = Path(__file__).resolve().parent
args.output.mkdir(parents=True, exist_ok=True)
expected: dict[str, dict[str, Any]] = {}
phases = {}
seen_claims = set()
if args.storage_mode == "static":
    pvs, expected = storage_manifests(load_plan(args.static_storage_config))
    phases["storage-pvs"] = pvs
    phases["storage-claims"] = list(expected.values())
for phase, directory in (("infra", root / "infra"), ("bootstrap", root / "bootstrap"), ("apps", root)):
    documents = list(yaml.safe_load_all(subprocess.check_output(["kubectl", "kustomize", str(directory)], text=True)))
    for obj in documents:
        if obj["metadata"]["namespace"] != "yypt-dev":
            raise ValueError("unexpected namespace")
        spec = obj.get("spec", {})
        claims = spec.get("volumeClaimTemplates", [])
        if obj["kind"] == "PersistentVolumeClaim":
            claims = [obj]
        for claim in claims:
            name = claim["metadata"]["name"]
            if obj["kind"] == "StatefulSet":
                if expected and obj["spec"].get("replicas", 1) != 1:
                    raise ValueError("dedicated database storage requires single-replica StatefulSets")
                name = f"{name}-{obj['metadata']['name']}-0"
            if expected:
                bind_claim(claim, expected[name])
                seen_claims.add(name)
            else:
                claim["spec"]["storageClassName"] = args.storage_class
        pod = spec.get("template", {}).get("spec", {})
        for container in [*pod.get("containers", []), *pod.get("initContainers", [])]:
            for name in ("coa-sdm-backend", "coa-sdm-web"):
                if container["image"] == name + ":local":
                    container["image"] = f"registry-3rd.xhszjs.com/szcx_yypt/{name}:{args.tag}"
            if not container["image"].startswith("registry-3rd.xhszjs.com/"):
                raise ValueError(f"external registry forbidden: {container['image']}")
    phases[phase] = documents
if expected and seen_claims != set(expected):
    raise ValueError("static plan does not cover exactly the six application/database claims")
for phase, documents in phases.items():
    (args.output / f"{phase}.yaml").write_text(yaml.safe_dump_all(documents, sort_keys=False))
print(f"Rendered infrastructure, bootstrap and apps into {args.output}")
