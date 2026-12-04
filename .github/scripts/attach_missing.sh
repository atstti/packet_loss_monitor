#!/usr/bin/env bash
# 使い方: attach_missing.sh <tag> <dir>
# Release <tag> に、<dir> 内のファイルのうち、まだ載っていないものだけを追加する（既存は置き換えない）。
set -euo pipefail
tag="$1"
dir="$2"
existing=$(gh release view "$tag" --json assets -q '.assets[].name')
for f in "$dir"/*; do
  name=$(basename "$f")
  if grep -qxF "$name" <<< "$existing"; then
    echo "skip (already attached): $name"
  else
    echo "upload: $name"
    gh release upload "$tag" "$f"
  fi
done
