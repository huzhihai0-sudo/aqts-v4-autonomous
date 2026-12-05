"""CLI tool for SHA-256 verified local data backup and restore."""

from __future__ import annotations

import argparse
import json
import sys

from aqts_core.platform_ops import backup_directory_verified, restore_directory_verified


def main() -> int:
    p = argparse.ArgumentParser(description="AQTS verified backup/restore tool.")
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("backup")
    b.add_argument("--src", required=True)
    b.add_argument("--out", required=True)
    r = sub.add_parser("restore")
    r.add_argument("--archive", required=True)
    r.add_argument("--dst", required=True)
    args = p.parse_args()
    if args.cmd == "backup":
        print(json.dumps(backup_directory_verified(args.src, args.out), indent=2))
    else:
        count = restore_directory_verified(args.archive, args.dst)
        print(json.dumps({"restored_files": count}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
