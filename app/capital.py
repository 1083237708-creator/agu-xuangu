"""资金证据（v2 新增）：个股资金分 + 板块资金前排判断，全部免费源、口径必标。

个股主力口径（新浪 MoneyFlow 日度数据，a-stock-data 技能验证过的备胎路线）：
- 超大单净额 r0_net 与净占比 r0_ratio（新浪分档：超大单为单笔大额档），
  取最近 3/5/10 个交易日 r0_ratio 均值打分（分段线性，见 _ratio_score 阈值表），
  权重 3日 0.5 / 5日 0.3 / 10日 0.2。净额绝对值同步输出（亿元）。
- 新浪失败时降级：同花顺个股资金流全表（仅建站预热时拉取并缓存）当日
  净额/成交额比打分；再失败则资金分=None（缺失，共振按中性，不编造）。
- 东财个股主力流本机有 502/限流史，本模块不用东财个股口径，不写估算值。

量价证据（腾讯快照 + 本地日线）：换手率（腾讯字段38）、量比（当日量/前5日均量，
日线自算）、成交额 60 日分位（日线 收盘×成交量 近似，标注近似口径）。

板块口径（同花顺）：stock_fund_flow_industry_ths 行业资金流（净额，亿元），
个股所属行业优先东财个股信息（AKShare stock_individual_info_em），失败降级
巨潮公司概况（证监会行业，与同花顺行业名口径不一致时只报行业名、不套排名）。
行业名与同花顺 90 行业做精确→去后缀→前缀三级匹配。
"""
from __future__ import annotations

import json
import time
from datetime import datetime
from zoneinfo import ZoneInfo

_TZ = ZoneInfo("Asia/Shanghai")

import requests

from . import data as data_mod

_SINA_H = {"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn/"}
_QQ_H = {"Referer": "https://gu.qq.com/", "User-Agent": "Mozilla/5.0"}
CACHE_TTL = 6 * 3600
IND_TTL = 7 * 24 * 3600  # 个股行业变动慢，缓存 7 天


def _interp(x, table):
    if x is None:
        return None
    if x <= table[0][0]:
        return float(table[0][1])
    for (x0, y0), (x1, y1) in zip(table, table[1:]):
        if x <= x1:
            return y0 + (y1 - y0) * (x - x0) / max(x1 - x0, 1e-9)
    return float(table[-1][1])


# 超大单净占比（%）均值 → 分：持续大额净买入为强，净卖出为弱
_R0_TABLE = [(-2.0, 15), (-1.0, 28), (-0.3, 40), (0.0, 50), (0.3, 60),
             (1.0, 72), (2.0, 85), (3.5, 95)]
# 同花顺当日净额/成交额（%）→ 分（单日口径，波动大，分值收敛）
_THSD_TABLE = [(-8, 18), (-4, 30), (-1.5, 42), (0, 50), (1.5, 60), (4, 74), (8, 88)]


def sina_flow(code: str, days: int = 15) -> list[dict] | None:
    """新浪日度资金流（倒序，最新在前）：[{date, r0_net, r0_ratio, net, net_ratio}]。"""
    plain = str(code)[-6:]
    pre = ("sh" if plain.startswith(("6", "9")) else "sz") + plain
    url = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
           f"MoneyFlow.ssl_qsfx_zjlrqs?page=1&num={days}&sort=opendate&asc=0&daima={pre}")
    try:
        t = requests.get(url, headers=_SINA_H, timeout=15).text
        arr = json.loads(t[t.index("["):t.rindex("]") + 1])
        out = []
        for x in arr:
            out.append({
                "date": x.get("opendate"),
                "r0_net": float(x.get("r0_net") or 0),
                "r0_ratio": float(x.get("r0_ratio") or 0) * 100,
                "net": float(x.get("netamount") or 0),
                "net_ratio": float(x.get("ratioamount") or 0) * 100,
            })
        return out or None
    except Exception:  # noqa: BLE001
        return None


