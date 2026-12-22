"""情绪三模块（mood.json）：短线情绪温度计 + 中长期估值-情绪 + 小分项。

用户 2026-12-09 批准接入（评估 ten-agent / 股叉叉 / charlespai / 领图
四家公开方法论后自建，全部免费公开源，取不到标缺失、绝不编造）：

模块一 短线情绪温度计（ten-agent 固定阈值法，本站口径公示）：
  温度 0-100 = 涨停家数档×40% + 连板家数（≥2板）档×40% + 炸板率
  反向档×20%，三档均为固定阈值分段线性插值（非滚动分位）；五阶段
  冰点<20 / 低迷<40 / 中性<60 / 回暖<80 / 过热≥80。定位明示：
  「情绪状态描述，非择时信号」。
  涨停家数口径：东财涨停池全市场（含 ST/科创/创业），剔除上市未满
  约 12 个交易日次新（上市日期距数据日 <18 个自然日近似，仿
  ten-agent）与名称 N/C 开头新股；与第三方站数字有细微差异属口径
  差异，页面注明。赚钱效应细分：晋级率分档（1进2…5进6+，昨日涨停
  池×今日涨停池实算）、昨日涨停今日溢价/红盘率、高位断板表（昨
  ≥3 板今日未涨停）、昨炸板今表现（靠本站逐日积累的昨日炸板名单
  + 腾讯行情，上线次日起可用）、连板天梯。
模块二 中长期估值-情绪（charlespai 公开方法论）：
  股债性价比 ERP = 100÷中证全指滚动 PE（中证指数官网市盈率2）
  − 10 年国债收益率（东财中美国债收益率）；官方 PE 仅发布近
  20 日，长历史分位靠本站逐日积累（种子 = 官方近 20 日真实值），
  积累不足时分位标「积累中」。宽基 PE/PB 历史分位走乐咕乐股
  （AKShare stock_index_pe_lg / stock_index_pb_lg，月频长历史）。
  简化恐贪三维：QVIX（300ETF 期权隐波，近 3 年分位反向计分）、
  融资买入占比（两市融资买入额/两市成交额，交易所官方，分位靠
  本站积累）、创新高占比（收盘创近 130 日新高股票数占比，本站
  K 线覆盖期口径——非严格 52 周，页面明示；分位靠本站积累）。
  各维分位齐备才计入合成，缺失维度如实标注、不凑数。
模块三 小分项：涨停原因计票 + 题材集中度 HHI（zzshare 板块归属
  计票，一股可计入多题材；zzshare 不可用时降级为涨停池所属行业
  计票并注明）、龙虎榜净买额（AKShare stock_lhb_detail_em 按日
  汇总）、两融余额 5 日变化率（交易所官方两融汇总）。

历史积累：温度/ERP/恐贪分项每日盘后落盘进 mood.json 自身（构建时
由调用方把线上上一版 mood.json 传回 prev_doc 合并），温度档条件
收益回溯（各阶段后中证1000/沪深300 的 5/10/20 日表现）随积累
天数增长逐步可用，不足时标「历史积累中」+ 已积累天数。
"""
from __future__ import annotations

import time
from collections import Counter
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

_TZ = ZoneInfo("Asia/Shanghai")

try:
    from app.tradedate import expected_trade_date, now_cst, resolve_pool
except ImportError:  # 直接以脚本方式运行 app/mood.py 时
    from tradedate import expected_trade_date, now_cst, resolve_pool  # type: ignore


def _r2(x) -> float | None:
    if x is None:
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return round(v, 2) if v == v else None


def _interp(x, table):
    """分段线性插值（与 app.sentiment 同实现）。"""
    if x is None:
        return None
    if x <= table[0][0]:
        return float(table[0][1])
    for (x0, y0), (x1, y1) in zip(table, table[1:]):
        if x <= x1:
            return y0 + (y1 - y0) * (x - x0) / max(x1 - x0, 1e-9)
    return float(table[-1][1])


def _pct_rank(values: list[float], x: float) -> float | None:
    """x 在 values 中的分位（≤x 的占比×100）。"""
    vals = [v for v in values if v is not None]
    if not vals:
        return None
    return round(sum(1 for v in vals if v <= x) / len(vals) * 100, 1)


# ---------------------------------------------------------------- 次新名单
_LISTING_CACHE: dict[str, date] = {}
_LISTING_OK = False


def _listing_map() -> dict[str, date]:
    """全市场上市日期（沪/深/北交易所名单，AKShare 封装），进程内缓存。

    失败返回空表（次新剔除自动降级为仅 N/C 名称剔除，口径行注明）。
    """
    global _LISTING_OK
    if _LISTING_CACHE:
        return _LISTING_CACHE
    try:
        import akshare as ak

        def _put(code, dstr):
            try:
                c = str(code).strip().zfill(6)
                d = datetime.strptime(str(dstr)[:10], "%Y-%m-%d").date()
                if c and c not in _LISTING_CACHE:
                    _LISTING_CACHE[c] = d
            except Exception:  # noqa: BLE001
                pass

        for sym in ("主板A股", "科创板"):
            try:
                df = ak.stock_info_sh_name_code(symbol=sym)
                for _, r in df.iterrows():
                    _put(r.get("证券代码"), r.get("上市日期"))
            except Exception:  # noqa: BLE001
                pass
        try:
            df = ak.stock_info_sz_name_code(symbol="A股列表")
            for _, r in df.iterrows():
                _put(r.get("A股代码"), r.get("A股上市日期"))
        except Exception:  # noqa: BLE001
            pass
        try:
            df = ak.stock_info_bj_name_code()
            for _, r in df.iterrows():
                _put(r.get("证券代码"), r.get("上市日期"))
        except Exception:  # noqa: BLE001
            pass
        _LISTING_OK = len(_LISTING_CACHE) > 3000
    except Exception:  # noqa: BLE001
        pass
    return _LISTING_CACHE


