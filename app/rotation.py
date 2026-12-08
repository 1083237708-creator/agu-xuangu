"""行业轮动评分 + 风格温度计（侦察整合轮，全部免费源，本站模型计算）。

行业轮动评分（0-100）口径（页面与本文件同步公示）：
- 对象：同花顺行业汇总的约 90 个行业（与板块决策/行业概览同口径）。
- 三项横截面指标（在全部有数据行业内做 z 分数标准化）：
  动量 = 行业指数近 5 日与近 20 日相对沪深300 的超额收益（百分点）
         的均值；资金 = 行业净流入 / 行业总成交额（同花顺汇总口径）；
  广度 = 上涨家数 /（上涨+下跌家数）。
- 综合分 = 50 + 15 ×（三项 z 分数等权平均），钳制 0-100；50 分 =
  全行业平均水平。行业指数序列取不到的行业：动量项缺失，综合分用
  资金+广度两项 z 均值，并在行内标「动量缺失」；汇总本身取不到则
  整项标缺失，不编造。
- 强弱标签：RS5>0 且 RS20<0 短线转强；RS5<0 且 RS20>0 短线转弱；
  双正 强势延续；双负 弱势延续（RS = 相对沪深300 超额收益）。

风格温度计口径：
- 规模对：沪深300 / 中证1000；风格对：国证成长（sz399370）/
  国证价值（sz399371）。指数日线走腾讯（data.get_bars，与个股同源）。
- 温度 = 两指数收盘比值序列：近 20 日变化率（比值升 = 分子相对
  占优）+ 当前比值在近 250 日比值中的分位。任一指数取不到，该对
  标缺失，不用别的数据冒充。
"""
from __future__ import annotations

import math
from datetime import datetime
from zoneinfo import ZoneInfo

_TZ = ZoneInfo("Asia/Shanghai")


def _r2(x):
    try:
        return round(float(x), 2)
    except Exception:  # noqa: BLE001
        return None


def _zscores(vals: list[float | None]) -> list[float | None]:
    xs = [v for v in vals if v is not None]
    if len(xs) < 5:
        return [None] * len(vals)
    mu = sum(xs) / len(xs)
    sd = math.sqrt(sum((x - mu) ** 2 for x in xs) / len(xs))
    if sd <= 1e-12:
        return [0.0 if v is not None else None for v in vals]
    return [None if v is None else (v - mu) / sd for v in vals]


def _bench_map() -> dict:
    """沪深300 收盘 {日期字符串: 收盘}（腾讯日线）。失败返回空。"""
    try:
        from . import data as data_mod

        df = data_mod.get_bars("sh000300", count=300)
        return {str(d)[:10]: float(c)
                for d, c in zip(df["date"], df["close"])}
    except Exception:  # noqa: BLE001
        return {}


def _rs(name: str, bench: dict) -> tuple[float | None, float | None]:
    """行业指数相对沪深300 的 5/20 日超额收益（百分点）。"""
    try:
        from .sector import _industry_series

        df = _industry_series(name)
        if df is None or len(df) < 25 or not bench:
            return None, None
        closes = [float(c) for c in df["close"]]
        dates = [str(d)[:10] for d in df["date"]]

        def excess(n: int) -> float | None:
            if len(closes) <= n:
                return None
            b0, b1 = bench.get(dates[-1 - n]), bench.get(dates[-1])
            if not b0 or not b1:
                return None
            ind = closes[-1] / closes[-1 - n] - 1
            ben = b1 / b0 - 1
            return round((ind - ben) * 100, 2)

        return excess(5), excess(20)
    except Exception:  # noqa: BLE001
        return None, None


def _style_pair(label: str, sym_a: str, name_a: str,
                sym_b: str, name_b: str) -> dict:
    """两指数比值温度：{label, a, b, leader, chg5, chg20, pct250, date}。"""
    try:
        from . import data as data_mod

        da = data_mod.get_bars(sym_a, count=300)
        db = data_mod.get_bars(sym_b, count=300)
        ma = {str(d)[:10]: float(c) for d, c in zip(da["date"], da["close"])}
        mb = {str(d)[:10]: float(c) for d, c in zip(db["date"], db["close"])}
        days = sorted(set(ma) & set(mb))
        if len(days) < 60:
            return {"label": label, "missing": "两指数共同交易日不足"}
        ratio = [ma[d] / mb[d] for d in days]
        last = ratio[-1]
        chg = lambda n: _r2((last / ratio[-1 - n] - 1) * 100) \
            if len(ratio) > n else None
        win = ratio[-250:]
        pct = _r2(sum(1 for x in win if x <= last) / len(win) * 100)
        c20 = chg(20)
        leader = name_a if (c20 or 0) >= 0 else name_b
        return {"label": label, "a": name_a, "b": name_b,
                "leader": leader, "chg5": chg(5), "chg20": c20,
                "pct250": pct, "date": days[-1],
                "text": (f"{label}：近 20 日{name_a}相对{name_b}"
                         f"{'占优' if (c20 or 0) >= 0 else '落后'}"
                         f"（比值 {('%+.2f%%' % c20) if c20 is not None else '—'}），"
                         f"当前比值处近 250 日 {pct}% 分位")}
    except Exception as e:  # noqa: BLE001
        return {"label": label, "missing": f"取数失败：{str(e)[:60]}"}


