"""静态站生成器（全市场版）：跑 duowei-quant 引擎 → 生成静态站。

范围：全部主板非 ST（tools/mainboard_codes.txt，3126 只）。
扩展专区：创业板（300/301）/科创板（688）/ST（名称含 ST，跨板块判定），
名单与主板同源（腾讯枚举，构建时实时生成，见 load_expansion_universe），
走同一分析管线，产物隔离：site/data/x/<6位代码>.json + site/xindex.json
（专区综合分 Top50 + 三类小榜 + 专区搜索索引），绝不并入主板任何榜单。
产物：
  site/data/<6位代码>.json  每只股票一个独立文件（快照 + 130 日 K 线 +
                            综合评分/三层分/共振/形态/战法/四论/关键价位 +
                            announcements 公司公告 + news 个股新闻，仅参考、
                            不计入综合评分；每只股票另有
                            chan_precision 缠论精算段（全量，chan.py
                            多级别联立，同样不计入综合评分）
  site/index.json           搜索索引（代码/名称/评分/现价/涨跌幅）+ 评分榜
                            Top 100 + 指数条数据
  site/index.html           搜索优先的手机单页站（模板 tools/site_index_template.html）
  site/intraday.json        盘中页的收盘快照（mode=close；盘中由 intraday-snapshot
                            工作流单独刷新，两边部署互不冲掉对方文件）
  site/xintraday.json       非主板专区盘中页收盘快照（同上通道刷新，专区单独统计）
  site/allmarket_codes.json 全市场（沪深京）代码表（ROUND6）：新浪全市场
                            快照枚举，供盘中快照通道算全市场广度
  每只股票详情另含 fund 基本面段（ROUND6）：估值（腾讯行情 PE/PB/总市值/
  流通市值，构建主进程批量预热）+ 财务（新浪财务摘要最新报告期 ROE/
  营收/净利润/毛利率及同比，逐股拉取、7 天缓存），缺失字段为 None

多进程并行（进程数 = CPU 核数），单只失败跳过计数、不中断。
公告走 AKShare 巨潮全市场接口（按日拉最近 5 天、按代码归组、每只留 5 条），
带防陈旧护栏：最新公告日期距今 >10 天则判定数据源不可用、公告全部留空。
新闻只覆盖评分榜 Top 150（AKShare 个股新闻，每只留 5 条，标题利好关键词标记）。
数据为当日收盘后静态快照，非实时行情。

用法：python tools/build_site.py [--out site] [--limit N] [--procs N]
"""
from __future__ import annotations

import argparse
import json
import os
import time
from datetime import date, datetime, timedelta
from multiprocessing import Pool

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
import sys  # noqa: E402

sys.path.insert(0, ROOT)

try:
    from zoneinfo import ZoneInfo

    CST = ZoneInfo("Asia/Shanghai")
except Exception:  # noqa: BLE001
    from datetime import timezone

    CST = timezone.utc

HOLDINGS = {"603278", "002820", "000889"}  # 大业股份 / 桂发祥 / 中嘉博创
CHART_DAYS = 130
CODES_FILE = os.path.join(ROOT, "tools", "mainboard_codes.txt")

ANN_DAYS = 5        # 公告：回溯最近几个自然日
ANN_KEEP = 5        # 每只股票保留公告条数
ANN_STALE_DAYS = 10  # 公告源最新日期距今超过此天数 → 判定陈旧、不可用
NEWS_TOP_N = 150    # 个股新闻只覆盖评分榜前 N 只
NEWS_KEEP = 5       # 每只股票保留新闻条数
# 新闻标题利好关键词（仅标题匹配，bullish 标记；非内容判断）
BULLISH_KEYWORDS = ["中标", "签约", "增持", "回购", "预增", "扭亏",
                    "获批", "订单", "合作", "分红"]

INDICES = [
    ("sh000001", "上证指数"), ("sz399001", "深证成指"),
    ("sh000300", "沪深300"), ("sz399006", "创业板指"),
    ("sh000016", "上证50"), ("sh000905", "中证500"), ("sh000852", "中证1000"),
]


def load_codes() -> list[str]:
    codes = []
    with open(CODES_FILE, encoding="utf-8") as f:
        for line in f:
            c = line.strip()
            if len(c) == 6 and c.isdigit() and c not in codes:
                codes.append(c)
    return codes


# —— 扩展专区（创业板/科创板/ST）：与主板名单同一来源（腾讯枚举） ——
# 分类：名称含 ST（跨板块按名称判定）→ st；688 → kcb（科创板）；
# 300/301 → cyb（创业板）。名称含「退」（退市整理期）与主板名单同口径
# 排除；已在主板池（非 ST）的代码不重复收录。专区个股走与主板完全相同
# 的 _process_one 管线，产物写 data/x/、索引写 xindex.json，与主板隔离。
EXP_RANGES = ((600000, 605999), (1, 3999), (688000, 688999), (300000, 301999))
EXP_LABELS = {"cyb": "创业板", "kcb": "科创板", "st": "ST"}
EXP_MIN_TOTAL = 1500  # 枚举总数低于此数判定抓取异常，整段跳过不用残缺名单
EXP_NEWS_TOP_N = 50   # 专区个股新闻覆盖专区评分榜前 N 只（主板为 Top 150）


def _exp_classify(code: str, name: str) -> str | None:
    if "ST" in name.upper():
        return "st"
    if code.startswith("688"):
        return "kcb"
    if code.startswith(("300", "301")):
        return "cyb"
    return None


def _enum_tencent_names(codes: list[str]) -> dict[str, str]:
    """腾讯批量行情枚举 → {6 位代码: 名称}（名称非空且昨收 >0 才算存活股）。

    与主板名单的生成方法一致（refresh-mainboard-codes.py，source=
    tencent-enum）：多遍错位批次取并集。本机出口代理偶发截断 chunked
    响应（IncompleteRead），故解析异常里的 partial 内容挽救已到达的
    完整行，并多遍扫到一遍无新增为止（上限 5 遍），避免整批丢失。
    名称即腾讯行情返回名，ST 判定以此为准。
    """
    import http.client
    import re
    import urllib.request
    from concurrent.futures import ThreadPoolExecutor

    def fetch(batch):
        url = "https://qt.gtimg.cn/q=" + ",".join(
            ("sh" if c.startswith("6") else "sz") + c for c in batch)
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        for _ in range(3):
            try:
                return urllib.request.urlopen(req, timeout=10).read().decode(
                    "gbk", "replace")
            except http.client.IncompleteRead as e:
                try:
                    return e.partial.decode("gbk", "replace")
                except Exception:  # noqa: BLE001
                    continue
            except Exception:  # noqa: BLE001
                continue
        return ""

    def sweep(seq):
        batches = [seq[i:i + 40] for i in range(0, len(seq), 40)]
        found: dict[str, str] = {}
        with ThreadPoolExecutor(max_workers=12) as ex:
            for raw in ex.map(fetch, batches):
                for line in raw.strip().split(";"):
                    m = re.search(r'v_(s[hz]\d{6})="([^"]*)"', line)
                    if not m:
                        continue
                    f = m.group(2).split("~")
                    if len(f) < 5 or not f[1]:
                        continue
                    try:
                        prev = float(f[4])
                    except (TypeError, ValueError):
                        continue
                    if prev > 0:
                        found[m.group(1)[2:]] = f[1]
        return found

    found: dict[str, str] = {}
    for offset in (0, 20, 10, 30, 5):
        seq = codes[offset:] + codes[:offset] if offset else list(codes)
        new = {c: n for c, n in sweep(seq).items() if c not in found}
        found.update(new)
        if not new:
            break
    return found


def load_expansion_universe(main_codes: set[str],
                            forced: list[str] | None = None) -> list[dict]:
    """扩展专区股票池：[{code, name, cat}]（代码升序）。

    forced 给定时只枚举这些代码（子集验证用）；否则枚举 EXP_RANGES
    全部代码段（主板段只为按名称抓 ST，科创/创业段全量）。
    """
    if forced:
        pool = sorted(set(forced))
    else:
        pool = [f"{c:06d}" for lo, hi in EXP_RANGES
                for c in range(lo, hi + 1)]
    names = _enum_tencent_names(pool)
    out = []
    for code in sorted(names):
        if code in main_codes or "退" in names[code]:
            continue
        cat = _exp_classify(code, names[code])
        if cat:
            out.append({"code": code, "name": names[code], "cat": cat})
    return out


def _r2(x) -> float | None:
    try:
        return round(float(x), 2)
    except Exception:  # noqa: BLE001
        return None


def _pct(close_series, n: int) -> float | None:
    if len(close_series) <= n:
        return None
    return _r2((float(close_series.iloc[-1]) / float(close_series.iloc[-1 - n]) - 1) * 100)


_QQ_H = {"Referer": "https://gu.qq.com/", "User-Agent": "Mozilla/5.0"}


def _expected_trade_date(now: datetime | None = None) -> date:
    """预期交易日：今天是工作日且已过 09:25 → 今天；否则上一个工作日。

    法定节假日不在此处理（无免费日历源）：守卫另有腾讯行情时间戳校验兜底，
    行情日期 ≠ 预期日期时不合成、标 stale，日期以真实数据为准。
    注意：必须按 Asia/Shanghai 判断（本机/Actions 均为 UTC，本地时间会
    把盘后误判成未开盘——2026-12-02 子集实测抓到的 bug）。
    """
    now = now or datetime.now(CST).replace(tzinfo=None)
    d = now.date()
    if d.weekday() < 5 and (now.hour * 60 + now.minute) >= 9 * 60 + 25:
        return d
    d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def _freshness_guard(symbol: str, data_mod) -> dict:
    """数据新鲜度守卫（2026-12-02 价格慢一天事故的防再犯机制）。

    校验日线最后一根 bar 是否达到预期交易日；落后时拉实时行情
    （_quote_bar：腾讯 qt 优先、新浪 hq 兜底）合成当日 bar 并回写 data
    层缓存文件——analyze() 随后读到的即补齐后的序列。行情日期 ≠ 预期
    交易日（节假日/行情未更新）时拒绝合成、标 stale：宁可日期旧，
    也不许旧价冒充新日期。
    返回 {"data_date", "fresh": ok|live|stale, "expected"}。
    """
    exp = _expected_trade_date()
    info = {"data_date": "", "fresh": "ok", "expected": exp.isoformat()}
    try:
        df = data_mod.get_bars(symbol, count=260)
        last_d = df["date"].iloc[-1].date()
        info["data_date"] = last_d.isoformat()
        if last_d >= exp:
            return info
    except Exception:  # noqa: BLE001
        return info  # 取数本身失败：交给 analyze 去报错，守卫不掩盖
    info["fresh"] = "stale"
    bar = _quote_bar(symbol, exp)
    if bar is None:
        return info
    try:
        import pandas as pd

        row = {"date": pd.Timestamp(exp), **bar}
        df2 = pd.concat([df, pd.DataFrame([row])], ignore_index=True)
        df2.to_csv(os.path.join(data_mod.CACHE_DIR, f"{symbol}.csv"), index=False)
        info["data_date"] = exp.isoformat()
        info["fresh"] = "live"
    except Exception:  # noqa: BLE001
        pass
    return info


def _quote_bar(symbol: str, exp: date) -> dict | None:
    """实时行情 → 当日 bar（open/close/high/low/volume，成交量统一为手）。

    腾讯 qt.gtimg.cn 优先（字段 [5]今开 [3]现价 [33]最高 [34]最低 [6]量(手)
    [30]时间戳）；新浪 hq.sinajs.cn 兜底（字段 [1]今开 [3]现价 [4]最高
    [5]最低 [8]量(股)→÷100 手 [30]日期）——2026-12-02 实测本机出口到
    qt.gtimg.cn 一度整体超时、hq.sinajs.cn 正常，故双源。两家的日期都
    必须等于预期交易日才采用，否则返回 None（拒绝合成）。
    """
    import requests as _rq

    try:
        r = _rq.get(f"https://qt.gtimg.cn/q={symbol}", headers=_QQ_H, timeout=6)
        parts = r.content.decode("gbk", errors="ignore").split("~")
        if len(parts) > 34 and parts[30][:8] == exp.strftime("%Y%m%d"):
            bar = {"open": float(parts[5]), "close": float(parts[3]),
                   "high": float(parts[33]), "low": float(parts[34]),
                   "volume": float(parts[6])}
            if bar["close"] > 0:
                return bar
    except Exception:  # noqa: BLE001
        pass
    try:
        r = _rq.get(f"https://hq.sinajs.cn/list={symbol}",
                    headers={"Referer": "https://finance.sina.com.cn",
                             "User-Agent": "Mozilla/5.0"}, timeout=6)
        body = r.content.decode("gbk", errors="ignore")
        f = body.split('"')[1].split(",") if '"' in body else []
        if len(f) > 31 and f[30] == exp.isoformat():
            bar = {"open": float(f[1]), "close": float(f[3]),
                   "high": float(f[4]), "low": float(f[5]),
                   "volume": float(f[8]) / 100.0}
            if bar["close"] > 0:
                return bar
    except Exception:  # noqa: BLE001
        pass
    return None


def _build_struct(r: dict, df) -> dict:
    """结构理论面板数据：江恩八分位阶梯（由 theories.gann.eighths 反推区间
    [lo, hi] 后补齐 0/8 与 8/8 两端）+ 道氏摆动序列（最近 8 个摆动点带日期）。"""
    th = r.get("theories") or {}
    gann, dow = th.get("gann") or {}, th.get("dow") or {}
    eighths = gann.get("eighths") or {}
    ladder = []
    vals = [eighths.get(f"{k}/8") for k in range(1, 8)]
    vals = [v for v in vals if v is not None]
    if len(vals) >= 2:
        step = (vals[-1] - vals[0]) / (len(vals) - 1)
        lo = vals[0] - step
        ladder = [{"k": f"{k}/8", "v": round(lo + step * k, 2)} for k in range(9)]
    swings = []
    try:
        from app.patterns import _swing_points

        for idx, typ, price in _swing_points(df, win=5)[-8:]:
            swings.append({"d": df["date"].iloc[idx].strftime("%Y-%m-%d"),
                           "t": typ, "p": round(float(price), 2)})
    except Exception:  # noqa: BLE001
        pass
    return {"ladder": ladder,
            "gann_anchor": gann.get("anchor"),
            "sq9_res": gann.get("sq9_key_resistance"),
            "sq9_sup": gann.get("sq9_key_support"),
            "dow_state": dow.get("state"), "dow_phase": dow.get("phase"),
            "dow_rev": dow.get("reversal_price"), "swings": swings}


