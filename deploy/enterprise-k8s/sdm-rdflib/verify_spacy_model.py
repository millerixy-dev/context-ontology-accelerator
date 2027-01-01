"""Check the vendored spaCy wheel against the workspace lock before installation."""

import hashlib
import tomllib
from pathlib import Path

model = Path("packages/context-manager/vendor/en_core_web_sm-3.8.0-py3-none-any.whl")
packages = tomllib.loads(Path("uv.lock").read_text())["package"]
(entry,) = (pkg for pkg in packages if pkg["name"] == "en-core-web-sm")
(wheel,) = entry["wheels"]
if (
    not wheel["url"].endswith("/" + model.name)
    or wheel["hash"] != "sha256:" + hashlib.sha256(model.read_bytes()).hexdigest()
):
    raise SystemExit(f"Vendored model does not match uv.lock: {model}")
print(model)
