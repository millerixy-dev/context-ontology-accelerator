#!/usr/bin/env bash
# Run on an approved connected mirror host, never on the isolated cluster nodes.
set -euo pipefail
cd "$(dirname "$0")"
while read -r source target expected; do
  docker pull --platform linux/amd64 "$source"
  actual="$(docker image inspect "$source" --format '{{.Os}}/{{.Architecture}}')"
  [[ "$actual" == linux/amd64 ]]
  docker tag "$source" "$target"
  docker push --platform linux/amd64 "$target"
  observed="$(docker buildx imagetools inspect "$target" | awk '/^Digest:/ {print $2; exit}')"
  [[ "$observed" == "$expected" ]]
done < <(python3 - <<'PY'
import json
from pathlib import Path
for image in json.loads(Path("images.lock.json").read_text()):
    print(image["source"], image["target"], image["digest"])
PY
)
