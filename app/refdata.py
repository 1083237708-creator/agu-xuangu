"""参考数据补全（ROUND7，全部免费源）：限售解禁 / 股东增减持 / 机构调研 /
盈利预测 / 业绩预告 / 融资融券 / 回购 / 股权质押 / 概念板块 / 金十宏观历史 /
打板梯队 / 涨停原因（zzshare）/ 到期分格（解禁+业绩预告统一分格倒计时）。

架构与 ROUND6 基本面一致：全部是**市场级一次性拉取**，在 build_site
主进程预热 → data 层文件缓存 refdata_v1（TTL 12h），多进程 worker 只读
缓存按代码查表组装进个股详情 JSON 的 ref 段（每股零额外请求）；市场层
汇总（两融趋势/调研热度/解禁日历/高质押榜/概念榜/宏观/梯队）由
build_site 写站点根 refdata.json。

数据源（构建时实测选路，失败整类标缺失、绝不编造、绝不用别的口径冒充）：
  解禁/调研/盈利预测/回购/质押：东方财富数据中心（AKShare 封装）
  增减持：东财数据中心 RPT_SHARE_HOLD_CHANGE 直连分页（重要股东口径）；
          整段失败降级交易所董监高口径（上交所/深交所/北交所官网），
          降级时 meta 与页面都会写明口径不同，不冒充
  两融：交易所官方（上交所/深交所/北交所，AKShare 封装）
  概念：东方财富（push2 板块/成分）为主；失败降级同花顺概念列表 +
        概念资金流（成分缺失标缺失），页面标注实际口径来源
  宏观：金十 CDN 历史序列（cdn.jin10.com/dc/reports，公布值 vs 预测值）
  梯队：东财 push2ex 涨停池原始字段（与情绪模块同通道）
  涨停原因：zzshare 托管 API（review_uplimit_reason 涨停复盘归因，
        盘后口径；其龙虎榜端点服务端 500，不用它取龙虎榜）
  业绩预告：东方财富（AKShare stock_yjyg_em，公司披露口径）
  券商金股：AKShare 现行版已无该接口、东财数据中心报表名未命中，
        无免费稳定源 → 本轮标缺失（见 meta.golden）
  个股热度：东财人气榜 emappdata 直连（AKShare 封装同源但返回非
        JSON，直连 POST 实测取到真实排名数据，走直连）
"""
from __future__ import annotations

import time
from datetime import date, datetime, timedelta

import requests

_EM_H = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                       "AppleWebKit/537.36 Chrome/120.0 Safari/537.36",
         "Referer": "https://data.eastmoney.com/"}
CACHE_KEY = "refdata_v1"
CACHE_TTL = 12 * 3600


def _f(x) -> float | None:
    try:
        v = float(x)
    except Exception:  # noqa: BLE001
        return None
    return None if v != v else v


def _r2(x) -> float | None:
    return None if x is None else round(float(x), 2)


def _dstr(x) -> str:
    """日期对象/字符串 → YYYY-MM-DD。"""
    if x is None:
        return ""
    s = str(x)
    return s[:10]


def _meta(ok: bool, src: str, n: int, secs: float, note: str = "") -> dict:
    return {"ok": ok, "src": src, "n": n, "secs": round(secs, 1),
            "note": note}


_MAIN_PREFIX = ("600", "601", "603", "605", "000", "001", "002", "003")


def _is_mainboard(code: str, name: str = "") -> bool:
    """主板非 ST 口径（五类数据市场榜统一）：剔 ST/科创(688)/创业(300/301)/北交所。
    ETF 不进个股榜（ETF 专栏单独处理）。个股详情层仍全市场（专区 parity）。"""
    if not code or code[:3] not in _MAIN_PREFIX:
        return False
    nm = (name or "").upper()
    return "ST" not in nm


# ---------------------------------------------------------------- 解禁
def fetch_unlock(today: date) -> tuple[dict, list, dict]:
    """未来 90 天限售解禁（东财数据中心）：{code: [条目]} + 全站日历。

    条目：{d 日期, type 限售股类型, shares_wan 解禁股数(万股),
    mcap_yi 实际解禁市值(亿), ratio 占解禁前流通市值比例(%) ,
    big 大额标记}。大额口径：占流通比 ≥5% 或解禁市值 ≥20 亿元。
    日历：未来 30 天按日聚合 [{d, n 只数, mcap_yi 合计, top 当日最大一笔}]。
    """
    t0 = time.time()
    stock: dict[str, list] = {}
    cal: list[dict] = []
    try:
        import akshare as ak

        df = ak.stock_restricted_release_detail_em(
            start_date=today.strftime("%Y%m%d"),
            end_date=(today + timedelta(days=90)).strftime("%Y%m%d"))
        if df is None or not len(df):
            return {}, [], _meta(False, "东方财富数据中心（解禁明细）", 0,
                                 time.time() - t0, "接口返回空")
        by_day: dict[str, dict] = {}
        for _, r in df.iterrows():
            code = str(r.get("股票代码", "")).zfill(6)
            d = _dstr(r.get("解禁时间"))
            mcap = _f(r.get("实际解禁市值"))
            ratio = _f(r.get("占解禁前流通市值比例"))
            item = {
                "d": d, "n": str(r.get("股票简称", "")),
                "type": str(r.get("限售股类型", ""))[:20],
                "shares_wan": _r2((_f(r.get("实际解禁数量"))
                                    or _f(r.get("解禁数量")) or 0) / 1e4),
                "mcap_yi": _r2(mcap / 1e8) if mcap is not None else None,
                "ratio": _r2(ratio * 100) if ratio is not None else None,
            }
            item["big"] = bool((item["ratio"] or 0) >= 5
                               or (item["mcap_yi"] or 0) >= 20)
            stock.setdefault(code, []).append(item)
            if d and d <= (today + timedelta(days=30)).isoformat():
                agg = by_day.setdefault(d, {"d": d, "n": 0, "mcap_yi": 0.0,
                                            "top": None})
                agg["n"] += 1
                agg["mcap_yi"] += item["mcap_yi"] or 0
                if item["mcap_yi"] and (agg["top"] is None
                                        or item["mcap_yi"] > agg["top"]["mcap_yi"]):
                    agg["top"] = {"c": code,
                                  "n": str(r.get("股票简称", "")),
                                  "mcap_yi": item["mcap_yi"]}
        for v in stock.values():
            v.sort(key=lambda x: x["d"])
        cal = sorted(by_day.values(), key=lambda x: x["d"])
        for a in cal:
            a["mcap_yi"] = _r2(a["mcap_yi"])
        n = sum(len(v) for v in stock.values())
        return stock, cal, _meta(True, "东方财富数据中心（解禁明细）", n,
                                 time.time() - t0,
                                 "未来 90 天；大额 = 占流通比 ≥5% 或市值 ≥20 亿")
    except Exception as e:  # noqa: BLE001
        return {}, [], _meta(False, "东方财富数据中心（解禁明细）", 0,
                             time.time() - t0, f"抓取失败：{str(e)[:80]}")


# ---------------------------------------------------------------- 增减持
_DC_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"


def _dc_pages(report: str, sort_col: str, max_pages: int,
              page_size: int = 500, stop_before: str | None = None,
              date_col: str = "END_DATE",
              filter_str: str | None = None,
              sort_types: int = -1) -> list[dict]:
    """东财数据中心直连分页（倒序）：stop_before 给定则某页出现早于该
    日期的数据后收尾（仍收下该页内不早于界限的行由调用方过滤）。
    filter_str 为数据中心过滤语法（如 (HOLD_DATE='2026-09-30')，日期
    用单引号、字符串枚举值用双引号，实测口径见 fetch_north）。"""
    rows: list[dict] = []
    for pn in range(1, max_pages + 1):
        p = {"reportName": report, "columns": "ALL", "pageNumber": pn,
             "pageSize": page_size, "sortColumns": sort_col,
             "sortTypes": sort_types, "source": "WEB", "client": "WEB"}
        if filter_str:
            p["filter"] = filter_str
        last_err = None
        for _try in range(3):
            try:
                j = requests.get(_DC_URL, params=p, headers=_EM_H,
                                 timeout=25).json()
                if j.get("success"):
                    last_err = None
                    break
                last_err = RuntimeError(str(j.get("message"))[:60])
            except Exception as e:  # noqa: BLE001
                last_err = e
            time.sleep(1.5 * (_try + 1))
        if last_err is not None:
            # 熔断：第 1 页失败直接抛；后续页连续失败 2 次即收尾，
            # 避免上游整段不可用时按最大页数空耗（实测教训）
            if pn == 1:
                raise last_err
            fails = getattr(_dc_pages, "_fails", 0) + 1
            _dc_pages._fails = fails  # type: ignore[attr-defined]
            if fails >= 2:
                break
            continue
        _dc_pages._fails = 0  # type: ignore[attr-defined]
        data = (j.get("result") or {}).get("data") or []
        if not data:
            break
        rows.extend(data)
        if stop_before and str(data[-1].get(date_col) or "")[:10] < stop_before:
            break
        if len(data) < page_size:
            break
    return rows


