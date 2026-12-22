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
                "amount_yi": round(float(r.get("总成交额") or 0), 2),
                "up": int(r.get("上涨家数") or 0), "down": int(r.get("下跌家数") or 0),
                "leader": str(r.get("领涨股", "")),
                "leader_chg": float(r.get("领涨股-涨跌幅") or 0),
            })
        data_mod.json_cache_set("ths_sector_summary", rows)
        return rows
    except Exception:  # noqa: BLE001
        return None


def _zt_rows() -> list[dict]:
    """涨停池原始行（与情绪模块同一数据层：东财 push2ex 直连）。源失败返回空。

    日期守卫（2026-12-22）：走 fetch_pools_verified（预期交易日
    闸门+内容回验），盘前只拿到昨日池时它就是昨日池、不得当今日
    涨停成员计入板块强势股——stale 时返回空（板块涨停项标缺失
    口径），宁缺毋冒充。
    """
    from .sentiment import fetch_pools_verified

    try:
        pools, _eff, meta = fetch_pools_verified()
    except Exception:  # noqa: BLE001
        return []
    if not pools or meta.get("stale") or not meta.get("verified"):
        return []
    return pools["zt"]["rows"] or []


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
            "amount_yi": r["amount_yi"],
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
            # 板块详情页：该板块涨停成员全名单（连板数→封单额排序，上限 12）
            s["members"] = [
                {"code": r["code"], "name": r["name"], "chg": r["chg"],
                 "lbc": r["lbc"], "fund_yi": round((r["fund"] or 0) / 1e8, 2)}
                for r in sorted(zt_members.get(s["industry"], []),
                                key=lambda x: (-x["lbc"], -x["fund"]))[:12]]
    return {"sectors": top, "all_count": len(out),
            "generated_at": datetime.now(_TZ).strftime("%Y-%m-%d %H:%M"),
            "source": "同花顺行业汇总（AKShare）+ 东财push2ex涨停池（板块涨停数/强势股）"}


# ---------------- 行业指数概览（v4 新增，对齐群友「行业指数概览」） ----------------
# 在板块决策之上补：五因子综合评分、120 日位置分位、14 项指标多头计数与
# 当日转多/转空数、规则化操作建议、最强 Top10 / 最弱规避 Top5。
# 五因子权重（合计 100，写明在此）：
#   动量 25 = 当日涨跌幅（同花顺汇总）与 20 日涨幅（行业指数序列）各半；
#   资金 25 = 净流入在全部行业中的名次分位（与板块决策同口径、缩放）；
#   广度 20 = 上涨家数占比（板块决策的广度表 ×20/25）；
#   量能 15 = 行业指数当日成交额 / 近 20 日均额（序列缺失时用汇总成交额名次分位）；
#   位置 15 = 近 120 日区间分位越低越高（低位留给回升空间，高位收敛）。
# 行业指数序列：AKShare 同花顺行业指数日 K（stock_board_industry_index_ths），
# 文件缓存 6 小时、8 线程并发拉取；取不到的行业：动量只用当日涨幅、位置与
# 指标共振标注缺失（series_ok=False），不编造。
# 口径声明：本模块为同花顺行业口径；群友版为申万口径，本站不冒充申万。
# 状态分档（与群友截图一致）：≥70 多头 / 55~70 偏强 / 45~55 中性 /
# 30~45 偏弱 / <30 空头。

import threading

import numpy as np
import pandas as pd

_OV_TTL = 6 * 3600
_AK_LOCK = threading.Lock()  # akshare THS 指数接口内部用 py_mini_racer(V8)，多线程并发会崩，必须串行


