"""国家队三模块（用户 2026-12-09 批准自建）：

1. etf_flows  国家队宽基 ETF 日频动向：监控池 17 只宽基/A500 ETF，
   交易所官方每日份额（上交所 fund_etf_scale_sse 可回溯历史；深交所
   fund_etf_scale_szse 只有最新快照，历史靠本站 national.json 逐日
   积累回读）× 腾讯日线收盘价 = 估算净申购额。口径红线：这是全市场
   申赎估算，不是国家队专项数据，页面必须如实标注。
2. citic       中信期货席位净持仓：中金所每日会员成交持仓排名
   （AKShare futures_rank_table_cffex），聚合中信期货(代客)在
   IH/IF/IC/IM 各品种全部合约上的多/空持仓。口径：席位全部客户
   合计，仅作套保动向参考。
3. holdings    国家队个股持仓季度跟踪：东财数据中心十大流通股东
   RPT_F10_EH_FREEHOLDERS 全报告期拉取（最新期 + 上一期），按国家队
   主体名单在本地匹配，逐只比新进/增持/减持/不变/退出。

三模块各自隔离：任一失败只标该模块 source_ok=False + note，
不拖垮其余模块与整站构建。取不到就标缺失，绝不编造。
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

try:
    from app.tradedate import expected_trade_date, now_cst, prev_weekday
except ImportError:  # 直接以脚本方式运行
    from tradedate import expected_trade_date, now_cst, prev_weekday  # type: ignore

import requests

try:
    from zoneinfo import ZoneInfo

    CST = ZoneInfo("Asia/Shanghai")
except Exception:  # noqa: BLE001
    from datetime import timezone

    CST = timezone.utc

_UA = {"User-Agent": "Mozilla/5.0", "Referer": "https://gu.qq.com/"}
_DC_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
_DC_H = {"Referer": "https://data.eastmoney.com/", "User-Agent": "Mozilla/5.0"}

# ---------------------------------------------------------------- 监控池
# (代码, 分组)；名称构建时从新浪 ETF 清单实时取，取不到用代码兜底。
POOL: list[tuple[str, str]] = [
    ("510300", "沪深300"), ("510310", "沪深300"), ("510330", "沪深300"),
    ("159919", "沪深300"),
    ("510050", "上证50"),
    ("510500", "中证500"),
    ("512100", "中证1000"), ("159845", "中证1000"), ("560010", "中证1000"),
    ("159915", "创业板"),
    ("588080", "科创50"), ("588000", "科创50"),
    ("512050", "中证A500"), ("159338", "中证A500"), ("159352", "中证A500"),
    ("563360", "中证A500"), ("159351", "中证A500"),
]
HIST_DAYS = 61          # 份额历史目标天数（含最新一日；分位样本）
SZ_HIST_KEEP = 130      # 深市积累历史每只保留天数


def _market(code: str) -> str:
    return "sh" if code[0] in "56" else "sz"


def _f(x) -> float | None:
    try:
        v = float(x)
        return v if v == v else None
    except Exception:  # noqa: BLE001
        return None


def _r2(x) -> float | None:
    return round(float(x), 2) if x is not None else None


# ---------------------------------------------------------------- 模块一
_SSE_URL = "https://query.sse.com.cn/commonQuery.do"
_SSE_H = {"Referer": "https://www.sse.com.cn/",
          "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/88.0.4324.150 Safari/537.36"}


def _sse_scale_one(dstr: str, want: set[str]) -> dict[str, float]:
    """上交所某日 ETF 份额（只留监控池沪市代码）。直连 query.sse.com.cn
    官方接口（与 AKShare fund_etf_scale_sse 同一 sqlId，份额单位万份
    ×10000）；不用 AKShare 封装是因为要自控 20s 超时——封装版默认
    60s 且并发下偶发读超时，一天失败重试能拖数分钟。失败抛错给
    上层重试。"""
    p = {"isPagination": "true", "pageHelp.pageSize": "10000",
         "pageHelp.pageNo": "1", "pageHelp.beginPage": "1",
         "pageHelp.cacheSize": "1", "pageHelp.endPage": "1",
         "sqlId": "COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L",
         "STAT_DATE": f"{dstr[:4]}-{dstr[4:6]}-{dstr[6:]}"}
    r = requests.get(_SSE_URL, params=p, headers=_SSE_H, timeout=20)
    rows = (r.json() or {}).get("result") or []
    out: dict[str, float] = {}
    for row in rows:
        code = str(row.get("SEC_CODE") or "").zfill(6)
        if code in want:
            v = _f(row.get("TOT_VOL"))
            if v is not None:
                out[code] = v * 10000
    return out


def _pool_names() -> dict[str, str]:
    """监控池名称：新浪 ETF 全量清单（AKShare fund_etf_category_sina）。"""
    names: dict[str, str] = {}
    try:
        import akshare as ak

        df = ak.fund_etf_category_sina(symbol="ETF基金")
        for _, row in df.iterrows():
            sym = str(row["代码"])
            if len(sym) == 8:
                names[sym[2:]] = str(row["名称"])
    except Exception:  # noqa: BLE001
        pass
    return names


def _hs300_chg() -> float | None:
    """沪深300 当日涨跌幅（腾讯指数行情快照，收盘后构建即当日值）。"""
    # 新浪优先（字段 2=昨收、3=现价；本机实测稳定），腾讯兜底
    # （qt.gtimg.cn 在本机偶发超时）。
    try:
        r = requests.get("https://hq.sinajs.cn/list=sh000300",
                         headers={"User-Agent": "Mozilla/5.0",
                                  "Referer": "https://finance.sina.com.cn/"},
                         timeout=10)
        body = r.text.split('"')[1].split(",")
        prev, price = _f(body[2]), _f(body[3])
        if price and prev:
            return round((price / prev - 1) * 100, 2)
    except Exception:  # noqa: BLE001
        pass
    for _try in range(2):
        try:
            r = requests.get("https://qt.gtimg.cn/q=sh000300", headers=_UA,
                             timeout=8)
            parts = r.text.split("~")
            price, prev = _f(parts[3]), _f(parts[4])
            if price and prev:
                return round((price / prev - 1) * 100, 2)
        except Exception:  # noqa: BLE001
            pass
        time.sleep(1.5 * (_try + 1))
    return None


def _sz_assign_date(sz_today: dict, sz_hist: dict, cal: list[str],
                    sse_dates: set[str], now=None):
    """深市份额快照定日（2026-12-22「昨池标今日」同类修复）。

    深交所快照接口不带数据日期，旧实现直接标交易日历最后一日
    （cal[-1]）：当日份额未披露时昨日快照被标成今日。现规则：
    - 候选日 = 日历中 ≤ 预期交易日（CST ≥09:25 才算今日）的最后一日；
    - 快照与已记录最后一日逐只完全相同且候选日更新 ⇒ 未更新，
      不写新日期、sz_date 停在已记录日并标 stale；
    - 候选日 < CST 今日（盘前/周末，披露应已完成）或沪市当日份额
      已发布（sse_dates 含候选日，交易所同批披露交叉校验）⇒
      标候选日；
    - 候选日 = 今日但沪市当日份额未发布 ⇒ 日期未回验，暂不落盘
      标今日（下一轮盘前/披露后自然补上），标 stale+unverified。
    返回 (assign_date|None, meta{sz_date, stale, verified, note})。
    """
    n = now_cst(now)
    today_iso = n.date().isoformat()
    exp_iso = expected_trade_date(n).isoformat()
    cand = max((d for d in cal if d <= exp_iso), default=None)
    rec_dates = [d for hist in sz_hist.values() for d in hist]
    last_rec = max(rec_dates) if rec_dates else None
    if not sz_today or cand is None:
        return None, {"sz_date": last_rec, "stale": True,
                      "verified": False,
                      "note": "深市份额快照未取到或日历无候选日，标缺失"}
    same_as_last = bool(last_rec) and all(
        sz_hist.get(c, {}).get(last_rec) == v
        for c, v in sz_today.items())
    if same_as_last and last_rec < cand:
        return None, {"sz_date": last_rec, "stale": True,
                      "verified": True,
                      "note": (f"深市份额快照与 {last_rec} 已记录值逐只"
                               "完全相同，判定当日未更新，不标今日")}
    if cand == last_rec:
        return cand, {"sz_date": cand, "stale": cand < today_iso,
                      "verified": True, "note": ""}
    if cand < today_iso or cand in sse_dates:
        return cand, {"sz_date": cand, "stale": cand < today_iso,
                      "verified": True, "note": ""}
    return None, {"sz_date": last_rec, "stale": True,
                  "verified": False,
                  "note": (f"深市份额快照已变化但 {cand} 沪市份额尚未"
                           "发布、日期未回验，暂不标今日")}


def _drop_unpublished_sse_tail(sse_series: dict, cal: list[str],
                               now=None) -> list[str]:
    """剔除沪市「今日」份额若与上一交易日逐只完全相同（未披露时
    源回填昨日值冒充今日）。只查 ≥CST 今日的尾日，历史显式日期
    查询不回填、不动。返回被剔日期列表。"""
    today_iso = now_cst(now).date().isoformat()
    dropped = []
    for i, d in enumerate(cal):
        if d < today_iso or i == 0:
            continue
        prev = cal[i - 1]
        cur = {c: s.get(d) for c, s in sse_series.items()
               if s.get(d) is not None}
        old = {c: s.get(prev) for c, s in sse_series.items()
               if s.get(prev) is not None}
        if cur and cur == old:
            for s in sse_series.values():
                s.pop(d, None)
            dropped.append(d)
    return dropped


def build_etf_flows(prev_doc: dict | None, now=None) -> dict:
    """prev_doc：上一版 national.json（深市历史积累的回读来源）。"""
    import akshare as ak
    from app.data import get_bars

    out: dict = {"source_ok": False, "rows": [], "totals": None,
                 "hs300": None, "sz_history": {}, "note": ""}
    sh_codes = {c for c, _ in POOL if _market(c) == "sh"}
    sz_codes = {c for c, _ in POOL if _market(c) == "sz"}

    # 交易日历 + 收盘价：腾讯日线（510300 的日期作全池日历）
    cal_bars = get_bars("510300", 200)
    cal = [d.strftime("%Y-%m-%d")
           for d in cal_bars["date"].tolist()][-HIST_DAYS:]
    closes: dict[str, dict[str, float]] = {}
    for code, _g in POOL:
        try:
            b = get_bars(code, 200)
            closes[code] = {d.strftime("%Y-%m-%d"): float(c)
                            for d, c in zip(b["date"].tolist(),
                                            b["close"].tolist())}
        except Exception:  # noqa: BLE001
            closes[code] = {}

    # —— 沪市份额：逐日回溯（并行 + 重试） ——
    sse_series: dict[str, dict[str, float]] = {c: {} for c in sh_codes}

    def _fetch(dstr: str) -> tuple[str, dict[str, float]]:
        # 单日失败绝不拖垮整模块：重试 3 次仍失败就返回空（该日份额
        # 缺失，序列自动少一个点）。上交所接口在并发下偶发读超时
        # （2026-12-09 实测），故并发压到 3、重试带退避。
        for _try in range(3):
            try:
                return dstr, _sse_scale_one(dstr.replace("-", ""), sh_codes)
            except Exception:  # noqa: BLE001
                time.sleep(1.5 * (_try + 1))
        return dstr, {}

    got_dates = 0
    with ThreadPoolExecutor(max_workers=3) as ex:
        for dstr, day in ex.map(
                lambda d: _fetch(d), cal):
            if day:
                got_dates += 1
                for c, v in day.items():
                    sse_series[c][dstr] = v
    if got_dates == 0:
        out["note"] = "上交所 ETF 份额接口本轮未取到数据"
        out.update({"stale": True, "verified": False,
                    "expected_date": expected_trade_date(now).isoformat()})
        return out
    # 今日份额未披露时源可能回填昨日值：与上一交易日逐只相同则剔除
    sse_dropped = _drop_unpublished_sse_tail(sse_series, cal, now=now)

    # —— 深市份额：最新快照 + 历史积累 ——
    sz_hist: dict[str, dict[str, float]] = {}
    if prev_doc:
        old = ((prev_doc.get("etf_flows") or {}).get("sz_history") or {})
        for c in sz_codes:
            if isinstance(old.get(c), dict):
                sz_hist[c] = {str(k): float(v) for k, v in old[c].items()}
    sz_today: dict[str, float] = {}
    try:
        df = ak.fund_etf_scale_szse()
        for _, row in df.iterrows():
            code = str(row["基金代码"]).zfill(6)
            if code in sz_codes:
                v = _f(row["基金份额"])
                if v is not None:
                    sz_today[code] = v
    except Exception as e:  # noqa: BLE001
        out["note"] = f"深交所份额快照失败：{str(e)[:60]}"
    # 快照不带日期：经 _sz_assign_date 回验定日，未回验不标今日
    sse_dates = {d for s in sse_series.values() for d in s}
    sz_assign, sz_meta = _sz_assign_date(sz_today, sz_hist, cal,
                                         sse_dates, now=now)
    if sz_assign:
        for c, v in sz_today.items():
            sz_hist.setdefault(c, {})[sz_assign] = v
    for c in list(sz_hist):
        items = sorted(sz_hist[c].items())[-SZ_HIST_KEEP:]
        sz_hist[c] = dict(items)
    out["sz_history"] = sz_hist

    names = _pool_names()
    cal_idx = {d: i for i, d in enumerate(cal)}
    rows = []
    for code, group in POOL:
        series = (sse_series.get(code) if _market(code) == "sh"
                  else sz_hist.get(code)) or {}
        pts = sorted(series.items())          # [(date, shares)]
        if not pts:
            rows.append({"code": code, "name": names.get(code, code),
                         "group": group, "shares_yi": None, "close": None,
                         "flow_1d_yi": None, "flow_5d_yi": None,
                         "flow_20d_yi": None, "pct": None, "hist_days": 0,
                         "date": None})
            continue
        cl = closes.get(code, {})
        # 单日流量只认日历上相邻的两点（中间缺日不硬算，避免把多日
        # 变化冒充单日）；5/20 日为最后 N 个日历日的单日流量之和，
        # 任一日缺失即整段标缺失。
        daily: dict[str, float] = {}
        for i in range(1, len(pts)):
            d_i, s_i = pts[i]
            d_prev, s_prev = pts[i - 1]
            if cal_idx.get(d_i, -10 ** 9) - cal_idx.get(d_prev, 10 ** 9) == 1:
                px = cl.get(d_i)
                if px is not None:
                    daily[d_i] = (s_i - s_prev) * px / 1e8

        last_date, last_shares = pts[-1]

        def _flow(ndays: int) -> float | None:
            li = cal_idx.get(last_date)
            if li is None or li - ndays + 1 < 0:
                return None
            tot = 0.0
            for k in range(ndays):
                v = daily.get(cal[li - k])
                if v is None:
                    return None
                tot += v
            return round(tot, 2)
        vals = [s for _d, s in pts]
        pct = round(sum(1 for s in vals if s <= last_shares) / len(vals)
                    * 100, 1)
        rows.append({
            "code": code, "name": names.get(code, code), "group": group,
            "shares_yi": _r2(last_shares / 1e8),
            "close": _f(cl.get(last_date)),
            "flow_1d_yi": _flow(1),
            "flow_5d_yi": _flow(5),
            "flow_20d_yi": _flow(20),
            "pct": pct, "hist_days": len(pts), "date": last_date,
        })

    def _tot(key: str) -> tuple[float | None, int]:
        vs = [r[key] for r in rows if r.get(key) is not None]
        return (round(sum(vs), 2) if vs else None), len(vs)

    t1, n1 = _tot("flow_1d_yi")
    t5, n5 = _tot("flow_5d_yi")
    t20, n20 = _tot("flow_20d_yi")
    chg = _hs300_chg()
    pattern = None
    if t1 is not None and chg is not None:
        if abs(t1) < 1:
            pattern = "池合计基本持平"
        elif t1 > 0:
            pattern = "逢跌净申购" if chg < 0 else "逢涨净申购"
        else:
            pattern = "逢跌净赎回" if chg < 0 else "逢涨净赎回"
    dates = [r["date"] for r in rows if r.get("date")]
    exp_iso = expected_trade_date(now).isoformat()
    date_min = min(dates) if dates else None
    date_max = max(dates) if dates else None
    stale = bool(sz_meta.get("stale")) or (date_min or "") < exp_iso
    stale_bits = [b for b in (sz_meta.get("note"),
                              f"沪市 {'/'.join(sse_dropped)} 份额与上一"
                              "交易日完全相同，判定未披露已剔除"
                              if sse_dropped else "",
                              f"池内最早份额日期 {date_min} 早于预期"
                              f"交易日 {exp_iso}" if date_min
                              and date_min < exp_iso else "") if b]
    out.update({
        "source_ok": True,
        "date": date_max,
        "date_min": date_min, "date_max": date_max,
        "expected_date": exp_iso,
        "stale": stale, "verified": bool(sz_meta.get("verified")),
        "stale_note": "；".join(stale_bits),
        "sz_date": sz_meta.get("sz_date"),
        "rows": rows,
        "totals": {"flow_1d_yi": t1, "flow_5d_yi": t5, "flow_20d_yi": t20,
                   "covered_1d": n1, "covered_5d": n5, "covered_20d": n20,
                   "pool_n": len(POOL)},
        "hs300": {"chg_pct": chg, "pattern": pattern},
        "note": ("份额为沪深交易所官方披露；净申购额 = Δ份额 × 当日收盘价"
                 "估算，是全市场申赎估算、非国家队专项数据。深市份额历史"
                 "自本站上线起逐日积累（hist_days 为实际样本天数）。"
                 + ("日期回验：" + "；".join(stale_bits) + "。"
                    if stale_bits else "")),
    })
    return out


# ---------------------------------------------------------------- 模块二
def _citic_signature(df) -> frozenset:
    """中金所排名内容指纹（品种/席位/多空持仓），日期回验用。"""
    cols = [c for c in ("variety", "long_party_name",
                        "long_open_interest", "short_party_name",
                        "short_open_interest") if c in df.columns]
    if not cols:
        return frozenset()
    return frozenset(tuple(str(x) for x in row)
                     for row in df[cols].itertuples(index=False))


def build_citic_futures(now=None, fetch_fn=None) -> dict:
    """日期守卫（2026-12-22）：预期交易日闸门（CST ≥09:25 才算
    今日，盘前预期=上一工作日）+ 内容回验——请求日排名与上一
    工作日完全相同判定旧榜冒充、日期回退标 stale，不贴请求日期。
    fetch_fn(date_str)->df 可注入测试。"""
    out: dict = {"source_ok": False, "date": None, "rows": [], "note": "",
                 "stale": True, "verified": False,
                 "expected_date": expected_trade_date(now).isoformat()}
    if fetch_fn is None:
        import akshare as ak

        fetch_fn = lambda ds: ak.futures_rank_table_cffex(date=ds)  # noqa: E731
    cache: dict = {}

    def get(d):
        if d not in cache:
            try:
                got = fetch_fn(d.strftime("%Y%m%d"))
                cache[d] = got if got is not None and len(got) else None
            except Exception:  # noqa: BLE001
                cache[d] = None
        return cache[d]

    cand = expected_trade_date(now)
    df = None
    for _ in range(9):
        df = get(cand)
        if df is not None:
            break
        cand = prev_weekday(cand)
    if df is None:
        out["note"] = "中金所会员持仓排名近 9 个工作日均未取到（未发布或接口异常）"
        return out
    verified, rolled = False, []
    for _ in range(9):
        prev = prev_weekday(cand)
        prev_df = get(prev)
        if prev_df is None:
            break
        if _citic_signature(df) == _citic_signature(prev_df) \
                and _citic_signature(df):
            rolled.append(cand.isoformat())
            cand, df = prev, prev_df
            continue
        verified = True
        break
    used = cand
    stale = used < now_cst(now).date()
    stale_note = ""
    if rolled:
        stale_note = (f"请求 {'/'.join(rolled)} 排名与上一交易日完全"
                      f"相同，判定旧榜冒充，数据日回退为 "
                      f"{used.isoformat()}")
    elif stale:
        stale_note = f"数据日为上一交易日 {used.isoformat()}（stale，非今日）"
    if not verified:
        stale_note = (stale_note + "；" if stale_note else "") + \
            "上一交易日排名未取到，日期未完成内容回验"

    rows = []
    for var, label in (("IH", "上证50 IH"), ("IF", "沪深300 IF"),
                       ("IC", "中证500 IC"), ("IM", "中证1000 IM")):
        sub = df[df["variety"] == var]
        if not len(sub):
            continue

        def _agg(party_col: str, val_col: str, chg_col: str):
            m = sub[sub[party_col].astype(str).str.startswith("中信期货")]
            if not len(m):
                return None, None
            return (float(m[val_col].sum()), float(m[chg_col].sum()))

        lo, lo_c = _agg("long_party_name", "long_open_interest",
                        "long_open_interest_chg")
        so, so_c = _agg("short_party_name", "short_open_interest",
                        "short_open_interest_chg")
        if lo is None and so is None:
            rows.append({"variety": var, "label": label, "long_oi": None,
                         "short_oi": None, "net": None, "net_chg": None})
            continue
        lo = lo or 0.0
        so = so or 0.0
        net_chg = None
        if lo_c is not None and so_c is not None:
            net_chg = int(lo_c - so_c)
        rows.append({"variety": var, "label": label,
                     "long_oi": int(lo), "short_oi": int(so),
                     "net": int(lo - so), "net_chg": net_chg})
    out.update({
        "source_ok": True,
        "date": used.isoformat(),
        "stale": stale, "verified": verified,
        "stale_note": stale_note,
        "rows": rows,
        "note": ("中金所每日会员成交持仓排名，中信期货(代客)席位在各品种"
                 "全部合约上的持仓合计；为席位全部客户合计，仅作套保"
                 "动向参考，不代表中信期货自营或国家队仓位。"
                 + (f"日期回验：{stale_note}。" if stale_note else "")),
    })
    return out


# ---------------------------------------------------------------- 模块三
# 国家队主体名单：(展示名, 精确名集合, 前缀集合)
ENTITIES: list[tuple[str, set[str], tuple[str, ...]]] = [
    ("中央汇金",
     {"中央汇金投资有限责任公司", "中央汇金资产管理有限责任公司"}, ()),
    ("证金公司", {"中国证券金融股份有限公司"}, ()),
    ("社保基金",
     {"全国社保基金理事会"}, ("全国社保基金", "社保基金")),
    ("国新系",
     {"中国国新控股有限责任公司", "国新投资有限公司"}, ()),
    ("诚通系",
     {"中国诚通控股集团有限公司", "诚通金控投资有限公司"}, ()),
    ("梧桐树", {"梧桐树投资平台有限责任公司"}, ()),
    ("大基金",
     {"国家集成电路产业投资基金股份有限公司",
      "国家集成电路产业投资基金二期股份有限公司"}, ()),
]


def _entity_of(holder: str) -> str | None:
    for label, exact, prefixes in ENTITIES:
        if holder in exact or any(holder.startswith(p) for p in prefixes):
            return label
    return None


# 东财数据中心单查询硬上限 5 万行（第 101 页起回「服务器繁忙」，
# 2026-12-09 实测）；整季约 5.66 万行，按代码数值区间分 3 段拉。
_CODE_RANGES = ("(SECURITY_CODE<300000)",
                "(SECURITY_CODE>=300000)(SECURITY_CODE<600000)",
                "(SECURITY_CODE>=600000)")


def _dc_period_rows(period: str) -> list[dict]:
    """某报告期十大流通股东全量行（分段 + 并行分页）。"""
    rows: list[dict] = []
    for rng in _CODE_RANGES:
        rows.extend(_dc_period_range(period, rng))
    return rows


def _dc_period_range(period: str, rng: str) -> list[dict]:
    base = {"reportName": "RPT_F10_EH_FREEHOLDERS", "columns": "ALL",
            "pageSize": 500, "sortColumns": "SECURITY_CODE", "sortTypes": 1,
            "filter": f"(END_DATE='{period}'){rng}", "source": "WEB",
            "client": "WEB"}

    def _page(pn: int) -> tuple[int, list[dict], int]:
        p = dict(base, pageNumber=pn)
        last = None
        # 东财数据中心并发高了回「服务器繁忙」：5 次重试 + 递增退避。
        for _try in range(5):
            try:
                j = requests.get(_DC_URL, params=p, headers=_DC_H,
                                 timeout=25).json()
                if j.get("success"):
                    res = j.get("result") or {}
                    return pn, res.get("data") or [], int(res.get("pages")
                                                          or 0)
                last = RuntimeError(str(j.get("message"))[:60])
            except Exception as e:  # noqa: BLE001
                last = e
            time.sleep(2.0 * (_try + 1))
        raise RuntimeError(f"page {pn}: {str(last)[:60]}")

    _pn1, first, pages = _page(1)
    rows = list(first)
    if pages > 1:
        # 并发压到 4（8 并发实测触发东财「服务器繁忙」限流）。
        with ThreadPoolExecutor(max_workers=4) as ex:
            for _pn, data, _pg in ex.map(_page, range(2, pages + 1)):
                rows.extend(data)
    return rows


def _prev_quarter(period: str) -> str:
    y, m, d = int(period[:4]), int(period[5:7]), period[8:10]
    if m == 3:
        return f"{y - 1}-12-31"
    prev = {6: ("03", "31"), 9: ("06", "30"), 12: ("09", "30")}[m]
    return f"{y}-{prev[0]}-{prev[1]}"


def build_state_holdings() -> dict:
    out: dict = {"source_ok": False, "period": None, "prev_period": None,
                 "rows": [], "entity_counts": {}, "note": ""}
    # 最新报告期：不能按 END_DATE 倒序取第一行——表里混有非季末的
    # END_DATE（如新股上市首日十大流通股东，日期是上市日）。改为从
    # 最近的季末候选往前逐个查行数，第一个行数 >1000 的即最新已
    # 披露报告期（整季约 5.6 万行）。
    today = datetime.now(CST).date()
    cands = []
    y = today.year
    for yy in (y, y - 1):
        for mmdd in ("12-31", "09-30", "06-30", "03-31"):
            cands.append(f"{yy}-{mmdd}")
    cands = [c for c in cands if c <= today.strftime("%Y-%m-%d")]
    period = None
    for cand in cands[:5]:
        p = {"reportName": "RPT_F10_EH_FREEHOLDERS", "columns": "ALL",
             "pageNumber": 1, "pageSize": 1, "sortColumns": "END_DATE",
             "sortTypes": -1, "filter": f"(END_DATE='{cand}')",
             "source": "WEB", "client": "WEB"}
        try:
            j = requests.get(_DC_URL, params=p, headers=_DC_H,
                             timeout=25).json()
            cnt = int(((j.get("result") or {}).get("count")) or 0)
        except Exception:  # noqa: BLE001
            cnt = 0
        if cnt > 1000:
            period = cand
            break
    if not period:
        out["note"] = "东财数据中心近 5 个季末报告期均未查到成规模数据"
        return out
    prev = _prev_quarter(period)
    out["period"], out["prev_period"] = period, prev

    def _agg(rows: list[dict]) -> dict[tuple[str, str], dict]:
        agg: dict[tuple[str, str], dict] = {}
        for r in rows:
            ent = _entity_of(str(r.get("HOLDER_NAME") or ""))
            if not ent:
                continue
            code = str(r.get("SECURITY_CODE") or "").zfill(6)
            key = (ent, code)
            cur = agg.setdefault(key, {
                "entity": ent, "code": code,
                "name": r.get("SECURITY_NAME_ABBR") or code,
                "holders": [], "shares": 0.0, "ratio": 0.0, "cap": 0.0})
            hn = str(r.get("HOLDER_NAME"))
            if hn not in cur["holders"]:
                cur["holders"].append(hn)
            cur["shares"] += float(r.get("HOLD_NUM") or 0)
            cur["ratio"] += float(r.get("FREE_HOLDNUM_RATIO") or 0)
            cur["cap"] += float(r.get("HOLDER_MARKET_CAP") or 0)
        return agg

    now_agg = _agg(_dc_period_rows(period))
    if not now_agg:
        out["note"] = (f"报告期 {period} 全量拉取后未匹配到任何国家队"
                       "主体持仓（接口异常或名单口径变化），本轮标缺失")
        return out
    try:
        prev_agg = _agg(_dc_period_rows(prev))
    except Exception:  # noqa: BLE001
        prev_agg = {}

    rows = []
    for key, cur in now_agg.items():
        old = prev_agg.get(key)
        if old is None:
            change, delta = "新进", int(cur["shares"])
        else:
            delta = int(cur["shares"] - old["shares"])
            change = ("增持" if delta > 0 else
                      "减持" if delta < 0 else "不变")
        rows.append({
            "code": cur["code"], "name": cur["name"],
            "entity": cur["entity"], "holders": cur["holders"],
            "shares": int(cur["shares"]), "ratio_pct": _r2(cur["ratio"]),
            "cap_yi": _r2(cur["cap"] / 1e8), "change": change,
            "delta_shares": delta,
        })
    for key, old in prev_agg.items():
        if key not in now_agg:
            rows.append({
                "code": old["code"], "name": old["name"],
                "entity": old["entity"], "holders": old["holders"],
                "shares": 0, "ratio_pct": 0.0, "cap_yi": 0.0,
                "change": "退出", "delta_shares": -int(old["shares"]),
            })
    rows.sort(key=lambda r: (r["change"] == "退出",
                             -(r["cap_yi"] or 0)))
    counts: dict[str, int] = {}
    for r in rows:
        if r["change"] != "退出":
            counts[r["entity"]] = counts.get(r["entity"], 0) + 1
    out.update({
        "source_ok": True, "rows": rows, "entity_counts": counts,
        # 季度报告期即数据日，如实标注、不冒充今日
        "date": period, "stale": False, "verified": True,
        "stale_note": f"季度级数据，报告期 {period}",
        "note": ("东财数据中心十大流通股东（RPT_F10_EH_FREEHOLDERS），按"
                 "国家队主体名单匹配：中央汇金/证金公司/社保基金/国新系/"
                 "诚通系/梧桐树/大基金；同一主体多组合合并计算。季度级"
                 "数据，跟季报披露节奏更新。"),
    })
    return out


# ---------------------------------------------------------------- 组装
ANCHORS = {
    "l1_annual": {
        "status": "待年报季更新",
        "note": ("监控池基金年报前十名持有人实名持仓（汇金系/诚通/国新"
                 "等）需逐份解析年报 PDF，每年 3–4 月年报季更新；本轮"
                 "先留位，未披露前不硬凑。"),
    },
    "l2_quarter": {
        "status": "待季报更新",
        "note": ("季报「单一投资者持有份额 ≥20%」披露跟基金季报节奏"
                 "更新，掉出 20% 将提示疑似大额减持；本轮先留位。"),
    },
}


def build_national_team(prev_doc: dict | None = None, now=None) -> dict:
    """generated_at = 本轮构建时间（CST，如实）；各模块数据日见
    模块内 date/period + stale，顶层 stale_modules 汇总明示，
    顶层时间不冒充各模块数据新鲜度（2026-12-22 定版）。"""
    doc: dict = {
        "generated_at": now_cst(now).strftime("%Y-%m-%d %H:%M"),
        "expected_date": expected_trade_date(now).isoformat(),
        "anchors": ANCHORS,
    }
    for key, fn in (("etf_flows", lambda: build_etf_flows(prev_doc,
                                                         now=now)),
                    ("citic", lambda: build_citic_futures(now=now)),
                    ("holdings", build_state_holdings)):
        try:
            doc[key] = fn()
        except Exception as e:  # noqa: BLE001
            doc[key] = {"source_ok": False, "date": None,
                        "stale": True, "verified": False,
                        "note": f"构建失败：{str(e)[:100]}"}
    doc["stale_modules"] = [k for k in ("etf_flows", "citic", "holdings")
                            if (doc.get(k) or {}).get("stale")
                            or not (doc.get(k) or {}).get("source_ok")]
    doc["module_dates"] = {
        k: (doc.get(k) or {}).get("date")
        or (doc.get(k) or {}).get("period")
        for k in ("etf_flows", "citic", "holdings")}
    return doc