def _signal_flags(r: dict, df) -> tuple[list[str], list[str], list[str]]:
    """指标信号与公式选股标记（全部日线自算，定义与 categories.json 注脚一致）。

    买入信号：td_buy 神奇九转买入（指标表 td9 dir>0）/ macd_cross DIF 今日
    上穿 DEA / boll_break 收盘上穿布林上轨(20,2) / rsi_rebound RSI(14)
    昨<30 今拐头 / kdj_cross K 上穿 D 且 K<50 / vol_break60 上穿 MA60
    且量比≥1.5。卖出信号（2026-12-11 双榜补齐，同口径镜像）：td_sell
    神奇九转卖出（td9 dir<0）/ macd_dead_cross DIF 下穿 DEA /
    boll_break_down 收盘下穿布林下轨(20,2) / rsi_overbought_fall
    RSI(14) 昨>70 今拐头向下 / kdj_dead_cross K 下穿 D 且 K>50 /
    vol_break60_down 下穿 MA60 且量比≥1.5。返回 (买入, 卖出, 公式)。
    公式：break60 上穿 MA60 且量比≥1.8 / pullback20 缩量回踩 MA20 不破 /
    macd_zero_cross 零轴上金叉 / sanxian 三线开花(20/120/250) /
    nianhe 均线粘合放量突破。
    """
    import numpy as np

    sigs: list[str] = []
    sell_sigs: list[str] = []
    formulas: list[str] = []
    if len(df) < 65:
        return sigs, sell_sigs, formulas
    c, v = df["close"], df["volume"]
    for it in r["indicators"]["list"]:
        if it.get("key") == "td9":
            if (it.get("dir") or 0) > 0:
                sigs.append("td_buy")
            elif (it.get("dir") or 0) < 0:
                sell_sigs.append("td_sell")
            break
    dif = c.ewm(span=12, adjust=False).mean() - c.ewm(span=26, adjust=False).mean()
    dea = dif.ewm(span=9, adjust=False).mean()
    cross_macd = bool(dif.iloc[-2] <= dea.iloc[-2] and dif.iloc[-1] > dea.iloc[-1])
    if cross_macd:
        sigs.append("macd_cross")
        if dif.iloc[-1] > 0 and dea.iloc[-1] > 0:
            formulas.append("macd_zero_cross")
    if bool(dif.iloc[-2] >= dea.iloc[-2] and dif.iloc[-1] < dea.iloc[-1]):
        sell_sigs.append("macd_dead_cross")
    mid = c.rolling(20).mean()
    upper = mid + 2 * c.rolling(20).std()
    lower = mid - 2 * c.rolling(20).std()
    if bool(c.iloc[-2] <= upper.iloc[-2] and c.iloc[-1] > upper.iloc[-1]):
        sigs.append("boll_break")
    if bool(c.iloc[-2] >= lower.iloc[-2] and c.iloc[-1] < lower.iloc[-1]):
        sell_sigs.append("boll_break_down")
    delta = c.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    rsi = 100 - 100 / (1 + gain / loss.replace(0, np.nan))
    if len(rsi.dropna()) > 2 and rsi.iloc[-2] < 30 and rsi.iloc[-1] > rsi.iloc[-2]:
        sigs.append("rsi_rebound")
    if len(rsi.dropna()) > 2 and rsi.iloc[-2] > 70 and rsi.iloc[-1] < rsi.iloc[-2]:
        sell_sigs.append("rsi_overbought_fall")
    low9 = df["low"].rolling(9).min()
    high9 = df["high"].rolling(9).max()
    rsv = (c - low9) / (high9 - low9).replace(0, np.nan) * 100
    kk = rsv.ewm(alpha=1 / 3, adjust=False).mean()
    dd = kk.ewm(alpha=1 / 3, adjust=False).mean()
    if bool(kk.iloc[-2] <= dd.iloc[-2] and kk.iloc[-1] > dd.iloc[-1]
            and kk.iloc[-1] < 50):
        sigs.append("kdj_cross")
    if bool(kk.iloc[-2] >= dd.iloc[-2] and kk.iloc[-1] < dd.iloc[-1]
            and kk.iloc[-1] > 50):
        sell_sigs.append("kdj_dead_cross")
    ma20 = c.rolling(20).mean()
    ma60 = c.rolling(60).mean()
    vol5 = float(v.iloc[-6:-1].mean()) if len(v) >= 6 else 0.0
    vr = float(v.iloc[-1]) / vol5 if vol5 > 0 else 0.0
    cross60 = bool(c.iloc[-2] <= ma60.iloc[-2] and c.iloc[-1] > ma60.iloc[-1])
    if cross60 and vr >= 1.5:
        sigs.append("vol_break60")
    if bool(c.iloc[-2] >= ma60.iloc[-2] and c.iloc[-1] < ma60.iloc[-1]) \
            and vr >= 1.5:
        sell_sigs.append("vol_break60_down")
    if cross60 and vr >= 1.8:
        formulas.append("break60")
    if ma20.iloc[-1] > ma20.iloc[-6] and c.iloc[-1] > ma60.iloc[-1]:
        touched = any(float(df["low"].iloc[i]) <= float(ma20.iloc[i]) * 1.02
                      and float(df["low"].iloc[i]) >= float(ma20.iloc[i]) * 0.985
                      for i in (-3, -2, -1))
        if touched and c.iloc[-1] >= ma20.iloc[-1] and float(v.iloc[-1]) <= 0.7 * vol5:
            formulas.append("pullback20")
    if len(df) >= 255:
        ma120 = c.rolling(120).mean()
        ma250 = c.rolling(250).mean()
        if not np.isnan(ma250.iloc[-1]) and ma250.iloc[-1] > 0:
            spread = max(ma120.iloc[-1], ma250.iloc[-1]) \
                / min(ma120.iloc[-1], ma250.iloc[-1]) - 1
            if spread < 0.03 and ma20.iloc[-1] > ma120.iloc[-1] \
                    and ma20.iloc[-1] > ma250.iloc[-1] \
                    and ma20.iloc[-1] > ma20.iloc[-6] and c.iloc[-1] > ma20.iloc[-1]:
                formulas.append("sanxian")
    ma5 = c.rolling(5).mean()
    ma10 = c.rolling(10).mean()
    lines_y = [ma5.iloc[-2], ma10.iloc[-2], ma20.iloc[-2], ma60.iloc[-2]]
    if max(lines_y) / min(lines_y) - 1 < 0.04 \
            and c.iloc[-1] > max(ma5.iloc[-1], ma10.iloc[-1],
                                 ma20.iloc[-1], ma60.iloc[-1]) and vr >= 1.5:
        formulas.append("nianhe")
    return sigs, sell_sigs, formulas


def _build_chart(data_mod, symbol: str) -> dict | None:
    df = data_mod.get_bars(symbol, count=CHART_DAYS + 80)
    if len(df) < 30:
        return None
    return _chart_from_df(df)


def _chart_from_df(df) -> dict | None:
    """与 _build_chart 同结构的图表 payload，但直接吃 DataFrame
    （指数详情用：北证50 等指数的日线不走 data.get_bars）。"""
    if df is None or len(df) < 30:
        return None
    df = df.reset_index(drop=True)
    ma = {n: df["close"].rolling(n).mean() for n in (5, 10, 20, 60)}
    tail = df.tail(CHART_DAYS)
    idx = tail.index

    def arr(series):
        return [(_r2(series.loc[i]) if series.loc[i] == series.loc[i] else None) for i in idx]

    chart = {
        "d": [d.strftime("%m-%d") for d in tail["date"]],
        "fd": [d.strftime("%Y-%m-%d") for d in tail["date"]],
        "o": [_r2(x) for x in tail["open"]], "h": [_r2(x) for x in tail["high"]],
        "l": [_r2(x) for x in tail["low"]], "c": [_r2(x) for x in tail["close"]],
        "v": [int(x) for x in tail["volume"]],
        "ma5": arr(ma[5]), "ma10": arr(ma[10]), "ma20": arr(ma[20]), "ma60": arr(ma[60]),
    }
    try:
        from app.indicators import indicator_series

        chart["ind"] = indicator_series(df)
    except Exception:  # noqa: BLE001
        chart["ind"] = {}
    return chart


def _shape_th(th: dict) -> list:
    """四论列表整形（与 _process_one 的 rec["th"] 同结构）。"""
    return [
        {"k": "缠论", "d": th["chan"]["dir"], "txt": th["chan"].get("summary", ""),
         "x": " · ".join(x for x in [
             f"买卖点：{th['chan']['bsp']['type']}" if th["chan"].get("bsp") else "",
             f"中枢 {th['chan']['zs']['zd']}~{th['chan']['zs']['zg']}" if th["chan"].get("zs") else ""] if x)},
        {"k": "江恩", "d": th["gann"]["dir"], "txt": th["gann"].get("summary", ""),
         "x": " · ".join(x for x in [
             f"下一变盘窗口约 {th['gann']['next_window_date']}" if th["gann"].get("next_window_date") else "",
             f"九方图关键位 压力 {th['gann']['sq9_key_resistance']} / 支撑 {th['gann']['sq9_key_support']}"
             if th["gann"].get("sq9_key_resistance") or th["gann"].get("sq9_key_support") else ""] if x)},
        {"k": "道氏", "d": th["dow"]["dir"], "txt": th["dow"].get("summary", "")},
        {"k": "波浪", "d": th["wave"]["dir"], "txt": th["wave"].get("label", "")},
    ]


def _shape_ge(g: dict, close: float) -> dict:
    """江恩引擎整形（与 _process_one 的 rec["ge"] 同结构）。"""
    return {"ok": g.get("available", False),
            "dims": g.get("dims"), "counts": g.get("counts"),
            "sig": (g.get("signals") or [])[:8],
            "stats": g.get("rule_stats") or [],
            "conf": [{"price": cl.get("price"),
                      "label": (("强" if cl.get("strong") else "")
                                + cl.get("side", "")) if cl.get("side") in ("支撑", "阻力")
                               else "现价汇集区",
                      "count": cl.get("family_n"),
                      "sources": cl.get("sources", []),
                      "dist_pct": (round((cl["price"] / close - 1) * 100, 1)
                                   if cl.get("price") and close else None)}
                     for cl in (g.get("confluence") or {}).get("clusters", [])[:8]],
            "tconf": [{"date": tc.get("date"), "hits": tc.get("count"),
                       "windows": tc.get("from", []),
                       "is_candidate": tc.get("candidate")}
                      for tc in (g.get("time_confluence") or [])],
            "ang": (lambda a: {"anchor_date": (a.get("anchor") or {}).get("date"),
                               "anchor_type": {"H": "摆动高点", "L": "摆动低点"}.get((a.get("anchor") or {}).get("type"), ""),
                               "anchor_price": (a.get("anchor") or {}).get("price"),
                               "unit": a.get("unit_u"),
                               "lines": [{"name": ln.get("name"),
                                          "price": ln.get("price"),
                                          "side": f"{ln.get('side', '')}·{ln.get('role', '')}"}
                                         for ln in a.get("lines", [])]}
                    )(g.get("angles") or {}),
            "note": g.get("note", "")}


def _build_index_details(out_dir: str, diag: dict) -> list[str]:
    """指数详情（ROUND5）：idxdata/<symbol>.json，与个股详情同套图表引擎。

    内容：日 K（130 日 + 副图序列）、四论、结构理论（江恩阶梯/道氏摆动）、
    缠论精算、江恩引擎、关键价位、指标状态、诊断卡原文。资金/龙虎榜/
    战法/综合评分不适用于指数，不生成、页面如实标注；筹码峰由前端用
    本 JSON 的 k.v（逐日成交量）做成交量分布模型估算（页面明标「模型
    估算」），构建端不另生成。返回成功 symbol 列表。
    """
    import os as _os

    from app.index_diag import INDEX_LIST, _fetch as _idx_fetch
    from app.indicators import compute_indicators
    from app.scoring import key_levels
    from app.theories import all_theories

    ddir = _os.path.join(out_dir, "idxdata")
    _os.makedirs(ddir, exist_ok=True)
    cards = {c["code"]: c for c in diag.get("indices", [])}
    ok: list[str] = []
    for symbol, name in INDEX_LIST:
        try:
            df = _idx_fetch(symbol)
            if df is None or len(df) < 65:
                print(f"[warn] 指数详情 {symbol} 日线不足，跳过", flush=True)
                continue
            df = df.reset_index(drop=True)
            th = all_theories(df)
            lv = key_levels(df, th)
            last, prev = df.iloc[-1], df.iloc[-2]
            close = float(last["close"])
            try:
                from app.gann_engine import gann_engine as _ge

                ge = _shape_ge(_ge(df, theories=th, levels=lv), close)
            except Exception as e:  # noqa: BLE001
                ge = {"ok": False, "note": f"江恩引擎异常：{str(e)[:80]}"}
            try:
                from app.chan_precision import chan_precision as _cp

                cp = _cp(symbol)
            except Exception as e:  # noqa: BLE001
                cp = {"available": False,
                      "note": f"精算调用失败：{str(e)[:80]}"}
            inds = compute_indicators(df)
            det = {
                "code": symbol, "name": name, "is_index": True,
                "date": last["date"].strftime("%Y-%m-%d"),
                "close": _r2(close),
                "chg": round((close / float(prev["close"]) - 1) * 100, 2),
                "open": _r2(last["open"]), "high": _r2(last["high"]),
                "low": _r2(last["low"]), "vol": int(last["volume"]),
                "chg5": _pct(df["close"], 5), "chg20": _pct(df["close"], 20),
                "k": _chart_from_df(df),
                "th": _shape_th(th),
                "struct": _build_struct({"theories": th}, df),
                "chan_precision": cp,
                "ge": ge,
                "lvl": {"sup": lv["support"], "res": lv["resistance"],
                        "stop": lv["stop_ref"], "target": lv["target_ref"],
                        "rr": lv["risk_reward"],
                        "all_sup": lv["all_supports"],
                        "all_res": lv["all_resistances"]},
                "inds": inds["display"],
                "inds_hidden": inds["hidden"],
                "diag": cards.get(symbol),
                "note": "指数无个股资金/龙虎榜/战法/综合评分概念，相关"
                        "模块不适用；筹码峰由前端以指数日线成交量分布模型"
                        "估算（页面标注「模型估算」，非真实筹码）；理论与"
                        "指标为同一引擎在指数日线上的计算",
            }
            if det["k"] is None:
                continue
            with open(_os.path.join(ddir, f"{symbol}.json"), "w",
                      encoding="utf-8") as f:
                json.dump(det, f, ensure_ascii=False, separators=(",", ":"))
            ok.append(symbol)
        except Exception as e:  # noqa: BLE001
            print(f"[warn] 指数详情 {symbol} 失败跳过：{str(e)[:100]}",
                  flush=True)
    print(f"[info] 指数详情 idxdata：{len(ok)}/{len(INDEX_LIST)} 个生成",
          flush=True)
    return ok


