"""Render two-image manifests and record platform/registry identities without deploying."""

import argparse
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

import yaml

ROUTE = Path(__file__).resolve().parent
IMAGES = ("coa-sdm-backend", "coa-sdm-web")


def image_metadata(name: str, tag: str, platform: str, prefix: str) -> dict:
    """Require the target platform and, after push, the matching registry digest."""
    repository = f"{prefix}/{name}" if prefix else name
    reference = f"{repository}:{tag}"
    info = json.loads(
        subprocess.check_output(["docker", "image", "inspect", reference, "--format", "{{json .}}"], text=True)
    )
    actual = f"{info['Os']}/{info['Architecture']}"
    if actual != platform:
        raise ValueError(f"{name}: expected {platform}, got {actual}")
    if not prefix:
        return {"name": name, "image": reference, "platform": actual, "imageId": info["Id"]}
    digest = next((item for item in (info.get("RepoDigests") or []) if item.startswith(repository + "@sha256:")), None)
    if not digest:
        raise ValueError(f"{name}: pushed registry digest not found")
    return {"name": name, "image": digest, "platform": actual, "imageId": info["Id"]}


def render(overlay: str, references: dict[str, str]) -> str:
    """Replace application image references, leaving commands, identities and volumes intact."""
    raw = subprocess.check_output(["kubectl", "kustomize", str(ROUTE / overlay)], text=True)
    objects = list(yaml.safe_load_all(raw))
    for obj in objects:
        pod = obj.get("spec", {}).get("template", {}).get("spec", {})
        for container in [*pod.get("containers", []), *pod.get("initContainers", [])]:
            current = container["image"]
            if current.startswith("coa-sdm-ttl-engine:") or current.startswith("coa-sdm-ttl-query:"):
                raise ValueError("obsolete split backend image in overlay")
            if current.endswith(":local") and current[:-6] in references:
                container["image"] = references[current[:-6]]
    return yaml.safe_dump_all(objects, sort_keys=False)


def main() -> None:
    """Write a validated local or registry-backed release assembly."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--platform", default=os.environ.get("COA_BUILD_PLATFORM", "linux/amd64"))
    parser.add_argument("--registry-prefix", default="")
    parser.add_argument("--output", type=Path, default=Path("release"))
    args = parser.parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}", args.tag):
        parser.error("invalid image tag")
    if args.platform not in {"linux/amd64", "linux/arm64"}:
        parser.error("unsupported platform")
    prefix = args.registry_prefix.rstrip("/")
    if prefix and ("://" in prefix or not re.fullmatch(r"[a-zA-Z0-9._:/-]+", prefix)):
        parser.error("registry prefix must be a repository path, without a URL scheme")
    images = [image_metadata(name, args.tag, args.platform, prefix) for name in IMAGES]
    references = {item["name"]: item["image"] for item in images}
    manifests = {
        name: render(overlay, references)
        for name, overlay in (("manifest.yaml", "full"), ("scan-tables.yaml", "scan-tables"))
    }
    args.output.mkdir(parents=True, exist_ok=True)
    for name, content in manifests.items():
        (args.output / name).write_text(content)
    repo = ROUTE.parents[2]
    metadata = {
        "sourceTag": args.tag,
        "sourceCommit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip(),
        "sourceDirty": bool(subprocess.check_output(["git", "status", "--porcelain"], cwd=repo, text=True).strip()),
        "lockSha256": hashlib.sha256((repo / "uv.lock").read_bytes()).hexdigest(),
        "images": images,
    }
    (args.output / "images.json").write_text(json.dumps(metadata, indent=2) + "\n")


if __name__ == "__main__":
    main()
