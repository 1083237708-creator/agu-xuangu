"""基本面数据（ROUND6，全部免费源）：估值走腾讯行情批量字段，
财务走新浪财务摘要（AKShare）。

估值（构建主进程批量预热 → data 层文件缓存 fund_quote_v1，worker 只读）：
  腾讯 qt 字段 [39] 市盈率(TTM) / [46] 市净率 / [45] 总市值(亿元) /
  [44] 流通市值(亿元)。与公开行情页同值（构建时快照，非实时）。
财务（worker 逐股拉，文件缓存 7 天——季报口径、变得慢）：
  AKShare stock_financial_abstract（新浪财务摘要）最新报告期的
  归母净利润 / 营业总收入 / 净资产收益率(ROE) / 毛利率，以及成长能力
  行的营业总收入增长率 / 归属母公司净利润增长率（均为同比 %）。
任一字段拿不到即 None（前端显示「暂无数据」），绝不用估算值冒充
基本面；整段失败只让该股基本面缺失，绝不中断个股分析。
"""
from __future__ import annotations

import requests

_HEADERS = {"Referer": "https://gu.qq.com/", "User-Agent": "Mozilla/5.0"}
BATCH = 80
QUOTE_CACHE_KEY = "fund_quote_v1"
FIN_TTL = 7 * 24 * 3600


def _f(x) -> float | None:
    try:
        v = float(x)
    except Exception:  # noqa: BLE001
        return None
    return None if v != v else v  # NaN → None


def _r2(x) -> float | None:
    return None if x is None else round(float(x), 2)


def fetch_valuation_map(symbols: list[str]) -> dict[str, dict]:
    """腾讯批量行情 → {6 位代码: {pe, pb, mcap, fmcap}}（市值单位亿元）。

    分批并发，单批失败跳过；覆盖不全时缺的代码在结果里没有键，
    stock_fundamentals 对缺失键给 None。
    """
    from concurrent.futures import ThreadPoolExecutor

    def one(batch: list[str]) -> dict:
        try:
            r = requests.get("https://qt.gtimg.cn/q=" + ",".join(batch),
                             headers=_HEADERS, timeout=45)
            text = r.content.decode("gbk", errors="ignore")
            out: dict[str, dict] = {}
            for line in text.split(";"):
                line = line.strip()
                if not line.startswith("v_") or '="' not in line:
                    continue
                sym = line[2:line.index("=")]
                parts = line[line.index('="') + 2:].rstrip('"').split("~")
                if len(parts) > 46:
                    out[sym[2:]] = {"pe": _f(parts[39]), "pb": _f(parts[46]),
                                    "mcap": _f(parts[45]),
                                    "fmcap": _f(parts[44])}
            return out
        except Exception:  # noqa: BLE001
            return {}

    batches = [symbols[i:i + BATCH] for i in range(0, len(symbols), BATCH)]
    all_q: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=16) as ex:
        for part in ex.map(one, batches):
            all_q.update(part)
    return all_q


_QUOTE_MAP: dict | None = None


def _quote_map() -> dict:
    """worker 进程内缓存：读主进程预热好的估值文件缓存（只读一次）。"""
    global _QUOTE_MAP
    if _QUOTE_MAP is None:
        try:
            from app import data as data_mod

            _QUOTE_MAP = data_mod.json_cache_get(QUOTE_CACHE_KEY,
                                                 24 * 3600) or {}
        except Exception:  # noqa: BLE001
            _QUOTE_MAP = {}
    return _QUOTE_MAP


def _period_label(yyyymmdd: str) -> str:
    y, md = yyyymmdd[:4], yyyymmdd[4:]
    return {"0331": f"{y}Q1", "0630": f"{y}Q2", "0930": f"{y}Q3",
            "1231": f"{y}年报"}.get(md, yyyymmdd)


def fetch_financials(plain: str) -> dict | None:
    """新浪财务摘要最新报告期：{period, roe, gm, rev, rev_yoy, np, np_yoy}。

    rev/np 单位亿元，比率单位 %。文件缓存 7 天（含失败负缓存 False，
    避免坏源在同一构建里被 5000 只股票反复重试）；失败返回 None。
    """
    from app import data as data_mod

    cached = data_mod.json_cache_get(f"fin_{plain}", FIN_TTL)
    if cached is False:
        return None
    if isinstance(cached, dict) and cached:
        return cached
    out: dict | None = None
    try:
        import akshare as ak

        df = ak.stock_financial_abstract(symbol=plain)
        if df is not None and len(df):
            date_cols = [str(c) for c in df.columns
                         if str(c).isdigit() and len(str(c)) == 8]
            if date_cols:
                latest = max(date_cols)

                def val(indicator: str) -> float | None:
                    rows = df[df["指标"] == indicator]
                    if not len(rows):
                        return None
                    return _f(rows.iloc[0][latest])

                rev, np_ = val("营业总收入"), val("归母净利润")
                cand = {
                    "period": _period_label(latest),
                    "roe": _r2(val("净资产收益率(ROE)")),
                    "gm": _r2(val("毛利率")),
                    "rev": _r2(rev / 1e8) if rev is not None else None,
                    "rev_yoy": _r2(val("营业总收入增长率")),
                    "np": _r2(np_ / 1e8) if np_ is not None else None,
                    "np_yoy": _r2(val("归属母公司净利润增长率")),
                }
                if any(v is not None for k, v in cand.items()
                       if k != "period"):
                    out = cand
    except Exception:  # noqa: BLE001
        out = None
    data_mod.json_cache_set(f"fin_{plain}", out if out is not None else False)
    return out


def stock_fundamentals(symbol: str) -> dict:
    """个股基本面整段（估值 + 财务），供 build_site 写入详情 JSON 的 fund。

    symbol 为带前缀代码（sh600519）。字段缺失一律 None，前端显示
    「暂无数据」；quote_src/fin_src 供页面标注来源与报告期。
    """
    plain = symbol[2:]
    q = _quote_map().get(plain) or {}
    fin = fetch_financials(plain) or {}
    return {
        "pe": q.get("pe"), "pb": q.get("pb"),
        "mcap": q.get("mcap"), "fmcap": q.get("fmcap"),
        "roe": fin.get("roe"), "gm": fin.get("gm"),
        "rev": fin.get("rev"), "rev_yoy": fin.get("rev_yoy"),
        "np": fin.get("np"), "np_yoy": fin.get("np_yoy"),
        "period": fin.get("period"),
        "quote_src": "腾讯行情",
        "fin_src": "新浪财务摘要" if fin else None,
    }
