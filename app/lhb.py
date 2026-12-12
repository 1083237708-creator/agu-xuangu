"""龙虎榜（v3 新增）：近 5 个交易日上榜记录 + 最近一日买卖席位 + 游资标签。

数据源：东财数据中心 datacenter-web（与 push2 主域不同子域，本机实测可用；
a-stock-data 技能 3.5 节同款路线）。全市场按日期窗口一次拉取
RPT_DAILYBILLBOARD_DETAILSNEW（分页），按代码归组；席位只对有上榜记录的
股票拉最近一个上榜日的买/卖明细（RPT_BILLBOARD_DAILYDETAILSBUY/SELL），
控制请求量。任一环节失败 → source_ok=False 并注明缺失，绝不编造。

席位标签：UZI-Skill lhb-analyzer 的 22 位游资席位百科
（~/workspace/custom-skills/UZI-Skill/skills/lhb-analyzer/references/
seat-encyclopedia.md）提炼的营业部关键词匹配表（下方 SEAT_TAGS）：每条 =
(标签名, 风格, [关键词组...])，关键词组内全部子串都出现在营业部全名中才
算命中（一组命中即贴标签）。机构专用席位（OPERATEDEPT_CODE="0" 或名称
为「机构专用」）单独标「机构」并汇总机构净额。
"""
from __future__ import annotations

import time
from datetime import date, timedelta

import requests

_DC_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
_H = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"}
_THROTTLE = 0.35  # 席位明细请求间隔（秒），避免触发东财风控
SEAT_FETCH_CAP = 500  # 席位明细最多拉多少只有记录的股票（超出按净额绝对值优先）

# (标签, 风格, [关键词组])；关键词组 = 需同时出现的子串列表
SEAT_TAGS: list[tuple[str, str, list[list[str]]]] = [
    ("章盟主", "大资金趋势波段·格局锁仓", [["江苏路"], ["彩虹北路"], ["杭州延安路"]]),
    ("孙哥", "板块引导·波段锁仓", [["溧阳路"], ["古北路"]]),
    ("赵老哥", "打板·二板定龙头", [["绍兴", "解放北路"], ["北京阜成路"]]),
    ("佛山无影脚", "一日游·次日砸盘倾向（反向指标）", [["绿景路"], ["季华六路"], ["佛山祖庙路"]]),
    ("炒股养家", "情绪揣摩·通道排板", [["红宝石路"], ["宛平南路"]]),
    ("陈小群", "龙头接力·反核按钮", [["大连黄河路"]]),
    ("呼家楼", "多席位协同·板块平铺扫货", [["凯滨路"], ["朝外大街"]]),
    ("方新侠", "大成交趋势票·格局锁仓", [["兴业证券", "陕西分公司"], ["西安朱雀大街"]]),
    ("作手新一", "龙头战法·连板与趋势兼做", [["南京太平南路"]]),
    ("小鳄鱼", "基本面辅助选股", [["大钟亭"], ["南京龙蟠中路"]]),
    ("交易猿", "大容量票锁仓·龙头加速", [["天津东丽"]]),
    ("毛老板", "AI主线大资金重仓", [["北京光华路"], ["乐山龙游路"]]),
    ("消闲派", "满仓满融极致进攻", [["华泰证券", "浙江分公司"]]),
    ("拉萨天团", "群狼一日游（反向指标）", [["东方财富", "拉萨"]]),
    ("成都帮", "底部黑马点火一日游", [["成都南一环路"]]),
    ("苏南帮", "多席位联动低价小盘", [["华泰证券", "无锡"], ["华泰证券", "镇江"]]),
    ("宁波桑田路", "连板接力专精", [["桑田路"]]),
    ("六一中路", "题材打板接力", [["六一中路"]]),
    ("流沙河", "低吸/接力", [["车公庄西路"], ["上海武定路"]]),
]


def seat_tag(name: str, dept_code: str = "") -> dict | None:
    """营业部全名 → 游资/机构标签 {tag, style}，无匹配返回 None。"""
    if str(dept_code) == "0" or name.strip() == "机构专用":
        return {"tag": "机构专用", "style": "机构席位"}
    for tag, style, groups in SEAT_TAGS:
        for g in groups:
            if all(k in name for k in g):
                return {"tag": tag, "style": style}
    return None


def _dc(report: str, filter_str: str, page_size: int = 500,
        sort_columns: str = "", sort_types: str = "-1", page: int = 1) -> dict:
    params = {"reportName": report, "columns": "ALL", "filter": filter_str,
              "pageNumber": str(page), "pageSize": str(page_size),
              "sortColumns": sort_columns, "sortTypes": sort_types,
              "source": "WEB", "client": "WEB"}
    r = requests.get(_DC_URL, params=params, headers=_H, timeout=25)
    d = r.json()
    if not d.get("success"):
        raise RuntimeError(f"datacenter 返回失败：{str(d.get('message'))[:80]}")
    return d.get("result") or {}


def _wan(x) -> float | None:
    try:
        return round(float(x) / 10000, 1) if x is not None else None
    except Exception:  # noqa: BLE001
        return None


