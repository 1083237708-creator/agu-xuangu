"""板块买卖决策（v2 新增）：按同花顺行业聚合 → 板块评级（进攻/持有/回避）+ 板块内前 3 只。

数据源（全部免费，口径标注）：
- 板块层：AKShare 同花顺行业汇总 stock_board_industry_summary_ths —— 一次给齐
  90 个行业的涨跌幅、净流入（亿元）、上涨/下跌家数、领涨股。
- 涨停家数与龙头封板状态：AKShare 东财涨停池（所属行业为东财口径，与同花顺
  行业名做精确→去后缀→前缀三级匹配；匹配不上的涨停股不计入，属已知口径差）。
- 板块内前 3 只（强势股口径）：同花顺成分股接口被其反爬（chameleon 401）拦截、
  本机不可用，故改用可验证的同日数据——东财 push2ex 涨停池中属该板块的股票
  （按连板数、封单资金排序）+ 同花顺汇总的板块领涨股，凑满 3 只；每只标注来源。
  这给出的是「板块内最强 3 只」而非成分股涨幅前 3，口径在此写明。

板块分（0-100）阈值表：
- 资金 0-35：净流入在 90 行业中的名次分位线性给分（第 1 名 35 分、末位 0 分）
- 广度 0-25：上涨家数占比 20%→0, 40%→8, 50%→13, 60%→18, 75%→23, 90%→25
- 动量 0-20：板块涨跌幅 -3%→0, -1%→5, 0→9, 1.5%→13, 3%→17, 5%→20
- 涨停 0-20：板块涨停家数 0→2, 1→6, 2→10, 4→14, 6→17, 9→20
评级：score≥62 且净流入>0 → 进攻；score≤38 或（净流入<0 且上涨占比<45%）→ 回避；
其余 → 持有。
"""
from __future__ import annotations

import re
from datetime import datetime
from zoneinfo import ZoneInfo

_TZ = ZoneInfo("Asia/Shanghai")

from . import data as data_mod
from .capital import _interp

CACHE_TTL = 6 * 3600


def _norm(name: str) -> str:
    return re.sub(r"[ⅡⅢIV]+$", "", str(name or ""))


def _summary(force: bool = False) -> list[dict] | None:
    if not force:
        cached = data_mod.json_cache_get("ths_sector_summary", CACHE_TTL)
        if cached is not None:
            return cached
    try:
        import akshare as ak

        df = ak.stock_board_industry_summary_ths()
        rows = []
        for r in df.to_dict("records"):
            rows.append({
                "industry": str(r.get("板块", "")),
                "chg": float(r.get("涨跌幅") or 0),
                "net_yi": round(float(r.get("净流入") or 0), 2),
                "up": int(r.get("上涨家数") or 0), "down": int(r.get("下跌家数") or 0),
                "leader": str(r.get("领涨股", "")),
                "leader_chg": float(r.get("领涨股-涨跌幅") or 0),
            })
        data_mod.json_cache_set("ths_sector_summary", rows)
        return rows
    except Exception:  # noqa: BLE001
        return None


def _zt_rows() -> list[dict]:
    """涨停池原始行（与情绪模块同一数据层：东财 push2ex 直连）。源失败返回空。"""
    from datetime import date, timedelta

    from .sentiment import fetch_pools

    for back in range(0, 6):
        d = (date.today() - timedelta(days=back)).strftime("%Y%m%d")
        try:
            rows = fetch_pools(d)["zt"]["rows"]
        except Exception:  # noqa: BLE001
            continue
        if rows:
            return rows
    return []


def _sector_top3(leader: dict, zt_members: list[dict]) -> list[dict]:
    """板块内强势股 Top3：涨停成员（连板数→封单资金排序）优先，领涨股补位。"""
    out: list[dict] = []
    seen = set()
    for r in sorted(zt_members, key=lambda x: (-x["lbc"], -x["fund"])):
        if r["name"] in seen:
            continue
        seen.add(r["name"])
        out.append({"code": r["code"], "name": r["name"], "chg": r["chg"],
                    "basis": f"涨停（{r['lbc']}连板，封单 {r['fund'] / 1e8:.1f} 亿，push2ex涨停池）"})
        if len(out) >= 3:
            return out
    if leader.get("name") and leader["name"] not in seen:
        out.append({"code": "", "name": leader["name"], "chg": leader.get("chg"),
                    "basis": "板块领涨股（同花顺汇总）"})
    return out[:3]


