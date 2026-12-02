"""筹码峰 / 筹码分布（CYQ，日线近似口径，自研实现）。

算法（通达信筹码分布的公开算法思路，自行实现，未抄任何库代码）：
- 回溯最近 `days` 个交易日（默认 250），价格区间 [最低低价, 最高高价]
  等分为 `bins` 档（默认 120）。
- 逐日迭代：先按当日换手率 tr 衰减已有筹码（× (1-tr)），再把当日成交
  按「三角分布」注入当日 [low, high] 区间——峰值在当日均价
  (开+高+低+收)/4 处，low/high 两端权重为 0；涨跌停锁价日（high==low）
  全部注入该价位一档。当日注入总量 = tr（tr 上限 1.0）。
- 换手率 tr = 当日成交量 / 流通股本。流通股本取腾讯行情字段 [72]
  （流通股本，股），7 天文件缓存；取不到则筹码段整体标缺失，不编造。
  成交量单位（手/股）按「最后一根 bar 与当日行情量比对」自动判定。
- 输出：分布直方图（档位价格 + 权重%）、当前价获利比例（档位价 ≤ 现价
  的筹码占比）、平均成本（权重均价）、90%/70% 成本集中区（筹码累积
  5%~95% / 15%~85% 对应的价格区间）。

口径声明：这是日线近似——真实筹码分布需要逐笔成交与真实换手，
免费日线只能做到区间三角分布近似，页面必须标注「日线近似口径，
非 Level-2 真实筹码」。
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import requests

from . import data as data_mod

_QQ_H = {"Referer": "https://gu.qq.com/", "User-Agent": "Mozilla/5.0"}
FLOAT_TTL = 7 * 24 * 3600
NOTE = "日线近似口径：回溯期内成交量按当日价格区间三角分布、按换手率逐日衰减；非 Level-2 真实筹码"


_QF_CACHE: dict[str, dict | None] = {}


def _quote_fields(symbol: str) -> dict | None:
    """腾讯行情关键字段：[6]量(手) [30]时间戳 [38]换手率% [72]流通股本(股)。

    双源：qt.gtimg.cn 直连 → ifzq minute/query 响应内的 qt 节点（字段
    布局一致；本机出口到 qt.gtimg.cn 有整体超时史，ifzq 主机可达）。
    流通股本 7 天缓存、调用频率低，超时给足并重试一次。
    进程内按 symbol 备忘（ROUND5）：同一 worker 内 analyze 的筹码计算与
    建站 csrc 生成会各调一次 _turnover_series，备忘后第二次零网络。
    """
    if symbol in _QF_CACHE:
        return _QF_CACHE[symbol]
    got = _quote_fields_fetch(symbol)
    _QF_CACHE[symbol] = got
    return got


def _quote_fields_fetch(symbol: str) -> dict | None:
    def parse(parts):
        if not parts or len(parts) <= 72:
            return None
        def f(i):
            try:
                return float(parts[i])
            except Exception:  # noqa: BLE001
                return None
        return {"vol_hand": f(6), "turnover": f(38),
                "float_shares": f(72), "date": (parts[30] or "")[:8]}

    for _ in range(2):
        try:
            r = requests.get(f"https://qt.gtimg.cn/q={symbol}", headers=_QQ_H,
                             timeout=10)
            got = parse(r.content.decode("gbk", errors="ignore").split("~"))
            if got:
                return got
        except Exception:  # noqa: BLE001
            pass
        try:
            r = requests.get("https://web.ifzq.gtimg.cn/appstock/app/minute/query",
                             params={"code": symbol}, headers=_QQ_H, timeout=10)
            node = ((r.json().get("data") or {}).get(symbol) or {})
            got = parse((node.get("qt") or {}).get(symbol) or [])
            if got:
                return got
        except Exception:  # noqa: BLE001
            pass
    return None


def float_shares(symbol: str) -> float | None:
    """流通股本（股）：腾讯行情 [72]，7 天缓存；失败返回 None。"""
    plain = symbol[2:]
    cached = data_mod.json_cache_get(f"float_{plain}", FLOAT_TTL)
    if cached and cached.get("float_shares"):
        return float(cached["float_shares"])
    q = _quote_fields(symbol)
    if not q or not q.get("float_shares"):
        return None
    data_mod.json_cache_set(f"float_{plain}",
                            {"float_shares": q["float_shares"]})
    return float(q["float_shares"])


def _turnover_series(df: pd.DataFrame, symbol: str) -> np.ndarray | None:
    """逐日换手率（小数，0~1）：成交量 / 流通股本，单位自动判定。

    行情量与最后一根 bar 同日时直接比对判定 手/股；比对不上时用
    中位换手启发式（中位 >35% 必为单位错位，除以 100 再算）。
    """
    fs = float_shares(symbol)
    if not fs or fs <= 0:
        return None
    vol = df["volume"].astype(float).to_numpy()
    tr = vol * 100.0 / fs  # 先假设 bar 量为「手」：×100 股 / 流通股
    q = _quote_fields(symbol)
    last_date = df["date"].iloc[-1].strftime("%Y%m%d") \
        if hasattr(df["date"].iloc[-1], "strftime") else ""
    detected = None
    if q and q.get("vol_hand") and last_date and q.get("date") == last_date \
            and vol[-1] > 0:
        ratio = vol[-1] / q["vol_hand"]
        if 0.5 < ratio < 2:
            detected = "hand"
        elif 50 < ratio < 200:
            detected = "share"
    if detected is None and q and q.get("turnover") and vol[-1] > 0:
        # 行情换手率（最近交易日）与两种单位下的末日换手比对，近者为准
        implied = q["turnover"] / 100.0
        if abs(tr[-1] / 100.0 - implied) < abs(tr[-1] - implied):
            detected = "share"
        elif abs(tr[-1] - implied) <= 0.02:
            detected = "hand"
    if detected == "share":
        tr = vol / fs
    elif detected is None:
        nz = tr[tr > 0]
        if len(nz) and float(np.median(nz)) > 0.35:
            tr = vol / fs  # 非零日中位换手高得不合理 → bar 量其实是股
    return np.clip(tr, 0.0, 1.0)


def chip_distribution(df: pd.DataFrame, symbol: str, days: int = 250,
                      bins: int = 120) -> dict:
    """筹码分布主函数。失败/数据不足一律返回 {"available": False, ...}。"""
    try:
        if df is None or len(df) < 20:
            return {"available": False, "note": "日线不足 20 根，筹码缺失"}
        d = df.tail(days).reset_index(drop=True)
        tr = _turnover_series(d, symbol)
        if tr is None:
            return {"available": False,
                    "note": "流通股本未取到（腾讯行情），筹码缺失"}
        lo = float(d["low"].min())
        hi = float(d["high"].max())
        if not hi > lo > 0:
            return {"available": False, "note": "价格区间异常，筹码缺失"}
        edges = np.linspace(lo, hi, bins + 1)
        centers = (edges[:-1] + edges[1:]) / 2
        chips = np.zeros(bins)
        o = d["open"].to_numpy(float)
        h = d["high"].to_numpy(float)
        lw = d["low"].to_numpy(float)
        c = d["close"].to_numpy(float)
        for i in range(len(d)):
            t = float(tr[i])
            if t <= 0:
                continue
            chips *= (1.0 - t)
            if h[i] <= lw[i]:
                j = int(np.clip(np.searchsorted(edges, c[i]) - 1, 0, bins - 1))
                chips[j] += t
                continue
            avg = (o[i] + h[i] + lw[i] + c[i]) / 4.0
            # 三角分布：[low, avg] 线性升、[avg, high] 线性降，端点为 0
            w = np.where(centers <= avg,
                         (centers - lw[i]) / max(avg - lw[i], 1e-9),
                         (h[i] - centers) / max(h[i] - avg, 1e-9))
            w = np.clip(w, 0.0, None)
            s = w.sum()
            if s > 0:
                chips += t * w / s
        total = chips.sum()
        if total <= 0:
            return {"available": False, "note": "回溯期无有效成交，筹码缺失"}
        weights = chips / total
        cur = float(c[-1])
        profit = float(weights[centers <= cur].sum()) * 100
        avg_cost = float((weights * centers).sum())
        cum = np.cumsum(weights)

        def pct_price(p: float) -> float:
            j = int(np.searchsorted(cum, p))
            return float(centers[min(j, bins - 1)])

        return {
            "available": True,
            "bins": [round(float(x), 2) for x in centers],
            "weights": [round(float(x) * 100, 2) for x in weights],
            "current": round(cur, 2),
            "profit_pct": round(profit, 1),
            "avg_cost": round(avg_cost, 2),
            "zone90": [round(pct_price(0.05), 2), round(pct_price(0.95), 2)],
            "zone70": [round(pct_price(0.15), 2), round(pct_price(0.85), 2)],
            "days": int(len(d)),
            "note": NOTE,
        }
    except Exception as e:  # noqa: BLE001
        return {"available": False, "note": f"筹码计算异常：{str(e)[:80]}"}
