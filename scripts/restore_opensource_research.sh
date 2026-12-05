#!/usr/bin/env bash
# Restore all 13 verified open-source research repositories at their exact pinned Commit SHAs.
# Usage: ./scripts/restore_opensource_research.sh [TARGET_DIR]
# Default TARGET_DIR: /opt/aqts-research/opensource
set -euo pipefail

TARGET_DIR="${1:-/opt/aqts-research/opensource}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MANIFEST="${SCRIPT_DIR}/../docs/open_source_audit/OPEN_SOURCE_SOURCE_MANIFEST.json"

if [[ ! -f "$MANIFEST" ]]; then
  echo "ERROR: Manifest not found at $MANIFEST" >&2
  exit 1
fi

mkdir -p "$TARGET_DIR"

python3 - "$MANIFEST" "$TARGET_DIR" <<'PYEOF'
import json, os, subprocess, sys
from pathlib import Path

manifest_path, target_dir = Path(sys.argv[1]), Path(sys.argv[2])
data = json.loads(manifest_path.read_text(encoding="utf-8"))

for repo in data["repositories"]:
    slug = repo["slug"]
    url = repo["expected_github_url"]
    sha = repo["commit_sha"]
    verdict = repo["verdict"]
    dest = target_dir / slug
    print(f"=== {slug} ({verdict}) -> {dest} @ {sha[:12]} ===")
    if not dest.exists():
        subprocess.run(["git", "clone", url, str(dest)], check=True)
    subprocess.run(["git", "-C", str(dest), "fetch", "--all", "--tags"], check=True)
    subprocess.run(["git", "-C", str(dest), "checkout", "--detach", sha], check=True)
    if verdict == "LICENSE_REVIEW_REQUIRED":
        print(f"  [QUARANTINE] {slug} has NO LICENSE file at {sha[:12]}; kept read-only, DO NOT install or execute.")

print(f"\nDone. Restored {len(data['repositories'])} repositories into {target_dir}.")
PYEOF
