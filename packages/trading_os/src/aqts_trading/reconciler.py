"""Task 5: Broker vs Local Reconciliation Engine with separate qty/cash tolerances & 2-strike KillSwitch."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4

from aqts_risk.safety_foundation import SafetyGatekeeper


@dataclass(frozen=True)
class ReconciliationConfig:
    qty_tolerance_shares: int = 0
    cash_tolerance_abs: Decimal = Decimal("10.00")
    consecutive_mismatches_to_halt: int = 2

    def __post_init__(self) -> None:
        if self.qty_tolerance_shares < 0:
            raise ValueError("qty_tolerance_shares must be >= 0")
        if self.cash_tolerance_abs < Decimal("0"):
            raise ValueError("cash_tolerance_abs must be >= 0")
        if self.consecutive_mismatches_to_halt < 1:
            raise ValueError("consecutive_mismatches_to_halt must be >= 1")


@dataclass(frozen=True)
class ReconciliationResult:
    reconcile_id: str
    checked_at_utc: str
    matched: bool
    consecutive_mismatches: int
    kill_switch_triggered: bool
    position_diffs: tuple[dict[str, Any], ...]
    cash_diffs: tuple[dict[str, Any], ...]
    local_positions: dict[str, int]
    broker_positions: dict[str, int]
    local_cash: dict[str, str]
    broker_cash: dict[str, str]
    audit_id: str


class BrokerReconciler:
    """Reconciles local expected positions/cash against broker actuals; halts after N consecutive mismatches."""

    def __init__(
        self,
        gatekeeper: SafetyGatekeeper,
        *,
        config: ReconciliationConfig | None = None,
    ) -> None:
        self._gatekeeper = gatekeeper
        self._config = config or ReconciliationConfig()
        self._consecutive_mismatches = 0

    @property
    def consecutive_mismatches(self) -> int:
        return self._consecutive_mismatches

    def reconcile_once(
        self,
        *,
        local_positions: dict[str, int],
        broker_positions: dict[str, int],
        local_cash: dict[str, Decimal],
        broker_cash: dict[str, Decimal],
    ) -> ReconciliationResult:
        rec_id = f"RECON-{uuid4().hex[:10]}"
        now_iso = datetime.now(UTC).isoformat()

        norm_local_pos = {k.strip().upper(): int(v) for k, v in local_positions.items() if int(v) != 0}
        norm_broker_pos = {k.strip().upper(): int(v) for k, v in broker_positions.items() if int(v) != 0}
        all_syms = sorted(set(norm_local_pos) | set(norm_broker_pos))

        pos_diffs: list[dict[str, Any]] = []
        for sym in all_syms:
            lv = norm_local_pos.get(sym, 0)
            bv = norm_broker_pos.get(sym, 0)
            diff = abs(lv - bv)
            if diff > self._config.qty_tolerance_shares:
                pos_diffs.append(
                    {
                        "symbol": sym,
                        "local_qty": lv,
                        "broker_qty": bv,
                        "abs_diff": diff,
                        "tolerance": self._config.qty_tolerance_shares,
                    }
                )

        norm_local_cash = {k.strip().upper(): Decimal(str(v)) for k, v in local_cash.items()}
        norm_broker_cash = {k.strip().upper(): Decimal(str(v)) for k, v in broker_cash.items()}
        all_ccys = sorted(set(norm_local_cash) | set(norm_broker_cash))

        cash_diffs: list[dict[str, Any]] = []
        for ccy in all_ccys:
            lv = norm_local_cash.get(ccy, Decimal("0.00"))
            bv = norm_broker_cash.get(ccy, Decimal("0.00"))
            diff = abs(lv - bv)
            if diff > self._config.cash_tolerance_abs:
                cash_diffs.append(
                    {
                        "currency": ccy,
                        "local_cash": str(lv),
                        "broker_cash": str(bv),
                        "abs_diff": str(diff),
                        "tolerance": str(self._config.cash_tolerance_abs),
                    }
                )

        matched = len(pos_diffs) == 0 and len(cash_diffs) == 0
        if hasattr(self._gatekeeper, "set_reconcile_mismatched_symbols"):
            self._gatekeeper.set_reconcile_mismatched_symbols(
                {str(d["symbol"]).strip().upper() for d in pos_diffs}
            )
        if matched:
            self._consecutive_mismatches = 0
        else:
            self._consecutive_mismatches += 1

        ks_triggered = False
        if not matched and self._consecutive_mismatches >= self._config.consecutive_mismatches_to_halt:
            self._gatekeeper.trigger_kill_switch_with_cancel(
                f"BROKER_RECONCILIATION_MISMATCH_STREAK:{self._consecutive_mismatches}",
                actor="reconciler",
            )
            ks_triggered = True

        local_cash_str = {k: str(v) for k, v in norm_local_cash.items()}
        broker_cash_str = {k: str(v) for k, v in norm_broker_cash.items()}
        audit_id = self._gatekeeper.store.append_event(
            event_type="BROKER_RECONCILIATION",
            actor="reconciler",
            severity="ALERT" if not matched else "INFO",
            payload={
                "reconcile_id": rec_id,
                "matched": matched,
                "consecutive_mismatches": self._consecutive_mismatches,
                "kill_switch_triggered": ks_triggered,
                "qty_tolerance_shares": self._config.qty_tolerance_shares,
                "cash_tolerance_abs": str(self._config.cash_tolerance_abs),
                "local_positions": norm_local_pos,
                "broker_positions": norm_broker_pos,
                "local_cash": local_cash_str,
                "broker_cash": broker_cash_str,
                "position_diffs": pos_diffs,
                "cash_diffs": cash_diffs,
            },
        )

        return ReconciliationResult(
            reconcile_id=rec_id,
            checked_at_utc=now_iso,
            matched=matched,
            consecutive_mismatches=self._consecutive_mismatches,
            kill_switch_triggered=ks_triggered,
            position_diffs=tuple(pos_diffs),
            cash_diffs=tuple(cash_diffs),
            local_positions=norm_local_pos,
            broker_positions=norm_broker_pos,
            local_cash=local_cash_str,
            broker_cash=broker_cash_str,
            audit_id=audit_id,
        )