def _fetch_seat_rows(code: str, day: str,
                     cache: dict | None = None) -> tuple[list, list]:
    """一只股票某上榜日的买/卖席位原始行（同股同日多条上榜记录时每条记录
    各 5 行，靠 TRADE_ID 区分）。cache 以 (code, day) 为键，详情小节与整版
    榜单共用，避免重复请求。"""
    key = (code, day)
    if cache is not None and key in cache:
        return cache[key]
    out = []
    for rep, sc in (("RPT_BILLBOARD_DAILYDETAILSBUY", "BUY"),
                    ("RPT_BILLBOARD_DAILYDETAILSSELL", "SELL")):
        res = _dc(rep, f"(TRADE_DATE='{day}')(SECURITY_CODE=\"{code}\")",
                  page_size=50, sort_columns=sc)
        out.append(res.get("data") or [])
        time.sleep(_THROTTLE)
    rows = (out[0], out[1])
    if cache is not None:
        cache[key] = rows
    return rows


def _record_seats(buy_rows: list, sell_rows: list, trade_id) -> tuple[dict, dict]:
    """从原始行里取某条上榜记录（TRADE_ID）的买卖各前五席位 + 机构汇总。"""
    tid = str(trade_id)

    def pick(rows, side_key):
        sel = [r for r in rows if str(r.get("TRADE_ID")) == tid][:5]
        lst = []
        inst = 0.0
        for row in sel:
            nm = str(row.get("OPERATEDEPT_NAME", ""))
            tg = seat_tag(nm, str(row.get("OPERATEDEPT_CODE", "")))
            lst.append({"name": nm, "buy_wan": _wan(row.get("BUY")),
                        "sell_wan": _wan(row.get("SELL")),
                        "net_wan": _wan(row.get("NET")),
                        "tag": tg["tag"] if tg else None,
                        "style": tg["style"] if tg else None})
            if tg and tg["tag"] == "机构专用":
                inst += _wan(row.get(side_key)) or 0
        return lst, inst

    buy, inst_buy = pick(buy_rows, "BUY")
    sell, inst_sell = pick(sell_rows, "SELL")
    institution = {"buy_wan": round(inst_buy, 1), "sell_wan": round(inst_sell, 1),
                   "net_wan": round(inst_buy - inst_sell, 1)}
    return {"buy": buy, "sell": sell}, institution


def _window_rows(days: int = 14) -> list[dict]:
    """近 days 个自然日全市场龙虎榜记录原始行（分页拉全）。"""
    today = date.today()
    start = today - timedelta(days=days)  # 14 自然日必含 ≥5 个交易日（长假除外）
    # 多字段稳定排序：只按日期排序东财分页会重复/漏行（2026-12-12
    # 工作台实测 1104 行仅 852 唯一），加代码+原因后全唯一。
    return _dc_all("RPT_DAILYBILLBOARD_DETAILSNEW",
                   f"(TRADE_DATE>='{start.isoformat()}')"
                   f"(TRADE_DATE<='{today.isoformat()}')",
                   sort_columns="TRADE_DATE,SECURITY_CODE,EXPLANATION",
                   sort_types="-1,1,1")


def _rec_from_row(r: dict) -> dict:
    return {"d": str(r.get("TRADE_DATE", ""))[:10],
            "tid": str(r.get("TRADE_ID", "")),
            "reason": str(r.get("EXPLANATION", "")),
            "net_wan": _wan(r.get("BILLBOARD_NET_AMT")),
            "deal_wan": _wan(r.get("BILLBOARD_DEAL_AMT")),
            "buy_wan": _wan(r.get("BILLBOARD_BUY_AMT")),
            "sell_wan": _wan(r.get("BILLBOARD_SELL_AMT")),
            "turnover": (round(float(r["TURNOVERRATE"]), 2)
                         if r.get("TURNOVERRATE") is not None else None),
            "chg": (round(float(r["CHANGE_RATE"]), 2)
                    if r.get("CHANGE_RATE") is not None else None),
            "seats": None, "institution": None}


