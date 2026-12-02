"""策略信号回放（v4 新增）：9 个命名战法的逐根信号机 + 本标的历史统计。

与 strategies.py 的关系：strategies 只判「最后一根是否命中」；本模块把
九式的入场条件逐根向量化回放（口径与 strategies 同源，个别多窗口条件
用滚动窗口等价近似，差异处在各函数注释标明），得到：
- 最近一次入场信号（日期，方向恒为多——九式均为多头战法）；
- 当前状态（持仓/空仓）：入场后，收盘连续 2 日跌破 MA20 或持有满 20 个
  交易日离场（统一出场口径，写明在此，不冒充各战法原版出场规则）；
- 历史触发次数与 5/20 日胜率/平均涨幅：复用 gann_engine.forward_stats
  （同一统计引擎，不写两套），标注「本标的历史样本，不代表未来」。
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .gann_engine import forward_stats

EXIT_HOLD_MAX = 20  # 统一出场：持有满 20 个交易日离场


def _td_counts(c: np.ndarray):
    """神奇九转计数序列（与 indicators.td_sequential 同口径）。"""
    n = len(c)
    buy = np.zeros(n, dtype=int)
    sell = np.zeros(n, dtype=int)
    b = s = 0
    for i in range(4, n):
        b = b + 1 if c[i] < c[i - 4] else 0
        s = s + 1 if c[i] > c[i - 4] else 0
        buy[i], sell[i] = b, s
    return buy, sell


def _sig_arrays(df: pd.DataFrame) -> dict[str, np.ndarray]:
    """九式入场信号的逐根布尔序列（True = 当日收盘满足入场条件）。"""
    c = df["close"].astype(float)
    o, h, l, v = (df["open"].astype(float), df["high"].astype(float),
                  df["low"].astype(float), df["volume"].astype(float))
    n = len(df)
    vr = (v / v.shift(1).rolling(5).mean()).values          # 量比（对前 5 日均量）
    chg = (c.pct_change() * 100).values
    cv, hv, lv, ov, vv = c.values, h.values, l.values, o.values, v.values
    out: dict[str, np.ndarray] = {}

    # 趋势突破式：收盘 > 前 60 日最高价 且 量比 ≥1.5
    prior_high = h.shift(1).rolling(60).max().values
    out["趋势突破式"] = (cv > prior_high) & (vr >= 1.5)
    # 量价异动式：[-40,-10] 均量 < [-70,-40] 均量×0.85、[-30,-1] 振幅 <12%、
    # 量比 ≥2、涨幅 >3%（滚动等价：quiet=shift10 的 30 日均量，base=shift40
    # 的 30 日均量，振幅=shift1 的 29 日高低幅/收盘）
    quiet = v.shift(10).rolling(30).mean().values
    base = v.shift(40).rolling(30).mean().values
    width = ((h.shift(1).rolling(29).max() - l.shift(1).rolling(29).min()) / c).values
    out["量价异动式"] = (quiet < base * 0.85) & (width < 0.12) & (vr >= 2.0) & (chg > 3)
    # 超跌反弹式：买入九转近 3 根内完成（计数 ≥9）且今日未创新低
    buy_cnt, _ = _td_counts(cv)
    done3 = np.zeros(n, dtype=bool)
    for i in range(n):
        done3[i] = bool((buy_cnt[max(0, i - 2):i + 1] >= 9).any())
    out["超跌反弹式"] = done3 & (lv >= np.roll(lv, 1))
    # 趋势确认式：站上 MA34 且 MA34 较 5 日前上行，且（MACD 多头 或 MA5>MA10）
    ma34 = c.rolling(34).mean()
    dif = c.ewm(span=12, adjust=False).mean() - c.ewm(span=26, adjust=False).mean()
    dea = dif.ewm(span=9, adjust=False).mean()
    out["趋势确认式"] = ((c > ma34) & (ma34 > ma34.shift(5))
                         & ((dif > dea) | (c.rolling(5).mean() > c.rolling(10).mean()))).values
    # 涨停打板式：涨幅 ≥9.5% 且 量比 ≥1.2 且 120 日位置 <85%
    pos120 = ((c - l.rolling(120).min()) /
              (h.rolling(120).max() - l.rolling(120).min()).replace(0, np.nan)).values
    out["涨停打板式"] = (chg >= 9.5) & (vr >= 1.2) & (pos120 < 0.85)
    # 横盘突破式：前 20 日平台振幅 ≤15%（平台高低幅/平台末收盘）、收盘突破
    # 平台上沿、量比 ≥1.5
    ptop = h.shift(1).rolling(20).max()
    pwidth = ((ptop - l.shift(1).rolling(20).min()) / c.shift(1)).values
    out["横盘突破式"] = (pwidth <= 0.15) & (cv > ptop.values) & (vr >= 1.5)
    # 空中加油式：前段（-50→-11 收盘）涨幅 ≥15%、近 10 日回踩收盘不破
    # MA20×0.99、回踩段缩量、今日涨幅 >2% 且放量（滚动近似 strategies 口径）
    gain = (c.shift(10) / c.shift(49) - 1).values * 100
    ma20 = c.rolling(20).mean()
    hold = (c.rolling(10).min() >= (ma20 * 0.99).rolling(10).min()).values
    shrink = (v.shift(1).rolling(9).mean() < v.shift(10).rolling(20).mean()).values
    out["空中加油式"] = (gain >= 15) & hold & shrink & (chg > 2) & (vv > np.roll(vv, 1))
    # 圆弧底式：60 日 U 形（中段均价低于首尾段均价 3%+）且收盘回到区间上
    # 半部、近 5 日量能 > 20 日均量×1.05（滚动近似 bottom_patterns 口径）
    head = c.shift(48).rolling(12).mean().values
    mid = c.shift(24).rolling(12).mean().values
    tailm = c.rolling(12).mean().values
    midpx = ((h.rolling(60).max() + l.rolling(60).min()) / 2).values
    out["圆弧底式"] = ((mid < head * 0.97) & (mid < tailm * 0.97) & (cv > midpx)
                       & (v.rolling(5).mean() > v.rolling(20).mean() * 1.05).values)
    # 缺口战法式：开盘跳过昨高、低点不回补、收涨、量比 ≥1.2
    ph = np.roll(hv, 1)
    out["缺口战法式"] = (ov > ph) & (lv >= ph) & (chg > 0) & (vr >= 1.2)
    for k in out:
        out[k] = np.nan_to_num(out[k].astype(bool), nan=False)
    return out


def _state_machine(sig: np.ndarray, close: np.ndarray, ma20: np.ndarray):
    """统一出场口径的状态机回放 → (state, state_since_idx, last_entry_idx)。

    入场：空仓且当日信号 True（收盘确认）；离场：收盘连续 2 日 < MA20，
    或持有满 EXIT_HOLD_MAX 个交易日。
    """
    n = len(close)
    in_pos = False
    entry = -1
    below = 0
    last_entry = -1
    since = -1
    for t in range(n):
        if in_pos:
            below = below + 1 if (not np.isnan(ma20[t]) and close[t] < ma20[t]) else 0
            if below >= 2 or t - entry >= EXIT_HOLD_MAX:
                in_pos = False
                since = t
        if not in_pos and sig[t]:
            in_pos = True
            entry = t
            last_entry = t
            since = t
            below = 0
    return ("持仓" if in_pos else "空仓"), since, last_entry


def strategy_states(df: pd.DataFrame) -> dict:
    """九式逐个：最近信号 / 当前状态 / 历史统计。df 需 ≥130 根。"""
    if df is None or len(df) < 130:
        return {"available": False, "note": "日线不足 130 根，策略回放未计算",
                "strategies": []}
    df = df.reset_index(drop=True)
    sigs = _sig_arrays(df)
    close = df["close"].astype(float).values
    ma20 = df["close"].astype(float).rolling(20).mean().values
    dates = df["date"]
    rows = []
    from .strategies import STRATEGIES

    for name, _fn in STRATEGIES:
        sig = sigs.get(name)
        if sig is None:
            continue
        idxs = np.where(sig)[0]
        idxs = idxs[idxs >= 60]
        triggers = [(int(i), 1) for i in idxs]
        st = forward_stats(triggers, close)
        state, since, last_entry = _state_machine(sig, close, ma20)
        rows.append({
            "name": name,
            "last_signal": ({"date": dates.iloc[last_entry].strftime("%Y-%m-%d"),
                             "dir": "多",
                             "price": round(float(close[last_entry]), 2)}
                            if last_entry >= 0 else None),
            "state": state,
            "state_since": (dates.iloc[since].strftime("%Y-%m-%d") if since >= 0 else None),
            "triggers": st["triggers"],
            "win5": st["s5"]["win"], "avg5": st["s5"]["avg"],
            "win20": st["s20"]["win"], "avg20": st["s20"]["avg"],
            "sample_note": ("样本不足；本标的历史样本，不代表未来" if st["triggers"] < 5
                            else "本标的历史样本，不代表未来"),
        })
    return {"available": True, "strategies": rows,
            "exit_rule": f"统一出场口径：收盘连续 2 日跌破 MA20 或持有满 {EXIT_HOLD_MAX} 个交易日",
            "stats_note": "本标的历史样本，不代表未来"}


if __name__ == "__main__":
    import json
    import sys

    from . import data as data_mod

    sym = sys.argv[1] if len(sys.argv) > 1 else "600519"
    print(json.dumps(strategy_states(data_mod.get_bars(sym, count=400)),
                     ensure_ascii=False, indent=1))