def _is_new_stock(code: str, name: str, eff: date, lmap: dict) -> bool:
    if name[:1] in ("N", "C"):
        return True
    d = lmap.get(code)
    if d is not None and (eff - d).days < 18:
        return True
    return False


# ---------------------------------------------------------------- 四池（AKShare）
def _ak_pools(eff_str: str) -> dict | None:
    """AKShare 东财涨停池族拉当日四池；涨停池为空/失败返回 None。"""
    import akshare as ak

    def rows(fn, **kw):
        try:
            df = fn(**kw)
            if df is None:
                return []
            return df.to_dict("records")
        except Exception:  # noqa: BLE001
            return []

    zt_raw = rows(ak.stock_zt_pool_em, date=eff_str)
    if not zt_raw:
        return None
    zt = [{"code": str(r.get("代码", "")).zfill(6),
           "name": str(r.get("名称", "")).replace(" ", ""),
           "chg": float(r.get("涨跌幅") or 0),
           "lbc": int(r.get("连板数") or 1),
           "fund": float(r.get("封板资金") or 0),
           "fbt": r.get("首次封板时间"),
           "industry": str(r.get("所属行业", "") or "")}
          for r in zt_raw]
    zb = [{"code": str(r.get("代码", "")).zfill(6),
           "name": str(r.get("名称", "")).replace(" ", ""),
           "chg": float(r.get("涨跌幅") or 0)}
          for r in rows(ak.stock_zt_pool_zbgc_em, date=eff_str)]
    dt = rows(ak.stock_zt_pool_dtgc_em, date=eff_str)
    prev = [{"code": str(r.get("代码", "")).zfill(6),
             "name": str(r.get("名称", "")).replace(" ", ""),
             "chg": float(r.get("涨跌幅") or 0),
             "ylbc": int(r.get("昨日连板数") or 1)}
            for r in rows(ak.stock_zt_pool_previous_em, date=eff_str)]
    return {"zt": zt, "zb": zb, "dt_n": len(dt) if dt else None,
            "prev": prev, "source": "AKShare 东财涨停池族"}


def _push2ex_pools(eff_str: str) -> dict | None:
    """兜底：本站既有 push2ex 直连四池（app.sentiment 归一化行）。"""
    try:
        from app.sentiment import fetch_pools

        p = fetch_pools(eff_str)
        if not p["zt"]["rows"]:
            return None
        return {"zt": p["zt"]["rows"], "zb": p["zb"]["rows"],
                "dt_n": p["dt"]["tc"], "prev": p["prev"]["rows"],
                "source": "东财 push2ex 四池直连（AKShare 兜底通道）"}
    except Exception:  # noqa: BLE001
        return None


def _find_pools(now: datetime | None = None, fetch_fn=None):
    """预期交易日闸门 + 池内容回验后取四池（2026-12-22 定版）。

    旧实现从 date.today() 向前找第一个非空池就把请求日期写成 eff，
    盘前构建把昨日池标成今日。现走 app.tradedate.resolve_pool：
    CST 工作日 ≥09:25 才预期今日；请求池与上一交易日池代码集/封板
    时间相同判定旧池冒充、eff 回退标 stale；回验不到标
    verified=False。返回 (pools|None, eff_iso|None, meta)。
    fetch_fn(ds_str)->pools|None 可注入（测试构造昨池冒充场景）。
    """
    fetch = fetch_fn or (lambda ds: _ak_pools(ds) or _push2ex_pools(ds))
    pools, eff_d, meta = resolve_pool(
        lambda d: fetch(d.strftime("%Y%m%d")),
        lambda p: p.get("zt") or [],
        now=now)
    return pools, (eff_d.isoformat() if eff_d else None), meta


def _tencent_chg(codes: list[str]) -> dict[str, float]:
    """腾讯批量行情取涨跌幅 {code6: chg%}（昨炸板今表现用）。"""
    import requests
    from concurrent.futures import ThreadPoolExecutor

    out: dict[str, float] = {}
    if not codes:
        return out
    syms = [("sh" + c if c[0] in "69" else "sz" + c) for c in codes]
    hdr = {"Referer": "https://gu.qq.com/", "User-Agent": "Mozilla/5.0"}

    def one(batch):
        try:
            r = requests.get("https://qt.gtimg.cn/q=" + ",".join(batch),
                             headers=hdr, timeout=20)
            text = r.content.decode("gbk", errors="ignore")
            res = {}
            for line in text.split(";"):
                line = line.strip()
                if not line.startswith("v_") or '="' not in line:
                    continue
                sym = line[2:line.index("=")]
                parts = line[line.index('="') + 2:].rstrip('"').split("~")
                if len(parts) > 32:
                    try:
                        res[sym[2:]] = float(parts[32])
                    except Exception:  # noqa: BLE001
                        pass
            return res
        except Exception:  # noqa: BLE001
            return {}

    batches = [syms[i:i + 80] for i in range(0, len(syms), 80)]
    with ThreadPoolExecutor(max_workers=8) as ex:
        for part in ex.map(one, batches):
            out.update(part)
    return out


# ---------------------------------------------------------------- 模块一
# 固定阈值档（0-100 分段线性插值）：本站口径，仿 ten-agent 固定阈值法
_ZT_BAND = [(0, 0), (20, 15), (35, 30), (50, 45), (65, 58), (80, 70),
            (100, 82), (120, 92), (150, 100)]
_GE2_BAND = [(0, 0), (3, 18), (6, 35), (10, 50), (15, 63), (20, 74),
             (28, 85), (38, 93), (50, 100)]
_ZB_BAND = [(0, 100), (10, 90), (20, 76), (30, 62), (40, 48), (50, 34),
            (60, 20), (70, 8), (100, 0)]
_STAGES = [(20, "冰点"), (40, "低迷"), (60, "中性"), (80, "回暖"),
           (101, "过热")]


def _stage_of(temp: float) -> str:
    for hi, name in _STAGES:
        if temp < hi:
            return name
    return "过热"


