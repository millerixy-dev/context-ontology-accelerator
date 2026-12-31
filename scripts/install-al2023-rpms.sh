#!/bin/sh
# Use the native AL2023 signing key even when building from an internal RPM mirror.
set -eu
repo_dir=/etc/yum.repos.d
if [ -n "${AL2023_RPM_BASEURL:-}" ]; then
    case "$AL2023_RPM_BASEURL" in
        https://*) ;;
        *) echo "AL2023_RPM_BASEURL must be an HTTPS repository root" >&2; exit 2 ;;
    esac
    case "$AL2023_RPM_BASEURL" in
        *[!a-zA-Z0-9._:/-]*) echo "Invalid AL2023_RPM_BASEURL" >&2; exit 2 ;;
    esac
    repo_dir=$(mktemp -d)
    trap 'rm -rf "$repo_dir"' EXIT
    printf '%s\n' '[amazonlinux]' "baseurl=$AL2023_RPM_BASEURL" 'enabled=1' \
        'gpgcheck=1' 'gpgkey=file:///etc/pki/rpm-gpg/RPM-GPG-KEY-amazon-linux-2023' > "$repo_dir/amazonlinux.repo"
fi

rpm_transaction() {
    dnf --releasever=latest --setopt="reposdir=$repo_dir" --setopt=amazonlinux.skip_if_unavailable=False \
        --setopt=amazonlinux.timeout=30 --setopt=amazonlinux.retries=1 "$@"
}

if [ "$1" = --upgrade ]; then
    shift
    rpm_transaction upgrade -y
fi
rpm_transaction install -y "$@"
rpm_transaction clean all
rm -rf /var/cache/dnf
