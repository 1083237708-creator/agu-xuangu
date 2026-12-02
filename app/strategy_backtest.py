"""策略信号回放（v4 新增，v5 扩至二十二式）：命名战法的逐根信号机 + 本标的历史统计。

与 strategies.py 的关系：strategies 只判「最后一根是否命中」；本模块把
各式的入场条件逐根向量化回放（口径与 strategies 同源，个别多窗口条件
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

    # ================= v5 扩充十三式（口径与 strategies.py 新增十三式同源） ====
    ma5 = c.rolling(5).mean()
    ma10 = c.rolling(10).mean()
    ma20s = c.rolling(20).mean()
    ma60 = c.rolling(60).mean()
    vol5_prev = v.shift(1).rolling(5).mean().values  # 前 5 日均量（不含当日）
    # 放量突破60日线式：收盘上穿 MA60 且量比 ≥1.8（公式 break60 同口径）
    out["放量突破60日线式"] = ((c.shift(1) <= ma60.shift(1)) & (c > ma60)
                              & (vr >= 1.8)).values
    # 均线粘合放量突破式：昨日四线价差 <4%、今日收盘站上四线、量比 ≥1.5
    max4 = pd.concat([ma5, ma10, ma20s, ma60], axis=1).max(axis=1)
    min4 = pd.concat([ma5, ma10, ma20s, ma60], axis=1).min(axis=1)
    spread_y = (max4.shift(1) / min4.shift(1) - 1).values
    out["均线粘合放量突破式"] = (spread_y < 0.04) & (cv > max4.values) & (vr >= 1.5)
    # MACD零轴上金叉式：DIF/DEA 均 >0 且 DIF 上穿 DEA
    dif_s = c.ewm(span=12, adjust=False).mean() - c.ewm(span=26, adjust=False).mean()
    dea_s = dif_s.ewm(span=9, adjust=False).mean()
    out["MACD零轴上金叉式"] = ((dif_s.shift(1) <= dea_s.shift(1)) & (dif_s > dea_s)
                               & (dif_s > 0) & (dea_s > 0)).values
    # 缩量回踩20日线式：MA20 上行、收盘 >MA60、近 3 日低点回踩 MA20
    # （-1.5%~+2%）不破、收盘 ≥MA20、当日量 ≤0.7×前 5 日均量
    touched = ((l <= ma20s * 1.02) & (l >= ma20s * 0.985)).values
    touched3 = np.zeros(n, dtype=bool)
    for i in range(n):
        touched3[i] = bool(touched[max(0, i - 2):i + 1].any())
    out["缩量回踩20日线式"] = ((ma20s > ma20s.shift(5)) & (c > ma60) & touched3
                               & (c >= ma20s) & (vv <= 0.7 * vol5_prev))
    # 三线开花式：MA120/250 粘合 <3%、MA20 在两者上方且上行、收盘站上 MA20
    ma120 = c.rolling(120).mean()
    ma250 = c.rolling(250).mean()
    spread_l = (pd.concat([ma120, ma250], axis=1).max(axis=1)
                / pd.concat([ma120, ma250], axis=1).min(axis=1) - 1).values
    out["三线开花式"] = (spread_l < 0.03) & (ma20s > ma120).values \
        & (ma20s > ma250).values & (ma20s > ma20s.shift(5)).values & (cv > ma20s.values)
    # 多方炮式：两阳夹一阴（阴收盘不落出首阳实体、三阳收盘越过首阳收盘）
    out["多方炮式"] = (cv > ov) & (np.roll(cv, 1) < np.roll(ov, 1)) \
        & (np.roll(cv, 2) > np.roll(ov, 2)) & (np.roll(cv, 1) >= np.roll(ov, 2)) \
        & (np.roll(ov, 1) <= np.roll(cv, 2) * 1.01) & (cv > np.roll(cv, 2))
    # 平台突破式：前 40 日（t-41..t-2）平台振幅 ≤13%、今日收盘突破平台高点
    # 且昨日未突破、量 ≥1.3×前 5 日均量（图形战法「平台突破」同口径）
    ph40 = h.shift(2).rolling(40).max().values
    pl40 = l.shift(2).rolling(40).min().values
    prng40 = (ph40 - pl40) / np.where(pl40 > 0, pl40, np.nan)
    out["平台突破式"] = (prng40 <= 0.13) & (cv > ph40) \
        & (np.roll(cv, 1) <= ph40) & (vv >= 1.3 * vol5_prev)
    # 仙人指路式：上升趋势（收盘 >MA20 且 MA20 上行）长上影探路（单根判定）
    rng1 = hv - lv
    body1 = np.abs(cv - ov)
    upper1 = hv - np.maximum(cv, ov)
    out["仙人指路式"] = (rng1 > 0) & (cv > ma20s.values) \
        & (ma20s.values > np.roll(ma20s.values, 5)) \
        & (upper1 >= 2 * np.maximum(body1, 1e-9)) & (body1 <= 0.35 * rng1) \
        & (upper1 / np.where(cv > 0, cv, np.nan) >= 0.015) \
        & (chg >= -2.5) & (chg <= 3.5) & (vr <= 2.5)
    # —— 交叉结构类（金蜘蛛 / 老鸭头 / 海底捞月）：先备金叉/死叉下标表 ——
    def _cross_list(a: np.ndarray, b: np.ndarray, up: bool) -> list[int]:
        out_x = []
        for i in range(1, n):
            if np.isnan(a[i]) or np.isnan(b[i]) or np.isnan(a[i - 1]) or np.isnan(b[i - 1]):
                continue
            if up and a[i - 1] <= b[i - 1] and a[i] > b[i]:
                out_x.append(i)
            if not up and a[i - 1] >= b[i - 1] and a[i] < b[i]:
                out_x.append(i)
        return out_x

    import bisect

    def _last_le(xs: list[int], hi: int, lo: int = 0) -> int | None:
        j = bisect.bisect_right(xs, hi) - 1
        return xs[j] if j >= 0 and xs[j] >= lo else None

    ma5v, ma10v, ma20v, ma60v = (ma5.values, ma10.values,
                                ma20s.values, ma60.values)
    # 金蜘蛛式：5/10、5/20、10/20 三金叉跨度 ≤4、交叉价差 ≤2%、完成距今
    # ≤3 根、MA5>MA10>MA20（三叉各自的最近金叉按 as-of 口径逐根取）
    g510 = _cross_list(ma5v, ma10v, True)
    g520 = _cross_list(ma5v, ma20v, True)
    g1020 = _cross_list(ma10v, ma20v, True)

    def _last_arr(xs: list[int]) -> np.ndarray:
        arr = np.full(n, -1, dtype=int)
        for x in xs:
            arr[x:] = x
        return arr

    l510, l520, l1020 = _last_arr(g510), _last_arr(g520), _last_arr(g1020)
    spider = np.zeros(n, dtype=bool)
    for t in range(n):
        x1, x2, x3 = l510[t], l520[t], l1020[t]
        if min(x1, x2, x3) < 0:
            continue
        done_i, span_i = max(x1, x2, x3), max(x1, x2, x3) - min(x1, x2, x3)
        if t - done_i > 3 or span_i > 4:
            continue
        pxs = [(ma5v[x1] + ma10v[x1]) / 2, (ma5v[x2] + ma20v[x2]) / 2,
               (ma10v[x3] + ma20v[x3]) / 2]
        if min(pxs) <= 0 or (max(pxs) - min(pxs)) / min(pxs) > 0.02:
            continue
        if ma5v[t] > ma10v[t] > ma20v[t]:
            spider[t] = True
    out["金蜘蛛式"] = spider
    # 老鸭头式：金叉 g1（MA60 上方）→ 冲高 ≥5% → 死叉 d1（间隔 4~25）→
    # 再金叉 g2，回落期 close/MA60 ≥0.96，g2 处量比 1.0~3.0；信号落在
    # [g2, g2+3]（as-of 口径近似：量比按 g2 时点值，不随 t 滚动重算）
    g_all = _cross_list(ma5v, ma10v, True)
    d_all = _cross_list(ma5v, ma10v, False)
    duck = np.zeros(n, dtype=bool)
    ratio_cm = cv / np.where(ma60v > 0, ma60v, np.nan)
    for g2 in g_all:
        d1 = _last_le(d_all, g2 - 4, g2 - 25)
        if d1 is None:
            continue
        g1 = _last_le(g_all, d1 - 1, d1 - 40)
        if g1 is None or np.isnan(ma60v[g1]):
            continue
        if ma5v[g1] < ma60v[g1] * 0.99 or ma10v[g1] < ma60v[g1] * 0.99:
            continue
        if cv[g1:d1 + 1].max() < cv[g1] * 1.05:
            continue
        seg_ratio = ratio_cm[d1:g2 + 1]
        seg_ratio = seg_ratio[~np.isnan(seg_ratio)]
        if len(seg_ratio) == 0 or seg_ratio.min() < 0.96:
            continue
        if g2 >= 6:
            vr_g2 = vv[max(g2 - 1, 0):g2 + 1].mean() / max(vv[g2 - 6:g2 - 1].mean(), 1e-9)
        else:
            vr_g2 = 0.0
        if 1.0 <= vr_g2 <= 3.0:
            duck[g2:min(n, g2 + 4)] = True
    out["老鸭头式"] = duck
    # 海底捞月式：MA13 死叉 MA34 后 40 根内再金叉（完成距今 ≤3），MA55
    # 走平/上行（10 日变化 ≥-0.5%），收盘站上 MA13
    if n >= 90:
        ma13v = c.rolling(13).mean().values
        ma34v = c.rolling(34).mean().values
        ma55v = c.rolling(55).mean().values
        g1334 = _cross_list(ma13v, ma34v, True)
        d1334 = _cross_list(ma13v, ma34v, False)
        cand = np.zeros(n, dtype=bool)
        for gg in g1334:
            if _last_le(d1334, gg - 1, gg - 40) is not None:
                cand[gg:min(n, gg + 4)] = True
        ma55_ok = np.zeros(n, dtype=bool)
        ma55_ok[10:] = ma55v[10:] >= ma55v[:-10] * 0.995
        out["海底捞月式"] = cand & ma55_ok & (cv > ma13v)
    else:
        out["海底捞月式"] = np.zeros(n, dtype=bool)
    # 单阳不破式：逐根找 [t-8, t-4] 内最近一根大阳（首个命中即判定，与
    # tactic_patterns 的扫描-即断口径一致），其后低点不破阳线低点×0.995
    single_yang = np.zeros(n, dtype=bool)
    big_yang = (cv > ov) & (chg >= 6.0)
    for t in range(9, n):
        j_found = -1
        for j in range(t - 4, t - 9, -1):
            if j >= 1 and big_yang[j]:
                j_found = j
                break
        if j_found < 0:
            continue
        if lv[j_found + 1:t + 1].min() >= lv[j_found] * 0.995 \
                and cv[t] > ov[t] and cv[t] >= cv[j_found] * 0.99:
            single_yang[t] = True
    out["单阳不破式"] = single_yang
    # 黄金坑式：阶段高点（[t-45, t-16] 收盘最高）后挖坑（低点 ≤高点×0.88，
    # 坑底距今 ≤20），收盘回到高点 97% 上方且较坑底回升 ≥8%。
    # 注：图形战法 tactic_patterns 的高点下标取法为镜像式（疑似其内部口径），
    # 本回放按语义口径（窗口内 argmax）实现，差异在此标明。
    pit_sig = np.zeros(n, dtype=bool)
    for t in range(49, n):
        win = cv[t - 45:t - 15]
        p_idx = t - 45 + int(np.argmax(win))
        peak = cv[p_idx]
        seg_low = lv[p_idx:t - 3]
        if len(seg_low) < 5:
            continue
        l_idx = p_idx + int(np.argmin(seg_low))
        pit = lv[l_idx]
        if pit <= peak * 0.88 and t - l_idx <= 20 \
                and cv[t] >= peak * 0.97 and cv[t] >= pit * 1.08:
            pit_sig[t] = True
    out["黄金坑式"] = pit_sig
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
    """二十二式逐个：最近信号 / 当前状态 / 历史统计。df 需 ≥130 根。"""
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