def _five_stage(th: dict) -> dict:
    """情绪周期五阶段判定（2026-12-10 同步轮，口径同血洗上证工作台）：
    冰点/启动（发酵）/高潮/分歧/退潮，依据涨停/跌停/炸板率/连板高度/
    昨日涨停今日溢价，缺的标缺失。与温度计并存：温度计看强弱数值，
    五阶段看周期位置。规则模板，非择时指令。"""
    zt, dt = th.get("zt_n"), th.get("dt_n")
    zb, max_lbc = th.get("zb_rate"), th.get("max_lbc")
    prev = (th.get("money") or {}).get("prev_avg_chg")
    temp = th.get("temp")
    if zt is None and temp is None:
        stage, advice = "无法判定", "涨停家数与温度均缺失，暂不判定（规则模板）"
    elif (temp is not None and temp <= 25) or (zt is not None and zt < 25) \
            or (dt is not None and dt >= 30):
        stage, advice = "冰点", "冰点期，轻仓观察、等首板与连板梯队修复（规则模板）"
    elif zt is not None and zt >= 90 and max_lbc is not None \
            and max_lbc >= 6 and (zb is None or zb < 30):
        stage, advice = "高潮", "高潮期，赚钱效应强但追高风险大，留意炸板率抬升（规则模板）"
    elif (prev is not None and prev < -1) \
            or (dt is not None and dt >= 15 and zt is not None and zt < 50) \
            or (zb is not None and zb >= 45 and prev is not None and prev < 0):
        stage, advice = "退潮", "退潮期，昨日涨停溢价转负/跌停增多，防守为主（规则模板）"
    elif zt is not None and zt >= 40 and max_lbc is not None \
            and max_lbc >= 3 and prev is not None and prev > 0 \
            and (zb is None or zb < 40):
        stage, advice = "启动（发酵）", "发酵期，梯队与溢价共振，可参与主线回调（规则模板）"
    elif (zb is not None and zb >= 35) \
            or (max_lbc is not None and max_lbc >= 5
                and prev is not None and prev < 1):
        stage, advice = "分歧", "分歧期，炸板率偏高、梯队分化，去弱留强（规则模板）"
    elif temp is not None and temp >= 50:
        stage, advice = "启动（发酵）", "发酵期，梯队与溢价共振，可参与主线回调（规则模板）"
    else:
        stage, advice = "分歧", "分歧期，信号不一致，去弱留强（规则模板）"
    return {
        "stage": stage, "advice": advice,
        "basis": {"zt_n": zt, "dt_n": dt, "zb_rate": zb,
                  "max_lbc": max_lbc, "prev_avg_chg": prev},
        "caliber": ("判定口径（规则模板）：冰点=温度≤25或涨停<25；高潮="
                    "涨停≥90且高度≥6板且炸板率<30%；退潮=昨日涨停溢价"
                    "<-1%或跌停≥15；启动（发酵）=涨停≥40、高度≥3板、"
                    "溢价为正；其余偏分歧。非择时指令。"),
    }


def _erp_orbit(series: list[dict]) -> dict:
    """股债利差轨道信号（同步轮，口径同工作台）：ERP 的 MA20 ± 2σ
    轨道，满 20 日才出轨道与信号；不足标「轨道积累中」不给信号。
    利差上穿上轨 = 股票相对债券便宜（进场参考）；下穿下轨 = 离场参考。"""
    pts = [p for p in series if p.get("erp") is not None]
    n = len(pts)
    base = {"n": n, "caliber": ("口径：ERP = 中证全指滚动 PE 倒数 − 10 年"
                                "国债收益率；轨道 = ERP 的 20 日均线 ± 2σ。")}
    if n < 20:
        return {**base, "status": "accumulating",
                "note": (f"轨道积累中（ERP 样本 {n}/20 天，满 20 天出 "
                         "MA20±2σ 轨道与进场/离场参考信号，积累期不给信号）。")}
    import math as _math

    def orbit_at(end):
        win = [p["erp"] for p in pts[end - 19:end + 1]]
        mean = sum(win) / len(win)
        sd = _math.sqrt(sum((v - mean) ** 2 for v in win) / len(win))
        return mean, mean + 2 * sd, mean - 2 * sd

    mean, upper, lower = orbit_at(n - 1)
    cur = pts[-1]["erp"]
    position = ("上轨上方" if cur > upper else
                "下轨下方" if cur < lower else "轨道内")
    signals = []
    for i in range(20, n):
        _, pu, pl = orbit_at(i - 1)
        _, cu, cl = orbit_at(i)
        if pts[i - 1]["erp"] <= pu and pts[i]["erp"] > cu:
            signals.append({"date": pts[i]["date"],
                            "kind": "上穿上轨 · 进场参考"})
        elif pts[i - 1]["erp"] >= pl and pts[i]["erp"] < cl:
            signals.append({"date": pts[i]["date"],
                            "kind": "下穿下轨 · 离场参考"})
    advice = ("利差在上轨上方：股票相对债券便宜，进场参考区（规则模板）"
              if position == "上轨上方" else
              "利差在下轨下方：股票相对债券偏贵，离场参考区（规则模板）"
              if position == "下轨下方" else
              "利差在轨道内：无极端信号（规则模板）")
    return {**base, "status": "ok", "cur": _r2(cur), "mean": _r2(mean),
            "upper": _r2(upper), "lower": _r2(lower), "position": position,
            "advice": advice, "signals": signals[-5:][::-1]}


