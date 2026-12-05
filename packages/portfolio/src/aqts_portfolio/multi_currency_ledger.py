"""Multi-symbol, multi-currency (USD/HKD) Decimal portfolio ledger with strict PIT FX."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from aqts_core.types import Currency, Market, Side, Signal, require_decimal, require_tz_aware

Q2 = Decimal("0.01")
Q4 = Decimal("0.0001")
Q6 = Decimal("0.000001")
VALID_PIT_STATUSES = ("VERIFIED", "SCHEDULE_DERIVED_CONSERVATIVE", "PIT_UNVERIFIED")


class MissingFxRateError(KeyError, ValueError):
    """Raised when a required PIT FX rate is missing (KeyError, LookupError, and ValueError)."""

    def __str__(self) -> str:
        return ValueError.__str__(self)


class StaleFxRateError(MissingFxRateError):
    """Raised when the latest PIT-visible FX quote exceeds the configured max staleness."""


class PitFxUnverifiedError(MissingFxRateError):
    """Raised when strict PIT verification rejects quotes without reliable release timestamps."""


@dataclass(frozen=True)
class FxRateQuote:
    from_currency: Currency
    to_currency: Currency
    rate: Decimal
    available_at_utc: datetime
    source: str
    observation_date: date | None = None
    source_url: str = ""
    retrieval_time_utc: datetime | None = None
    data_version: str = ""
    pit_status: str = "VERIFIED"

    def __post_init__(self) -> None:
        require_tz_aware(self.available_at_utc, "available_at_utc")
        require_decimal(self.rate, "rate")
        if self.rate <= Decimal("0"):
            raise ValueError("FX rate must be positive")
        if not self.source.strip():
            raise ValueError("FX quote source must not be empty")
        if self.pit_status not in VALID_PIT_STATUSES:
            raise ValueError(f"Invalid pit_status: {self.pit_status!r}")
        if self.retrieval_time_utc is not None:
            require_tz_aware(self.retrieval_time_utc, "retrieval_time_utc")


class PitFxRateTable:
    """Strict Point-in-Time FX table with optional staleness & PIT verification enforcement."""

    def __init__(
        self,
        quotes: tuple[FxRateQuote, ...] = (),
        *,
        max_staleness: timedelta | None = None,
        reject_unverified: bool = False,
        data_version: str = "",
        pit_verification_level: str = "VERIFIED",
    ) -> None:
        if max_staleness is not None and max_staleness <= timedelta(0):
            raise ValueError("max_staleness must be positive")
        if pit_verification_level not in VALID_PIT_STATUSES:
            raise ValueError(f"Invalid pit_verification_level: {pit_verification_level!r}")
        self._quotes = quotes
        self.max_staleness = max_staleness
        self.reject_unverified = reject_unverified
        self.data_version = data_version
        self.pit_verification_level = pit_verification_level

    def get_quote(self, from_ccy: Currency, to_ccy: Currency, as_of_utc: datetime) -> FxRateQuote:
        require_tz_aware(as_of_utc, "as_of_utc")
        if from_ccy == to_ccy:
            return FxRateQuote(
                from_currency=from_ccy,
                to_currency=to_ccy,
                rate=Decimal("1.000000"),
                available_at_utc=as_of_utc,
                source="IDENTITY",
                pit_status="VERIFIED",
            )
        candidates = [
            q
            for q in self._quotes
            if q.from_currency == from_ccy
            and q.to_currency == to_ccy
            and q.available_at_utc <= as_of_utc
        ]
        if not candidates:
            raise MissingFxRateError(
                f"No PIT FX rate available for {from_ccy.value}->{to_ccy.value} at {as_of_utc}; "
                "default 1:1 conversion is prohibited."
            )
        best = max(candidates, key=lambda q: q.available_at_utc)
        if self.reject_unverified and best.pit_status == "PIT_UNVERIFIED":
            raise PitFxUnverifiedError(
                f"FX quote for {from_ccy.value}->{to_ccy.value} from {best.source!r} is "
                "PIT_UNVERIFIED (missing release provenance) and rejected in strict PIT mode."
            )
        if self.max_staleness is not None:
            age = as_of_utc - best.available_at_utc
            if age > self.max_staleness:
                raise StaleFxRateError(
                    f"Stale FX for {from_ccy.value}->{to_ccy.value} at {as_of_utc.isoformat()}: "
                    f"latest quote at {best.available_at_utc.isoformat()} is {age} old "
                    f"(exceeds max_staleness={self.max_staleness})."
                )
        return best

    def get_rate(self, from_ccy: Currency, to_ccy: Currency, as_of_utc: datetime) -> Decimal:
        return self.get_quote(from_ccy, to_ccy, as_of_utc).rate


@dataclass
class PositionLot:
    symbol: str
    market: Market
    currency: Currency
    quantity: int = 0
    avg_cost: Decimal = Decimal("0.0000")
    realized_pnl: Decimal = Decimal("0.00")
    remaining_basis: Decimal = Decimal("0.00")


@dataclass(frozen=True)
class DividendReceivable:
    symbol: str
    currency: Currency
    amount: Decimal
    ex_date: date
    pay_date: date


@dataclass(frozen=True)
class _LedgerEvent:
    """Append-only raw event record used for independent conservation replay (CLAUDE-AUDIT-006)."""

    kind: str  # DEPOSIT | FILL | SPLIT | DIVIDEND_EX | DIVIDEND_SETTLE
    currency: Currency | None = None
    symbol: str = ""
    side: Side | None = None
    quantity: int = 0
    price_or_value: Decimal = Decimal("0.00")
    explicit_fees: Decimal = Decimal("0.00")
    opening_basis: Decimal | None = None
    event_date: date | None = None
    pay_date: date | None = None


@dataclass(frozen=True)
class DailyPortfolioSnapshot:
    as_of_utc: datetime
    market_date: date
    base_currency: Currency
    cash_by_currency: dict[str, str]
    receivables_base: Decimal
    market_value_base: Decimal
    total_cash_base: Decimal
    nav_base: Decimal
    weights_by_symbol: dict[str, Decimal]
    cash_ratio: Decimal
    accounting_error: Decimal
    fx_source: str = "BASE_CURRENCY_ONLY"
    fx_rates_used: dict[str, str] = field(default_factory=dict)
    fx_sources_by_pair: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class SignalConflict:
    symbol: str
    sides: tuple[str, ...]
    message: str


def detect_signal_conflicts(signals: tuple[Signal, ...]) -> tuple[SignalConflict, ...]:
    """Detect contradictory BUY vs SELL signals for the same symbol on the same timestamp."""
    by_sym: dict[str, set[Side]] = {}
    for sig in signals:
        if sig.side in (Side.BUY, Side.SELL):
            by_sym.setdefault(sig.symbol, set()).add(sig.side)
    conflicts: list[SignalConflict] = []
    for sym, sides in sorted(by_sym.items()):
        if Side.BUY in sides and Side.SELL in sides:
            conflicts.append(
                SignalConflict(
                    symbol=sym,
                    sides=tuple(sorted(s.value for s in sides)),
                    message=f"Conflicting BUY/SELL signals for {sym}; execution blocked.",
                )
            )
    return tuple(conflicts)


@dataclass
class MultiCurrencyPortfolioLedger:
    """Tracks USD/HKD cash, positions, fees, dividends, and independent conservation."""

    base_currency: Currency = Currency.USD
    cash: dict[Currency, Decimal] = field(default_factory=dict)
    positions: dict[str, PositionLot] = field(default_factory=dict)
    total_fees_by_currency: dict[Currency, Decimal] = field(default_factory=dict)
    receivables: list[DividendReceivable] = field(default_factory=list)
    total_dividends_paid_by_currency: dict[Currency, Decimal] = field(default_factory=dict)
    _events: list[_LedgerEvent] = field(default_factory=list, repr=False)

    def __post_init__(self) -> None:
        for ccy in (Currency.USD, Currency.HKD, self.base_currency):
            self.cash.setdefault(ccy, Decimal("0.00"))
            self.total_fees_by_currency.setdefault(ccy, Decimal("0.00"))
            self.total_dividends_paid_by_currency.setdefault(ccy, Decimal("0.00"))

    def deposit(self, currency: Currency, amount: Decimal) -> None:
        require_decimal(amount, "amount")
        if amount < Decimal("0"):
            raise ValueError("Deposit must be non-negative")
        q_amt = amount.quantize(Q2, rounding=ROUND_HALF_UP)
        self.cash[currency] = (self.cash[currency] + q_amt).quantize(Q2, rounding=ROUND_HALF_UP)
        self._events.append(_LedgerEvent(kind="DEPOSIT", currency=currency, price_or_value=q_amt))

    def apply_fill(
        self,
        symbol: str,
        market: Market,
        currency: Currency,
        side: Side,
        quantity: int,
        fill_price: Decimal,
        explicit_fees: Decimal,
    ) -> Decimal:
        """Apply a simulated fill. Prohibits negative cash, unauthorized leverage, or shorting."""
        if quantity <= 0:
            raise ValueError("quantity must be > 0")
        require_decimal(fill_price, "fill_price")
        require_decimal(explicit_fees, "explicit_fees")
        if fill_price <= Decimal("0"):
            raise ValueError("fill_price must be > 0")
        if explicit_fees < Decimal("0"):
            raise ValueError("explicit_fees must be >= 0")
        gross = (Decimal(quantity) * fill_price).quantize(Q2, rounding=ROUND_HALF_UP)
        existing_lot = self.positions.get(symbol)
        if existing_lot is not None and (
            existing_lot.currency != currency or existing_lot.market != market
        ):
            raise ValueError(
                f"Instrument currency/market mismatch for {symbol}: "
                f"expected ({existing_lot.market.value}, {existing_lot.currency.value}), "
                f"got ({market.value}, {currency.value})"
            )
        lot = self.positions.setdefault(symbol, PositionLot(symbol, market, currency))
        realized_delta = Decimal("0.00")

        if side == Side.BUY:
            total_outflow = (gross + explicit_fees).quantize(Q2, rounding=ROUND_HALF_UP)
            if total_outflow > self.cash[currency]:
                raise ValueError(
                    f"Insufficient {currency.value} cash: need {total_outflow}, "
                    f"have {self.cash[currency]}"
                )
            lot.remaining_basis += gross
            new_qty = lot.quantity + quantity
            new_avg = (lot.remaining_basis / Decimal(new_qty)).quantize(Q4, rounding=ROUND_HALF_UP)
            lot.quantity = new_qty
            lot.avg_cost = new_avg
            self.cash[currency] = (self.cash[currency] - total_outflow).quantize(
                Q2, rounding=ROUND_HALF_UP
            )
        elif side == Side.SELL:
            if quantity > lot.quantity:
                raise ValueError(
                    f"Over-selling prohibited: sell {quantity} > held {lot.quantity} for {symbol}"
                )
            proceeds = (gross - explicit_fees).quantize(Q2, rounding=ROUND_HALF_UP)
            cost_sold = (lot.remaining_basis * quantity / lot.quantity).quantize(
                Q2, rounding=ROUND_HALF_UP
            )
            lot.remaining_basis -= cost_sold
            realized_delta = (proceeds - cost_sold).quantize(Q2, rounding=ROUND_HALF_UP)
            lot.realized_pnl = (lot.realized_pnl + realized_delta).quantize(
                Q2, rounding=ROUND_HALF_UP
            )
            lot.quantity -= quantity
            if lot.quantity == 0:
                lot.avg_cost = Decimal("0.0000")
            else:
                lot.avg_cost = (lot.remaining_basis / lot.quantity).quantize(
                    Q4, rounding=ROUND_HALF_UP
                )
            self.cash[currency] = (self.cash[currency] + proceeds).quantize(
                Q2, rounding=ROUND_HALF_UP
            )
        else:
            raise ValueError(f"Unsupported fill side: {side}")

        self.total_fees_by_currency[currency] = (
            self.total_fees_by_currency[currency] + explicit_fees
        ).quantize(Q2, rounding=ROUND_HALF_UP)
        self._events.append(
            _LedgerEvent(
                kind="FILL",
                currency=currency,
                symbol=symbol,
                side=side,
                quantity=quantity,
                price_or_value=fill_price,
                explicit_fees=explicit_fees,
            )
        )
        return realized_delta

    def apply_split(self, symbol: str, ratio: Decimal) -> None:
        lot = self.positions.get(symbol)
        if lot is None or lot.quantity == 0:
            return
        if ratio <= Decimal("0"):
            raise ValueError(f"split ratio must be positive, got {ratio}")
        exact_qty = Decimal(lot.quantity) * ratio
        if exact_qty != exact_qty.to_integral_value():
            # Rounding would create/destroy shares and distort cost basis; cash-in-lieu is not
            # modelled in V0.1, so fail closed instead of silently misstating the position.
            raise ValueError(
                f"Fractional shares after split {ratio} for {symbol} ({exact_qty}); "
                "cash-in-lieu is unsupported (CLAUDE-AUDIT-005)"
            )
        new_qty = int(exact_qty)
        if new_qty > 0:
            lot.avg_cost = (lot.remaining_basis / new_qty).quantize(Q4, rounding=ROUND_HALF_UP)
        lot.quantity = new_qty
        self._events.append(_LedgerEvent(kind="SPLIT", symbol=symbol, price_or_value=ratio))

    def record_dividend_ex_date(
        self, symbol: str, per_share: Decimal, ex_date: date, pay_date: date
    ) -> Decimal:
        lot = self.positions.get(symbol)
        if lot is None or lot.quantity <= 0:
            return Decimal("0.00")
        amount = (Decimal(lot.quantity) * per_share).quantize(Q2, rounding=ROUND_HALF_UP)
        if pay_date <= ex_date:
            self.cash[lot.currency] = (self.cash[lot.currency] + amount).quantize(
                Q2, rounding=ROUND_HALF_UP
            )
            self.total_dividends_paid_by_currency[lot.currency] = (
                self.total_dividends_paid_by_currency[lot.currency] + amount
            ).quantize(Q2, rounding=ROUND_HALF_UP)
        else:
            self.receivables.append(
                DividendReceivable(symbol, lot.currency, amount, ex_date, pay_date)
            )
        self._events.append(
            _LedgerEvent(
                kind="DIVIDEND_EX",
                currency=lot.currency,
                symbol=symbol,
                price_or_value=amount,
                event_date=ex_date,
                pay_date=pay_date,
            )
        )
        return amount

    def settle_dividends_on(self, current_date: date) -> Decimal:
        paid_total = Decimal("0.00")
        remaining: list[DividendReceivable] = []
        for rec in self.receivables:
            if rec.pay_date <= current_date:
                self.cash[rec.currency] = (self.cash[rec.currency] + rec.amount).quantize(
                    Q2, rounding=ROUND_HALF_UP
                )
                self.total_dividends_paid_by_currency[rec.currency] = (
                    self.total_dividends_paid_by_currency[rec.currency] + rec.amount
                ).quantize(Q2, rounding=ROUND_HALF_UP)
                paid_total += rec.amount
            else:
                remaining.append(rec)
        self.receivables = remaining
        self._events.append(_LedgerEvent(kind="DIVIDEND_SETTLE", event_date=current_date))
        return paid_total

    def record_restored_opening_state(self) -> None:
        """Seed independent conservation replay log after restoring persisted SQLite state."""
        self._events.clear()
        for ccy, amt in self.cash.items():
            if amt > Decimal("0.00"):
                self._events.append(_LedgerEvent(kind="DEPOSIT", currency=ccy, price_or_value=amt))
        for sym, lot in sorted(self.positions.items()):
            if lot.quantity > 0:
                gross = lot.remaining_basis
                self._events.append(
                    _LedgerEvent(kind="DEPOSIT", currency=lot.currency, price_or_value=gross)
                )
                self._events.append(
                    _LedgerEvent(
                        kind="OPENING_POSITION",
                        opening_basis=gross,
                        currency=lot.currency,
                        symbol=sym,
                        side=Side.BUY,
                        quantity=lot.quantity,
                        price_or_value=lot.avg_cost,
                        explicit_fees=Decimal("0.00"),
                    )
                )

    def _replay_conservation_error_base(
        self,
        as_of_utc: datetime,
        prices_by_symbol: dict[str, Decimal],
        fx_table: PitFxRateTable,
    ) -> Decimal:
        """Independently replay raw events per currency (CLAUDE-AUDIT-006):
        Deposits + GrossRealizedPnL + UnrealizedPnL + DividendsAccrued - ExplicitFees
        must equal Cash + Receivables + MarketValue in each currency (exact to 0.00).
        """
        deposits: dict[Currency, Decimal] = {
            Currency.USD: Decimal("0.00"),
            Currency.HKD: Decimal("0.00"),
        }
        gross_realized: dict[Currency, Decimal] = {
            Currency.USD: Decimal("0.00"),
            Currency.HKD: Decimal("0.00"),
        }
        dividends_accrued: dict[Currency, Decimal] = {
            Currency.USD: Decimal("0.00"),
            Currency.HKD: Decimal("0.00"),
        }
        fees: dict[Currency, Decimal] = {
            Currency.USD: Decimal("0.00"),
            Currency.HKD: Decimal("0.00"),
        }

        qty_by_sym: dict[str, int] = {}
        cost_basis_by_sym: dict[str, Decimal] = {}
        ccy_by_sym: dict[str, Currency] = {}

        for ev in self._events:
            if ev.kind == "DEPOSIT" and ev.currency is not None:
                deposits[ev.currency] = (deposits[ev.currency] + ev.price_or_value).quantize(
                    Q2, rounding=ROUND_HALF_UP
                )
            elif ev.kind in ("FILL", "OPENING_POSITION") and ev.currency is not None:
                gross = (Decimal(ev.quantity) * ev.price_or_value).quantize(
                    Q2, rounding=ROUND_HALF_UP
                )
                if ev.opening_basis is not None:
                    gross = ev.opening_basis
                ccy_by_sym[ev.symbol] = ev.currency
                fees[ev.currency] = (fees[ev.currency] + ev.explicit_fees).quantize(
                    Q2, rounding=ROUND_HALF_UP
                )
                if ev.side == Side.BUY:
                    old_qty = qty_by_sym.get(ev.symbol, 0)
                    qty_by_sym[ev.symbol] = old_qty + ev.quantity
                    cost_basis_by_sym[ev.symbol] = (
                        cost_basis_by_sym.get(ev.symbol, Decimal("0.00")) + gross
                    )
                elif ev.side == Side.SELL:
                    held = qty_by_sym.get(ev.symbol, 0)
                    basis = cost_basis_by_sym.get(ev.symbol, Decimal("0.00"))
                    cost_sold = (
                        (basis * Decimal(ev.quantity) / Decimal(held)).quantize(
                            Q2, rounding=ROUND_HALF_UP
                        )
                        if held > 0
                        else Decimal("0.00")
                    )
                    gross_realized[ev.currency] = (
                        gross_realized[ev.currency] + (gross - cost_sold)
                    ).quantize(Q2, rounding=ROUND_HALF_UP)
                    qty_by_sym[ev.symbol] = held - ev.quantity
                    cost_basis_by_sym[ev.symbol] = (
                        Decimal("0.00") if qty_by_sym[ev.symbol] == 0 else basis - cost_sold
                    )
            elif ev.kind == "SPLIT":
                held = qty_by_sym.get(ev.symbol, 0)
                if held > 0:
                    qty_by_sym[ev.symbol] = int(Decimal(held) * ev.price_or_value)
            elif ev.kind == "DIVIDEND_EX" and ev.currency is not None:
                dividends_accrued[ev.currency] = (
                    dividends_accrued[ev.currency] + ev.price_or_value
                ).quantize(Q2, rounding=ROUND_HALF_UP)

        unrealized: dict[Currency, Decimal] = {
            Currency.USD: Decimal("0.00"),
            Currency.HKD: Decimal("0.00"),
        }
        for sym in qty_by_sym.keys() | self.positions.keys():
            lot = self.positions.get(sym)
            qty = qty_by_sym.get(sym, 0)
            if qty != (lot.quantity if lot else 0) or (
                qty
                and lot
                and (
                    lot.remaining_basis != cost_basis_by_sym[sym]
                    or lot.avg_cost
                    != (cost_basis_by_sym[sym] / qty).quantize(Q4, rounding=ROUND_HALF_UP)
                    or lot.currency != ccy_by_sym[sym]
                )
            ):
                raise AssertionError(f"Portfolio accounting conservation error: position {sym}")
        for sym, qty in qty_by_sym.items():
            if qty > 0:
                ccy = ccy_by_sym[sym]
                mv_local = (Decimal(qty) * prices_by_symbol[sym]).quantize(
                    Q2, rounding=ROUND_HALF_UP
                )
                unrealized[ccy] = (unrealized[ccy] + mv_local - cost_basis_by_sym[sym]).quantize(
                    Q2, rounding=ROUND_HALF_UP
                )

        # Compare replayed native equity vs ledger native (cash + receivables + mv) per currency
        for ccy in (Currency.USD, Currency.HKD):
            replayed_equity = (
                deposits[ccy]
                + gross_realized[ccy]
                + unrealized[ccy]
                + dividends_accrued[ccy]
                - fees[ccy]
            ).quantize(Q2, rounding=ROUND_HALF_UP)
            ledger_rec = sum(
                (r.amount for r in self.receivables if r.currency == ccy), Decimal("0.00")
            )
            ledger_mv = sum(
                (
                    (Decimal(lot.quantity) * prices_by_symbol[sym]).quantize(
                        Q2, rounding=ROUND_HALF_UP
                    )
                    for sym, lot in self.positions.items()
                    if lot.quantity > 0 and lot.currency == ccy
                ),
                Decimal("0.00"),
            )
            ledger_equity = (self.cash[ccy] + ledger_rec + ledger_mv).quantize(
                Q2, rounding=ROUND_HALF_UP
            )
            diff_local = abs(ledger_equity - replayed_equity).quantize(Q2, rounding=ROUND_HALF_UP)
            if diff_local != Decimal("0.00"):
                raise AssertionError(f"Portfolio accounting conservation error: {ccy} {diff_local}")
        return Decimal("0.00")

    def snapshot(
        self,
        as_of_utc: datetime,
        market_date: date,
        prices_by_symbol: dict[str, Decimal],
        fx_table: PitFxRateTable,
    ) -> DailyPortfolioSnapshot:
        require_tz_aware(as_of_utc, "as_of_utc")
        fx_rates_used: dict[str, str] = {}
        fx_sources_by_pair: dict[str, str] = {}
        used_sources: set[str] = set()

        def _convert_quote(from_ccy: Currency) -> Decimal:
            quote = fx_table.get_quote(from_ccy, self.base_currency, as_of_utc)
            if from_ccy != self.base_currency:
                pair = f"{from_ccy.value}->{self.base_currency.value}"
                fx_rates_used[pair] = str(quote.rate)
                fx_sources_by_pair[pair] = quote.source
                used_sources.add(quote.source)
            return quote.rate

        total_cash_base = Decimal("0.00")
        for ccy, amt in self.cash.items():
            if amt < Decimal("0"):
                raise AssertionError(f"Negative cash detected in {ccy.value}: {amt}")
            if amt > Decimal("0"):
                rate = _convert_quote(ccy)
                total_cash_base += (amt * rate).quantize(Q2, rounding=ROUND_HALF_UP)

        receivables_base = Decimal("0.00")
        for rec in self.receivables:
            rate = _convert_quote(rec.currency)
            receivables_base += (rec.amount * rate).quantize(Q2, rounding=ROUND_HALF_UP)

        mv_by_sym: dict[str, Decimal] = {}
        total_mv_base = Decimal("0.00")
        for sym, lot in sorted(self.positions.items()):
            if lot.quantity <= 0:
                continue
            if sym not in prices_by_symbol:
                raise KeyError(
                    f"Missing mark-to-market price for open position {sym} on {market_date}"
                )
            px = prices_by_symbol[sym]
            rate = _convert_quote(lot.currency)
            mv_base = (Decimal(lot.quantity) * px * rate).quantize(Q2, rounding=ROUND_HALF_UP)
            mv_by_sym[sym] = mv_base
            total_mv_base += mv_base

        nav_base = (total_cash_base + receivables_base + total_mv_base).quantize(
            Q2, rounding=ROUND_HALF_UP
        )

        # Independent per-currency conservation check from raw event replay (CLAUDE-AUDIT-006)
        conservation_err = self._replay_conservation_error_base(
            as_of_utc, prices_by_symbol, fx_table
        )
        if conservation_err != Decimal("0.00"):
            raise AssertionError(
                f"Portfolio accounting conservation error: diff={conservation_err} (nav={nav_base})"
            )

        weights = {
            sym: (mv / nav_base).quantize(Q6, rounding=ROUND_HALF_UP)
            if nav_base > Decimal("0")
            else Decimal("0.000000")
            for sym, mv in mv_by_sym.items()
        }
        cash_ratio = (
            (total_cash_base / nav_base).quantize(Q6, rounding=ROUND_HALF_UP)
            if nav_base > Decimal("0")
            else Decimal("1.000000")
        )
        fx_source = "+".join(sorted(used_sources)) if used_sources else "BASE_CURRENCY_ONLY"
        return DailyPortfolioSnapshot(
            as_of_utc=as_of_utc,
            market_date=market_date,
            base_currency=self.base_currency,
            cash_by_currency={k.value: str(v) for k, v in self.cash.items()},
            receivables_base=receivables_base,
            market_value_base=total_mv_base,
            total_cash_base=total_cash_base,
            nav_base=nav_base,
            weights_by_symbol=weights,
            cash_ratio=cash_ratio,
            accounting_error=conservation_err,
            fx_source=fx_source,
            fx_rates_used=fx_rates_used,
            fx_sources_by_pair=fx_sources_by_pair,
        )
