#!/usr/bin/env python3
"""Interactive helper to set or rotate AQTS_OPERATOR_PASSWORD_HASH in aqts-web.env.

Prompts twice via getpass, enforces a minimum length of 12 characters, hashes
with salted scrypt (16384/8/1), self-verifies with hmac.compare_digest, backs up
the target env file before modifying, refuses to overwrite an existing key
unless --replace is explicitly supplied, preserves exact ownership/permissions,
and never prints the plaintext password or resulting hash.
"""

from __future__ import annotations

import argparse
import getpass
import grp
import hashlib
import hmac
import os
import pwd
import stat
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

DEFAULT_ENV_FILE = Path("/etc/aqts/aqts-web.env")
TARGET_KEY = "AQTS_OPERATOR_PASSWORD_HASH"
MIN_PASSWORD_LEN = 12


def _parse_env_keys(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def _upsert_env_line(orig_text: str, key: str, value: str, *, replace: bool) -> str:
    new_line = f"{key}={value}"
    lines = orig_text.splitlines()
    out_lines: list[str] = []
    replaced = False
    for line in lines:
        s = line.strip()
        if s and not s.startswith("#") and "=" in s:
            k, _ = s.split("=", 1)
            if k.strip() == key:
                if not replace:
                    raise ValueError(f"{key} already exists and replace=False")
                if not replaced:
                    out_lines.append(new_line)
                    replaced = True
                continue
        out_lines.append(line)
    if not replaced:
        out_lines.append(new_line)
    return "\n".join(out_lines) + "\n"


def _atomic_write_preserving_stat(path: Path, data: bytes, st: os.stat_result) -> None:
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.")
    tmp_path = Path(tmp_name)
    try:
        os.fchmod(fd, stat.S_IMODE(st.st_mode))
        os.fchown(fd, st.st_uid, st.st_gid)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Safely set or replace AQTS_OPERATOR_PASSWORD_HASH via interactive getpass."
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=DEFAULT_ENV_FILE,
        help=f"Target env file (default: {DEFAULT_ENV_FILE})",
    )
    parser.add_argument(
        "--replace",
        action="store_true",
        help="Replace an existing AQTS_OPERATOR_PASSWORD_HASH entry after backing up.",
    )
    args = parser.parse_args(argv)
    env_file: Path = args.env_file

    if os.geteuid() != 0 and env_file == DEFAULT_ENV_FILE:
        print(f"ERROR: Must be run as root to read/write {env_file}.", file=sys.stderr)
        return 1

    if not env_file.exists():
        print(f"ERROR: Target file not found: {env_file}", file=sys.stderr)
        return 1

    orig_st = os.stat(env_file)
    orig_text = env_file.read_text(encoding="utf-8")
    existing = _parse_env_keys(orig_text)
    if TARGET_KEY in existing and not args.replace:
        print(
            f"ABORT: {TARGET_KEY} already exists in {env_file}. Re-run with --replace to rotate it.",
            file=sys.stderr,
        )
        return 1

    p1 = getpass.getpass("Enter AQTS operator password: ")
    if not p1:
        print("ERROR: Password cannot be empty.", file=sys.stderr)
        return 1
    if len(p1) < MIN_PASSWORD_LEN:
        print(
            f"ERROR: Password too short ({len(p1)} chars). Minimum length is {MIN_PASSWORD_LEN} characters.",
            file=sys.stderr,
        )
        return 1
    p2 = getpass.getpass("Confirm AQTS operator password: ")
    if not hmac.compare_digest(p1.encode("utf-8"), p2.encode("utf-8")):
        print("ERROR: Passwords do not match. Nothing was modified.", file=sys.stderr)
        return 1

    n, r, p, dklen = 16384, 8, 1, 32
    salt = os.urandom(16)
    dk = hashlib.scrypt(p1.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=dklen)
    hash_str = f"scrypt${n}${r}${p}${salt.hex()}${dk.hex()}"

    check_dk = hashlib.scrypt(p1.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=len(dk))
    if not hmac.compare_digest(check_dk, dk):
        print("ERROR: Self-verification failed unexpectedly.", file=sys.stderr)
        return 1

    del p1, p2, dk, check_dk

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_dir = Path(f"/var/backups/aqts_pre_operator_pw_{ts}")
    backup_dir.mkdir(parents=True, exist_ok=False)
    os.chmod(backup_dir, 0o700)
    backup_file = backup_dir / env_file.name
    subprocess.run(["cp", "-a", str(env_file), str(backup_file)], check=True)

    new_text = _upsert_env_line(orig_text, TARGET_KEY, hash_str, replace=bool(args.replace))
    del hash_str
    _atomic_write_preserving_stat(env_file, new_text.encode("utf-8"), orig_st)
    del new_text

    disk_vals = _parse_env_keys(env_file.read_text(encoding="utf-8"))
    val = disk_vals.get(TARGET_KEY, "")
    new_st = os.stat(env_file)
    mode_str = f"{stat.S_IMODE(new_st.st_mode):04o}"
    user = pwd.getpwuid(new_st.st_uid).pw_name
    group = grp.getgrgid(new_st.st_gid).gr_name

    print(f"BACKUP_PATH={backup_file}")
    print(f"{TARGET_KEY}: {'OK' if val else 'MISSING'} (len={len(val)})")
    print(f"STAT_ENV_FILE={mode_str} {user}:{group}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