def fetch_holdchg(today: date) -> tuple[dict, dict]:
    """近 1 年增减持：{code: [条目]}（每股 ≤8 条）。

    条目：{holder 变动人, dir 增持/减持（由变动股数符号定）,
    shares_wan 变动股数绝对值(万股), ratio 变动比例(%), price 变动
    均价, d 变动日期}。
    口径如实标注：东财数据中心「高管持股」报表 RPT_EXECUTIVE_HOLD_
    DETAILS —— 董监高及相关人员持股变动。规格原定的「重要股东增减
    持」报表名（RPT_SHARE_HOLD_CHANGE 等）在东财数据中心多轮试探均
    返回「报表配置不存在」，免费源未找到该口径 → 用董监高口径实现
    并明确标注差异，不冒充重要股东全量。
    """
    t0 = time.time()
    since = (today - timedelta(days=365)).isoformat()
    try:
        rows = _dc_pages("RPT_EXECUTIVE_HOLD_DETAILS", "CHANGE_DATE",
                         max_pages=90, stop_before=since,
                         date_col="CHANGE_DATE")
        stock: dict[str, list] = {}
        for r in rows:
            d = str(r.get("CHANGE_DATE") or "")[:10]
            if not d or d < since:
                continue
            code = str(r.get("SECURITY_CODE", "")).zfill(6)
            chg = _f(r.get("CHANGE_SHARES"))
            if chg is None or chg == 0:
                continue
            stock.setdefault(code, []).append({
                "holder": str(r.get("PERSON_NAME")
                              or r.get("HOLDER_NAME") or "")[:24],
                "dir": "增持" if chg > 0 else "减持",
                "shares_wan": _r2(abs(chg) / 1e4),
                "ratio": _r2(_f(r.get("CHANGE_RATIO"))),
                "price": _r2(_f(r.get("AVERAGE_PRICE"))),
                "d": d,
            })
        for v in stock.values():
            v.sort(key=lambda x: x["d"], reverse=True)
            del v[8:]
        n = sum(len(v) for v in stock.values())
        if not stock:
            raise RuntimeError("返回空")
        return stock, _meta(
            True, "东方财富数据中心（高管持股变动明细）", n,
            time.time() - t0,
            "口径：董监高及相关人员持股变动，近 1 年；重要股东（非董"
            "监高大股东）增减持的免费报表未找到，未含、不冒充")
    except Exception as e:  # noqa: BLE001
        return {}, _meta(False, "东方财富数据中心（高管持股变动明细）",
                         0, time.time() - t0, f"抓取失败：{str(e)[:80]}")


# ---------------------------------------------------------------- 股东户数
def _conc_label(chg_pct: float | None) -> str:
    """户数环比 → 集中度标签（本站划分口径，页面与 meta 同步公示）：
    ≤-10% 明显集中 / -10%~-3% 趋于集中 / -3%~3% 基本稳定 /
    3%~10% 趋于分散 / >10% 明显分散。户数减少不等于真筹码集中，
    仅作户数变化方向参考。"""
    if chg_pct is None:
        return ""
    if chg_pct <= -10:
        return "明显集中"
    if chg_pct <= -3:
        return "趋于集中"
    if chg_pct < 3:
        return "基本稳定"
    if chg_pct < 10:
        return "趋于分散"
    return "明显分散"


def fetch_holders(today: date) -> tuple[dict, dict, dict]:
    """股东户数 / 筹码集中度（东财数据中心 RPT_HOLDERNUMLATEST）。

    该报表为「每股最新一期」全量（约 5,585 行，分页拉齐）。个股：
    {d 报告期, num 股东户数, chg_pct 环比变化(%), chg_num 环比增减户数,
    avg_shares 户均持股数, avg_mcap_wan 户均持股市值(万元),
    pre_d 上一期报告期, notice_d 公告日, conc 集中度标签}。
    市场榜 board：{down: 户数骤降 Top20, up: 户数骤增 Top20}，入榜
    过滤：有上一期可比数据、户数 ≥1000、环比在 [-90%, 900%] 内
    （剔除新上市等无可比基数的极端值，如发行融资导致的数万% 假信号）。
    """
    t0 = time.time()
    try:
        rows = _dc_pages("RPT_HOLDERNUMLATEST", "END_DATE", max_pages=14)
        stock: dict[str, dict] = {}
        for r in rows:
            code = str(r.get("SECURITY_CODE", "")).zfill(6)
            if not code or code in stock:
                continue  # 报表已按报告期倒序，首见即该股最新一期
            chg_pct = _f(r.get("HOLDER_NUM_RATIO"))
            avg_cap = _f(r.get("AVG_MARKET_CAP"))
            stock[code] = {
                "d": _dstr(r.get("END_DATE")),
                "n": str(r.get("SECURITY_NAME_ABBR", "")),
                "num": int(_f(r.get("HOLDER_NUM")) or 0),
                "chg_pct": _r2(chg_pct),
                "chg_num": int(_f(r.get("HOLDER_NUM_CHANGE")) or 0),
                "avg_shares": _r2(_f(r.get("AVG_HOLD_NUM"))),
                "avg_mcap_wan": _r2(avg_cap / 1e4)
                if avg_cap is not None else None,
                "pre_d": _dstr(r.get("PRE_END_DATE")),
                "notice_d": _dstr(r.get("HOLD_NOTICE_DATE")),
                "conc": _conc_label(chg_pct),
            }
        if not stock:
            raise RuntimeError("返回空")
        elig = [c for c, v in stock.items()
                if _is_mainboard(c, v.get("n", ""))
                and v["pre_d"] and v["num"] >= 1000
                and v["chg_pct"] is not None and -90 <= v["chg_pct"] <= 900]

        def brow(c: str) -> dict:
            v = stock[c]
            return {"c": c, "n": v["n"], "d": v["d"], "num": v["num"],
                    "chg_pct": v["chg_pct"], "conc": v["conc"],
                    "avg_shares": v["avg_shares"]}

        board = {
            "down": [brow(c) for c in
                     sorted(elig, key=lambda c: stock[c]["chg_pct"])[:20]],
            "up": [brow(c) for c in
                   sorted(elig, key=lambda c: -stock[c]["chg_pct"])[:20]],
        }
        for v in stock.values():
            v.pop("n", None)
        return stock, board, _meta(
            True, "东方财富数据中心（股东户数）", len(stock),
            time.time() - t0,
            "每股最新一期股东户数（公司披露口径，季频为主）；集中度"
            "标签为本站按环比划分：≤-10% 明显集中 / -10%~-3% 趋于"
            "集中 / -3%~3% 基本稳定 / 3%~10% 趋于分散 / >10% 明显"
            "分散；户数减少不等于筹码真集中，仅作方向参考；"
            "市场榜为主板非 ST 口径（剔科创/创业/ST，ETF 不入个股榜）")
    except Exception as e:  # noqa: BLE001
        return {}, {}, _meta(False, "东方财富数据中心（股东户数）", 0,
                             time.time() - t0, f"抓取失败：{str(e)[:80]}")


# ---------------------------------------------------------------- 北向季度持股
def _quarter_ends(today: date) -> list[date]:
    """不晚于今天的季度末（0331/0630/0930/1231），倒序。"""
    out = []
    for y in (today.year, today.year - 1, today.year - 2):
        for md in ("1231", "0930", "0630", "0331"):
            d = date(y, int(md[:2]), int(md[2:]))
            if d <= today:
                out.append(d)
    return out


