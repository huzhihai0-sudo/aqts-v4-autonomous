"""Versioned US/HK transaction cost, tax, stamp duty, slippage, and FX fee model."""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum

from aqts_core.types import Market, Side

Q2 = Decimal("0.01")
Q4 = Decimal("0.0001")


class CostMode(StrEnum):
    ZERO = "ZERO"
    BASE = "BASE"
    STRESS_2X = "STRESS_2X"
    CUSTOM = "CUSTOM"


@dataclass(frozen=True)
class CostRuleMetadata:
    rule_version: str
    market: Market
    effective_from: date
    effective_to: date | None
    source_note: str
    verification_status: str  # VERIFIED | ASSUMPTION | PENDING


@dataclass(frozen=True)
class CostBreakdown:
    rule_version: str
    mode: CostMode
    commission: Decimal
    fixed_fee: Decimal
    exchange_fee: Decimal
    regulatory_fee: Decimal
    stamp_duty: Decimal
    fx_conversion_fee: Decimal
    slippage_and_spread_cost: Decimal
    effective_fill_price: Decimal

    settlement_fee: Decimal = Decimal("0.00")
    finra_taf_fee: Decimal = Decimal("0.00")
    cat_fee: Decimal = Decimal("0.00")

    @property
    def total_explicit_fees(self) -> Decimal:
        return (
            self.commission
            + self.fixed_fee
            + self.exchange_fee
            + self.settlement_fee
            + self.regulatory_fee
            + self.finra_taf_fee
            + self.cat_fee
            + self.stamp_duty
            + self.fx_conversion_fee
        ).quantize(Q2, rounding=ROUND_HALF_UP)

    @property
    def total_all_in_cost(self) -> Decimal:
        return (self.total_explicit_fees + self.slippage_and_spread_cost).quantize(
            Q2, rounding=ROUND_HALF_UP
        )


@dataclass(frozen=True)
class MarketCostParams:
    metadata: CostRuleMetadata
    fixed_per_order: Decimal = Decimal("0.00")
    per_share_commission: Decimal = Decimal("0.00")
    pct_notional_commission: Decimal = Decimal("0.00")
    min_commission: Decimal = Decimal("0.00")
    exchange_fee_rate: Decimal = Decimal("0.00")
    regulatory_sell_rate: Decimal = Decimal("0.00")
    regulatory_both_rate: Decimal = Decimal("0.00")
    stamp_duty_rate: Decimal = Decimal("0.00")
    stamp_duty_round_up_integer: bool = False
    slippage_bps: Decimal = Decimal("5")
    half_spread_bps: Decimal = Decimal("2")
    fx_fee_bps: Decimal = Decimal("0")
    ordinary_hkscc_pass_through: bool = False
    finra_taf_per_share: Decimal = Decimal("0.00")
    finra_taf_max: Decimal = Decimal("8.30")
    cat_per_share: Decimal = Decimal("0.00")


US_BASE_2025_2026 = MarketCostParams(
    metadata=CostRuleMetadata(
        rule_version="US-COST-2025-2026-ASSUMPTION-v1",
        market=Market.US,
        effective_from=date(2025, 1, 1),
        effective_to=date(2026, 12, 31),
        source_note="Research baseline per SRC-002/003; broker live schedule PENDING",
        verification_status="ASSUMPTION",
    ),
    fixed_per_order=Decimal("0.00"),
    per_share_commission=Decimal("0.005"),
    min_commission=Decimal("1.00"),
    exchange_fee_rate=Decimal("0.00000"),
    regulatory_sell_rate=Decimal("0.0000278"),
    slippage_bps=Decimal("5"),
    half_spread_bps=Decimal("2"),
)

US_FULL_REGULATORY_2025_2026 = replace(
    US_BASE_2025_2026,
    metadata=replace(
        US_BASE_2025_2026.metadata,
        rule_version="US-COST-2025-2026-FINRA-TAF-CAT-v1",
        source_note=(
            "US equity research schedule with SEC Sec 31 + FINRA TAF ($0.000166/sh sell, "
            "$8.30 cap) + CAT ($0.000035/sh both sides)"
        ),
    ),
    finra_taf_per_share=Decimal("0.000166"),
    finra_taf_max=Decimal("8.30"),
    cat_per_share=Decimal("0.000035"),
)

