"""市场情绪周期（v2 新增）：涨停/连板/炸板/赚钱效应/广度 → score 0-100 + phase。

数据源（全部免费，逐项标注口径，拉不到写缺失、按中性计，绝不编造）：
- 涨停池/炸板池/跌停池/昨日涨停池：东财 push2ex 子域直连（自研实现，无第三方依赖）。
  连通性证据（2026-12-02 门禁测试，quant-research/connectivity-test-2026-12-02.md）：
  push2 主域从本机 502，但 push2ex 子域 HTTP 200、真实数据，故四池全部直连
  push2ex.eastmoney.com 的 getTopicZTPool / getTopicZBPool / getTopicDTPool /
  getYesterdayZTPool（ut 为东财公开固定值）。口径 = 全市场（含科创/创业），
  证据行同时给出主板非 ST 子集数。字段含封单资金（fund，元）、炸板次数（zbc）、
  连板数（lbc），均为真实字段而非估算。
  注意各池 sort 参数不可乱改：昨日池必须 zs:desc，否则服务端只回 tc 不回 pool。
- 涨跌家数（ROUND6 口径统一）：全市场（沪深京）口径优先——新浪全市场
  快照（app/market_breadth）自算；失败才降级腾讯批量行情对主板非 ST
  全集自算，证据行与 metrics.breadth.caliber 按实际口径标注。

子分阈值表（分段线性插值，x→分）：
- 涨停强度 0-25：涨停家数 0→0, 10→3, 25→7, 40→12, 60→17, 80→21, 100→24, 130→25
- 连板梯队 0-20：高度分 0-12（最高板 1→2, 2→5, 3→7, 4→9, 5→10, 6→11, 7+→12）
  + 梯队宽度分 0-8（≥2板家数 0→0, 3→2, 6→4, 10→6, 15→7, 25→8）
- 炸板惩罚反向 0-15：炸板率 0%→15, 10%→15, 20%→12, 30%→9, 40%→6, 50%→3, 60%+→0
  炸板率 = 炸板池 / (涨停池 + 炸板池)
- 赚钱效应 0-20：0.6×昨日涨停今均涨幅分 + 0.4×晋级率分
  均涨幅 -4%→0, -2%→2, 0→8, 1.5%→12, 3%→16, 5%→19, 7%→20
  晋级率 0%→0, 8%→4, 15%→8, 25%→12, 35%→16, 45%→19, 55%→20
- 广度 0-20：上涨占比 20%→0, 25%→1, 35%→4, 45%→7, 50%→10, 55%→13, 65%→16, 75%→19, 85%→20
- 跌停惩罚 0~-15：跌停家数 0→0, 3→-2, 6→-4, 10→-6, 20→-10, 35→-13, 50→-15
任一子分缺失 → 取该项满分的一半（中性）并在证据里标注缺失。

phase 判定（按顺序，命中即定）：
1. score<38 且（昨涨停今均涨幅<0 或 跌停≥15）→ 退潮
2. score<38 → 冰点
3. score≥60 且（炸板率≥22% 或 最高板≥6 或 晋级率<30%）→ 分歧（高位分歧）
4. 48≤score<60 且 炸板率≥32% → 分歧
5. score≥78 → 高潮
6. score≥55 且 昨涨停今均涨幅≤-1% → 修复；score≥55 其余 → 启动
7. 其余（38≤score<55）→ 修复
"""
from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from zoneinfo import ZoneInfo

_TZ = ZoneInfo("Asia/Shanghai")

from .tradedate import resolve_pool  # noqa: E402

import requests

from . import data as data_mod

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CODES_FILE = os.path.join(ROOT, "tools", "mainboard_codes.txt")
_HEADERS = {"Referer": "https://gu.qq.com/", "User-Agent": "Mozilla/5.0"}
_EM_H = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                       "Chrome/120.0 Safari/537.36",
         "Referer": "https://quote.eastmoney.com/"}
_UT = "7eea3edcaed734bea9cbfc24409ed989"  # 东财公开固定 ut 参数
CACHE_TTL = 6 * 3600

