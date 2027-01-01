"""Check the vendored spaCy wheel against the workspace lock before installation."""

import argparse
import hashlib
import subprocess
import tomllib
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--sync", action="store_true", help="Use the local model only during uv sync")
args = parser.parse_args()
model = Path("packages/context-manager/vendor/en_core_web_sm-3.8.0-py3-none-any.whl")
lock = Path("uv.lock")
contents = lock.read_text()
packages = tomllib.loads(contents)["package"]
(entry,) = (pkg for pkg in packages if pkg["name"] == "en-core-web-sm")
(wheel,) = entry["wheels"]
if (
    not wheel["url"].endswith("/" + model.name)
    or wheel["hash"] != "sha256:" + hashlib.sha256(model.read_bytes()).hexdigest()
):
    raise SystemExit(f"Vendored model does not match uv.lock: {model}")
if args.sync:
    # uv reads both requires-dist and the locked source before package selection.
    project = Path("packages/context-manager/pyproject.toml")
    metadata = project.read_text()
    url = wheel["url"]
    requirement = url + "#" + wheel["hash"].replace(":", "=", 1)
    source = f'url = "{url}"'
    artifact = f"{source}, hash ="
    if metadata.count(requirement) != 1 or contents.count(source) != 3 or contents.count(artifact) != 1:
        raise SystemExit("Unexpected spaCy source in pyproject.toml or uv.lock")
    localized = contents.replace(artifact, f'filename = "{model.name}", hash =').replace(
        source, f'path = "{model.as_posix()}"'
    )
    try:
        project.write_text(metadata.replace(requirement, requirement.replace(url, model.resolve().as_uri())))
        lock.write_text(localized)
        subprocess.run(["uv", "sync", "--locked", "--all-packages", "--python", "3.12"], check=True)
    finally:
        project.write_text(metadata)
        lock.write_text(contents)
print(model)
