"""Manage one loopback-only web server per local checkout."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import time
import tomllib
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / "local_state"
INSTANCE = STATE / "web-instance.json"


def read_instance() -> dict[str, str]:
    try:
        record: dict[str, str] = json.loads(INSTANCE.read_text(encoding="utf-8"))
        return record
    except FileNotFoundError:
        return {}


async def serve(port: int, token: str) -> None:
    with sqlite3.connect(STATE / "web-process.sqlite", timeout=0) as lock:
        lock.execute("BEGIN EXCLUSIVE")
        server = uvicorn.Server(uvicorn.Config("aqts_api.app:app", host="127.0.0.1", port=port))
        stop_file = STATE / f"stop-{token}"
        task = asyncio.create_task(server.serve())
        try:
            while not server.started and not task.done():
                await asyncio.sleep(0.05)
            if server.started:
                tmp = INSTANCE.with_suffix(".tmp")
                tmp.write_text(json.dumps({"token": token, "port": str(port)}), encoding="utf-8")
                tmp.replace(INSTANCE)
            while not task.done():
                if stop_file.exists():
                    server.should_exit = True
                await asyncio.sleep(0.1)
            await task
        finally:
            INSTANCE.unlink(missing_ok=True)
            stop_file.unlink(missing_ok=True)


def start(port: int) -> None:
    from doctor import run_diagnostics

    if run_diagnostics(port)["overall_status"] != "PASS":
        raise RuntimeError("自检失败，请运行 scripts/doctor.py 查看原因")
    token = str(uuid4())
    with (STATE / "web.log").open("ab") as log:
        child = subprocess.Popen(  # noqa: S603
            [sys.executable, __file__, "serve", str(port), token],
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=os.name != "nt",
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )
    url = f"http://127.0.0.1:{port}"
    try:
        with httpx.Client(trust_env=False, timeout=1) as client:
            for _ in range(200):
                if child.poll() is not None:
                    raise RuntimeError(f"启动失败，请检查 {STATE / 'web.log'} 及端口 {port}")
                if read_instance().get("token") == token:
                    result = client.get(url + "/api/health")
                    result.raise_for_status()
                    if result.json()["status"] == "OK":
                        print(url)
                        return
                time.sleep(0.1)
        raise RuntimeError("等待健康检查超时")
    except BaseException:
        if child.poll() is None:
            child.terminate()
            child.wait(timeout=10)
        raise


def stop() -> None:
    record = read_instance()
    if not record:
        print("当前工作区没有运行中的服务")
        return
    token = str(UUID(record["token"]))
    marker = STATE / f"stop-{token}"
    marker.touch()
    for _ in range(150):
        if read_instance().get("token") != token:
            return
        time.sleep(0.1)
    raise RuntimeError("停止未确认，请检查 local_state/web.log。重启可自动接管已退出的实例。")


def main() -> None:
    paths = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["pytest"]["ini_options"]
    sys.path[:0] = [str(ROOT / name) for name in paths["pythonpath"]]
    from aqts_data.storage_guard import assert_safe_local_db_path

    assert_safe_local_db_path(STATE.resolve())
    STATE.mkdir(exist_ok=True)
    action = sys.argv[1]
    if action == "serve":
        asyncio.run(serve(int(sys.argv[2]), str(UUID(sys.argv[3]))))
    elif action == "start":
        start(int(os.environ.get("AQTS_PORT", "8000")))
    elif action == "stop":
        stop()
    else:
        raise ValueError("Expected start or stop")


if __name__ == "__main__":
    main()