def _window(rows: list[dict], n: int, key: str) -> float | None:
    seg = rows[:n]
    if len(seg) < max(2, n - 2):
        return None
    return sum(r[key] for r in seg)


def sector_ranking(force: bool = False) -> list[dict] | None:
    """同花顺行业资金流排名（按净额降序）：[{rank, industry, net_yi, chg, leader}]。"""
    if not force:
        cached = data_mod.json_cache_get("ths_industry", CACHE_TTL)
        if cached is not None:
            return cached
    try:
        import akshare as ak

        df = ak.stock_fund_flow_industry_ths(symbol="即时")
        rows = []
        for r in df.to_dict("records"):
            rows.append({"industry": str(r.get("行业", "")),
                         "net_yi": round(float(r.get("净额") or 0), 2),
                         "chg": float(r.get("行业-涨跌幅") or 0),
                         "leader": str(r.get("领涨股", ""))})
        rows.sort(key=lambda x: -x["net_yi"])
        for i, r in enumerate(rows):
            r["rank"] = i + 1
        data_mod.json_cache_set("ths_industry", rows)
        return rows
    except Exception:  # noqa: BLE001
        return None


def warm_ths_individual() -> bool:
    """拉同花顺个股资金流全表（约 90 秒）存缓存，供新浪失败时降级。建站主进程调用。"""
    if data_mod.json_cache_get("ths_indiv", CACHE_TTL) is not None:
        return True
    try:
        import akshare as ak

        df = ak.stock_fund_flow_individual_ths(symbol="即时")

        def yi(s):
            s = str(s).replace(",", "")
            try:
                if s.endswith("亿"):
                    return float(s[:-1])
                if s.endswith("万"):
                    return float(s[:-1]) / 10000
                return float(s) / 1e8
            except Exception:  # noqa: BLE001
                return None

        out = {}
        for r in df.to_dict("records"):
            code = str(r.get("股票代码", "")).zfill(6)
            net, amt = yi(r.get("净额")), yi(r.get("成交额"))
            if net is not None and amt:
                out[code] = {"net_yi": round(net, 3), "amt_yi": round(amt, 2),
                             "ratio": round(net / amt * 100, 2)}
        data_mod.json_cache_set("ths_indiv", out)
        return bool(out)
    except Exception:  # noqa: BLE001
        return False


def _ths_indiv(code: str) -> dict | None:
    cached = data_mod.json_cache_get("ths_indiv", CACHE_TTL)
    if not cached:
        return None
    return cached.get(str(code)[-6:])


# 东财 F10 行业名 → 同花顺行业名 的常见别名（口径差对齐用）
_EM_ALIAS = {"电子元件": "元件", "通讯设备": "通信设备", "软件服务": "软件开发",
             "生物制药": "生物制品", "互联网信息服务": "互联网电商",
             "通讯行业": "通信设备", "电器行业": "白色家电", "电子器件": "元件"}


def _emweb_industry(plain: str) -> str | None:
    """东财 F10 公司概况（emweb 子域，本机可用；push2 主域的个股信息接口 502 故不用）。"""
    code = ("SH" if plain.startswith(("6", "9")) else "SZ") + plain
    try:
        r = requests.get("https://emweb.securities.eastmoney.com/PC_HSF10/"
                         "CompanySurvey/CompanySurveyAjax",
                         params={"code": code},
                         headers={"User-Agent": "Mozilla/5.0",
                                  "Referer": "https://emweb.securities.eastmoney.com/"},
                         timeout=12)
        jb = r.json().get("jbzl") or []
        if isinstance(jb, list):
            jb = jb[0] if jb else {}
        return str(jb.get("sshy")) if jb.get("sshy") else None
    except Exception:  # noqa: BLE001
        return None


