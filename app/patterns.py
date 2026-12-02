"""形态层：蜡烛图形态（pandas-ta-classic cdl_pattern）+ 自研均线形态 + 底部形态（启发式）。

蜡烛形态数量以运行时 cdl_pattern(name="all") 实际返回的列数为准（62 种）。
每个命中的形态输出：名称 / 类别 / 方向（多/空）/ 距今交易日 / 说明。
"""
from __future__ import annotations

import numpy as np
import pandas as pd

CDL_BULLISH_HINT = "看涨形态"
CDL_BEARISH_HINT = "看跌形态"


def candle_patterns(df: pd.DataFrame) -> dict:
    """返回 {count: 蜡烛形态总数, hits: [命中形态...]}，命中取最近 3 根 K 线内出现的。"""
    out = {"count": 0, "hits": []}
    try:
        import pandas_ta_classic as ta

        res = df.ta.cdl_pattern(name="all")
        if res is None or not hasattr(res, "columns"):
            res = ta.cdl_pattern(df["open"], df["high"], df["low"], df["close"], name="all")
        cols = [c for c in res.columns if str(c).upper().startswith("CDL")]
        out["count"] = len(cols)
        tail = res.tail(3)
        for col in cols:
            vals = tail[col].values
            for ago in range(len(vals) - 1, -1, -1):
                v = vals[ago]
                if v != 0:
                    name = col.replace("CDL_", "").replace("CDL", "").strip("_")
                    out["hits"].append({
                        "name": name, "kind": "蜡烛形态",
                        "dir": 1 if v > 0 else -1,
                        "ago": int(len(vals) - 1 - ago),
                        "desc": CDL_BULLISH_HINT if v > 0 else CDL_BEARISH_HINT,
                    })
                    break
    except Exception as e:  # noqa: BLE001
        out["error"] = str(e)
    return out


def _ma(df: pd.DataFrame, n: int) -> pd.Series:
    return df["close"].rolling(n).mean()