# —— 失败/跳过分类：有代码但无交易数据的股票不是「失败」而是「跳过」 ——
# app.data.get_bars 在日线 < 30 根（引擎最低根数）时抛
# RuntimeError("… 数据不足（N 根）")：N=0 为从未上市交易的空壳
# （IPO 终止/撤回，如通海高科/立立电子等），0<N<30 为次新股历史不足。
SKIP_NO_DATA = "skip:no_data"
SKIP_SHORT_HISTORY = "skip:short_history"
SKIP_LABELS = {SKIP_NO_DATA: "无交易数据", SKIP_SHORT_HISTORY: "次新历史不足"}


def _classify_skip(msg: str):
    """把 get_bars 的数据不足错误归类为跳过原因；不是数据不足返回 None。"""
    if "数据不足（" not in msg or " 根）" not in msg:
        return None
    try:
        n = int(msg.split("数据不足（", 1)[1].split(" 根）", 1)[0])
    except (ValueError, IndexError):
        return None
    return SKIP_NO_DATA if n == 0 else SKIP_SHORT_HISTORY


def _process_one(symbol: str):
    """worker：分析一只股票，返回 (symbol, record|None, err|None)。"""
    try:
        from app import data as data_mod
        from app.analyze import analyze

        guard = _freshness_guard(symbol, data_mod)
        r = analyze(symbol, count=260, with_chan_precision=False)
        df = data_mod.get_bars(symbol, count=260)
        last = df.iloc[-1]
        th = r["theories"]
        # —— 分类榜单原料（形态分组复刻 screen.screen_patterns 的补组规则） ——
        groups = {h.get("group", "") for h in r["patterns"]["hits"] if h.get("group")}
        if "底背驰" in ((th.get("chan") or {}).get("last_signal") or ""):
            groups.add("底背离与底部形态")
        if r["change_pct"] >= 9.5 or "涨停打板式" in r["strategies"]["hits"]:
            groups.add("涨停跟随")
        tac_names = [h["name"] for h in r["patterns"]["hits"]
                     if h.get("kind") == "图形战法"]
        hit_names = {h["name"] for h in r["patterns"]["hits"]}
        # 战法榜引用已有形态（不重复实现）：出水芙蓉/多头排列/断头铡刀/红三兵
        if "蛟龙出海(一阳穿三线)" in hit_names:
            tac_names.append("出水芙蓉")
        if "多头排列" in hit_names:
            tac_names.append("均线多头排列")
        if "断头铡刀(一阴破三线)" in hit_names:
            tac_names.append("断头铡刀")
        if any(nm.upper().startswith("3WHITESOLDIERS") for nm in hit_names):
            tac_names.append("红三兵")
        sigs, sell_sigs, formulas = _signal_flags(r, df)
        # 收盘换手：优先资金证据里的腾讯快照换手；取不到时用筹码模块的
        # 换手序列末值兜底（成交量/流通股本，单位自动判定，缓存已热）
        turn = ((r.get("capital") or {}).get("vol") or {}).get("turnover")
        _ts_series = None
        try:
            from app.chips import _turnover_series

            _ts_series = _turnover_series(df, symbol)
        except Exception:  # noqa: BLE001
            _ts_series = None
        if turn is None and _ts_series is not None and len(_ts_series):
            turn = round(float(_ts_series[-1]) * 100, 2)
        # 换手率台面状态（台面整理轮）：今日换手 vs 近 5 日均换手 + 当日涨跌，
        # 经 display_view 注入台面（注册表日线无换手列，此项不进评分注册表）
        turnover_item = None
        if _ts_series is not None and len(_ts_series) >= 6:
            _t_last = float(_ts_series[-1]) * 100
            _t_base = sum(float(x) for x in _ts_series[-6:-1]) / 5 * 100
            if _t_base > 0:
                _ratio = _t_last / _t_base
                if _ratio >= 1.3:
                    _td = 1 if r["change_pct"] >= 0 else -1
                    _tstate = "换手放大"
                elif _ratio <= 0.6:
                    _td, _tstate = 0, "换手萎缩"
                else:
                    _td, _tstate = 0, "换手平稳"
                turnover_item = {
                    "dir": _td,
                    "text": f"换手 {_t_last:.2f}%，近5日均 {_t_base:.2f}%，{_tstate}"}
        from app.indicators import display_view as _display_view

        _inds_disp, _inds_hidden = _display_view(r["indicators"]["list"],
                                                 turnover_item)
        rec = {
            "code": symbol, "plain": symbol[2:], "name": r["name"],
            "holding": symbol[2:] in HOLDINGS,
            "date": r["date"], "close": r["close"], "chg": r["change_pct"],
            "data_date": guard["data_date"] or r["date"], "fresh": guard["fresh"],
            "open": _r2(last["open"]), "high": _r2(last["high"]),
            "low": _r2(last["low"]), "vol": int(last["volume"]),
            "chg5": _pct(df["close"], 5), "chg20": _pct(df["close"], 20),
            "score": {"c": r["score"]["composite"], "p": r["score"]["pattern_score"],
                      "t": r["score"]["tech_score"], "th": r["score"]["theory_score"],
                      "cap": r["score"].get("capital_score"),
                      "lean": r["score"]["lean"], "action": r["score"]["action_ref"],
                      "risk": r["score"].get("risk_note", "")},
            "cap": {"sc": (r.get("capital") or {}).get("score"),
                    "dir": (r.get("capital") or {}).get("dir"),
                    "ev": (r.get("capital") or {}).get("evidence", []),
                    "sec": (r.get("capital") or {}).get("sector"),
                    "net3": (((r.get("capital") or {}).get("sina") or {})
                             .get("windows") or {}).get(3, {}).get("r0_net_yi"),
                    "sd": ((r.get("capital") or {}).get("sina") or {})
                    .get("latest_date")},
            "turn": turn,
            "chips": r.get("chips") or {"available": False,
                                        "note": "筹码数据缺失"},
            "dec": {"a": (r.get("decision") or {}).get("action"),
                    "trg": (r.get("decision") or {}).get("trigger"),
                    "tier": (r.get("decision") or {}).get("position_tier"),
                    "stop": ((r.get("decision") or {}).get("stop_loss") or {}).get("price"),
                    "flags": (r.get("decision") or {}).get("risk_flags", []),
                    "plan": (lambda pl: {"dir": pl.get("direction"),
                                         "entry": pl.get("entry"),
                                         "eb": pl.get("entry_basis"),
                                         "stop": pl.get("stop_loss"),
                                         "t1": pl.get("target1"),
                                         "t2": pl.get("target2"),
                                         "tb": pl.get("targets_basis"),
                                         "pyr": pl.get("pyramid")}
                             )((r.get("decision") or {}).get("plan") or {})},
            "ge": (lambda g: {"ok": g.get("available", False),
                              "dims": g.get("dims"), "counts": g.get("counts"),
                              "sig": (g.get("signals") or [])[:8],
                              "stats": g.get("rule_stats") or [],
                              "conf": [{"price": cl.get("price"),
                                        "label": (("强" if cl.get("strong") else "")
                                                  + cl.get("side", "")) if cl.get("side") in ("支撑", "阻力")
                                                 else "现价汇集区",
                                        "count": cl.get("family_n"),
                                        "sources": cl.get("sources", []),
                                        "dist_pct": (round((cl["price"] / r["close"] - 1) * 100, 1)
                                                     if cl.get("price") and r.get("close") else None)}
                                       for cl in (g.get("confluence") or {}).get("clusters", [])[:8]],
                              "tconf": [{"date": tc.get("date"), "hits": tc.get("count"),
                                         "windows": tc.get("from", []),
                                         "is_candidate": tc.get("candidate")}
                                        for tc in (g.get("time_confluence") or [])],
                              "ang": (lambda a: {"anchor_date": (a.get("anchor") or {}).get("date"),
                                                 "anchor_type": {"H": "摆动高点", "L": "摆动低点"}.get((a.get("anchor") or {}).get("type"), ""),
                                                 "anchor_price": (a.get("anchor") or {}).get("price"),
                                                 "unit": a.get("unit_u"),
                                                 "lines": [{"name": ln.get("name"),
                                                            "price": ln.get("price"),
                                                            "side": f"{ln.get('side', '')}·{ln.get('role', '')}"}
                                                           for ln in a.get("lines", [])]}
                                      )(g.get("angles") or {}),
                              "note": g.get("note", "")}
                   )(r.get("gann_engine") or {}),
            "stg": {"stage": (r.get("stage") or {}).get("stage", "结构不明"),
                    "basis": (r.get("stage") or {}).get("basis", ""),
                    "f": (r.get("stage") or {}).get("features", {})},
            "ss": (r.get("strategy_signals") or {}).get("strategies", []),
            "ss_note": (r.get("strategy_signals") or {}).get("exit_rule", ""),
            "res": {"bull": r["resonance"]["bull"], "bear": r["resonance"]["bear"],
                    "neu": r["resonance"]["neutral"], "total": r["resonance"]["total"],
                    "text": r["resonance"]["text"], "voters": r["resonance"]["voters"]},
            "lvl": {"sup": r["levels"]["support"], "res": r["levels"]["resistance"],
                    "stop": r["levels"]["stop_ref"], "target": r["levels"]["target_ref"],
                    "rr": r["levels"]["risk_reward"],
                    "all_sup": r["levels"]["all_supports"],
                    "all_res": r["levels"]["all_resistances"]},
            "pats": [{"n": h["name"], "k": h["kind"], "d": h["dir"], "ago": h.get("ago", 0),
                      "g": h.get("group", "")}
                     for h in r["patterns"]["hits"]],
            "pat_bull": r["patterns"]["bullish"], "pat_bear": r["patterns"]["bearish"],
            "strats": r["strategies"]["hits"],
            "th": [
                {"k": "缠论", "d": th["chan"]["dir"], "txt": th["chan"].get("summary", ""),
                 "x": " · ".join(x for x in [
                     f"买卖点：{th['chan']['bsp']['type']}" if th["chan"].get("bsp") else "",
                     f"中枢 {th['chan']['zs']['zd']}~{th['chan']['zs']['zg']}" if th["chan"].get("zs") else ""] if x)},
                {"k": "江恩", "d": th["gann"]["dir"], "txt": th["gann"].get("summary", ""),
                 "x": " · ".join(x for x in [
                     f"下一变盘窗口约 {th['gann']['next_window_date']}" if th["gann"].get("next_window_date") else "",
                     f"九方图关键位 压力 {th['gann']['sq9_key_resistance']} / 支撑 {th['gann']['sq9_key_support']}"
                     if th["gann"].get("sq9_key_resistance") or th["gann"].get("sq9_key_support") else ""] if x)},
                {"k": "道氏", "d": th["dow"]["dir"], "txt": th["dow"].get("summary", "")},
                {"k": "波浪", "d": th["wave"]["dir"], "txt": th["wave"].get("label", "")},
            ],
            "inds": _inds_disp, "inds_hidden": _inds_hidden,
            "struct": _build_struct(r, df),
            "pg": sorted(groups), "sg": sigs, "ssg": sell_sigs,
            "fm": formulas, "tc": tac_names,
            "k": _build_chart(data_mod, symbol),
        }
        # —— 基本面（ROUND6）：估值读主进程预热的腾讯批量行情缓存，
        #    财务逐股拉新浪财务摘要（7 天文件缓存）；整段失败只让该股
        #    基本面缺失（fund=None，前端标缺失），绝不中断个股分析。
        try:
            from app.fundamentals import stock_fundamentals

            rec["fund"] = stock_fundamentals(symbol)
        except Exception:  # noqa: BLE001
            rec["fund"] = None
        # —— 参考数据（ROUND7）：主进程预热的市场级数据（解禁/增减持/
        #    调研/盈利预测/两融/回购/质押/所属概念）查表组装，worker
        #    零额外请求；整段缺失时 ref.available=False（前端标缺失）。
        try:
            from app.refdata import stock_ref

            rec["ref"] = stock_ref(symbol)
        except Exception:  # noqa: BLE001
            rec["ref"] = None
        # —— 筹码前端重算源（ROUND5）：近 250 日 OHLC + 逐日换手率（小数），
        #    与 app.chips.chip_distribution 同一 _turnover_series 口径；前端
        #    按十字光标日期用同一换手衰减三角分布算法重算筹码峰。取不到
        #    换手序列（流通股本缺失）时为 None，前端如实标注不重算。
        try:
            from app.chips import _turnover_series as _ts_fn

            _d250 = df.tail(250).reset_index(drop=True)
            _ts = _ts_fn(_d250, symbol)
            rec["csrc"] = None if _ts is None else {
                "d": [d.strftime("%m-%d") for d in _d250["date"]],
                "o": [_r2(x) for x in _d250["open"]],
                "h": [_r2(x) for x in _d250["high"]],
                "l": [_r2(x) for x in _d250["low"]],
                "c": [_r2(x) for x in _d250["close"]],
                "turn": [round(float(x), 4) for x in _ts],
            }
        except Exception:  # noqa: BLE001
            rec["csrc"] = None
        # —— 交易计划（大阳线锚点口径）：独立卡片，与关键价位（摆动点）
        #    /决策层计划不同口径；无锚点如实标「暂无锚点」，不硬凑。
        try:
            from app.trade_plan import trade_plan as _trade_plan

            rec["tplan"] = _trade_plan(df)
        except Exception as e:  # noqa: BLE001
            rec["tplan"] = {"available": False,
                            "missing": f"交易计划计算异常（缺失）：{str(e)[:60]}"}
        if rec["k"] is None:
            return symbol, None, "K线不足"
        return symbol, rec, None
    except Exception as e:  # noqa: BLE001
        msg = str(e)
        skip = _classify_skip(msg)
        if skip:
            return symbol, None, skip
        return symbol, None, msg[:120]