def _north_snapshot(qdate: date) -> dict[str, dict]:
    """一个季度末的北向持股快照 {code6: 原始行}（官方季度口径）。

    数据中心按 HOLD_DATE 过滤一次返回当日全部互联互通记录（约
    6,000 行，含港股通 002/004 与空类型行），客户端只取 A 股口径：
    MUTUAL_TYPE 001=沪股通 / 003=深股通 且 6 位 A 股代码（港股为
    5 位代码，天然排除）。实测 2026-09-30：001 共 1,821 只、
    003 共 2,132 只，与交易所季度披露口径一致。
    """
    rows = _dc_pages("RPT_MUTUAL_HOLD", "SECURITY_CODE", max_pages=14,
                     filter_str=f"(HOLD_DATE='{qdate.isoformat()}')",
                     sort_types=1)
    out: dict[str, dict] = {}
    for r in rows:
        if str(r.get("MUTUAL_TYPE", "")) not in ("001", "003"):
            continue
        code = str(r.get("SECURITY_CODE", "")).strip()
        if len(code) != 6 or not code.isdigit():
            continue
        if code[:2] not in ("60", "68", "00", "30"):
            continue
        out[code] = r
    return out


def fetch_north(today: date) -> tuple[dict, dict, dict]:
    """北向季度持股（官方季度口径，禁止日频估算冒充）。

    背景：2024-08-19 起北向个股持股改为季度披露（每季结束后第 5 个
    港股通交易日公布季度末快照），日频个股持股已停发。本函数只取
    最近两个有数据的季度末快照做对比。个股：{q 季度末,
    shares_wan 持股数(万股), ratio 占 A 股总股本(%), free_ratio
    占流通股(%), mcap_yi 持股市值(亿), prev_q 上一季度末,
    prev_ratio 上季占比(%), chg_pp 占比变化(百分点), chg_shares_wan
    持股数变化(万股), new_in 本季新进（上季无持股记录）}。
    市场榜 board：{q, prev_q, add 占比提升 Top20, new 新进 Top10}。
    """
    t0 = time.time()
    try:
        snaps: list[tuple[date, dict]] = []
        for qd in _quarter_ends(today):
            snap = _north_snapshot(qd)
            if len(snap) > 500:
                snaps.append((qd, snap))
            if len(snaps) >= 2:
                break
        if not snaps:
            raise RuntimeError("最近季度末均未取到北向持股快照")
        (q1, cur) = snaps[0]
        q2, prev = snaps[1] if len(snaps) > 1 else (None, {})
        stock: dict[str, dict] = {}
        for code, r in cur.items():
            ratio = _f(r.get("A_SHARES_RATIO"))
            if ratio is None:
                ratio = _f(r.get("HOLD_SHARES_RATIO"))
            shares = _f(r.get("HOLD_SHARES"))
            mcap = _f(r.get("HOLD_MARKET_CAP"))
            ent = {
                "q": q1.isoformat(),
                "n": str(r.get("SECURITY_NAME", "")),
                "shares_wan": _r2(shares / 1e4)
                if shares is not None else None,
                "ratio": _r2(ratio),
                "free_ratio": _r2(_f(r.get("FREE_SHARES_RATIO"))),
                "mcap_yi": _r2(mcap / 1e8) if mcap is not None else None,
                "prev_q": q2.isoformat() if q2 else "",
                "prev_ratio": None, "chg_pp": None,
                "chg_shares_wan": None, "new_in": bool(q2) and code not in prev,
            }
            pr = prev.get(code)
            if pr is not None:
                pratio = _f(pr.get("A_SHARES_RATIO"))
                if pratio is None:
                    pratio = _f(pr.get("HOLD_SHARES_RATIO"))
                pshares = _f(pr.get("HOLD_SHARES"))
                ent["prev_ratio"] = _r2(pratio)
                if ratio is not None and pratio is not None:
                    ent["chg_pp"] = _r2(ratio - pratio)
                if shares is not None and pshares is not None:
                    ent["chg_shares_wan"] = _r2((shares - pshares) / 1e4)
            stock[code] = ent
        both = [c for c, v in stock.items()
                if v["chg_pp"] is not None
                and _is_mainboard(c, v.get("n", ""))]
        add = [{"c": c, "n": stock[c]["n"], "ratio": stock[c]["ratio"],
                "prev_ratio": stock[c]["prev_ratio"],
                "chg_pp": stock[c]["chg_pp"],
                "shares_wan": stock[c]["shares_wan"]}
               for c in sorted(both, key=lambda c: -stock[c]["chg_pp"])[:20]]
        newin = [{"c": c, "n": stock[c]["n"], "ratio": stock[c]["ratio"],
                  "shares_wan": stock[c]["shares_wan"],
                  "mcap_yi": stock[c]["mcap_yi"]}
                 for c in sorted((c for c, v in stock.items()
                                  if v["new_in"]
                                  and _is_mainboard(c, v.get("n", ""))),
                                 key=lambda c: -(stock[c]["ratio"] or 0))[:10]]
        board = {"q": q1.isoformat(),
                 "prev_q": q2.isoformat() if q2 else "",
                 "add": add, "new": newin}
        for v in stock.values():
            v.pop("n", None)
        return stock, board, _meta(
            True, "东方财富数据中心（沪深港通持股）", len(stock),
            time.time() - t0,
            f"官方季度口径：2024-08 起北向个股持股仅季度披露，本表为"
            f"最近两个季度末快照（{q1.isoformat()} 对比 "
            f"{q2.isoformat() if q2 else '无上季'}）；占比为占 A 股"
            f"总股本比例；不使用任何日频估算冒充季度口径；"
            "市场榜为主板非 ST 口径（剔科创/创业/ST，ETF 不入个股榜）")
    except Exception as e:  # noqa: BLE001
        return {}, {}, _meta(False, "东方财富数据中心（沪深港通持股）",
                             0, time.time() - t0,
                             f"抓取失败：{str(e)[:80]}")


# ---------------------------------------------------------------- 调研
def fetch_survey(today: date) -> tuple[dict, list, dict]:
    """近 90 天机构调研（东财数据中心统计口径）：个股聚合 + 热度榜。

    个股：{count 调研次数, orgs 接待机构家数合计, last 最近调研日,
    recent: [{d, orgs, mode 接待方式}]}。热度榜按 orgs 降序 Top 20。
    """
    t0 = time.time()
    try:
        import akshare as ak

        df = ak.stock_jgdy_tj_em(
            date=(today - timedelta(days=90)).strftime("%Y%m%d"))
        if df is None or not len(df):
            return {}, [], _meta(False, "东方财富数据中心（机构调研）", 0,
                                 time.time() - t0, "接口返回空")
        stock: dict[str, dict] = {}
        names: dict[str, str] = {}
        for _, r in df.iterrows():
            code = str(r.get("代码", "")).zfill(6)
            orgs = int(_f(r.get("接待机构数量")) or 0)
            d = _dstr(r.get("接待日期"))
            ent = stock.setdefault(code, {"count": 0, "orgs": 0,
                                          "last": "", "recent": []})
            ent["count"] += 1
            ent["orgs"] += orgs
            if d > ent["last"]:
                ent["last"] = d
            ent["recent"].append({"d": d, "orgs": orgs,
                                  "mode": str(r.get("接待方式", ""))[:26]})
            names[code] = str(r.get("名称", ""))
        for ent in stock.values():
            ent["recent"].sort(key=lambda x: x["d"], reverse=True)
            del ent["recent"][5:]
        hot = sorted(stock.items(), key=lambda kv: -kv[1]["orgs"])[:20]
        hot_rows = [{"c": c, "n": names.get(c, ""), "orgs": v["orgs"],
                     "count": v["count"], "last": v["last"]}
                    for c, v in hot]
        return stock, hot_rows, _meta(
            True, "东方财富数据中心（机构调研统计）", int(len(df)),
            time.time() - t0, "近 90 天；orgs = 期间接待机构家数合计")
    except Exception as e:  # noqa: BLE001
        return {}, [], _meta(False, "东方财富数据中心（机构调研）", 0,
                             time.time() - t0, f"抓取失败：{str(e)[:80]}")


# ---------------------------------------------------------------- 盈利预测
def fetch_forecast() -> tuple[dict, dict]:
    """机构一致预期（东财盈利预测全市场）：{code: 条目}。

    条目：{orgs 研报覆盖机构数, ratings [买入,增持,中性,减持,卖出],
    eps: [{y 年度, v 预测每股收益}]}。页面必须标注「机构预测，非公司
    承诺」。预测净利润字段上游口径未核实（与公开一致预期对不上），
    本轮不采用、不展示（见 ROUND7 报告）。
    """
    t0 = time.time()
    try:
        import akshare as ak

        df = ak.stock_profit_forecast_em()
        if df is None or not len(df):
            return {}, _meta(False, "东方财富（盈利预测）", 0,
                             time.time() - t0, "接口返回空")
        eps_cols = [c for c in df.columns if "预测每股收益" in str(c)]
        rate_cols = [c for c in df.columns if "机构投资评级" in str(c)]
        stock: dict[str, dict] = {}
        for _, r in df.iterrows():
            code = str(r.get("代码", "")).zfill(6)
            eps = []
            for c in eps_cols:
                v = _f(r.get(c))
                if v is not None:
                    eps.append({"y": str(c)[:4], "v": _r2(v)})
            ratings = [int(_f(r.get(c)) or 0) for c in rate_cols[:5]]
            stock[code] = {"orgs": int(_f(r.get("研报数")) or 0),
                           "ratings": ratings, "eps": eps}
        return stock, _meta(True, "东方财富（盈利预测）", len(stock),
                            time.time() - t0,
                            "机构一致预期 EPS 与近六个月评级分布；"
                            "预测净利润字段口径未核实，未采用")
    except Exception as e:  # noqa: BLE001
        return {}, _meta(False, "东方财富（盈利预测）", 0,
                         time.time() - t0, f"抓取失败：{str(e)[:80]}")