POSTURES = {
    "冰点": "情绪冰点：降低进攻性，只做极值观察，不追高、不打板",
    "修复": "情绪修复：可小仓试错，仍忌追高，优先低位首板与趋势票",
    "启动": "情绪启动/主升：可正常进攻，聚焦主线前排与梯队中军",
    "高潮": "情绪高潮：拥挤度高，持有为主、不新增追高，注意高标兑现风险",
    "分歧": "情绪分歧：降低进攻性，等分歧方向确认后再动，高标与后排回避",
    "退潮": "情绪退潮：降低进攻性，以防守/空仓观察为主，不接力、不抄底高标",
}

# 端点 → (sort, 归一化函数名)；sort 口径与东财公开接口一致，不可随意改
_POOL_EPS = {
    "zt": ("getTopicZTPool", "fbt:asc"),
    "zb": ("getTopicZBPool", "fbt:asc"),
    "dt": ("getTopicDTPool", "fund:asc"),
    "prev": ("getYesterdayZTPool", "zs:desc"),
}


def _fetch_pool(kind: str, date_str: str) -> tuple[list[dict], int | None]:
    """直连 push2ex 拉单个池，返回 (归一化行, 服务端总数 tc)。失败返回 ([], None)。"""
    ep, sort = _POOL_EPS[kind]
    url = (f"https://push2ex.eastmoney.com/{ep}?ut={_UT}&dpt=wz.ztzt"
           f"&Pageindex=0&pagesize=5000&sort={sort}&date={date_str}")
    try:
        d = requests.get(url, headers=_EM_H, timeout=20).json()
        data = d.get("data") or {}
        pool = data.get("pool") or []
        tc = data.get("tc")
    except Exception:  # noqa: BLE001
        return [], None
    rows = []
    for x in pool:
        rows.append({
            "code": str(x.get("c", "")).zfill(6),
            "name": str(x.get("n", "")).replace(" ", ""),
            "chg": float(x.get("zdp") or 0),
            "lbc": int(x.get("lbc") or 0),
            "ylbc": int(x.get("ylbc") or 0),
            "fund": float(x.get("fund") or 0),
            "zbc": int(x.get("zbc") or 0),
            "industry": str(x.get("hybk", "")),
            "fbt": x.get("fbt"),
            # ROUND7 打板增强：末封时间/换手/成交额/涨停统计（原始字段
            # 直出，既有口径字段一字未动，盘中快照共用本归一化无副作用；
            # 消费者 = refdata.fetch_zt_ladder 梯队：lbt/hs 直出渲染、
            # zttj 归一为 zt_stat「N天M板」在梯队行展示）
            "lbt": x.get("lbt"),
            "hs": float(x.get("hs") or 0),
            "amount": float(x.get("amount") or 0),
            "zttj": x.get("zttj") or {},
        })
    return rows, (int(tc) if tc is not None else len(rows))


def fetch_pools(date_str: str) -> dict:
    """四池一次拉齐：{zt/zb/dt/prev: {"rows": [...], "tc": int|None}}。

    原始未回验接口：东财在盘前/节假日按「今日」请求会返回上一交易日
    池内容，返回内容不保证属于 date_str。凡要把日期写进产物/判定，
    必须走 fetch_pools_verified（预期交易日闸门+池内容回验，
    2026-12-22「昨池标今日」事故后定版），不得直接贴请求日期。
    """
    return {k: {"rows": r, "tc": tc}
            for k, (r, tc) in ((k, _fetch_pool(k, date_str)) for k in _POOL_EPS)}


def fetch_pools_verified(now: datetime | None = None, fetch_fn=None):
    """回验版取池：返回 (pools|None, eff_date|None, meta)。

    meta 含 expected_date/stale/verified/note（见 app.tradedate）。
    fetch_fn(date_str)->pools 可注入（测试构造昨池冒充场景）。
    """
    fetch = fetch_fn or fetch_pools
    return resolve_pool(
        lambda d: fetch(d.strftime("%Y%m%d")),
        lambda p: (p.get("zt") or {}).get("rows") or [],
        now=now)


