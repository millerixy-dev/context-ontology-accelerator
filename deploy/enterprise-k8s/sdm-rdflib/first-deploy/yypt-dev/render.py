"""Render all first-install phases with explicit internal images and a real StorageClass."""

import argparse
import re
import subprocess
from pathlib import Path

import yaml

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--tag", required=True)
parser.add_argument("--storage-class", required=True)
parser.add_argument("--output", type=Path, required=True)
args = parser.parse_args()
if not re.fullmatch(r"[0-9a-fA-F]{40}", args.tag):
    parser.error("tag must be the full SHA of successfully built and pushed business images")
if not re.fullmatch(r"[a-z0-9][a-z0-9.-]*", args.storage_class):
    parser.error("storage-class must be an existing Kubernetes StorageClass name")
root = Path(__file__).resolve().parent
args.output.mkdir(parents=True, exist_ok=True)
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
            claim["spec"]["storageClassName"] = args.storage_class
        pod = spec.get("template", {}).get("spec", {})
        for container in [*pod.get("containers", []), *pod.get("initContainers", [])]:
            for name in ("coa-sdm-backend", "coa-sdm-web"):
                if container["image"] == name + ":local":
                    container["image"] = f"registry-3rd.xhszjs.com/szcx_yypt/{name}:{args.tag}"
            if not container["image"].startswith("registry-3rd.xhszjs.com/"):
                raise ValueError(f"external registry forbidden: {container['image']}")
    (args.output / f"{phase}.yaml").write_text(yaml.safe_dump_all(documents, sort_keys=False))
print(f"Rendered infrastructure, bootstrap and apps into {args.output}")