# Covered-sale charge dates. The enclosing research schedule expires 2026-12-31.
# SEC FY2025 and FY2026 Section 31 advisories. Revalidate at the next appropriation.
_US_SEC_PERIODS = (
    (date(2025, 1, 1), date(2025, 5, 13), Decimal("0.0000278")),
    (date(2025, 5, 14), date(2026, 4, 3), Decimal("0")),
    (date(2026, 4, 4), date(2026, 12, 31), Decimal("0.0000206")),
)

HK_BASE_2025_2026 = MarketCostParams(
    metadata=CostRuleMetadata(
        rule_version="HK-COST-2025-2026-ASSUMPTION-v2",
        market=Market.HK,
        effective_from=date(2025, 1, 1),
        effective_to=date(2026, 12, 31),
        source_note="HKEX 0.10% stamp duty (ceil HKD), SFC+AFRC+HKEX levies; broker fee PENDING",
        verification_status="ASSUMPTION",
    ),
    ordinary_hkscc_pass_through=True,
    fixed_per_order=Decimal("15.00"),
    pct_notional_commission=Decimal("0.0003"),
    min_commission=Decimal("3.00"),
    exchange_fee_rate=Decimal("0.0000565"),
    regulatory_both_rate=Decimal("0.0000285"),
    stamp_duty_rate=Decimal("0.001"),
    stamp_duty_round_up_integer=True,
    slippage_bps=Decimal("8"),
    half_spread_bps=Decimal("3"),
)