def ma_patterns(df: pd.DataFrame) -> list[dict]:
    """自研均线形态（12 种）。命中判定基于最后一根 K 线（金叉/死叉类看最近 1-5 日）。"""
    hits = []
    if len(df) < 60:
        return hits
    ma5, ma10, ma20, ma60 = _ma(df, 5), _ma(df, 10), _ma(df, 20), _ma(df, 60)
    ma250 = _ma(df, 250) if len(df) >= 250 else None
    c = df["close"].iloc[-1]
    v = dict(ma5=ma5.iloc[-1], ma10=ma10.iloc[-1], ma20=ma20.iloc[-1], ma60=ma60.iloc[-1])

    def cross_up(a: pd.Series, b: pd.Series, within: int = 1) -> bool:
        for i in range(1, within + 1):
            if a.iloc[-1 - i] <= b.iloc[-1 - i] and a.iloc[-i] > b.iloc[-i]:
                return True
        return False

    def cross_dn(a: pd.Series, b: pd.Series, within: int = 1) -> bool:
        for i in range(1, within + 1):
            if a.iloc[-1 - i] >= b.iloc[-1 - i] and a.iloc[-i] < b.iloc[-i]:
                return True
        return False

    if v["ma5"] > v["ma10"] > v["ma20"] > v["ma60"]:
        hits.append({"name": "多头排列", "kind": "均线形态", "dir": 1, "ago": 0,
                     "desc": "MA5>MA10>MA20>MA60，趋势多头结构"})
    if v["ma5"] < v["ma10"] < v["ma20"] < v["ma60"]:
        hits.append({"name": "空头排列", "kind": "均线形态", "dir": -1, "ago": 0,
                     "desc": "MA5<MA10<MA20<MA60，趋势空头结构"})
    if cross_up(ma5, ma10):
        hits.append({"name": "均线金叉(5/10)", "kind": "均线形态", "dir": 1, "ago": 0,
                     "desc": "MA5 上穿 MA10"})
    if cross_dn(ma5, ma10):
        hits.append({"name": "均线死叉(5/10)", "kind": "均线形态", "dir": -1, "ago": 0,
                     "desc": "MA5 下穿 MA10"})
    if cross_up(ma20, ma60, within=5):
        hits.append({"name": "中长期金叉(20/60)", "kind": "均线形态", "dir": 1, "ago": 0,
                     "desc": "近5日 MA20 上穿 MA60"})
    spread = (max(v.values()) - min(v.values())) / c
    if spread < 0.02:
        hits.append({"name": "均线粘合", "kind": "均线形态", "dir": 0, "ago": 0,
                     "desc": f"四线价差仅 {spread:.1%}，变盘临近"})
    elif ma5.iloc[-1] - ma5.iloc[-6] > 0 and ma20.iloc[-1] > ma20.iloc[-6] and c > v["ma5"]:
        hits.append({"name": "均线向上发散", "kind": "均线形态", "dir": 1, "ago": 0,
                     "desc": "短期均线上行张口，价格站于 MA5 上方"})
    if ma250 is not None and not np.isnan(ma250.iloc[-1]):
        if c > ma250.iloc[-1]:
            hits.append({"name": "站上年线(MA250)", "kind": "均线形态", "dir": 1, "ago": 0,
                         "desc": "收盘位于年线之上"})
        else:
            hits.append({"name": "年线下方(MA250)", "kind": "均线形态", "dir": -1, "ago": 0,
                         "desc": "收盘位于年线之下"})
    prev = df.iloc[-2]
    mas_now = [v["ma5"], v["ma10"], v["ma20"]]
    if prev["close"] < min(ma5.iloc[-2], ma10.iloc[-2], ma20.iloc[-2]) and c > max(mas_now):
        hits.append({"name": "蛟龙出海(一阳穿三线)", "kind": "均线形态", "dir": 1, "ago": 0,
                     "desc": "一根阳线自下而上穿过 MA5/10/20"})
    if prev["close"] > max(ma5.iloc[-2], ma10.iloc[-2], ma20.iloc[-2]) and c < min(mas_now):
        hits.append({"name": "断头铡刀(一阴破三线)", "kind": "均线形态", "dir": -1, "ago": 0,
                     "desc": "一根阴线自上而下跌破 MA5/10/20"})
    if ma20.iloc[-1] > ma20.iloc[-6] and df["low"].iloc[-1] <= v["ma20"] * 1.01 and c > v["ma20"]:
        hits.append({"name": "回踩MA20支撑", "kind": "均线形态", "dir": 1, "ago": 0,
                     "desc": "上升均线附近获支撑收回"})
    # 旗形整理（v2 新增）：近 20 日窄幅横盘且价格位于 60 日区间上半部
    seg20 = df.tail(20)
    seg60 = df.tail(60)
    rng20 = (seg20["high"].max() - seg20["low"].min()) / max(seg20["low"].min(), 1e-9)
    rng60 = max(seg60["high"].max() - seg60["low"].min(), 1e-9)
    pos60 = (c - seg60["low"].min()) / rng60
    if rng20 < 0.10 and pos60 > 0.55:
        hits.append({"name": "旗形整理(高位横盘)", "kind": "均线形态", "dir": 0, "ago": 0,
                     "desc": f"近20日振幅仅 {rng20:.1%}，价格处60日区间 {pos60:.0%} 位横盘"})
    return hits


def _swing_points(df: pd.DataFrame, win: int = 5):
    """简易摆动高低点（左右 win 根确认）。返回 [(idx, 'H'/'L', price)]。"""
    pts = []
    h, l = df["high"].values, df["low"].values
    for i in range(win, len(df) - win):
        if h[i] == h[i - win:i + win + 1].max():
            pts.append((i, "H", float(h[i])))
        if l[i] == l[i - win:i + win + 1].min():
            pts.append((i, "L", float(l[i])))
    return pts


