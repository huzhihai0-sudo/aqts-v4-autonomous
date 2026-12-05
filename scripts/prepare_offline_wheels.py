"""Verify release companion parts and assemble a platform-specific pip wheelhouse."""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("parts", type=Path, help="Directory containing the downloaded parts")
    parser.add_argument("--out", type=Path, default=Path("wheelhouse"))
    args = parser.parse_args()
    if sys.implementation.name != "cpython" or sys.version_info[:2] != (3, 12):
        parser.error("CPython 3.12 is required")
    host = {"Linux": "linux_x86_64", "Windows": "win_amd64"}.get(platform.system())
    if not host or platform.machine().lower() not in {"amd64", "x86_64"}:
        parser.error("Available wheel sets target x86-64 Linux (glibc) and Windows")
    root = Path(__file__).resolve().parents[1]
    manifest = root / "config" / "offline_wheels" / f"AQTS_WHEELS_CP312_{host}_001.json"
    spec = json.loads(manifest.read_text(encoding="utf-8"))
    dest = args.out.resolve()
    if dest.exists():
        parser.error(f"Choose a new destination; {dest} already exists")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        archive = Path(tmp) / "wheels.zip"
        with archive.open("wb") as stream:
            for name, expected in spec["parts"].items():
                part = args.parts / name
                if digest(part) != expected:
                    raise ValueError(f"Part SHA-256 mismatch: {name}")
                with part.open("rb") as src:
                    shutil.copyfileobj(src, stream)
        if digest(archive) != spec["sha256"]:
            raise ValueError("Wheel archive SHA-256 mismatch")
        stage = Path(tmp) / "verified"
        stage.mkdir()
        with zipfile.ZipFile(archive) as z:
            for name, expected in spec["wheels"].items():
                wheel = stage / name
                with z.open(name) as source, wheel.open("wb") as output:
                    shutil.copyfileobj(source, output)
                if digest(wheel) != expected:
                    raise ValueError(f"Wheel SHA-256 mismatch: {name}")
        stage.rename(dest)
    print(f"Verified {len(spec['wheels'])} wheels in {dest}")


if __name__ == "__main__":
    main()