def _build_thermo(pools: dict, eff_iso: str, prev_day: dict | None,
                  missing: list[str]) -> dict:
    eff = date.fromisoformat(eff_iso)
    lmap = _listing_map()
    zt_all = pools["zt"]
    zb_all = pools["zb"]
    zt = [r for r in zt_all
          if not _is_new_stock(r["code"], r["name"], eff, lmap)]
    zb = [r for r in zb_all
          if not _is_new_stock(r["code"], r["name"], eff, lmap)]
    excluded = (len(zt_all) - len(zt)) + (len(zb_all) - len(zb))
    zt_n = len(zt)
    ge2 = sum(1 for r in zt if r["lbc"] >= 2)
    max_lbc = max((r["lbc"] for r in zt), default=None)
    zb_n = len(zb_all)
    zb_rate = (zb_n / (zt_n + zb_n) * 100) if (zt_n + zb_n) > 0 else None
    s_zt = _interp(zt_n, _ZT_BAND)
    s_ge2 = _interp(ge2, _GE2_BAND)
    s_zb = _interp(zb_rate, _ZB_BAND) if zb_rate is not None else None
    if s_zb is None:
        missing.append("炸板率（炸板池未取到，温度按两项权重归一）")
        temp = round((0.4 * s_zt + 0.4 * s_ge2) / 0.8)
    else:
        temp = int(round(0.4 * s_zt + 0.4 * s_ge2 + 0.2 * s_zb))
    temp = max(0, min(100, temp))

    # ---- 赚钱效应（昨日涨停池 = 昨日涨停股今日表现） ----
    zt_map = {r["code"]: r for r in zt}
    prev = pools.get("prev") or []
    money: dict = {}
    if prev:
        tiers = []
        for k in (1, 2, 3, 4, 5):
            grp = [r for r in prev
                   if (r["ylbc"] >= 5 if k == 5 else r["ylbc"] == k)]
            prom = [r for r in grp
                    if r["code"] in zt_map
                    and zt_map[r["code"]]["lbc"] >= k + 1]
            tiers.append({
                "label": f"{k}进{k + 1}" + ("+" if k == 5 else ""),
                "n": len(grp), "promoted": len(prom),
                "rate": _r2(len(prom) / len(grp) * 100) if grp else None})
        money["promote_tiers"] = tiers
        chgs = [r["chg"] for r in prev]
        money["prev_n"] = len(prev)
        money["prev_avg_chg"] = _r2(sum(chgs) / len(chgs)) if chgs else None
        money["red_rate"] = _r2(sum(1 for x in chgs if x > 0)
                                / len(chgs) * 100) if chgs else None
        hb = [r for r in prev
              if r["ylbc"] >= 3 and r["code"] not in zt_map]
        hb.sort(key=lambda r: (-r["ylbc"], r["chg"]))
        money["high_broken"] = {
            "n": len(hb),
            "avg_chg": _r2(sum(r["chg"] for r in hb) / len(hb)) if hb else None,
            "stocks": [{"c": r["code"], "n": r["name"],
                        "ylbc": r["ylbc"], "chg": _r2(r["chg"])}
                       for r in hb[:10]]}
    else:
        missing.append("昨日涨停池（赚钱效应细分缺失）")
    # 昨炸板今表现：靠积累的昨日炸板名单
    prev_zb_codes = (prev_day or {}).get("zb_codes") or []
    if prev_zb_codes:
        chg_map = _tencent_chg(prev_zb_codes)
        vals = [chg_map[c] for c in prev_zb_codes if c in chg_map]
        money["prev_zb_today"] = {
            "n": len(vals),
            "avg_chg": _r2(sum(vals) / len(vals)) if vals else None,
            "note": "昨日炸板股今日平均涨幅（本站积累名单×腾讯行情）"}
    else:
        money["prev_zb_today"] = None

    # ---- 连板天梯 ----
    groups: dict[int, list] = {}
    first_n = 0
    for r in zt:
        if r["lbc"] >= 2:
            groups.setdefault(r["lbc"], []).append(r)
        else:
            first_n += 1
    ladder = [{"lbc": k,
               "stocks": [{"c": r["code"], "n": r["name"],
                           "fbt": r.get("fbt"),
                           "fund_yi": _r2((r.get("fund") or 0) / 1e8)}
                          for r in sorted(v, key=lambda x: str(x.get("fbt") or "99"))]}
              for k, v in sorted(groups.items(), key=lambda kv: -kv[0])]

    return {
        "date": eff_iso, "temp": temp, "stage": _stage_of(temp),
        "sub_scores": {"zt": _r2(s_zt), "ge2": _r2(s_ge2), "zb": _r2(s_zb)},
        "zt_n": zt_n, "ge2": ge2, "max_lbc": max_lbc,
        "zb_n": zb_n, "zb_rate": _r2(zb_rate),
        "dt_n": pools.get("dt_n"),
        "excluded_new": excluded,
        "listing_caliber_ok": _LISTING_OK,
        "source": pools.get("source", ""),
        "money": money, "ladder": ladder, "first_board_n": first_n,
        "zb_codes_today": [r["code"] for r in zb_all],
        "caliber": ("涨停家数=东财涨停池全市场口径（含 ST/科创/创业），"
                    "剔除上市未满约 12 个交易日次新"
                    + ("（交易所上市日期名单）" if _LISTING_OK
                       else "（上市日期名单未取到，仅按 N/C 名称剔除）")
                    + "；温度为固定阈值打分，与第三方站点数字有细微"
                      "差异属口径差异"),
        "positioning": "情绪状态描述，非择时信号",
    }


