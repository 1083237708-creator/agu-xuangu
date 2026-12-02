"""主力阶段与量价结构（v4 新增）：规则分类，非真实持仓数据。

阶段分类（试盘/吸筹/洗盘/拉升/派发/结构不明）全部由日线量价 + 新浪超大单
资金方向（capital.py 口径）按下列规则推断，阈值写死在此文件头部注释与
代码内，输出必附判定依据一句话与「规则推断，非真实持仓数据」标注：

特征：
- pos120 / pos250：收盘在近 120/250 日 [低, 高] 区间中的分位（0~1）；
- 量能水位 vol_water：当日量 / 近 30 日最小日量（地量倍数）；
- vol_ratio5：当日量 / 前 5 日均量；vol_trend：5 日均量 / 20 日均量；
- chg5 / chg20：5/20 日涨跌幅（%）；runup：60 日内最大 20 日涨幅（%）；
- 资金：capital.score / dir（新浪超大单 3/5/10 日口径，缺失为 None）。

判定顺序（先排高位风险，再认主升，再分低位/中位）：
1. 派发：pos120 ≥0.80 且（资金 dir<0，或放量滞涨：vol_ratio5 ≥1.5 且
   chg5 ≤2%）——高位资金转空或量增价滞；
2. 拉升：pos120 ≥0.70 且 chg20 ≥10% 且 vol_trend ≥1.05 且资金 dir ≥0
   （资金缺失时要求 chg20 ≥15% 替代确认）；
3. 吸筹：pos120 ≤0.35 且资金 dir>0 且 chg20 ∈ [-6%, +9%] 且
   vol_trend ∈ [0.65, 1.25]——低位横盘、量能未失控、资金悄悄转多；
4. 洗盘：runup ≥15%（前期有过主升段）且当前回撤 chg20 ∈ [-12%, -2%]
   且回踩缩量（vol_trend ≤0.95）且收盘不破 MA60×0.98；
5. 试盘：pos120 ≤0.55 且近 10 日出现单日放量长上影（量 ≥2× 前 5 日均量、
   上影 ≥2 倍实体）且此后量能回落（近 3 日均量 < 放量日的 60%）；
6. 其余 → 结构不明。
"""
from __future__ import annotations

import numpy as np
import pandas as pd

NOTE = "规则推断，非真实持仓数据"


def _pos(close: float, seg: pd.DataFrame) -> float:
    lo, hi = float(seg["low"].min()), float(seg["high"].max())
    return (close - lo) / max(hi - lo, 1e-9)


