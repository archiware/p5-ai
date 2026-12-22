#!/bin/bash
# Builds archiware-p5.mcpb (server type "uv") from ../server.py.
# server.py stays the single source; it is copied into a staging directory.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT

mkdir -p "$stage/src"
cp "$here/manifest.json" "$here/pyproject.toml" "$here/icon.png" "$here/../LICENSE" "$stage/"
cp "$here/../server.py" "$stage/src/server.py"

# Version in the manifest must match __version__ in server.py.
v_server="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$here/../server.py")"
v_manifest="$(sed -n 's/.*"version": "\(.*\)".*/\1/p' "$here/manifest.json" | head -1)"
if [ "$v_server" != "$v_manifest" ]; then
  echo "version mismatch: server.py $v_server, manifest.json $v_manifest" >&2
  exit 1
fi

npx -y @anthropic-ai/mcpb validate "$stage/manifest.json"
npx -y @anthropic-ai/mcpb pack "$stage" "$here/archiware-p5-$v_server.mcpb"