# ---------------------------------------------------------------- 两融（共享）
def _margin_series(today: date) -> list[dict]:
    """两融日序列（近 ~20 交易日）：[{d, rz_yi 融资余额合计(亿),
    buy_yi 融资买入额合计(亿)}]，沪市区间一次 + 深市逐日（交易所官方）。

    深市逐日只并入沪市权威交易日（防非交易日回填错位，同 refdata 教训）。
    """
    import akshare as ak
    from concurrent.futures import ThreadPoolExecutor

    by_day: dict[str, dict] = {}
    sse_days: set[str] = set()
    try:
        df = ak.stock_margin_sse(
            start_date=(today - timedelta(days=45)).strftime("%Y%m%d"),
            end_date=(today - timedelta(days=1)).strftime("%Y%m%d"))
        for _, r in (df.iterrows() if df is not None else []):
            d = str(r.get("信用交易日期", ""))
            if len(d) != 8:
                continue
            dk = f"{d[:4]}-{d[4:6]}-{d[6:]}"
            sse_days.add(dk)
            ent = by_day.setdefault(dk, {"d": dk, "rz_yi": 0.0,
                                         "buy_yi": 0.0})
            ent["rz_yi"] += float(r.get("融资余额") or 0) / 1e8
            ent["buy_yi"] += float(r.get("融资买入额") or 0) / 1e8
    except Exception:  # noqa: BLE001
        pass
    if not sse_days:
        return []

    def sz_day(dstr: str):
        try:
            df = ak.stock_margin_szse(date=dstr)
            if df is None or not len(df):
                return None
            r = df.iloc[0]
            return (f"{dstr[:4]}-{dstr[4:6]}-{dstr[6:]}",
                    float(r.get("融资余额") or 0),
                    float(r.get("融资买入额") or 0))
        except Exception:  # noqa: BLE001
            return None

    cand = [(today - timedelta(days=i)).strftime("%Y%m%d")
            for i in range(1, 30)]
    with ThreadPoolExecutor(max_workers=10) as ex:
        for out in ex.map(sz_day, cand):
            if out and out[0] in sse_days:
                ent = by_day[out[0]]
                ent["rz_yi"] += out[1]
                ent["buy_yi"] += out[2]
    series = sorted(by_day.values(), key=lambda x: x["d"])
    for s in series:
        s["rz_yi"] = _r2(s["rz_yi"])
        s["buy_yi"] = _r2(s["buy_yi"])
    return series


def _market_turnover_yi(eff_iso: str) -> float | None:
    """两市股票成交额（亿元）：上交所每日交易情况 + 深交所市场总貌
    （均为交易所官方页，AKShare 封装）。任一失败返回 None。"""
    import akshare as ak

    ds = eff_iso.replace("-", "")
    total = 0.0
    try:
        df = ak.stock_deal_daily_sse(date=ds)
        row = None
        for _, r in df.iterrows():
            if str(r.get("单日情况", "")).strip() == "成交金额":
                row = r
                break
        if row is None:
            return None
        v = float(row.get("股票"))
        # 上交所该表成交金额单位为亿元（与深市元口径不同，按量级校验）
        total += v if v < 1e6 else v / 1e8
    except Exception:  # noqa: BLE001
        return None
    try:
        df = ak.stock_summary_szse(date=ds)
        v = None
        for _, r in df.iterrows():
            if str(r.get("证券类别", "")).strip() == "股票":
                v = float(r.get("成交金额"))
                break
        if v is None:
            return None
        total += v / 1e8 if v > 1e6 else v
    except Exception:  # noqa: BLE001
        return None
    return round(total, 1) if 1000 < total < 100000 else None


# ---------------------------------------------------------------- 模块二
def _erp_block(missing: list[str]) -> tuple[dict, list[dict]]:
    """股债性价比：中证全指滚动 PE（中证官网）+ 10 年国债收益率。

    返回 (block, seed_series)：seed 为官方近 20 日真实 ERP 序列，
    供历史积累做种子；长分位由积累（含种子）计算。
    """
    import akshare as ak

    try:
        ydf = ak.bond_zh_us_yield_em(start_date="20100101")
        ymap = {}
        for _, r in ydf.iterrows():
            try:
                ymap[str(r["日期"])[:10]] = float(r["中国国债收益率10年"])
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001
        ymap = {}
    try:
        pdf = ak.index_value_csindex(symbol="000985")
        rows = []
        for _, r in pdf.iterrows():
            d = str(r["日期"])[:10]
            pe = float(r["市盈率2"])
            y = ymap.get(d)
            if y is not None and pe > 0:
                rows.append({"date": d, "pe_ttm": round(pe, 2),
                             "y10": round(y, 4),
                             "erp": round(100 / pe - y, 2)})
        rows.sort(key=lambda x: x["date"])
    except Exception:  # noqa: BLE001
        rows = []
    if not rows:
        missing.append("股债性价比（中证全指 PE 或国债收益率未取到）")
        return {"ok": False}, []
    cur = rows[-1]
    return {"ok": True, "date": cur["date"], "pe_ttm": cur["pe_ttm"],
            "y10": cur["y10"], "erp": cur["erp"],
            "formula": "ERP = 100÷中证全指滚动市盈率 − 10年国债收益率",
            "source": "中证指数官网（市盈率2=滚动口径）+ 东财中美国债收益率",
            "seed_days": len(rows)}, rows


_PE_PB_SYMBOLS = ["上证50", "沪深300", "中证500", "中证1000",
                  "创业板50", "上证红利", "中证红利", "深证100"]


def _pe_pb_block(missing: list[str]) -> list[dict]:
    import akshare as ak

    out = []
    for sym in _PE_PB_SYMBOLS:
        try:
            pe_df = ak.stock_index_pe_lg(symbol=sym)
            pb_df = ak.stock_index_pb_lg(symbol=sym)
            pe_s = [float(v) for v in pe_df["滚动市盈率"]
                    if v == v and float(v) > 0]
            pb_s = [float(v) for v in pb_df["市净率"]
                    if v == v and float(v) > 0]
            d = str(pe_df["日期"].iloc[-1])[:10]
            out.append({
                "name": sym,
                "pe": round(pe_s[-1], 2) if pe_s else None,
                "pe_pct": _pct_rank(pe_s, pe_s[-1]) if pe_s else None,
                "pb": round(pb_s[-1], 2) if pb_s else None,
                "pb_pct": _pct_rank(pb_s, pb_s[-1]) if pb_s else None,
                "date": d})
        except Exception:  # noqa: BLE001
            out.append({"name": sym, "pe": None, "pe_pct": None,
                        "pb": None, "pb_pct": None, "date": None})
    if all(x["pe"] is None for x in out):
        missing.append("宽基 PE/PB 分位（乐咕乐股未取到）")
    return out


