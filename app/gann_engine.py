"""江恩引擎（v4 新增）：对齐群友「江恩理论交易系统」的可计算部分。

五件事：
1. 五维评分（价格/周期/形态/时间/量能，各 0-100）+ 加权多空计数；
2. 江恩信号流：按公开原著规则体系实现可计算的信号分类（时间窗、九点
   摆动、价格失衡、四类缺口、摆动结构、阶段极值、角度线穿越），每条信号
   带方向/强度/触发日期价位/规则说明（标注「书口径参考」）；
3. 规则历史验证：每条规则在本标的全部日线历史上回放，统计触发次数与
   5 日/20 日方向调整后胜率、平均涨幅——只是本标的历史样本，不代表未来；
4. 汇集：价位汇集（多类关键价位 0.5% 容差聚类，≥3 类来源重合标强位）+
   时间汇集（多锚点多周期窗口在未来 30 天内扎堆的日期）；
5. 角度线数据：最近确认摆动点为原点、单位价格 u（摆动段波动率法，与
   theories.gann 同口径），1×8~8×1 线族在当前日期的价位。

口径纪律（LEARNINGS 第八节）：时间计数用交易日；窗口是 ±2 交易日的观察
窗、只提示变盘概率、方向由价格结构定；角度线 u 的定法必须声明（本模块
用定法①摆动段波动率法）。信号回放只用触发当日及之前的数据（缺口分类
只用形成当日的量价特征，不用事后回补信息），避免未来函数。
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .patterns import _swing_points
from .theories import GANN_WINDOWS

FIB_WINDOWS = [34, 55, 89, 144, 233]
CONFLUENCE_WINDOWS = [45, 90, 180, 360] + FIB_WINDOWS
STATS_NOTE = "本标的历史样本，不代表未来"
_MIN_WARMUP = 60  # 规则回放的预热根数（此前不计触发）


# ---------------- 基础序列 ----------------

def _arrays(df: pd.DataFrame):
    df = df.reset_index(drop=True)
    return (df["date"], df["open"].values.astype(float), df["close"].values.astype(float),
            df["high"].values.astype(float), df["low"].values.astype(float),
            df["volume"].values.astype(float))


def _atr(c, h, l, n: int = 14) -> np.ndarray:
    prev = np.roll(c, 1)
    tr = np.maximum(h - l, np.maximum(np.abs(h - prev), np.abs(l - prev)))
    tr[0] = h[0] - l[0]
    return pd.Series(tr).ewm(alpha=1 / n, adjust=False).mean().values


def _swings(df: pd.DataFrame, win: int = 5):
    """摆动点 [(idx, 'H'/'L', price)]，idx 为 df 位置下标；确认滞后 win 根。"""
    return _swing_points(df, win=win)


def _anchor_series(n: int, swings, c, atr):
    """逐根的「当前锚点」：最后一个已确认摆动点（确认日 = 摆动日 + win）。

    返回 (a_idx, a_type, a_price, a_unit)：unit u = 锚点前一段摆动腿的
    价差/交易日数（波动率法）；无前一段时用 ATR 兜底。
    """
    win = 5
    a_idx = np.full(n, -1, dtype=int)
    a_type = [""] * n
    a_price = np.full(n, np.nan)
    a_unit = np.full(n, np.nan)
    cur = -1
    for t in range(n):
        while cur + 1 < len(swings) and swings[cur + 1][0] + win <= t:
            cur += 1
        if cur >= 0:
            i0, ty, pr = swings[cur]
            a_idx[t], a_type[t], a_price[t] = i0, ty, pr
            if cur >= 1:
                pi, _, pp = swings[cur - 1]
                a_unit[t] = abs(pr - pp) / max(i0 - pi, 1)
            else:
                a_unit[t] = atr[t] if atr[t] > 0 else np.nan
    return a_idx, a_type, a_price, a_unit


def _leg_list(swings):
    """摆动腿 [(end_idx, dir, amp, days)]：dir=+1 上行腿（止于高点）。"""
    legs = []
    for (i0, _, p0), (i1, t1, p1) in zip(swings, swings[1:]):
        legs.append((i1, 1 if t1 == "H" else -1, abs(p1 - p0), max(i1 - i0, 1)))
    return legs


# ---------------- 规则回放（只用触发当日及之前数据） ----------------

def _rule_angle_cross(c, a_idx, a_type, a_price, a_unit):
    """收盘穿越 1×1 角度线：上穿（锚为低点）/下穿（锚为高点）记多，反之记空。"""
    out = []
    n = len(c)
    line = np.full(n, np.nan)
    for t in range(n):
        if a_idx[t] >= 0 and not np.isnan(a_unit[t]):
            sign = 1 if a_type[t] == "L" else -1
            line[t] = a_price[t] + sign * a_unit[t] * (t - a_idx[t])
    for t in range(_MIN_WARMUP, n):
        if np.isnan(line[t]) or np.isnan(line[t - 1]):
            continue
        if a_idx[t] != a_idx[t - 1]:
            continue  # 锚点切换日不判穿越（线本身跳变）
        d0, d1 = c[t - 1] - line[t - 1], c[t] - line[t]
        if d0 <= 0 < d1:
            out.append((t, 1))
        elif d0 >= 0 > d1:
            out.append((t, -1))
    return out


def _rule_time_window(a_idx, a_type, n):
    """距锚点交易日数进入窗口（±2）首日触发；方向按锚点类型（低点→多）。"""
    out = []
    prev_key = None
    for t in range(_MIN_WARMUP, n):
        if a_idx[t] < 0:
            continue
        days = t - a_idx[t]
        hit_w = None
        for w in GANN_WINDOWS:
            if abs(days - w) <= 2:
                hit_w = w
                break
        key = (int(a_idx[t]), hit_w) if hit_w else None
        if key is not None and key != prev_key:
            out.append((t, 1 if a_type[t] == "L" else -1))
        prev_key = key if hit_w else prev_key
        if hit_w is None:
            prev_key = None
    return out


def _rule_swing9(swings, atr, n):
    """九点摆动：摆动腿幅度 ≥ 9 个单位（单位=腿末 ATR14，本引擎口径）。"""
    out = []
    for end_i, d, amp, _days in _leg_list(swings):
        t = end_i + 5
        if t < _MIN_WARMUP or t >= n:
            continue
        u = atr[end_i]
        if u > 0 and amp >= 9 * u:
            out.append((t, d))
    return out


def _rule_imbalance(swings, n):
    """价格失衡：摆动腿幅度 ≥ 前 5 腿幅度中位数的 1.8 倍（异常摆动）。"""
    out = []
    legs = _leg_list(swings)
    for k, (end_i, d, amp, _days) in enumerate(legs):
        if k < 3:
            continue
        prev = [x[2] for x in legs[max(0, k - 5):k]]
        med = float(np.median(prev)) if prev else 0.0
        t = end_i + 5
        if med > 0 and amp >= 1.8 * med and _MIN_WARMUP <= t < n:
            out.append((t, d))
    return out


def _gap_rules(o, c, h, l, v):
    """四类缺口（分类只用形成当日及之前的量价特征）。

    衰竭：缺口方向上前 10 日已涨/跌 ≥12% → 方向反转记信号；
    突破：缺口越过前 20 日高/低点；持续：趋势同向（价在 MA20 同侧且
    MA20 同向）；普通：其余（震荡区内）。
    """
    out = {"gap_breakaway": [], "gap_runaway": [], "gap_common": [], "gap_exhaustion": []}
    n = len(c)
    ma20 = pd.Series(c).rolling(20).mean().values
    for i in range(_MIN_WARMUP, n):
        up = l[i] > h[i - 1]
        dn = h[i] < l[i - 1]
        if not (up or dn):
            continue
        g = 1 if up else -1
        prev10 = c[i - 1] / c[i - 11] - 1 if i >= 11 else 0.0
        if g * prev10 >= 0.12:
            out["gap_exhaustion"].append((i, -g))
            continue
        cross = (l[i] > np.max(h[i - 21:i - 1])) if up else (h[i] < np.min(l[i - 21:i - 1]))
        if cross:
            out["gap_breakaway"].append((i, g))
            continue
        trend = (not np.isnan(ma20[i - 1]) and (c[i - 1] - ma20[i - 1]) * g > 0
                 and (ma20[i - 1] - ma20[i - 6]) * g > 0)
        out["gap_runaway" if trend else "gap_common"].append((i, g))
    return out


def _rule_structure(swings, n):
    """摆动结构转变：HH+HL → 多，LH+LL → 空（状态发生变化时触发）。"""
    out = []
    state = 0
    highs = [s for s in swings if s[1] == "H"]
    lows = [s for s in swings if s[1] == "L"]
    events = []
    for lst, is_high in ((highs, True), (lows, False)):
        for a, b in zip(lst, lst[1:]):
            events.append((b[0] + 5, is_high, b[2] > a[2]))
    events.sort()
    hh = hl = None
    for t, is_high, higher in events:
        if is_high:
            hh = higher
        else:
            hl = higher
        if hh is None or hl is None:
            continue
        s = 1 if (hh and hl) else (-1 if (not hh and not hl) else 0)
        if s != 0 and s != state and _MIN_WARMUP <= t < n:
            out.append((t, s))
        if s != 0:
            state = s
    return out


def _rule_extreme(c, h, l):
    """阶段极值临近：当日高/低点进入前 120 日高/低点 1.5% 带内（去重触发）。"""
    out = []
    n = len(c)
    ph = pd.Series(h).rolling(120).max().shift(1).values
    pl = pd.Series(l).rolling(120).min().shift(1).values
    in_hi = in_lo = False
    for t in range(_MIN_WARMUP, n):
        hi = not np.isnan(ph[t]) and h[t] >= ph[t] * 0.985
        lo = not np.isnan(pl[t]) and l[t] <= pl[t] * 1.015
        if hi and not in_hi:
            out.append((t, -1))
        if lo and not in_lo:
            out.append((t, 1))
        in_hi, in_lo = hi, lo
    return out


RULE_DEFS = [
    ("angle_cross", "角度线穿越", "收盘穿越自最近摆动点的 1×1 角度线（书口径参考）"),
    ("time_window", "时间窗到达", "距摆动锚点的交易日数进入江恩窗口（±2 日观察窗，书口径参考）"),
    ("swing9", "九点摆动", "摆动腿幅度达 9 个单位价格（单位=腿末 ATR14，本引擎口径，书口径参考）"),
    ("imbalance", "价格失衡", "摆动腿幅度 ≥ 前 5 腿中位数的 1.8 倍，摆动异常放大（书口径参考）"),
    ("gap_breakaway", "突破缺口", "跳空越过前 20 日高/低点（书口径参考）"),
    ("gap_runaway", "持续缺口", "趋势同向的跳空（中继性质，书口径参考）"),
    ("gap_common", "普通缺口", "震荡区内的跳空（书口径参考）"),
    ("gap_exhaustion", "衰竭缺口", "同向急涨/急跌 ≥12% 后的跳空，方向反转观察（书口径参考）"),
    ("swing_structure", "摆动结构转变", "摆动高低点序列转为 HH+HL 或 LH+LL（书口径参考）"),
    ("stage_extreme", "阶段极值临近", "价格进入前 120 日高/低点 1.5% 带内（书口径参考）"),
]

_RULE_STRENGTH = {"angle_cross": "中", "time_window": "中", "swing9": "中",
                  "imbalance": "强", "gap_breakaway": "强", "gap_runaway": "强",
                  "gap_common": "弱", "gap_exhaustion": "中",
                  "swing_structure": "强", "stage_extreme": "弱"}
# 当前信号流的时效（触发距今 ≤ 此根数才进流）
_RULE_RECENCY = {"angle_cross": 10, "time_window": 4, "swing9": 15,
                 "imbalance": 15, "gap_breakaway": 10, "gap_runaway": 10,
                 "gap_common": 7, "gap_exhaustion": 7, "swing_structure": 20,
                 "stage_extreme": 5}


def forward_stats(triggers: list[tuple[int, int]], close: np.ndarray,
                  dedupe_gap: int = 5) -> dict:
    """触发点 → 5/20 日方向调整后胜率与平均涨幅（同向 5 根内去重）。"""
    kept: list[tuple[int, int]] = []
    last_idx = -10 ** 9
    for idx, d in sorted(triggers):
        if idx - last_idx >= dedupe_gap:
            kept.append((idx, d))
            last_idx = idx
    n = len(close)

    def stat(horizon: int):
        rets = [d * (close[i + horizon] / close[i] - 1) * 100
                for i, d in kept if i + horizon < n and close[i] > 0]
        if not rets:
            return {"n": 0, "win": None, "avg": None}
        return {"n": len(rets),
                "win": round(sum(1 for r in rets if r > 0) / len(rets) * 100, 1),
                "avg": round(float(np.mean(rets)), 2)}

    return {"triggers": len(kept), "s5": stat(5), "s20": stat(20)}


# ---------------- 汇集 ----------------

def _add_trading_days(d0: pd.Timestamp, ndays: int) -> pd.Timestamp:
    cur, left = d0, ndays
    while left > 0:
        cur = cur + pd.Timedelta(days=1)
        if cur.weekday() < 5:
            left -= 1
    return cur


def price_confluence(level_items: list[dict], price: float) -> list[dict]:
    """关键价位聚类：按价排序、0.5% 链式容差成簇；≥3 类来源重合标强位。

    level_items: [{label, price, family}]；family 为来源类别（均线/中枢/
    八分法/九方图/摆动极值/江恩线等），同类多条只算一类。
    """
    items = sorted((x for x in level_items if x.get("price")),
                   key=lambda x: x["price"])
    clusters: list[list[dict]] = []
    for it in items:
        if clusters and it["price"] <= clusters[-1][-1]["price"] * 1.005:
            clusters[-1].append(it)
        else:
            clusters.append([it])
    out = []
    for cl in clusters:
        fams = sorted({x["family"] for x in cl})
        mid = float(np.median([x["price"] for x in cl]))
        if price and mid < price * 0.995:
            side = "支撑"
        elif price and mid > price * 1.005:
            side = "阻力"
        else:
            side = "现价区"
        out.append({"price": round(mid, 2), "side": side,
                    "families": fams, "family_n": len(fams),
                    "sources": list(dict.fromkeys(x["label"] for x in cl)),
                    "strong": len(fams) >= 3})
    out.sort(key=lambda x: (not x["strong"], abs(x["price"] - price) if price else 0))
    return out[:8]


def time_confluence(df: pd.DataFrame, swings) -> list[dict]:
    """未来 30 天时间汇集：多锚点（最近摆动高/低点）× 多周期窗口的变盘日。

    窗口 = 江恩 45/90/180/360 + 斐波那契 34/55/89/144/233（混合用法，
    LEARNINGS 8.1 标注）；同一日期命中 ≥2 个（锚点×窗口）组合标变盘日候选。
    """
    n = len(df)
    if n < 30 or not swings:
        return []
    last_date = pd.Timestamp(df["date"].iloc[-1])
    anchors = []
    for typ, nm in (("H", "摆动高点"), ("L", "摆动低点")):
        cand = [s for s in swings if s[1] == typ]
        if cand:
            anchors.append((cand[-1], nm))
    hits: dict[str, list[str]] = {}
    for (ai, typ, ap), nm in anchors:
        days_since = n - 1 - ai
        anchor_date = pd.Timestamp(df["date"].iloc[ai])
        for w in CONFLUENCE_WINDOWS:
            ahead = w - days_since
            if 0 < ahead <= 21:  # 21 个交易日 ≈ 30 个自然日
                dstr = _add_trading_days(anchor_date, w).strftime("%Y-%m-%d")
                hits.setdefault(dstr, []).append(f"{nm}后{w}日")
    out = [{"date": d, "count": len(v), "from": v, "candidate": len(v) >= 2}
           for d, v in hits.items()]
    out.sort(key=lambda x: (-x["count"], x["date"]))
    return out[:6]


# ---------------- 五维评分 ----------------

def _interp(x: float, table: list[tuple[float, float]]) -> float:
    if x <= table[0][0]:
        return float(table[0][1])
    for (x0, y0), (x1, y1) in zip(table, table[1:]):
        if x <= x1:
            return y0 + (y1 - y0) * (x - x0) / max(x1 - x0, 1e-9)
    return float(table[-1][1])


def _five_dims(df, c, v, swings, gann: dict, a_idx, a_type) -> dict:
    n = len(c)
    price = float(c[-1])
    # 价格维：1×1 线位置 ±15、锚段八分位置 ±10、MA20/60 各 ±5、九方图位 ±5
    s_price = 50.0
    if gann.get("above_1x1") is not None:
        s_price += 15 if gann["above_1x1"] else -15
    anchor = gann.get("anchor") or {}
    # 锚段区间用最近两摆动点极值
    if len(swings) >= 2:
        lo = min(swings[-2][2], swings[-1][2])
        hi = max(swings[-2][2], swings[-1][2])
        if hi > lo:
            s_price += ((price - lo) / (hi - lo) - 0.5) * 20
    ma20 = pd.Series(c).rolling(20).mean().iloc[-1]
    ma60 = pd.Series(c).rolling(60).mean().iloc[-1]
    s_price += 5 if price > ma20 else -5
    s_price += 5 if price > ma60 else -5
    r_, s_ = gann.get("sq9_key_resistance"), gann.get("sq9_key_support")
    if r_ and s_:
        s_price += 5 if (r_ - price) > (price - s_) else -5
    # 周期维：锚点年龄与窗口关系（窗口内变盘概率高，方向随锚点类型）
    s_cycle = 50.0
    if a_idx[-1] >= 0:
        days = n - 1 - a_idx[-1]
        sgn = 1 if a_type[-1] == "L" else -1
        win = gann.get("time_window") or {}
        if win.get("in_window"):
            s_cycle = 50 + 18 * sgn
        elif win.get("days_to_next") is not None:
            dtn = win["days_to_next"]
            s_cycle = 50 + sgn * (12 if dtn <= 3 else 7 if dtn <= 7 else 3)
        if (a_type[-1] == "L" and price > a_price_now(a_idx, swings, n)) or \
           (a_type[-1] == "H" and price < a_price_now(a_idx, swings, n)):
            s_cycle += 4 * sgn
    # 形态维：摆动结构 + 最近腿方向 + 旗帜（近 20 日振幅收窄给中性偏稳）
    s_pat = 50.0
    highs = [s for s in swings if s[1] == "H"]
    lows = [s for s in swings if s[1] == "L"]
    if len(highs) >= 2 and len(lows) >= 2:
        hh, hl = highs[-1][2] > highs[-2][2], lows[-1][2] > lows[-2][2]
        s_pat = 72 if (hh and hl) else (28 if (not hh and not hl) else 50)
    legs = _leg_list(swings)
    if legs:
        s_pat += 6 * legs[-1][1]
    # 时间维：未来 30 天窗口汇集密度 × 最近锚点方向
    tc = time_confluence(df, swings)
    density = sum(x["count"] for x in tc)
    s_time = 50.0
    if a_idx[-1] >= 0 and density:
        s_time = 50 + (1 if a_type[-1] == "L" else -1) * min(density, 5) * 5
    # 量能维：5/20 量比、OBV 斜率、最近摆动腿量能对比
    s_vol = 50.0
    if n >= 25:
        vr = v[-5:].mean() / max(v[-20:].mean(), 1e-9)
        s_vol += _interp(vr, [(0.6, -12), (0.85, -5), (1.0, 0), (1.3, 7), (1.8, 13)])
        obv = np.cumsum(np.sign(np.diff(c, prepend=c[0])) * v)
        s_vol += 9 if obv[-1] > obv[-11:].mean() else -9
    if len(swings) >= 3:
        (i0, _, _), (i1, _, _), (i2, _, _) = swings[-3], swings[-2], swings[-1]
        up_leg = v[i0:i1 + 1].mean() if swings[-2][1] == "H" else v[i1:i2 + 1].mean()
        dn_leg = v[i1:i2 + 1].mean() if swings[-2][1] == "H" else v[i0:i1 + 1].mean()
        if dn_leg > 0:
            s_vol += 8 if up_leg > dn_leg else -8

    def cl(x):
        return int(max(0, min(100, round(x))))

    return {"price": cl(s_price), "cycle": cl(s_cycle), "pattern": cl(s_pat),
            "time": cl(s_time), "volume": cl(s_vol)}


def a_price_now(a_idx, swings, n) -> float:
    """当前锚点价格（辅助：五维周期维用）。"""
    if a_idx[-1] < 0:
        return float("nan")
    for i, _t, p in swings:
        if i == a_idx[-1]:
            return p
    return float("nan")


# ---------------- 主入口 ----------------

def gann_engine(df: pd.DataFrame, theories: dict | None = None,
                levels: dict | None = None) -> dict:
    """江恩引擎全量输出。df 需 ≥120 根日线（不足时返回 available=False）。"""
    if df is None or len(df) < 120:
        return {"available": False, "note": "日线不足 120 根，江恩引擎未计算"}
    df = df.reset_index(drop=True)
    dates, o, c, h, l, v = _arrays(df)
    n = len(c)
    price = float(c[-1])
    swings = _swings(df)
    atr = _atr(c, h, l)
    a_idx, a_type, a_price, a_unit = _anchor_series(n, swings, c, atr)

    gaps = _gap_rules(o, c, h, l, v)
    triggers: dict[str, list[tuple[int, int]]] = {
        "angle_cross": _rule_angle_cross(c, a_idx, a_type, a_price, a_unit),
        "time_window": _rule_time_window(a_idx, a_type, n),
        "swing9": _rule_swing9(swings, atr, n),
        "imbalance": _rule_imbalance(swings, n),
        "swing_structure": _rule_structure(swings, n),
        "stage_extreme": _rule_extreme(c, h, l),
        **gaps,
    }
    defs = {k: (nm, note) for k, nm, note in RULE_DEFS}

    # 规则历史验证表
    stats = []
    for key, nm, note in RULE_DEFS:
        st = forward_stats(triggers.get(key, []), c)
        row = {"rule": key, "name": nm, "note": note, "triggers": st["triggers"],
               "n5": st["s5"]["n"], "win5": st["s5"]["win"], "avg5": st["s5"]["avg"],
               "n20": st["s20"]["n"], "win20": st["s20"]["win"], "avg20": st["s20"]["avg"],
               "sample_note": STATS_NOTE}
        if st["triggers"] < 5:
            row["sample_note"] = f"样本不足（触发 {st['triggers']} 次）；{STATS_NOTE}"
        stats.append(row)

    # 当前信号流：每条规则取时效内最近一次触发
    signals = []
    for key, nm, note in RULE_DEFS:
        tr = triggers.get(key, [])
        if not tr:
            continue
        idx, d = tr[-1]
        if n - 1 - idx <= _RULE_RECENCY[key]:
            signals.append({"rule": key, "name": nm, "dir": d,
                            "strength": _RULE_STRENGTH[key],
                            "date": dates.iloc[idx].strftime("%Y-%m-%d"),
                            "price": round(float(c[idx]), 2),
                            "note": note})
    signals.sort(key=lambda x: x["date"], reverse=True)

    wmap = {"强": 2.0, "中": 1.0, "弱": 0.5}
    bull = sum(1 for s in signals if s["dir"] > 0)
    bear = sum(1 for s in signals if s["dir"] < 0)
    bull_w = sum(wmap[s["strength"]] for s in signals if s["dir"] > 0)
    bear_w = sum(wmap[s["strength"]] for s in signals if s["dir"] < 0)

    gann = (theories or {}).get("gann", {}) if theories else {}
    dims = _five_dims(df, c, v, swings, gann, a_idx, a_type)

    # 价位汇集：组装既有关键价位（levels + 江恩八分/九方 + 缠论中枢）
    items: list[dict] = []
    if levels:
        for label, val in levels.get("all_supports", []) + levels.get("all_resistances", []):
            fam = ("均线" if label.startswith("MA") else
                   "中枢" if "中枢" in label else
                   "八分法" if "八分法" in label else
                   "九方图" if "九方图" in label else "摆动极值")
            items.append({"label": label, "price": val, "family": fam})
    for k, val in (gann.get("eighths") or {}).items():
        items.append({"label": f"八分法{k}", "price": val, "family": "八分法"})
    for th, val in (gann.get("sq9_support") or {}).items():
        if val:
            items.append({"label": f"九方图-{th}°", "price": val, "family": "九方图"})
    for th, val in (gann.get("sq9_resistance") or {}).items():
        if val:
            items.append({"label": f"九方图+{th}°", "price": val, "family": "九方图"})
    if gann.get("line_1x1"):
        items.append({"label": "江恩1×1线", "price": gann["line_1x1"], "family": "江恩线"})
    chan = (theories or {}).get("chan", {}) if theories else {}
    if chan.get("zs"):
        items.append({"label": "中枢下沿ZD", "price": chan["zs"]["zd"], "family": "中枢"})
        items.append({"label": "中枢上沿ZG", "price": chan["zs"]["zg"], "family": "中枢"})
    clusters = price_confluence(items, price)

    # 角度线族（与 theories.gann 同锚点口径：近 300 根内最后一个摆动点）
    angles: dict = {}
    tail_swings = _swings(df.tail(300).reset_index(drop=True)) if n > 300 else swings
    if len(tail_swings) >= 2:
        off = n - min(n, 300)
        (pi, _, pp), (bi, bt, bp) = tail_swings[-2], tail_swings[-1]
        days_since = n - 1 - (off + bi)
        u = abs(bp - pp) / max(bi - pi, 1)
        sign = 1 if bt == "L" else -1
        lines = []
        for nm, m in (("8×1", 8.0), ("4×1", 4.0), ("2×1", 2.0), ("1×1", 1.0),
                      ("1×2", 0.5), ("1×4", 0.25), ("1×8", 0.125)):
            val = bp + sign * u * m * days_since
            lines.append({"name": nm, "mult": m, "price": round(float(val), 2),
                          "side": "上方" if val > price else "下方",
                          "role": ("阻力" if val > price else "支撑") if sign > 0
                                  else ("支撑" if val > price else "阻力")})
        angles = {"anchor": {"type": bt, "price": round(float(bp), 2),
                             "date": dates.iloc[off + bi].strftime("%Y-%m-%d"),
                             "days_since": int(days_since)},
                  "unit_u": round(float(u), 4),
                  "unit_rule": "摆动段价差/段交易日数（波动率法，LEARNINGS 定法①）",
                  "lines": lines}

    return {
        "available": True,
        "dims": dims,
        "counts": {"bull": bull, "bear": bear, "watch": len(signals) - bull - bear,
                   "bull_w": bull_w, "bear_w": bear_w,
                   "text": f"信号 {bull} 多 / {bear} 空（加权 {bull_w:g} / {bear_w:g}）"},
        "signals": signals,
        "rule_stats": stats,
        "stats_note": STATS_NOTE,
        "confluence": {"clusters": clusters,
                       "note": "价位汇集：≥3 类来源（均线/中枢/八分法/九方图/摆动极值/江恩线）在 0.5% 内重合标强位"},
        "time_confluence": time_confluence(df, swings),
        "angles": angles,
    }


if __name__ == "__main__":
    import json
    import sys

    from . import data as data_mod
    from .scoring import key_levels
    from .theories import all_theories

    sym = sys.argv[1] if len(sys.argv) > 1 else "600519"
    dfx = data_mod.get_bars(sym, count=400)
    thx = all_theories(dfx)
    print(json.dumps(gann_engine(dfx, theories=thx, levels=key_levels(dfx, thx)),
                     ensure_ascii=False, indent=1)[:4000])
