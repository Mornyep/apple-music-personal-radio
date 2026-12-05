#!/bin/bash
# Seal the radio database + config and put it on the private repo's `data` branch as a
# single commit (force-pushed, so history never grows). Reads the live DB safely via
# SQLite's backup API; touches no app. Key: keychain `radio_cloud_key`.
set -euo pipefail
here="$(cd "$(dirname "$0")/../.." && pwd)"
py="$here/.venv/bin/python"
# RADIO_DATA_REMOTE: where the sealed snapshot goes. It MUST be a private repository:
# the bundle is encrypted, but it is still your listening history. There is no
# fallback to `origin` on purpose - a clone of the public project would push there.
if [ -z "${RADIO_DATA_REMOTE:-}" ]; then
  echo "RADIO_DATA_REMOTE is not set (the URL of your own PRIVATE repository)" >&2
  exit 2
fi
remote="$RADIO_DATA_REMOTE"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
"$py" -m applemusic_mcp.radio.cli cloud-pack "$work/radio.bundle" >/dev/null
cd "$work"
git init -q
git checkout -q -b data
git add radio.bundle
git -c user.name=radio -c user.email=radio@localhost commit -qm "snapshot $(date -u +%Y-%m-%dT%H:%M:%SZ)"
git push -q --force "$remote" data
echo "pushed $(wc -c < radio.bundle | tr -d ' ') bytes"