# ---------------------------------------------------------------- 两融
def _recent_days(today: date, n: int) -> list[str]:
    return [(today - timedelta(days=i)).strftime("%Y%m%d")
            for i in range(0, n)]


def fetch_margin(today: date) -> tuple[dict, dict, dict]:
    """融资融券（交易所官方）：个股最新日 + 全市场近 20 日趋势。

    个股：{d, rz_yi 融资余额(亿), rq_yi 融券余额(亿，深/北有、沪无则
    None), rq_vol_wan 融券余量(万股，沪), src}。趋势：[{d, rz_yi 沪深京
    融资余额合计(亿), total_yi 融资融券余额合计(亿)}] 最近 20 个有数日。
    T+1 口径：从昨日往前找最近有数据的交易日。
    """
    t0 = time.time()
    import akshare as ak
    from concurrent.futures import ThreadPoolExecutor

    days = _recent_days(today - timedelta(days=1), 10)

    # —— 个股明细（最新有数日，三市并发） ——
    def detail(fn, d):
        try:
            df = fn(date=d)
            return df if df is not None and len(df) else None
        except Exception:  # noqa: BLE001
            return None

    stock: dict[str, dict] = {}
    used_day = ""
    fns = [("sse", ak.stock_margin_detail_sse),
           ("szse", ak.stock_margin_detail_szse),
           ("bse", ak.stock_margin_detail_bse)]
    for d in days:
        got = {}
        with ThreadPoolExecutor(max_workers=3) as ex:
            futs = {ex.submit(detail, fn, d): tag for tag, fn in fns}
            res = {tag: fut.result() for fut, tag in futs.items()}
        for tag, df in res.items():
            if df is not None:
                got[tag] = df
        if len(got) >= 2:  # 沪深至少一市有数即采用（北交所可缺）
            used_day = d
            for tag, df in got.items():
                for _, r in df.iterrows():
                    if tag == "sse":
                        code = str(r.get("标的证券代码", "")).zfill(6)
                        rz = _f(r.get("融资余额"))
                        stock[code] = {
                            "d": _dstr(r.get("信用交易日期"))
                                 or f"{d[:4]}-{d[4:6]}-{d[6:]}",
                            "rz_yi": _r2(rz / 1e8) if rz else None,
                            "rq_yi": None,
                            "rq_vol_wan": _r2((_f(r.get("融券余量")) or 0) / 1e4),
                            "src": "上交所"}
                    elif tag == "szse":
                        code = str(r.get("证券代码", "")).zfill(6)
                        rz, rq = _f(r.get("融资余额")), _f(r.get("融券余额"))
                        stock[code] = {
                            "d": f"{d[:4]}-{d[4:6]}-{d[6:]}",
                            "rz_yi": _r2(rz / 1e8) if rz else None,
                            "rq_yi": _r2(rq / 1e8) if rq else None,
                            "rq_vol_wan": _r2((_f(r.get("融券余量")) or 0) / 1e4),
                            "src": "深交所"}
                    else:  # bse：金额单位万元
                        code = str(r.get("证券代码", "")).zfill(6)
                        rz, rq = _f(r.get("融资余额")), _f(r.get("融券余额"))
                        stock[code] = {
                            "d": f"{d[:4]}-{d[4:6]}-{d[6:]}",
                            "rz_yi": _r2(rz / 1e4) if rz else None,
                            "rq_yi": _r2(rq / 1e4) if rq else None,
                            "rq_vol_wan": _r2(_f(r.get("融券余量"))),
                            "src": "北交所"}
            break

    # —— 市场趋势：沪市区间一次 + 深/北逐日（近 28 天，并发） ——
    trend_map: dict[str, dict] = {}

    def add_trend(d: str, rz_yi: float | None, total_yi: float | None):
        if rz_yi is None:
            return
        ent = trend_map.setdefault(d, {"d": d, "rz_yi": 0.0,
                                       "total_yi": 0.0})
        ent["rz_yi"] += rz_yi
        ent["total_yi"] += total_yi or rz_yi

    sse_days: set[str] = set()
    try:
        df = ak.stock_margin_sse(
            start_date=(today - timedelta(days=40)).strftime("%Y%m%d"),
            end_date=(today - timedelta(days=1)).strftime("%Y%m%d"))
        for _, r in (df.iterrows() if df is not None else []):
            d = str(r.get("信用交易日期", ""))
            dk = f"{d[:4]}-{d[4:6]}-{d[6:]}"
            sse_days.add(dk)
            rz, tt = _f(r.get("融资余额")), _f(r.get("融资融券余额"))
            add_trend(dk, rz / 1e8 if rz else None,
                      tt / 1e8 if tt else None)
    except Exception:  # noqa: BLE001
        pass

    def day_sum(fn, d, scale: float):
        # 单位实测（2026-12-03 逐源核对）：沪市汇总=元、深市汇总=亿元
        # （与深市个股明细的元口径不同！）、北交所汇总=万元
        try:
            df = fn(date=d)
            if df is None or not len(df):
                return None
            r = df.iloc[0]
            rz = _f(r.get("融资余额"))
            tt = _f(r.get("融资融券余额"))
            return (f"{d[:4]}-{d[4:6]}-{d[6:]}",
                    rz / scale if rz else None,
                    tt / scale if tt else None)
        except Exception:  # noqa: BLE001
            return None

    days28 = _recent_days(today - timedelta(days=1), 28)
    with ThreadPoolExecutor(max_workers=10) as ex:
        jobs = [(ak.stock_margin_szse, d, 1.0) for d in days28]
        jobs += [(ak.stock_margin_bse, d, 1e4) for d in days28]
        for out in ex.map(lambda j: day_sum(j[0], j[1], j[2]), jobs):
            # 只并入沪市权威交易日：深交所逐日接口对非交易日会回最近
            # 一日数据，按请求日期入键会把周末日期错记成交易日（实测
            # 2026-11-30 周日被记入深市 11-28 数据），故以沪市日历为准
            if out and (not sse_days or out[0] in sse_days):
                add_trend(out[0], out[1], out[2])
    series = sorted(trend_map.values(), key=lambda x: x["d"])[-20:]
    for s in series:
        s["rz_yi"] = _r2(s["rz_yi"])
        s["total_yi"] = _r2(s["total_yi"])
    ok = bool(stock) and bool(series)
    note = f"个股明细日 {used_day or '未取到'}；趋势为沪深京三市合计"
    return stock, {"series": series, "date": series[-1]["d"] if series else ""}, \
        _meta(ok, "交易所官方（两融）", len(stock), time.time() - t0, note)


# ---------------------------------------------------------------- 回购
def fetch_repurchase() -> tuple[dict, dict]:
    """公司回购（东财数据中心）：每股最新一条 {progress 实施进度,
    amt_hi_yi/amt_lo_yi 计划回购金额区间(亿), price 计划回购价格上限,
    start 回购起始日, ann 最新公告日, done_yi 已回购金额(亿)}。"""
    t0 = time.time()
    try:
        import akshare as ak

        df = ak.stock_repurchase_em()
        if df is None or not len(df):
            return {}, _meta(False, "东方财富数据中心（回购）", 0,
                             time.time() - t0, "接口返回空")
        df = df.copy()
        df["_ann"] = df["最新公告日期"].astype(str)
        df = df.sort_values("_ann", ascending=False)
        stock: dict[str, dict] = {}
        for _, r in df.iterrows():
            code = str(r.get("股票代码", "")).zfill(6)
            if code in stock:
                continue
            hi, lo = _f(r.get("计划回购金额区间-上限")), \
                _f(r.get("计划回购金额区间-下限"))
            done = _f(r.get("已回购金额"))
            stock[code] = {
                "progress": str(r.get("实施进度", ""))[:12],
                "amt_hi_yi": _r2(hi / 1e8) if hi else None,
                "amt_lo_yi": _r2(lo / 1e8) if lo else None,
                "price": _r2(_f(r.get("计划回购价格区间"))),
                "start": _dstr(r.get("回购起始时间")),
                "ann": _dstr(r.get("最新公告日期")),
                "done_yi": _r2(done / 1e8) if done else None,
            }
        return stock, _meta(True, "东方财富数据中心（回购）", len(stock),
                            time.time() - t0, "每股取最新公告一条")
    except Exception as e:  # noqa: BLE001
        return {}, _meta(False, "东方财富数据中心（回购）", 0,
                         time.time() - t0, f"抓取失败：{str(e)[:80]}")


