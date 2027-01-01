#!/usr/bin/env bash
# Run explicitly on the NFS server (nfs) or the selected storage worker (local).
set -euo pipefail
mode="${1:?Usage: prepare-directories.sh nfs|local /absolute/dedicated/yypt-dev}"
directory_root="${2:?Dedicated absolute root ending in yypt-dev}"
[[ "$mode" == nfs || "$mode" == local ]]
[[ "$directory_root" == /*/yypt-dev && "$directory_root" != *'/../'* && "$directory_root" != *'/./'* ]]
[[ "$directory_root" != *$'\n'* && "$directory_root" != *$'\r'* ]]
[[ "$(id -u)" == 0 ]] || { echo "Run as root on the intended storage host" >&2; exit 2; }
[[ ! -L "$directory_root" ]] || { echo "Refusing a symlink storage root" >&2; exit 2; }
if [[ "$mode" == local ]]; then
  command -v findmnt >/dev/null || { echo "Install util-linux on the storage Worker before preparing local PV paths" >&2; exit 2; }
fi
if [[ ! -d "$directory_root" ]]; then install -d -m 755 "$directory_root"; fi
if [[ "$mode" == local ]]; then
  filesystem="$(findmnt --noheadings --output FSTYPE --target "$directory_root")"
  [[ "$filesystem" == ext4 || "$filesystem" == xfs ]] || {
    echo "Local PV paths require a verified local ext4/xfs filesystem; found $filesystem" >&2; exit 2;
  }
  entries=(ttl-releases:1000:2770 ttl-revisions:1000:2770 sdm-state:1000:2770 extenddb:65532:700 seaweedfs:1000:700 postgres:999:700)
else
  entries=(ttl-releases:1000:2770 ttl-revisions:1000:2770 sdm-state:1000:2770)
fi
for entry in "${entries[@]}"; do
  IFS=: read -r leaf uid permissions <<< "$entry"
  directory="$directory_root/$leaf"
  [[ ! -L "$directory" ]] || { echo "Refusing symlink $directory" >&2; exit 2; }
  if [[ -e "$directory" ]]; then
    [[ -d "$directory" && "$(stat -c '%u:%g:%a' "$directory")" == "$uid:$uid:$permissions" ]] || {
      echo "Existing directory ownership/mode needs administrator review: $directory" >&2; exit 2;
    }
  else
    install -d -o "$uid" -g "$uid" -m "$permissions" "$directory"
  fi
  stat -c '%n uid=%u gid=%g mode=%a' "$directory"
done
