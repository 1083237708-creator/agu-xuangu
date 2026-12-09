"""分时 + 盘口综合判读（规则打分，逐项列理由）。

数据源：腾讯 ifzq 分时（minute/query 的分钟价/量/均价线 + 同响应 qt
快照数组）。qt 下标口径与本站 build_intraday 一致（2026-12-09 实测
sh600183 原始返回核对）：3 现价 / 4 昨收 / 6 成交量(手) / 9~18 买一~买五
价量 / 19~28 卖一~卖五价量 / 32 涨跌幅% / 33 最高 / 34 最低 /
38 换手率% / 49 量比。委比由五档量自算：(买盘总量−卖盘总量)/(总量)，
与 qt 委差字段（下标 50）交叉验证一致。

分时判读（满分区间 −9 ~ +9）：
  1. 均价线时间占比：收盘（分钟价）≥ 当日均价线（VWAP）的分钟占比
     ≥70% +2 / 50~70% +1 / 30~50% −1 / <30% −2。
  2. 量价配合：上涨分钟平均量 / 下跌分钟平均量 ≥1.15 +2 /
     0.90~1.15 0 / <0.90 −2（样本不足该项缺失不计分）。
  3. 高点回落：(日内最高分钟价 − 最新价) / 昨收 ≤0.5% +1 /
     0.5~1.5% 0 / 1.5~3% −1 / >3% −2。
  4. 现价相对均价线：最新价高于均价线 ≥0.5% +2 / 0~0.5% +1 /
     −0.5~0% −1 / <−0.5% −2。
  5. 量能结构（±1）：阈值借鉴 MIT 开源技能 a-stock-analysis
     （modbender/skill-library）的成文规则——早盘 30 分成交占比
     >30% 抢筹、>40% 强势介入；尾盘 30 分占比 >15% 放量、>25%
     抢筹/出货异动。计分：尾盘占比 >25% 时按尾盘价格方向 +1/−1；
     否则早盘占比 >30% 给 +1；理由里另列全天最大放量分钟。
  结论带：≥4 强势运行 / 2~3 偏强 / −1~1 震荡中性 / −3~−2 偏弱 /
  ≤−4 弱势运行。

盘口判读（满分区间 −7 ~ +7）：
  1. 委比（五档自算）：≥30% +2 / 10~30% +1 / −10~10% 0 /
     −30~−10% −1 / ≤−30% −2。
  2. 买一/卖一量比：≥2 +2 / 1.2~2 +1 / 0.8~1.2 0 / 0.5~0.8 −1 /
     <0.5 −2；单档 ≥1 万手在理由里标「大单压盘/托盘」（阈值标注）。
  3. 日内位置：现价在当日高低区间分位 ≥0.8 +1 / ≤0.2 −1 / 其余 0。
  4. 量比状态：量比 ≥2 且上涨 +1（放量上攻）/ ≥2 且下跌 −1
     （放量下跌）/ 其余 0（理由里给量比与换手率数值）。
  结论带：≥3 买盘主导 / 1~2 买盘略占优 / 0 多空均衡 /
  −2~−1 卖盘略占优 / ≤−3 卖盘主导。

全部为规则判读，非 Level-2 逐笔数据，非投资建议。数据缺失的项
available=False 或单项标缺失，绝不用日线冒充分时。
"""
from __future__ import annotations

MINUTE_NOTE = ("规则判读：分时 = 腾讯 ifzq 当日分钟线，均价线为当日 "
               "VWAP（累计额/累计量）；量能结构阈值借鉴 MIT 开源技能 "
               "a-stock-analysis（modbender/skill-library）；收盘后为当日"
               "终盘判读。非投资建议。")
BOOK_NOTE = ("规则判读：腾讯五档快照口径（非 Level-2 逐笔）；委比由五档"
             "挂单量自算；大单标记阈值 = 单档挂单 ≥1 万手。非投资建议。")


def _f(x) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v