def _search_entry(rec: dict, symbol: str) -> dict:
    """index.json / xindex.json 的搜索索引条目（主板与专区同一口径）。"""
    return {
        "c": rec["plain"], "s": symbol, "n": rec["name"],
        "p": rec["close"], "chg": rec["chg"], "vol": rec["vol"],
        "chg5": rec["chg5"], "chg20": rec["chg20"],
        "sc": rec["score"]["c"], "lean": rec["score"]["lean"],
        "scp": rec["score"]["p"], "sct": rec["score"]["t"],
        "cap3": rec["cap"].get("net3"), "csd": rec["cap"].get("sd"),
        "turn": rec.get("turn"),
        "hold": rec["holding"], "d": rec["date"], "fr": rec["fresh"],
        "pg": rec["pg"], "sg": rec["sg"], "ssg": rec.get("ssg", []),
        "fm": rec["fm"],
        "tc": rec["tc"], "stg": rec["stg"]["stage"],
        "st": rec["strats"],
    }


def _chan_one(symbol: str):
    """worker：单只缠论精算（子进程调 chan.py），返回 (symbol, 精算 dict)。

    异常一律吞掉返回缺失标注，不中断建站。
    """
    try:
        from app.chan_precision import chan_precision

        return symbol, chan_precision(symbol, use_cache=False)
    except Exception as e:  # noqa: BLE001
        return symbol, {"available": False, "note": f"精算异常：{str(e)[:80]}"}


def _fetch_announcements(want: set[str]):
    """拉最近 ANN_DAYS 个自然日的全市场公告（AKShare 巨潮），按代码归组。

    返回 (by_code, source_ok)：by_code[6位代码] = [{t 标题, d 日期, u 链接}]，
    每只按日期倒序保留 ANN_KEEP 条。
    防陈旧护栏：全部公告里最新日期距今 > ANN_STALE_DAYS 天 → 判定数据源
    不可用（曾实测返回 2023 年陈旧样本），返回 ({}, False)，公告全部留空；
    接口报错/无数据同理。任何异常都不中断构建。
    """
    import akshare as ak

    today = date.today()
    by_code: dict[str, list[dict]] = {}
    latest: str | None = None
    for back in range(ANN_DAYS):
        day = today - timedelta(days=back)
        try:
            df = ak.stock_notice_report(symbol="全部", date=day.strftime("%Y%m%d"))
        except Exception as e:  # noqa: BLE001
            print(f"[warn] 公告 {day} 拉取失败跳过：{str(e)[:100]}", flush=True)
            continue
        if df is None or len(df) == 0:
            continue
        for row in df.to_dict("records"):
            d = str(row.get("公告日期", ""))[:10]
            if len(d) == 10 and (latest is None or d > latest):
                latest = d
            code = str(row.get("代码", "")).strip().zfill(6)
            if code not in want:
                continue
            by_code.setdefault(code, []).append({
                "t": str(row.get("公告标题", "")),
                "d": d,
                "u": str(row.get("网址", "") or ""),
            })
    if latest is None:
        print("[warn] 公告源无任何数据，announcements 全部留空", flush=True)
        return {}, False
    age = (today - datetime.strptime(latest, "%Y-%m-%d").date()).days
    if age > ANN_STALE_DAYS:
        print(f"[warn] 公告源疑似陈旧：最新日期 {latest}（距今 {age} 天 > "
              f"{ANN_STALE_DAYS} 天），announcements 全部留空", flush=True)
        return {}, False
    for code in by_code:
        by_code[code] = sorted(by_code[code], key=lambda x: x["d"],
                               reverse=True)[:ANN_KEEP]
    print(f"[info] 公告归组完成：{len(by_code)} 只有近期公告，"
          f"源最新日期 {latest}（距今 {age} 天）", flush=True)
    return by_code, True


def _fetch_news(plain_codes: list[str]):
    """评分榜 Top N 个股新闻（AKShare stock_news_em），顺序拉取。

    返回 (by_code, elapsed_s)：by_code[6位代码] = [{t 标题, time 时间,
    src 来源, u 链接, bullish 利好标题关键词标记}]，按时间倒序保留
    NEWS_KEEP 条。单只失败跳过、不中断。
    """
    import akshare as ak

    t0 = time.time()
    by_code: dict[str, list[dict]] = {}
    for code in plain_codes:
        try:
            df = ak.stock_news_em(symbol=code)
        except Exception:  # noqa: BLE001
            continue
        if df is None or len(df) == 0:
            continue
        rows = df.to_dict("records")
        rows.sort(key=lambda r: str(r.get("发布时间", "")), reverse=True)
        items = []
        for row in rows[:NEWS_KEEP]:
            title = str(row.get("新闻标题", ""))
            items.append({
                "t": title,
                "time": str(row.get("发布时间", ""))[:16],
                "src": str(row.get("文章来源", "")),
                "u": str(row.get("新闻链接", "") or ""),
                "bullish": any(k in title for k in BULLISH_KEYWORDS),
            })
        if items:
            by_code[code] = items
    el = time.time() - t0
    print(f"[info] 个股新闻完成：{len(by_code)}/{len(plain_codes)} 只有新闻，"
          f"耗时 {el:.0f}s", flush=True)
    return by_code, round(el, 1)


PAGES_BASE = "https://1083237708-creator.github.io/duowei-quant"


def _fetch_deployed(name: str) -> dict | None:
    """拉当前线上已部署的 JSON 做昨日基线（P5）；失败返回 None，不报错。"""
    import requests as _rq

    try:
        r = _rq.get(f"{PAGES_BASE}/{name}", timeout=20,
                    headers={"User-Agent": "Mozilla/5.0"})
        if r.status_code == 200:
            return r.json()
    except Exception:  # noqa: BLE001
        pass
    return None


def _changes_vs_baseline(new_top100: list[str], new_boards: list[dict],
                         name_of: dict[str, str]) -> dict:
    """综合榜 + 各分类榜与线上基线的「新入选/跌出」对比。

    基线拉不到（首次部署/改名后）→ {"baseline_date": None, "note": …}。
    new_top100 为带市场前缀的 symbol；基线 index.json 同格式。
    """
    base_idx = _fetch_deployed("index.json")
    base_cat = _fetch_deployed("categories.json")
    if not base_idx:
        return {"baseline_date": None, "note": "暂无昨日基线"}
    base_names = {e["s"]: e["n"] for e in base_idx.get("search", [])}
    base_top = set(base_idx.get("top100", []))
    new_top = set(new_top100)

    def nm(sym: str) -> str:
        return name_of.get(sym) or base_names.get(sym) or sym

    out = {"baseline_date": base_idx.get("trade_date") or base_idx.get("generated_at"),
           "top100": {
               "new_in": [{"s": s, "n": nm(s)} for s in sorted(new_top - base_top)],
               "out": [{"s": s, "n": nm(s)} for s in sorted(base_top - new_top)]},
           "boards": {}}
    if base_cat:
        base_boards = {b["key"]: set(b.get("codes", []))
                       for b in base_cat.get("boards", [])}
        # 分类榜 codes 为 6 位纯代码；基线/新榜同口径直接比
        for b in new_boards:
            old = base_boards.get(b["key"])
            if old is None:
                continue
            new_set = set(b.get("codes", []))
            out["boards"][b["key"]] = {
                "title": b["title"],
                "new_n": len(new_set - old), "out_n": len(old - new_set),
                "new_list": sorted(new_set - old)[:30],
                "out_list": sorted(old - new_set)[:30]}
    return out


