"""ETF 专栏构建器：etf.json（全量清单+行情+迷你走势）+ etfdata/<code>.json
（成交额 Top N 详情）。

数据源实测（2026-12-02 本机 + 既有结论）：
- 清单：AKShare fund_etf_spot_em 走东财 push2delay，本机 502（与全站东财
  push2 限流同源）→ 不可用；fund_etf_category_sina（新浪）一次返回全量
  1744 只（沪 sh / 深 sz 场内 ETF，含代码/名称/最新价/涨跌幅/昨收/成交额），
  1.8s，采用为清单源并在 etf.json 的 source 字段标注口径与总数。
- 行情：腾讯批量行情（qt.gtimg.cn，与盘中快照同一 fetch_quotes）：现价/
  涨跌幅/成交额/换手率/昨收，ETF 代码实测可用；腾讯缺失的只用新浪快照兜底
  （无换手率，标 None）。
- 迷你走势：腾讯 fqkline 近 60 日收盘（前复权），全量逐只拉取（16 并发）；
  只在每日构建时刷新，盘中通道沿用上一版（见 build_intraday 的增补段）。
- 详情：app.data.get_bars（腾讯 K 线）对 ETF 实测可用；只给成交额 Top 30
  生成（K 线 130 日 + 当日收盘情况 + MA/MACD/RSI 基础指标）。

口径红线：ETF 不套个股综合评分/战法/四论，etf.json 与详情均带 note 声明。
失败策略：清单 <500 只视为抓取异常、抛错，调用方保留上一版 etf.json 不覆盖。

用法（函数式，由 build_site / build_intraday 调用）：
  etf = build_etf(out_dir, with_sparks=True)          # 写 etf.json
  codes = build_details(out_dir, etf["rows"])         # 写 etfdata/*.json
  set_details(out_dir, etf, codes)                    # 回写 details 清单
  build_etf(out_dir, with_sparks=False, prev=old)     # 盘中刷新（保 spark）
"""
from __future__ import annotations

import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import requests

try:
    from zoneinfo import ZoneInfo

    CST = ZoneInfo("Asia/Shanghai")
except Exception:  # noqa: BLE001
    from datetime import timezone

    CST = timezone.utc

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_TOOLS = os.path.dirname(os.path.abspath(__file__))
if _TOOLS not in sys.path:
    sys.path.insert(0, _TOOLS)
_HEADERS = {"Referer": "https://gu.qq.com/", "User-Agent": "Mozilla/5.0"}
SPARK_DAYS = 60
DETAIL_TOP_N = 30
MIN_UNIVERSE = 500  # 清单低于此数视为抓取异常（全量应在 1000+）
ETF_NOTE = "ETF 不参与个股综合评分/战法/四论；清单为新浪全量口径，行情为腾讯批量快照"


def _f(x) -> float | None:
    try:
        v = float(x)
        return v
    except Exception:  # noqa: BLE001
        return None


def _r2(x) -> float | None:
    return round(float(x), 2) if x is not None and x == x else None


def _r3(x) -> float | None:
    return round(float(x), 3) if x is not None and x == x else None


def fetch_universe() -> tuple[list[dict], str, dict]:
    """全量场内 ETF 清单（新浪）。返回 (universe, source_label, sina_quotes)。

    universe: [{sym: sh510300, code: 510300, name}]（仅 sh/sz，去重）；
    sina_quotes: {sym: {price, pct, prev, amount, volume}} 作腾讯缺失兜底。
    """
    import akshare as ak

    df = ak.fund_etf_category_sina(symbol="ETF基金")
    universe: list[dict] = []
    sina_q: dict[str, dict] = {}
    seen: set[str] = set()
    for _, r in df.iterrows():
        sym = str(r.get("代码") or "").strip().lower()
        if not sym.startswith(("sh", "sz")) or sym in seen:
            continue
        seen.add(sym)
        name = str(r.get("名称") or sym)
        universe.append({"sym": sym, "code": sym[2:], "name": name})
        sina_q[sym] = {"price": _f(r.get("最新价")), "pct": _f(r.get("涨跌幅")),
                       "prev": _f(r.get("昨收")), "amount": _f(r.get("成交额")),
                       "volume": _f(r.get("成交量"))}
    return universe, "新浪 ETF 分类清单（AKShare fund_etf_category_sina）", sina_q


def _fetch_quotes(symbols: list[str]) -> dict[str, list[str]]:
    import build_intraday as bi

    return bi.fetch_quotes(symbols)


