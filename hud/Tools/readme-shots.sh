#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."

# Reject an inherited live profile before compiling or creating output.
python3 -I -S - <<'PY'
import os, pwd, sys, tempfile
from pathlib import Path

home = Path(os.environ.get("HOME", "/")).resolve()
quota = os.environ.get("AI_QUOTA_HOME")
if not os.environ.get("HOME") or home == Path(pwd.getpwuid(os.getuid()).pw_dir).resolve():
    sys.exit(3)
if quota and not any(Path(quota).resolve().is_relative_to(root.resolve())
                     for root in (Path("/tmp"), Path(tempfile.gettempdir()))):
    sys.exit(3)
PY

work=$(mktemp -d /tmp/aiquota-shots.XXXXXXXX)
trap 'rm -rf "$work"' EXIT
export HOME="$work" CFFIXED_USER_HOME="$work" AI_QUOTA_HOME="$work/profile"
export AI_QUOTA_BUILTIN_LOCALES="$PWD/../locales"
mkdir "$AI_QUOTA_HOME"
daemon=../ai-quota-daemon
[[ -d "$daemon" ]] || daemon=../daemon
python3 -B "$daemon/export_registry.py" > "$work/provider-registry.json"
sources=()
for src in Sources/*.swift; do
    [[ "$src" == Sources/AppMain.swift ]] || sources+=("$src")
done
swiftc -whole-module-optimization -Onone -target "$(uname -m)-apple-macosx14.0" -framework WebKit \
    -o "$work/ReadmeShots" "${sources[@]}" Tools/ReadmeShots.swift
for lang in en zh-Hans; do
    AI_QUOTA_LANG="$lang" "$work/ReadmeShots"
done