def _build_index(data_mod, symbol: str, name: str) -> dict | None:
    _freshness_guard(symbol, data_mod)  # 指数同样过新鲜度守卫（合成 bar 回写缓存）
    df = data_mod.get_bars(symbol, count=60)
    if len(df) < 2:
        return None
    close, prev = float(df["close"].iloc[-1]), float(df["close"].iloc[-2])
    return {"code": symbol, "name": name, "close": _r2(close),
            "chg": _r2((close / prev - 1) * 100),
            "spark": [_r2(x) for x in df["close"].tail(30)]}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(ROOT, "site"))
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 只（子集验证用）")
    ap.add_argument("--procs", type=int, default=os.cpu_count() or 2)
    ap.add_argument("--codes", default="",
                    help="扩展专区只跑这些 6 位代码（逗号分隔，子集验证用）")
    ap.add_argument("--no-expansion", action="store_true",
                    help="跳过扩展专区（创业板/科创板/ST）构建")
    args = ap.parse_args()
    t0 = time.time()

    codes = load_codes()
    if args.limit:
        codes = codes[: args.limit]
    syms = []
    from app import data as data_mod
    for c in codes:
        syms.append(data_mod.normalize(c))
    data_dir = os.path.join(args.out, "data")
    os.makedirs(data_dir, exist_ok=True)

    # —— v2 预热：全市场级数据（情绪/外围/板块资金/板块决策）在主进程先拉并落
    #    文件缓存，Pool worker 只读缓存，避免 3126 只重复拉取；任一失败不中断。
    v2_market: dict = {}
    try:
        from app import capital as cap_mod
        from app.overseas import get_overseas
        from app.sector import sector_decisions, sector_overview
        from app.sentiment import get_sentiment

        t_pw = time.time()
        v2_market["sentiment"] = get_sentiment()
        v2_market["overseas"] = get_overseas()
        ranking = cap_mod.sector_ranking()
        v2_market["sector_fund_top10"] = [
            {"name": x["industry"], "net_yi": x["net_yi"], "chg": x["chg"],
             "leader": x["leader"]} for x in (ranking or [])[:10]]
        v2_market["sector_decisions"] = sector_decisions(top_n=8)
        try:
            v2_market["sector_overview"] = sector_overview()
            print(f"[info] 行业概览完成：{v2_market['sector_overview'].get('total', 0)}"
                  f" 个行业，Top1 "
                  f"{(v2_market['sector_overview'].get('top10') or [{}])[0].get('industry', '—')}",
                  flush=True)
        except Exception as e:  # noqa: BLE001
            print(f"[warn] 行业概览异常（不中断）：{str(e)[:100]}", flush=True)
        try:
            cap_mod.warm_ths_individual()  # 约 90s，仅作新浪资金流失败时的降级缓存
        except Exception:  # noqa: BLE001
            pass
        # —— 超越轮：指数诊断卡（旧 10 指数口径供指数详情页 diag 字段）
        try:
            from app.index_diag import index_diagnostics

            v2_market["index_diag_old"] = index_diagnostics()
        except Exception as e:  # noqa: BLE001
            print(f"[warn] 指数诊断(详情)异常（不中断）：{str(e)[:100]}",
                  flush=True)
        # —— 同步轮（2026-12-10）：16 指数诊断卡 + 海外 15 指数 +
        #    市场方向判定，口径与血洗上证工作台一致（app.diag）。
        #    欧亚积累序列回读线上上一版 indices.json 合并。
        try:
            from app.diag import (index_diag_cards, market_direction,
                                  overseas_diag)

            prev_series = {}
            try:
                import requests as _rq

                _r = _rq.get("https://1083237708-creator.github.io/"
                             "agu-xuangu/indices.json", timeout=20,
                             headers={"User-Agent": "Mozilla/5.0"})
                if _r.status_code == 200:
                    prev_series = _r.json().get("overseas_series") or {}
            except Exception:  # noqa: BLE001
                prev_series = {}
            cards = index_diag_cards()
            ov = overseas_diag(prev_series)
            v2_market["index_diag"] = {
                "indices": cards["rows"], "note": cards["note"],
                "overseas": {"rows": ov["rows"], "note": ov["note"]},
                "overseas_series": ov["series"],
                "direction": market_direction(cards["rows"]),
                "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
            }
            print(f"[info] 指数诊断完成：{len(cards['rows'])} 张卡"
                  f"（含国证2000 sz399303），海外 {len(ov['rows'])} 个，"
                  f"方向 {(v2_market['index_diag']['direction'] or {}).get('label')}",
                  flush=True)
        except Exception as e:  # noqa: BLE001
            print(f"[warn] 指数诊断异常（不中断）：{str(e)[:100]}", flush=True)
        # 板块买卖点信号（sector_signals）已按用户 2026-12-09 反馈整块下线：
        # 不再预热、不再生成 sector_signals.json，前端区块同步移除。
        print(f"[info] v2 预热完成：情绪 {v2_market['sentiment'].get('phase')}"
              f" {v2_market['sentiment'].get('score')} 分，板块决策 "
              f"{len(v2_market['sector_decisions'].get('sectors', []))} 个，"
              f"耗时 {time.time() - t_pw:.0f}s", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"[warn] v2 预热异常（不中断，market.json 可能缺失）：{str(e)[:120]}",
              flush=True)

    # —— ROUND6 基本面估值预热：腾讯批量行情一次拉全主板（PE/PB/总市值/
    #    流通市值），落 data 层文件缓存供 worker 只读（worker 逐股只拉
    #    新浪财务摘要）。失败不中断：估值项前端显示「暂无数据」。
    try:
        from app.fundamentals import fetch_valuation_map

        _vq = fetch_valuation_map(syms)
        data_mod.json_cache_set("fund_quote_v1", _vq)
        print(f"[info] 基本面估值预热：{len(_vq)}/{len(syms)} 只有估值字段"
              f"（腾讯行情）", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"[warn] 基本面估值预热失败（不中断）：{str(e)[:100]}",
              flush=True)

    # —— ROUND7 参考数据预热：市场级一次性拉取（解禁/增减持/机构调研/
    #    盈利预测/融资融券/回购/股权质押/概念板块/金十宏观/连板梯队），
    #    落 data 层文件缓存供 worker 只读查表（个股零额外请求）；市场层
    #    汇总在下方写站点根 refdata.json。逐类独立兜底，失败不中断。
    refdata_doc = None
    try:
        from app.refdata import build_refdata

        refdata_doc = build_refdata()
        data_mod.json_cache_set("refdata_v1", refdata_doc)
        print("[info] 参考数据预热完成：" + "，".join(
            f"{k}={'OK' if v['ok'] else '缺失'}({v['n']})"
            for k, v in refdata_doc["meta"].items()), flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"[warn] 参考数据预热失败（不中断）：{str(e)[:100]}",
              flush=True)

    # —— 侦察整合轮：行业轮动评分 + 风格温度计（rotation.json）——
    # 在板块概览之后构建（行业指数序列缓存已预热）；独立兜底。
    rotation_doc = None
    try:
        from app.rotation import build_rotation

        rotation_doc = build_rotation()
        _rm = rotation_doc.get("meta", {})
        print(f"[info] 行业轮动构建：ok={_rm.get('ok')}，评分行业 "
              f"{_rm.get('industries_scored', 0)} 个，风格对可用 "
              f"{_rm.get('style_ok', 0)}/2", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"[warn] 行业轮动构建失败（不中断）：{str(e)[:100]}",
              flush=True)

    print(f"[info] 全集 {len(syms)} 只，进程数 {args.procs}，开始分析…", flush=True)

    search_idx: list[dict] = []
    strat_stats: dict = {}  # 超越轮策略库：逐股 ss 回放聚合（胜率中位数原料）
    failed: list[str] = []
    skipped_nd: list[str] = []   # 跳过：无交易数据（日线 0 根，空壳）
    skipped_sh: list[str] = []   # 跳过：次新历史不足（日线 < 30 根）
    done = 0
    with Pool(args.procs) as pool:
        for symbol, rec, err in pool.imap_unordered(_process_one, syms, chunksize=4):
            done += 1
            if rec is None:
                if err == SKIP_NO_DATA:
                    skipped_nd.append(symbol)
                    print(f"[skip] {symbol} 跳过：无交易数据（日线 0 根）", flush=True)
                elif err == SKIP_SHORT_HISTORY:
                    skipped_sh.append(symbol)
                    print(f"[skip] {symbol} 跳过：次新历史不足（日线 < 30 根）", flush=True)
                else:
                    failed.append(symbol)
                    print(f"[warn] {symbol} 失败跳过：{err}", flush=True)
                continue
            with open(os.path.join(data_dir, f"{rec['plain']}.json"), "w",
                      encoding="utf-8") as f:
                json.dump(rec, f, ensure_ascii=False, separators=(",", ":"))
            search_idx.append(_search_entry(rec, symbol))
            for _sr in rec.get("ss") or []:
                _st = strat_stats.setdefault(
                    _sr.get("name"), {"w5": [], "w20": [], "trig": 0})
                _st["trig"] += int(_sr.get("triggers") or 0)
                if (_sr.get("triggers") or 0) >= 5:
                    if _sr.get("win5") is not None:
                        _st["w5"].append(float(_sr["win5"]))
                    if _sr.get("win20") is not None:
                        _st["w20"].append(float(_sr["win20"]))
            if done % 200 == 0:
                el = time.time() - t0
                print(f"[info] {done}/{len(syms)}，成功 {len(search_idx)}，"
                      f"失败 {len(failed)}，跳过 {len(skipped_nd) + len(skipped_sh)}，已用 {el:.0f}s，"
                      f"单只均 {el / done:.2f}s（墙钟）", flush=True)

    indices = []
    for sym, name in INDICES:
        try:
            ix = _build_index(data_mod, sym, name)
            if ix:
                indices.append(ix)
        except Exception as e:  # noqa: BLE001
            print(f"[warn] 指数 {sym} 失败跳过：{e}", flush=True)

    # —— 扩展专区（创业板/科创板/ST）：与主板完全相同的 _process_one 管线
    #    （含新鲜度守卫），产物隔离写 data/x/，索引另册 x_idx；不进主板的
    #    search_idx/top100/categories/boards/strategies/昨日对比。公告/新闻/
    #    龙虎榜个股回写在下面与主板合并处理（want 集合并集），整版龙虎榜
    #    lhb.json 的主板标记仍只认主板池。整段异常不中断建站。
    x_idx: list[dict] = []
    x_failed: list[str] = []
    x_skipped_nd: list[str] = []   # 专区跳过：无交易数据（日线 0 根）
    x_skipped_sh: list[str] = []   # 专区跳过：次新历史不足（日线 < 30 根）
    x_elapsed = 0.0
    if not args.no_expansion:
        try:
            from collections import Counter as _Counter

            forced = [c.strip() for c in args.codes.split(",")
                      if len(c.strip()) == 6 and c.strip().isdigit()] or None
            universe_x = load_expansion_universe(set(codes), forced)
            if args.limit and not forced:
                universe_x = universe_x[: args.limit]
            if forced or len(universe_x) >= EXP_MIN_TOTAL:
                cat_of = {u["code"]: u["cat"] for u in universe_x}
                cnt_u = _Counter(u["cat"] for u in universe_x)
                print(f"[info] 扩展专区股票池 {len(universe_x)} 只："
                      f"创业板 {cnt_u.get('cyb', 0)} / 科创板 "
                      f"{cnt_u.get('kcb', 0)} / ST {cnt_u.get('st', 0)}"
                      f"（腾讯枚举，与主板名单同源）", flush=True)
                x_dir = os.path.join(args.out, "data", "x")
                os.makedirs(x_dir, exist_ok=True)
                x_syms = [data_mod.normalize(u["code"]) for u in universe_x]
                # 专区基本面估值预热（与主板同等待遇）：合并进同一缓存
                try:
                    from app.fundamentals import fetch_valuation_map as _fvm

                    _zvq = _fvm(x_syms)
                    _oldq = data_mod.json_cache_get("fund_quote_v1",
                                                    24 * 3600) or {}
                    _oldq.update(_zvq)
                    data_mod.json_cache_set("fund_quote_v1", _oldq)
                    print(f"[info] 专区基本面估值预热：{len(_zvq)}/"
                          f"{len(x_syms)} 只有估值字段（腾讯行情）",
                          flush=True)
                except Exception as e:  # noqa: BLE001
                    print(f"[warn] 专区估值预热失败（不中断）："
                          f"{str(e)[:100]}", flush=True)
                t_x = time.time()
                done_x = 0
                with Pool(args.procs) as pool:
                    for symbol, rec, err in pool.imap_unordered(
                            _process_one, x_syms, chunksize=4):
                        done_x += 1
                        if rec is None:
                            if err == SKIP_NO_DATA:
                                x_skipped_nd.append(symbol)
                                print(f"[skip] 专区 {symbol} 跳过：无交易数据（日线 0 根）",
                                      flush=True)
                            elif err == SKIP_SHORT_HISTORY:
                                x_skipped_sh.append(symbol)
                                print(f"[skip] 专区 {symbol} 跳过：次新历史不足（日线 < 30 根）",
                                      flush=True)
                            else:
                                x_failed.append(symbol)
                                print(f"[warn] 专区 {symbol} 失败跳过：{err}",
                                      flush=True)
                            continue
                        cat = cat_of[rec["plain"]]
                        rec["board"] = cat
                        rec["board_label"] = EXP_LABELS[cat]
                        with open(os.path.join(x_dir, f"{rec['plain']}.json"),
                                  "w", encoding="utf-8") as f:
                            json.dump(rec, f, ensure_ascii=False,
                                      separators=(",", ":"))
                        ent = _search_entry(rec, symbol)
                        ent["bd"] = cat
                        x_idx.append(ent)
                        if done_x % 200 == 0:
                            elx = time.time() - t_x
                            print(f"[info] 专区 {done_x}/{len(x_syms)}，成功 "
                                  f"{len(x_idx)}，失败 {len(x_failed)}，跳过 "
                                  f"{len(x_skipped_nd) + len(x_skipped_sh)}，已用 "
                                  f"{elx:.0f}s，单只均 {elx / done_x:.2f}s"
                                  f"（墙钟）", flush=True)
                x_elapsed = time.time() - t_x
                print(f"[info] 专区分析完成：成功 {len(x_idx)}/{len(x_syms)}，"
                      f"失败 {len(x_failed)}，跳过 "
                      f"{len(x_skipped_nd) + len(x_skipped_sh)}，"
                      f"耗时 {x_elapsed:.0f}s，单只均 "
                      f"{x_elapsed / max(len(x_syms), 1):.2f}s（{args.procs} "
                      f"进程墙钟）", flush=True)
            else:
                print(f"[warn] 扩展专区枚举仅 {len(universe_x)} 只 < "
                      f"{EXP_MIN_TOTAL}，疑似抓取异常，本次跳过专区构建",
                      flush=True)
        except Exception as e:  # noqa: BLE001
            print(f"[warn] 扩展专区构建异常（不中断）：{str(e)[:120]}",
                  flush=True)

    # —— 参考信息：公司公告（全市场）+ 个股新闻（评分榜 Top N），不计入评分 ——
    ann_map: dict[str, list[dict]] = {}
    ann_ok = False
    try:
        ann_map, ann_ok = _fetch_announcements(
            {e["c"] for e in search_idx} | {e["c"] for e in x_idx})
    except Exception as e:  # noqa: BLE001
        print(f"[warn] 公告步骤异常，announcements 留空：{str(e)[:120]}", flush=True)
    top_news = [e["c"] for e in
                sorted(search_idx, key=lambda x: -x["sc"])[:NEWS_TOP_N]]
    news_map, news_secs = _fetch_news(top_news)
    if x_idx:  # 专区新闻：专区评分榜前 EXP_NEWS_TOP_N 只，口径与主板一致
        x_top_news = [e["c"] for e in
                      sorted(x_idx, key=lambda x: -x["sc"])[:EXP_NEWS_TOP_N]]
        x_news_map, x_news_secs = _fetch_news(x_top_news)
        news_map.update(x_news_map)
        news_secs = round(news_secs + x_news_secs, 1)
    for e in search_idx:  # 回写进每只股票的 data/<code>.json
        p = os.path.join(data_dir, f"{e['c']}.json")
        with open(p, encoding="utf-8") as f:
            rec = json.load(f)
        rec["announcements"] = ann_map.get(e["c"], [])
        rec["news"] = news_map.get(e["c"], [])
        with open(p, "w", encoding="utf-8") as f:
            json.dump(rec, f, ensure_ascii=False, separators=(",", ":"))
    for e in x_idx:  # 专区回写进 data/x/<code>.json
        p = os.path.join(args.out, "data", "x", f"{e['c']}.json")
        with open(p, encoding="utf-8") as f:
            rec = json.load(f)
        rec["announcements"] = ann_map.get(e["c"], [])
        rec["news"] = news_map.get(e["c"], [])
        with open(p, "w", encoding="utf-8") as f:
            json.dump(rec, f, ensure_ascii=False, separators=(",", ":"))

    # —— 龙虎榜（共用 app.lhb 数据层）：整版 lhb.json（最新可得交易日全市场
    #    榜单，15:35 构建时当日榜未发布 → 自动取最近交易日；晚间工作流再刷
    #    当日榜）+ 个股近 5 个交易日记录回写。席位缓存两处共用。
    lhb_meta: dict = {}
    lhb_board_date = ""
    try:
        from app.lhb import fetch_lhb, fetch_lhb_suite

        seat_cache: dict = {}
        universe = {e["c"] for e in search_idx}
        board = fetch_lhb_suite(universe, seat_cache=seat_cache)
        board["generated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
        with open(os.path.join(args.out, "lhb.json"), "w", encoding="utf-8") as f:
            json.dump(board, f, ensure_ascii=False, separators=(",", ":"))
        lhb_board_date = board.get("date", "")
        print(f"[info] lhb.json 整版榜单：日期 {lhb_board_date}，"
              f"{board.get('count', 0)} 只，source_ok={board.get('source_ok')}",
              flush=True)
        lhb_map = fetch_lhb(universe | {e["c"] for e in x_idx},
                            seat_cache=seat_cache)
        lhb_meta = lhb_map.pop("__meta__", {})
        lhb_ok = bool(lhb_meta.get("source_ok"))

        def _write_lhb(p: str, code: str) -> None:
            with open(p, encoding="utf-8") as f:
                rec = json.load(f)
            ent = lhb_map.get(code)
            if ent:
                rec["lhb"] = {"records": ent["records"],
                              "latest_date": ent["latest_date"],
                              "source_ok": True}
            else:
                rec["lhb"] = {"records": [], "latest_date": None,
                              "source_ok": lhb_ok,
                              "note": "" if lhb_ok else
                              (lhb_meta.get("note") or "龙虎榜数据源未取到（缺失）")}
            with open(p, "w", encoding="utf-8") as f:
                json.dump(rec, f, ensure_ascii=False, separators=(",", ":"))

        for e in search_idx:
            _write_lhb(os.path.join(data_dir, f"{e['c']}.json"), e["c"])
        for e in x_idx:  # 专区个股龙虎榜回写（整版 lhb.json 口径不变）
            _write_lhb(os.path.join(args.out, "data", "x", f"{e['c']}.json"),
                       e["c"])
        print(f"[info] 个股龙虎榜回写完成：近 5 个交易日有记录 "
              f"{lhb_meta.get('stocks', 0)} 只，source_ok={lhb_ok}", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"[warn] 龙虎榜步骤异常（不中断）：{str(e)[:120]}", flush=True)

    # —— 分类榜单（v3）：形态分组 / 指标信号 / 图形战法 / 公式选股，构建时
    #    算好写 categories.json（前端不现算）。名单按综合分降序、截 300。
    SIG_DEFS = [
        ("td_buy", "神奇九转买入", "神奇九转（TD 序列）买入结构完成"),
        ("macd_cross", "MACD 金叉", "DIF 今日上穿 DEA"),
        ("boll_break", "布林带上轨突破", "收盘今日上穿布林上轨（20,2）"),
        ("rsi_rebound", "RSI 超卖反弹", "RSI(14) 昨日 <30、今日拐头向上"),
        ("kdj_cross", "KDJ 金叉", "K 今日上穿 D 且 K<50"),
        ("vol_break60", "放量突破 MA60", "收盘上穿 MA60 且量比 ≥1.5"),
    ]
    FM_DEFS = [
        ("break60", "放量突破60日线", "收盘上穿 MA60，量比 ≥1.8"),
        ("pullback20", "缩量回踩20日线不破",
         "近 3 日回踩 MA20（低点在均线 -1.5%~+2% 内）不破、今日成交量 ≤0.7×5 日均量、MA20 上行且收盘在 MA60 上方"),
        ("macd_zero_cross", "MACD零轴上金叉", "DIF、DEA 均 >0 且 DIF 今日上穿 DEA"),
        ("sanxian", "三线开花",
         "MA120 与 MA250 粘合（差 <3%），MA20 位于两者上方且上行，收盘站上 MA20"),
        ("nianhe", "均线粘合放量突破",
         "昨日 MA5/10/20/60 最大价差 <4%，今日收盘站上四线且量比 ≥1.5"),
    ]
    from app.patterns import PATTERN_GROUPS

    categories: list[dict] = []

    def _board(key: str, title: str, note: str, codes: list[str]) -> None:
        categories.append({"key": key, "title": title, "note": note,
                           "count": len(codes), "codes": codes[:300]})

    by_score = sorted(search_idx, key=lambda x: -x["sc"])
    for g in PATTERN_GROUPS:
        _board(f"pat:{g}", f"形态 · {g}", "",
               [e["c"] for e in by_score if g in e.get("pg", [])])
    for key, title, note in SIG_DEFS:
        _board(f"sig:{key}", f"信号买入 · {title}", note,
               [e["c"] for e in by_score if key in e.get("sg", [])])
    SELL_SIG_DEFS = [
        ("td_sell", "神奇九转卖出", "神奇九转（TD 序列）卖出结构完成"),
        ("macd_dead_cross", "MACD 死叉", "DIF 今日下穿 DEA"),
        ("boll_break_down", "布林带下轨跌破", "收盘今日下穿布林下轨（20,2）"),
        ("rsi_overbought_fall", "RSI 超买拐头", "RSI(14) 昨日 >70、今日拐头向下"),
        ("kdj_dead_cross", "KDJ 死叉", "K 今日下穿 D 且 K>50"),
        ("vol_break60_down", "放量跌破 MA60", "收盘下穿 MA60 且量比 ≥1.5"),
    ]
    for key, title, note in SELL_SIG_DEFS:
        _board(f"ssig:{key}", f"信号卖出 · {title}", note,
               [e["c"] for e in by_score if key in e.get("ssg", [])])
    for tname in sorted({t for e in search_idx for t in e.get("tc", [])}):
        _board(f"tac:{tname}", f"战法 · {tname}", "日线近似识别",
               [e["c"] for e in by_score if tname in e.get("tc", [])])
    for key, title, note in FM_DEFS:
        _board(f"fm:{key}", f"公式 · {title}", note,
               [e["c"] for e in by_score if key in e.get("fm", [])])
    # —— 战法榜：六十五式全部设 strat 榜（侦察整合轮起）。v5 十三式
    #    另有 tac/fm 等价分组榜（同源同口径），两边并存不冲突；专区
    #    个股详情与主板同一管线，战法命中/回放同样具备（专区单独成
    #    榜的口径不变，榜单文件为主板口径）。 ——
    from app.strategies import STRATEGIES as _STRATS

    for sname, _fn in _STRATS:
        _board(f"strat:{sname}", f"战法 · {sname}", "命名战法当日命中",
               [e["c"] for e in by_score if sname in e.get("st", [])])
    with open(os.path.join(args.out, "categories.json"), "w",
              encoding="utf-8") as f:
        json.dump({"generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
                   "boards": categories},
                  f, ensure_ascii=False, separators=(",", ":"))
    print(f"[info] categories.json：{len(categories)} 个榜单，"
          f"非空 {[b['title'] for b in categories if b['count']][:8]}…", flush=True)

    # —— 单项榜单（v6）：资金（新浪超大单 3 日净额）/ 换手（收盘）/ 形态分 /
    #    技术分，各 Top 20，写 boards.json。口径与日期随榜标注；个股资金
    #    数据在 _process_one 已随 analyze 的资金证据一并取回（cap.net3），
    #    这里只做排序截断，不再额外发请求。——
    def _top20(key: str, valkey: str, entries=None) -> list[dict]:
        rows = [e for e in (search_idx if entries is None else entries)
                if e.get(valkey) is not None]
        rows.sort(key=lambda e: -e[valkey])
        return [{"c": e["c"], "v": e[valkey],
                 **({"d": e["csd"]} if key == "capital" else {})}
                for e in rows[:20]]

    def _rank_boards(entries) -> dict:
        """单项榜四件套（资金/换手/形态/技术），与 boards.json 同结构同口径；
        专区以专区池 entries 单独成榜（用户 2026-12-09：非主板内部要与
        主板同套榜单）。"""
        return {
            "capital": {"title": "资金榜 · 超大单 3 日净流入",
                        "note": "新浪 MoneyFlow 超大单口径，3 日净额（亿元）；"
                                "日期为各股资金流最新日期（非主板池内单独成榜）",
                        "rows": _top20("capital", "cap3", entries)},
            "turnover": {"title": "换手榜 · 收盘换手率",
                         "note": "收盘换手率（%）：腾讯快照口径，缺失时以当日成交量/流通股本自算兜底（非主板池内单独成榜）",
                         "rows": _top20("turnover", "turn", entries)},
            "pattern": {"title": "形态榜 · 形态分",
                        "note": "引擎形态分（K线/均线/底部形态综合，非主板池内单独成榜）",
                        "rows": _top20("pattern", "scp", entries)},
            "tech": {"title": "技术榜 · 技术分",
                     "note": "引擎技术分（63 项指标状态加权，非主板池内单独成榜）",
                     "rows": _top20("tech", "sct", entries)},
        }

    boards = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "boards": {
            "capital": {"title": "资金榜 · 超大单 3 日净流入",
                        "note": "新浪 MoneyFlow 超大单口径，3 日净额（亿元）；"
                                "日期为各股资金流最新日期",
                        "rows": _top20("capital", "cap3")},
            "turnover": {"title": "换手榜 · 收盘换手率",
                         "note": "收盘换手率（%）：腾讯快照口径，缺失时以当日成交量/流通股本自算兜底；盘中口径见盘中页换手榜",
                         "rows": _top20("turnover", "turn")},
            "pattern": {"title": "形态榜 · 形态分",
                        "note": "引擎形态分（K线/均线/底部形态综合）",
                        "rows": _top20("pattern", "scp")},
            "tech": {"title": "技术榜 · 技术分",
                     "note": "引擎技术分（63 项指标状态加权）",
                     "rows": _top20("tech", "sct")},
        },
    }
    with open(os.path.join(args.out, "boards.json"), "w", encoding="utf-8") as f:
        json.dump(boards, f, ensure_ascii=False, separators=(",", ":"))
    print("[info] boards.json：资金 "
          f"{len(boards['boards']['capital']['rows'])} / 换手 "
          f"{len(boards['boards']['turnover']['rows'])} / 形态 "
          f"{len(boards['boards']['pattern']['rows'])} / 技术 "
          f"{len(boards['boards']['tech']['rows'])} 行", flush=True)

    # —— 策略库（超越轮，侦察整合轮扩至六十五式）：六十五式白话卡原料写 strategies.json ——
    # 家族与白话规则在此公示（与 strategies.py / strategy_backtest.py 的
    # 回放口径同源）；今日命中从 search_idx 的 st 字段数；历史胜率 =
    # 各股本标的回放（触发 ≥5 次的股票）5/20 日胜率的中位数，样本股
    # 不足 10 只时不给数（前端显示「胜率统计中（样本不足）」），不编造。
    STRAT_META = {
        "趋势突破式": ("趋势", "收盘价创近 60 日新高、成交量放大到平时的 1.5 倍以上——突破平台往上冲的第一天。"),
        "量价异动式": ("量价", "先悄悄缩量横盘很久，突然放出 2 倍以上的量大涨 3% 以上——资金开始动手。"),
        "超跌反弹式": ("反转", "连跌到神奇九转买入结构完成（跌过头了）、当天不再创新低——超跌后容易反弹。"),
        "趋势确认式": ("趋势", "股价站上 34 日均线、均线还在往上走，MACD 或短均线至少一个配合多头——趋势确认。"),
        "涨停打板式": ("强势", "当天涨停（涨幅 9.5% 以上）、放量、且位置不在近 120 日的高位区——强势打板。"),
        "横盘突破式": ("趋势", "横盘平台窄幅震荡（振幅 15% 内）后收盘突破平台上沿、放量 1.5 倍——蓄势突破。"),
        "空中加油式": ("量价", "前面已涨过一段（15% 以上），回踩 10 天不破 20 日线、缩量，今天重新放量上涨——中继加油。"),
        "圆弧底式": ("反转", "走势走出圆弧底形态——慢慢跌不动了、开始磨底回升。"),
        "缺口战法式": ("强势", "向上跳空缺口不回补、缺口上方站稳——强势缺口跟随。"),
        "均线粘合放量突破式": ("趋势", "5/10/20/60 日均线粘在一起（差 <4%）后，收盘一举站上四线并放量——粘合突破。"),
        "MACD零轴上金叉式": ("技术", "MACD 的 DIF、DEA 都在零轴上方（强势区）时 DIF 上穿 DEA 金叉。"),
        "缩量回踩20日线式": ("量价", "上升趋势里缩量回踩 20 日线不破（量缩到 5 日均量的 0.7 倍内）——回踩低吸点。"),
        "三线开花式": ("趋势", "120 日与 250 日均线粘合，20 日线从上方张口上行——三线开花。"),
        "放量突破60日线式": ("趋势", "收盘上穿 60 日线（牛熊线）且放量 1.8 倍以上。"),
        "老鸭头式": ("形态", "均线走出老鸭头形状：冲高、回踩不破 60 日线、再重新金叉放量——二次起飞。"),
        "单阳不破式": ("形态", "一根大阳线后，几根 K 线横盘不跌破这根阳线的低点——强势整理。"),
        "多方炮式": ("形态", "两根阳线夹一根阴线（阳-阴-阳）——多方炮看涨组合。"),
        "平台突破式": ("趋势", "平台箱体整理后放量突破箱体上沿。"),
        "黄金坑式": ("反转", "急跌砸出一个坑后快速收回、量能萎缩到地量——黄金坑。"),
        "海底捞月式": ("反转", "长期均线走平后，短均线下穿再上穿形成捞月形态——底部转强。"),
        "仙人指路式": ("形态", "冲高留长上影线试盘，次日不跌反涨——主力试盘后的指路。"),
        "金蜘蛛式": ("形态", "5/10/20 日均线在同一点附近先后金叉、向上发散——金蜘蛛。"),
        "回踩年线式": ("趋势", "上升趋势里股价回踩 250 日年线不破、重新收阳站稳——年线支撑低吸点。"),
        "停机坪式": ("强势", "涨停后不回落，在高位横盘 3~6 天缩量整理——像飞机停在停机坪，随时可能再起飞。"),
        "涨停洗盘式": ("强势", "涨停次日阴线洗盘但不破涨停阳线半分位，随后 1~2 天重新收复涨停收盘价。"),
        "一进二式": ("强势", "昨天是近期首板，今天高开 2% 以上直接二板——首板次日的接力信号。"),
        "跌停错杀式": ("反转", "上升趋势中的股票突然跌停，1~3 天内就收复跌停前价位——疑似错杀后的修复。"),
        "龙回头式": ("强势", "前期龙头从高点回撤 8%~25%、缩量回踩 10 日线后收阳——龙头回头再上车的机会。"),
        "首阴式": ("强势", "连续 2 板以上后第一根阴线——强势股第一次分歧，次日看能否反包。"),
        "一阳穿三线式": ("趋势", "一根阳线一口气穿过 5/10/20 三条均线并放量——多头一阳定势。"),
        "出水芙蓉式": ("趋势", "均线粘合后一根大阳线穿过三线、涨幅 5% 以上放量——像芙蓉出水，一举脱离盘整。"),
        "蛟龙出海式": ("趋势", "低位一根阳线穿过三条均线、放量 2 倍以上——蛟龙出海，底部启动。"),
        "涨停回马枪式": ("强势", "涨停后缩量回踩几天不破位，今天重新站上当时涨停收盘价——回马枪再攻。"),
        "双响炮式": ("强势", "30 天内出现两个涨停、中间整理不破位，今日再涨停——双响炮。"),
        "二板定龙头式": ("强势", "二板当天成交量比首板放大 1.5 倍以上——二板定龙头的量能确认。"),
        "龙头反包式": ("强势", "强势股大阴线后 1~3 天大阳线反包整根阴线实体——分歧转一致。"),
        "二波战法式": ("强势", "第一波涨 30% 以上、回调 15%~35% 后，今天放量突破第一波前高——第二波启动。"),
        "弱转强式": ("强势", "昨天烂板或大阴，今天高开 3% 以上直接涨停——弱转强。"),
        "T字板式": ("强势", "涨停开盘、盘中开板砸到涨幅 6.5% 以内又回封——T 字板，分歧后回封。"),
        "红杏出墙式": ("趋势", "股价下跌或低位横盘后，收盘上穿走平的 13 日均线——红杏出墙，初露头角。"),
        "蚂蚁上树式": ("趋势", "13/34/55 日均线粘合，股价小阳线慢慢爬升站上 55 线——蚂蚁上树，温和上行。"),
        "黑客点击式": ("趋势", "13 日线与 55 日线几乎重合，股价开盘在 55 线上、收阴回踩不破——蓄势待发点。"),
        "梅开二度式": ("趋势", "13 日线第二次金叉 34 日线，且两次金叉之间股价不破 55 线——梅开二度。"),
        "揭竿而起式": ("趋势", "均线粘合后一根 3% 以上阳线站上全部均线、创 5 日新高并放量——揭竿而起。"),
        "三线推进式": ("趋势", "13/34/55 日均线多头排列齐头上行，前期横盘振幅小于 30%——三线推进。"),
        "投石问路式": ("趋势", "13 日线刚金叉 34 日线但还在 55 日线下方——投石问路，试探性转强。"),
        "三金叉见底式": ("趋势", "3 天内均线金叉、成交量金叉、MACD 金叉同时出现且股价在 60 日线附近低位——三金叉见底。"),
        "青龙取水式": ("趋势", "股价沿 60 日线盘升、回踩 60 线附近出现地量，今天收阳站回——青龙取水。"),
        "葛兰碧买点式": ("趋势", "按葛兰碧均线八大法则的四类买点：均线转升上穿、回踩均线不破、急跌乖离过大后收阳等。"),
        "黄金柱式": ("量价", "倍量或阶段高量阳线后 3 天不跌破它的开盘价、量能递减——黄金柱确认，主力护盘。"),
        "回踩黄金线式": ("量价", "黄金柱确立后股价回踩它的开盘价（黄金线）不破，放量收阳——回踩支撑再启动。"),
        "高量不破式": ("量价", "倍量/阶段高量大阳后 3~10 天收盘价始终不破它的开盘价——高量不破，后市看多。"),
        "极阴次阳式": ("量价", "昨天放量大阴，今天阳线收复阴线实体一半以上——极阴次阳，止跌信号。"),
        "假阴真阳式": ("量价", "昨天高开收阴但没跌破前天收盘（假阴线）且放量，今天收盘过昨天开盘——假阴真阳。"),
        "百日低量式": ("量价", "昨天成交量是近 100 天地量，今天倍量大涨 2% 以上——地量见地价后的启动。"),
        "梯量柱式": ("量价", "成交量连续 3 天逐日递增一成以上，第四天量价不背离——梯量柱，资金稳步进场。"),
        "凹口淘金式": ("量价", "一根缩量长阴砸出凹口，随后在其收盘价附近横盘企稳，今天阳线启动——凹口淘金。"),
        "长腿踩线式": ("量价", "昨天长下影线（下影至少 2 倍实体）正好踩在 20/60 日线或前期低点，今天收阳确认。"),
        "价升量缩式": ("量价", "股价创 20 日新高但成交量不到前期最大量一半、均量萎缩——价升量缩，筹码锁定（日线近似）。"),
        "倍量过左峰式": ("形态", "成交量是昨天 2 倍以上，收盘一举突破左侧 120 日最高价——倍量过左峰。"),
        "接力小双阳式": ("形态", "40 天内走出两个低点相近的双底，随后两根阳线接力且低点抬高——接力小双阳。"),
        "价托式": ("形态", "5/10/20 日均线先后金叉围成一个托举区、20 日线走升——均线价托。"),
        "MACD底背离式": ("技术", "股价创 30 日新低但 MACD 的 DIF 没创新低，随后金叉——底背离转强（日线近似）。"),
        "筹码低位单峰密集式": ("筹码", "按本站日线换手模型估算：筹码集中在低位一个窄峰（70% 筹码价宽小于 10%）——低位单峰密集（模型估算，非 Level-2）。"),
        "月线反转式": ("反转", "月线级别：月收盘站上 5 月线、5 月线由平转升——月线反转，中期趋势转多。"),
    }
    import statistics as _stats

    strat_lib = []
    for _sname, _fn in _STRATS:
        _fam, _plain = STRAT_META.get(_sname, ("其他", ""))
        _hits = [e["c"] for e in by_score if _sname in e.get("st", [])]
        _agg = strat_stats.get(_sname, {"w5": [], "w20": [], "trig": 0})
        _sample = len(_agg["w5"])
        strat_lib.append({
            "name": _sname, "family": _fam, "plain": _plain,
            "hits": len(_hits), "codes": _hits[:300],
            "win5_med": round(_stats.median(_agg["w5"]), 1) if _sample >= 10 else None,
            "win20_med": round(_stats.median(_agg["w20"]), 1) if _sample >= 10 else None,
            "sample_stocks": _sample, "triggers_total": _agg["trig"],
        })
    strategies_doc = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "composite_card": {
            "title": "多维共振综合评分（本站综合分构成）",
            "plain": ("一只股票的综合分由四块加权：形态（K 线与均线形态）"
                      "25%、技术（63 项指标状态）30%、理论（缠论/江恩/道氏/"
                      "波浪四论方向）30%、资金（新浪超大单口径）15%；资金"
                      "数据缺失时改为形态 30% / 技术 35% / 理论 35%。"
                      "另有两条修正：命中战法 ≥2 式加 3 分；近 5 日跌幅 "
                      "≥12% 触发风控、综合分封顶 52。15 个来源的方向投票"
                      "构成共振（多/空/中性计数在个股页公示）。"),
        },
        "strategies": strat_lib,
        "note": ("今日命中 = 当日收盘满足该式入场条件的股票数（全市场主板"
                 "非 ST）；历史胜率 = 触发 ≥5 次的股票各自回放 5/20 日"
                 "胜率的中位数，样本股 <10 只时显示「胜率统计中（样本"
                 "不足）」。回放出场口径：收盘连续 2 日跌破 MA20 或持有"
                 "满 20 个交易日（统一口径，见个股页策略信号）。"),
    }
    with open(os.path.join(args.out, "strategies.json"), "w",
              encoding="utf-8") as f:
        json.dump(strategies_doc, f, ensure_ascii=False, separators=(",", ":"))
    print(f"[info] strategies.json：{len(strat_lib)} 式，"
          f"有胜率样本 {sum(1 for s in strat_lib if s['win5_med'] is not None)} 式，"
          f"今日命中合计 {sum(s['hits'] for s in strat_lib)}", flush=True)

    top100 = [e["s"] for e in sorted(search_idx, key=lambda x: -x["sc"])[:100]]

    # —— 缠论精算（chan.py 多级别联立）：全量后处理——凡进详情的主板
    #    股票一律计算，写入各自 data/<code>.json 的 chan_precision
    #    （用户 2026-12-02 拍板：不再分 Top 名单，每只票都要有；构建
    #    变重为已知代价）。子进程隔离调用 chanpy 环境；本机未部署
    #    （如 GitHub Actions）时整段跳过、前端显示缺失，不中断构建。
    chan_ok = 0
    try:
        from app.chan_precision import chan_env_available

        if chan_env_available():
            plain_of = {e["s"]: e["c"] for e in search_idx}
            all_syms = [e["s"] for e in search_idx]
            t_chan = time.time()
            with Pool(min(4, args.procs)) as pool:
                for symbol, cp in pool.imap_unordered(_chan_one, all_syms):
                    p = os.path.join(data_dir, f"{plain_of[symbol]}.json")
                    with open(p, encoding="utf-8") as f:
                        rec = json.load(f)
                    rec["chan_precision"] = cp
                    with open(p, "w", encoding="utf-8") as f:
                        json.dump(rec, f, ensure_ascii=False, separators=(",", ":"))
                    if cp.get("available"):
                        chan_ok += 1
            print(f"[info] 缠论精算完成：全量 {len(all_syms)} 只中 "
                  f"{chan_ok} 只可用，耗时 {time.time() - t_chan:.0f}s",
                  flush=True)
        else:
            print("[warn] chan.py 环境未部署，跳过缠论精算（站点显示缺失）",
                  flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"[warn] 缠论精算步骤异常（不中断）：{str(e)[:120]}", flush=True)

    # trade_date = 数据实际日期：取全部成功个股 data_date 的众数（数据日期
    # 分布多数即真值；绝不拿构建日期冒充——2026-12-02 事故教训）
    from collections import Counter

    date_counts = Counter(e.get("d") for e in search_idx if e.get("d"))
    trade_date = date_counts.most_common(1)[0][0] if date_counts else ""
    fresh_counts = Counter(e.get("fr") for e in search_idx)
    elapsed = time.time() - t0
    index = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "trade_date": trade_date,
        "indices": indices,
        "top100": top100,
        "search": sorted(search_idx, key=lambda x: x["c"]),
        "stats": {"total": len(syms), "ok": len(search_idx), "failed": failed,
                  "skipped_no_data": skipped_nd,
                  "skipped_short_history": skipped_sh,
                  "elapsed_s": round(elapsed, 1),
                  "per_stock_s": round(elapsed / max(len(syms), 1), 3),
                  "announcements_source_ok": ann_ok,
                  "announcements_stocks": len(ann_map),
                  "news_top_n": NEWS_TOP_N, "news_stocks": len(news_map),
                  "news_elapsed_s": news_secs,
                  "chan_precision_stocks": chan_ok,
                  "fresh_ok": fresh_counts.get("ok", 0),
                  "fresh_live": fresh_counts.get("live", 0),
                  "fresh_stale": fresh_counts.get("stale", 0),
                  "lhb_source_ok": bool(lhb_meta.get("source_ok")),
                  "lhb_stocks": lhb_meta.get("stocks", 0),
                  "lhb_board_date": lhb_board_date,
                  "categories": len(categories)},
    }

    # —— 扩展专区索引 xindex.json（与 index.json 隔离：专区自己的综合分
    #    Top50 + 三类小榜 + 搜索索引；主板 index 的 top100/search/stats
    #    口径完全不变，这里只在 index 上附加 expansion 摘要字段） ——
    if x_idx or x_failed or x_skipped_nd or x_skipped_sh:
        from collections import Counter as _Counter2

        x_by_score = sorted(x_idx, key=lambda e: -e["sc"])
        x_date_counts = _Counter2(e.get("d") for e in x_idx if e.get("d"))
        x_counts_ok = {k: sum(1 for e in x_idx if e["bd"] == k)
                       for k in EXP_LABELS}
        xindex = {
            "generated_at": index["generated_at"],
            "trade_date": (x_date_counts.most_common(1)[0][0]
                           if x_date_counts else ""),
            "total": len(x_idx) + len(x_failed) + len(x_skipped_nd)
                     + len(x_skipped_sh), "ok": len(x_idx),
            "failed": x_failed,
            "skipped_no_data": x_skipped_nd,
            "skipped_short_history": x_skipped_sh, "counts": x_counts_ok,
            "elapsed_s": round(x_elapsed, 1),
            "top50": [e["s"] for e in x_by_score[:50]],
            "boards": {k: [e["s"] for e in x_by_score if e["bd"] == k][:50]
                       for k in EXP_LABELS},
            "rank_boards": _rank_boards(x_idx),
            "search": sorted(x_idx, key=lambda e: e["c"]),
            "note": ("创业板（300/301 开头）· 科创板（688 开头）· ST（名称含 "
                     "ST，跨板块按名称判定）专区：与主板同一套引擎全套分析"
                     "（形态/技术/理论/资金/综合评分/关键位/筹码），单独成栏，"
                     "不并入主板任何榜单、筛选与统计。名单与主板同源（腾讯"
                     "枚举，构建时实时生成）；退市整理期（名称含「退」）"
                     "不收录。"),
        }
        with open(os.path.join(args.out, "xindex.json"), "w",
                  encoding="utf-8") as f:
            json.dump(xindex, f, ensure_ascii=False, separators=(",", ":"))
        index["expansion"] = {"ok": len(x_idx), "failed": len(x_failed),
                              "skipped": len(x_skipped_nd) + len(x_skipped_sh),
                              "counts": x_counts_ok,
                              "trade_date": xindex["trade_date"],
                              "elapsed_s": round(x_elapsed, 1)}
        print(f"[info] xindex.json：专区 {len(x_idx)} 只（创业板 "
              f"{x_counts_ok['cyb']} / 科创板 {x_counts_ok['kcb']} / ST "
              f"{x_counts_ok['st']}），数据日期 {xindex['trade_date']}",
              flush=True)

        # —— 专区缠论精算（与主板同等待遇、全量）：专区凡进详情的一律
        #    计算，写入各自 data/x/<code>.json 的 chan_precision，口径与
        #    主板全量精算完全一致。整段异常不中断建站。 ——
        if x_idx:
            x_chan_ok = 0
            try:
                from app.chan_precision import chan_env_available

                if chan_env_available():
                    _x_plain = {e["s"]: e["c"] for e in x_idx}
                    _x_dir = os.path.join(args.out, "data", "x")
                    _x_syms = [e["s"] for e in x_idx]
                    _t_chan_x = time.time()
                    with Pool(min(4, args.procs)) as pool:
                        for symbol, cp in pool.imap_unordered(
                                _chan_one, _x_syms):
                            p = os.path.join(_x_dir,
                                             f"{_x_plain[symbol]}.json")
                            with open(p, encoding="utf-8") as f:
                                rec = json.load(f)
                            rec["chan_precision"] = cp
                            with open(p, "w", encoding="utf-8") as f:
                                json.dump(rec, f, ensure_ascii=False,
                                          separators=(",", ":"))
                            if cp.get("available"):
                                x_chan_ok += 1
                    index["stats"]["chan_precision_x_stocks"] = x_chan_ok
                    print(f"[info] 专区缠论精算完成：全量 {len(_x_syms)} 只中 "
                          f"{x_chan_ok} 只可用，耗时 "
                          f"{time.time() - _t_chan_x:.0f}s", flush=True)
                else:
                    print("[warn] chan.py 环境未部署，跳过专区缠论精算"
                          "（站点显示缺失）", flush=True)
            except Exception as e:  # noqa: BLE001
                print(f"[warn] 专区缠论精算异常（不中断）：{str(e)[:120]}",
                      flush=True)

    # —— P5 昨日对比：拉线上已部署 index/categories 做基线（子集构建名单
    #    不完整会误报，故 --limit 时跳过对比、只标无基线） ——
    if not args.limit:
        try:
            name_of = {e["s"]: e["n"] for e in search_idx}
            index["changes"] = _changes_vs_baseline(top100, categories, name_of)
            _ch = index["changes"]
            print(f"[info] 昨日对比：基线 {_ch.get('baseline_date')}，综合榜新入选 "
                  f"{len((_ch.get('top100') or {}).get('new_in', []))} / 跌出 "
                  f"{len((_ch.get('top100') or {}).get('out', []))}", flush=True)
        except Exception as e:  # noqa: BLE001
            print(f"[warn] 昨日对比异常（不中断）：{str(e)[:100]}", flush=True)
            index["changes"] = {"baseline_date": None, "note": "暂无昨日基线"}
    else:
        index["changes"] = {"baseline_date": None, "note": "子集构建未做昨日对比"}

    if refdata_doc:
        index["stats"]["refdata"] = {
            k: {"ok": v["ok"], "n": v["n"]}
            for k, v in refdata_doc["meta"].items()}
    with open(os.path.join(args.out, "index.json"), "w", encoding="utf-8") as f:
        json.dump(index, f, ensure_ascii=False, separators=(",", ":"))
    # 防错检查（2026-12-11）：构建时校验搜索索引重复代码，写 guardrails.json
    try:
        from app.guardrails import PREREG as _PREREG, multiple_testing as _mt
        _codes = [e.get("s") or e.get("c") for e in search_idx]
        _dup = len(_codes) - len(set(_codes))
        with open(os.path.join(args.out, "guardrails.json"), "w", encoding="utf-8") as _f:
            json.dump({"generated_at": index.get("generated_at"), "trade_date": index.get("trade_date"),
                       "checks": [{"name": "搜索索引重复代码", "status": "fail" if _dup else "pass",
                                   "detail": f"{len(_codes)} 只，重复 {_dup}"},
                                  {"name": "多重检验提醒", "status": "warn", "detail": _mt(39)}],
                       "prereg": _PREREG}, _f, ensure_ascii=False)
        print(f"[info] guardrails.json 已生成（重复代码 {_dup}）", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"[warn] guardrails.json 失败（不中断）：{str(e)[:100]}", flush=True)


    # —— ROUND7 市场级参考数据文件 refdata.json：两融趋势/调研热度榜/
    #    解禁日历/高质押榜/概念板块榜/金十宏观历史/连板梯队 + 每类来源
    #    与口径（meta），前端总览独立加载，不影响既有文件口径。 ——
    if refdata_doc:
        try:
            with open(os.path.join(args.out, "refdata.json"), "w",
                      encoding="utf-8") as f:
                json.dump({"generated_at": refdata_doc["generated_at"],
                           "market": refdata_doc["market"],
                           "meta": refdata_doc["meta"]},
                          f, ensure_ascii=False, separators=(",", ":"))
            print("[info] refdata.json 已生成（市场级参考数据）", flush=True)
        except Exception as e:  # noqa: BLE001
            print(f"[warn] refdata.json 写入失败（不中断）："
                  f"{str(e)[:100]}", flush=True)

    # —— 侦察整合轮：行业轮动评分 + 风格温度计 rotation.json ——
    if rotation_doc:
        try:
            with open(os.path.join(args.out, "rotation.json"), "w",
                      encoding="utf-8") as f:
                json.dump(rotation_doc, f, ensure_ascii=False,
                          separators=(",", ":"))
            print("[info] rotation.json 已生成（行业轮动+风格温度计）",
                  flush=True)
        except Exception as e:  # noqa: BLE001
            print(f"[warn] rotation.json 写入失败（不中断）："
                  f"{str(e)[:100]}", flush=True)

    # —— ROUND6 全市场代码表（沪深京）：发布到站点根目录，供盘中快照
    #    通道算全市场广度（快照工作流以已部署站点为基底，能直接读到）。
    #    名单以新浪全市场快照枚举为准（含北交所）；枚举失败用本站主板+
    #    专区名单兜底并如实标注（缺北交所）。快照侧另有 ≥4500 只护栏，
    #    子集构建写出的残缺名单不会被当成全市场。
    try:
        _am_syms: list[str] | None = None
        _am_src = ""
        try:
            import akshare as _ak_am

            _spot = _ak_am.stock_zh_a_spot_sina()
            if _spot is not None and len(_spot) >= 4500:
                _am_syms = sorted(set(_spot["代码"].astype(str)))
                _am_src = "新浪全市场快照枚举（含北交所）"
        except Exception:  # noqa: BLE001
            _am_syms = None
        if not _am_syms:
            _am_syms = sorted({e["s"] for e in search_idx}
                              | {e["s"] for e in x_idx})
            _am_src = "本站主板+专区名单（新浪枚举失败兜底，缺北交所）"
        with open(os.path.join(args.out, "allmarket_codes.json"), "w",
                  encoding="utf-8") as f:
            json.dump({"generated_at": index["generated_at"],
                       "count": len(_am_syms), "symbols": _am_syms,
                       "source": _am_src},
                      f, ensure_ascii=False, separators=(",", ":"))
        print(f"[info] allmarket_codes.json：{len(_am_syms)} 只"
              f"（{_am_src}）", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"[warn] 全市场代码表失败（不中断）：{str(e)[:100]}",
              flush=True)

    # —— v2 市场级文件：情绪 + 外围 + 板块资金 Top10 + 板块决策榜（站点根目录，
    #    新增文件不影响 intraday 工作流校验：其只查 data/ 数量与 index/intraday 非空）
    if v2_market:
        market = {
            "generated_at": index["generated_at"], "trade_date": index["trade_date"],
            "sentiment": v2_market.get("sentiment"),
            "overseas": v2_market.get("overseas"),
            "sector_fund_top10": v2_market.get("sector_fund_top10", []),
            "sector_decisions": (v2_market.get("sector_decisions") or {}).get("sectors", []),
            "sector_overview": (lambda ov: {"top10": ov.get("top10", []),
                                            "avoid5": ov.get("avoid5", []),
                                            "industries": ov.get("industries", []),
                                            "states": ov.get("states", {}),
                                            "total": ov.get("total", 0),
                                            "note": ov.get("note", ""),
                                            "direction": (v2_market.get("index_diag") or {}).get("direction"),
                                            "generated_at": ov.get("generated_at", "")}
                                )(v2_market.get("sector_overview") or {}),
        }
        with open(os.path.join(args.out, "market.json"), "w", encoding="utf-8") as f:
            json.dump(market, f, ensure_ascii=False, separators=(",", ":"))
        print("[info] market.json 已生成（情绪/外围/板块资金/板块决策）", flush=True)
        # —— 超越轮独立文件：指数诊断卡 + 板块买卖点信号 ——
        if v2_market.get("index_diag"):
            # —— ROUND5：指数详情页数据（idxdata/<symbol>.json）——
            try:
                v2_market["index_diag"]["details"] = _build_index_details(
                    args.out, v2_market.get("index_diag_old") or {})
            except Exception as e:  # noqa: BLE001
                print(f"[warn] 指数详情构建失败（不中断）：{str(e)[:100]}",
                      flush=True)
                v2_market["index_diag"]["details"] = []
            with open(os.path.join(args.out, "indices.json"), "w",
                      encoding="utf-8") as f:
                json.dump(v2_market["index_diag"], f,
                          ensure_ascii=False, separators=(",", ":"))
            print("[info] indices.json 已生成（指数诊断卡）", flush=True)

    tpl = os.path.join(ROOT, "tools", "site_index_template.html")
    with open(tpl, encoding="utf-8") as f:
        html = f.read()
    with open(os.path.join(args.out, "index.html"), "w", encoding="utf-8") as f:
        f.write(html)

    # —— 盘中页收盘快照：全量部署是整站替换，必须同时产出 intraday.json，
    #    否则盘中页会 404。优先用实时行情口径（收盘后即当日最终行情），
    #    拉不到时用 index 数据派生兜底（成交额为收盘价×成交量近似、换手榜留空）。
    try:
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        import build_intraday as bi

        snap = bi.build_snapshot(out_dir=args.out)
        snap["mode"] = "close"
        bi.write_snapshot(snap, os.path.join(args.out, "intraday.json"))
        print("[info] intraday.json 收盘快照已生成（实时行情口径）", flush=True)
        if x_idx:  # 专区收盘快照同等待遇（整站替换必须同时产出，否则 404）
            try:
                zentries = [{"c": e["c"], "s": e["s"], "bd": e["bd"]}
                            for e in x_idx]
                zsnap = bi.build_zone_snapshot(zentries)
                zsnap["mode"] = "close"
                bi.write_snapshot(zsnap,
                                  os.path.join(args.out, "xintraday.json"))
                print("[info] xintraday.json 专区收盘快照已生成"
                      "（实时行情口径）", flush=True)
            except Exception as e:  # noqa: BLE001
                print(f"[warn] 专区收盘快照失败（不中断）：{str(e)[:100]}",
                      flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"[warn] intraday 收盘快照拉行情失败，改用 index 数据派生："
              f"{str(e)[:100]}", flush=True)
        rows = [{
            "c": x["c"], "s": x["s"], "n": x["n"], "p": x["p"], "pct": x["chg"],
            "amount": int(x["p"] * x["vol"] * 100) if x.get("vol") else None,
            "turnover": None,
        } for x in search_idx]
        by_pct = sorted(rows, key=lambda r: -(r["pct"] or 0))
        snap = {
            "generated_at": index["generated_at"], "mode": "close",
            "indices": [{"code": i["code"], "name": i["name"],
                         "close": i["close"], "chg": i["chg"]} for i in indices],
            "breadth": {"total": len(rows),
                        "up": sum(1 for r in rows if (r["pct"] or 0) > 0),
                        "down": sum(1 for r in rows if (r["pct"] or 0) < 0),
                        "flat": sum(1 for r in rows if (r["pct"] or 0) == 0),
                        "caliber": "本站覆盖（主板非ST，index 派生口径）",
                        "source": "日构建 index 数据派生（实时行情未取到时的兜底）"},
            "limit_caliber": ("主板非ST口径：涨跌幅 ±9.7% 近似判定"
                              "（index 派生）；全市场口径见盘中快照通道"),
            "limit_up": sum(1 for r in rows if (r["pct"] or 0) >= 9.7),
            "limit_down": sum(1 for r in rows if (r["pct"] or 0) <= -9.7),
            "top_gainers": by_pct[:20], "top_losers": by_pct[-20:][::-1],
            "top_amount": sorted((r for r in rows if r["amount"]),
                                 key=lambda r: -r["amount"])[:20],
            "top_turnover": [],
            "sentiment": None, "news": [], "news_jin10": [], "sector_funds": [],
            "seal_top": [], "seal_book": {}, "order_alerts": [],
            "order_book_note": "派生口径快照无五档盘口数据，封单榜以盘中快照为准",
        }
        with open(os.path.join(args.out, "intraday.json"), "w",
                  encoding="utf-8") as f:
            json.dump(snap, f, ensure_ascii=False, separators=(",", ":"))
        print("[info] intraday.json 收盘快照已生成（index 派生口径）", flush=True)
        if x_idx:  # 专区派生兜底（与主板派生口径一致：成交额=价×量近似）
            try:
                zrows = [{
                    "c": x["c"], "s": x["s"], "n": x["n"], "p": x["p"],
                    "pct": x["chg"],
                    "amount": (int(x["p"] * x["vol"] * 100)
                               if x.get("vol") else None),
                    "turnover": x.get("turn"), "bd": x["bd"],
                } for x in x_idx]
                zsnap = bi.assemble_zone_snapshot(zrows, {}, [], [],
                                                  mode="close")
                with open(os.path.join(args.out, "xintraday.json"), "w",
                          encoding="utf-8") as f:
                    json.dump(zsnap, f, ensure_ascii=False,
                              separators=(",", ":"))
                print("[info] xintraday.json 专区收盘快照已生成"
                      "（index 派生口径）", flush=True)
            except Exception as e:  # noqa: BLE001
                print(f"[warn] 专区派生快照失败（不中断）：{str(e)[:100]}",
                      flush=True)

    # —— ETF 专栏（v5）：全量清单（新浪，实测 1744 只）+ 腾讯行情 + 全量
    #    近 60 日迷你走势 + 成交额 Top 30 详情（etfdata/）。与个股站同仓同
    #    部署；失败不中断建站（页面显示缺失），盘中通道负责行情保鲜与
    #    失败保留上一版。 ——
    try:
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        import build_etf as be

        etf = be.build_etf(args.out, with_sparks=True)
        det_codes = be.build_details(args.out, etf["rows"])
        be.set_details(args.out, etf, det_codes)
        print(f"[info] ETF 专栏完成：清单 {etf['total']} 只，行情覆盖 "
              f"{etf['quoted']} 只，详情 {len(det_codes)} 只", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"[warn] ETF 专栏构建失败（不中断，页面显示缺失）："
              f"{str(e)[:120]}", flush=True)

    # —— 分时/分钟图种子（v6）：覆盖 综合评分 Top100 ∪ 成交额 Top50，
    #    写 tf/<代码>.json；盘中通道按同一覆盖刷新。失败不中断。 ——
    tf_stats = {"ok": 0, "want": 0, "tiers": {}}
    try:
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        import build_tf as bt

        cov = bt.coverage_symbols(index, None, search_idx)
        tf_stats = bt.build_tf_for(cov, args.out)
        index["stats"]["tf_stocks"] = tf_stats["ok"]
        index["stats"]["tf_tiers"] = tf_stats["tiers"]
        if x_idx:  # 专区分时种子：专区综合分 Top50 ∪ 专区成交额 Top50
            x_cov = bt.coverage_symbols(
                {"top100": [e["s"] for e in
                            sorted(x_idx, key=lambda e: -e["sc"])[:50]]},
                None, x_idx)
            x_tf_stats = bt.build_tf_for(x_cov, args.out)
            index["stats"]["tf_x_stocks"] = x_tf_stats["ok"]
        with open(os.path.join(args.out, "index.json"), "w",
                  encoding="utf-8") as f:
            json.dump(index, f, ensure_ascii=False, separators=(",", ":"))
    except Exception as e:  # noqa: BLE001
        print(f"[warn] 分时数据种子失败（不中断）：{str(e)[:120]}", flush=True)

    # —— 国家队三模块 national.json（2026-12-09 用户批准自建）：仅全量
    #    单机构建时生成；分片模式（--codes 给定时）跳过，由汇总环节
    #    merge_shards 统一构建，避免 12 片重复拉交易所历史份额。 ——
    if not args.codes:
        try:
            sys.path.insert(0, os.path.join(ROOT, "tools"))
            import build_national_team as bnt

            bnt.build(args.out)
        except Exception as e:  # noqa: BLE001
            print(f"[warn] 国家队模块构建失败（不中断）：{str(e)[:120]}",
                  flush=True)

    print(f"[done] 成功 {len(search_idx)}/{len(syms)}（失败 {len(failed)}），"
          f"耗时 {elapsed:.0f}s，单只均 {elapsed / max(len(syms), 1):.2f}s（{args.procs} 进程墙钟），"
          f"全量外推约 {elapsed / max(len(syms), 1) * 3126 / 60:.0f} 分钟 → {args.out}", flush=True)


if __name__ == "__main__":
    main()
