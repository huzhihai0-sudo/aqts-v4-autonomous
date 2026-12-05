#!/usr/bin/env bash
# Phase 9 Cutover & Non-Root Hardening Script (DEFAULT: --dry-run ONLY)
set -euo pipefail

APPLY=0
if [ "${1:-}" = "--apply" ]; then
  APPLY=1
fi

SRC_REPO="${SRC_REPO:-/root/.gemini/antigravity/scratch/aqts_v2_wt/remediation_014}"
SRC_STATE="${SRC_STATE:-/root/.gemini/antigravity/scratch/aqts_runtime_state}"
SECRETS_SRC="${SECRETS_SRC:-/root/.gemini/antigravity/scratch/aqts_paper_secrets}"
ISOLATED_ENVS_SRC="${ISOLATED_ENVS_SRC:-/root/.gemini/antigravity/scratch/AQTS-RESEARCH/isolated_envs}"
WEB_VENV_SRC="${WEB_VENV_SRC:-/root/.gemini/antigravity/scratch/aqts_venv_py312}"
SIDECAR_VENV_SRC="${SIDECAR_VENV_SRC:-/root/.gemini/antigravity/scratch/aqts_paper_probe_venv}"
UV_PY312_DIR="${UV_PY312_DIR:-/root/.local/share/uv/python/cpython-3.12.16-linux-x86_64-gnu}"
BACKUP_DIR="${BACKUP_DIR:-/root/.gemini/antigravity/scratch/aqts_backups/pre_phase9_$(date -u +%Y%m%d_%H%M%S)}"
UNIT_BACKUP_DIR="${UNIT_BACKUP_DIR:-/root/.gemini/antigravity/scratch/aqts_backups/snapshot_014_units}"
HTPASSWD_PATH="${HTPASSWD_PATH:-/opt/1panel/www/sites/aqts.quoriva.eu.cc/.htpasswd}"
APPROVED_ADAPTERS=(backtrader nautilus_trader zipline-reloaded qlib vnpy tradingagents)

echo "=== AQTS V2 Production Hardening Migration ==="
echo "Mode: $([ "$APPLY" -eq 1 ] && echo APPLY || echo DRY_RUN)"
echo "Target RC Commit: $(git -C "$SRC_REPO" rev-parse HEAD)"

for req_path in \
  "$SRC_REPO/data/fx/usdhkd_pit.json" \
  "$SRC_REPO/infra/production_hardening/aqts-web.service" \
  "$SRC_REPO/infra/production_hardening/aqts-quote-sidecar.service" \
  "$SRC_STATE/aqts_state.db" \
  "$SRC_STATE/parquet_lake" \
  "$ISOLATED_ENVS_SRC" \
  "$SECRETS_SRC/quote_feed_sidecar.py" \
  "$WEB_VENV_SRC/bin/python" \
  "$SIDECAR_VENV_SRC/bin/python" \
  "$UV_PY312_DIR/bin/python3.12" \
  "/etc/systemd/system/aqts-web.service" \
  "/etc/systemd/system/aqts-quote-sidecar.service"; do
  [ -e "$req_path" ] || { echo "MISSING_PREREQUISITE: $req_path" >&2; exit 1; }
done
for adp in "${APPROVED_ADAPTERS[@]}"; do
  [ -d "$ISOLATED_ENVS_SRC/$adp" ] || { echo "MISSING_ADAPTER_ENV: $ISOLATED_ENVS_SRC/$adp" >&2; exit 1; }
done
echo "Prerequisites verified (read-only)."