def _verdict(score: int, bands: list[tuple[int, str]], default: str) -> str:
    for lo, label in bands:
        if score >= lo:
            return label
    return default


def judge_minute(minute: dict | None) -> dict:
    if not minute or not minute.get("c"):
        return {"available": False, "note": MINUTE_NOTE,
                "missing": "分时数据缺失"}
    c = minute["c"]
    v = minute.get("v") or []
    a = minute.get("a") or []
    prev = minute.get("prev")
    if len(c) < 30:
        return {"available": False, "note": MINUTE_NOTE,
                "missing": f"分时点数不足（{len(c)} 点），不判读"}
    items: list[dict] = []
    score = 0
    # 1. 均价线时间占比
    if len(a) == len(c) and all(x and x > 0 for x in a):
        above = sum(1 for i in range(len(c)) if c[i] >= a[i]) / len(c) * 100
        if above >= 70:
            sc = 2
        elif above >= 50:
            sc = 1
        elif above >= 30:
            sc = -1
        else:
            sc = -2
        score += sc
        items.append({"name": "均价线时间占比", "score": sc,
                      "text": f"全天 {above:.0f}% 的分钟收于均价线上方"
                              + ("，多头掌控时间占优" if sc > 0 else
                                 "，均价线上下拉锯" if sc == 0 - 1 and above >= 30 else
                                 "，价格多在均价线下方运行")})
    else:
        items.append({"name": "均价线时间占比", "score": None,
                      "text": "均价线数据缺失，该项不计分"})
    # 2. 量价配合
    up_v = up_n = dn_v = dn_n = 0
    for i in range(1, len(c)):
        vi = v[i] if i < len(v) else 0
        if c[i] > c[i - 1]:
            up_v += vi
            up_n += 1
        elif c[i] < c[i - 1]:
            dn_v += vi
            dn_n += 1
    if up_n >= 10 and dn_n >= 10 and dn_v > 0:
        ratio = (up_v / up_n) / (dn_v / dn_n)
        if ratio >= 1.15:
            sc = 2
        elif ratio >= 0.90:
            sc = 0
        else:
            sc = -2
        score += sc
        items.append({"name": "量价配合", "score": sc,
                      "text": f"上涨分钟平均量是下跌分钟的 {ratio:.2f} 倍"
                              + ("，涨时放量、跌时缩量" if sc > 0 else
                                 "，量价大体均衡" if sc == 0 else
                                 "，涨时缩量、跌时放量")})
    else:
        items.append({"name": "量价配合", "score": None,
                      "text": "涨跌分钟样本不足，该项不计分（缺失）"})
    # 3. 高点回落
    last = float(c[-1])
    hi = max(float(x) for x in c)
    base = float(prev) if prev else float(c[0])
    if base > 0:
        dd = (hi - last) / base * 100
        if dd <= 0.5:
            sc = 1
        elif dd <= 1.5:
            sc = 0
        elif dd <= 3:
            sc = -1
        else:
            sc = -2
        score += sc
        items.append({"name": "高点回落", "score": sc,
                      "text": f"最新价距日内高点回落 {dd:.2f}%"
                              + ("，高位坚挺" if sc > 0 else
                                 "，回落幅度温和" if sc == 0 else
                                 "，高点回落明显")})
    # 4. 现价相对均价线
    if len(a) == len(c) and a[-1] and a[-1] > 0:
        dev = (last - float(a[-1])) / float(a[-1]) * 100
        if dev >= 0.5:
            sc = 2
        elif dev >= 0:
            sc = 1
        elif dev >= -0.5:
            sc = -1
        else:
            sc = -2
        score += sc
        items.append({"name": "现价 vs 均价线", "score": sc,
                      "text": f"最新价{'高于' if dev >= 0 else '低于'}均价线 "
                              f"{abs(dev):.2f}%"})
    # 5. 量能结构（早盘/尾盘成交占比 + 最大放量分钟）
    t = minute.get("t") or []
    total_v = sum(v) if v else 0
    if total_v > 0 and len(t) == len(c) and len(v) == len(c):
        early = sum(v[i] for i in range(len(c)) if t[i] <= "10:00")
        tail_idx = [i for i in range(len(c)) if t[i] >= "14:30"]
        tail = sum(v[i] for i in tail_idx)
        e_share = early / total_v * 100
        t_share = tail / total_v * 100
        tail_dir = 0
        if tail_idx:
            d = float(c[tail_idx[-1]]) - float(c[tail_idx[0]])
            tail_dir = 1 if d > 0 else (-1 if d < 0 else 0)
        if t_share > 25 and tail_dir != 0:
            sc = tail_dir
            t_word = "尾盘抢筹" if tail_dir > 0 else "尾盘出货异动"
        elif e_share > 30:
            sc, t_word = 1, ("早盘强势介入" if e_share > 40 else "早盘抢筹")
        else:
            sc, t_word = 0, "量能结构无显著异动"
        score += sc
        mi = max(range(len(v)), key=lambda i: v[i])
        items.append({"name": "量能结构", "score": sc,
                      "text": f"早盘30分成交占比 {e_share:.0f}%、尾盘30分占比 "
                              f"{t_share:.0f}%，{t_word}；全天最大放量分钟 "
                              f"{t[mi]}（占 {v[mi] / total_v * 100:.1f}%）"})
    else:
        items.append({"name": "量能结构", "score": None,
                      "text": "分钟量/时间轴缺失，该项不计分"})
    verdict = _verdict(score, [(4, "强势运行"), (2, "偏强"),
                               (-1, "震荡中性"), (-3, "偏弱")], "弱势运行")
    pos = max((it for it in items if it["score"] and it["score"] > 0),
              key=lambda it: it["score"], default=None)
    neg = min((it for it in items if it["score"] and it["score"] < 0),
              key=lambda it: it["score"], default=None)
    bits = [verdict]
    if pos:
        bits.append(pos["text"])
    if neg:
        bits.append(neg["text"])
    return {"available": True, "score": score, "max": 9,
            "verdict": verdict, "conclusion": "；".join(bits),
            "items": items, "note": MINUTE_NOTE,
            "points": len(c)}


