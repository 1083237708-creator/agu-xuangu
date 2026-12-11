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
- 详情：app.data.get_bars（腾讯 K 线）对 ETF 实测可用；ROUND5 起全量
  生成（所有有行情的 ETF，12 线程并发）：K 线 130 日 + 副图序列 + 当日
  收盘情况 + 基础指标 + 关键价位 + 四论（个股同一引擎，参考口径）。
- 规模/溢价（ROUND5）：腾讯行情 [45] 总市值（亿元）= ETF 基金规模、
  [78] IOPV；溢价率自算并与行情 [77] 官方溢价率交叉核对一致。新浪
  兜底行无此二字段，标缺失、不进规模/溢价榜。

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
ETF_NOTE = "ETF/LOF 不参与个股综合评分/战法/资金评分；清单为新浪全量口径（ETF基金+LOF基金两类，行内 k 字段区分），行情为腾讯批量快照；规模=腾讯行情总市值（基金口径即基金规模），溢价率=现价/IOPV−1（腾讯行情 IOPV 字段；LOF 无 IOPV 时用腾讯官方溢价率字段[77]，两者皆无标缺失）；详情页 K 线/副图/关键价位/四论为个股同一引擎在基金日线上的参考计算；买卖点信号区仍只算 ETF 成交额前 60（口径不变）"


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
    """全量场内 ETF+LOF 清单（新浪）。返回 (universe, source, sina_quotes)。

    universe: [{sym, code, name, kind: ETF|LOF}]（仅 sh/sz，去重；
    2026-12-11 补齐 LOF：新浪 LOF基金 分类约 359 只）。LOF 清单抓取
    失败只缺 LOF 并在 source 标注，不拖垮 ETF；ETF 清单失败照常抛错。
    sina_quotes: {sym: {price, pct, prev, amount, volume}} 作腾讯缺失兜底。
    """
    import akshare as ak

    universe: list[dict] = []
    sina_q: dict[str, dict] = {}
    seen: set[str] = set()
    lof_note = ""
    for symbol, kind in (("ETF基金", "ETF"), ("LOF基金", "LOF")):
        try:
            df = ak.fund_etf_category_sina(symbol=symbol)
        except Exception as e:  # noqa: BLE001
            if kind == "ETF":
                raise
            lof_note = f"；LOF 清单抓取失败（缺失）：{str(e)[:60]}"
            continue
        for _, r in df.iterrows():
            sym = str(r.get("代码") or "").strip().lower()
            if not sym.startswith(("sh", "sz")) or sym in seen:
                continue
            seen.add(sym)
            name = str(r.get("名称") or sym)
            universe.append({"sym": sym, "code": sym[2:], "name": name,
                             "kind": kind})
            sina_q[sym] = {"price": _f(r.get("最新价")),
                           "pct": _f(r.get("涨跌幅")),
                           "prev": _f(r.get("昨收")),
                           "amount": _f(r.get("成交额")),
                           "volume": _f(r.get("成交量"))}
    return universe, ("新浪 ETF+LOF 分类清单"
                      "（AKShare fund_etf_category_sina）" + lof_note), sina_q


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
    etf_n = sum(1 for u in universe if u.get("kind") == "ETF")
    if etf_n < MIN_UNIVERSE:
        raise RuntimeError(f"ETF 清单仅 {etf_n} 只 < {MIN_UNIVERSE}，"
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
            # 规模/溢价（ROUND5）：腾讯 ETF 行情 [45]=总市值（亿元，ETF 口径
            # 即基金规模=份额×现价）、[78]=IOPV 参考净值；溢价率由现价/IOPV
            # 自算（与行情 [77] 官方溢价率字段交叉核对过，口径一致）。
            mcap = _f(p[45]) if len(p) > 45 else None
            iopv = _f(p[78]) if len(p) > 78 else None
            prem = round((price / iopv - 1) * 100, 2) \
                if (price and iopv) else None
            if prem is None and len(p) > 77:
                # LOF 无 IOPV 字段（实测为空），腾讯 [77] 为官方溢价率
                # （现价/净值−1），作 LOF 溢价口径；ETF 已交叉核对一致
                prem = _r2(_f(p[77]))
        elif sq.get("price"):
            price, pct, prev_c = sq["price"], sq["pct"], sq["prev"]
            amount = int(sq["amount"]) if sq.get("amount") else None
            turnover = None
            name = u["name"]
            mcap = iopv = prem = None  # 新浪兜底无规模/IOPV 字段，如实缺失
        else:
            price = pct = prev_c = amount = turnover = None
            name = u["name"]
            mcap = iopv = prem = None
        spark = sparks.get(sym) or (prev_rows.get(sym) or {}).get("spark")
        rows.append({"c": u["code"], "s": sym, "n": name,
                     "k": u.get("kind", "ETF"),
                     "p": _r3(price), "pct": _r2(pct), "prev": _r3(prev_c),
                     "amount": amount,
                     "turnover": _r2(turnover) if turnover is not None else None,
                     "mcap": _r2(mcap) if mcap is not None else None,
                     "iopv": _r3(iopv) if iopv is not None else None,
                     "prem": prem,
                     "spark": spark})
    rows.sort(key=lambda r: -(r["amount"] or 0))
    # 同步轮（2026-12-10）：ETF 买卖点信号区（成交额前 60，主流指标
    # 状态+持续天数、双均线 MA10/30，口径同血洗上证工作台）。
    # 每日构建现算；盘中刷新沿用上一版。失败不中断 etf.json。
    signals = (prev or {}).get("signals")
    if with_sparks:
        try:
            if ROOT not in sys.path:
                sys.path.insert(0, ROOT)
            from app import data as _dm
            from app.diag import _df_bars, etf_signals

            pool = [r for r in rows
                    if r["amount"] and r.get("k", "ETF") == "ETF"][:60]

            def _bars_of(sym):
                try:
                    return _df_bars(_dm.get_bars(sym, count=160))
                except Exception:  # noqa: BLE001
                    return []

            with ThreadPoolExecutor(max_workers=12) as ex:
                bars_map = dict(zip([r["s"] for r in pool],
                                    ex.map(_bars_of,
                                           [r["s"] for r in pool])))
            signals = etf_signals(pool, lambda s: bars_map.get(s) or [])
            signals["generated_at"] = datetime.now(CST).strftime(
                "%Y-%m-%d %H:%M")
            print(f"[info] ETF 买卖点信号：池 {signals['poolSize']} 只，"
                  f"算出 {signals['computed']} 只，今日买 "
                  f"{signals['todayBuy']} / 卖 {signals['todaySell']} / "
                  f"持仓 {signals['holding']}", flush=True)
        except Exception as e:  # noqa: BLE001
            print(f"[warn] ETF 买卖点信号异常（不中断）：{str(e)[:100]}",
                  flush=True)
    quoted = sum(1 for r in rows if r["p"] is not None)
    spark_n = sum(1 for r in rows if r["spark"])
    etf = {
        "generated_at": datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S"),
        "source": source, "total": len(universe), "quoted": quoted,
        "etf_total": etf_n,
        "lof_total": sum(1 for u in universe if u.get("kind") == "LOF"),
        "spark_count": spark_n,
        "details": (prev or {}).get("details", []),
        "detail_date": (prev or {}).get("detail_date"),
        "signals": signals,
        "note": ETF_NOTE,
        "rows": rows,
    }
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "etf.json"), "w", encoding="utf-8") as f:
        json.dump(etf, f, ensure_ascii=False, separators=(",", ":"))
    print(f"[info] etf.json：清单 {len(universe)} 只（ETF {etf_n} / "
          f"LOF {etf['lof_total']}），行情覆盖 {quoted} 只，"
          f"迷你走势 {spark_n} 只（新拉 {len(sparks)}），"
          f"耗时 {time.time() - t0:.0f}s", flush=True)
    return etf