# ---------------------------------------------------------------- 质押
def fetch_pledge(today: date) -> tuple[dict, list, dict]:
    """股权质押（东财数据中心，中登周度口径）：个股最新一期 + 高质押榜。

    个股：{ratio 质押比例(%), shares_wan 质押股数(万股), mcap_yi 质押
    市值(亿), pens 质押笔数, d 统计日期}。质押数据按周发布（统计日为
    周五），从最近周五起逐周回退最多 6 次找有数的一期。
    榜：质押比例降序 Top 30。
    """
    t0 = time.time()
    try:
        import akshare as ak

        # 最近一个周五（含今天若为周五）
        back = (today.weekday() - 4) % 7
        fri = today - timedelta(days=back)
        df = None
        used = ""
        for i in range(6):
            d = fri - timedelta(days=7 * i)
            try:
                cand = ak.stock_gpzy_pledge_ratio_em(
                    date=d.strftime("%Y%m%d"))
            except Exception:  # noqa: BLE001
                cand = None
            if cand is not None and len(cand):
                df, used = cand, d.isoformat()
                break
        if df is None:
            return {}, [], _meta(False, "东方财富数据中心（股权质押）", 0,
                                 time.time() - t0, "近 6 周均未取到")
        stock: dict[str, dict] = {}
        names: dict[str, str] = {}
        for _, r in df.iterrows():
            code = str(r.get("股票代码", "")).zfill(6)
            mv = _f(r.get("质押市值"))
            stock[code] = {
                "ratio": _r2(_f(r.get("质押比例"))),
                "shares_wan": _r2(_f(r.get("质押股数"))),
                "mcap_yi": _r2(mv / 1e4) if mv is not None else None,
                "pens": int(_f(r.get("质押笔数")) or 0),
                "d": _dstr(r.get("交易日期")) or used,
            }
            names[code] = str(r.get("股票简称", ""))
        board = sorted(stock.items(),
                       key=lambda kv: -(kv[1]["ratio"] or 0))[:30]
        rows = [{"c": c, "n": names.get(c, ""), "ratio": v["ratio"],
                 "shares_wan": v["shares_wan"], "pens": v["pens"]}
                for c, v in board]
        return stock, rows, _meta(
            True, "东方财富数据中心（股权质押，中登周度）", len(stock),
            time.time() - t0, f"统计期 {used}；质押股数源单位万股、"
            "质押市值源单位万元")
    except Exception as e:  # noqa: BLE001
        return {}, [], _meta(False, "东方财富数据中心（股权质押）", 0,
                             time.time() - t0, f"抓取失败：{str(e)[:80]}")


# ---------------------------------------------------------------- 概念
def fetch_concepts() -> tuple[dict, list, dict]:
    """概念板块及成分：东财口径主路（板块榜 + 成分反查个股所属概念）。

    主路：stock_board_concept_name_em（榜：涨跌幅/换手/家数/领涨）+
    stock_board_concept_cons_em 逐概念成分（并发）。主路整段失败降级
    同花顺：name_ths 列表 + 概念资金流（榜），成分缺失（标缺失）。
    个股所属概念每股 ≤15 个。
    """
    t0 = time.time()
    import akshare as ak
    from concurrent.futures import ThreadPoolExecutor

    try:
        df = ak.stock_board_concept_name_em()
        if df is None or not len(df):
            raise RuntimeError("东财概念列表返回空")
        board = []
        names = []
        for _, r in df.iterrows():
            nm = str(r.get("板块名称", ""))
            if not nm:
                continue
            names.append(nm)
            board.append({
                "name": nm, "chg": _r2(_f(r.get("涨跌幅"))),
                "turn": _r2(_f(r.get("换手率"))),
                "up": int(_f(r.get("上涨家数")) or 0),
                "down": int(_f(r.get("下跌家数")) or 0),
                "leader": str(r.get("领涨股票", "")),
                "leader_chg": _r2(_f(r.get("领涨股票-涨跌幅"))),
                "members": None,
            })

        def cons(nm):
            try:
                cdf = ak.stock_board_concept_cons_em(symbol=nm)
                if cdf is None or not len(cdf):
                    return nm, []
                return nm, [str(x).zfill(6) for x in cdf["代码"]]
            except Exception:  # noqa: BLE001
                return nm, []

        stock: dict[str, list] = {}
        done_n = 0
        with ThreadPoolExecutor(max_workers=12) as ex:
            for nm, codes in ex.map(cons, names):
                done_n += 1
                for b in board:
                    if b["name"] == nm:
                        b["members"] = len(codes) or None
                        break
                for c in codes:
                    lst = stock.setdefault(c, [])
                    if nm not in lst and len(lst) < 15:
                        lst.append(nm)
        got = sum(1 for b in board if b["members"])
        return stock, board, _meta(
            True, "东方财富（概念板块）", len(board), time.time() - t0,
            f"成分反查覆盖 {len(stock)} 只；成分取到 {got}/{len(board)} "
            "个概念（本机 push2 不可达时此路失败、走同花顺降级）")
    except Exception as e:  # noqa: BLE001
        em_err = str(e)[:60]
    # —— 降级：同花顺概念（列表 + 资金流榜；成分缺失） ——
    try:
        nm_df = ak.stock_board_concept_name_ths()
        names = [str(r["name"]) for _, r in nm_df.iterrows()] \
            if nm_df is not None else []
        flow = {}
        try:
            fdf = ak.stock_fund_flow_concept_ths(symbol="即时")
            if fdf is not None:
                for _, r in fdf.iterrows():
                    flow[str(r.get("行业", ""))] = {
                        "chg": _r2(_f(r.get("行业-涨跌幅"))),
                        "net_yi": _r2(_f(r.get("净额"))),
                    }
        except Exception:  # noqa: BLE001
            pass
        board = [{"name": nm, "chg": flow.get(nm, {}).get("chg"),
                  "net_yi": flow.get(nm, {}).get("net_yi"),
                  "turn": None, "up": None, "down": None,
                  "leader": "", "leader_chg": None, "members": None}
                 for nm in names]
        if not board:
            raise RuntimeError("同花顺概念列表返回空")
        return {}, board, _meta(
            True, "同花顺（概念板块，降级）", len(board), time.time() - t0,
            f"东财主路失败（{em_err}）后的降级：仅板块榜，成分股未取到"
            "（个股所属概念缺失）")
    except Exception as e2:  # noqa: BLE001
        return {}, [], _meta(False, "东方财富/同花顺（概念板块）", 0,
                             time.time() - t0,
                             f"主路失败：{em_err}；降级失败：{str(e2)[:60]}")


# ---------------------------------------------------------------- 宏观
_JIN10_SERIES = [
    ("nonfarm_payrolls", "美国非农就业人数"),
    ("usa_cpi", "美国 CPI"),
    ("usa_interest_rate_decision", "美联储利率决议"),
    ("eia_crude_oil", "EIA 原油库存"),
    ("initial_jobless", "美国初请失业金人数"),
]