def build_rotation() -> dict:
    """组装 rotation.json 内容：{generated_at, industries, style, meta}。"""
    gen = datetime.now(_TZ).strftime("%Y-%m-%d %H:%M")
    meta = {"src": "同花顺行业汇总/行业指数（AKShare）+ 腾讯指数日线",
            "note": ("行业轮动评分（本站模型）：动量（行业指数近 5/20 日"
                     "相对沪深300 超额收益均值）、资金（净流入/总成交额）、"
                     "广度（上涨家数占比）三项在全部行业内标准化（z 分数）"
                     "后等权平均，映射 50+15×z 并钳制 0-100，50 分为全行业"
                     "平均；风格温度计为两指数收盘比值的近 20 日变化与近 "
                     "250 日分位。均为模型计算，非数据源直出。")}
    try:
        from .sector import _summary

        rows = _summary()
        if not rows:
            return {"generated_at": gen, "industries": [], "style": [],
                    "meta": {**meta, "ok": False,
                             "note": "同花顺行业汇总未取到，轮动评分缺失"}}
        bench = _bench_map()
        items = []
        for r in rows:
            rs5, rs20 = _rs(r["industry"], bench)
            amt = r.get("amount_yi") or 0
            flow = round(r["net_yi"] / amt * 100, 3) if amt else None
            tot = (r.get("up") or 0) + (r.get("down") or 0)
            breadth = round(r["up"] / tot * 100, 1) if tot else None
            rs = None
            if rs5 is not None and rs20 is not None:
                rs = round((rs5 + rs20) / 2, 2)
            elif rs5 is not None or rs20 is not None:
                rs = rs5 if rs5 is not None else rs20
            if rs5 is not None and rs20 is not None:
                tag = ("短线转强" if rs5 > 0 and rs20 < 0 else
                       "短线转弱" if rs5 < 0 and rs20 > 0 else
                       "强势延续" if rs5 > 0 else "弱势延续")
            else:
                tag = ""
            items.append({"name": r["industry"], "chg": _r2(r.get("chg")),
                          "net_yi": _r2(r.get("net_yi")),
                          "leader": r.get("leader", ""),
                          "rs5": rs5, "rs20": rs20, "rs": rs,
                          "flow_ratio": flow, "breadth": breadth,
                          "tag": tag})
        z_rs = _zscores([x["rs"] for x in items])
        z_fl = _zscores([x["flow_ratio"] for x in items])
        z_br = _zscores([x["breadth"] for x in items])
        for x, a, b, c in zip(items, z_rs, z_fl, z_br):
            zs = [v for v in (a, b, c) if v is not None]
            x["score"] = round(max(0.0, min(100.0,
                                            50 + 15 * sum(zs) / len(zs))), 1) \
                if zs else None
            x["mom_missing"] = a is None
        ranked = sorted((x for x in items if x["score"] is not None),
                        key=lambda x: -x["score"])
        for i, x in enumerate(ranked):
            x["rank"] = i + 1
        style = [
            _style_pair("规模（大盘/小盘）", "sh000300", "沪深300",
                        "sh000852", "中证1000"),
            _style_pair("风格（成长/价值）", "sz399370", "国证成长",
                        "sz399371", "国证价值"),
        ]
        ok_style = sum(1 for s in style if not s.get("missing"))
        return {"generated_at": gen,
                "industries": {"total": len(items),
                               "scored": len(ranked),
                               "top": ranked[:8],
                               "bottom": ranked[-8:][::-1],
                               "rows": ranked},
                "style": style,
                "meta": {**meta, "ok": True,
                         "industries_scored": len(ranked),
                         "style_ok": ok_style}}
    except Exception as e:  # noqa: BLE001
        return {"generated_at": gen, "industries": [], "style": [],
                "meta": {**meta, "ok": False,
                         "note": f"轮动构建失败：{str(e)[:80]}"}}