def _chart(df) -> dict:
    """130 日 K 线（与 build_site._build_chart 同结构，供详情页十字线复用；
    ROUND5 起带 ind 副图序列，与个股详情同口径）。"""
    ma = {n: df["close"].rolling(n).mean() for n in (5, 10, 20, 60)}
    tail = df.tail(130)
    idx = tail.index

    def arr(series):
        return [(_r3(series.loc[i]) if series.loc[i] == series.loc[i] else None)
                for i in idx]

    chart = {
        "d": [d.strftime("%m-%d") for d in tail["date"]],
        "o": [_r3(x) for x in tail["open"]], "h": [_r3(x) for x in tail["high"]],
        "l": [_r3(x) for x in tail["low"]], "c": [_r3(x) for x in tail["close"]],
        "v": [int(x) for x in tail["volume"]],
        "ma5": arr(ma[5]), "ma10": arr(ma[10]), "ma20": arr(ma[20]),
        "ma60": arr(ma[60]),
    }
    try:
        if ROOT not in sys.path:
            sys.path.insert(0, ROOT)
        from app.indicators import indicator_series

        chart["ind"] = indicator_series(df)
    except Exception:  # noqa: BLE001
        chart["ind"] = {}
    return chart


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


def _detail_one(data_mod, r: dict, ddir: str) -> str | None:
    """一只 ETF 的详情 JSON（ROUND5：与个股同套图表/副图/关键价位/四论）。

    理论模块（缠论/江恩/道氏/波浪）与关键价位用个股同一引擎在 ETF 日线
    上计算；不算个股综合评分/战法/资金/筹码（如实不适用）。
    """
    from app.scoring import key_levels
    from app.theories import all_theories

    df = data_mod.get_bars(r["s"], count=260)
    if len(df) < 30:
        return None
    df = df.reset_index(drop=True)
    last, prev = df.iloc[-1], df.iloc[-2]
    close = float(last["close"])
    th = all_theories(df)
    lv = key_levels(df, th)
    det = {
        "code": r["c"], "sym": r["s"], "name": r["n"],
        "kind": r.get("k", "ETF"),
        "date": last["date"].strftime("%Y-%m-%d"),
        "quote": {
            "open": _r3(last["open"]), "high": _r3(last["high"]),
            "low": _r3(last["low"]), "close": _r3(close),
            "prev": _r3(prev["close"]),
            "chg": round((close / float(prev["close"]) - 1) * 100, 2),
            "vol": int(last["volume"]),
            "amount": r.get("amount"), "turnover": r.get("turnover"),
            "mcap": r.get("mcap"), "iopv": r.get("iopv"),
            "prem": r.get("prem"),
        },
        "chart": _chart(df),
        "ind": _indicators(df),
        "lvl": {"sup": lv["support"], "res": lv["resistance"],
                "stop": lv["stop_ref"], "target": lv["target_ref"],
                "rr": lv["risk_reward"],
                "all_sup": lv["all_supports"],
                "all_res": lv["all_resistances"]},
        "th": [
            {"k": "缠论", "d": th["chan"]["dir"],
             "txt": th["chan"].get("summary", ""),
             "x": " · ".join(x for x in [
                 f"买卖点：{th['chan']['bsp']['type']}"
                 if th["chan"].get("bsp") else "",
                 f"中枢 {th['chan']['zs']['zd']}~{th['chan']['zs']['zg']}"
                 if th["chan"].get("zs") else ""] if x)},
            {"k": "江恩", "d": th["gann"]["dir"],
             "txt": th["gann"].get("summary", ""),
             "x": " · ".join(x for x in [
                 f"下一变盘窗口约 {th['gann']['next_window_date']}"
                 if th["gann"].get("next_window_date") else "",
                 f"九方图关键位 压力 {th['gann']['sq9_key_resistance']} / "
                 f"支撑 {th['gann']['sq9_key_support']}"
                 if th["gann"].get("sq9_key_resistance")
                 or th["gann"].get("sq9_key_support") else ""] if x)},
            {"k": "道氏", "d": th["dow"]["dir"],
             "txt": th["dow"].get("summary", "")},
            {"k": "波浪", "d": th["wave"]["dir"],
             "txt": th["wave"].get("label", "")},
        ],
        "note": "ETF/LOF 不参与个股综合评分/战法/资金/筹码；K 线、副图、"
                "关键价位与四论为个股同一引擎在基金日线上的计算，仅供参考",
    }
    # 指标状态（台面整理轮）：与个股详情同一台面口径（display/hidden），
    # 失败只缺该段不中断详情生成。ETF 无换手序列，不注入换手率状态项。
    try:
        from app.indicators import compute_indicators

        _inds = compute_indicators(df)
        det["inds"] = _inds["display"]
        det["inds_hidden"] = _inds["hidden"]
    except Exception:  # noqa: BLE001
        det["inds"] = []
        det["inds_hidden"] = 0
    with open(os.path.join(ddir, f"{r['c']}.json"), "w",
              encoding="utf-8") as f:
        json.dump(det, f, ensure_ascii=False, separators=(",", ":"))
    return r["c"]


