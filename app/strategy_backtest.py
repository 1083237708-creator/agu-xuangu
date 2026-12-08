"""策略信号回放（v4 新增，v5 扩至二十二式，侦察整合轮扩至六十五式）：命名战法的逐根信号机 + 本标的历史统计。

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

    # ================= 侦察整合轮四十三式（口径与 strategies.py 同源） ====
    lu_a = chg >= 9.5
    e13 = c.ewm(span=13, adjust=False).mean()
    e34 = c.ewm(span=34, adjust=False).mean()
    e55 = c.ewm(span=55, adjust=False).mean()
    e13v, e34v, e55v = e13.values, e34.values, e55.values
    ma250s = c.rolling(250).mean()
    # 回踩年线式：MA250 走平上行、近 5 日回踩年线 ±3% 不破、收阳站稳
    touch250 = ((l <= ma250s * 1.03) & (l >= ma250s * 0.96)).values
    touch250_5 = np.zeros(n, dtype=bool)
    for i in range(n):
        touch250_5[i] = bool(touch250[max(0, i - 4):i + 1].any())
    out["回踩年线式"] = (ma250s.values >= np.roll(ma250s.values, 21) * 0.995) \
        & touch250_5 & (cv > ma250s.values) & (chg > 0)
    # 停机坪式：涨停后 3~6 日高位横盘（守涨停收盘 95%、振幅 ≤7%、缩量）
    apron = np.zeros(n, dtype=bool)
    for j in np.where(lu_a)[0]:
        base = cv[j]
        v_at = vv[j:j + 2].mean() if j + 1 < n else vv[j]
        for t in range(j + 3, min(j + 7, n)):
            seg_c = cv[j + 1:t + 1]
            if (seg_c >= base * 0.95).all() \
                    and seg_c.max() / seg_c.min() - 1 <= 0.07 \
                    and vv[t - 1:t + 1].mean() < v_at:
                apron[t] = True
    out["停机坪式"] = apron
    # 涨停洗盘式：涨停后 1 日阴线洗盘不破半分位、其后 1~2 日收复涨停收盘
    wash = np.zeros(n, dtype=bool)
    for j in np.where(lu_a)[0]:
        if j + 1 >= n:
            continue
        mid_j = (ov[j] + cv[j]) / 2
        if cv[j + 1] >= mid_j and chg[j + 1] < 2:
            for t in (j + 2, j + 3):
                if t < n and cv[t] > cv[j] and cv[t] > ov[t]:
                    wash[t] = True
    out["涨停洗盘式"] = wash
    # 一进二式：昨日首板（前 10 日无涨停）、今日高开 ≥2% 二板
    lu_prior10 = np.zeros(n, dtype=bool)
    for i in range(n):
        lu_prior10[i] = bool(lu_a[max(0, i - 10):i].any())
    first_y = np.roll(lu_a, 1) & ~np.roll(lu_prior10, 1)
    first_y[0] = False
    gap_a = ov / np.roll(cv, 1) - 1
    out["一进二式"] = first_y & (gap_a >= 0.02) & lu_a
    # 跌停错杀式：上升趋势中跌停、1~3 日内收复跌停前收盘
    mistake = np.zeros(n, dtype=bool)
    ma60v = ma60.values
    for j in np.where(chg <= -9.5)[0]:
        if j < 61:
            continue
        if cv[j - 1] > ma60v[j - 1] and ma60v[j - 1] > ma60v[j - 6]:
            for t in range(j + 1, min(j + 4, n)):
                if cv[t] >= cv[j - 1] * 0.99:
                    mistake[t] = True
                    break
    out["跌停错杀式"] = mistake
    # 龙回头式：30 日 ≥2 涨停、自高点回撤 8%~25%、缩量回踩 MA10、收阳
    lu30 = pd.Series(lu_a).rolling(30).sum().values
    peak30 = c.rolling(30).max().values
    retrace = (peak30 - cv) / np.where(peak30 > 0, peak30, np.nan) * 100
    low3min = l.rolling(3).min().values
    ma10max3 = ma10.rolling(3).max().values
    near10 = (cv <= ma10.values * 1.06) & (low3min <= ma10max3 * 1.02)
    shrink_v = (v.rolling(5).mean() < v.rolling(30).mean() * 0.75).values
    out["龙回头式"] = (lu30 >= 2) & (retrace >= 8) & (retrace <= 25) \
        & near10 & shrink_v & (chg > 0)
    # 首阴式：≥2 连板后第一根阴线
    lu_run = np.zeros(n, dtype=int)
    for i in range(n):
        lu_run[i] = lu_run[i - 1] + 1 if lu_a[i] else 0
    out["首阴式"] = (np.roll(lu_run, 1) >= 2) & (chg < 0) & ~lu_a
    out["首阴式"][0] = False
    # 一阳穿三线 / 出水芙蓉 / 蛟龙出海（三式同源、附加条件不同）
    max3 = pd.concat([ma5, ma10, ma20s], axis=1).max(axis=1)
    min3 = pd.concat([ma5, ma10, ma20s], axis=1).min(axis=1)
    cross3 = (np.roll(cv, 1) < np.roll(min3.values, 1)) & (cv > max3.values) & (cv > ov)
    spread3_y = (max3.shift(1) / min3.shift(1) - 1).values
    out["一阳穿三线式"] = cross3 & (vr >= 1.2)
    out["出水芙蓉式"] = cross3 & (spread3_y < 0.03) & (chg >= 5) & (vr >= 1.8)
    out["蛟龙出海式"] = cross3 & (pos120 < 0.5) & (vr >= 2.0)
    # 涨停回马枪式：涨停后 3~8 日回踩不破 93%、缩量、今日重上漲停收盘
    comeback = np.zeros(n, dtype=bool)
    for j in np.where(lu_a)[0]:
        for t in range(j + 4, min(j + 10, n)):
            seg_c = cv[j + 1:t]
            if not len(seg_c):
                continue
            if seg_c.min() >= cv[j] * 0.93 \
                    and vv[j + 1:t].mean() < vv[j] * 0.8 \
                    and cv[t] > cv[j] and chg[t] > 2:
                comeback[t] = True
    out["涨停回马枪式"] = comeback
    # 双响炮式：首板后整理（守开盘×0.9、不超收盘×1.15）今日再涨停
    cannon = np.zeros(n, dtype=bool)
    for t in np.where(lu_a)[0]:
        for j in range(t - 2, max(t - 31, 0), -1):
            if not lu_a[j]:
                continue
            seg_c = cv[j + 1:t]
            if len(seg_c) and (seg_c >= ov[j] * 0.9).all() \
                    and (seg_c <= cv[j] * 1.15).all():
                cannon[t] = True
            break
    out["双响炮式"] = cannon
    # 二板定龙头式
    out["二板定龙头式"] = lu_a & np.roll(lu_a, 1) & (vv >= np.roll(vv, 1) * 1.5)
    out["二板定龙头式"][0] = False
    # 龙头反包式：强势股大阴后 1~3 日大阳反包阴线实体
    engulf = np.zeros(n, dtype=bool)
    for t in range(25, n):
        strong = lu_a[max(0, t - 25):max(0, t - 3)].any() \
            or cv[t - 4] / cv[t - 24] - 1 >= 0.2
        if not strong:
            continue
        for j in range(t - 1, t - 4, -1):
            if chg[j] <= -5 and cv[t] >= ov[j] and chg[t] >= 5 and vr[t] >= 1.3:
                engulf[t] = True
                break
    out["龙头反包式"] = engulf
    # 二波战法式：首波 ≥30% 后回调 15%~35%、今日放量突破首波前高
    wave2 = np.zeros(n, dtype=bool)
    for t in range(59, n):
        win = cv[t - 45:t - 9]
        if not len(win):
            continue
        pos = t - 45 + int(np.argmax(win))
        if pos < 25:
            continue
        peak = cv[pos]
        if peak / cv[pos - 25] - 1 < 0.3:
            continue
        pull = (peak - cv[pos + 1:t].min()) / peak if t > pos + 1 else 0
        if 0.15 <= pull <= 0.35 and cv[t] > peak and vr[t] >= 1.5:
            wave2[t] = True
    out["二波战法式"] = wave2
    # 弱转强式：昨日烂板（涨停但低点涨幅 <6%）或大阴、今日高开 ≥3% 涨停
    rotten_y = np.roll(lu_a, 1) & (np.roll(lv, 1) / np.roll(cv, 2) - 1 < 0.06)
    bigyin_y = np.roll(chg, 1) <= -5
    out["弱转强式"] = (rotten_y | bigyin_y) & (gap_a >= 0.03) & lu_a
    # T字板式：开盘/收盘 ≥昨收×1.095、低点 ≤昨收×1.065
    pc_a = np.roll(cv, 1)
    out["T字板式"] = (ov >= pc_a * 1.095) & (cv >= pc_a * 1.095) & (lv <= pc_a * 1.065)
    out["T字板式"][0] = False
    # 红杏出墙式：收盘上穿 EMA13、EMA13 走平、此前下跌/低位
    cross_e13 = (np.roll(cv, 1) <= np.roll(e13v, 1)) & (cv > e13v)
    flat_e13 = e13v >= np.roll(e13v, 3) * 0.998
    high120 = h.rolling(120).max().values
    declined_a = (np.roll(cv, 60) > np.roll(cv, 20)) \
        | (cv < np.where(high120 > 0, high120, np.nan) * 0.75)
    out["红杏出墙式"] = cross_e13 & flat_e13 & declined_a
    # 蚂蚁上树式：三线粘合 <10%、近 5 日 ≥4 根小阳、5 日涨 3%~15%、站上 EMA55、量温和放大
    emax = pd.concat([e13, e34, e55], axis=1).max(axis=1)
    emin = pd.concat([e13, e34, e55], axis=1).min(axis=1)
    spread_e = (emax / emin - 1).values
    small_yang_n = pd.Series(((chg >= 0) & (chg <= 5)).astype(int)).rolling(5).sum().values
    gain5_a = cv / np.roll(cv, 5) - 1
    v5m = v.rolling(5).mean().values
    v5m_prev = np.roll(v5m, 5)
    out["蚂蚁上树式"] = (spread_e < 0.10) & (small_yang_n >= 4) \
        & (gain5_a >= 0.03) & (gain5_a <= 0.15) & (cv > e55v) \
        & (v5m > v5m_prev) & (v5m < v5m_prev * 2)
    # 黑客点击式：13/55 线距 <0.5%、开盘在 55 线上、收阴回踩不破
    dist_e = np.abs(e13v - e55v) / np.where(e55v > 0, e55v, np.nan)
    out["黑客点击式"] = (dist_e < 0.005) & (ov >= e55v) & (cv < ov) & (lv >= e55v * 0.99)
    # 梅开二度式：EMA13 二次金叉 EMA34、期间收盘不下 EMA55×0.98
    g1334b = _cross_list(e13v, e34v, True)
    meikai = np.zeros(n, dtype=bool)
    for gi, g2 in enumerate(g1334b):
        prior = [x for x in g1334b[:gi] if x <= g2 - 10]
        if not prior:
            continue
        g1 = prior[-1]
        seg_ok = bool((cv[g1:g2 + 1] >= e55v[g1:g2 + 1] * 0.98).all())
        if seg_ok:
            meikai[g2:min(n, g2 + 3)] = True
    out["梅开二度式"] = meikai
    # 揭竿而起式：昨日三线粘合 <5%、今日阳 ≥3% 站上三线创 5 日新高放量
    spread_e_y = np.roll(spread_e, 1)
    out["揭竿而起式"] = (spread_e_y < 0.05) & (chg >= 3) & (cv > emax.values) \
        & (cv >= pd.Series(cv).rolling(5).max().values) & (vr >= 1.5)
    # 三线推进式：13>34>55 多头、三线齐升、站上 13 线、前期 60 日振幅 <30%
    h60s = h.shift(10).rolling(60).max().values
    l60s = l.shift(10).rolling(60).min().values
    amp60 = (h60s - l60s) / np.where(l60s > 0, l60s, np.nan)
    rising_e = (e13v > np.roll(e13v, 5)) & (e34v > np.roll(e34v, 5)) & (e55v > np.roll(e55v, 5))
    out["三线推进式"] = (e13v > e34v) & (e34v > e55v) & rising_e & (cv > e13v) & (amp60 < 0.30)
    # 投石问路式：EMA13 金叉 EMA34（≤2 日）但仍在 EMA55 之下
    toushi = np.zeros(n, dtype=bool)
    for g in g1334b:
        toushi[g:min(n, g + 3)] = True
    out["投石问路式"] = toushi & (e13v < e55v)
    # 三金叉见底式：3 日内均线/均量/MACD 三金叉 + 底部（收盘 <MA60×1.02）
    def _cross_mask(xs):
        m = np.zeros(n, dtype=bool)
        for x in xs:
            m[x:min(n, x + 4)] = True
        return m

    vma5, vma10 = v.rolling(5).mean(), v.rolling(10).mean()
    out["三金叉见底式"] = _cross_mask(_cross_list(ma5v, ma10v, True)) \
        & _cross_mask(_cross_list(vma5.values, vma10.values, True)) \
        & _cross_mask(_cross_list(dif_s.values, dea_s.values, True)) \
        & (cv < ma60v * 1.02)
    # 青龙取水式：沿 MA60 盘升（贴合度 ≥0.6）、MA60 上行、近 5 日回踩 + 量芝麻点、收阳站回
    hug = pd.Series((np.abs(cv / np.where(ma60v > 0, ma60v, np.nan) - 1) <= 0.08).astype(float)).rolling(60).mean().values
    touch60 = ((l <= ma60 * 1.02) & (l >= ma60 * 0.95)).values
    touch60_5 = np.zeros(n, dtype=bool)
    for i in range(n):
        touch60_5[i] = bool(touch60[max(0, i - 4):i + 1].any())
    dry_v = (v.rolling(5).min() <= v.rolling(20).mean() * 0.5).values
    out["青龙取水式"] = (hug >= 0.6) & (ma60v > np.roll(ma60v, 20)) & touch60_5 \
        & dry_v & (cv > ma60v) & (chg > 0)
    # 葛兰碧买点式（MA60 四类买点）
    gran = np.zeros(n, dtype=bool)
    for t in range(70, n):
        m1, m6, m11 = ma60v[t], ma60v[t - 5], ma60v[t - 10]
        if np.isnan(m11):
            continue
        if m1 > m6 and m6 <= m11 * 1.001 and cv[t - 1] <= ma60v[t - 1] and cv[t] > m1:
            gran[t] = True
        elif cv[t] > m1 and m1 > m6 and any(
                lv[i] <= ma60v[i] * 1.02 and cv[i] >= ma60v[i]
                for i in (t - 2, t - 1, t)):
            gran[t] = True
        elif cv[t] > m1 and any(cv[i] < ma60v[i] for i in (t - 3, t - 2, t - 1)):
            gran[t] = True
        elif cv[t - 1] <= ma60v[t - 1] * 0.92 and m1 >= m6 * 0.998 and chg[t] > 0:
            gran[t] = True
    out["葛兰碧买点式"] = gran
    # 黄金柱式：柱日（t-3）倍量/高量 + 后 3 日不破实底 + 量缩
    def _pillar_ok(j):
        if j < 1:
            return False
        dbl = vv[j] >= vv[j - 1] * 2
        hi60 = vv[j] >= vv[max(0, j - 60):j + 1].max() * 0.999
        if not (dbl or hi60):
            return False
        return bool((cv[j + 1:j + 4] >= ov[j]).all()) and vv[j + 3] < vv[j + 1]

    pillar_arr = np.zeros(n, dtype=bool)
    for j in range(1, n - 3):
        pillar_arr[j] = _pillar_ok(j)
    golden = np.zeros(n, dtype=bool)
    for j in np.where(pillar_arr)[0]:
        golden[j + 3] = True
    out["黄金柱式"] = golden
    # 回踩黄金线式：已确立黄金柱的实底线，近 3 日回踩不破、今日放量收阳
    gline = np.zeros(n, dtype=bool)
    for j in np.where(pillar_arr)[0]:
        line = ov[j]
        for t in range(j + 4, min(j + 16, n)):
            touched = bool(((lv[t - 2:t + 1] <= line * 1.02)
                            & (lv[t - 2:t + 1] >= line * 0.97)).any())
            if touched and cv[t] > line and chg[t] > 0 and vr[t] >= 1.3:
                gline[t] = True
    out["回踩黄金线式"] = gline
    # 高量不破式：高量柱后 3~10 日收盘不破其实底（状态型）
    hv_hold = np.zeros(n, dtype=bool)
    for j in range(1, n):
        dbl = vv[j] >= vv[j - 1] * 2
        hi60 = vv[j] >= vv[max(0, j - 60):j + 1].max() * 0.999
        if not (dbl or hi60):
            continue
        for t in range(j + 3, min(j + 11, n)):
            if (cv[j + 1:t + 1] >= ov[j]).all():
                hv_hold[t] = True
    out["高量不破式"] = hv_hold
    # 极阴次阳式：昨日放量大阴、今日阳线收复实体过半
    mid_y = (np.roll(ov, 1) + np.roll(cv, 1)) / 2
    out["极阴次阳式"] = (np.roll(chg, 1) <= -5) & (np.roll(cv, 1) < np.roll(ov, 1)) \
        & (np.roll(vv, 1) >= np.roll(v.rolling(5).mean().values, 2) * 1.3) \
        & (cv >= mid_y) & (cv > ov)
    # 假阴真阳式：昨日高开假阴放量、今日收盘过昨日开盘（实顶）
    fake_y = (np.roll(ov, 1) > np.roll(cv, 2)) & (np.roll(cv, 1) < np.roll(ov, 1)) \
        & (np.roll(cv, 1) > np.roll(cv, 2)) & (np.roll(vv, 1) > np.roll(vv, 2))
    out["假阴真阳式"] = fake_y & (cv > np.roll(ov, 1))
    # 百日低量式：昨日量为近 100 日地量（容差 10%）、今日倍量阳启动
    low100_y = np.roll(v.rolling(100).min().values, 1)
    out["百日低量式"] = (np.roll(vv, 1) <= low100_y * 1.1) \
        & (vv >= np.roll(vv, 1) * 2) & (chg >= 2)
    # 梯量柱式：三日量逐日递增 ≥10%、第四日不回落
    lad_v = (np.roll(vv, 2) >= np.roll(vv, 3) * 1.1) & (np.roll(vv, 1) >= np.roll(vv, 2) * 1.1)
    day4_ok = ((chg >= 0) & (vv < np.roll(vv, 1))) | ((chg > 0) & (vv >= np.roll(vv, 1)))
    out["梯量柱式"] = lad_v & day4_ok
    # 凹口淘金式：长阴短柱凹口、平衡线（阴线收盘）企稳、今日阳线启动
    aokou = np.zeros(n, dtype=bool)
    for t in range(39, n):
        for j in range(t - 2, max(t - 12, 0), -1):
            if chg[j] > -6:
                continue
            if vv[j] > vv[max(0, j - 20):j].mean() * 1.2:
                continue
            line = cv[j]
            seg_c = cv[j + 1:t]
            if len(seg_c) and (np.abs(seg_c / line - 1) <= 0.06).all() \
                    and chg[t] >= 2 and cv[t] > line:
                aokou[t] = True
            break
    out["凹口淘金式"] = aokou
    # 长腿踩线式：昨日长下影（≥2 倍实体）踩 MA20/MA60/前低、今日收阳
    body_y = np.abs(np.roll(cv, 1) - np.roll(ov, 1))
    lower_y = np.minimum(np.roll(ov, 1), np.roll(cv, 1)) - np.roll(lv, 1)
    sup60 = l.shift(1).rolling(60).min().values
    on_line = (np.abs(np.roll(lv, 1) - np.roll(ma20v, 1)) / np.roll(ma20v, 1) <= 0.015) \
        | (np.abs(np.roll(lv, 1) - np.roll(ma60v, 1)) / np.roll(ma60v, 1) <= 0.015) \
        | (np.abs(np.roll(lv, 1) - np.roll(sup60, 1)) / np.roll(sup60, 1) <= 0.015)
    out["长腿踩线式"] = (lower_y >= 2 * np.maximum(body_y, 1e-9)) & on_line & (cv > ov)
    # 价升量缩式：创 20 日新高、量 ≤前 20 日最大量一半、均量萎缩、站上 MA20
    newhi20 = cv >= pd.Series(cv).rolling(20).max().values
    vmax_prev20 = np.roll(v.rolling(20).max().values, 1)
    out["价升量缩式"] = newhi20 & (vv <= vmax_prev20 * 0.5) \
        & (v.rolling(5).mean().values < v.rolling(20).mean().values * 0.8) \
        & (cv > ma20v)
    # 倍量过左峰式：量 ≥昨日 2 倍、收盘突破左峰（前 120 日最高价）
    peak_l = h.shift(1).rolling(120).max().values
    out["倍量过左峰式"] = (vv >= np.roll(vv, 1) * 2) & (cv > peak_l) \
        & (np.roll(cv, 1) <= peak_l)
    # 接力小双阳式：40 日双底（两低差 ≤2%）后双阳接力
    dyang = np.zeros(n, dtype=bool)
    for t in range(44, n):
        lows = lv[t - 39:t + 1]
        i2 = 30 + int(np.argmin(lows[30:]))
        head = lows[:i2 - 3]
        if not len(head):
            continue
        i1 = int(np.argmin(head))
        if abs(lows[i2] - lows[i1]) / lows[i1] > 0.02:
            continue
        if cv[t] > ov[t] and cv[t - 1] > ov[t - 1] and lv[t] > lv[t - 1] \
                and cv[t] > lows[i2]:
            dyang[t] = True
    out["接力小双阳式"] = dyang
    # 价托式：三金叉 10 日内成托、完成 ≤3 日、MA20 上行、非金蜘蛛紧凑型
    l510b, l520b, l1020b = _last_arr(g510), _last_arr(g520), _last_arr(g1020)
    jiatuo = np.zeros(n, dtype=bool)
    for t in range(n):
        x1, x2, x3 = l510b[t], l520b[t], l1020b[t]
        if min(x1, x2, x3) < 0:
            continue
        done_i, span_i = max(x1, x2, x3), max(x1, x2, x3) - min(x1, x2, x3)
        if t - done_i > 3 or span_i > 10:
            continue
        pxs = [(ma5v[x1] + ma10v[x1]) / 2, (ma5v[x2] + ma20v[x2]) / 2,
               (ma10v[x3] + ma20v[x3]) / 2]
        tight = min(pxs) > 0 and (max(pxs) - min(pxs)) / min(pxs) <= 0.02
        if span_i <= 4 and tight:
            continue  # 金蜘蛛口径，不重复计价托
        if ma20v[t] > ma20v[t - 3]:
            jiatuo[t] = True
    out["价托式"] = jiatuo
    # MACD底背离式：近 4 日股价 30 日新低、DIF 未创新低、其后金叉
    macd_div = np.zeros(n, dtype=bool)
    difv = dif_s.values
    deav = dea_s.values
    for t in range(59, n):
        pos = t - 3 + int(np.argmin(cv[t - 3:t + 1]))
        prior = cv[pos - 30:pos - 3]
        if not len(prior):
            continue
        p_pos = pos - 30 + int(np.argmin(prior))
        if not (cv[pos] <= cv[p_pos] * 1.005 and difv[pos] > difv[p_pos]):
            continue
        if any(difv[i] > deav[i] and difv[i - 1] <= deav[i - 1]
               for i in range(max(pos, t - 2), t + 1)):
            macd_div[t] = True
    out["MACD底背离式"] = macd_div
    # 筹码低位单峰密集式（回放代理口径）：近 120 日量加权收盘价分布的
    # 15%/85% 分位宽度 <12% 且中价位于 250 日振幅下半部。与 strategies
    # 的筹码模型口径不同（回放无法逐根重算换手模型），差异在此标明。
    dense = np.zeros(n, dtype=bool)
    for t in range(119, n):
        w_c = cv[t - 119:t + 1]
        w_v = vv[t - 119:t + 1]
        if w_v.sum() <= 0:
            continue
        order = np.argsort(w_c)
        cw = np.cumsum(w_v[order]) / w_v.sum()
        p15 = w_c[order][min(int(np.searchsorted(cw, 0.15)), 119)]
        p85 = w_c[order][min(int(np.searchsorted(cw, 0.85)), 119)]
        mid = (p15 + p85) / 2
        if mid <= 0:
            continue
        seg = slice(max(0, t - 249), t + 1)
        lo_r, hi_r = lv[seg].min(), hv[seg].max()
        if (p85 - p15) / mid * 100 < 12 and mid <= lo_r + (hi_r - lo_r) * 0.5:
            dense[t] = True
    out["筹码低位单峰密集式"] = dense
    # 月线反转式：日线重采样月线，5 月线由平转升且月收盘站其上（信号
    # 标在当月各交易日，as-of 口径：用截至当日的月收盘近似月收盘）
    monthly_sig = np.zeros(n, dtype=bool)
    try:
        _md = pd.DataFrame({"date": df["date"], "close": cv})
        _md["ym"] = pd.to_datetime(_md["date"]).dt.strftime("%Y-%m")
        _mclose = _md.groupby("ym")["close"].last()
        if len(_mclose) >= 8:
            _mma5 = _mclose.rolling(5).mean()
            _cond = {}
            for k in range(5, len(_mclose)):
                _cond[_mclose.index[k]] = bool(
                    _mclose.iloc[k] > _mma5.iloc[k]
                    and _mma5.iloc[k] > _mma5.iloc[k - 1]
                    and _mma5.iloc[k - 1] <= _mma5.iloc[k - 2] * 1.002)
            _bar_ym = _md["ym"].values
            for t in range(n):
                if _cond.get(_bar_ym[t]):
                    monthly_sig[t] = True
    except Exception:  # noqa: BLE001
        pass
    out["月线反转式"] = monthly_sig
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
    """六十五式逐个：最近信号 / 当前状态 / 历史统计。df 需 ≥130 根。"""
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