def _spark_one(symbol: str) -> tuple[str, list[float] | None]:
    hosts = ["https://web.ifzq.gtimg.cn", "https://ifzq.gtimg.cn",
             "https://proxy.finance.qq.com/ifzqgtimg"]
    for host in hosts:
        try:
            r = requests.get(f"{host}/appstock/app/fqkline/get",
                             params={"param": f"{symbol},day,,,{SPARK_DAYS},qfq"},
                             headers=_HEADERS, timeout=12)
            node = (r.json().get("data") or {}).get(symbol) or {}
            rows = node.get("qfqday") or node.get("day") or []
            closes = [round(float(x[2]), 3) for x in rows if len(x) >= 3]
            if len(closes) >= 5:
                return symbol, closes
        except Exception:  # noqa: BLE001
            continue
    return symbol, None


def fetch_sparks(symbols: list[str], workers: int = 16) -> dict[str, list[float]]:
    out: dict[str, list[float]] = {}
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for sym, closes in ex.map(_spark_one, symbols):
            if closes:
                out[sym] = closes
    return out


def build_etf(out_dir: str, *, with_sparks: bool = False,
              prev: dict | None = None) -> dict:
    """组装并写出 <out_dir>/etf.json，返回该 dict。

    with_sparks=True 时全量重拉近 60 日收盘（每日构建）；False 时沿用 prev
    的 spark（盘中刷新）。details/detail_date 沿用 prev（详情由每日构建管）。
    清单异常（<MIN_UNIVERSE）抛 RuntimeError，调用方据此保留上一版。
    """
    t0 = time.time()
    universe, source, sina_q = fetch_universe()
    if len(universe) < MIN_UNIVERSE:
        raise RuntimeError(f"ETF 清单仅 {len(universe)} 只 < {MIN_UNIVERSE}，"
                           "疑似抓取异常，放弃生成")
    symbols = [u["sym"] for u in universe]
    quotes = _fetch_quotes(symbols)
    prev_rows = {r["s"]: r for r in (prev or {}).get("rows", [])}
    sparks = fetch_sparks(symbols) if with_sparks else {}
    rows: list[dict] = []
    for u in universe:
        sym = u["sym"]
        p = quotes.get(sym)
        sq = sina_q.get(sym) or {}
        if p and len(p) > 38 and _f(p[3]):
            price, pct, prev_c = _f(p[3]), _f(p[32]), _f(p[4])
            amt_wan = _f(p[37])
            amount = int(amt_wan * 10000) if amt_wan is not None else None
            turnover = _f(p[38])
            name = p[1] or u["name"]
        elif sq.get("price"):
            price, pct, prev_c = sq["price"], sq["pct"], sq["prev"]
            amount = int(sq["amount"]) if sq.get("amount") else None
            turnover = None
            name = u["name"]
        else:
            price = pct = prev_c = amount = turnover = None
            name = u["name"]
        spark = sparks.get(sym) or (prev_rows.get(sym) or {}).get("spark")
        rows.append({"c": u["code"], "s": sym, "n": name,
                     "p": _r3(price), "pct": _r2(pct), "prev": _r3(prev_c),
                     "amount": amount,
                     "turnover": _r2(turnover) if turnover is not None else None,
                     "spark": spark})
    rows.sort(key=lambda r: -(r["amount"] or 0))
    quoted = sum(1 for r in rows if r["p"] is not None)
    spark_n = sum(1 for r in rows if r["spark"])
    etf = {
        "generated_at": datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S"),
        "source": source, "total": len(universe), "quoted": quoted,
        "spark_count": spark_n,
        "details": (prev or {}).get("details", []),
        "detail_date": (prev or {}).get("detail_date"),
        "note": ETF_NOTE,
        "rows": rows,
    }
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "etf.json"), "w", encoding="utf-8") as f:
        json.dump(etf, f, ensure_ascii=False, separators=(",", ":"))
    print(f"[info] etf.json：清单 {len(universe)} 只，行情覆盖 {quoted} 只，"
          f"迷你走势 {spark_n} 只（新拉 {len(sparks)}），"
          f"耗时 {time.time() - t0:.0f}s", flush=True)
    return etf


def _chart(df) -> dict:
    """130 日 K 线（与 build_site._build_chart 同结构，供详情页十字线复用）。"""
    ma = {n: df["close"].rolling(n).mean() for n in (5, 10, 20, 60)}
    tail = df.tail(130)
    idx = tail.index

    def arr(series):
        return [(_r3(series.loc[i]) if series.loc[i] == series.loc[i] else None)
                for i in idx]

    return {
        "d": [d.strftime("%m-%d") for d in tail["date"]],
        "o": [_r3(x) for x in tail["open"]], "h": [_r3(x) for x in tail["high"]],
        "l": [_r3(x) for x in tail["low"]], "c": [_r3(x) for x in tail["close"]],
        "v": [int(x) for x in tail["volume"]],
        "ma5": arr(ma[5]), "ma10": arr(ma[10]), "ma20": arr(ma[20]),
        "ma60": arr(ma[60]),
    }