def sector_decisions(top_n: int = 8, with_top3: bool = True) -> dict:
    """板块决策榜：按板块分降序，返回前 top_n 个（含评级与前 3 只个股）。"""
    rows = _summary()
    if not rows:
        return {"sectors": [], "evidence": ["板块数据缺失：同花顺行业汇总未取到"],
                "generated_at": datetime.now(_TZ).strftime("%Y-%m-%d %H:%M"),
                "source": "缺失"}
    zt_all = _zt_rows()
    zt_names = {r["name"] for r in zt_all}
    by_norm = {_norm(r["industry"]): r for r in rows}
    zt_mapped: dict[str, int] = {}
    zt_members: dict[str, list[dict]] = {}
    for zr in zt_all:
        hit = by_norm.get(_norm(zr["industry"]))
        if hit is None:  # 前缀互含兜底
            for k, r in by_norm.items():
                if k and (_norm(zr["industry"]).startswith(k) or k.startswith(_norm(zr["industry"]))):
                    hit = r
                    break
        if hit is not None:
            zt_mapped[hit["industry"]] = zt_mapped.get(hit["industry"], 0) + 1
            zt_members.setdefault(hit["industry"], []).append(zr)

    nets = sorted((r["net_yi"] for r in rows), reverse=True)
    out = []
    for r in rows:
        total = r["up"] + r["down"]
        up_ratio = r["up"] / total if total else 0.0
        rank_frac = nets.index(r["net_yi"]) / max(len(nets) - 1, 1)
        s_fund = 35 * (1 - rank_frac)
        s_br = _interp(up_ratio * 100, [(20, 0), (40, 8), (50, 13), (60, 18), (75, 23), (90, 25)])
        s_mom = _interp(r["chg"], [(-3, 0), (-1, 5), (0, 9), (1.5, 13), (3, 17), (5, 20)])
        zt_n = zt_mapped.get(r["industry"], 0)
        s_zt = _interp(zt_n, [(0, 2), (1, 6), (2, 10), (4, 14), (6, 17), (9, 20)])
        score = int(round(s_fund + s_br + s_mom + s_zt))
        if score >= 62 and r["net_yi"] > 0:
            rating = "进攻"
        elif score <= 38 or (r["net_yi"] < 0 and up_ratio < 0.45):
            rating = "回避"
        else:
            rating = "持有"
        out.append({
            "industry": r["industry"], "rating": rating, "score": score,
            "net_yi": r["net_yi"], "chg": r["chg"],
            "up": r["up"], "down": r["down"], "up_ratio": round(up_ratio * 100, 1),
            "limit_up": zt_n,
            "leader": {"name": r["leader"], "chg": r["leader_chg"],
                       "sealed": r["leader"].replace(" ", "") in zt_names},
            "evidence": (f"净流入 {r['net_yi']:+.2f} 亿（同花顺口径）、板块 {r['chg']:+.2f}%、"
                         f"涨/跌家数 {r['up']}/{r['down']}、涨停 {zt_n} 只、"
                         f"龙头 {r['leader']} {r['leader_chg']:+.2f}%"
                         f"{'（已封板）' if r['leader'].replace(' ', '') in zt_names else ''}"),
        })
    out.sort(key=lambda x: -x["score"])
    top = out[:top_n]
    if with_top3:
        for s in top:
            s["top3"] = _sector_top3(s["leader"], zt_members.get(s["industry"], []))
    return {"sectors": top, "all_count": len(out),
            "generated_at": datetime.now(_TZ).strftime("%Y-%m-%d %H:%M"),
            "source": "同花顺行业汇总（AKShare）+ 东财push2ex涨停池（板块涨停数/强势股）"}


if __name__ == "__main__":
    import json

    print(json.dumps(sector_decisions(), ensure_ascii=False, indent=1))