def _industry_series(name: str) -> pd.DataFrame | None:
    """同花顺行业指数日 K（近 140 根）：date/close/high/low/volume/amount。"""
    key = f"ths_idx_{name}"
    cached = data_mod.json_cache_get(key, _OV_TTL)
    if cached:
        try:
            df = pd.DataFrame(cached, columns=["date", "close", "high", "low",
                                               "volume", "amount"])
            df["date"] = pd.to_datetime(df["date"])
            return df
        except Exception:  # noqa: BLE001
            pass
    try:
        import akshare as ak
        from datetime import timedelta

        from .tradedate import now_cst

        end = now_cst().date()  # CST，禁止 date.today() 裸用（Actions=UTC）
        with _AK_LOCK:
            df = ak.stock_board_industry_index_ths(
                symbol=name, start_date=(end - timedelta(days=280)).strftime("%Y%m%d"),
                end_date=end.strftime("%Y%m%d"))
        if df is None or len(df) < 30:
            return None
        out = pd.DataFrame({
            "date": pd.to_datetime(df["日期"]),
            "close": pd.to_numeric(df["收盘价"], errors="coerce"),
            "high": pd.to_numeric(df["最高价"], errors="coerce"),
            "low": pd.to_numeric(df["最低价"], errors="coerce"),
            "volume": pd.to_numeric(df["成交量"], errors="coerce"),
            "amount": pd.to_numeric(df["成交额"], errors="coerce"),
        }).dropna().tail(140).reset_index(drop=True)
        if len(out) < 30:
            return None
        data_mod.json_cache_set(key, [[d.strftime("%Y-%m-%d"), float(cc), float(hh),
                                       float(ll), float(vv), float(aa)]
                                      for d, cc, hh, ll, vv, aa in
                                      zip(out["date"], out["close"], out["high"],
                                          out["low"], out["volume"], out["amount"])])
        return out
    except Exception:  # noqa: BLE001
        return None


