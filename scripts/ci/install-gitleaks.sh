#!/bin/sh
# Install the pinned gitleaks release on a Linux x64 CI runner, refusing a tarball whose checksum differs.
set -eu
: "${GITLEAKS_VERSION:?}" "${GITLEAKS_SHA256:?}"
tmp=$(mktemp -d)
name="gitleaks_${GITLEAKS_VERSION}_linux_x64.tar.gz"
curl -fsSL -o "$tmp/$name" "https://github.com/gitleaks/gitleaks/releases/download/v${GITLEAKS_VERSION}/${name}"
echo "${GITLEAKS_SHA256}  $tmp/$name" | sha256sum -c -
tar -xzf "$tmp/$name" -C "$tmp" gitleaks
sudo install -m 0755 "$tmp/gitleaks" /usr/local/bin/gitleaks
gitleaks version
