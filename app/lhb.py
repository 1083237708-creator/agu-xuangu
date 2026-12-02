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


def _window_rows() -> list[dict]:
    """近 14 个自然日全市场龙虎榜记录原始行（分页拉全）。"""
    today = date.today()
    start = today - timedelta(days=14)  # 14 自然日必含 ≥5 个交易日（长假除外）
    rows: list[dict] = []
    page = 1
    while True:
        res = _dc("RPT_DAILYBILLBOARD_DETAILSNEW",
                  f"(TRADE_DATE>='{start.isoformat()}')"
                  f"(TRADE_DATE<='{today.isoformat()}')",
                  page_size=500, sort_columns="TRADE_DATE", page=page)
        data = res.get("data") or []
        rows.extend(data)
        if page >= int(res.get("pages") or 1) or not data:
            break
        page += 1
    return rows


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


if __name__ == "__main__":
    import json
    import sys

    want = {sys.argv[1]} if len(sys.argv) > 1 else {"603007"}
    print(json.dumps(fetch_lhb(want), ensure_ascii=False, indent=1)[:3000])
