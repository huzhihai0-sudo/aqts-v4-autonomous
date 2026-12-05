"""Unified AQTS local environment & subsystem diagnostics CLI (human + --json)."""

from __future__ import annotations

import argparse
import importlib
import json
import os
import shutil
import socket
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
REQUIRED_MODULES = (
    "fastapi",
    "uvicorn",
    "pydantic",
    "numpy",
    "pandas",
    "pyarrow",
    "duckdb",
    "plotly",
    "httpx",
)


def _check_port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) != 0


def run_diagnostics(port: int = 8000) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    config_path = REPO_ROOT / "config/v0_1_readonly.yaml"
    try:
        config = importlib.import_module("yaml").safe_load(config_path.read_text(encoding="utf-8"))
        flags = ("allow_live_trading", "allow_paper_trading", "allow_trade_context")
        config_ok = config["execution_mode"] == "READONLY_RESEARCH_ONLY" and all(
            config.get(flag) is False for flag in flags
        )
    except Exception:
        config_ok = False
    checks.append({"name": "read_only_config", "ok": config_ok, "detail": str(config_path.name)})

    py_ver = sys.version_info
    py_ok = py_ver >= (3, 12)
    checks.append(
        {
            "name": "python_version",
            "ok": py_ok,
            "detail": f"{py_ver.major}.{py_ver.minor}.{py_ver.micro} (requires >=3.12)",
        }
    )

    missing_mods: list[str] = []
    for mod in REQUIRED_MODULES:
        try:
            importlib.import_module(mod)
        except Exception:
            missing_mods.append(mod)
    checks.append(
        {
            "name": "core_dependencies",
            "ok": len(missing_mods) == 0,
            "detail": f"all {len(REQUIRED_MODULES)} core libraries importable"
            if not missing_mods
            else f"missing: {', '.join(missing_mods)}",
        }
    )

    static_dir = REPO_ROOT / "apps" / "web" / "static"
    cdn_hits: list[str] = []
    if static_dir.exists():
        for fp in static_dir.rglob("*"):
            if fp.is_file():
                txt = fp.read_text(encoding="utf-8", errors="ignore")
                if "http://" in txt or "https://" in txt:
                    cdn_hits.append(str(fp.relative_to(REPO_ROOT)))
    checks.append(
        {
            "name": "zero_cdn_static_assets",
            "ok": static_dir.exists() and len(cdn_hits) == 0,
            "detail": "0 external URLs in apps/web/static"
            if not cdn_hits
            else f"external refs in {cdn_hits}",
        }
    )

    usage = shutil.disk_usage(REPO_ROOT)
    free_mb = round(usage.free / (1024 * 1024), 1)
    checks.append(
        {
            "name": "disk_space",
            "ok": free_mb >= 200.0,
            "detail": f"{free_mb} MB free at workspace",
        }
    )

    path_lower = str(REPO_ROOT.resolve()).lower()
    in_cloud = any(m in path_lower for m in ("google drive", "onedrive", "dropbox", "icloud"))
    checks.append(
        {
            "name": "non_cloud_sync_path",
            "ok": not in_cloud,
            "detail": "safe local path" if not in_cloud else "WARNING: inside cloud-sync directory",
        }
    )

    checks.append(
        {
            "name": f"localhost_port_{port}",
            "ok": True,
            "detail": "free (ready to bind 127.0.0.1)"
            if _check_port_free(port)
            else "in use (service may already be running)",
        }
    )

    overall_ok = all(bool(c["ok"]) for c in checks)
    return {
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "version": "3.0.0-rc1",
        "overall_status": "PASS" if overall_ok else "FAIL",
        "cpu_count": os.cpu_count() or 1,
        "checks": checks,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="AQTS Local Environment Diagnostics")
    parser.add_argument("--json", action="store_true", help="Output JSON diagnostics")
    parser.add_argument("--port", type=int, default=8000, help="Target localhost web port")
    args = parser.parse_args()

    report = run_diagnostics(port=args.port)
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(f"=== AQTS Doctor v{report['version']} ({report['overall_status']}) ===")
        for c in report["checks"]:
            mark = "PASS" if c["ok"] else "FAIL"
            print(f"[{mark}] {c['name']}: {c['detail']}")
    return 0 if report["overall_status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