def build_details(out_dir: str, rows: list[dict],
                  top_n: int | None = None) -> list[str]:
    """给 ETF 生成 <out_dir>/etfdata/<code>.json，返回成功 code 列表。

    ROUND5 起默认全量：所有有行情的 ETF 都可点开详情（此前仅成交额
    Top 30）。top_n 传入时仍可截断（子集验证用）。12 线程并发，单只
    失败跳过不中断。
    """
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    from app import data as data_mod

    ddir = os.path.join(out_dir, "etfdata")
    os.makedirs(ddir, exist_ok=True)
    targets = [r for r in rows if r.get("p") is not None]
    if top_n:
        targets = targets[:top_n]
    codes: list[str] = []
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=12) as ex:
        for code in ex.map(lambda r: _safe_detail(data_mod, r, ddir),
                           targets):
            if code:
                codes.append(code)
    print(f"[info] ETF 详情：目标 {len(targets)} 只，成功 {len(codes)} 只，"
          f"耗时 {time.time() - t0:.0f}s", flush=True)
    return codes


def _safe_detail(data_mod, r: dict, ddir: str) -> str | None:
    try:
        return _detail_one(data_mod, r, ddir)
    except Exception as e:  # noqa: BLE001
        print(f"[warn] ETF 详情 {r['s']} 失败跳过：{str(e)[:100]}", flush=True)
        return None


def set_details(out_dir: str, etf: dict, codes: list[str]) -> None:
    """把详情清单回写 etf.json（details + detail_date）。"""
    etf["details"] = codes
    etf["detail_date"] = etf.get("generated_at", "")[:10]
    with open(os.path.join(out_dir, "etf.json"), "w", encoding="utf-8") as f:
        json.dump(etf, f, ensure_ascii=False, separators=(",", ":"))