def fetch_macro() -> tuple[list, dict]:
    """金十 CDN 历史序列：每序列最近 10 期公布值 vs 预测值 vs 前值。

    结构：{name 序列中文名, kinds [前值,今值,预测值]（含单位）,
    points: [{date, prev, now, fc}]}（字符串原值，页面原样展示）。
    """
    t0 = time.time()
    import json as _json

    out = []
    for key, label in _JIN10_SERIES:
        try:
            r = requests.get(
                f"https://cdn.jin10.com/dc/reports/dc_{key}_all.js",
                headers={"User-Agent": "Mozilla/5.0"}, timeout=20)
            txt = r.text
            j = _json.loads(txt[txt.index("{"):txt.rindex("}") + 1])
            lst = j.get("list") or []
            kinds = j.get("kinds") or ["前值", "今值", "预测值"]
            types = j.get("types") or [label]
            pts = []
            for it in lst[-10:]:
                datas = it.get("datas") or {}
                vals = next(iter(datas.values()), []) if datas else []
                vals = (list(vals) + ["", "", ""])[:3]
                pts.append({"date": str(it.get("date", "")),
                            "prev": vals[0], "now": vals[1], "fc": vals[2]})
            if pts:
                out.append({"name": types[0], "kinds": kinds,
                            "points": pts})
        except Exception:  # noqa: BLE001
            continue
    ok = len(out) >= 3
    return out, _meta(ok, "金十数据 CDN（历史序列）", len(out),
                      time.time() - t0,
                      "公布值/预测值/前值为金十历史序列原值，非本站计算")


# ---------------------------------------------------------------- 打板梯队
def _fmt_fbt(v) -> str:
    """push2ex fbt/lbt 整数（如 92500）→ HH:MM:SS。"""
    try:
        s = str(int(v)).zfill(6)
        return f"{s[:2]}:{s[2:4]}:{s[4:6]}"
    except Exception:  # noqa: BLE001
        return ""


def _zt_ecology(used: str, zt_rows: list, first: int,
                groups: dict) -> dict:
    """连板生态细口径（与梯队同源：东财 push2ex 四池，收盘口径）。

    - 分层晋级率：昨日涨停池（prev 池，ylbc=昨日连板数）中各层今日
      达到「昨层数+1 板及以上」的比例（层 1/2/3/4+）；
    - 赚钱效应：昨日涨停股今日红盘率与平均涨幅；
    - 断板反馈：昨日 ≥2 板、今日未涨停个股的今日平均涨幅与家数；
    - 炸板率 5 日：近 5 个交易日逐日 炸板/(涨停+炸板)；
    - 空间板分位：今日最高连板在近 20 个交易日最高连板样本中的分位；
    - 梯队断层：2 板到最高板之间缺失的层数。
    任一子项取不到只在 missing 里登记，不影响其余子项。
    """
    from app.sentiment import _fetch_pool

    eco: dict = {"date": used, "missing": []}
    used_d = date.fromisoformat(used)
    today_map = {r["code"]: r for r in zt_rows}
    # ---- 昨日池：分层晋级 / 红盘率 / 断板反馈 ----
    try:
        prev_rows, _tc = _fetch_pool("prev", used_d.strftime("%Y%m%d"))
    except Exception:  # noqa: BLE001
        prev_rows = []
    if prev_rows:
        tiers = []
        for k, label in ((1, "1板"), (2, "2板"), (3, "3板"), (4, "4板+")):
            grp = [r for r in prev_rows
                   if (r["ylbc"] >= 4 if k == 4 else r["ylbc"] == k)]
            prom = [r for r in grp
                    if r["code"] in today_map
                    and today_map[r["code"]]["lbc"] >= k + 1]
            tiers.append({"from": label, "n": len(grp),
                          "promoted": len(prom),
                          "rate": _r2(len(prom) / len(grp) * 100)
                          if grp else None})
        eco["promote_tiers"] = tiers
        chgs = [r["chg"] for r in prev_rows]
        eco["prev_n"] = len(prev_rows)
        eco["red_rate"] = _r2(sum(1 for x in chgs if x > 0)
                              / len(chgs) * 100) if chgs else None
        eco["prev_avg_chg"] = _r2(sum(chgs) / len(chgs)) if chgs else None
        broken = [r for r in prev_rows
                  if r["ylbc"] >= 2 and r["code"] not in today_map]
        eco["broken"] = {"n": len(broken),
                         "avg_chg": _r2(sum(r["chg"] for r in broken)
                                        / len(broken)) if broken else None}
    else:
        eco["missing"].append("昨日涨停池未取到（晋级率/红盘率/断板反馈缺失）")
    # ---- 近 20 交易日最高板序列 + 近 5 日炸板率 ----
    heights: list[int] = []
    zb_rates: list[dict] = []
    d = used_d
    scanned = 0
    while len(heights) < 20 and scanned < 40:
        ds = d.strftime("%Y%m%d")
        if d == used_d:
            rows_d = zt_rows
        else:
            rows_d, _tc2 = _fetch_pool("zt", ds)
        if rows_d:
            heights.append(max(int(r.get("lbc") or 1) for r in rows_d))
            if len(zb_rates) < 5:
                zb_rows, zb_tc = _fetch_pool("zb", ds)
                zt_tc = len(rows_d)
                zb_n = zb_tc if zb_tc is not None else len(zb_rows)
                if zb_n is not None and (zt_tc + zb_n) > 0:
                    zb_rates.append({
                        "d": d.isoformat(),
                        "rate": _r2(zb_n / (zt_tc + zb_n) * 100)})
        d -= timedelta(days=1)
        scanned += 1
    if heights:
        cur_h = heights[0]
        eco["max_lbc"] = cur_h
        eco["max_lbc_pct"] = _r2(sum(1 for h in heights if h <= cur_h)
                                 / len(heights) * 100)
        eco["height_sample"] = len(heights)
    else:
        eco["missing"].append("近 20 交易日最高板序列未取到（空间板分位缺失）")
    if zb_rates:
        eco["zb_rates"] = zb_rates
        eco["zb_rate_5d_avg"] = _r2(sum(x["rate"] for x in zb_rates)
                                    / len(zb_rates))
    else:
        eco["missing"].append("炸板池未取到（炸板率 5 日缺失）")
    # ---- 梯队断层 ----
    if heights:
        present = set(groups.keys())
        if first > 0:
            present.add(1)
        eco["gaps"] = [k for k in range(2, heights[0]) if k not in present]
    eco["note"] = ("晋级率=昨 k 板今日达到 k+1 板及以上的比例；断板"
                   "反馈=昨 ≥2 板今日未涨停股的今日平均涨幅；炸板率="
                   "炸板/(涨停+炸板)；空间板分位=今日最高板在近 "
                   f"{eco.get('height_sample', 20)} 个交易日最高板中的分位")
    return eco


def fetch_zt_ladder(today: date) -> tuple[dict, dict]:
    """连板梯队完整版（东财 push2ex 涨停池原始字段，日构建收盘口径）。

    {date, total 涨停总数, first 首板数, ladder: [{lbc 连板数,
    stocks: [{c, n, fbt 首封, lbt 末封, zbc 炸板次, fund_yi 封单额(亿),
    hs 换手%, ind 行业, zt_stat 近N日涨停统计, reason 涨停原因}]}],
    reason_note}。涨停原因由 build_refdata 调 fetch_zt_reasons
    （zzshare）按日期合并进来；合并失败时 reason_note 如实标缺失。
    """
    t0 = time.time()
    try:
        from app.sentiment import _fetch_pool

        rows, used = [], ""
        for i in range(0, 8):
            d = today - timedelta(days=i)
            r, tc = _fetch_pool("zt", d.strftime("%Y%m%d"))
            if r:
                rows, used = r, d.isoformat()
                break
        if not rows:
            return {}, _meta(False, "东方财富 push2ex（涨停池）", 0,
                             time.time() - t0, "近 8 天均未取到涨停池")
        groups: dict[int, list] = {}
        first = 0
        for r in rows:
            lbc = int(r.get("lbc") or 1)
            if lbc <= 1:
                first += 1
                continue
            tj = r.get("zttj") or {}
            zt_stat = ""
            if isinstance(tj, dict) and tj.get("days") and tj.get("ct"):
                zt_stat = f"{tj['days']}天{tj['ct']}板"
            groups.setdefault(lbc, []).append({
                "c": r["code"], "n": r["name"],
                "fbt": _fmt_fbt(r.get("fbt")), "lbt": _fmt_fbt(r.get("lbt")),
                "zbc": int(r.get("zbc") or 0),
                "fund_yi": _r2((r.get("fund") or 0) / 1e8),
                "hs": _r2(r.get("hs")), "ind": r.get("industry", ""),
                "zt_stat": zt_stat,
            })
        ladder = [{"lbc": k, "stocks": sorted(
            v, key=lambda x: x["fbt"] or "99")} for k, v in
            sorted(groups.items(), key=lambda kv: -kv[0])]
        out = {"date": used, "total": len(rows), "first": first,
               "ladder": ladder,
               "reason_note": "涨停原因：zzshare 未取到，缺失"}
        # 连板生态细口径（与梯队同源同页，不另起一套）：失败只丢细
        # 口径本身，梯队照常返回；缺的子项在 ecology.missing 里标明。
        try:
            out["ecology"] = _zt_ecology(used, rows, first, groups)
        except Exception as e:  # noqa: BLE001
            out["ecology"] = {"missing": [f"细口径计算失败：{str(e)[:60]}"]}
        return out, _meta(True, "东方财富 push2ex（涨停池）", len(rows),
                          time.time() - t0, f"数据日 {used}，收盘口径")
    except Exception as e:  # noqa: BLE001
        return {}, _meta(False, "东方财富 push2ex（涨停池）", 0,
                         time.time() - t0, f"抓取失败：{str(e)[:80]}")


