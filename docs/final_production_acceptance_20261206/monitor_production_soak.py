#!/usr/bin/env python3
"""Read-only AQTS production soak monitor (non-intrusive; polls health, safety & RSS)."""

from __future__ import annotations

import argparse
import json
import subprocess
import time
import urllib.request
from datetime import UTC, datetime
from pathlib import Path


def poll_once(base_url: str) -> dict:
    ts = datetime.now(UTC).isoformat()
    health = json.loads(urllib.request.urlopen(f"{base_url}/api/health", timeout=5).read())
    safety = json.loads(urllib.request.urlopen(f"{base_url}/api/v4/safety/status", timeout=5).read())
    sv = json.loads(urllib.request.urlopen(f"{base_url}/api/v4/safety/supervisor/status", timeout=5).read())
    ps_web = subprocess.run(
        ["ps", "-C", "python", "-o", "pid=,rss=,cmd="], capture_output=True, text=True
    ).stdout
    rss_kb = {}
    for line in ps_web.splitlines():
        if "aqts_api.app" in line or "quote_feed_sidecar.py" in line:
            parts = line.strip().split(None, 2)
            if len(parts) >= 3:
                tag = "aqts_web" if "aqts_api.app" in parts[2] else "quote_sidecar"
                rss_kb[tag] = int(parts[1])
    return {
        "timestamp_utc": ts,
        "health_status": health.get("status"),
        "dry_run": safety.get("dry_run"),
        "audit_chain_valid": safety.get("audit_chain_valid"),
        "audit_events_count": safety.get("audit_events_count"),
        "kill_switch_active": safety.get("kill_switch_active"),
        "supervisor_running": sv.get("running"),
        "rss_kb": rss_kb,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="AQTS read-only soak monitor")
    ap.add_argument("--base-url", default="http://127.0.0.1:8010")
    ap.add_argument("--duration-seconds", type=int, default=3600)
    ap.add_argument("--interval-seconds", type=int, default=60)
    ap.add_argument("--out", default="soak_samples.jsonl")
    args = ap.parse_args()

    out_path = Path(args.out)
    deadline = time.monotonic() + args.duration_seconds
    while True:
        sample = poll_once(args.base_url)
        with out_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(sample, ensure_ascii=False) + "\n")
        print(json.dumps(sample, ensure_ascii=False), flush=True)
        if time.monotonic() >= deadline:
            break
        time.sleep(args.interval_seconds)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