def fetch_lhb(want: set[str], keep_dates: int = 5,
              seat_cache: dict | None = None) -> dict:
    """全市场近窗口龙虎榜 → 按 6 位代码归组（只保留 want 内的股票）。

    返回 {plain_code: {"records": [{d, tid, reason, net_wan, deal_wan,
                       buy_wan, sell_wan, turnover, chg, seats, institution}],
                       "latest_date": str},
          "__meta__": {"source_ok": bool, "dates": [...], "stocks": int,
                       "note": str}}
    seats/institution 只给最近一个上榜日的记录挂（按 TRADE_ID 对应）；
    拉取失败置 None（页面标缺失）。整体失败不抛异常，source_ok=False。
    """
    meta = {"source_ok": False, "dates": [], "stocks": 0, "note": ""}
    out: dict[str, dict] = {}
    try:
        rows = _window_rows()
        if not rows:
            meta["note"] = "龙虎榜窗口内无任何记录（数据源异常或长假）"
            return {"__meta__": meta}
        dates = sorted({str(r.get("TRADE_DATE", ""))[:10] for r in rows},
                       reverse=True)[:keep_dates]
        keep = set(dates)
        meta["dates"] = sorted(dates)
        for r in rows:
            d = str(r.get("TRADE_DATE", ""))[:10]
            code = str(r.get("SECURITY_CODE", "")).zfill(6)
            if d not in keep or code not in want:
                continue
            e = out.setdefault(code, {"records": [], "latest_date": d})
            e["records"].append(_rec_from_row(r))
            if d > e["latest_date"]:
                e["latest_date"] = d
        for e in out.values():
            e["records"].sort(key=lambda x: x["d"], reverse=True)
        meta["source_ok"] = True
        meta["stocks"] = len(out)
    except Exception as e:  # noqa: BLE001
        meta["note"] = f"龙虎榜记录拉取失败：{str(e)[:100]}"
        return {"__meta__": meta}

    codes = sorted(out.keys(),
                   key=lambda cd: -max((abs(r["net_wan"] or 0)
                                        for r in out[cd]["records"]), default=0))
    skipped = 0
    for i, code in enumerate(codes):
        if i >= SEAT_FETCH_CAP:
            skipped += 1
            continue
        day = out[code]["latest_date"]
        try:
            buy_rows, sell_rows = _fetch_seat_rows(code, day, seat_cache)
            for rec in out[code]["records"]:
                if rec["d"] == day:
                    rec["seats"], rec["institution"] = _record_seats(
                        buy_rows, sell_rows, rec["tid"])
        except Exception:  # noqa: BLE001
            pass  # 该股席位缺失，记录保留（seats 保持 None）
    if skipped:
        meta["note"] = f"席位明细超上限跳过 {skipped} 只（记录仍保留）"
    out["__meta__"] = meta
    return out


def fetch_market_board(mainboard: set[str] | None = None,
                       seat_cache: dict | None = None,
                       seat_cap: int = 250) -> dict:
    """市场级整版龙虎榜：最新可得交易日的全部上榜股 + 每条记录的席位明细。

    与 fetch_lhb 共用同一数据层（_window_rows/_fetch_seat_rows/
    _record_seats/seat_tag）。官方榜单傍晚才发布：本函数永远返回"最新
    可得"日期并在 date 字段如实标注，绝不拿空榜冒充当日。
    mainboard 给出时每只标 mb=True/False（页面默认主板优先、全市场附带）。
    """
    board = {"date": "", "source_ok": False, "stocks": [], "count": 0,
             "note": "",
             "source": "东方财富数据中心 datacenter-web"
                       "（RPT_DAILYBILLBOARD_DETAILSNEW + 买卖席位明细）"}
    try:
        rows = _window_rows()
    except Exception as e:  # noqa: BLE001
        board["note"] = f"龙虎榜拉取失败：{str(e)[:100]}"
        return board
    if not rows:
        board["note"] = "窗口内无任何龙虎榜记录（数据源异常或长假）"
        return board
    latest = max(str(r.get("TRADE_DATE", ""))[:10] for r in rows)
    board["date"] = latest
    grouped: dict[str, dict] = {}
    for r in rows:
        if str(r.get("TRADE_DATE", ""))[:10] != latest:
            continue
        code = str(r.get("SECURITY_CODE", "")).zfill(6)
        e = grouped.setdefault(code, {
            "c": code, "n": str(r.get("SECURITY_NAME_ABBR", "")),
            "chg": (round(float(r["CHANGE_RATE"]), 2)
                    if r.get("CHANGE_RATE") is not None else None),
            "mb": (code in mainboard) if mainboard is not None else None,
            "records": []})
        e["records"].append(_rec_from_row(r))
    codes = sorted(grouped.keys(),
                   key=lambda cd: -sum(abs(r["net_wan"] or 0)
                                       for r in grouped[cd]["records"]))
    skipped = 0
    for i, code in enumerate(codes):
        if i >= seat_cap:
            skipped += 1
            continue
        try:
            buy_rows, sell_rows = _fetch_seat_rows(code, latest, seat_cache)
            for rec in grouped[code]["records"]:
                rec["seats"], rec["institution"] = _record_seats(
                    buy_rows, sell_rows, rec["tid"])
        except Exception:  # noqa: BLE001
            pass
    board["stocks"] = [grouped[cd] for cd in codes]
    board["count"] = len(codes)
    board["source_ok"] = True
    if skipped:
        board["note"] = f"席位明细超上限跳过 {skipped} 只（记录仍保留）"
    return board


# ================= 龙虎榜三件套（2026-12-11 同步轮） =================
# ① 每日榜单/资金异动：近 10 个交易日每日汇总（上榜只数/净买额/买入/
#    卖出/机构净额）+ 最新日异动榜（净买/净卖/成交额/换手 Top10 +
#    近 5 日连续上榜）。同股同日多条上榜记录（多原因）按 |净额| 最大
#    一条计，避免重复计数（与整版榜单逐条展示并存，口径在 note 明示）。
# ② 席位统计：近 5/10/20 个交易日每席位净额/买入/卖出/活跃次数/涉及
#    股票数 + 胜率。胜率口径：席位净买入事件（净额>0）在上榜后
#    5/10/20 日涨幅（东财 D5/D10/D20_CLOSE_ADJCHRATE 官方字段）>0 的
#    占比，样本为窗口内全部可得事件（近 ~50 个交易日，未来涨幅未出
#    的事件不计样本）；样本 <3 不给胜率（标缺失）。席位事件按
#    (日期,股票,席位) 去重（同股同日多记录/买卖双榜镜像只计一次，
#    取买卖额较大一行）；自然人/中小投资者/机构投资者等汇总伪席位
#    与可转债/基金代码不进席位统计。
# ③ 个股席位累计：最新榜单每只股近 5/10/20 日席位累计净额买卖各
#    Top3 + 近 20 日上榜天数，挂在 board stocks[].cum。
_PSEUDO_SEATS = {"自然人", "中小投资者", "机构投资者", "法人", "其他投资者"}
_STOCK_PREFIX = ("60", "68", "00", "30", "43", "83", "87", "88", "92")


