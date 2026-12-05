"""Integration tests for V3.0 diagnostics, JSONL log, backup/restore, and infra."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from aqts_core.platform_ops import (
    StructuredEventLogger,
    backup_directory_verified,
    diagnose_system_health,
    restore_directory_verified,
)


def test_diagnostics_event_logger_and_verified_backup_restore(tmp_path: Path) -> None:
    health = diagnose_system_health(tmp_path / "data")
    assert health["status"] in ("HEALTHY", "LOW_DISK_WARNING")

    log_fp = tmp_path / "events.jsonl"
    StructuredEventLogger(log_fp).emit("ops", "INFO", "STARTUP", {"mode": "LOCAL_SIMULATION"})
    assert "STARTUP" in log_fp.read_text(encoding="utf-8")

    # Backup & verified restore
    src = tmp_path / "src_data"
    src.mkdir()
    (src / "sample.txt").write_text("aqts-verified-content", encoding="utf-8")
    arc = tmp_path / "backup.zip"
    meta = backup_directory_verified(src, arc)
    assert meta["file_count"] == 1

    dst = tmp_path / "restored"
    assert restore_directory_verified(arc, dst) == 1
    assert (dst / "sample.txt").read_text(encoding="utf-8") == "aqts-verified-content"

    # Tampered backup must be rejected
    tampered = tmp_path / "tampered.zip"
    with zipfile.ZipFile(arc, "r") as zin, zipfile.ZipFile(tampered, "w") as zout:
        for name in zin.namelist():
            data = zin.read(name)
            if name == "sample.txt":
                data = b"CORRUPTED"
            zout.writestr(name, data)
    with pytest.raises(ValueError, match="integrity mismatch"):
        restore_directory_verified(tampered, tmp_path / "bad_dst")


def test_deployment_templates_and_manuals_exist() -> None:
    root = Path(__file__).resolve().parents[2]
    for rel in (
        "infra/Dockerfile",
        "infra/docker-compose.yml",
        "infra/nginx-reverse-proxy.conf.template",
        "infra/SECURITY_DEPLOYMENT_GUIDE.md",
        "docs/USER_MANUAL.md",
        "docs/DEVELOPER_MAINTENANCE_GUIDE.md",
        "scripts/install_local.sh",
        "scripts/backup_and_restore.py",
    ):
        assert (root / rel).exists(), f"Missing {rel}"