if [ "$APPLY" -eq 0 ]; then
  echo "[DRY-RUN] Would create system account aqts:aqts and directories /opt/aqts /var/lib/aqts /etc/aqts"
  echo "[DRY-RUN] Would back up live systemd units to $UNIT_BACKUP_DIR and $BACKUP_DIR/systemd_units"
  echo "[DRY-RUN] Would create complete WAL-safe recursive SQLite backup (*.db/*.sqlite) + full runtime state mirror (parquet_lake, longbridge_paper_snapshot.json, agent_platform.db, modes/*, longbridge_export) with SHA256SUMS.txt in $BACKUP_DIR"
  echo "[DRY-RUN] Would install standalone CPython 3.12 runtime under /opt/aqts/python312 and rebuild /opt/aqts/venv_web & /opt/aqts/venv_sidecar without /root symlinks (ProtectHome=yes compatible)"
  echo "[DRY-RUN] Would mirror the 6 approved isolated adapters (${APPROVED_ADAPTERS[*]}) to /opt/aqts/isolated_envs and rewrite pyvenv.cfg/python symlinks away from /root (never mirroring ai-trader/freqtrade/jesse)"
  echo "[DRY-RUN] Would deploy RC code to /opt/aqts/repo and complete state (ex-SHA256SUMS.txt) to /var/lib/aqts"
  echo "[DRY-RUN] Would deploy 499-row ECB usdhkd_pit.json to /var/lib/aqts/parquet_lake/fx/usdhkd_pit.json"
  echo "[DRY-RUN] Would sync sidecar runtime/secrets to /etc/aqts (0750 dir, 0640 files, never printing secrets), record AQTS_CODE_COMMIT in /etc/aqts/aqts-web.env, and tighten $HTPASSWD_PATH (0640)"
  echo "[DRY-RUN] Would install hardened systemd units, daemon-reload, restart sidecar + web, and check 8012/v1/health & 8010/api/health"
  echo "[DRY-RUN] No changes performed. Pass --apply ONLY after explicit Phase 9 approval."
  exit 0
fi

echo "[APPLY] Step 1: Provision non-root service account and directories..."
id aqts >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin aqts
install -d -o root -g aqts -m 0750 /etc/aqts
install -d -o aqts -g aqts -m 0750 /opt/aqts /opt/aqts/isolated_envs /var/lib/aqts

echo "[APPLY] Step 2: Back up live Snapshot 014 systemd units..."
mkdir -p "$UNIT_BACKUP_DIR" "$BACKUP_DIR/systemd_units"
cp -a /etc/systemd/system/aqts-web.service "$UNIT_BACKUP_DIR/aqts-web.service"
cp -a /etc/systemd/system/aqts-quote-sidecar.service "$UNIT_BACKUP_DIR/aqts-quote-sidecar.service"
cp -a "$UNIT_BACKUP_DIR/." "$BACKUP_DIR/systemd_units/"

echo "[APPLY] Step 3: Complete WAL-safe recursive SQLite & state backup..."
python3 - <<PY
import sqlite3, shutil
from pathlib import Path

src = Path("$SRC_STATE")
dst = Path("$BACKUP_DIR")
db_exts = {".db", ".sqlite", ".sqlite3"}
for p in src.rglob("*"):
    rel = p.relative_to(src)
    if p.is_dir():
        (dst / rel).mkdir(parents=True, exist_ok=True)
        continue
    if p.name.endswith(("-wal", "-shm")):
        continue
    d = dst / rel
    d.parent.mkdir(parents=True, exist_ok=True)
    if p.suffix.lower() in db_exts:
        with sqlite3.connect(f"file:{p}?mode=ro", uri=True) as c_in, sqlite3.connect(str(d)) as c_out:
            c_in.backup(c_out)
    else:
        shutil.copy2(p, d)
PY
(cd "$BACKUP_DIR" && find . -type f -print0 | xargs -0 sha256sum > SHA256SUMS.txt)

echo "[APPLY] Step 4a: Build standalone /opt/aqts/python312 and non-root virtualenvs..."
rsync -a --delete "$UV_PY312_DIR/" /opt/aqts/python312/
chmod -R a+rX /opt/aqts/python312
/opt/aqts/python312/bin/python3.12 -m venv --copies /opt/aqts/venv_web
/opt/aqts/python312/bin/python3.12 -m venv --copies /opt/aqts/venv_sidecar
"$WEB_VENV_SRC/bin/python" -m pip freeze > /tmp/aqts_web_freeze.txt
"$SIDECAR_VENV_SRC/bin/python" -m pip freeze > /tmp/aqts_sidecar_freeze.txt
/opt/aqts/venv_web/bin/pip install --no-deps -r /tmp/aqts_web_freeze.txt
/opt/aqts/venv_sidecar/bin/pip install --no-deps -r /tmp/aqts_sidecar_freeze.txt
rm -f /tmp/aqts_web_freeze.txt /tmp/aqts_sidecar_freeze.txt