# ---------------------------------------------------------------- 热度
def fetch_hot() -> tuple[list, dict]:
    """个股热度榜（东方财富人气榜，emappdata 直连）：Top 100。

    行：{rk 当前排名, c 6 位代码, rc 排名变化（正=上升）, his 历史
    最高排名}。名称由前端用站内名单补（byPlain），补不到显示代码。
    （AKShare 封装 stock_hot_rank_em 同源但本机返回非 JSON，直连
    POST 已实测取到真实数据，故走直连。）
    """
    t0 = time.time()
    try:
        r = requests.post(
            "https://emappdata.eastmoney.com/stockrank/getAllCurrentList",
            json={"appId": "appId01",
                  "globalId": "786e4c21-70dc-435a-93bb-38",
                  "marketType": "", "pageNo": 1, "pageSize": 100},
            headers=_EM_H, timeout=20)
        data = (r.json() or {}).get("data") or []
        rows = []
        for x in data:
            sc = str(x.get("sc", ""))
            rows.append({"rk": int(x.get("rk") or 0), "c": sc[2:],
                         "rc": int(x.get("rc") or 0),
                         "his": int(x.get("hisRc") or 0)})
        if not rows:
            raise RuntimeError("返回空")
        return rows, _meta(True, "东方财富人气榜", len(rows),
                           time.time() - t0, "构建时快照，盘中以原站为准")
    except Exception as e:  # noqa: BLE001
        return [], _meta(False, "东方财富人气榜", 0, time.time() - t0,
                         f"抓取失败：{str(e)[:80]}")


# ---------------------------------------------------------------- 涨停原因
def fetch_zt_reasons(date_str: str) -> tuple[dict, dict]:
    """涨停原因（zzshare 涨停复盘 review_uplimit_reason，盘后归因）。

    一次调用返回按板块分组的当日全部涨停股及各自原因，归一化为
    {code6: reason}。zzshare 是第三方托管 API（非直连东财），其服务
    可用性不由本站控制：失败整类标缺失，不用别的数据冒充。只用它补
    涨停原因——其龙虎榜端点服务端 500，龙虎榜维持现有东财路线。
    """
    t0 = time.time()
    try:
        import zzshare

        groups = zzshare.review_uplimit_reason(date1=date_str)
        if groups is not None and hasattr(groups, "to_dict"):
            groups = groups.to_dict("records")
        out: dict[str, str] = {}
        for g in groups or []:
            if not isinstance(g, dict):
                continue
            for s in g.get("stocks") or []:
                if not isinstance(s, dict):
                    continue
                code = str(s.get("stock_code", "")).zfill(6)
                reason = str(s.get("reason", "")).strip()
                if code and reason and code not in out:
                    out[code] = reason[:200]
        if not out:
            raise RuntimeError("返回空")
        return out, _meta(True, "zzshare（涨停复盘归因）", len(out),
                          time.time() - t0,
                          "盘后口径；第三方托管服务，龙虎榜不用此源")
    except Exception as e:  # noqa: BLE001
        return {}, _meta(False, "zzshare（涨停复盘归因）", 0,
                         time.time() - t0, f"未取到：{str(e)[:80]}")


# ---------------------------------------------------------------- 业绩预告
def _notice_periods(today: date) -> list[date]:
    """候选报告期：公告窗口 [期末-80天, 期末+31天] 与 [今-40天, 今+31天]
    有交集的季末，最多 3 个（按与今天的距离取近）。"""
    ends = []
    for y in (today.year - 1, today.year, today.year + 1):
        for md in ("0331", "0630", "0930", "1231"):
            ends.append(date(y, int(md[:2]), int(md[2:])))
    lo, hi = today - timedelta(days=40), today + timedelta(days=31)
    sel = [e for e in ends
           if e - timedelta(days=80) <= hi and e + timedelta(days=31) >= lo]
    sel.sort(key=lambda e: abs((e - today).days))
    return sel[:3]


def fetch_notice(today: date) -> tuple[dict, list, dict, dict]:
    """业绩预告（东财 AKShare stock_yjyg_em，公司披露口径）。

    个股：每股取「归母净利润」指标最新一条 {d 公告日期, period 报告期,
    type 预告类型, chg 业绩变动幅度中值(%), np_yi 预测净利润中值(亿),
    brief 业绩变动原文摘录, reason 变动原因}。现行 AKShare 口径为单值
    （预测数值=区间中值，元；业绩变动幅度=中值%），区间原文在 brief。
    市场层 upcoming：公告日期 ≥ 今天的个股清单（供到期分格），按日升序。
    """
    t0 = time.time()
    try:
        import akshare as ak

        stock: dict[str, dict] = {}
        for period in _notice_periods(today):
            try:
                df = ak.stock_yjyg_em(date=period.strftime("%Y%m%d"))
            except Exception:  # noqa: BLE001
                continue
            if df is None or not len(df):
                continue
            for _, r in df.iterrows():
                metric = str(r.get("预测指标", ""))
                if "净利润" not in metric:
                    continue
                code = str(r.get("股票代码", "")).zfill(6)
                d = _dstr(r.get("公告日期"))
                if not code or not d:
                    continue
                prev = stock.get(code)
                if prev and prev["d"] >= d and "归母" not in metric:
                    continue
                np_v = _f(r.get("预测数值"))
                stock[code] = {
                    "d": d, "period": period.isoformat(),
                    "type": str(r.get("预告类型", ""))[:10],
                    "chg": _r2(_f(r.get("业绩变动幅度"))),
                    "np_yi": _r2(np_v / 1e8) if np_v is not None else None,
                    "brief": str(r.get("业绩变动", ""))[:120],
                    "reason": str(r.get("业绩变动原因", ""))[:80],
                    "_n": str(r.get("股票简称", "")),
                }
        upcoming = [{"c": c, "n": v["_n"], "d": v["d"],
                     "type": v["type"], "chg": v["chg"]}
                    for c, v in stock.items() if v["d"] >= today.isoformat()]
        upcoming.sort(key=lambda x: x["d"])
        # 市场榜（主板非 ST，近 90 天已披露）：预增/预减按变动幅度中值排序
        lo = (today - timedelta(days=90)).isoformat()
        elig = [(c, v) for c, v in stock.items()
                if _is_mainboard(c, v.get("_n", ""))
                and v["chg"] is not None and lo <= v["d"] <= today.isoformat()]

        def nrow(cv):
            c, v = cv
            return {"c": c, "n": v["_n"], "d": v["d"], "period": v["period"],
                    "type": v["type"], "chg": v["chg"], "np_yi": v["np_yi"]}

        board = {
            "up": [nrow(x) for x in
                   sorted(elig, key=lambda x: -x[1]["chg"])[:20]],
            "down": [nrow(x) for x in
                     sorted(elig, key=lambda x: x[1]["chg"])[:20]],
            "n": len(elig),
        }
        for v in stock.values():
            v.pop("_n", None)
        if not stock:
            raise RuntimeError("候选报告期均返回空")
        return stock, upcoming, board, _meta(
            True, "东方财富（业绩预告）", len(stock), time.time() - t0,
            "公司披露口径；每股取归母净利润指标最新一条；变动幅度为"
            "区间中值；市场榜为主板非 ST 口径、近 90 天已披露"
            "（剔科创/创业/ST，ETF 不入个股榜）")
    except Exception as e:  # noqa: BLE001
        return {}, [], {}, _meta(False, "东方财富（业绩预告）", 0,
                                 time.time() - t0,
                                 f"抓取失败：{str(e)[:80]}")