def stock_industry(code: str) -> tuple[str | None, str]:
    """个股所属行业：(行业名, 口径)。东财F10(emweb) → 东财个股信息 → 巨潮概况，7 天缓存。"""
    plain = str(code)[-6:]
    key = f"ind_{plain}"
    cached = data_mod.json_cache_get(key, IND_TTL)
    if cached:
        return cached.get("industry"), cached.get("caliber", "")
    industry, caliber = None, ""
    ind = _emweb_industry(plain)
    if ind:
        industry, caliber = ind, "东财F10行业（emweb）"
    if not industry:
        try:
            import akshare as ak

            df = ak.stock_individual_info_em(symbol=plain)
            kv = dict(zip(df["item"], df["value"]))
            if kv.get("行业"):
                industry, caliber = str(kv["行业"]), "东财个股信息"
        except Exception:  # noqa: BLE001
            pass
    if not industry:
        try:
            import akshare as ak

            df = ak.stock_profile_cninfo(symbol=plain)
            if df is not None and len(df) and str(df.iloc[0].get("所属行业", "")):
                industry = str(df.iloc[0]["所属行业"])
                caliber = "巨潮公司概况（证监会行业，与同花顺口径可能不一致）"
        except Exception:  # noqa: BLE001
            pass
    if industry:
        data_mod.json_cache_set(key, {"industry": industry, "caliber": caliber})
    return industry, caliber


def _match_industry(name: str | None, ranking: list[dict]) -> dict | None:
    """行业名 → 同花顺排名行：精确 → 去后缀（Ⅱ/Ⅲ/股份等）→ 前缀互含。"""
    if not name or not ranking:
        return None
    names = {r["industry"]: r for r in ranking}
    if name in names:
        return names[name]
    alias = _EM_ALIAS.get(name)
    if alias and alias in names:
        return names[alias]
    import re

    stripped = re.sub(r"行业$", "", _EM_ALIAS.get(name, name))
    if stripped in names:
        return names[stripped]
    base = re.sub(r"[ⅡⅢIV]+$", "", stripped)
    if base in names:
        return names[base]
    for ind, row in names.items():
        b = re.sub(r"[ⅡⅢIV]+$", "", ind)
        if b and (base.startswith(b) or b.startswith(base)):
            return row
    return None


def _quote_extra(symbol: str) -> dict:
    """腾讯快照补充字段：成交额（万元，字段37）/ 换手率%（字段38）。

    超时只给 4 秒快速失败：本机共享出口下单股行情接口曾出现 10 秒超时，
    换手率属可缺失证据，不值得在单只股票上久等（失败即该项缺失，不编造）。"""
    try:
        r = requests.get(f"https://qt.gtimg.cn/q={symbol}", headers=_QQ_H, timeout=4)
        parts = r.content.decode("gbk", errors="ignore").split("~")
        return {"amount_wan": float(parts[37]) if len(parts) > 37 and parts[37] else None,
                "turnover": float(parts[38]) if len(parts) > 38 and parts[38] else None}
    except Exception:  # noqa: BLE001
        return {"amount_wan": None, "turnover": None}