echo "[APPLY] Step 4b: Mirror 6 approved isolated adapters under /opt/aqts/isolated_envs and remove /root symlinks..."
for adp in "${APPROVED_ADAPTERS[@]}"; do
  rsync -a --delete "$ISOLATED_ENVS_SRC/$adp/" "/opt/aqts/isolated_envs/$adp/"
done
python3 - <<'PY'
from pathlib import Path

py_target = Path("/opt/aqts/python312/bin/python3.12")
for env_dir in Path("/opt/aqts/isolated_envs").iterdir():
    if not env_dir.is_dir():
        continue
    cfg = env_dir / "pyvenv.cfg"
    if cfg.exists():
        lines = []
        for line in cfg.read_text(encoding="utf-8").splitlines():
            if line.startswith("home ="):
                lines.append("home = /opt/aqts/python312/bin")
            else:
                lines.append(line)
        cfg.write_text("\n".join(lines) + "\n", encoding="utf-8")
    bin_dir = env_dir / "bin"
    for name in ("python", "python3", "python3.12"):
        p = bin_dir / name
        if p.exists() or p.is_symlink():
            p.unlink()
            p.symlink_to(py_target)
PY

echo "[APPLY] Step 5: Deploy repository, complete runtime state, and 499-row ECB PIT FX..."
rsync -a --delete --exclude='.git' "$SRC_REPO/" /opt/aqts/repo/
rsync -a --exclude='SHA256SUMS.txt' --exclude='systemd_units/' "$BACKUP_DIR/" /var/lib/aqts/
cp -f "$SRC_REPO/data/fx/usdhkd_pit.json" /var/lib/aqts/parquet_lake/fx/usdhkd_pit.json
chown -R aqts:aqts /opt/aqts /var/lib/aqts
chmod -R a+rX /opt/aqts

echo "[APPLY] Step 6: Sync sidecar runtime/secrets to /etc/aqts and record AQTS_CODE_COMMIT..."
rsync -a "$SECRETS_SRC/" /etc/aqts/
RC_SHORT="$(git -C "$SRC_REPO" rev-parse --short HEAD)"
[ -f /etc/aqts/aqts-web.env ] || install -o root -g aqts -m 0640 /dev/null /etc/aqts/aqts-web.env
grep -q '^AQTS_CODE_COMMIT=' /etc/aqts/aqts-web.env || echo "AQTS_CODE_COMMIT=$RC_SHORT" >> /etc/aqts/aqts-web.env
chown -R root:aqts /etc/aqts
chmod 0750 /etc/aqts
find /etc/aqts -maxdepth 1 -type f -exec chmod 0640 {} +
[ -f "$HTPASSWD_PATH" ] && chmod 0640 "$HTPASSWD_PATH"

echo "[APPLY] Step 7: Install hardened systemd units and restart services..."
install -m 0644 "$SRC_REPO/infra/production_hardening/aqts-quote-sidecar.service" /etc/systemd/system/aqts-quote-sidecar.service
install -m 0644 "$SRC_REPO/infra/production_hardening/aqts-web.service" /etc/systemd/system/aqts-web.service
systemctl daemon-reload
systemctl restart aqts-quote-sidecar.service aqts-web.service

echo "[APPLY] Step 8: Post-cutover health verification..."
for i in $(seq 1 20); do
  if curl -sf http://127.0.0.1:8012/v1/health >/dev/null && curl -sf http://127.0.0.1:8010/api/health >/dev/null; then
    break
  fi
  sleep 0.5
done
curl -sf http://127.0.0.1:8012/v1/health && echo ""
curl -sf http://127.0.0.1:8010/api/health && echo ""
echo "MIGRATION_COMPLETE"
