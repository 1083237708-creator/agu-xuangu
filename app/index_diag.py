"""指数诊断卡（超越轮新增）：主要指数的点位诊断。

每张卡：点位/涨跌幅、5/20/60 日涨跌、量比、均线排列（MA5/10/20/60）、
量价状态 + 量分（0-100）、指标状态标签、操作建议（规则模板生成）。

口径：
- 日线：腾讯指数 K 线（data.get_bars，与个股同源）；北证50 腾讯只有
  1 根，改走新浪指数日 K（akshare index_zh_daily_sina，bj899050）。
  哪个指数取不到就如实不列（missing 里登记原因），不编造。
- 指标状态标签：复用引擎 indicators.compute_indicators（63 项注册指标
  在指数日线上的方向判定），只从台面展示集（主流指标）里按「文本含金叉/
  死叉/背离/超买/超卖/突破/跌破/九转等事件词 + 方向非中性」打分取最显著 3 个。
- 量分：量比（当日量/前 5 日均量）分段映射为基分，再按量价配合调整
  （价升量增 +6 / 价跌量增 -8 / 价升量缩 -3 / 价跌量缩 +3），钳制 0-100。
- 操作建议：均线排列 + 60 日涨跌 + 收盘与 MA60 位置的规则模板，
  页面标注「规则生成」，非人工判断。
"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from . import data as data_mod
from .capital import _interp

_TZ = ZoneInfo("Asia/Shanghai")

INDEX_LIST = [
    ("sh000001", "上证指数"),
    ("sz399001", "深证成指"),
    ("sh000300", "沪深300"),
    ("sh000016", "上证50"),
    ("sh000510", "中证A500"),
    ("sh000905", "中证500"),
    ("sh000852", "中证1000"),
    ("sz399006", "创业板指"),
    ("sh000688", "科创50"),
    ("bj899050", "北证50"),
]

_EVENT_WORDS = ("金叉", "死叉", "背离", "超买", "超卖", "突破", "跌破",
                "九转", "反转", "挤压释放", "加速")


def _r2(x):
    try:
        return round(float(x), 2)
    except Exception:  # noqa: BLE001
        return None


def _fetch(symbol: str):
    """指数日线 DataFrame（date/open/close/high/low/volume），失败返回 None。"""
    if symbol == "bj899050":
        try:
            import akshare as ak
            import pandas as pd

            raw = ak.index_zh_daily_sina(symbol=symbol)
            df = raw[["date", "open", "close", "high", "low", "volume"]].copy()
            df["date"] = pd.to_datetime(df["date"])
            return df.tail(400).reset_index(drop=True)
        except Exception:  # noqa: BLE001
            return None
    try:
        # 不读缓存：建站指数小图曾以 count=60 拉取并回写缓存（仅 61 根），
        # 诊断需要长序列，直拉 400 根（顺带把缓存补回 400 根）。
        return data_mod.get_bars(symbol, count=400, use_cache=False)
    except Exception:  # noqa: BLE001
        return None


def _advice(arrange: str, chg60, close: float, ma60: float) -> str:
    if arrange == "空头排列":
        return "回避为主，等均线走平" if (chg60 is not None and chg60 < 0) \
            else "观望，等站回 MA20 再看"
    if arrange == "多头排列":
        return "趋势向上，可持有/分批定投（高位不追）"
    if close > ma60:
        return "震荡偏强，定投为主"
    return "弱势震荡，观望为主"


def _card(symbol: str, name: str, df) -> dict:
    c = df["close"].astype(float)
    v = df["volume"].astype(float)
    close = float(c.iloc[-1])
    chg = (close / float(c.iloc[-2]) - 1) * 100

    def pct(n):
        return round((close / float(c.iloc[-1 - n]) - 1) * 100, 2) \
            if len(c) > n else None

    vol_ratio = float(v.iloc[-1]) / max(float(v.iloc[-6:-1].mean()), 1e-9)
    ma = {n: float(c.rolling(n).mean().iloc[-1]) for n in (5, 10, 20, 60)}
    if ma[5] > ma[10] > ma[20] > ma[60]:
        arrange = "多头排列"
    elif ma[5] < ma[10] < ma[20] < ma[60]:
        arrange = "空头排列"
    else:
        arrange = "均线纠缠"
    vol_state = "放量" if vol_ratio >= 1.05 else ("缩量" if vol_ratio <= 0.8 else "平量")
    if chg > 0.05:
        vp = f"价升量{'增' if vol_state == '放量' else '缩' if vol_state == '缩量' else '平'}"
    elif chg < -0.05:
        vp = f"价跌量{'增' if vol_state == '放量' else '缩' if vol_state == '缩量' else '平'}"
    else:
        vp = f"价平量{'增' if vol_state == '放量' else '缩' if vol_state == '缩量' else '平'}"
    vol_score = _interp(vol_ratio, [(0.4, 15), (0.7, 35), (0.9, 48), (1.0, 55),
                                    (1.2, 66), (1.5, 78), (2.0, 90), (3.0, 100)])
    vol_score += {"价升量增": 6, "价跌量增": -8, "价升量缩": -3,
                  "价跌量缩": 3}.get(vp, 0)
    vol_score = round(max(0.0, min(100.0, vol_score)), 1)

    tags: list[dict] = []
    bull = bear = None
    try:
        from .indicators import compute_indicators

        inds = compute_indicators(df)
        bull, bear = inds.get("bull"), inds.get("bear")

        # 诊断标签只从台面展示集里挑（台面整理轮：与详情页同一口径，
        # 国外小众指标不出现在任何用户可见处；多空计数仍为全量口径）
        def rank(entry):
            s = 0
            if any(w in (entry.get("txt") or "") for w in _EVENT_WORDS):
                s += 3
            if entry.get("d"):
                s += 1
            return -s

        picked = sorted(inds.get("display") or [], key=rank)[:3]
        tags = [{"name": e["n"], "dir": e["d"], "text": e["txt"]}
                for e in picked]
    except Exception:  # noqa: BLE001
        tags = []

    return {
        "code": symbol, "name": name,
        "date": df["date"].iloc[-1].strftime("%Y-%m-%d"),
        "close": _r2(close), "chg": round(chg, 2),
        "chg5": pct(5), "chg20": pct(20), "chg60": pct(60),
        "vol_ratio": round(vol_ratio, 2),
        "arrange": arrange,
        "above_ma60": bool(close > ma[60]),
        "vp_state": vp, "vol_score": vol_score,
        "tags": tags, "ind_bull": bull, "ind_bear": bear,
        "advice": _advice(arrange, pct(60), close, ma[60]),
    }


def index_diagnostics() -> dict:
    """全部目标指数的诊断卡；取不到的指数登记在 missing，不出现假卡。"""
    cards, missing = [], []
    for symbol, name in INDEX_LIST:
        df = _fetch(symbol)
        if df is None or len(df) < 65:
            missing.append({"code": symbol, "name": name,
                            "reason": "日线取不到或不足 65 根"})
            continue
        try:
            cards.append(_card(symbol, name, df))
        except Exception as e:  # noqa: BLE001
            missing.append({"code": symbol, "name": name,
                            "reason": f"计算失败：{str(e)[:60]}"})
    return {
        "indices": cards, "missing": missing,
        "generated_at": datetime.now(_TZ).strftime("%Y-%m-%d %H:%M"),
        "source": "腾讯指数日K（北证50 为新浪指数日K，经 AKShare）",
        "note": ("量分 = 量比基分 + 量价配合调整（口径见模块说明）；指标状态"
                 "标签为引擎台面主流指标在指数日线上的最显著 3 项；操作建议为"
                 "规则模板生成，非人工判断。取不到的指数列在 missing，不补数。"),
    }


if __name__ == "__main__":
    import json
    import sys

    out = index_diagnostics()
    if len(sys.argv) > 1 and sys.argv[1] == "one":
        print(json.dumps(out["indices"][0] if out["indices"] else {},
                         ensure_ascii=False, indent=1))
        print("missing:", out["missing"])
    else:
        print(json.dumps(out, ensure_ascii=False, indent=1)[:4000])