def _qvix_block(missing: list[str]) -> dict:
    import akshare as ak

    try:
        df = ak.index_option_300etf_qvix()
        closes = [(str(r["date"])[:10], float(r["close"]))
                  for _, r in df.iterrows()
                  if r["close"] == r["close"]]
        if not closes:
            raise RuntimeError("empty")
        cur_d, cur_v = closes[-1]
        window = [v for _, v in closes[-750:]]
        pct = _pct_rank(window, cur_v)
        return {"ok": True, "value": round(cur_v, 2), "date": cur_d,
                "pct_3y": pct,
                "score": _r2(100 - pct) if pct is not None else None,
                "source": "300ETF 期权 QVIX（AKShare），分位窗口近 3 年"}
    except Exception:  # noqa: BLE001
        missing.append("QVIX（期权隐波未取到）")
        return {"ok": False}


def _build_valuation(eff_iso: str, margin_series: list[dict],
                     new_high: dict | None, hist_days: list[dict],
                     missing: list[str]) -> dict:
    erp, erp_seed = _erp_block(missing)
    pe_pb = _pe_pb_block(missing)
    qvix = _qvix_block(missing)

    # ERP 分位：积累序列（种子 + 历史落盘）合并去重后计算
    erp_series = {r["date"]: r["erp"] for r in erp_seed}
    for d in hist_days:
        if d.get("erp") is not None and d.get("date"):
            erp_series[d["date"]] = d["erp"]
    if erp.get("ok"):
        vals = [erp_series[k] for k in sorted(erp_series)]
        erp["pct"] = _pct_rank(vals, erp["erp"])
        erp["pct_n"] = len(vals)
        erp["pct_status"] = "ok" if len(vals) >= 120 else "accumulating"
        erp["pct_note"] = ("分位基于本站积累（含中证官网近 20 日种子）"
                           f"共 {len(vals)} 个交易日"
                           + ("，样本积累中" if len(vals) < 120 else ""))

    # ---- 恐贪三维 ----
    dims = []
    if qvix.get("ok"):
        dims.append({"key": "qvix", "label": "QVIX 隐含波动率",
                     "value": qvix["value"], "unit": "",
                     "date": qvix["date"], "pct": qvix["pct_3y"],
                     "score": qvix["score"],
                     "note": "波动率高=恐惧，分位反向计分（近 3 年）"})
    else:
        dims.append({"key": "qvix", "label": "QVIX 隐含波动率",
                     "value": None, "unit": "", "date": None,
                     "pct": None, "score": None, "note": "数据缺失"})
    # 融资买入占比
    ratio = None
    if margin_series:
        last = margin_series[-1]
        turnover = _market_turnover_yi(last["d"])
        if turnover and last.get("buy_yi"):
            ratio = round(last["buy_yi"] / turnover * 100, 2)
            ratio_date = last["d"]
        else:
            ratio_date = None
            missing.append("融资买入占比（两市成交额未取到）")
    else:
        ratio_date = None
        missing.append("融资买入占比（两融数据未取到）")
    ratio_hist = [d["margin_ratio"] for d in hist_days
                  if d.get("margin_ratio") is not None]
    if ratio is not None:
        ratio_hist.append(ratio)
    ratio_pct = (_pct_rank(ratio_hist, ratio)
                 if ratio is not None and len(ratio_hist) >= 60 else None)
    dims.append({"key": "margin_ratio", "label": "融资买入占比",
                 "value": ratio, "unit": "%",
                 "date": ratio_date, "pct": ratio_pct,
                 "score": ratio_pct,
                 "note": "两市融资买入额÷两市成交额（交易所官方）；"
                         f"分位样本 {len(ratio_hist)} 日"
                         + ("，积累中（≥60 日起计入合成）"
                            if ratio_pct is None else "")})
    # 创新高占比
    nh_val = new_high.get("ratio") if new_high else None
    nh_hist = [d["nh_ratio"] for d in hist_days
               if d.get("nh_ratio") is not None]
    if nh_val is not None:
        nh_hist.append(nh_val)
    nh_pct = (_pct_rank(nh_hist, nh_val)
              if nh_val is not None and len(nh_hist) >= 60 else None)
    dims.append({"key": "new_high", "label": "创新高占比",
                 "value": nh_val, "unit": "%",
                 "date": eff_iso if nh_val is not None else None,
                 "pct": nh_pct, "score": nh_pct,
                 "note": "收盘创近 130 日新高股票占比（本站主板+专区 K 线"
                         "覆盖期口径，非严格 52 周）；"
                         f"分位样本 {len(nh_hist)} 日"
                         + ("，积累中（≥60 日起计入合成）"
                            if nh_pct is None else "")})
    scores = [d["score"] for d in dims if d.get("score") is not None]
    fg = {"score": _r2(sum(scores) / len(scores)) if scores else None,
          "dims": dims,
          "note": ("恐贪合成 = 已有分位维度的等权平均；分位积累不足的"
                   "维度只展示数值、不计入合成，不凑数")}
    val = {"erp": erp, "pe_pb": pe_pb, "fear_greed": fg,
           "erp_seed": erp_seed, "margin_ratio_today": ratio,
           "data_date": eff_iso}
    return val