# ---------------------------------------------------------------- 到期分格
def _expiry_buckets(today: date, unlock_stock: dict,
                    notice_upcoming: list) -> dict:
    """解禁 + 业绩预告统一到期分格（互斥区间，仿羊毛站分格口径）：
    今日 [0,0] / 明日 [1,1] / 3 天内 [2,3] / 本周内 [4,7]（天）。
    解禁按实际解禁日、业绩预告按公告披露日入格；每格每类最多列 30 条，
    总数另计（前端可截断展示）。"""
    spans = [("today", "今日到期", 0, 0), ("tomorrow", "明日到期", 1, 1),
             ("d3", "3 天内到期", 2, 3), ("week", "本周内到期", 4, 7)]
    t0s = today.isoformat()
    unlock_ev: list[dict] = []
    for code, items in (unlock_stock or {}).items():
        for it in items:
            dd = (date.fromisoformat(it["d"]) - today).days \
                if it.get("d") else -1
            if 0 <= dd <= 7:
                unlock_ev.append({"c": code, "n": it.get("n", ""),
                                  "d": it["d"], "dd": dd,
                                  "mcap_yi": it.get("mcap_yi"),
                                  "ratio": it.get("ratio"),
                                  "big": it.get("big", False)})
    notice_ev: list[dict] = []
    for v in notice_upcoming or []:
        dd = (date.fromisoformat(v["d"]) - today).days if v.get("d") else -1
        if 0 <= dd <= 7:
            notice_ev.append({**v, "dd": dd})
    buckets = []
    for key, label, lo, hi in spans:
        us = sorted([e for e in unlock_ev if lo <= e["dd"] <= hi],
                    key=lambda x: (x["d"], -(x["mcap_yi"] or 0)))
        ns = sorted([e for e in notice_ev if lo <= e["dd"] <= hi],
                    key=lambda x: x["d"])
        buckets.append({"key": key, "label": label,
                        "unlock": us[:30], "unlock_n": len(us),
                        "notice": ns[:30], "notice_n": len(ns)})
    return {"buckets": buckets, "from": t0s,
            "note": "解禁按实际解禁日、业绩预告按公告披露日分格；"
                    "区间互斥（今日/明日/第2–3天/第4–7天）"}


# ---------------------------------------------------------------- 组装
def _guard(src: str, fn, *defaults):
    """组装层逐类隔离：单个抓取在函数外抛错（如顶部 import 失败）时，
    只把该类标缺失，不拖累整轮 refdata。defaults 为该类除 meta 外的
    空返回值，meta 由本函数按失败生成并垫在最后一位。"""
    try:
        return fn()
    except Exception as e:  # noqa: BLE001
        return defaults + (_meta(False, src, 0, 0.0,
                                 f"抓取异常（组装层已隔离）：{str(e)[:80]}"),)


def build_refdata(today: date | None = None) -> dict:
    """主进程预热：全部市场级参考数据一次拉齐（逐类兜底，互不拖累）。

    返回 {"generated_at", "stock": {code6: {...}}, "market": {...},
    "meta": {类名: {...}}}；build_site 落文件缓存供 worker 查表，并把
    market+meta 写站点根 refdata.json。
    """
    today = today or datetime.now().date()
    stock: dict[str, dict] = {}
    market: dict = {}
    meta: dict = {}

    def slot(code: str) -> dict:
        return stock.setdefault(code, {})

    unlock, unlock_cal, meta["unlock"] = _guard(
        "东方财富数据中心（解禁明细）", lambda: fetch_unlock(today), {}, [])
    for c, v in unlock.items():
        slot(c)["unlock"] = v
    market["unlock_calendar"] = unlock_cal

    holdchg, meta["holdchg"] = _guard(
        "东方财富数据中心（高管持股变动明细）",
        lambda: fetch_holdchg(today), {})
    for c, v in holdchg.items():
        slot(c)["holdchg"] = v

    holders, holders_board, meta["holders"] = _guard(
        "东方财富数据中心（股东户数）", lambda: fetch_holders(today), {}, {})
    for c, v in holders.items():
        slot(c)["holders"] = v
    market["holders_board"] = holders_board

    north, north_board, meta["north"] = _guard(
        "东方财富数据中心（沪深港通持股）", lambda: fetch_north(today), {}, {})
    for c, v in north.items():
        slot(c)["north"] = v
    market["north_board"] = north_board

    survey, survey_hot, meta["survey"] = _guard(
        "东方财富数据中心（机构调研）", lambda: fetch_survey(today), {}, [])
    for c, v in survey.items():
        slot(c)["survey"] = v
    market["survey_hot"] = survey_hot

    forecast, meta["forecast"] = _guard(
        "东方财富（盈利预测）", fetch_forecast, {})
    for c, v in forecast.items():
        slot(c)["forecast"] = v

    notice, notice_upcoming, notice_board, meta["notice"] = _guard(
        "东方财富（业绩预告）", lambda: fetch_notice(today), {}, [], {})
    for c, v in notice.items():
        slot(c)["notice"] = v
    market["notice_board"] = notice_board

    margin, margin_mkt, meta["margin"] = _guard(
        "交易所官方（两融）", lambda: fetch_margin(today), {}, {})
    for c, v in margin.items():
        slot(c)["margin"] = v
    market["margin"] = margin_mkt

    repurchase, meta["repurchase"] = _guard(
        "东方财富数据中心（回购）", fetch_repurchase, {})
    for c, v in repurchase.items():
        slot(c)["repurchase"] = v

    pledge, pledge_board, meta["pledge"] = _guard(
        "东方财富数据中心（股权质押）", lambda: fetch_pledge(today), {}, [])
    for c, v in pledge.items():
        slot(c)["pledge"] = v
    market["pledge_board"] = pledge_board

    concepts, concept_board, meta["concepts"] = _guard(
        "东方财富/同花顺（概念板块）", fetch_concepts, {}, [])
    for c, v in concepts.items():
        slot(c)["concepts"] = v
    market["concept_board"] = concept_board

    macro, meta["macro"] = _guard("金十数据 CDN（历史序列）", fetch_macro, [])
    market["macro"] = macro

    zt, meta["zt_ladder"] = _guard(
        "东方财富 push2ex（涨停池）", lambda: fetch_zt_ladder(today), {})
    # 涨停原因（zzshare 盘后归因）按梯队数据日合并进梯队个股
    if zt.get("date"):
        reasons, meta["zt_reason"] = _guard(
            "zzshare（涨停复盘归因）",
            lambda: fetch_zt_reasons(zt["date"]), {})
        if reasons:
            hit = 0
            for g in zt.get("ladder", []):
                for x in g["stocks"]:
                    if x["c"] in reasons:
                        x["reason"] = reasons[x["c"]]
                        hit += 1
            zt["reason_note"] = "涨停原因：zzshare 涨停复盘归因（盘后）"
            market["zt_reasons"] = {"date": zt["date"], "map": reasons}
            meta["zt_reason"] = {**meta["zt_reason"],
                                 "note": f"已合并进梯队 {hit} 只；"
                                         "全量原因见 zt_reasons"}
    market["zt_ladder"] = zt

    hot, meta["hot"] = _guard("东方财富人气榜", fetch_hot, [])
    market["hot_board"] = hot

    # 到期分格：解禁 + 业绩预告统一分格（今日/明日/3天内/本周内）
    market["expiry"] = _expiry_buckets(today, unlock, notice_upcoming)

    meta["golden"] = _meta(
        False, "券商金股（东财/同花顺）", 0, 0.0,
        "未找到免费稳定源：AKShare 现行版已无券商金股接口，东财数据"
        "中心报表名多轮试探未命中 → 本轮标缺失，不编造名单")

    return {"generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "stock": stock, "market": market, "meta": meta}


_REF_CACHE: dict | None = None


def stock_ref(symbol: str) -> dict | None:
    """worker 查表：读主进程预热的 refdata_v1 缓存，组装该股 ref 段。

    symbol 为带前缀代码（sh600519）。缓存缺失/该股无任何参考数据 →
    返回 {"available": False}（前端整段标缺失）；有数据返回各小节
    （缺的小节不出现键，前端逐节标暂无数据）。
    """
    global _REF_CACHE
    if _REF_CACHE is None:
        try:
            from app import data as data_mod

            _REF_CACHE = data_mod.json_cache_get(CACHE_KEY, CACHE_TTL) or {}
        except Exception:  # noqa: BLE001
            _REF_CACHE = {}
    ent = (_REF_CACHE.get("stock") or {}).get(symbol[2:])
    if not ent:
        return {"available": False}
    out = {"available": True}
    out.update(ent)
    # 各小节来源字符串（前端逐节标注口径用，体积可忽略）
    meta = _REF_CACHE.get("meta") or {}
    out["_srcs"] = {k: (meta.get(k) or {}).get("src", "")
                    for k in ("unlock", "holdchg", "holders", "north",
                              "survey", "forecast",
                              "notice", "margin", "repurchase", "pledge",
                              "concepts")}
    return out