def _interp(x, table):
    """分段线性插值：table 为 [(x, y), ...] 升序。"""
    if x is None:
        return None
    if x <= table[0][0]:
        return float(table[0][1])
    for (x0, y0), (x1, y1) in zip(table, table[1:]):
        if x <= x1:
            return y0 + (y1 - y0) * (x - x0) / max(x1 - x0, 1e-9)
    return float(table[-1][1])


def _mainboard_set() -> set[str]:
    codes = set()
    try:
        with open(CODES_FILE, encoding="utf-8") as f:
            for line in f:
                c = line.strip()
                if len(c) == 6 and c.isdigit():
                    codes.add(c)
    except Exception:  # noqa: BLE001
        pass
    return codes


def _breadth_full() -> dict | None:
    """全市场（沪深京）涨跌广度：新浪全市场快照自算（ROUND6 口径统一）。

    与盘中快照广度同为全市场三市口径（来源不同：盘中走腾讯批量行情、
    含日构建发布的全市场代码表）。失败返回 None，由 _breadth_tencent
    的主板非 ST 口径兜底，证据行按实际口径标注、绝不混口径。"""
    try:
        from app.market_breadth import full_market_breadth

        return full_market_breadth()
    except Exception:  # noqa: BLE001
        return None


def _breadth_tencent() -> dict | None:
    """腾讯批量行情算主板非 ST 涨跌家数（兜底口径：主板非ST全集）。"""
    codes = sorted(_mainboard_set())
    if not codes:
        return None
    syms = [("sh" + c if c.startswith("6") else "sz" + c) for c in codes]

    def one(batch):
        try:
            r = requests.get("https://qt.gtimg.cn/q=" + ",".join(batch),
                             headers=_HEADERS, timeout=30)
            text = r.content.decode("gbk", errors="ignore")
            out = []
            for line in text.split(";"):
                line = line.strip()
                if not line.startswith("v_") or '="' not in line:
                    continue
                parts = line[line.index('="') + 2:].rstrip('"').split("~")
                if len(parts) > 32:
                    try:
                        out.append(float(parts[32]))
                    except Exception:  # noqa: BLE001
                        pass
            return out
        except Exception:  # noqa: BLE001
            return []

    pcts: list[float] = []
    batches = [syms[i:i + 80] for i in range(0, len(syms), 80)]
    with ThreadPoolExecutor(max_workers=16) as ex:
        for part in ex.map(one, batches):
            pcts.extend(part)
    if len(pcts) < 2000:
        return None
    up = sum(1 for p in pcts if p > 0)
    down = sum(1 for p in pcts if p < 0)
    return {"total": len(pcts), "up": up, "down": down,
            "flat": len(pcts) - up - down, "up_ratio": round(up / len(pcts) * 100, 1),
            "caliber": "主板非ST（腾讯行情自算兜底）",
            "source": "腾讯批量行情"}


