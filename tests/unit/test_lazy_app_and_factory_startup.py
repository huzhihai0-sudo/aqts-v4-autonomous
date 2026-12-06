"""Tests verifying PEP 562 lazy aqts_api.app, single RuntimeSafetySupervisor thread under uvicorn --factory, and fail-closed startup."""

from __future__ import annotations

import json
import os
import secrets
import socket
import subprocess
import sys
from pathlib import Path

from cryptography.fernet import Fernet

from aqts_core.alert_config_store import hash_operator_password

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SRC_PYTHONPATH = ":".join(
    [
        str(_REPO_ROOT / "packages" / "core" / "src"),
        str(_REPO_ROOT / "packages" / "data_engine" / "src"),
        str(_REPO_ROOT / "packages" / "strategy_engine" / "src"),
        str(_REPO_ROOT / "packages" / "backtest_engine" / "src"),
        str(_REPO_ROOT / "packages" / "portfolio" / "src"),
        str(_REPO_ROOT / "packages" / "governance_risk_os" / "src"),
        str(_REPO_ROOT / "packages" / "research_os" / "src"),
        str(_REPO_ROOT / "packages" / "trading_os" / "src"),
        str(_REPO_ROOT / "packages" / "broker_adapters" / "src"),
        str(_REPO_ROOT / "apps" / "api" / "src"),
    ]
)


def _ephemeral_valid_env(state_dir: Path) -> dict[str, str]:
    return {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": "/tmp",
        "PYTHONPATH": _SRC_PYTHONPATH,
        "TRADING_MODE": "paper",
        "AQTS_STATE_DIR": str(state_dir),
        "AQTS_RUNTIME_MODE": "OFFLINE_REPLAY",
        "AQTS_ENABLE_SAFETY_SUPERVISOR_LOOP": "1",
        "AQTS_GATEKEEPER_SIGNING_KEY": secrets.token_urlsafe(32),
        "AQTS_ALERT_CONFIG_MASTER_KEY": Fernet.generate_key().decode("ascii"),
        "AQTS_PROXY_SHARED_SECRET": secrets.token_urlsafe(24),
        "AQTS_OPERATOR_PASSWORD_HASH": hash_operator_password(secrets.token_urlsafe(16)),
    }


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_import_aqts_api_app_is_lazy_and_from_import_app_still_works(tmp_path: Path) -> None:
    # 1) Plain import of aqts_api & aqts_api.app without env vars MUST NOT eagerly run create_app()
    clean_env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": "/tmp",
        "PYTHONPATH": _SRC_PYTHONPATH,
    }
    proc_lazy = subprocess.run(
        [sys.executable, "-c", "import aqts_api; import aqts_api.app; print('LAZY_IMPORT_OK')"],
        env=clean_env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc_lazy.returncode == 0, proc_lazy.stderr
    assert "LAZY_IMPORT_OK" in proc_lazy.stdout

    # 2) Backward compatibility: `from aqts_api.app import app` still works and returns a working FastAPI singleton
    st_dir = tmp_path / "lazy_from_import"
    proc_compat = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "from fastapi.testclient import TestClient\n"
                "from aqts_api.app import app as a1\n"
                "from aqts_api.app import app as a2\n"
                "assert a1 is a2\n"
                "r = TestClient(a1).get('/api/health')\n"
                "assert r.status_code == 200 and r.json()['status'] == 'OK'\n"
                "print('COMPAT_IMPORT_OK')"
            ),
        ],
        env=_ephemeral_valid_env(st_dir),
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert proc_compat.returncode == 0, proc_compat.stderr
    assert "COMPAT_IMPORT_OK" in proc_compat.stdout


def test_uvicorn_factory_starts_exactly_one_supervisor_thread(tmp_path: Path) -> None:
    st_dir = tmp_path / "uvicorn_factory_single_sup"
    port = _find_free_port()
    script = f"""
import json, threading, time, urllib.request, uvicorn

config = uvicorn.Config(
    "aqts_api.app:create_app",
    factory=True,
    host="127.0.0.1",
    port={port},
    log_level="warning",
)
server = uvicorn.Server(config)
t = threading.Thread(target=server.run, name="uvicorn-runner", daemon=True)
t.start()

health = None
for _ in range(40):
    try:
        with urllib.request.urlopen("http://127.0.0.1:{port}/api/health", timeout=1.0) as r:
            health = json.loads(r.read().decode("utf-8"))
            break
    except Exception:
        time.sleep(0.25)

threads = [{{ "name": th.name, "alive": th.is_alive() }} for th in threading.enumerate()]
sup_count = sum(1 for item in threads if item["name"] == "aqts-safety-supervisor")
server.should_exit = True
t.join(timeout=5.0)
print(json.dumps({{"health": health, "threads": threads, "supervisor_thread_count": sup_count}}, ensure_ascii=False))
"""
    proc = subprocess.run(
        [sys.executable, "-c", script],
        env=_ephemeral_valid_env(st_dir),
        capture_output=True,
        text=True,
        timeout=25,
    )
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout.strip().splitlines()[-1])
    assert data["health"] is not None and data["health"]["status"] == "OK"
    assert data["supervisor_thread_count"] == 1, data["threads"]


def test_uvicorn_factory_refuses_to_start_when_any_security_env_var_missing(
    tmp_path: Path,
) -> None:
    required_vars = (
        "TRADING_MODE",
        "AQTS_GATEKEEPER_SIGNING_KEY",
        "AQTS_ALERT_CONFIG_MASTER_KEY",
        "AQTS_PROXY_SHARED_SECRET",
        "AQTS_OPERATOR_PASSWORD_HASH",
    )
    for missing in required_vars:
        env = _ephemeral_valid_env(tmp_path / f"uvicorn_missing_{missing}")
        env.pop(missing, None)
        port = _find_free_port()
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "aqts_api.app:create_app",
                "--factory",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--log-level",
                "warning",
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert proc.returncode != 0, f"uvicorn --factory unexpectedly started without {missing}"
        if missing == "TRADING_MODE":
            assert "TRADING_MODE" in proc.stderr
        else:
            assert "STARTUP_SECURITY_ENV_ERROR" in proc.stderr and missing in proc.stderr
