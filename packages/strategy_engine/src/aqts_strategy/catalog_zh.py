"""Code-verified Chinese metadata, real default parameters, and availability flags for all 16 built-in strategies."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ParamDoc:
    name: str
    value: Any
    meaning: str


@dataclass(frozen=True)
class StrategyCatalogEntry:
    strategy_id: str
    name_en: str
    name_zh: str
    what_it_does: str
    best_regime: str
    risk_regime: str
    default_params: tuple[ParamDoc, ...]
    available: bool = True
    available_for_single_symbol: bool = True
    unavailable_reason: str = ""
    code_note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "strategy_id": self.strategy_id,
            "name": self.name_en,
            "name_zh": self.name_zh,
            "what_it_does": self.what_it_does,
            "best_regime": self.best_regime,
            "risk_regime": self.risk_regime,
            "default_params": [
                {"name": p.name, "value": p.value, "meaning": p.meaning}
                for p in self.default_params
            ],
            "params": {p.name: p.value for p in self.default_params},
            "available": self.available,
            "available_for_single_symbol": self.available_for_single_symbol,
            "unavailable_reason": self.unavailable_reason,
            "code_note": self.code_note,
        }


BUILTIN_STRATEGY_CATALOG: dict[str, StrategyCatalogEntry] = {
    "buy_and_hold": StrategyCatalogEntry(
        strategy_id="buy_and_hold",
        name_en="Buy and Hold",
        name_zh="买入并持有（基准）",
        what_it_does="第一天有行情就满仓买入并一直持有到回测结束，不做任何择时卖出。用于作为所有策略的底线基准。",
        best_regime="长期向上的牛市或宽基指数定投行情。",
        risk_regime="长期熊市或个股基本面永久恶化时会承受全部下跌与回撤。",
        default_params=(),
    ),
    "sma_crossover": StrategyCatalogEntry(
        strategy_id="sma_crossover",
        name_en="SMA Crossover",
        name_zh="双简单均线交叉（SMA）",
        what_it_does="用 5 日均线和 15 日均线对比，短均线上穿长均线买入、下穿卖出。属于短周期趋势跟踪。",
        best_regime="方向明确、持续时间较长的单边上涨或下跌趋势行情。",
        risk_regime="横盘震荡市会反复出现假突破，频繁买卖不断亏损手续费和滑点。",
        default_params=(
            ParamDoc("fast", 5, "短期简单移动平均天数"),
            ParamDoc("slow", 15, "长期简单移动平均天数"),
        ),
    ),
    "ema_crossover": StrategyCatalogEntry(
        strategy_id="ema_crossover",
        name_en="EMA Crossover",
        name_zh="双指数均线交叉（EMA）",
        what_it_does="用对近期价格更敏感的 8 日和 21 日指数均线，金叉买入、死叉卖出。反应比普通均线略快。",
        best_regime="启动较快的中短期趋势行情。",
        risk_regime="震荡市或急涨急跌的假信号行情中容易追高杀低。",
        default_params=(
            ParamDoc("fast", 8, "短期指数移动平均天数"),
            ParamDoc("slow", 21, "长期指数移动平均天数"),
        ),
    ),
    "ma_macd": StrategyCatalogEntry(
        strategy_id="ma_macd",
        name_en="MA + MACD",
        name_zh="均线与 MACD 共振趋势",
        what_it_does="要求 10 日均线高于 30 日均线且 MACD 柱状图为正才买入；只要任一条件转弱就卖出。",
        best_regime="中线趋势清晰、动能持续放大的主升浪行情。",
        risk_regime="窄幅盘整或 V 型急跌急涨时入场偏晚、离场偏慢，容易来回挨打。",
        default_params=(
            ParamDoc("fast_ma", 10, "短期简单均线天数"),
            ParamDoc("slow_ma", 30, "长期简单均线天数"),
            ParamDoc("macd_fast", 12, "MACD 快线 EMA 周期"),
            ParamDoc("macd_slow", 26, "MACD 慢线 EMA 周期"),
        ),
    ),
    "rsi_mean_reversion": StrategyCatalogEntry(
        strategy_id="rsi_mean_reversion",
        name_en="RSI Mean Reversion",
        name_zh="RSI 超买超卖均值回归",
        what_it_does="计算 14 日相对强弱指标 RSI，跌到 30 以下认为超卖就买入，涨到 70 以上认为超买就卖出。",
        best_regime="价格在区间内上下反复波动的震荡市。",
        risk_regime="单边暴跌时会不断“接飞刀”，单边大牛市会过早卖飞。",
        default_params=(
            ParamDoc("period", 14, "RSI 计算回看天数"),
            ParamDoc("oversold", "30", "超卖买入阈值"),
            ParamDoc("overbought", "70", "超买卖出阈值"),
        ),
    ),
    "donchian_breakout": StrategyCatalogEntry(
        strategy_id="donchian_breakout",
        name_en="Donchian Breakout",
        name_zh="唐奇安通道突破",
        what_it_does="收盘价突破过去 20 日最高价时买入，跌破过去 10 日最低价时卖出。经典的趋势突破做法。",
        best_regime="波动放大、走出大级别单边趋势的行情。",
        risk_regime="箱体震荡市里每次突破高点都是假突破，容易在顶部买入、回落止损。",
        default_params=(
            ParamDoc("entry_period", 20, "入场突破回看最高价天数"),
            ParamDoc("exit_period", 10, "离场跌破回看最低价天数"),
        ),
    ),
    "bollinger_reversion": StrategyCatalogEntry(
        strategy_id="bollinger_reversion",
        name_en="Bollinger Bands Mean Reversion",
        name_zh="布林带均值回归",
        what_it_does="以 20 日均线上下 2 倍标准差为轨道，价格触及下轨买入、触及上轨卖出。",
        best_regime="均值回复特征明显、没有单边破位的震荡行情。",
        risk_regime="趋势加速下跌时价格会沿下轨持续阴跌，导致越买越套。",
        default_params=(
            ParamDoc("period", 20, "布林带中轨均线与标准差周期"),
            ParamDoc("num_std", "2", "上下轨标准差倍数"),
        ),
    ),
    "momentum_rotation": StrategyCatalogEntry(
        strategy_id="momentum_rotation",
        name_en="Momentum Rotation",
        name_zh="短周期动量轮动",
        what_it_does="比较标的过去 10 日涨跌幅（ROC），买入涨幅最高且为正的那一只，卖出其余标的。单标的下退化为“10日涨幅>0买、≤0卖”。",
        best_regime="板块轮动明显或强者恒强的动量行情。",
        risk_regime="风格剧烈切换、领涨股突然反转回调时回撤较大，换手偏高。",
        default_params=(ParamDoc("lookback", 10, "收益率动量回看天数"),),
        code_note="代码实现仅选第 1 名正动量标的；单标的运行时等价于 10 日涨跌幅正负择时。",
    ),
    "etf_rotation": StrategyCatalogEntry(
        strategy_id="etf_rotation",
        name_en="ETF Dual-Momentum Rotation",
        name_zh="ETF 双动量轮动",
        what_it_does="比较标的过去 20 日涨跌幅，买入排名第一且收益为正的标的，否则全部转空仓防御。注：与短周期动量轮动代码结构相同，区别仅在回看期为 20 日。",
        best_regime="大类资产或宽基 ETF 趋势分化明显的中期行情。",
        risk_regime="市场快速轮动或普跌后的反弹初期，容易追高刚涨完的标的。",
        default_params=(ParamDoc("lookback", 20, "收益率动量回看天数"),),
        code_note="代码与 momentum_rotation 逻辑一致，仅默认回看期为 20 日（非严格绝对+相对双因子拆解）。",
    ),
    "risk_adjusted_momentum": StrategyCatalogEntry(
        strategy_id="risk_adjusted_momentum",
        name_en="Risk-Adjusted Momentum (Return / Vol)",
        name_zh="波动率调整动量",
        what_it_does="用过去 20 日涨跌幅除以同期年化波动率×100，比值大于 0.20 买入、小于 -0.10 卖出，偏好稳步上涨而非暴涨暴跌。",
        best_regime="低波动稳步爬升的慢牛行情。",
        risk_regime="高波动急涨行情可能因波动率分母太大错过机会，突发性暴跌时反应偏慢。",
        default_params=(ParamDoc("lookback", 20, "收益与波动率共同回看天数"),),
    ),
    "volatility_targeting": StrategyCatalogEntry(
        strategy_id="volatility_targeting",
        name_en="Volatility Regime Targeting",
        name_zh="低波持有 / 高波避险（波动率开关）",
        what_it_does="计算过去 20 日年化波动率，低于等于 35% 时持有买入，超过 35% 时卖出避险。注：代码是满仓/空仓开关，并非行业通行的连续按比例调仓。",
        best_regime="低波动慢牛上涨、高波动伴随崩盘的市场环境。",
        risk_regime="高波动强势反弹（如深跌后 V 型暴涨）时会空仓踏空，或低波阴跌时一直扛单。",
        default_params=(
            ParamDoc("period", 20, "波动率计算周期（天）"),
            ParamDoc("max_annual_vol", "0.35", "年化波动率上限阈值（35%）"),
        ),
        code_note="与通行定义不同：代码实现为“低波全买 / 高波全卖”二值开关，未做连续仓位缩放。",
    ),
    "multi_timeframe_trend": StrategyCatalogEntry(
        strategy_id="multi_timeframe_trend",
        name_en="Multi-Timeframe Trend (Daily + Weekly)",
        name_zh="日线与周线双周期趋势",
        what_it_does="用每 5 个交易日抽样构造近似周线，收盘价同时高于 5 日均线和 4 周均线时买入，跌破 4 周均线时卖出。",
        best_regime="日线与周线共振向上的中期趋势行情。",
        risk_regime="宽幅震荡市或突发利空跳空低开时，周线信号滞后会回吐较多利润。",
        default_params=(
            ParamDoc("daily_ma", 5, "日线均线天数"),
            ParamDoc("weekly_step", 5, "周线重采样步长（每 5 个交易日取 1 点）"),
            ParamDoc("weekly_ma", 4, "周线均线周期数"),
        ),
    ),
    "market_regime_filter": StrategyCatalogEntry(
        strategy_id="market_regime_filter",
        name_en="Market Regime Classifier",
        name_zh="市场状态过滤（低波牛市才买）",
        what_it_does="价格高于 20 日均线且 20 日年化波动率低于 30% 时判定为低波牛市并买入；跌破均线或波动率 ≥ 40% 时卖出。",
        best_regime="温和上涨、波动率可控的趋势牛市。",
        risk_regime="高波动科技股（如特斯拉、英伟达常年波动率 >40%）会长期空仓或频繁止损。",
        default_params=(
            ParamDoc("ma_period", 20, "趋势均线周期（天）"),
            ParamDoc("vol_period", 20, "波动率计算周期（天）"),
        ),
    ),
    "linear_alpha_model": StrategyCatalogEntry(
        strategy_id="linear_alpha_model",
        name_en="Walk-Forward Linear Alpha Model (Ridge)",
        name_zh="滚动岭回归线性预测模型",
        what_it_does="每天仅用过去 15 个交易日的动量、均线偏离和波动率训练线性回归（岭回归）预测明日涨跌，预测高于 +0.1% 买、低于 -0.1% 卖。",
        best_regime="短期价格自相关或均值回归规律稳定的行情。",
        risk_regime="15 天训练窗口极短，容易拟合短期噪声，市场风格突变时预测失效且换手率极高。",
        default_params=(
            ParamDoc("mom_period", 5, "动量特征周期（天）"),
            ParamDoc("rev_period", 10, "均值回归与波动率特征周期（天）"),
            ParamDoc("train_window", 15, "滚动训练窗口天数"),
            ParamDoc("ridge_lambda", "1.0", "L2 正则化惩罚系数"),
            ParamDoc("entry_threshold", "0.001", "预测次日收益开平仓阈值（0.1%）"),
        ),
    ),
    "pairs_trading_zscore": StrategyCatalogEntry(
        strategy_id="pairs_trading_zscore",
        name_en="Pairs Trading Z-Score Research",
        name_zh="配对交易价差回归（仅多标的）",
        what_it_does="计算两只股票价格比值的 15 日 Z 分数，偏离超过 1.5 倍标准差时买低卖高。需要至少 2 只关联标的才能运行。",
        best_regime="两只高度相关且长期比值稳定的同行业股票。",
        risk_regime="两只股票基本面分化导致价差永久扩大时会持续亏损；单标的运行完全不出信号。",
        default_params=(
            ParamDoc("window", 15, "价差均值与标准差回看天数"),
            ParamDoc("entry_z", 1.5, "Z 分数偏离开仓阈值"),
        ),
        available=False,
        available_for_single_symbol=False,
        unavailable_reason="配对交易策略需要同时输入 2 只关联标的，不适用于单标的体检与对比，已禁止参与单标的对比。",
    ),
    "multifactor_fundamental": StrategyCatalogEntry(
        strategy_id="multifactor_fundamental",
        name_en="Multi-Factor Fundamental (PIT Data PENDING)",
        name_zh="多因子基本面选股（数据未就绪）",
        what_it_does="计划结合 PE、ROE 和财报公告日（PIT）进行基本面选股，但目前未接入合规 PIT 基本面数据，代码始终返回观望（HOLD）。",
        best_regime="暂不可用（需接入历史时点财报数据后才适用）。",
        risk_regime="当前运行恒为 0 笔交易，禁止参与策略对比与实盘。",
        default_params=(
            ParamDoc("data_status", "PENDING_LICENSED_PIT_FUNDAMENTALS", "PIT 基本面数据状态（未就绪）"),
        ),
        available=False,
        available_for_single_symbol=False,
        unavailable_reason="依赖的 PIT 基本面数据（PE/ROE/财报公告日）尚未就绪，代码恒返回 HOLD，禁止参与对比。",
    ),
}


def get_strategy_catalog_list() -> list[dict[str, Any]]:
    return [entry.to_dict() for entry in BUILTIN_STRATEGY_CATALOG.values()]


def get_strategy_catalog_entry(strategy_id: str) -> StrategyCatalogEntry | None:
    return BUILTIN_STRATEGY_CATALOG.get(strategy_id)