def bottom_patterns(df: pd.DataFrame) -> list[dict]:
    """底部形态（启发式判定，5 种）：双底 / 三重底 / 头肩底 / 圆弧底 / 潜伏底。"""
    hits = []
    if len(df) < 60:
        return hits
    pts = _swing_points(df.tail(160).reset_index(drop=True), win=5)
    lows = [p for p in pts if p[1] == "L"]
    highs = [p for p in pts if p[1] == "H"]
    last_close = float(df["close"].iloc[-1])

    # 双底 / 三重底：两个（或三个）相近低点（差<3%），其间有反弹高点，当前价在颈线附近或上方
    if len(lows) >= 2:
        (i1, _, p1), (i2, _, p2) = lows[-2], lows[-1]
        if abs(p1 - p2) / min(p1, p2) < 0.03 and i2 - i1 >= 8:
            neck = max([p for (j, t, p) in highs if i1 < j < i2], default=None)
            if neck and last_close >= min(p1, p2):
                hits.append({"name": "双底(W底)", "kind": "底部形态", "dir": 1, "ago": 0,
                             "desc": f"两底 {p1:.2f}/{p2:.2f}，颈线约 {neck:.2f}"})
        if len(lows) >= 3:
            (j1, _, q1), (j2, _, q2), (j3, _, q3) = lows[-3], lows[-2], lows[-1]
            if max(q1, q2, q3) / min(q1, q2, q3) < 1.03 and j3 - j1 >= 16:
                hits.append({"name": "三重底", "kind": "底部形态", "dir": 1, "ago": 0,
                             "desc": f"三底 {q1:.2f}/{q2:.2f}/{q3:.2f} 相近"})
    # 头肩底：三低点，中间最低，两侧相近，中间低点低出 >2%
    if len(lows) >= 3:
        (a, _, pa), (b, _, pb), (cc, _, pc) = lows[-3], lows[-2], lows[-1]
        if pb < pa * 0.98 and pb < pc * 0.98 and abs(pa - pc) / min(pa, pc) < 0.04 and cc - a >= 15:
            hits.append({"name": "头肩底", "kind": "底部形态", "dir": 1, "ago": 0,
                         "desc": f"左肩 {pa:.2f} / 头 {pb:.2f} / 右肩 {pc:.2f}"})
    # 圆弧底：近 60 日价格路径呈 U 形（中段均价低于两端均价 3% 以上）且当前回升至区间上半部
    seg = df.tail(60)
    if len(seg) >= 50:
        closes = seg["close"].values
        head, mid, tail_ = closes[:12].mean(), closes[24:36].mean(), closes[-12:].mean()
        if mid < head * 0.97 and mid < tail_ * 0.97 and last_close > (seg["high"].max() + seg["low"].min()) / 2:
            hits.append({"name": "圆弧底", "kind": "底部形态", "dir": 1, "ago": 0,
                         "desc": "近60日走势呈U形且已回升至区间上半部"})
    # 潜伏底：近 40 日振幅 <12% 且波动收窄，最新量能温和放大
    seg40 = df.tail(40)
    rng = (seg40["high"].max() - seg40["low"].min()) / seg40["low"].min()
    vol5 = df["volume"].tail(5).mean()
    vol40 = seg40["volume"].mean()
    if rng < 0.12 and vol5 > vol40 * 1.1:
        hits.append({"name": "潜伏底(横盘待发)", "kind": "底部形态", "dir": 1, "ago": 0,
                     "desc": f"40日振幅仅 {rng:.1%}，近5日量能温和放大"})
    return hits