def judge_book(qt: list | None) -> dict:
    if not qt or len(qt) < 51:
        return {"available": False, "note": BOOK_NOTE,
                "missing": "盘口快照缺失"}
    now = _f(qt[3])
    if not now or now <= 0:
        return {"available": False, "note": BOOK_NOTE,
                "missing": "无现价（停牌或未开盘），盘口不判读"}
    bids = [(_f(qt[9 + 2 * i]), _f(qt[10 + 2 * i])) for i in range(5)]
    asks = [(_f(qt[19 + 2 * i]), _f(qt[20 + 2 * i])) for i in range(5)]
    bid_vol = sum(v for _p, v in bids if v)
    ask_vol = sum(v for _p, v in asks if v)
    if bid_vol + ask_vol <= 0:
        return {"available": False, "note": BOOK_NOTE,
                "missing": "五档挂单为空，盘口不判读"}
    pct = _f(qt[32])
    high, low = _f(qt[33]), _f(qt[34])
    turn = _f(qt[38])
    vr = _f(qt[49])
    items: list[dict] = []
    score = 0
    # 1. 委比（五档自算）
    wb = (bid_vol - ask_vol) / (bid_vol + ask_vol) * 100
    if wb >= 30:
        sc = 2
    elif wb >= 10:
        sc = 1
    elif wb > -10:
        sc = 0
    elif wb > -30:
        sc = -1
    else:
        sc = -2
    score += sc
    # 五档加权委比（权重 5/4/3/2/1 由近及远）：只作参考值附在理由里，
    # 计分仍用上面的标准订单簿失衡式。
    _w = [5, 4, 3, 2, 1]
    _wb_num = sum(_w[i] * (bids[i][1] or 0) for i in range(5)) \
        - sum(_w[i] * (asks[i][1] or 0) for i in range(5))
    _wb_den = sum(_w[i] * (bids[i][1] or 0) for i in range(5)) \
        + sum(_w[i] * (asks[i][1] or 0) for i in range(5))
    _wwb = _wb_num / _wb_den * 100 if _wb_den > 0 else 0.0
    items.append({"name": "委比", "score": sc,
                  "text": f"委比 {wb:+.1f}%（买盘 {int(bid_vol)} 手 / "
                          f"卖盘 {int(ask_vol)} 手；五档加权委比 {_wwb:+.1f}%）"
                          + ("，买盘明显占优" if sc > 0 else
                             "，买卖盘大体均衡" if sc == 0 else "，卖盘明显占优")})
    # 2. 买一/卖一量比 + 大单标记
    b1v = bids[0][1] or 0
    a1v = asks[0][1] or 0
    if a1v > 0:
        r = b1v / a1v
        if r >= 2:
            sc = 2
        elif r >= 1.2:
            sc = 1
        elif r >= 0.8:
            sc = 0
        elif r >= 0.5:
            sc = -1
        else:
            sc = -2
    else:
        r, sc = None, 2  # 卖一无挂单（如涨停封板）
    score += sc
    flags = []
    if a1v >= 10000:
        flags.append(f"卖一挂单 {int(a1v)} 手 ≥1 万手，大单压盘")
    if b1v >= 10000:
        flags.append(f"买一挂单 {int(b1v)} 手 ≥1 万手，大单托盘")
    items.append({"name": "买一/卖一量比", "score": sc,
                  "text": (f"买一 {int(b1v)} 手 / 卖一 {int(a1v)} 手"
                           + (f"，量比 {r:.2f}" if r is not None else "，卖一无挂单")
                           + ("；" + "；".join(flags) if flags else ""))})
    # 3. 日内位置
    if high and low and high > low:
        pos = (now - low) / (high - low)
        if pos >= 0.8:
            sc = 1
        elif pos <= 0.2:
            sc = -1
        else:
            sc = 0
        score += sc
        items.append({"name": "日内位置", "score": sc,
                      "text": f"现价位于当日高低区间分位 {pos:.2f}"
                              + ("，高位区" if pos >= 0.8 else
                                 "，低位区" if pos <= 0.2 else "，中段")})
    else:
        items.append({"name": "日内位置", "score": None,
                      "text": "当日高低价缺失，该项不计分"})
    # 4. 量比状态
    if vr is not None:
        if vr >= 2 and pct is not None and pct > 0:
            sc, desc = 1, "放量上攻"
        elif vr >= 2 and pct is not None and pct < 0:
            sc, desc = -1, "放量下跌"
        elif vr < 0.7:
            sc, desc = 0, "量能萎缩"
        else:
            sc, desc = 0, "量能平稳"
        score += sc
        items.append({"name": "量比/换手", "score": sc,
                      "text": f"量比 {vr:.2f}，{desc}"
                              + (f"；换手率 {turn:.2f}%" if turn is not None else "")})
    else:
        items.append({"name": "量比/换手", "score": None,
                      "text": "量比缺失，该项不计分"
                              + (f"；换手率 {turn:.2f}%" if turn is not None else "")})
    verdict = _verdict(score, [(3, "买盘主导"), (1, "买盘略占优"),
                               (0, "多空均衡"), (-2, "卖盘略占优")], "卖盘主导")
    return {"available": True, "score": score, "max": 7,
            "verdict": verdict, "conclusion": verdict,
            "items": items, "note": BOOK_NOTE,
            "weibi": round(wb, 1),
            "book": {"bids": [[p, int(v) if v else 0] for p, v in bids],
                     "asks": [[p, int(v) if v else 0] for p, v in asks]}}
