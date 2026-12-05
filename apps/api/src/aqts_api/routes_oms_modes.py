"""V2 FastAPI router and MTM valuation helpers for OMS Schema V3 & 3-mode isolation."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from aqts_core.mode_manager import ModeIsolatedRuntimeManager
from aqts_core.runtime_mode import ModeIsolationError
from aqts_core.types import Currency, Market
from aqts_portfolio.multi_currency_ledger import PitFxRateTable
from aqts_trading.local_oms import LocalSimulationAccount
from aqts_trading.matching_engine import QuoteTick

_Q2 = Decimal("0.01")


class ModeSwitchRequest(BaseModel):
    mode: str


class MatchQuoteIn(BaseModel):
    bid: str | None = None
    ask: str | None = None
    last_price: str | None = None
    available_volume: int | None = None
    price_source: str = "MARKET_QUOTE"
    lot_size: int | None = None
    stamp_exempt: bool = False


class MatchRestingRequest(BaseModel):
    quotes: dict[str, MatchQuoteIn] | None = None
    price_basis: str = "MARKET_QUOTE"
    record_snapshot: bool = True


class ConvertFxRequest(BaseModel):
    from_currency: str
    to_currency: str
    amount: str
    fx_rate: str
    fx_source: str = "MANUAL_FX"


def _parse_decimal_strict(raw: str | int | float, field_name: str) -> Decimal:
    try:
        val = Decimal(str(raw))
    except (InvalidOperation, ValueError) as exc:
        raise HTTPException(status_code=400, detail=f"Invalid decimal for {field_name}") from exc
    if not val.is_finite():
        raise HTTPException(status_code=400, detail=f"Non-finite number for {field_name}")
    return val


def compute_true_sim_valuation(
    sim_account: LocalSimulationAccount,
    mark_prices: dict[str, Decimal] | None = None,
    fx_table: PitFxRateTable | None = None,
    price_basis: str = "MARKET_QUOTE",
) -> dict[str, Any]:
    """Compute real mark-to-market simulation valuation (never faking 0.00 unrealized PnL)."""
    now = datetime.now(UTC)
    ledger = sim_account.ledger
    base_ccy = ledger.base_currency
    fx = fx_table or sim_account.initial_fx_table

    needed_ccys: set[Currency] = set()
    for ccy in (Currency.USD, Currency.HKD):
        if ccy == base_ccy:
            continue
        if (
            ledger.cash.get(ccy, Decimal("0.00")) > Decimal("0.00")
            or sim_account.frozen_cash.get(ccy, Decimal("0.00")) > Decimal("0.00")
            or ledger.total_fees_by_currency.get(ccy, Decimal("0.00")) > Decimal("0.00")
            or any(
                lot.currency == ccy and (lot.quantity > 0 or lot.realized_pnl != Decimal("0.00"))
                for lot in ledger.positions.values()
            )
        ):
            needed_ccys.add(ccy)

    if needed_ccys and fx is None:
        raise LookupError(
            f"Missing FX table for non-base currency valuation (base={base_ccy.value})"
        )

    rates: dict[Currency, Decimal] = {base_ccy: Decimal("1.000000")}
    fx_rates_used: dict[str, str] = {}
    used_sources: set[str] = set()
    if fx is not None:
        for ccy in needed_ccys:
            q = fx.get_quote(ccy, base_ccy, now)
            rates[ccy] = q.rate
            fx_rates_used[f"{ccy.value}->{base_ccy.value}"] = str(q.rate)
            used_sources.add(q.source)

    available_cash: dict[str, str] = {}
    frozen_cash: dict[str, str] = {}
    total_cash: dict[str, str] = {}
    total_fees: dict[str, str] = {}
    cash_available_base = Decimal("0.00")
    cash_frozen_base = Decimal("0.00")
    total_fees_base = Decimal("0.00")

    for ccy in (Currency.USD, Currency.HKD):
        tot = ledger.cash.get(ccy, Decimal("0.00")).quantize(_Q2, rounding=ROUND_HALF_UP)
        frz = sim_account.frozen_cash.get(ccy, Decimal("0.00")).quantize(
            _Q2, rounding=ROUND_HALF_UP
        )
        avail = (tot - frz).quantize(_Q2, rounding=ROUND_HALF_UP)
        fees_c = ledger.total_fees_by_currency.get(ccy, Decimal("0.00")).quantize(
            _Q2, rounding=ROUND_HALF_UP
        )
        available_cash[ccy.value] = str(avail)
        frozen_cash[ccy.value] = str(frz)
        total_cash[ccy.value] = str(tot)
        total_fees[ccy.value] = str(fees_c)

        rate = rates.get(ccy, Decimal("1.000000"))
        cash_available_base += (avail * rate).quantize(_Q2, rounding=ROUND_HALF_UP)
        cash_frozen_base += (frz * rate).quantize(_Q2, rounding=ROUND_HALF_UP)
        total_fees_base += (fees_c * rate).quantize(_Q2, rounding=ROUND_HALF_UP)

    market_value_base = Decimal("0.00")
    unrealized_pnl_base = Decimal("0.00")
    realized_pnl_base = Decimal("0.00")
    any_stale = False
    lots_out: list[dict[str, Any]] = []

    for sym, lot in sorted(ledger.positions.items()):
        rate = rates.get(lot.currency, Decimal("1.000000"))
        realized_pnl_base += (lot.realized_pnl * rate).quantize(_Q2, rounding=ROUND_HALF_UP)
        frozen_qty = sim_account.frozen_positions.get(sym, 0)
        avail_qty = max(0, lot.quantity - frozen_qty)

        if lot.quantity > 0:
            if mark_prices is not None and sym in mark_prices:
                mark_px = mark_prices[sym]
                lot_stale = False
            else:
                mark_px = lot.avg_cost
                lot_stale = True
                any_stale = True
            mv_local = (Decimal(lot.quantity) * mark_px).quantize(_Q2, rounding=ROUND_HALF_UP)
            unr_local = (mv_local - lot.remaining_basis).quantize(_Q2, rounding=ROUND_HALF_UP)
            market_value_base += (mv_local * rate).quantize(_Q2, rounding=ROUND_HALF_UP)
            unrealized_pnl_base += (unr_local * rate).quantize(_Q2, rounding=ROUND_HALF_UP)
        else:
            mark_px = Decimal("0.0000")
            lot_stale = False
            mv_local = Decimal("0.00")
            unr_local = Decimal("0.00")

        lots_out.append(
            {
                "symbol": sym,
                "market": lot.market.value,
                "currency": lot.currency.value,
                "quantity": lot.quantity,
                "frozen_qty": frozen_qty,
                "available_qty": avail_qty,
                "avg_cost": str(lot.avg_cost),
                "mark_price": str(mark_px),
                "market_value": str(mv_local),
                "remaining_basis": str(lot.remaining_basis),
                "unrealized_pnl": str(unr_local),
                "realized_pnl": str(lot.realized_pnl),
                "stale_mark": lot_stale,
            }
        )

    nav_base = (cash_available_base + cash_frozen_base + market_value_base).quantize(
        _Q2, rounding=ROUND_HALF_UP
    )
    effective_basis = (
        price_basis if not any_stale or "STALE_MARK" in price_basis else f"{price_basis}+STALE_MARK"
    )
    fx_source_str = "+".join(sorted(used_sources)) if used_sources else "BASE_CURRENCY_ONLY"

    return {
        "mode": sim_account.runtime_mode,
        "base_currency": base_ccy.value,
        "nav_base": str(nav_base),
        "nav": str(nav_base),
        "cash_available_base": str(cash_available_base.quantize(_Q2, rounding=ROUND_HALF_UP)),
        "cash_frozen_base": str(cash_frozen_base.quantize(_Q2, rounding=ROUND_HALF_UP)),
        "available_cash": available_cash,
        "frozen_cash": frozen_cash,
        "total_cash": total_cash,
        "market_value_base": str(market_value_base.quantize(_Q2, rounding=ROUND_HALF_UP)),
        "exposure": str(market_value_base.quantize(_Q2, rounding=ROUND_HALF_UP)),
        "unrealized_pnl_base": str(unrealized_pnl_base.quantize(_Q2, rounding=ROUND_HALF_UP)),
        "unrealized_pnl": str(unrealized_pnl_base.quantize(_Q2, rounding=ROUND_HALF_UP)),
        "realized_pnl_base": str(realized_pnl_base.quantize(_Q2, rounding=ROUND_HALF_UP)),
        "realized_pnl": str(realized_pnl_base.quantize(_Q2, rounding=ROUND_HALF_UP)),
        "total_fees_base": str(total_fees_base.quantize(_Q2, rounding=ROUND_HALF_UP)),
        "total_fees": total_fees,
        "fx_source": fx_source_str,
        "fx_rates_used": fx_rates_used,
        "price_basis": effective_basis,
        "stale_mark": any_stale,
        "lots": lots_out,
    }


def create_oms_modes_router(
    *,
    mode_manager: ModeIsolatedRuntimeManager,
    get_sim_account: Callable[[], LocalSimulationAccount] | None = None,
    get_mark_prices: Callable[[], dict[str, Decimal]] | None = None,
    get_fx_table: Callable[[], PitFxRateTable | None] | None = None,
    get_price_basis: Callable[[], str] | None = None,
    record_risk_event: Callable[[str, dict[str, Any]], None] | None = None,
    include_valuation_route: bool = False,
) -> APIRouter:
    """Create mountable FastAPI APIRouter for V2 runtime modes & Schema V3 OMS ledger routes."""
    router = APIRouter()

    def _sim() -> LocalSimulationAccount:
        return get_sim_account() if get_sim_account is not None else mode_manager.get_oms()

    def _marks() -> dict[str, Decimal]:
        return get_mark_prices() if get_mark_prices is not None else {}

    def _fx() -> PitFxRateTable | None:
        return (
            get_fx_table() if get_fx_table is not None else mode_manager.get_oms().initial_fx_table
        )

    def _basis() -> str:
        return get_price_basis() if get_price_basis is not None else "MARKET_QUOTE"

    @router.get("/api/mode")
    def get_runtime_mode() -> dict[str, Any]:
        paths = mode_manager.paths_for()
        return {
            "active_mode": mode_manager.active_mode.value,
            "allowed_modes": ["OFFLINE_REPLAY", "SHADOW_ONLINE", "BROKER_PAPER"],
            "mode_root": str(paths.root_dir),
            "oms_db_path": str(paths.oms_db_path),
            "state_db_path": str(paths.state_db_path),
            "live_trading_allowed": False,
            "broker_paper_write_enabled": mode_manager.paper_write_enabled,
        }

    @router.post("/api/mode")
    def switch_runtime_mode(req: ModeSwitchRequest) -> dict[str, Any]:
        try:
            paths = mode_manager.switch_mode(req.mode)
        except ModeIsolationError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        if record_risk_event is not None:
            record_risk_event("RUNTIME_MODE_SWITCHED", {"active_mode": paths.mode.value})
        return {
            "active_mode": paths.mode.value,
            "mode_root": str(paths.root_dir),
            "oms_db_path": str(paths.oms_db_path),
            "state_db_path": str(paths.state_db_path),
            "live_trading_allowed": False,
            "broker_paper_write_enabled": mode_manager.paper_write_enabled,
        }

    @router.get("/api/mode/broker-paper/mirror")
    def get_broker_paper_mirror() -> dict[str, Any]:
        return mode_manager.load_broker_paper_mirror()

    @router.post("/api/sim/orders/{client_order_id}/cancel")
    def cancel_sim_order(client_order_id: str) -> dict[str, Any]:
        sim = _sim()
        try:
            order = sim.cancel_order(client_order_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {
            "client_order_id": order.client_order_id,
            "symbol": order.symbol,
            "market": order.market.value,
            "side": order.side.value,
            "order_type": order.order_type.value,
            "quantity": order.requested_qty,
            "filled_qty": order.filled_qty,
            "remaining_qty": order.remaining_qty,
            "price": str(order.limit_or_ref_price),
            "frozen_amount": str(order.frozen_amount),
            "status": order.state.value,
            "reason": order.reason,
            "available_cash": {
                ccy.value: str(sim.available_cash(ccy)) for ccy in (Currency.USD, Currency.HKD)
            },
            "frozen_cash": {k.value: str(v) for k, v in sim.frozen_cash.items()},
            "frozen_positions": dict(sim.frozen_positions),
        }

    @router.get("/api/sim/fills")
    def list_sim_fills(
        client_order_id: str | None = None,
        limit: int = Query(default=200, ge=1, le=1000),
    ) -> dict[str, Any]:
        sim = _sim()
        fills = sim.get_fills(client_order_id=client_order_id, limit=limit)
        return {"mode": sim.runtime_mode, "count": len(fills), "fills": fills}

    @router.get("/api/sim/ledger")
    def list_sim_ledger(
        tx_group_id: str | None = None,
        limit: int = Query(default=500, ge=1, le=2000),
    ) -> dict[str, Any]:
        sim = _sim()
        entries = sim.get_ledger_entries(tx_group_id=tx_group_id, limit=limit)
        invariants = sim.verify_double_entry_invariants()
        return {
            "mode": sim.runtime_mode,
            "invariants": invariants,
            "count": len(entries),
            "entries": entries,
        }

    @router.get("/api/sim/nav-history")
    def list_sim_nav_history(
        limit: int = Query(default=500, ge=1, le=2000),
    ) -> dict[str, Any]:
        sim = _sim()
        history = sim.get_nav_history(limit=limit)
        return {"mode": sim.runtime_mode, "count": len(history), "history": history}

    @router.post("/api/sim/match-resting")
    def match_sim_resting_orders(
        req: MatchRestingRequest | None = None,
    ) -> dict[str, Any]:
        req = req or MatchRestingRequest()
        sim = _sim()
        now = datetime.now(UTC)
        ticks: dict[str, QuoteTick | dict[str, object]] = {}
        marks = _marks()

        if req.quotes:
            for sym, q in req.quotes.items():
                mkt = Market.HK if sym.upper().endswith(".HK") else Market.US
                ccy = Currency.HKD if mkt == Market.HK else Currency.USD
                bid = _parse_decimal_strict(q.bid, "bid") if q.bid is not None else None
                ask = _parse_decimal_strict(q.ask, "ask") if q.ask is not None else None
                last_px = (
                    _parse_decimal_strict(q.last_price, "last_price")
                    if q.last_price is not None
                    else marks.get(sym)
                )
                ticks[sym] = QuoteTick(
                    symbol=sym,
                    market=mkt,
                    currency=ccy,
                    bid=bid,
                    ask=ask,
                    last_price=last_px,
                    available_volume=q.available_volume,
                    quote_ts_utc=now,
                    price_source=q.price_source,
                    lot_size=q.lot_size,
                    stamp_exempt=q.stamp_exempt,
                )
                if last_px is not None:
                    marks[sym] = last_px
                elif ask is not None:
                    marks[sym] = ask
                elif bid is not None:
                    marks[sym] = bid
        else:
            for sym, px in marks.items():
                mkt = Market.HK if sym.upper().endswith(".HK") else Market.US
                ccy = Currency.HKD if mkt == Market.HK else Currency.USD
                ticks[sym] = QuoteTick(
                    symbol=sym,
                    market=mkt,
                    currency=ccy,
                    last_price=px,
                    quote_ts_utc=now,
                    price_source=req.price_basis,
                )

        fx = _fx()
        fills = sim.match_resting_orders(ticks, fx_table=fx)
        snapshot = None
        if req.record_snapshot:
            snapshot = sim.record_nav_snapshot(marks, fx_table=fx, price_basis=req.price_basis)
        valuation = compute_true_sim_valuation(
            sim,
            mark_prices=marks,
            fx_table=fx,
            price_basis=req.price_basis,
        )
        return {
            "matched_count": len(fills),
            "fills": fills,
            "snapshot": snapshot,
            "valuation": valuation,
        }

    @router.post("/api/sim/convert-fx")
    def convert_sim_fx(req: ConvertFxRequest) -> dict[str, Any]:
        sim = _sim()
        try:
            from_ccy = Currency(req.from_currency.strip().upper())
            to_ccy = Currency(req.to_currency.strip().upper())
        except ValueError as exc:
            raise HTTPException(
                status_code=400, detail=f"Unsupported currency in FX conversion: {exc}"
            ) from exc
        amt = _parse_decimal_strict(req.amount, "amount")
        rate = _parse_decimal_strict(req.fx_rate, "fx_rate")
        try:
            return sim.convert_fx(from_ccy, to_ccy, amt, rate, fx_source=req.fx_source)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    if include_valuation_route:

        @router.get("/api/sim/valuation")
        def get_true_sim_valuation() -> dict[str, Any]:
            sim = _sim()
            try:
                return compute_true_sim_valuation(
                    sim,
                    mark_prices=_marks(),
                    fx_table=_fx(),
                    price_basis=_basis(),
                )
            except LookupError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

    return router


__all__ = [
    "ConvertFxRequest",
    "MatchQuoteIn",
    "MatchRestingRequest",
    "ModeSwitchRequest",
    "compute_true_sim_valuation",
    "create_oms_modes_router",
]