def _indicators(df) -> dict:
    """基础指标：MA5/10/20/60 最新值、MACD（DIF/DEA/柱 + 状态）、RSI(14)。"""
    import numpy as np

    c = df["close"].astype(float)
    mas = {f"ma{n}": _r3(c.rolling(n).mean().iloc[-1]) for n in (5, 10, 20, 60)}
    dif = c.ewm(span=12, adjust=False).mean() - c.ewm(span=26, adjust=False).mean()
    dea = dif.ewm(span=9, adjust=False).mean()
    hist = (dif - dea) * 2
    cross = ""
    if dif.iloc[-2] <= dea.iloc[-2] and dif.iloc[-1] > dea.iloc[-1]:
        cross = "今日金叉"
    elif dif.iloc[-2] >= dea.iloc[-2] and dif.iloc[-1] < dea.iloc[-1]:
        cross = "今日死叉"
    macd_state = ("多头" if dif.iloc[-1] > dea.iloc[-1] else "空头") \
        + ("（零轴上）" if dif.iloc[-1] > 0 else "（零轴下）")
    if cross:
        macd_state += " · " + cross
    delta = c.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    rsi = 100 - 100 / (1 + gain / loss.replace(0, np.nan))
    rsi_v = _r2(rsi.iloc[-1])
    rsi_state = ("超买区（>70）" if (rsi_v or 0) > 70
                 else "超卖区（<30）" if (rsi_v or 100) < 30 else "中性区")
    return {**mas,
            "macd": {"dif": _r3(dif.iloc[-1]), "dea": _r3(dea.iloc[-1]),
                     "hist": _r3(hist.iloc[-1]), "state": macd_state},
            "rsi14": rsi_v, "rsi_state": rsi_state}


def build_details(out_dir: str, rows: list[dict],
                  top_n: int = DETAIL_TOP_N) -> list[str]:
    """给成交额 Top N 生成 <out_dir>/etfdata/<code>.json，返回成功 code 列表。

    rows 须为 etf.json 的 rows（已按成交额降序）。单只失败跳过不中断。
    """
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    from app import data as data_mod

    ddir = os.path.join(out_dir, "etfdata")
    os.makedirs(ddir, exist_ok=True)
    codes: list[str] = []
    for r in rows[:top_n]:
        try:
            df = data_mod.get_bars(r["s"], count=210)
            if len(df) < 30:
                print(f"[warn] ETF 详情 {r['s']} K 线不足 {len(df)} 根，跳过",
                      flush=True)
                continue
            df = df.reset_index(drop=True)
            last, prev = df.iloc[-1], df.iloc[-2]
            close = float(last["close"])
            det = {
                "code": r["c"], "sym": r["s"], "name": r["n"],
                "date": last["date"].strftime("%Y-%m-%d"),
                "quote": {
                    "open": _r3(last["open"]), "high": _r3(last["high"]),
                    "low": _r3(last["low"]), "close": _r3(close),
                    "prev": _r3(prev["close"]),
                    "chg": round((close / float(prev["close"]) - 1) * 100, 2),
                    "vol": int(last["volume"]),
                    "amount": r.get("amount"), "turnover": r.get("turnover"),
                },
                "chart": _chart(df),
                "ind": _indicators(df),
                "note": "ETF 不参与个股综合评分/战法/四论；此处仅当日收盘情况"
                        "与基础指标（MA/MACD/RSI）",
            }
            with open(os.path.join(ddir, f"{r['c']}.json"), "w",
                      encoding="utf-8") as f:
                json.dump(det, f, ensure_ascii=False, separators=(",", ":"))
            codes.append(r["c"])
        except Exception as e:  # noqa: BLE001
            print(f"[warn] ETF 详情 {r['s']} 失败跳过：{str(e)[:100]}", flush=True)
    print(f"[info] ETF 详情：成交额 Top {top_n} 成功 {len(codes)} 只", flush=True)
    return codes


def set_details(out_dir: str, etf: dict, codes: list[str]) -> None:
    """把详情清单回写 etf.json（details + detail_date）。"""
    etf["details"] = codes
    etf["detail_date"] = etf.get("generated_at", "")[:10]
    with open(os.path.join(out_dir, "etf.json"), "w", encoding="utf-8") as f:
        json.dump(etf, f, ensure_ascii=False, separators=(",", ":"))