def classify_stage(df: pd.DataFrame, capital: dict | None = None) -> dict:
    """主力阶段分类。df 需 ≥120 根；不足返回结构不明 + 原因。"""
    if df is None or len(df) < 120:
        return {"stage": "结构不明", "basis": "日线不足 120 根，阶段未判定",
                "features": {}, "note": NOTE}
    df = df.reset_index(drop=True)
    c, h, l, v = (df["close"].astype(float), df["high"].astype(float),
                  df["low"].astype(float), df["volume"].astype(float))
    price = float(c.iloc[-1])
    pos120 = _pos(price, df.tail(120))
    pos250 = _pos(price, df.tail(250)) if len(df) >= 200 else pos120
    vol30min = float(v.tail(30).min())
    vol_water = float(v.iloc[-1]) / max(vol30min, 1e-9)
    vol5 = float(v.iloc[-6:-1].mean())
    vol_ratio5 = float(v.iloc[-1]) / max(vol5, 1e-9)
    vol_trend = float(v.tail(5).mean()) / max(float(v.tail(20).mean()), 1e-9)
    chg5 = (price / float(c.iloc[-6]) - 1) * 100
    chg20 = (price / float(c.iloc[-21]) - 1) * 100
    roll20 = c.pct_change(20) * 100
    runup = float(roll20.tail(60).max()) if len(roll20.tail(60)) else 0.0
    ma60 = float(c.rolling(60).mean().iloc[-1])
    cap = capital or {}
    cap_dir, cap_score = cap.get("dir"), cap.get("score")

    feats = {"pos120": round(pos120, 2), "pos250": round(pos250, 2),
             "vol_water": round(vol_water, 1), "vol_ratio5": round(vol_ratio5, 2),
             "vol_trend": round(vol_trend, 2), "chg5": round(chg5, 1),
             "chg20": round(chg20, 1), "runup60": round(runup, 1),
             "cap_score": cap_score, "cap_dir": cap_dir}

    stage, basis = "结构不明", ""
    # 1. 派发
    stall = vol_ratio5 >= 1.5 and chg5 <= 2
    if pos120 >= 0.80 and (cap_dir is not None and cap_dir < 0 or stall):
        why = "资金方向转空" if (cap_dir is not None and cap_dir < 0) else "放量滞涨"
        stage, basis = "派发", (f"120 日位置 {pos120:.0%} 高位 + {why}，"
                                f"量比 {vol_ratio5:.1f}、5 日涨幅 {chg5:+.1f}%")
    # 2. 拉升
    elif pos120 >= 0.70 and chg20 >= 10 and vol_trend >= 1.05 \
            and (cap_dir is None and chg20 >= 15 or (cap_dir is not None and cap_dir >= 0)):
        stage, basis = "拉升", (f"120 日位置 {pos120:.0%}、20 日涨幅 {chg20:+.1f}%、"
                                f"量能趋势 {vol_trend:.2f} 放大"
                                + ("" if cap_dir is None else "、资金未转空"))
    # 3. 吸筹
    elif pos120 <= 0.35 and cap_dir is not None and cap_dir > 0 \
            and -6 <= chg20 <= 9 and 0.65 <= vol_trend <= 1.25:
        stage, basis = "吸筹", (f"120 日位置 {pos120:.0%} 低位横盘、20 日涨幅 "
                                f"{chg20:+.1f}%、资金分 {cap_score} 偏多（超大单口径）")
    # 4. 洗盘
    elif runup >= 15 and -12 <= chg20 <= -2 and vol_trend <= 0.95 \
            and price >= ma60 * 0.98:
        stage, basis = "洗盘", (f"前期 20 日最大涨幅 {runup:+.1f}% 后回撤 "
                                f"{chg20:+.1f}%，回踩缩量（量能趋势 {vol_trend:.2f}）、"
                                f"未破 MA60")
    # 5. 试盘
    else:
        probe = None
        for i in range(len(df) - 10, len(df) - 1):
            if i < 6:
                continue
            base = float(v.iloc[i - 5:i].mean())
            if base <= 0:
                continue
            body = abs(float(c.iloc[i]) - float(df["open"].iloc[i]))
            upper = float(h.iloc[i]) - max(float(c.iloc[i]), float(df["open"].iloc[i]))
            if float(v.iloc[i]) >= 2 * base and upper >= 2 * max(body, 1e-9) \
                    and upper / max(float(c.iloc[i]), 1e-9) >= 0.015:
                probe = i
                break
        if probe is not None and pos120 <= 0.55:
            after = float(v.iloc[probe + 1:].tail(3).mean())
            if after < float(v.iloc[probe]) * 0.6:
                stage, basis = "试盘", (f"{len(df) - 1 - probe} 日前单日放量 "
                                        f"{float(v.iloc[probe]) / max(float(v.iloc[probe - 5:probe].mean()), 1e-9):.1f} 倍"
                                        f"长上影试盘，其后量能回落")
    if not basis:
        basis = (f"120 日位置 {pos120:.0%}、20 日涨幅 {chg20:+.1f}%、"
                 f"量能趋势 {vol_trend:.2f}，未落入试盘/吸筹/洗盘/拉升/派发任一规则")
    return {"stage": stage, "basis": basis, "features": feats, "note": NOTE}


if __name__ == "__main__":
    import json
    import sys

    from . import data as data_mod
    from .capital import stock_capital

    sym = sys.argv[1] if len(sys.argv) > 1 else "600519"
    dfx = data_mod.get_bars(sym, count=400)
    print(json.dumps(classify_stage(dfx, stock_capital(sym, df=dfx)),
                     ensure_ascii=False, indent=1))
