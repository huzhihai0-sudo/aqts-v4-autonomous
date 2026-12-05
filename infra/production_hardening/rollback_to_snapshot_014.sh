#!/usr/bin/env bash
# Deterministic Rollback Script restoring Snapshot 014 (6b86c62) & Original Units
set -euo pipefail

APPLY=0
if [ "${1:-}" = "--apply" ]; then
  APPLY=1
fi

SNAPSHOT_DIR="${SNAPSHOT_DIR:-/root/.gemini/antigravity/scratch/aqts}"
SNAPSHOT_COMMIT="6b86c6213092fd5a7c8c0a5c817655a0fd6e3942"
UNIT_BACKUP_DIR="${UNIT_BACKUP_DIR:-/root/.gemini/antigravity/scratch/aqts_backups/snapshot_014_units}"
CONFIG_ZIP="${CONFIG_ZIP:-/root/.gemini/antigravity/scratch/aqts_recovery/release_014_prod_cutover/AQTS_V2_PROD_DEPLOY_CONFIGS_014.zip}"

echo "=== AQTS V2 Deterministic Rollback to Snapshot 014 ($SNAPSHOT_COMMIT) ==="
echo "Mode: $([ "$APPLY" -eq 1 ] && echo APPLY || echo DRY_RUN)"

ACTUAL=$(git -C "$SNAPSHOT_DIR" rev-parse HEAD)
[ "$ACTUAL" = "$SNAPSHOT_COMMIT" ] || { echo "SNAPSHOT_MISMATCH: expected $SNAPSHOT_COMMIT, got $ACTUAL" >&2; exit 1; }
echo "Snapshot repo verified: $SNAPSHOT_DIR @ $ACTUAL"

if [ "$APPLY" -eq 0 ]; then
  echo "[DRY-RUN] Would restore original Snapshot 014 units from $UNIT_BACKUP_DIR (or fallback $CONFIG_ZIP)"
  echo "[DRY-RUN] Would run systemctl daemon-reload and restart aqts-quote-sidecar.service & aqts-web.service"
  echo "[DRY-RUN] Would verify 127.0.0.1:8012/v1/health & 127.0.0.1:8010/api/health"
  echo "[DRY-RUN] No changes performed. Pass --apply to execute rollback."
  exit 0
fi

if [ -f "$UNIT_BACKUP_DIR/aqts-web.service" ] && [ -f "$UNIT_BACKUP_DIR/aqts-quote-sidecar.service" ]; then
  install -m 0644 "$UNIT_BACKUP_DIR/aqts-quote-sidecar.service" /etc/systemd/system/aqts-quote-sidecar.service
  install -m 0644 "$UNIT_BACKUP_DIR/aqts-web.service" /etc/systemd/system/aqts-web.service
else
  echo "ERROR: Missing unit backups in $UNIT_BACKUP_DIR; inspect $CONFIG_ZIP manually before overwriting /etc/systemd/system." >&2
  exit 1
fi

systemctl daemon-reload
systemctl restart aqts-quote-sidecar.service aqts-web.service
curl -sf http://127.0.0.1:8012/v1/health && echo ""
curl -sf http://127.0.0.1:8010/api/health && echo ""
echo "ROLLBACK_COMPLETE"
