#!/usr/bin/env bash
# Run on an approved connected mirror host with an existing internal registry login.
set -euo pipefail
image=registry-3rd.xhszjs.com/szcx_yypt/coa-kubectl:1.21.14-amd64
directory="$(mktemp -d "${TMPDIR:-/tmp}/coa-kubectl.XXXXXX")"
trap 'rm -rf "$directory"' EXIT
curl --fail --location --retry 2 --connect-timeout 15 --max-time 180 \
  https://dl.k8s.io/release/v1.21.14/bin/linux/amd64/kubectl -o "$directory/kubectl"
python3 - "$directory/kubectl" <<'PY'
import hashlib
import sys
from pathlib import Path

path = Path(sys.argv[1])
expected = "0c1682493c2abd7bc5fe4ddcdb0b6e5d417aa7e067994ffeca964163a988c6ee"
if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
    raise SystemExit("kubectl SHA256 mismatch")
path.chmod(0o755)
PY
cat > "$directory/Dockerfile" <<'DOCKERFILE'
FROM scratch
COPY kubectl /usr/local/bin/kubectl
DOCKERFILE
docker build --platform linux/amd64 --network none -t "$image" "$directory"
docker push --platform linux/amd64 "$image"