def compute_sentiment(now: datetime | None = None, fetch_fn=None,
                      breadth_fn=None) -> dict:
    """实算一遍情绪（不走缓存）。

    交易日口径（2026-12-22 定版）：预期交易日闸门（CST 工作日
    ≥09:25 才算今日）+ 池内容回验（与上一交易日池代码集/封板
    时间相同判定旧池冒充、eff 回退标 stale）。四池全取不到时
    date=None 标缺失、靠广度兜底计分，绝不把空池标成今日。
    评分/phase 口径不变，只修日期归属。
    """
    pools, eff_d, meta = fetch_pools_verified(now=now, fetch_fn=fetch_fn)
    if pools is None:
        pools = {k: {"rows": [], "tc": None} for k in _POOL_EPS}
    eff_date = eff_d.isoformat() if eff_d else None
    mb = _mainboard_set()
    ev: list[str] = []
    missing: list[str] = []

    zt_rows = pools["zt"]["rows"]
    zt_n = pools["zt"]["tc"] if pools["zt"]["tc"] is not None else (len(zt_rows) or None)
    zt_mb = sum(1 for r in zt_rows if r["code"] in mb) if zt_rows else None
    dt_n = pools["dt"]["tc"]
    zb_rows = pools["zb"]["rows"]
    zb_n = pools["zb"]["tc"]
    zb_rate = (zb_n / (zt_n + zb_n) * 100) if (zt_n and zb_n is not None) else None

    max_ladder, ge2 = None, None
    seal_fund_yi, zt_zbc_total = None, None
    if zt_rows:
        max_ladder = max(r["lbc"] for r in zt_rows)
        ge2 = sum(1 for r in zt_rows if r["lbc"] >= 2)
        seal_fund_yi = round(sum(r["fund"] for r in zt_rows) / 1e8, 1)
        zt_zbc_total = sum(r["zbc"] for r in zt_rows)

    prev_rows = pools["prev"]["rows"]
    prev_n = pools["prev"]["tc"]
    prev_avg, promote = None, None
    if prev_rows:
        prev_avg = round(sum(r["chg"] for r in prev_rows) / len(prev_rows), 2)
        zt_codes = {r["code"] for r in zt_rows}
        prev_codes = {r["code"] for r in prev_rows}
        if prev_codes:
            promote = round(len(prev_codes & zt_codes) / len(prev_codes) * 100, 1)

    breadth = breadth_fn() if breadth_fn else (_breadth_full()
                                               or _breadth_tencent())
    up_ratio = breadth["up_ratio"] if breadth else None

    def sub(val, table, full, label):
        if val is None:
            missing.append(label)
            return full / 2
        return _interp(val, table)

    s_zt = sub(zt_n, [(0, 0), (10, 3), (25, 7), (40, 12), (60, 17), (80, 21), (100, 24), (130, 25)], 25, "涨停池")
    if max_ladder is None:
        missing.append("连板梯队")
        s_ladder = 10.0
    else:
        s_ladder = _interp(max_ladder, [(1, 2), (2, 5), (3, 7), (4, 9), (5, 10), (6, 11), (7, 12)]) \
            + _interp(ge2 or 0, [(0, 0), (3, 2), (6, 4), (10, 6), (15, 7), (25, 8)])
    s_zb = sub(zb_rate, [(0, 15), (10, 15), (20, 12), (30, 9), (40, 6), (50, 3), (60, 0)], 15, "炸板池")
    if prev_avg is None:
        missing.append("昨日涨停表现")
        s_eff = 10.0
    else:
        s_eff = 0.6 * _interp(prev_avg, [(-4, 0), (-2, 2), (0, 8), (1.5, 12), (3, 16), (5, 19), (7, 20)]) \
            + 0.4 * _interp(promote or 0, [(0, 0), (8, 4), (15, 8), (25, 12), (35, 16), (45, 19), (55, 20)])
    s_br = sub(up_ratio, [(20, 0), (25, 1), (35, 4), (45, 7), (50, 10), (55, 13), (65, 16), (75, 19), (85, 20)], 20, "涨跌广度")
    s_dt = sub(dt_n, [(0, 0), (3, -2), (6, -4), (10, -6), (20, -10), (35, -13), (50, -15)], -15, "跌停池")
    if dt_n is None:
        s_dt = 0.0  # 跌停缺失不奖不罚（中性 0）

    score = int(max(0, min(100, round(s_zt + s_ladder + s_zb + s_eff + s_br + s_dt))))

    if score < 38 and ((prev_avg is not None and prev_avg < 0) or (dt_n or 0) >= 15):
        phase = "退潮"
    elif score < 38:
        phase = "冰点"
    elif score >= 60 and ((zb_rate is not None and zb_rate >= 22)
                          or (max_ladder or 0) >= 6
                          or (promote is not None and promote < 30)):
        phase = "分歧"
    elif 48 <= score < 60 and zb_rate is not None and zb_rate >= 32:
        phase = "分歧"
    elif score >= 78:
        phase = "高潮"
    elif score >= 55:
        phase = "修复" if (prev_avg is not None and prev_avg <= -1) else "启动"
    else:
        phase = "修复"

    ev.append(f"涨停 {zt_n if zt_n is not None else '缺失'} 家（东财push2ex涨停池·全市场口径）"
              + (f"，其中主板非ST {zt_mb} 家" if zt_mb is not None else ""))
    if seal_fund_yi is not None:
        ev.append(f"涨停封单资金合计 {seal_fund_yi} 亿元（push2ex fund 字段实值），"
                  f"涨停股累计炸板 {zt_zbc_total} 次（zbc 字段实值）")
    ev.append(f"跌停 {dt_n if dt_n is not None else '缺失'} 家（东财push2ex跌停池）")
    ev.append(f"最高连板 {max_ladder if max_ladder is not None else '缺失'} 板，"
              f"≥2板 {ge2 if ge2 is not None else '缺失'} 只（梯队宽度）")
    ev.append(f"炸板率 {zb_rate:.1f}%（炸板 {zb_n} / 触板 {(zt_n or 0) + (zb_n or 0)}，东财push2ex炸板池）"
              if zb_rate is not None else "炸板率缺失（炸板池拉取失败）")
    ev.append(f"昨日涨停今日平均 {prev_avg:+.2f}%，晋级率 {promote if promote is not None else '缺失'}%"
              f"（昨日池 {prev_n} 只，东财push2ex昨日涨停池）" if prev_avg is not None
              else "昨日涨停表现缺失（昨日涨停池拉取失败）")
    ev.append(f"上涨占比 {up_ratio}%（{breadth['up']}/{breadth['total']}，"
              f"{breadth.get('caliber', '主板非ST口径')}）"
              if breadth else "涨跌广度缺失（全市场快照与腾讯兜底均失败）")
    if missing:
        ev.append(f"缺失项按中性计分：{'、'.join(missing)}")
    if meta.get("note"):
        ev.append(f"数据日回验：{meta['note']}")

    return {
        "date": eff_date,
        "expected_date": meta.get("expected_date"),
        "stale": meta.get("stale", True),
        "verified": meta.get("verified", False),
        "stale_note": meta.get("note", ""),
        "score": score, "phase": phase, "posture": POSTURES[phase],
        "metrics": {"limit_up": zt_n, "limit_up_mainboard": zt_mb, "limit_down": dt_n,
                    "broken": zb_n, "broken_rate": round(zb_rate, 1) if zb_rate is not None else None,
                    "max_ladder": max_ladder, "ladder_ge2": ge2,
                    "seal_fund_total_yi": seal_fund_yi, "zt_broken_times": zt_zbc_total,
                    "prev_limit_up_n": prev_n, "prev_avg_chg": prev_avg,
                    "promote_rate": promote,
                    "breadth": breadth},
        "evidence": ev,
        "generated_at": datetime.now(_TZ).strftime("%Y-%m-%d %H:%M"),
        "source": "东财push2ex四池直连（涨停/炸板/跌停/昨日涨停，全市场口径）+ 广度（全市场沪深京·新浪快照优先，腾讯主板非ST兜底，证据行按实际口径标注）",
    }


def get_sentiment(force: bool = False) -> dict:
    """带文件缓存（6h）的情绪结果；建站主进程预热后 worker 只读缓存。"""
    if not force:
        cached = data_mod.json_cache_get("sentiment", CACHE_TTL)
        if cached:
            return cached
    try:
        out = compute_sentiment()
    except Exception as e:  # noqa: BLE001
        return {"date": None, "expected_date": None, "stale": True,
                "verified": False, "stale_note": "情绪计算失败，日期缺失",
                "score": None, "phase": None,
                "posture": "情绪数据缺失：本项拉取失败，不做情绪调节",
                "metrics": {}, "evidence": [f"情绪计算失败：{str(e)[:100]}"],
                "generated_at": datetime.now(_TZ).strftime("%Y-%m-%d %H:%M"),
                "source": "缺失"}
    data_mod.json_cache_set("sentiment", out)
    return out


if __name__ == "__main__":
    import json
    import sys

    r = get_sentiment(force="--force" in sys.argv)
    print(json.dumps(r, ensure_ascii=False, indent=1))
