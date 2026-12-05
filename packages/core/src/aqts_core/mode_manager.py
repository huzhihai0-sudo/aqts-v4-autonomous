"""Three-mode runtime isolation manager for OFFLINE_REPLAY, SHADOW_ONLINE, and BROKER_PAPER."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from aqts_core.runtime_mode import (
    ModeIsolationError,
    RuntimeMode,
    assert_isolated_mode_storage,
    assert_no_offline_queue_replay,
    parse_runtime_mode,
)
from aqts_core.types import Side

if TYPE_CHECKING:
    from aqts_broker.contracts import (
        PaperAccountProof,
        PaperBrokerTransport,
        PaperOrderRequest,
        PaperOrderStatus,
        PaperRunAuthorization,
    )
    from aqts_portfolio.multi_currency_ledger import PitFxRateTable
    from aqts_trading.local_oms import LocalSimulationAccount

_Q6 = Decimal("0.000001")

_MODE_LAYOUT: dict[RuntimeMode, tuple[str, str, str, str, str | None]] = {
    RuntimeMode.OFFLINE_REPLAY: (
        "offline_replay",
        "offline_oms.db",
        "offline_state.db",
        "offline_config.json",
        None,
    ),
    RuntimeMode.SHADOW_ONLINE: (
        "shadow_online",
        "shadow_oms.db",
        "shadow_state.db",
        "shadow_config.json",
        "shadow_creds.json",
    ),
    RuntimeMode.BROKER_PAPER: (
        "broker_paper",
        "paper_oms.db",
        "paper_state.db",
        "paper_config.json",
        "paper_creds.json",
    ),
}


@dataclass(frozen=True)
class ModeStoragePaths:
    """Physically isolated storage layout for a single RuntimeMode."""

    mode: RuntimeMode
    root_dir: Path
    oms_db_path: Path
    state_db_path: Path
    config_path: Path
    cred_store_path: Path | None
    shadow_predictions_db_path: Path | None = None


class ModeIsolatedRuntimeManager:
    """Manages physically isolated mode roots, per-mode OMS DBs, shadow predictions, & mirror."""

    def __init__(
        self,
        state_dir: str | Path,
        initial_mode: RuntimeMode | str = RuntimeMode.OFFLINE_REPLAY,
        *,
        initial_usd: Decimal = Decimal("100000.00"),
        initial_hkd: Decimal = Decimal("0.00"),
        initial_fx_table: PitFxRateTable | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self.state_dir = Path(state_dir).expanduser().resolve(strict=False)
        self.modes_root = self.state_dir / "modes"
        self._initial_usd = initial_usd
        self._initial_hkd = initial_hkd
        self._initial_fx_table = initial_fx_table
        self._oms_cache: dict[RuntimeMode, LocalSimulationAccount] = {}
        self._paper_authorization: PaperRunAuthorization | None = None

        parsed_mode = (
            initial_mode
            if isinstance(initial_mode, RuntimeMode)
            else parse_runtime_mode(str(initial_mode))
        )
        self._paths: dict[RuntimeMode, ModeStoragePaths] = {}
        for mode, (subdir, oms_name, state_name, cfg_name, cred_name) in _MODE_LAYOUT.items():
            root = self.modes_root / subdir
            oms_db = root / oms_name
            state_db = root / state_name
            cfg_path = root / cfg_name
            cred_path = (root / cred_name) if cred_name is not None else None
            assert_isolated_mode_storage(
                mode,
                db_path=oms_db,
                config_path=cfg_path,
                cred_store_path=cred_path,
            )
            assert_isolated_mode_storage(
                mode,
                db_path=state_db,
                config_path=cfg_path,
                cred_store_path=cred_path,
            )
            shadow_db = (
                (root / "shadow_predictions.db") if mode == RuntimeMode.SHADOW_ONLINE else None
            )
            if shadow_db is not None:
                assert_isolated_mode_storage(
                    mode,
                    db_path=shadow_db,
                    config_path=cfg_path,
                    cred_store_path=cred_path,
                )
            root.mkdir(parents=True, exist_ok=True)
            self._paths[mode] = ModeStoragePaths(
                mode=mode,
                root_dir=root,
                oms_db_path=oms_db,
                state_db_path=state_db,
                config_path=cfg_path,
                cred_store_path=cred_path,
                shadow_predictions_db_path=shadow_db,
            )

        self._active_mode: RuntimeMode = parsed_mode
        self._init_shadow_predictions_db()

    @property
    def active_mode(self) -> RuntimeMode:
        with self._lock:
            return self._active_mode

    @property
    def paper_write_enabled(self) -> bool:
        with self._lock:
            return (
                self._paper_authorization is not None and self._paper_authorization.approved is True
            )

    def paths_for(self, mode: RuntimeMode | str | None = None) -> ModeStoragePaths:
        with self._lock:
            target = (
                self._active_mode
                if mode is None
                else (mode if isinstance(mode, RuntimeMode) else parse_runtime_mode(str(mode)))
            )
            return self._paths[target]

    def switch_mode(self, target_mode: RuntimeMode | str) -> ModeStoragePaths:
        """Switch active mode strictly within {OFFLINE_REPLAY, SHADOW_ONLINE, BROKER_PAPER}."""
        parsed = (
            target_mode
            if isinstance(target_mode, RuntimeMode)
            else parse_runtime_mode(str(target_mode))
        )
        with self._lock:
            paths = self._paths[parsed]
            assert_isolated_mode_storage(
                parsed,
                db_path=paths.oms_db_path,
                config_path=paths.config_path,
                cred_store_path=paths.cred_store_path,
            )
            paths.root_dir.mkdir(parents=True, exist_ok=True)
            self._active_mode = parsed
            return paths

    def get_oms(
        self,
        mode: RuntimeMode | str | None = None,
        *,
        account_id: str | None = None,
        initial_usd: Decimal | None = None,
        initial_hkd: Decimal | None = None,
        initial_fx_table: PitFxRateTable | None = None,
    ) -> LocalSimulationAccount:
        """Return the isolated LocalSimulationAccount persisted under the requested mode root."""
        from aqts_trading.local_oms import LocalSimulationAccount

        with self._lock:
            target = (
                self._active_mode
                if mode is None
                else (mode if isinstance(mode, RuntimeMode) else parse_runtime_mode(str(mode)))
            )
            cached = self._oms_cache.get(target)
            if cached is not None:
                return cached
            paths = self._paths[target]
            assert_isolated_mode_storage(
                target,
                db_path=paths.oms_db_path,
                config_path=paths.config_path,
                cred_store_path=paths.cred_store_path,
            )
            acct_id = account_id or f"AQTS_{target.value}_001"
            oms = LocalSimulationAccount(
                account_id=acct_id,
                initial_usd=initial_usd if initial_usd is not None else self._initial_usd,
                initial_hkd=initial_hkd if initial_hkd is not None else self._initial_hkd,
                db_path=paths.oms_db_path,
                runtime_mode=target.value,
                initial_fx_table=initial_fx_table or self._initial_fx_table,
            )
            self._oms_cache[target] = oms
            return oms

    def assert_no_cross_mode_replay(
        self,
        origin_mode: RuntimeMode | str,
        target_mode: RuntimeMode | str | None = None,
    ) -> None:
        """Reject replaying OFFLINE_REPLAY intents into SHADOW_ONLINE or BROKER_PAPER."""
        origin = (
            origin_mode
            if isinstance(origin_mode, RuntimeMode)
            else parse_runtime_mode(str(origin_mode))
        )
        target = (
            self._active_mode
            if target_mode is None
            else (
                target_mode
                if isinstance(target_mode, RuntimeMode)
                else parse_runtime_mode(str(target_mode))
            )
        )
        assert_no_offline_queue_replay(origin, target)

    # --- SHADOW_ONLINE prediction vs realized price tracking (zero broker writes) ---
    def _init_shadow_predictions_db(self) -> None:
        shadow_db = self._paths[RuntimeMode.SHADOW_ONLINE].shadow_predictions_db_path
        if shadow_db is None:
            return
        shadow_db.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(str(shadow_db), timeout=15.0)) as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS shadow_predictions (
                    prediction_id TEXT PRIMARY KEY,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL,
                    predicted_direction TEXT NOT NULL,
                    reference_price TEXT NOT NULL,
                    predicted_return_pct TEXT,
                    realized_price TEXT,
                    realized_change_pct TEXT,
                    direction_correct INTEGER,
                    signal_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    broker_order_submitted INTEGER NOT NULL,
                    notes TEXT NOT NULL,
                    created_at_utc TEXT NOT NULL,
                    settled_at_utc TEXT
                )
                """
            )
            conn.commit()

    def record_shadow_prediction(
        self,
        *,
        symbol: str,
        side: Side | str,
        reference_price: Decimal,
        predicted_direction: str | None = None,
        predicted_return_pct: Decimal | None = None,
        signal_id: str = "shadow_signal",
        timestamp_utc: datetime | None = None,
        notes: str = "",
    ) -> dict[str, object]:
        """Record a SHADOW_ONLINE signal prediction without submitting any broker order."""
        with self._lock:
            if self._active_mode != RuntimeMode.SHADOW_ONLINE:
                raise ModeIsolationError(
                    "Shadow predictions require SHADOW_ONLINE mode, "
                    f"active mode is {self._active_mode.value}."
                )
            if not symbol.strip():
                raise ValueError("symbol must be non-empty")
            if not isinstance(reference_price, Decimal) or not reference_price.is_finite():
                raise ValueError("reference_price must be a finite Decimal")
            if reference_price <= Decimal("0"):
                raise ValueError("reference_price must be positive")
            parsed_side = side if isinstance(side, Side) else Side(str(side).upper())
            direction = (
                predicted_direction.strip().upper()
                if predicted_direction
                else (
                    "UP"
                    if parsed_side == Side.BUY
                    else ("DOWN" if parsed_side == Side.SELL else "FLAT")
                )
            )
            now = timestamp_utc or datetime.now(UTC)
            pred_id = f"SHAD-{uuid4().hex[:14]}"
            shadow_db = self._paths[RuntimeMode.SHADOW_ONLINE].shadow_predictions_db_path
            if shadow_db is None:
                raise ModeIsolationError("Shadow predictions database path is not configured.")
            with closing(sqlite3.connect(str(shadow_db), timeout=15.0)) as conn:
                conn.execute(
                    "INSERT INTO shadow_predictions "
                    "(prediction_id, symbol, side, predicted_direction, reference_price, "
                    "predicted_return_pct, signal_id, status, broker_order_submitted, notes, "
                    "created_at_utc) VALUES (?, ?, ?, ?, ?, ?, ?, 'OPEN', 0, ?, ?)",
                    (
                        pred_id,
                        symbol.strip(),
                        parsed_side.value,
                        direction,
                        str(reference_price),
                        str(predicted_return_pct) if predicted_return_pct is not None else None,
                        signal_id,
                        notes,
                        now.isoformat(),
                    ),
                )
                conn.commit()
            return {
                "prediction_id": pred_id,
                "mode": RuntimeMode.SHADOW_ONLINE.value,
                "broker_order_submitted": False,
                "symbol": symbol.strip(),
                "side": parsed_side.value,
                "predicted_direction": direction,
                "reference_price": str(reference_price),
                "predicted_return_pct": (
                    str(predicted_return_pct) if predicted_return_pct is not None else None
                ),
                "signal_id": signal_id,
                "status": "OPEN",
                "notes": notes,
                "created_at_utc": now.isoformat(),
            }

    def settle_shadow_prediction(
        self,
        prediction_id: str,
        realized_price: Decimal,
        settled_at_utc: datetime | None = None,
    ) -> dict[str, object]:
        """Settle a recorded SHADOW_ONLINE prediction against realized market price movement."""
        with self._lock:
            if not isinstance(realized_price, Decimal) or not realized_price.is_finite():
                raise ValueError("realized_price must be a finite Decimal")
            if realized_price <= Decimal("0"):
                raise ValueError("realized_price must be positive")
            shadow_db = self._paths[RuntimeMode.SHADOW_ONLINE].shadow_predictions_db_path
            if shadow_db is None:
                raise ModeIsolationError("Shadow predictions database path is not configured.")
            now = settled_at_utc or datetime.now(UTC)
            with closing(sqlite3.connect(str(shadow_db), timeout=15.0)) as conn:
                row = conn.execute(
                    "SELECT symbol, side, predicted_direction, reference_price, signal_id, "
                    "created_at_utc FROM shadow_predictions WHERE prediction_id = ?",
                    (prediction_id,),
                ).fetchone()
                if row is None:
                    raise KeyError(f"Shadow prediction not found: {prediction_id}")
                ref_px = Decimal(str(row[3]))
                direction = str(row[2])
                change_pct = ((realized_price - ref_px) / ref_px).quantize(
                    _Q6, rounding=ROUND_HALF_UP
                )
                if direction == "UP":
                    correct = realized_price > ref_px
                elif direction == "DOWN":
                    correct = realized_price < ref_px
                else:
                    correct = realized_price == ref_px

                conn.execute(
                    "UPDATE shadow_predictions SET realized_price = ?, realized_change_pct = ?, "
                    "direction_correct = ?, status = 'SETTLED', settled_at_utc = ? "
                    "WHERE prediction_id = ?",
                    (
                        str(realized_price),
                        str(change_pct),
                        int(correct),
                        now.isoformat(),
                        prediction_id,
                    ),
                )
                conn.commit()
            return {
                "prediction_id": prediction_id,
                "mode": RuntimeMode.SHADOW_ONLINE.value,
                "broker_order_submitted": False,
                "symbol": str(row[0]),
                "side": str(row[1]),
                "predicted_direction": direction,
                "reference_price": str(ref_px),
                "realized_price": str(realized_price),
                "realized_change_pct": str(change_pct),
                "direction_correct": correct,
                "signal_id": str(row[4]),
                "status": "SETTLED",
                "created_at_utc": str(row[5]),
                "settled_at_utc": now.isoformat(),
            }

    def list_shadow_predictions(self, limit: int = 100) -> list[dict[str, object]]:
        """List shadow predictions and realized price comparisons."""
        with self._lock:
            shadow_db = self._paths[RuntimeMode.SHADOW_ONLINE].shadow_predictions_db_path
            if shadow_db is None or not shadow_db.exists():
                return []
            with closing(sqlite3.connect(str(shadow_db), timeout=15.0)) as conn:
                rows = conn.execute(
                    "SELECT prediction_id, symbol, side, predicted_direction, reference_price, "
                    "predicted_return_pct, realized_price, realized_change_pct, direction_correct, "
                    "signal_id, status, broker_order_submitted, notes, created_at_utc, "
                    "settled_at_utc FROM shadow_predictions ORDER BY created_at_utc ASC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [
                {
                    "prediction_id": str(r[0]),
                    "symbol": str(r[1]),
                    "side": str(r[2]),
                    "predicted_direction": str(r[3]),
                    "reference_price": str(r[4]),
                    "predicted_return_pct": str(r[5]) if r[5] is not None else None,
                    "realized_price": str(r[6]) if r[6] is not None else None,
                    "realized_change_pct": str(r[7]) if r[7] is not None else None,
                    "direction_correct": bool(r[8]) if r[8] is not None else None,
                    "signal_id": str(r[9]),
                    "status": str(r[10]),
                    "broker_order_submitted": bool(r[11]),
                    "notes": str(r[12]),
                    "created_at_utc": str(r[13]),
                    "settled_at_utc": str(r[14]) if r[14] is not None else None,
                }
                for r in rows
            ]

    # --- BROKER_PAPER read-only mirror & fail-closed write gate ---
    def load_broker_paper_mirror(self, snapshot_path: str | Path | None = None) -> dict[str, Any]:
        """Load longbridge_paper_snapshot.json into a strictly read-only BROKER_PAPER view."""
        with self._lock:
            target = (
                Path(snapshot_path).expanduser().resolve(strict=False)
                if snapshot_path is not None
                else (self.state_dir / "longbridge_paper_snapshot.json")
            )
            write_blocked = not self.paper_write_enabled
            if not target.is_file():
                return {
                    "available": False,
                    "mode": RuntimeMode.BROKER_PAPER.value,
                    "read_only": True,
                    "write_execution_blocked": write_blocked,
                    "write_calls_made": 0,
                    "balances": [],
                    "holdings": [],
                    "sync_summary": {},
                }
            try:
                raw = json.loads(target.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return {
                    "available": False,
                    "mode": RuntimeMode.BROKER_PAPER.value,
                    "read_only": True,
                    "write_execution_blocked": write_blocked,
                    "write_calls_made": 0,
                    "balances": [],
                    "holdings": [],
                    "sync_summary": {},
                }
            if not isinstance(raw, dict):
                return {
                    "available": False,
                    "mode": RuntimeMode.BROKER_PAPER.value,
                    "read_only": True,
                    "write_execution_blocked": write_blocked,
                    "write_calls_made": 0,
                    "balances": [],
                    "holdings": [],
                    "sync_summary": {},
                }
            return {
                "available": bool(raw.get("available", True)),
                "mode": RuntimeMode.BROKER_PAPER.value,
                "source_mode": str(raw.get("mode", "SHADOW_ONLINE_LOCAL_COPY")),
                "read_only": True,
                "write_execution_blocked": write_blocked,
                "write_calls_made": 0,
                "synced_at_utc": raw.get("synced_at_utc"),
                "masked_account_id": raw.get("masked_account_id"),
                "region": raw.get("region"),
                "balances": list(raw.get("balances", [])),
                "holdings": list(raw.get("holdings", [])),
                "sync_summary": dict(raw.get("sync_summary", {})),
            }

    def authorize_paper_run(self, authorization: PaperRunAuthorization | None) -> None:
        """Configure explicit PaperRunAuthorization (None resets to default disabled)."""
        with self._lock:
            self._paper_authorization = authorization

    def submit_broker_paper_order(
        self,
        req: PaperOrderRequest,
        *,
        authorization: PaperRunAuthorization | None = None,
        transport: PaperBrokerTransport | None = None,
        account_proof: PaperAccountProof | None = None,
        now_utc: datetime | None = None,
        gatekeeper: Any | None = None,
        approval_token: Any | None = None,
        signing_key: str | None = None,
    ) -> PaperOrderStatus:
        """Gate BROKER_PAPER write execution strictly through SafetyGatekeeper approval token + SinglePaperExecutionGateway."""
        from aqts_broker.contracts import (
            BrokerAuthorizationError,
            MockLongbridgePaperTransport,
            PaperRunAuthorization,
            SinglePaperExecutionGateway,
        )

        with self._lock:
            if self._active_mode != RuntimeMode.BROKER_PAPER:
                raise ModeIsolationError(
                    "BROKER_PAPER execution requires BROKER_PAPER active mode, "
                    f"got {self._active_mode.value}."
                )
            assert_no_offline_queue_replay(req.origin_mode, self._active_mode)
            if gatekeeper is None or approval_token is None:
                raise BrokerAuthorizationError(
                    "Order blocked (bypass protection #5): submit_broker_paper_order requires "
                    "SafetyGatekeeper and a single-use GatekeeperApprovalToken."
                )
            eff_now = now_utc or datetime.now(UTC)
            try:
                gatekeeper.consume_approval_token(
                    approval_token,
                    symbol=req.symbol,
                    side=req.side.value,
                    quantity=req.quantity,
                    order_price=req.limit_price,
                    signing_key=signing_key,
                    now_epoch=eff_now.timestamp(),
                )
            except PermissionError as exc:
                raise BrokerAuthorizationError(str(exc)) from exc
            auth = authorization or self._paper_authorization or PaperRunAuthorization()
            tx = transport or MockLongbridgePaperTransport()
            if hasattr(tx, "set_next_gatekeeper_token"):
                tx.set_next_gatekeeper_token(approval_token.to_header_value())
            gw = SinglePaperExecutionGateway(
                active_mode=self._active_mode,
                authorization=auth,
                transport=tx,
                account_proof=account_proof,
            )
            return gw.submit_order(req, eff_now)

    def close(self) -> None:
        """Close all cached per-mode OMS SQLite connections."""
        with self._lock:
            for oms in self._oms_cache.values():
                oms.close()
            self._oms_cache.clear()
