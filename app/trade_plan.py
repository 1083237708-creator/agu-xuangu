"""个股交易计划（大阳线锚点口径，规则判读）。

锚点规则（页面同步标注）：「单阳不破」公式族口径，大阳线阈值参考
博客园 N 型战法版（涨幅 ≥7% + 量能放大 ≥1.5 倍），自研实现：
近 60 个交易日内最近一根同时满足
  - 收阳（收盘 > 开盘）
  - 当日涨幅 ≥ 7%（对前收）
  - 量比 ≥ 1.5（量比 = 当日成交量 / 前 5 日平均成交量）
的 K 线。找不到 → available=False「暂无锚点」，不拿其他线充数。
三档中档用实体一半（开盘+收盘)/2（注意区别于 2979 版的（收盘+最低)/2，
本实现不用该口径）。盈亏比门槛提示参考 StockDecision 规范：
盈亏比 <2 标注「不达标」。

价位口径：
  - 三档参考位 = 锚点日开盘价（第一档）/ 实体一半 (开+收)/2（第二档）/
    收盘价（第三档）；每档标注现价（最新收盘）在其上方或已跌破。
  - 止损参考 = 锚点日低点；若现价已跌破锚点日低点，改用近 10 日最低点
    （basis 字段写明实际口径）；两者都 ≥ 现价时止损缺失。
  - 止盈目标 = 近 20 日最高价 × 1.02；现价已不低于该目标时目标照常
    给出但盈亏比不计算（basis 标注「现价已达/超过该目标」）。
  - 盈亏比 = (目标 − 现价) / (现价 − 止损)，任一要素缺失 → None。

与本站既有「关键价位」（摆动点口径）与「量化决策·交易计划」（决策层
口径）是不同口径的独立卡片，note 里写明区别。全部为规则参考价位，
非投资建议。
"""
from __future__ import annotations

import pandas as pd

RULE = ("锚点：「单阳不破」口径，近60个交易日内最近一根大阳线（收阳 + "
        "当日涨幅≥7% + 量比≥1.5，量比=当日量/前5日均量；阈值参考博客园 "
        "N 型战法版，自研实现）")
NOTE = ("规则判读/参考价位，非投资建议。与「关键价位」（摆动点口径）、"
        "「量化决策」（决策层口径）为不同口径，本卡为大阳线锚点口径。")


def _r2(x) -> float:
    return round(float(x), 2)


def trade_plan(df: pd.DataFrame, lookback: int = 60) -> dict:
    """df 需含 date/open/close/high/low/volume，按日期升序。"""
    if df is None or len(df) < 25:
        return {"available": False, "rule": RULE, "note": NOTE,
                "missing": "K线不足 25 根，无法定锚（缺失）"}
    df = df.reset_index(drop=True)
    price = float(df["close"].iloc[-1])
    vol = df["volume"].astype(float)
    vol5 = vol.shift(1).rolling(5).mean()  # 前 5 日均量（不含当日）
    prev_close = df["close"].shift(1)
    chg = (df["close"] / prev_close - 1) * 100
    start = max(5, len(df) - lookback)
    anchor_i = None
    for i in range(len(df) - 1, start - 1, -1):
        vr = vol.iloc[i] / vol5.iloc[i] if vol5.iloc[i] and vol5.iloc[i] > 0 else 0.0
        if (float(df["close"].iloc[i]) > float(df["open"].iloc[i])
                and float(chg.iloc[i]) >= 7.0 and vr >= 1.5):
            anchor_i = i
            break
    if anchor_i is None:
        return {"available": False, "rule": RULE, "note": NOTE,
                "missing": "近60个交易日内无符合规则的大阳线，暂无锚点"}
    a = df.iloc[anchor_i]
    ao, ac, al = float(a["open"]), float(a["close"]), float(a["low"])
    vr_a = float(vol.iloc[anchor_i] / vol5.iloc[anchor_i])
    mid = (ao + ac) / 2

    def _lvl(name, basis, p):
        return {"name": name, "basis": basis, "price": _r2(p),
                "state": "现价在其上方" if price >= p else "现价已跌破"}

    levels = [
        _lvl("第一档", "锚点日开盘价", ao),
        _lvl("第二档", "锚点日实体一半（开+收）/2", mid),
        _lvl("第三档", "锚点日收盘价", ac),
    ]
    low10 = float(df["low"].tail(10).min())
    if price > al:
        stop, stop_basis = al, "锚点日低点"
    elif low10 < price:
        stop, stop_basis = low10, "现价已跌破锚点日低点，改用近10日最低点"
    else:
        stop, stop_basis = None, "锚点日低点与近10日最低点均不低于现价，止损参考缺失"
    high20 = float(df["high"].tail(20).max())
    target = high20 * 1.02
    if target > price:
        target_basis = "近20日最高价 × 1.02"
    else:
        target_basis = "近20日最高价 × 1.02（现价已达/超过该目标，盈亏比不计算）"
    rr = None
    if stop is not None and target > price and price > stop:
        rr = round((target - price) / (price - stop), 2)
    if rr is None:
        rr_note = "盈亏比未计算（要素缺失或目标已被现价达到）"
    elif rr >= 2:
        rr_note = "盈亏比 ≥2，达到参考门槛（StockDecision 规范口径）"
    else:
        rr_note = "盈亏比 <2，不达标（参考门槛：StockDecision 规范口径）"
    return {
        "available": True, "rule": RULE, "note": NOTE,
        "price": _r2(price),
        "anchor": {"date": a["date"].strftime("%Y-%m-%d"),
                   "open": _r2(ao), "close": _r2(ac),
                   "high": _r2(float(a["high"])), "low": _r2(al),
                   "chg": round(float(chg.iloc[anchor_i]), 2),
                   "vol_ratio": round(vr_a, 2),
                   "days_ago": int(len(df) - 1 - anchor_i)},
        "levels": levels,
        "stop": ({"price": _r2(stop), "basis": stop_basis}
                 if stop is not None else {"price": None, "basis": stop_basis}),
        "target": {"price": _r2(target), "basis": target_basis},
        "rr": rr, "rr_note": rr_note,
    }