def _dc_all(report: str, filter_str: str, sort_columns: str = "",
            sort_types: str = "-1") -> list[dict]:
    """分页拉全（pageSize 上限 500，实测更大值被截断）。先取第 1 页得
    总页数，其余页 6 线程并行（串行每页约 4s、席位双榜近 80 页太慢；
    并行度克制避免触发东财风控），结果按页序拼接。"""
    first = _dc(report, filter_str, page_size=500,
                sort_columns=sort_columns, sort_types=sort_types, page=1)
    rows = list(first.get("data") or [])
    pages = int(first.get("pages") or 1)
    if pages <= 1 or not rows:
        return rows
    from concurrent.futures import ThreadPoolExecutor

    def _page(pg):
        time.sleep(0.05 * (pg % 6))
        res = _dc(report, filter_str, page_size=500,
                  sort_columns=sort_columns, sort_types=sort_types, page=pg)
        return res.get("data") or []

    with ThreadPoolExecutor(max_workers=6) as ex:
        for data in ex.map(_page, range(2, pages + 1)):
            rows.extend(data)
    return rows


def _fnum(x) -> float | None:
    try:
        return float(x) if x is not None else None
    except Exception:  # noqa: BLE001
        return None


def fetch_lhb_suite(mainboard: set[str] | None = None,
                    seat_cache: dict | None = None) -> dict:
    """整版榜单（同 fetch_market_board 结构）+ suite 三件套。

    席位明细改按日期区间分页拉全（买卖双榜各约数十页），替代逐股
    请求；最新日席位同时填 seat_cache 供 fetch_lhb 复用。任一部分
    失败只缺该部分并在 note 标注，不编造、不拿旧数据冒充。
    """
    board = {"date": "", "source_ok": False, "stocks": [], "count": 0,
             "note": "", "suite": None,
             "source": "东方财富数据中心 datacenter-web"
                       "（RPT_DAILYBILLBOARD_DETAILSNEW + 买卖席位明细）"}
    try:
        rows = _window_rows(days=65)
    except Exception as e:  # noqa: BLE001
        board["note"] = f"龙虎榜拉取失败：{str(e)[:100]}"
        return board
    if not rows:
        board["note"] = "窗口内无任何龙虎榜记录（数据源异常或长假）"
        return board
    dates = sorted({str(r.get("TRADE_DATE", ""))[:10] for r in rows},
                   reverse=True)
    latest = dates[0]
    board["date"] = latest
    win = {w: set(dates[:w]) for w in (5, 10, 20)}

    # —— 最新日整版（与 fetch_market_board 同结构） ——
    grouped: dict[str, dict] = {}
    for r in rows:
        if str(r.get("TRADE_DATE", ""))[:10] != latest:
            continue
        code = str(r.get("SECURITY_CODE", "")).zfill(6)
        e = grouped.setdefault(code, {
            "c": code, "n": str(r.get("SECURITY_NAME_ABBR", "")),
            "chg": (round(float(r["CHANGE_RATE"]), 2)
                    if r.get("CHANGE_RATE") is not None else None),
            "mb": (code in mainboard) if mainboard is not None else None,
            "records": []})
        e["records"].append(_rec_from_row(r))
    codes = sorted(grouped.keys(),
                   key=lambda cd: -sum(abs(r["net_wan"] or 0)
                                       for r in grouped[cd]["records"]))

    # —— 席位原始行（区间分页） ——
    seat_err = ""
    buy_rows: list[dict] = []
    sell_rows: list[dict] = []
    try:
        flt = f"(TRADE_DATE>='{dates[-1]}')(TRADE_DATE<='{latest}')"
        _seat_sort = ("TRADE_DATE,SECURITY_CODE,OPERATEDEPT_CODE,"
                      "EXPLANATION,NET,BUY,SELL")
        buy_rows = _dc_all("RPT_BILLBOARD_DAILYDETAILSBUY", flt,
                           _seat_sort, "-1,1,1,1,-1,-1,-1")
        sell_rows = _dc_all("RPT_BILLBOARD_DAILYDETAILSSELL", flt,
                            _seat_sort, "-1,1,1,1,-1,-1,-1")
    except Exception as e:  # noqa: BLE001
        seat_err = f"席位明细拉取失败：{str(e)[:100]}"
    if buy_rows or sell_rows:
        by_code_day: dict[tuple, tuple[list, list]] = {}
        for rows_, idx in ((buy_rows, 0), (sell_rows, 1)):
            for r in rows_:
                if str(r.get("TRADE_DATE", ""))[:10] != latest:
                    continue
                key = (str(r.get("SECURITY_CODE", "")).zfill(6), latest)
                pair = by_code_day.setdefault(key, ([], []))
                pair[idx].append(r)
        for code in codes:
            pair = by_code_day.get((code, latest))
            if not pair:
                continue
            if seat_cache is not None:
                seat_cache[(code, latest)] = pair
            for rec in grouped[code]["records"]:
                rec["seats"], rec["institution"] = _record_seats(
                    pair[0], pair[1], rec["tid"])
    board["stocks"] = [grouped[cd] for cd in codes]
    board["count"] = len(codes)
    board["source_ok"] = True
    if seat_err:
        board["note"] = seat_err + "（榜单记录仍保留，席位标缺失）"

    # —— 记录去重（同股同日取 |净额| 最大一条）+ 前向涨幅映射 ——
    dedup: dict[tuple, dict] = {}
    for r in rows:
        d = str(r.get("TRADE_DATE", ""))[:10]
        code = str(r.get("SECURITY_CODE", "")).zfill(6)
        key = (d, code)
        cur = dedup.get(key)
        if cur is None or abs(_fnum(r.get("BILLBOARD_NET_AMT")) or 0) > \
                abs(_fnum(cur.get("BILLBOARD_NET_AMT")) or 0):
            dedup[key] = r
    fwd = {}
    for (d, code), r in dedup.items():
        fwd[(d, code)] = {h: _fnum(r.get(f"D{h}_CLOSE_ADJCHRATE"))
                          for h in (5, 10, 20)}

    # —— 席位事件去重 ——
    events: dict[tuple, dict] = {}
    for r in buy_rows + sell_rows:
        name = str(r.get("OPERATEDEPT_NAME", "")).strip()
        code = str(r.get("SECURITY_CODE", "")).zfill(6)
        if name in _PSEUDO_SEATS or not code.startswith(_STOCK_PREFIX):
            continue
        d = str(r.get("TRADE_DATE", ""))[:10]
        dept = str(r.get("OPERATEDEPT_CODE", "") or name)
        ev = {"d": d, "c": code, "dept": dept, "name": name,
              "buy_wan": _wan(r.get("BUY")) or 0.0,
              "sell_wan": _wan(r.get("SELL")) or 0.0,
              "net_wan": _wan(r.get("NET")) or 0.0}
        key = (d, code, dept)
        cur = events.get(key)
        if cur is None or (ev["buy_wan"] + ev["sell_wan"]) > \
                (cur["buy_wan"] + cur["sell_wan"]):
            events[key] = ev
    ev_list = list(events.values())

    # —— ① 每日汇总 + 最新日异动 ——
    inst_by_date: dict[str, float] = {}
    for ev in ev_list:
        tg = seat_tag(ev["name"], ev["dept"])
        if tg and tg["tag"] == "机构专用":
            inst_by_date[ev["d"]] = inst_by_date.get(ev["d"], 0) + ev["net_wan"]
    daily = []
    for d in dates[:10]:
        recs = [r for (dd, _c), r in dedup.items() if dd == d]
        if not recs:
            continue
        daily.append({
            "d": d, "count": len(recs),
            "net_yi": round(sum(_fnum(r.get("BILLBOARD_NET_AMT")) or 0
                                for r in recs) / 1e8, 2),
            "buy_yi": round(sum(_fnum(r.get("BILLBOARD_BUY_AMT")) or 0
                                for r in recs) / 1e8, 2),
            "sell_yi": round(sum(_fnum(r.get("BILLBOARD_SELL_AMT")) or 0
                                 for r in recs) / 1e8, 2),
            "inst_net_yi": (round(inst_by_date[d] / 10000, 2)
                            if d in inst_by_date else None),
        })

    def _anom(recs, key_fn, n=10, reverse=True):
        out = []
        for r in sorted(recs, key=key_fn, reverse=reverse)[:n]:
            code = str(r.get("SECURITY_CODE", "")).zfill(6)
            out.append({"c": code,
                        "n": str(r.get("SECURITY_NAME_ABBR", "")),
                        "chg": _fnum(r.get("CHANGE_RATE")),
                        "mb": (code in mainboard)
                              if mainboard is not None else None,
                        "net_wan": _wan(r.get("BILLBOARD_NET_AMT")),
                        "deal_wan": _wan(r.get("BILLBOARD_DEAL_AMT")),
                        "turnover": _fnum(r.get("TURNOVERRATE")),
                        "reason": str(r.get("EXPLANATION", ""))})
            if out[-1]["chg"] is not None:
                out[-1]["chg"] = round(out[-1]["chg"], 2)
            if out[-1]["turnover"] is not None:
                out[-1]["turnover"] = round(out[-1]["turnover"], 2)
        return out

    latest_recs = [r for (dd, _c), r in dedup.items() if dd == latest]
    appear5: dict[str, dict] = {}
    for (d, code), r in dedup.items():
        if d not in win[5]:
            continue
        a = appear5.setdefault(code, {"c": code,
                                      "n": str(r.get("SECURITY_NAME_ABBR", "")),
                                      "days": set(), "net_wan": 0.0,
                                      "mb": (code in mainboard)
                                            if mainboard is not None else None})
        a["days"].add(d)
        a["net_wan"] += _wan(r.get("BILLBOARD_NET_AMT")) or 0
    repeat = sorted(({"c": a["c"], "n": a["n"], "mb": a["mb"],
                      "days": len(a["days"]),
                      "net_wan": round(a["net_wan"], 1)}
                     for a in appear5.values() if len(a["days"]) >= 3),
                    key=lambda x: (-x["days"], -abs(x["net_wan"])))[:10]
    anomalies = {
        "date": latest,
        "net_buy": _anom(latest_recs,
                         lambda r: _fnum(r.get("BILLBOARD_NET_AMT")) or 0),
        "net_sell": _anom(latest_recs,
                          lambda r: _fnum(r.get("BILLBOARD_NET_AMT")) or 0,
                          reverse=False),
        "deal": _anom(latest_recs,
                      lambda r: _fnum(r.get("BILLBOARD_DEAL_AMT")) or 0),
        "turnover": _anom(latest_recs,
                          lambda r: _fnum(r.get("TURNOVERRATE")) or 0),
        "repeat5": repeat,
    }

    # —— ② 席位统计 ——
    seats_map: dict[str, dict] = {}
    for ev in ev_list:
        s = seats_map.setdefault(ev["dept"], {
            "name": ev["name"], "dept": ev["dept"],
            "w": {w: {"net_wan": 0.0, "buy_wan": 0.0, "sell_wan": 0.0,
                      "events": 0, "stocks": set()} for w in (5, 10, 20)},
            "win": {h: [] for h in (5, 10, 20)}, "last": ""})
        if ev["d"] > s["last"]:
            s["last"] = ev["d"]
            s["name"] = ev["name"]
        for w in (5, 10, 20):
            if ev["d"] in win[w]:
                a = s["w"][w]
                a["net_wan"] += ev["net_wan"]
                a["buy_wan"] += ev["buy_wan"]
                a["sell_wan"] += ev["sell_wan"]
                a["events"] += 1
                a["stocks"].add(ev["c"])
        if ev["net_wan"] > 0:
            fr = fwd.get((ev["d"], ev["c"])) or {}
            for h in (5, 10, 20):
                if fr.get(h) is not None:
                    s["win"][h].append(fr[h])
    seat_rows_out = []
    for s in seats_map.values():
        if s["w"][20]["events"] == 0:
            continue
        tg = seat_tag(s["name"], s["dept"])
        row = {"name": s["name"],
               "tag": tg["tag"] if tg else None,
               "style": tg["style"] if tg else None,
               "last": s["last"]}
        for w in (5, 10, 20):
            a = s["w"][w]
            row[f"w{w}"] = {"net_wan": round(a["net_wan"], 1),
                            "buy_wan": round(a["buy_wan"], 1),
                            "sell_wan": round(a["sell_wan"], 1),
                            "events": a["events"],
                            "stocks": len(a["stocks"])}
        for h in (5, 10, 20):
            vals = s["win"][h]
            row[f"win{h}"] = {
                "n": len(vals),
                "win": (round(100 * sum(1 for v in vals if v > 0) / len(vals), 1)
                        if len(vals) >= 3 else None),
                "avg": (round(sum(vals) / len(vals), 2)
                        if len(vals) >= 3 else None)}
        seat_rows_out.append(row)
    seat_rows_out.sort(key=lambda x: -abs(x["w20"]["net_wan"]))
    top = seat_rows_out[:40]
    seen_names = {r["name"] for r in top}
    for r in seat_rows_out[40:]:
        if r["tag"] and r["name"] not in seen_names and len(top) < 70:
            top.append(r)
            seen_names.add(r["name"])

    # —— ③ 个股席位累计（最新榜单股票） ——
    cum_map: dict[str, dict] = {}
    for ev in ev_list:
        if ev["c"] not in grouped:
            continue
        cm = cum_map.setdefault(ev["c"], {
            "days20": set(),
            "w": {w: {} for w in (5, 10, 20)}})
        if ev["d"] in win[20]:
            cm["days20"].add(ev["d"])
        for w in (5, 10, 20):
            if ev["d"] in win[w]:
                a = cm["w"][w].setdefault(
                    ev["dept"], {"name": ev["name"], "net_wan": 0.0,
                                 "buy_wan": 0.0, "sell_wan": 0.0})
                a["net_wan"] += ev["net_wan"]
                a["buy_wan"] += ev["buy_wan"]
                a["sell_wan"] += ev["sell_wan"]
    for code, e in grouped.items():
        cm = cum_map.get(code)
        if not cm:
            e["cum"] = None
            continue
        cum = {"days20": len(cm["days20"])}
        for w in (5, 10, 20):
            agg = []
            for a in cm["w"][w].values():
                tg = seat_tag(a["name"])
                agg.append({"name": a["name"],
                            "tag": tg["tag"] if tg else None,
                            "net_wan": round(a["net_wan"], 1),
                            "buy_wan": round(a["buy_wan"], 1),
                            "sell_wan": round(a["sell_wan"], 1)})
            cum[f"w{w}"] = {
                "buy": sorted((a for a in agg if a["net_wan"] > 0),
                              key=lambda x: -x["net_wan"])[:3],
                "sell": sorted((a for a in agg if a["net_wan"] < 0),
                               key=lambda x: x["net_wan"])[:3],
                "net_wan": round(sum(a["net_wan"] for a in agg), 1)}
        e["cum"] = cum

    # —— 借鉴六条（2026-12-12，与血洗上证工作台同步）：每日总览 /
    #    近3日聚合 / 信号回测 / 数据诊断。机构/股通拆分取选定记录
    #    （同股同日 |净额| 最大一条）同一原因的前五席位明细，买卖
    #    双榜镜像去重；回测次日=D1、5日=D5，东财无 D3 字段，3日
    #    如实标缺失不编，样本 <20 胜率标缺失。 ——
    split_by_event: dict[tuple, dict] = {}
    _seen_seat: set[tuple] = set()
    for r in buy_rows + sell_rows:
        d = str(r.get("TRADE_DATE", ""))[:10]
        code = str(r.get("SECURITY_CODE", "")).zfill(6)
        rec = dedup.get((d, code))
        if rec is None or str(r.get("EXPLANATION", "")) != str(
                rec.get("EXPLANATION", "")):
            continue
        name = str(r.get("OPERATEDEPT_NAME", "")).strip()
        key = (d, code, str(r.get("OPERATEDEPT_CODE", "") or name),
               r.get("BUY"), r.get("SELL"), str(r.get("EXPLANATION", "")))
        if key in _seen_seat:
            continue
        _seen_seat.add(key)
        sp = split_by_event.setdefault((d, code),
                                       {"inst_wan": 0.0, "hk_wan": 0.0,
                                        "hk_label": "股通"})
        if "机构" in name:
            sp["inst_wan"] += _wan(r.get("NET")) or 0
        elif "股通" in name:
            sp["hk_wan"] += _wan(r.get("NET")) or 0
            sp["hk_label"] = ("深股通" if "深股通" in name else
                              "沪股通" if "沪股通" in name else "股通")

    def _stock_row(d: str, code: str, r: dict) -> dict:
        sp = split_by_event.get((d, code)) or {}
        return {"c": code, "n": str(r.get("SECURITY_NAME_ABBR", "")),
                "chg": (round(float(r["CHANGE_RATE"]), 2)
                        if r.get("CHANGE_RATE") is not None else None),
                "mb": (code in mainboard) if mainboard is not None else None,
                "net_wan": _wan(r.get("BILLBOARD_NET_AMT")),
                "inst_wan": round(sp.get("inst_wan", 0.0), 1),
                "hk_wan": round(sp.get("hk_wan", 0.0), 1),
                "hk_label": sp.get("hk_label", "股通")}

    latest_rows = [_stock_row(d, c, r) for (d, c), r in dedup.items()
                   if d == latest and c.startswith(_STOCK_PREFIX)]
    overview = None
    if latest_rows:
        red = sum(1 for x in latest_rows if (x["chg"] or 0) > 0)
        green = sum(1 for x in latest_rows if (x["chg"] or 0) < 0)
        overview = {
            "date": latest, "count": len(latest_rows),
            "net_buy_count": sum(1 for x in latest_rows
                                 if (x["net_wan"] or 0) > 0),
            "net_yi": round(sum(x["net_wan"] or 0
                                for x in latest_rows) / 10000, 2),
            "inst_yi": round(sum(x["inst_wan"]
                                 for x in latest_rows) / 10000, 2),
            "hk_yi": round(sum(x["hk_wan"]
                               for x in latest_rows) / 10000, 2),
            "red": red, "green": green,
            "flat": len(latest_rows) - red - green,
            "max_in": max(latest_rows, key=lambda x: x["net_wan"] or 0),
            "max_out": min(latest_rows, key=lambda x: x["net_wan"] or 0),
        }

    agg_dates = dates[:3]
    agg_map: dict[str, dict] = {}
    for (d, code), r in dedup.items():
        if d not in agg_dates or not code.startswith(_STOCK_PREFIX):
            continue
        a = agg_map.setdefault(code, {
            "c": code, "n": str(r.get("SECURITY_NAME_ABBR", "")),
            "mb": (code in mainboard) if mainboard is not None else None,
            "dates": set(), "net_wan": 0.0, "inst_wan": 0.0,
            "hk_wan": 0.0, "hk_label": "股通",
            "last_chg": None, "last_date": ""})
        a["dates"].add(d)
        a["net_wan"] += _wan(r.get("BILLBOARD_NET_AMT")) or 0
        sp = split_by_event.get((d, code)) or {}
        a["inst_wan"] += sp.get("inst_wan", 0.0)
        a["hk_wan"] += sp.get("hk_wan", 0.0)
        if sp.get("hk_wan"):
            a["hk_label"] = sp.get("hk_label", "股通")
        if d >= a["last_date"]:
            a["last_date"] = d
            a["n"] = str(r.get("SECURITY_NAME_ABBR", "")) or a["n"]
            a["last_chg"] = (round(float(r["CHANGE_RATE"]), 2)
                             if r.get("CHANGE_RATE") is not None else None)
    agg3 = sorted(
        ({"c": a["c"], "n": a["n"], "mb": a["mb"],
          "times": len(a["dates"]),
          "dates": sorted(a["dates"], reverse=True),
          "net_wan": round(a["net_wan"], 1),
          "inst_wan": round(a["inst_wan"], 1),
          "hk_wan": round(a["hk_wan"], 1),
          "hk_label": a["hk_label"],
          "last_chg": a["last_chg"], "last_date": a["last_date"]}
         for a in agg_map.values()),
        key=lambda x: -(x["net_wan"] or 0))

    listed_on: dict[str, set] = {}
    for (d, code) in dedup:
        listed_on.setdefault(code, set()).add(d)
    sig_events = []
    for (d, code), r in dedup.items():
        if d not in win[20] or not code.startswith(_STOCK_PREFIX):
            continue
        sp = split_by_event.get((d, code)) or {}
        streak = 0
        idx = dates.index(d) if d in dates else -1
        if idx >= 0:
            for j in range(idx, len(dates)):
                if dates[j] in listed_on.get(code, set()):
                    streak += 1
                else:
                    break
        sig_events.append({
            "net": _fnum(r.get("BILLBOARD_NET_AMT")) or 0,
            "amount": _fnum(r.get("ACCUM_AMOUNT")) or 0,
            "inst": sp.get("inst_wan", 0.0),
            "hk": sp.get("hk_wan", 0.0),
            "streak": streak,
            "d1": _fnum(r.get("D1_CLOSE_ADJCHRATE")),
            "d5": _fnum(r.get("D5_CLOSE_ADJCHRATE")),
        })

    def _signal(key: str, label: str, hit) -> dict:
        rows_ = [e for e in sig_events if hit(e)]

        def stat(field: str) -> dict:
            vals = [e[field] for e in rows_ if e[field] is not None]
            if len(vals) < 20:
                return {"sample": len(vals), "win": None, "avg": None}
            return {"sample": len(vals),
                    "win": round(100 * sum(1 for v in vals if v > 0)
                                 / len(vals), 1),
                    "avg": round(sum(vals) / len(vals), 2)}

        s1, s5 = stat("d1"), stat("d5")
        return {"key": key, "label": label, "events": len(rows_),
                "sample1": s1["sample"], "win1": s1["win"],
                "avg1": s1["avg"], "sample5": s5["sample"],
                "win5": s5["win"], "avg5": s5["avg"]}

    signals = [
        _signal("netBuy", "龙虎净买", lambda e: e["net"] > 0),
        _signal("netSell", "龙虎净卖", lambda e: e["net"] < 0),
        _signal("instBuy", "机构净买", lambda e: e["inst"] > 0),
        _signal("hkBuy", "股通净买", lambda e: e["hk"] > 0),
        _signal("bothBuy", "机构+龙虎双净买",
                lambda e: e["inst"] > 0 and e["net"] > 0),
        _signal("streak2", "连续上榜≥2日", lambda e: e["streak"] >= 2),
        _signal("ratio10", "净买占成交≥10%",
                lambda e: e["amount"] > 0 and e["net"] / e["amount"] >= 0.1),
    ]
    diag = {
        "source": "东财 datacenter",
        "date": latest,
        "seat_buy_rows": len(buy_rows),
        "seat_sell_rows": len(sell_rows),
        "seat_error": seat_err or None,
        "auto_refresh": "交易日傍晚晚间刷新（约18:00/18:45）",
        "stale": False,
    }

    board["suite"] = {
        "daily": daily, "anomalies": anomalies, "seats": top,
        "overview": overview, "agg3": agg3, "agg_dates": agg_dates,
        "signals": signals,
        "signal_from": sorted(win[20])[0] if win[20] else None,
        "signal_to": latest, "signal_days": len(win[20]),
        "signal_note": ("近20交易日 · 胜率=信号后涨跌为正占比 · "
                        "样本<20标缺失 · 东财无3日字段，3日缺失，"
                        "5日为D5口径"),
        "diag": diag,
        "seat_total": len(seat_rows_out),
        "dates": {"latest": latest,
                  "w5": sorted(win[5]), "w10": sorted(win[10]),
                  "w20": sorted(win[20]),
                  "win_sample_from": dates[-1]},
        "note": ("每日汇总/异动按同股同日 |净额| 最大一条记录计；"
                 "席位净额/活跃为近 5/10/20 个交易日累计，事件按"
                 "（日期,股票,席位）去重，自然人等汇总伪席位与可转债/"
                 "基金不计；胜率 = 席位净买入后 5/10/20 日涨幅"
                 "（东财官方 D5/D10/D20 字段）>0 占比，样本为近约 45 个"
                 "交易日已出结果的事件，样本 <3 标缺失；个股累计为"
                 "最新榜单股票近 5/10/20 日席位累计净额买卖各 Top3。"
                 + (seat_err or "")),
    }
    return board

if __name__ == "__main__":
    import json
    import sys

    want = {sys.argv[1]} if len(sys.argv) > 1 else {"603007"}
    print(json.dumps(fetch_lhb(want), ensure_ascii=False, indent=1)[:3000])
