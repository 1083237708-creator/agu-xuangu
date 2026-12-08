"""个股/指数综合分析入口：analyze(code) → 结构化结果 dict（CLI 与 Web 共用）。"""
from __future__ import annotations

import pandas as pd

from . import data as data_mod
from .capital import stock_capital
from .decision import decide
from .indicators import compute_indicators
from .overseas import get_overseas, sector_tag
from .patterns import all_patterns
from .scoring import composite, key_levels, resonance
from .sentiment import get_sentiment
from .strategies import run_strategies
from .theories import all_theories


def analyze(code: str, count: int = 400, with_chan_precision: bool = True) -> dict:
    symbol = data_mod.normalize(code)
    df = data_mod.get_bars(symbol, count=count)
    name = data_mod.get_name(symbol)
    patterns = all_patterns(df)
    indicators = compute_indicators(df)
    theories = all_theories(df)
    # 筹码先算：六十五式中的筹码低位单峰密集式复用同一份模型结果
    try:
        from .chips import chip_distribution as _chip_distribution

        chips_res = _chip_distribution(df, symbol)
    except Exception as e:  # noqa: BLE001
        chips_res = {"available": False, "note": f"筹码计算异常：{e}"}
    strategies = run_strategies(df, chips=chips_res)
    # v2 三层：资金（个股）先进评分与共振，情绪/外围为市场级（带缓存，多股共用一份）
    cap = stock_capital(symbol, df=df)
    score = composite(patterns, indicators, theories, strategies, df,
                      capital_score=cap.get("score"))
    reson = resonance(df, patterns, indicators, theories, strategies, capital=cap)
    levels = key_levels(df, theories)
    sentiment = get_sentiment()
    overseas = get_overseas()
    stock_tag = sector_tag((cap.get("sector") or {}).get("industry"),
                           overseas.get("items", {}))

    last = df.iloc[-1]
    prev_close = float(df["close"].iloc[-2]) if len(df) > 1 else float(last["close"])
    chart_df = df.tail(180)
    chart = {
        "dates": [d.strftime("%Y-%m-%d") for d in chart_df["date"]],
        "open": chart_df["open"].round(2).tolist(),
        "close": chart_df["close"].round(2).tolist(),
        "high": chart_df["high"].round(2).tolist(),
        "low": chart_df["low"].round(2).tolist(),
        "volume": chart_df["volume"].tolist(),
        "ma5": df["close"].rolling(5).mean().tail(180).round(2).fillna(0).tolist(),
        "ma20": df["close"].rolling(20).mean().tail(180).round(2).fillna(0).tolist(),
        "ma60": df["close"].rolling(60).mean().tail(180).round(2).fillna(0).tolist(),
    }
    result = {
        "code": symbol, "name": name,
        "date": last["date"].strftime("%Y-%m-%d"),
        "close": round(float(last["close"]), 2),
        "change_pct": round((float(last["close"]) / prev_close - 1) * 100, 2),
        "bars": len(df), "data_source": df.attrs.get("source", "cache/tencent"),
        "score": score, "resonance": reson, "levels": levels,
        "patterns": {"candle_total": patterns["candle_total"], "ma_total": patterns["ma_total"],
                     "bottom_total": patterns["bottom_total"], "hits": patterns["hits"],
                     "bullish": patterns["bullish"], "bearish": patterns["bearish"]},
        "indicators": indicators,
        "theories": theories,
        "strategies": strategies,
        "chart": chart,
        # v2 新增三段 + 决策层
        "capital": cap,
        "sentiment": sentiment,
        "overseas": overseas,
        "stock_sector_tag": stock_tag,
        "sentiment_hint": sentiment.get("posture"),
    }
    result["decision"] = decide(result)
    # v4 对齐轮：江恩引擎（五维/信号流/规则胜率/汇集/角度线）、主力阶段、
    # 策略信号回放——独立证据段，不并入综合评分与共振。
    try:
        from .gann_engine import gann_engine as _gann_engine

        result["gann_engine"] = _gann_engine(df, theories=theories, levels=levels)
    except Exception as e:  # noqa: BLE001
        result["gann_engine"] = {"available": False, "note": f"江恩引擎异常：{e}"}
    try:
        from .stage import classify_stage as _classify_stage

        result["stage"] = _classify_stage(df, capital=cap)
    except Exception as e:  # noqa: BLE001
        result["stage"] = {"stage": "结构不明", "basis": f"阶段分类异常：{e}",
                           "features": {}, "note": "规则推断，非真实持仓数据"}
    try:
        from .strategy_backtest import strategy_states as _strategy_states

        result["strategy_signals"] = _strategy_states(df)
    except Exception as e:  # noqa: BLE001
        result["strategy_signals"] = {"available": False,
                                      "note": f"策略回放异常：{e}", "strategies": []}
    # 筹码峰（日线近似口径）：独立证据段，不并入综合评分；
    # 已在 strategies 之前算过（同一份结果复用，_quote_fields 有进程备忘）
    result["chips"] = chips_res
    # 缠论精算（chan.py 多级别联立）：独立证据段，不并入综合评分；
    # 批量路径（选股池/建站全量）传 with_chan_precision=False 关闭，
    # 建站只对评分榜 Top 100 后处理补算。
    if with_chan_precision:
        from .chan_precision import chan_precision as _chan_precision

        result["chan_precision"] = _chan_precision(symbol)
    else:
        result["chan_precision"] = {"available": False,
                                    "note": "批量路径未启用精算（缺失）"}
    return result