# ---- 图形战法（v3 新增：中文市场经典均线结构战法，日线近似实现） ----
# 名单来源（2026-12-02 公开检索核对）：唐能通价托/量托体系（5/10/20 三金叉
# 封闭三角形；金蜘蛛为价托特殊形式——三金叉重叠一点）、《股市常用技术指标
# 买卖形态图谱大全》均线/量价图谱目录（多头排列、出水芙蓉、银三角、金蜘蛛、
# 仙人指路等）、K 线口诀集（出水芙蓉、金蜘蛛、断头铡刀、多方炮、仙人指路、
# 红三兵）。与引擎已有形态去重：出水芙蓉=已有「蛟龙出海(一阳穿三线)」、
# 断头铡刀=已有「断头铡刀(一阴破三线)」、红三兵=pandas-ta 蜡烛形态
# 3WHITESOLDIERS、多头排列=已有均线形态——这些只在选股榜引用、不重复实现；
# 以下 12 个为缺失的均线结构/组合战法，逐个新写。全部标注「日线近似」：
# 经典定义多含盘中/分时要素（如仙人指路的冲高回落过程），日线只能近似刻画。

def _cross_idx(a: np.ndarray, b: np.ndarray, up: bool = True) -> list[int]:
    """两条序列的金叉（up=True）/死叉位置下标列表（升序）。"""
    out = []
    for i in range(1, len(a)):
        if np.isnan(a[i]) or np.isnan(b[i]) or np.isnan(a[i - 1]) or np.isnan(b[i - 1]):
            continue
        if up and a[i - 1] <= b[i - 1] and a[i] > b[i]:
            out.append(i)
        if not up and a[i - 1] >= b[i - 1] and a[i] < b[i]:
            out.append(i)
    return out


def _last_cross(a: np.ndarray, b: np.ndarray, up: bool, lo: int, hi: int) -> int | None:
    """[lo, hi] 下标闭区间内最后一次金叉/死叉位置，无则 None。"""
    xs = [i for i in _cross_idx(a, b, up) if lo <= i <= hi]
    return xs[-1] if xs else None