def _ind14(df: pd.DataFrame) -> tuple[list[int], list[int]]:
    """14 项指标在 (昨日, 今日) 的方向（+1 多 / -1 空 / 0 中性）。

    指标：MACD、MA20趋势、MA5/10、MA20/60、RSI14、KDJ、CCI20、MFI14、
    OBV、CMF20、DMI14、唐奇安20位置、布林%B、ROC10——全部基础量价自算
    （不用 pandas-ta，90 个行业逐个算要快）。
    """
    c = df["close"].astype(float)
    h, l, v = (df["high"].astype(float), df["low"].astype(float),
               df["volume"].astype(float))
    cv = c.values

    def ma(s, n):
        return s.rolling(n).mean().values

    dif = (c.ewm(span=12, adjust=False).mean() - c.ewm(span=26, adjust=False).mean())
    dea = dif.ewm(span=9, adjust=False).mean()
    rsi_delta = c.diff()
    rsi = 100 - 100 / (1 + rsi_delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
                       / (-rsi_delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
                       .replace(0, np.nan))
    low9, high9 = l.rolling(9).min(), h.rolling(9).max()
    rsv = (c - low9) / (high9 - low9).replace(0, np.nan) * 100
    kk = rsv.ewm(alpha=1 / 3, adjust=False).mean()
    dd = kk.ewm(alpha=1 / 3, adjust=False).mean()
    tp = (h + l + c) / 3
    cci = (tp - tp.rolling(20).mean()) / (0.015 * tp.rolling(20)
                                          .apply(lambda x: np.mean(np.abs(x - x.mean())), raw=True))
    mfm = ((c - l) - (h - c)) / (h - l).replace(0, np.nan)
    mfv = mfm * v
    mfi = 100 - 100 / (1 + mfv.clip(lower=0).rolling(14).sum()
                       / (-mfv.clip(upper=0)).rolling(14).sum().replace(0, np.nan))
    obv = (np.sign(c.diff().fillna(0)) * v).cumsum()
    cmf = mfv.rolling(20).sum() / v.rolling(20).sum().replace(0, np.nan)
    # DMI（Wilder 平滑用 ewm 近似）
    up = h.diff().clip(lower=0)
    dn = -l.diff().clip(upper=0)
    pdm = pd.Series(np.where((up > dn) & (up > 0), up, 0.0), index=df.index)
    mdm = pd.Series(np.where((dn > up) & (dn > 0), dn, 0.0), index=df.index)
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    atrw = tr.ewm(alpha=1 / 14, adjust=False).mean().replace(0, np.nan)
    pdi = 100 * pdm.ewm(alpha=1 / 14, adjust=False).mean() / atrw
    mdi = 100 * mdm.ewm(alpha=1 / 14, adjust=False).mean() / atrw
    dc_pos = (c - l.rolling(20).min()) / (h.rolling(20).max() - l.rolling(20).min()).replace(0, np.nan)
    mid20 = c.rolling(20).mean()
    bb = (c - (mid20 - 2 * c.rolling(20).std())) / (4 * c.rolling(20).std()).replace(0, np.nan)
    roc = c / c.shift(10) - 1

    def sgn_series(s):
        return np.where(s > 0, 1, np.where(s < 0, -1, 0))

    series = [
        sgn_series((dif - dea).values),
        np.where(cv > ma(c, 20), 1, -1),
        np.where(ma(c, 5) > ma(c, 10), 1, -1),
        np.where(ma(c, 20) > ma(c, 60), 1, -1),
        np.where(rsi.values > 50, 1, np.where(rsi.values < 50, -1, 0)),
        np.where(kk.values > dd.values, 1, -1),
        sgn_series(cci.values),
        np.where(mfi.values > 50, 1, np.where(mfi.values < 50, -1, 0)),
        np.where(obv.values > obv.rolling(20).mean().values, 1, -1),
        sgn_series(cmf.values),
        np.where(pdi.values > mdi.values, 1, -1),
        np.where(dc_pos.values > 0.5, 1, np.where(dc_pos.values < 0.5, -1, 0)),
        np.where(bb.values > 0.5, 1, np.where(bb.values < 0.5, -1, 0)),
        sgn_series(roc.values),
    ]
    today = [int(s[-1]) if not np.isnan(s[-1]) else 0 for s in series]
    yday = [int(s[-2]) if len(s) >= 2 and not np.isnan(s[-2]) else 0 for s in series]
    return yday, today


def _advice(state: str, zone: str | None) -> str:
    if state == "空头":
        return "规避（高位+空头）" if zone == "高位" else "趋势向下，建议观望或规避"
    if state == "偏弱":
        return "偏弱观望，等转强信号"
    if state == "中性":
        return "低位震荡，等指标转多后再动手" if zone == "低位" \
            else "方向不明，等待指数选择方向后再动手"
    # 多头 / 偏强
    if zone == "低位":
        return "结构性机会为主，回踩低吸，控制仓位"
    if zone == "高位":
        return "高位强势，防冲高回落，不追高"
    return "顺势参与，控制仓位"


def sector_overview() -> dict:
    """行业指数概览：全部同花顺行业的五因子评分 + 位置 + 共振 + 建议。"""
    rows = _summary()
    if not rows:
        return {"industries": [], "top10": [], "avoid5": [],
                "generated_at": datetime.now(_TZ).strftime("%Y-%m-%d %H:%M"),
                "source": "缺失", "note": "同花顺行业汇总未取到"}
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=8) as ex:
        series_map = dict(zip([r["industry"] for r in rows],
                              ex.map(_industry_series, [r["industry"] for r in rows])))
    nets = sorted((r["net_yi"] for r in rows), reverse=True)
    amts = sorted((r.get("amount_yi") or 0 for r in rows), reverse=True)
    out = []
    for r in rows:
        total = r["up"] + r["down"]
        up_ratio = r["up"] / total if total else 0.0
        rank_frac = nets.index(r["net_yi"]) / max(len(nets) - 1, 1)
        f_fund = 25 * (1 - rank_frac)
        f_br = _interp(up_ratio * 100, [(20, 0), (40, 8), (50, 13), (60, 18),
                                        (75, 23), (90, 25)]) * 20 / 25
        df = series_map.get(r["industry"])
        ok = df is not None and len(df) >= 65
        chg20 = pos = None
        bull14 = tb = tk = None
        if ok:
            cv = df["close"].astype(float)
            chg20 = round((float(cv.iloc[-1]) / float(cv.iloc[-22]) - 1) * 100, 2) \
                if len(df) >= 22 else None
            seg = df.tail(120)
            lo, hi = float(seg["low"].min()), float(seg["high"].max())
            pos = (float(cv.iloc[-1]) - lo) / max(hi - lo, 1e-9)
            try:
                yday, today = _ind14(df)
                bull14 = sum(1 for x in today if x > 0)
                tb = sum(1 for a, b in zip(yday, today) if a <= 0 < b)
                tk = sum(1 for a, b in zip(yday, today) if a >= 0 > b)
            except Exception:  # noqa: BLE001
                bull14 = tb = tk = None
            amt = df["amount"].astype(float)
            vol_ratio = float(amt.iloc[-1]) / max(float(amt.tail(21).iloc[:-1].mean()), 1e-9) \
                if len(amt) >= 21 else None
            f_vol = _interp(vol_ratio, [(0.6, 2), (0.8, 5), (1.0, 8), (1.3, 11),
                                        (1.8, 14), (2.5, 15)]) if vol_ratio else 7.5
            f_pos = _interp(pos, [(0, 15), (0.25, 15), (0.45, 12), (0.65, 9),
                                  (0.85, 5), (1.0, 2)])
            f_mom = 0.5 * _interp(r["chg"], [(-3, 0), (-1, 6), (0, 11), (1.5, 17),
                                             (3, 21), (5, 25)]) \
                + 0.5 * _interp(chg20 if chg20 is not None else 0,
                                [(-10, 0), (-3, 6), (0, 11), (5, 17), (10, 21), (20, 25)])
        else:
            amt_rank = amts.index(r.get("amount_yi") or 0) / max(len(amts) - 1, 1)
            f_vol = 15 * (1 - amt_rank)
            f_pos = 7.5  # 位置缺失给中值并标注
            f_mom = _interp(r["chg"], [(-3, 0), (-1, 6), (0, 11), (1.5, 17),
                                       (3, 21), (5, 25)])
        score = int(round(f_mom + f_fund + f_br + f_vol + f_pos))
        state = ("多头" if score >= 70 else "偏强" if score >= 55 else
                 "中性" if score >= 45 else "偏弱" if score >= 30 else "空头")
        # 位置分档与工作台一致：近120日分位 <33 低位 / <67 中位 / 其余高位
        zone = None if pos is None else ("低位" if pos < 0.33 else
                                         "中位" if pos < 0.67 else "高位")
        out.append({
            "industry": r["industry"], "score": score, "state": state,
            "chg": r["chg"], "chg20": chg20,
            "pos": round(pos, 2) if pos is not None else None, "pos_zone": zone,
            "bull14": bull14, "turned_bull": tb, "turned_bear": tk,
            # 共振（同步轮）：14 项指标中偏多计数，与工作台「x/多」同式
            "resonance": f"{bull14}/14多" if bull14 is not None else None,
            "net_yi": r["net_yi"], "up_ratio": round(up_ratio * 100, 1),
            "advice": _advice(state, zone) + "（规则模板）",
            "series_ok": bool(ok),
            "factors": {"mom": round(f_mom, 1), "fund": round(f_fund, 1),
                        "breadth": round(f_br, 1), "vol": round(f_vol, 1),
                        "pos": round(f_pos, 1)},
        })
    out.sort(key=lambda x: -x["score"])
    states = {}
    for x in out:
        states[x["state"]] = states.get(x["state"], 0) + 1
    return {"industries": out, "top10": out[:10], "avoid5": out[-5:][::-1],
            "states": states, "total": len(out),
            "generated_at": datetime.now(_TZ).strftime("%Y-%m-%d %H:%M"),
            "source": "同花顺行业汇总 + 同花顺行业指数日K（AKShare）",
            "note": ("同花顺行业口径（群友版为申万口径，不冒充）；五因子权重："
                     "动量25/资金25/广度20/量能15/位置15；指数序列取不到的行业"
                     "位置与14指标共振标注缺失（series_ok=false）")}


if __name__ == "__main__":
    import json
    import sys

    if len(sys.argv) > 1 and sys.argv[1] == "overview":
        print(json.dumps(sector_overview(), ensure_ascii=False, indent=1)[:3000])
    else:
        print(json.dumps(sector_decisions(), ensure_ascii=False, indent=1))