# ---------------------------------------------------------------- 模块三
def _theme_votes(eff_iso: str, pools: dict, missing: list[str]) -> dict:
    """涨停原因计票 + 题材集中度 HHI（zzshare 板块归属优先）。"""
    try:
        import zzshare

        groups = zzshare.review_uplimit_reason(
            date1=eff_iso.replace("-", ""))
        if groups is not None and hasattr(groups, "to_dict"):
            groups = groups.to_dict("records")
        votes = []
        covered: set[str] = set()
        total_votes = 0
        for g in groups or []:
            if not isinstance(g, dict):
                continue
            stocks = g.get("stocks") or []
            codes = {str(s.get("stock_code", "")).zfill(6)
                     for s in stocks if isinstance(s, dict)}
            codes.discard("")
            if not codes:
                continue
            covered |= codes
            total_votes += len(codes)
            names = [str(s.get("stock_name", "")) for s in stocks[:5]
                     if isinstance(s, dict)]
            votes.append({"name": str(g.get("plate_name", "") or "未命名"),
                          "n": len(codes), "stocks": names})
        if votes and total_votes:
            votes.sort(key=lambda x: -x["n"])
            hhi = round(sum((v["n"] / total_votes) ** 2
                            for v in votes) * 10000)
            return {"ok": True, "top": votes[:12], "hhi": hhi,
                    "covered": len(covered), "total_votes": total_votes,
                    "source": "zzshare 涨停复盘板块归因",
                    "note": "按题材板块计票，一只股票可计入多个题材；"
                            "HHI 以票数份额计（>2500 高度集中，"
                            "1500-2500 中度，<1500 分散）"}
    except Exception:  # noqa: BLE001
        pass
    # 降级：涨停池所属行业计票
    try:
        cnt = Counter(r.get("industry") or "未知"
                      for r in pools["zt"])
        total = sum(cnt.values())
        if total:
            top = [{"name": k, "n": v, "stocks": []}
                   for k, v in cnt.most_common(12)]
            hhi = round(sum((v / total) ** 2
                            for v in cnt.values()) * 10000)
            return {"ok": True, "top": top, "hhi": hhi,
                    "covered": total, "total_votes": total,
                    "source": "东财涨停池所属行业（降级口径）",
                    "note": "zzshare 涨停原因未取到，降级为行业计票；"
                            "HHI 以行业份额计"}
    except Exception:  # noqa: BLE001
        pass
    missing.append("涨停原因计票（zzshare 与涨停池行业均未取到）")
    return {"ok": False}


def _lhb_net(eff_iso: str, missing: list[str]) -> dict | None:
    import akshare as ak

    for back in range(0, 5):
        d = (date.fromisoformat(eff_iso) - timedelta(days=back))
        ds = d.strftime("%Y%m%d")
        try:
            df = ak.stock_lhb_detail_em(start_date=ds, end_date=ds)
            if df is not None and len(df):
                # 日期以源内「上榜日」为准，不贴请求日期（防旧榜冒充）
                real_d = d
                if "上榜日" in df.columns:
                    days_in = [str(x)[:10] for x in df["上榜日"]
                               if str(x)[:10] > "2000-01-01"]
                    if days_in:
                        real_d = date.fromisoformat(max(days_in))
                        df = df[[str(x)[:10] == real_d.isoformat()
                                 for x in df["上榜日"]]]
                net = float(df["龙虎榜净买额"].sum()) / 1e8
                return {"date": real_d.isoformat(), "net_yi": _r2(net),
                        "n_stocks": int(len(df)),
                        "stale": real_d.isoformat() < eff_iso,
                        "source": "AKShare 东财龙虎榜明细汇总"}
        except Exception:  # noqa: BLE001
            continue
    missing.append("龙虎榜净买额（东财龙虎榜明细未取到）")
    return None


def _build_extras(pools: dict, eff_iso: str,
                  margin_series: list[dict],
                  missing: list[str]) -> dict:
    themes = _theme_votes(eff_iso, pools, missing)
    lhb = _lhb_net(eff_iso, missing)
    margin_block = None
    if margin_series:
        last = margin_series[-1]
        chg5 = None
        if len(margin_series) >= 6:
            base = margin_series[-6]["rz_yi"]
            if base:
                chg5 = _r2((last["rz_yi"] - base) / base * 100)
        margin_block = {"date": last["d"], "rz_yi": last["rz_yi"],
                        "chg5_pct": chg5,
                        "series_tail": margin_series[-10:],
                        "source": "交易所官方两融汇总（沪+深）"}
    else:
        missing.append("两融余额（交易所两融汇总未取到）")
    return {"themes": themes, "lhb_net": lhb, "margin": margin_block}


# ---------------------------------------------------------------- 历史/条件收益
def _cond_returns(hist_days: list[dict]) -> dict:
    """温度档条件收益：各阶段后中证1000/沪深300 的 5/10/20 日表现。"""
    out = {"days": len(hist_days), "status": "accumulating"
           if len(hist_days) < 60 else "ok",
           "note": "历史自上线日起逐日积累；样本不足的格子如实留空",
           "table": {}}
    if len(hist_days) < 25:
        return out
    try:
        from app import data as data_mod

        series = {}
        for sym, key in (("sh000852", "csi1000"), ("sh000300", "hs300")):
            df = data_mod.get_bars(sym, count=1500)
            closes = [float(x) for x in df["close"]]
            dates = [d.strftime("%Y-%m-%d") for d in df["date"]]
            series[key] = (dates, closes)
    except Exception:  # noqa: BLE001
        return out
    import statistics as _st

    bands: dict[str, list[dict]] = {}
    for d in hist_days:
        bands.setdefault(d.get("stage") or "", []).append(d)
    table: dict = {}
    for stage, rows in bands.items():
        table[stage] = {}
        for key, (dates, closes) in series.items():
            pos = {d: i for i, d in enumerate(dates)}
            table[stage][key] = {}
            for h in (5, 10, 20):
                rets = []
                for r in rows:
                    i = pos.get(r["date"])
                    if i is not None and i + h < len(closes):
                        rets.append((closes[i + h] / closes[i] - 1) * 100)
                if len(rets) >= 5:
                    table[stage][key][str(h)] = {
                        "n": len(rets),
                        "mean": _r2(sum(rets) / len(rets)),
                        "median": _r2(_st.median(rets)),
                        "win": _r2(sum(1 for x in rets if x > 0)
                                   / len(rets) * 100)}
    out["table"] = table
    return out