def stock_capital(code: str, df=None) -> dict:
    """个股资金证据：{score, dir, sina, vol, sector, evidence, source}。

    score 为 None 表示资金数据缺失（新浪与同花顺降级均失败），共振按中性处理。
    """
    symbol = data_mod.normalize(code)
    plain = symbol[2:]
    ev: list[str] = []
    score = None
    sina_info = None

    rows = sina_flow(plain)
    if rows:
        latest = rows[0]["date"]
        w = {}
        for n in (3, 5, 10):
            seg = rows[:n]
            if len(seg) >= max(2, n - 2):
                w[n] = {"r0_net_yi": round(sum(r["r0_net"] for r in seg) / 1e8, 2),
                        "r0_ratio_avg": round(sum(r["r0_ratio"] for r in seg) / len(seg), 2),
                        "net_yi": round(sum(r["net"] for r in seg) / 1e8, 2)}
        if 3 in w:
            parts = [(0.5, _interp(w[3]["r0_ratio_avg"], _R0_TABLE))]
            tot_w = 0.5
            for n, wt in ((5, 0.3), (10, 0.2)):
                if n in w:
                    parts.append((wt, _interp(w[n]["r0_ratio_avg"], _R0_TABLE)))
                    tot_w += wt
            score = int(round(sum(wt * s for wt, s in parts) / tot_w))
            sina_info = {"latest_date": latest, "windows": w}
            for n in (3, 5, 10):
                if n in w:
                    ev.append(f"新浪超大单 {n}日净额 {w[n]['r0_net_yi']:+.2f} 亿、"
                              f"净占比均值 {w[n]['r0_ratio_avg']:+.2f}%（新浪日度分档口径，截至 {latest}）")
        else:
            ev.append("新浪资金流天数不足，超大单窗口不完整")
    if score is None:
        ths = _ths_indiv(plain)
        if ths:
            score = int(round(_interp(ths["ratio"], _THSD_TABLE)))
            ev.append(f"同花顺当日资金净额 {ths['net_yi']:+.2f} 亿、净占比 {ths['ratio']:+.2f}%"
                      f"（同花顺口径，新浪源缺失时降级）")
        else:
            ev.append("资金流缺失：新浪日度资金流与同花顺个股资金流均未取到（不编造）")

    # 量价证据
    vol_info = {}
    q = _quote_extra(symbol)
    if q["turnover"] is not None:
        vol_info["turnover"] = q["turnover"]
        ev.append(f"换手率 {q['turnover']:.2f}%（腾讯快照）")
    if df is not None and len(df) >= 61:
        try:
            vols = df["volume"].astype(float)
            vr = float(vols.iloc[-1]) / float(vols.iloc[-6:-1].mean())
            amounts = (df["close"].astype(float) * vols).tail(60)
            pct = round(float((amounts <= amounts.iloc[-1]).mean()) * 100, 0)
            vol_info.update({"vol_ratio5": round(vr, 2), "amount_pct60": pct})
            ev.append(f"量比 {vr:.2f}（当日量/前5日均量，日线自算）；"
                      f"成交额处近60日 {pct:.0f} 分位（收盘×量近似口径）")
        except Exception:  # noqa: BLE001
            pass

    # 板块资金
    sector = None
    industry, caliber = stock_industry(plain)
    ranking = sector_ranking()
    if industry:
        row = _match_industry(industry, ranking) if ranking else None
        if row:
            sector = {"industry": row["industry"], "rank": row["rank"],
                      "total": len(ranking), "net_yi": row["net_yi"],
                      "chg": row["chg"], "in_top10": row["rank"] <= 10,
                      "caliber": f"同花顺行业资金流；个股行业={industry}（{caliber}）"}
            ev.append(f"所属板块「{row['industry']}」同花顺资金净额 {row['net_yi']:+.2f} 亿、"
                      f"排第 {row['rank']}/{len(ranking)} 位"
                      + ("（资金前排）" if row["rank"] <= 10 else ""))
        else:
            sector = {"industry": industry, "rank": None, "total": len(ranking) if ranking else None,
                      "net_yi": None, "chg": None, "in_top10": False,
                      "caliber": f"行业={industry}（{caliber}），未匹配到同花顺排名"}
            ev.append(f"所属行业 {industry}（{caliber}），同花顺板块资金排名未匹配/缺失")
    else:
        ev.append("所属行业缺失（东财个股信息与巨潮概况均未取到）")

    d = None
    if score is not None:
        d = 1 if score >= 58 else (-1 if score <= 42 else 0)
    return {"score": score, "dir": d, "sina": sina_info, "vol": vol_info,
            "sector": sector, "evidence": ev,
            "source": "新浪MoneyFlow日度分档（超大单）+ 同花顺行业资金流 + 腾讯快照",
            "generated_at": datetime.now(_TZ).strftime("%Y-%m-%d %H:%M")}


if __name__ == "__main__":
    import sys

    print(json.dumps(stock_capital(sys.argv[1] if len(sys.argv) > 1 else "600183"),
                     ensure_ascii=False, indent=1))