class VersionedCostModel:
    """Computes itemized Decimal transaction costs with ZERO, BASE, STRESS_2X, CUSTOM modes."""

    def __init__(
        self,
        mode: CostMode = CostMode.BASE,
        custom_params: dict[Market, MarketCostParams] | None = None,
        *,
        include_us_taf_cat: bool = False,
    ) -> None:
        self.mode = mode
        self._use_sec_schedule = not custom_params
        us_default = US_FULL_REGULATORY_2025_2026 if include_us_taf_cat else US_BASE_2025_2026
        self._params: dict[Market, MarketCostParams] = custom_params or {
            Market.US: us_default,
            Market.HK: HK_BASE_2025_2026,
        }

    def calculate(
        self,
        market: Market,
        side: Side,
        raw_price: Decimal,
        quantity: int,
        trade_date: date,
        stamp_exempt: bool = False,
        requires_fx_conversion: bool = False,
    ) -> CostBreakdown:
        p = self._params[market]
        carry_forward_2027_plus = (
            self._use_sec_schedule
            and p.metadata.effective_to is not None
            and trade_date > p.metadata.effective_to
        )
        carry_back_2018_2024 = (
            self._use_sec_schedule
            and date(2018, 1, 1) <= trade_date < p.metadata.effective_from
        )
        if (trade_date < p.metadata.effective_from and not carry_back_2018_2024) or (
            p.metadata.effective_to is not None
            and trade_date > p.metadata.effective_to
            and not carry_forward_2027_plus
        ):
            raise ValueError(
                f"Cost rule {p.metadata.rule_version} not valid for {trade_date} (PENDING)"
            )
        if carry_back_2018_2024:
            hist_sec_rate = (
                _US_SEC_PERIODS[0][2] if market == Market.US else p.regulatory_sell_rate
            )
            p = replace(
                p,
                regulatory_sell_rate=hist_sec_rate,
                metadata=replace(
                    p.metadata,
                    effective_from=date(2018, 1, 1),
                    effective_to=date(2024, 12, 31),
                    verification_status="ASSUMPTION_HISTORICAL_CARRY_BACK",
                    rule_version=f"{p.metadata.rule_version}:ASSUMPTION_HISTORICAL",
                    source_note=(
                        f"{p.metadata.source_note}; 2018-2024 conservative fee schedule "
                        "carried back for 5Y+ historical backtests"
                    ),
                ),
            )
        elif carry_forward_2027_plus:
            latest_sec_rate = (
                _US_SEC_PERIODS[-1][2] if market == Market.US else p.regulatory_sell_rate
            )
            p = replace(
                p,
                regulatory_sell_rate=latest_sec_rate,
                metadata=replace(
                    p.metadata,
                    effective_from=date(2027, 1, 1),
                    effective_to=None,
                    verification_status="ASSUMPTION_CARRY_FORWARD",
                    rule_version=f"{p.metadata.rule_version}:ASSUMPTION_CARRY_FORWARD",
                    source_note=(
                        f"{p.metadata.source_note}; post-2026 carried forward as "
                        "ASSUMPTION_CARRY_FORWARD"
                    ),
                ),
            )
        elif market == Market.US and self._use_sec_schedule:
            for start, end, rate in _US_SEC_PERIODS:
                if start <= trade_date <= end:
                    p = replace(
                        p,
                        regulatory_sell_rate=rate,
                        metadata=replace(
                            p.metadata,
                            effective_from=start,
                            effective_to=end,
                            rule_version=f"{p.metadata.rule_version}:SEC-{start}",
                        ),
                    )
                    break
        if self.mode == CostMode.ZERO:
            return CostBreakdown(
                rule_version=f"{p.metadata.rule_version}:ZERO",
                mode=CostMode.ZERO,
                commission=Decimal("0.00"),
                fixed_fee=Decimal("0.00"),
                exchange_fee=Decimal("0.00"),
                regulatory_fee=Decimal("0.00"),
                stamp_duty=Decimal("0.00"),
                fx_conversion_fee=Decimal("0.00"),
                slippage_and_spread_cost=Decimal("0.00"),
                effective_fill_price=raw_price.quantize(Q4, rounding=ROUND_HALF_UP),
            )

        mult = Decimal("2") if self.mode == CostMode.STRESS_2X else Decimal("1")
        total_bps = (p.slippage_bps + p.half_spread_bps) * mult
        direction = Decimal("1") if side == Side.BUY else Decimal("-1")
        fill_px = (raw_price * (Decimal("1") + direction * total_bps / Decimal("10000"))).quantize(
            Q4, rounding=ROUND_HALF_UP
        )

        notional = (Decimal(quantity) * fill_px).quantize(Q2, rounding=ROUND_HALF_UP)
        raw_comm = Decimal(quantity) * p.per_share_commission + notional * p.pct_notional_commission
        comm = (max(p.min_commission, raw_comm) * mult).quantize(Q2, rounding=ROUND_HALF_UP)
        fixed = (p.fixed_per_order * mult).quantize(Q2, rounding=ROUND_HALF_UP)
        exch = (notional * p.exchange_fee_rate * mult).quantize(Q2, rounding=ROUND_HALF_UP)

        settlement = Decimal("0.00")
        if market == Market.HK and p.ordinary_hkscc_pass_through:
            # HKSCC PT/SCS/CCASS/022/2025, ordinary exchange trade per side.
            # Customer pass-through and cent rounding are research assumptions.
            if trade_date < date(2025, 6, 30):
                settlement = min(Decimal("100"), max(Decimal("2"), notional * Decimal("0.00002")))
            else:
                settlement = notional * Decimal("0.000042")
            settlement = (settlement * mult).quantize(Q2, rounding=ROUND_HALF_UP)

        reg_rate = p.regulatory_both_rate + (
            p.regulatory_sell_rate if side == Side.SELL else Decimal("0")
        )
        reg = (notional * reg_rate * mult).quantize(Q2, rounding=ROUND_HALF_UP)

        taf = Decimal("0.00")
        if market == Market.US and side == Side.SELL and p.finra_taf_per_share > Decimal("0"):
            raw_taf = min(p.finra_taf_max, Decimal(quantity) * p.finra_taf_per_share) * mult
            taf = raw_taf.quantize(Q2, rounding=ROUND_HALF_UP)

        cat = Decimal("0.00")
        if market == Market.US and p.cat_per_share > Decimal("0"):
            cat = (Decimal(quantity) * p.cat_per_share * mult).quantize(Q2, rounding=ROUND_HALF_UP)

        stamp = Decimal("0.00")
        if not stamp_exempt and p.stamp_duty_rate > Decimal("0"):
            raw_stamp = notional * p.stamp_duty_rate * mult
            if p.stamp_duty_round_up_integer:
                stamp = Decimal(math.ceil(raw_stamp)).quantize(Q2)
            else:
                stamp = raw_stamp.quantize(Q2, rounding=ROUND_HALF_UP)

        fx_fee = (
            (notional * p.fx_fee_bps / Decimal("10000") * mult).quantize(Q2, rounding=ROUND_HALF_UP)
            if requires_fx_conversion
            else Decimal("0.00")
        )
        slip_cost = (Decimal(quantity) * abs(fill_px - raw_price)).quantize(
            Q2, rounding=ROUND_HALF_UP
        )

        return CostBreakdown(
            rule_version=p.metadata.rule_version,
            mode=self.mode,
            commission=comm,
            fixed_fee=fixed,
            exchange_fee=exch,
            settlement_fee=settlement,
            regulatory_fee=reg,
            finra_taf_fee=taf,
            cat_fee=cat,
            stamp_duty=stamp,
            fx_conversion_fee=fx_fee,
            slippage_and_spread_cost=slip_cost,
            effective_fill_price=fill_px,
        )