# ---------------------------------------------------------------- 总装
def build_mood_doc(prev_doc: dict | None = None,
                   new_high: dict | None = None,
                   now: datetime | None = None,
                   pool_fetch=None) -> dict:
    """组装 mood.json 文档。prev_doc 为线上上一版（历史合并用），
    new_high 为调用方自个股 K 线算出的创新高占比
    {ratio, hits, total, window}。任何子项失败只丢该项并记 missing。

    日期守卫（2026-12-22）：eff 经预期交易日闸门+池内容回验；
    history 只在 eff==预期交易日且 verified 时写入该日条目，
    stale/未回验只展示并明示、不落盘冒充；上一版 history 中
    日期 > 预期交易日的条目（旧冒充残留，如盘前把昨日池写成
    今日）直接剔除并记 missing。
    """
    t0 = time.time()
    missing: list[str] = []
    pools, eff_iso, meta = _find_pools(now=now, fetch_fn=pool_fetch)
    now_str = now_cst(now).strftime("%Y-%m-%d %H:%M")
    if not pools or not eff_iso:
        return {"available": False, "generated_at": now_str,
                "date": None, "expected_date": meta.get("expected_date"),
                "stale": True, "verified": False,
                "stale_note": meta.get("note", ""),
                "note": "涨停池四池均未取到，本轮情绪数据缺失",
                "missing": ["四池", meta.get("note", "")]}

    prev_days: list[dict] = []
    prev_last: dict | None = None
    if prev_doc:
        prev_days = list(((prev_doc.get("history") or {})
                          .get("days")) or [])
        # 昨日炸板名单只认 eff 之前最近一日；同日/未来条目（旧冒充
        # 残留）不得冒充「昨日」。
        earlier = [d for d in prev_days
                   if d.get("date") and d["date"] < eff_iso]
        if earlier:
            prev_last = earlier[-1]

    thermo = _build_thermo(pools, eff_iso, prev_last, missing)
    margin_series = _margin_series(date.fromisoformat(eff_iso))
    valuation = _build_valuation(eff_iso, margin_series, new_high,
                                 prev_days, missing)
    extras = _build_extras(pools, eff_iso, margin_series, missing)

    # ---- 历史合并（同日覆盖；zb_codes 只保留最新一日） ----
    erp_today = (valuation.get("erp") or {}).get("erp")
    fg_score = (valuation.get("fear_greed") or {}).get("score")
    today_entry = {
        "date": eff_iso, "temp": thermo["temp"],
        "stage": thermo["stage"], "zt_n": thermo["zt_n"],
        "zb_rate": thermo["zb_rate"], "erp": erp_today,
        "fg": fg_score,
        "margin_ratio": valuation.get("margin_ratio_today"),
        "nh_ratio": new_high.get("ratio") if new_high else None,
        "zb_codes": thermo.pop("zb_codes_today"),
    }
    exp_iso = meta.get("expected_date") or eff_iso
    by_date = {d["date"]: d for d in prev_days if d.get("date")}
    # 剔除旧冒充残留：日期晚于预期交易日的条目不可能是真数据
    # （如 12-22 盘前把 12-21 池写成 12-22 条目），留着会污染分位。
    purged = sorted(k for k in by_date if k > exp_iso)
    for k in purged:
        by_date.pop(k, None)
    if purged:
        missing.append(f"history 剔除未来日期条目 {'/'.join(purged)}"
                       "（旧版日期冒充残留）")
    # ERP 种子（官方近 20 日真实值）补进历史 erp 字段
    erp_seed = valuation.pop("erp_seed", []) or []
    for r in erp_seed:
        ent = by_date.get(r["date"])
        if ent is not None and ent.get("erp") is None:
            ent["erp"] = r["erp"]
    # history 写入守卫：eff 未过回验或不是预期交易日，不写该日条目
    history_written = bool(meta.get("verified")) and eff_iso == exp_iso
    if history_written:
        by_date[eff_iso] = today_entry
    else:
        thermo.pop("zb_codes_today", None)
        missing.append(
            f"history 未写入 {eff_iso} 条目（stale={meta.get('stale')}，"
            f"verified={meta.get('verified')}，预期交易日 {exp_iso}）："
            f"{meta.get('note', '')}")
    days = [by_date[k] for k in sorted(by_date)][-750:]
    for d in days[:-1]:
        d.pop("zb_codes", None)
    hist_start = days[0]["date"] if days else eff_iso
    # 温度历史分位
    temps = [d["temp"] for d in days if d.get("temp") is not None]
    thermo["temp_pct"] = (_pct_rank(temps, thermo["temp"])
                          if len(temps) >= 20 else None)
    thermo["history_days"] = len(days)
    # 同步轮：情绪五阶段判定卡 + ERP 轨道信号（口径同工作台）
    thermo["five_stage"] = _five_stage(thermo)
    erp_by_date = {r["date"]: r["erp"] for r in erp_seed
                   if r.get("date") and r.get("erp") is not None}
    for d in days:
        if d.get("erp") is not None:
            erp_by_date[d["date"]] = d["erp"]
    valuation["erp_orbit"] = _erp_orbit(
        [{"date": k, "erp": erp_by_date[k]} for k in sorted(erp_by_date)])

    thermo["expected_date"] = exp_iso
    thermo["stale"] = meta.get("stale", True)
    thermo["verified"] = meta.get("verified", False)
    thermo["stale_note"] = meta.get("note", "")
    cond = _cond_returns(days)
    return {
        "available": True,
        "generated_at": now_str,
        "date": eff_iso,
        "expected_date": exp_iso,
        "stale": meta.get("stale", True),
        "verified": meta.get("verified", False),
        "stale_note": meta.get("note", ""),
        "history_written": history_written,
        "elapsed_s": round(time.time() - t0, 1),
        "thermo": thermo,
        "valuation": {k: v for k, v in valuation.items()
                      if k != "margin_ratio_today"},
        "extras": extras,
        "history": {"start": hist_start, "days": days,
                    "cond_returns": cond},
        "missing": missing,
        "caliber_notes": [
            "温度/ERP/恐贪均为本站按公开方法论自算，口径见各模块标注",
            "模型与估算类内容仅供研究，不构成投资建议",
        ],
    }


if __name__ == "__main__":
    import json
    import sys

    doc = build_mood_doc()
    print(json.dumps(doc, ensure_ascii=False, indent=1)[:6000])
    sys.exit(0 if doc.get("available") else 1)