def tactic_patterns(df: pd.DataFrame) -> list[dict]:
    """图形战法识别（12 种）。命中判定基于最后一根 K 线的状态/最近完成的结构。"""
    hits: list[dict] = []
    if len(df) < 70:
        return hits
    c = df["close"].values.astype(float)
    o = df["open"].values.astype(float)
    h = df["high"].values.astype(float)
    low = df["low"].values.astype(float)
    vol = df["volume"].values.astype(float)
    n = len(df)
    last = n - 1

    def ma(arr: np.ndarray, w: int) -> np.ndarray:
        return pd.Series(arr).rolling(w).mean().values

    ma5, ma10, ma20, ma60 = ma(c, 5), ma(c, 10), ma(c, 20), ma(c, 60)

    def hit(name, d, desc):
        hits.append({"name": name, "kind": "图形战法", "dir": d, "ago": 0, "desc": desc})

    # —— 价托 / 金蜘蛛 / 死蜘蛛（5/10/20 三叉结构） ——
    # 价托（月价托，唐能通）：MA5 依次上穿 MA10、MA20，MA10 上穿 MA20，三个
    # 金叉点构成封闭三角形。完成点=三叉中最晚一个，要求距今 ≤3 根、三叉跨度
    # ≤10 根、MA20 已拐头向上（ma20[-1] > ma20[-4]）。
    # 金蜘蛛：价托的特殊形态——三叉跨度 ≤4 根且三个交叉点价位差 ≤2%（近乎
    # 同点），且当前 MA5>MA10>MA20 已向上发散。
    # 死蜘蛛（风险镜像）：三死叉跨度 ≤5 根、完成距今 ≤3 根、MA5<MA10<MA20。
    def trio(a, b, cc, up: bool):
        x1 = _last_cross(a, b, up, 0, last)
        x2 = _last_cross(a, cc, up, 0, last)
        x3 = _last_cross(b, cc, up, 0, last)
        if None in (x1, x2, x3):
            return None
        return x1, x2, x3

    t = trio(ma5, ma10, ma20, True)
    if t:
        done, span = max(t), max(t) - min(t)
        if last - done <= 3 and span <= 10:
            px = [ (ma5[t[0]] + ma10[t[0]]) / 2, (ma5[t[1]] + ma20[t[1]]) / 2,
                   (ma10[t[2]] + ma20[t[2]]) / 2 ]
            tight = (max(px) - min(px)) / max(min(px), 1e-9) <= 0.02
            if span <= 4 and tight and ma5[-1] > ma10[-1] > ma20[-1]:
                hit("金蜘蛛", 1, f"5/10/20 三金叉 {span} 日内重叠成点（价差 "
                    f"{(max(px) - min(px)) / min(px):.1%}），均线向上发散（日线近似）")
            elif ma20[-1] > ma20[-4]:
                hit("价托(月价托)", 1, f"5/10/20 三金叉在 {span} 日内封闭成三角形托，"
                    f"MA20 拐头向上（日线近似）")
    t = trio(ma5, ma10, ma20, False)
    if t:
        done, span = max(t), max(t) - min(t)
        if last - done <= 3 and span <= 5 and ma5[-1] < ma10[-1] < ma20[-1]:
            hit("死蜘蛛", -1, f"5/10/20 三死叉 {span} 日内重叠，均线向下发散（日线近似）")

    # —— 量托（月量托）：5/10/20 均量线同构三金叉，跨度 ≤10、完成距今 ≤3 ——
    vma5, vma10, vma20 = ma(vol, 5), ma(vol, 10), ma(vol, 20)
    t = trio(vma5, vma10, vma20, True)
    if t:
        done, span = max(t), max(t) - min(t)
        if last - done <= 3 and span <= 10:
            hit("量托(月量托)", 1, f"5/10/20 均量线三金叉 {span} 日内封闭成托，"
                f"量能先行转多（日线近似）")

    # —— 老鸭头（唐能通）：鸭颈=MA5/MA10 在 MA60 上方金叉上行；鸭头=冲高
    # 回落、MA5 死叉 MA10 但股价不深跌破 MA60 一带（回落期 close/MA60≥0.96）；
    # 鸭嘴=MA5 再次金叉 MA10（距今 ≤3 根）且温和放量（量比 1.0~3.0）。
    # 结构时序：金叉 g1 →（涨幅 ≥5%）→ 死叉 d1（间隔 4~25 根）→ 金叉 g2。
    g2 = _last_cross(ma5, ma10, True, last - 3, last)
    if g2 is not None:
        d1 = _last_cross(ma5, ma10, False, g2 - 25, g2 - 4)
        if d1 is not None:
            g1 = _last_cross(ma5, ma10, True, d1 - 40, d1 - 1)
            if (g1 is not None and ma5[g1] >= ma60[g1] * 0.99
                    and ma10[g1] >= ma60[g1] * 0.99
                    and c[g1:d1 + 1].max() >= c[g1] * 1.05
                    and min(c[i] / ma60[i] for i in range(d1, g2 + 1)
                            if not np.isnan(ma60[i])) >= 0.96):
                vr = vol[max(g2 - 1, 0):].mean() / max(vol[g2 - 6:g2 - 1].mean(), 1e-9) \
                    if g2 >= 6 else 0
                if 1.0 <= vr <= 3.0:
                    hit("老鸭头", 1, f"鸭颈金叉→冲高回落死叉→{last - g2} 日前再金叉成鸭嘴，"
                        f"回落未破 MA60 一带，量比 {vr:.1f} 温和放量（日线近似）")

    # —— 海底捞月（唐能通，13/34/55 线）：MA13 先死叉 MA34、其后 40 根内再
    # 金叉 MA34（完成距今 ≤3 根），MA55 走平或上行（10 日变化 ≥-0.5%），
    # 收盘站上 MA13。
    if len(df) >= 90:
        ma13, ma34, ma55 = ma(c, 13), ma(c, 34), ma(c, 55)
        g = _last_cross(ma13, ma34, True, last - 3, last)
        if g is not None:
            dth = _last_cross(ma13, ma34, False, g - 40, g - 1)
            if (dth is not None and not np.isnan(ma55[-1])
                    and ma55[-1] >= ma55[-11] * 0.995 and c[-1] > ma13[-1]):
                hit("海底捞月", 1, "MA13 死叉 MA34 后再金叉，MA55 走平上行，"
                    "收盘站上 MA13（日线近似）")

    # —— 单阳不破：4~9 根前一根大阳（涨幅 ≥6% 且收阳），其后每根最低价不
    # 破阳线低点（容差 0.5%），今日收阳且收盘不低于阳线收盘的 99%。
    for j in range(last - 4, last - 9, -1):
        if j < 1:
            break
        if c[j] > o[j] and c[j] / c[j - 1] - 1 >= 0.06:
            if all(low[k] >= low[j] * 0.995 for k in range(j + 1, n)) \
                    and c[-1] > o[-1] and c[-1] >= c[j] * 0.99:
                hit("单阳不破", 1, f"{last - j} 日前大阳（+{c[j] / c[j - 1] - 1:.1%}）后"
                    f"横盘不破其低点，今日收阳回到阳线收盘上方（日线近似）")
            break

    # —— 空中加油：先有一波 ≥15% 上涨（40→12 根前），随后 11 根横盘平台
    # （振幅 ≤9%），今日放量（≥1.3×近5日均量）收盘突破平台最高价。
    if n >= 45:
        leg = c[last - 12] / c[last - 41] - 1 if c[last - 41] > 0 else 0
        ph = h[last - 12:last - 1].max()
        prng = (h[last - 12:last - 1].max() - low[last - 12:last - 1].min()) \
            / max(low[last - 12:last - 1].min(), 1e-9)
        if leg >= 0.15 and prng <= 0.09 and c[-1] > ph \
                and vol[-1] >= 1.3 * vol[-6:-1].mean():
            hit("空中加油", 1, f"前段涨 {leg:.0%} 后横盘 {prng:.0%}，今日放量突破"
                f"平台高点 {ph:.2f}（日线近似）")

    # —— 黄金坑：45~16 根前的阶段高点 P，其后 20~4 根内挖坑低点 L≤0.88P，
    # 今日收盘回到 ≥0.97P（坑口）且较坑底已回升 ≥8%。
    if n >= 50:
        p_idx = last - 16 - int(np.argmax(c[last - 45:last - 15]))
        peak = c[p_idx]
        seg = low[p_idx:last - 3]
        if len(seg) >= 5:
            l_idx = p_idx + int(np.argmin(seg))
            pit = low[l_idx]
            if pit <= peak * 0.88 and last - l_idx <= 20 \
                    and c[-1] >= peak * 0.97 and c[-1] >= pit * 1.08:
                hit("黄金坑", 1, f"自 {peak:.2f} 挖坑至 {pit:.2f}（-{(1 - pit / peak):.0%}），"
                    f"今日收盘回到坑口上方（日线近似）")

    # —— 仙人指路：上升趋势中（收盘>MA20 且 MA20 上行）单日长上影探路：
    # 上影 ≥2×实体、实体 ≤35% 振幅、上影幅 ≥1.5%、当日涨跌 -2.5%~+3.5%、
    # 量比 ≤2.5（非放量出货）。
    rng = h[-1] - low[-1]
    if rng > 0 and c[-1] > ma20[-1] and ma20[-1] > ma20[-6]:
        body = abs(c[-1] - o[-1])
        upper = h[-1] - max(c[-1], o[-1])
        chg1 = c[-1] / c[-2] - 1
        vr = vol[-1] / max(vol[-6:-1].mean(), 1e-9)
        if upper >= 2 * max(body, 1e-9) and body <= 0.35 * rng \
                and upper / c[-1] >= 0.015 and -0.025 <= chg1 <= 0.035 and vr <= 2.5:
            hit("仙人指路", 1, f"上升途中长上影探路（上影 {upper / c[-1]:.1%}、"
                f"量比 {vr:.1f}），日线近似（经典定义含分时冲高回落）")

    # —— 多方炮：两阳夹一阴——首阳、次阴收盘不落出首阳实体（c2≥o1）、
    # 三阳收盘高于首阳收盘。
    if n >= 3:
        o1, c1 = o[-3], c[-3]
        o2, c2 = o[-2], c[-2]
        o3, c3 = o[-1], c[-1]
        if c1 > o1 and c2 < o2 and c2 >= o1 and o2 <= c1 * 1.01 \
                and c3 > o3 and c3 > c1:
            hit("多方炮", 1, "两阳夹一阴，第三阳收盘越过首阳收盘（日线近似）")

    # —— 平台突破：前 40 根横盘（振幅 ≤13%），今日放量（≥1.3×）收盘突破
    # 平台最高价且昨日未突破。
    if n >= 45:
        win_h = h[last - 41:last - 1]
        win_l = low[last - 41:last - 1]
        prng = (win_h.max() - win_l.min()) / max(win_l.min(), 1e-9)
        if prng <= 0.13 and c[-1] > win_h.max() and c[-2] <= win_h.max() \
                and vol[-1] >= 1.3 * vol[-6:-1].mean():
            hit("平台突破", 1, f"40 日平台（振幅 {prng:.0%}）今日放量突破 "
                f"{win_h.max():.2f}（日线近似）")
    return hits


