"""Export third-party requirements for the SDM runtime from the release packages."""

import hashlib
import sys
import tomllib
from pathlib import Path


def export(root: Path) -> None:
    """Keep the original model hash and replace only its download location."""
    requirements = {"pg8000==1.31.5", "scramp==1.4.18", "setuptools>=84.2.1", "hatchling==1.33.0", "wheel==0.48.0"}
    for manifest in root.glob("*/*/pyproject.toml"):
        for dependency in tomllib.loads(manifest.read_text())["project"]["dependencies"]:
            if dependency.startswith("coa-"):
                continue
            if dependency.startswith("en-core-web-sm @ "):
                url, digest = dependency.split("#sha256=")
                model = manifest.parent / "vendor" / url.split("/")[-1]
                if hashlib.sha256(model.read_bytes()).hexdigest() != digest:
                    raise ValueError("spaCy model digest mismatch")
                dependency = f"en-core-web-sm @ {model.resolve().as_uri()}#sha256={digest}"
            requirements.add(dependency)
    print(*sorted(requirements), sep="\n")


if __name__ == "__main__":
    export(Path(sys.argv[1]))
