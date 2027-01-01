"""Check the vendored spaCy wheel against the workspace lock before installation."""

import argparse
import hashlib
import tomllib
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--localize", action="store_true", help="Rewrite a disposable Docker checkout")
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
if args.localize:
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
    project.write_text(metadata.replace(requirement, requirement.replace(url, model.resolve().as_uri())))
    lock.write_text(localized)
print(model)