# ---- 形态分组（v2：形态量化选股一等公民，screen 的 pattern 模式按此分组） ----
PATTERN_GROUPS = ["突破型", "底背离与底部形态", "旗形整理", "涨停跟随",
                  "趋势跟随", "风险形态", "其他形态"]
_BREAKOUT_NAMES = {"蛟龙出海(一阳穿三线)", "站上年线(MA250)", "均线向上发散",
                   "多头排列", "中长期金叉(20/60)", "均线金叉(5/10)",
                   "金蜘蛛", "价托(月价托)", "量托(月量托)", "单阳不破",
                   "平台突破", "空中加油"}
_TREND_NAMES = {"回踩MA20支撑", "老鸭头", "海底捞月", "黄金坑", "仙人指路", "多方炮"}


def classify_group(hit: dict) -> str:
    """单个形态命中 → 选股分组。涨停跟随不在此判定（由 screen 按当日涨幅/战法补）。"""
    name, kind, d = hit.get("name", ""), hit.get("kind", ""), hit.get("dir", 0)
    if kind == "底部形态":
        return "底背离与底部形态"
    if name in _BREAKOUT_NAMES:
        return "突破型"
    if "旗形" in name or name == "均线粘合":
        return "旗形整理"
    if name in _TREND_NAMES:
        return "趋势跟随"
    if d < 0:
        return "风险形态"
    if d > 0:
        return "趋势跟随"
    return "其他形态"


def all_patterns(df: pd.DataFrame) -> dict:
    cdl = candle_patterns(df)
    ma = ma_patterns(df)
    bot = bottom_patterns(df)
    try:
        tac = tactic_patterns(df)
    except Exception:  # noqa: BLE001
        tac = []
    hits = cdl["hits"] + ma + bot + tac
    for h in hits:
        h["group"] = classify_group(h)
    return {
        "candle_total": cdl.get("count", 0),
        "ma_total": 12,
        "bottom_total": 5,
        "tactic_total": 12,
        "hits": hits,
        "bullish": sum(1 for h in hits if h["dir"] > 0),
        "bearish": sum(1 for h in hits if h["dir"] < 0),
        "neutral": sum(1 for h in hits if h["dir"] == 0),
    }
