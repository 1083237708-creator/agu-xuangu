"""指数诊断卡 / 海外 15 指数 / ETF 买卖点信号（2026-12-10 同步轮）。

口径与血洗上证工作台今晚新增的 6 项增量一致（工作台镜像 951eb90，
server/src/actions.ts 的 diagFromBars / computeOverseas /
computeEtfSignals 移植）：
- 诊断卡评分 0-100 = 均线排列 40（站上 MA20 10 + MA5>MA10>MA20
  排列 15 + MA20>MA60 10 + 站上 MA250 5）+ 动量 40（20 日涨跌 25 +
  60 日涨跌 15，线性映射截断）+ 量价 20（量比与当日方向）；量缺失
  时按其余两项折算。位置 = 近 120 日收盘分位（<33 低位 / <67 中位 /
  其余高位）。形态标签只用 MACD/KD/BOLL/圆弧等主流指标事件。
  建议为规则模板，非买卖指令，不进选股评分。
- A股 16 指数均有真实日线（腾讯指数日K，北证50 新浪日K）；群友截图
  「国证指数」2026-12-11 核实为国证系列：新浪 hq 与腾讯 K 线双源确认
  sz399303=国证2000，卡名按真实名称「国证2000」不冒充泛称。
- 海外 15 指数：现价新浪全球行情（港股 rt_hk / 美股 gb_ / 欧亚
  znb_），纳指中国金龙走腾讯 qt；港美历史走腾讯日线，欧亚 7 个无
  免费历史源、靠构建时逐日积累（上一版 indices.json 的
  overseas_series 回读合并），样本不足字段标缺失/积累中。
- ETF 买卖点：池 = 成交额前 60 只场内 ETF；主流指标
  MACD/KDJ/RSI/BOLL 状态 + 已持续天数、双均线 MA10/30
  持仓/空仓 + 天数 + 持仓收益；不做 260 组全组合扫描（过拟合）。
"""
from __future__ import annotations

import math
import re
from datetime import datetime
from zoneinfo import ZoneInfo

import requests

_TZ = ZoneInfo("Asia/Shanghai")
_H = {"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn/"}
_QH = {"User-Agent": "Mozilla/5.0", "Referer": "https://gu.qq.com/"}


def _r2(x):
    try:
        v = float(x)
        return round(v, 2) if math.isfinite(v) else None
    except Exception:  # noqa: BLE001
        return None


def _interp(x, table):
    if x <= table[0][0]:
        return table[0][1]
    for i in range(1, len(table)):
        x1, y1 = table[i]
        x0, y0 = table[i - 1]
        if x <= x1:
            return y0 + (y1 - y0) * (x - x0) / max(x1 - x0, 1e-9)
    return table[-1][1]


def _ema(values, period):
    k = 2 / (period + 1)
    out, prev = [], (values[0] if values else 0)
    for i, v in enumerate(values):
        prev = v if i == 0 else v * k + prev * (1 - k)
        out.append(prev)
    return out


def _ma_at(closes, period, end=None):
    end = len(closes) - 1 if end is None else end
    if end + 1 < period:
        return None
    return sum(closes[end - period + 1:end + 1]) / period


def _ma_series(closes, period):
    return [_ma_at(closes, period, i) for i in range(len(closes))]


def _chg_n(closes, n):
    if len(closes) < n + 1 or closes[-1 - n] <= 0:
        return None
    return round((closes[-1] / closes[-1 - n] - 1) * 100, 2)


def _macd(closes):
    e12, e26 = _ema(closes, 12), _ema(closes, 26)
    dif = [a - b for a, b in zip(e12, e26)]
    return dif, _ema(dif, 9)


def _kdj(bars):
    ks, ds, k, d = [], [], 50.0, 50.0
    for i, b in enumerate(bars):
        win = bars[max(0, i - 8):i + 1]
        hi = max(x["high"] for x in win)
        lo = min(x["low"] for x in win)
        rsv = (b["close"] - lo) / (hi - lo) * 100 if hi > lo else 50
        k = 2 / 3 * k + 1 / 3 * rsv
        d = 2 / 3 * d + 1 / 3 * k
        ks.append(k)
        ds.append(d)
    return ks, ds


def _rsi(closes, period=14):
    out, gain, loss = [], 0.0, 0.0
    for i, c in enumerate(closes):
        if i == 0:
            out.append(50.0)
            continue
        diff = c - closes[i - 1]
        g, l = max(diff, 0), max(-diff, 0)
        if i <= period:
            gain += g / period
            loss += l / period
        else:
            gain = (gain * (period - 1) + g) / period
            loss = (loss * (period - 1) + l) / period
        out.append(100.0 if loss == 0 else 100 - 100 / (1 + gain / loss))
    return out


def _cross_info(a, b):
    n = min(len(a), len(b))
    side = "buy" if a[n - 1] >= b[n - 1] else "sell"
    for i in range(n - 1, 0, -1):
        cur, prev = a[i] - b[i], a[i - 1] - b[i - 1]
        if (cur >= 0 and prev < 0) or (cur < 0 and prev >= 0):
            return side, n - 1 - i
    return side, n - 1


def _advice(score, pos_zone):
    if score is None:
        return "历史样本积累中，暂不评分（规则模板）"
    base = ("强势，回调可观察参与" if score >= 70 else
            "偏强，逢回调观察" if score >= 55 else
            "中性观望，等待方向" if score >= 45 else
            "偏弱，防守为主" if score >= 30 else "弱势，回避观察")
    note = ("；位置偏高，不追高" if pos_zone == "高位" and score >= 55 else
            "；位置偏低，等企稳信号" if pos_zone == "低位" and score < 45
            else "")
    return f"{base}{note}（规则模板）"


def diag_from_bars(code, name, bars, price=None, change_percent=None,
                   tz=None, missing=None):
    """bars: [{date,open,close,high,low,volume}] 升序。返回诊断卡 dict。"""
    bars = [dict(b) for b in bars]
    # 数据护栏：个别品种腾讯当日 bar 是错品种点位（工作台实测 us.NDX），
    # 与现价偏离 >25% 时以现价替换该 bar，避免算出假涨跌。
    if price is not None and bars and bars[-1]["close"] > 0:
        ratio = bars[-1]["close"] / price
        if ratio > 1.25 or ratio < 0.8:
            bars[-1].update(open=price, close=price, high=price, low=price,
                            volume=0)
    closes = [b["close"] for b in bars if b["close"] > 0]
    last = bars[-1] if bars else None
    px = price if price is not None else (last["close"] if last else None)
    chg = change_percent
    if chg is None and len(closes) >= 2 and closes[-2] > 0:
        chg = (closes[-1] / closes[-2] - 1) * 100
    row = {
        "code": code, "name": name, "price": _r2(px),
        "changePercent": _r2(chg),
        "chg5": _chg_n(closes, 5), "chg20": _chg_n(closes, 20),
        "chg60": _chg_n(closes, 60), "volRatio": None,
        "aboveMa250": None, "pos": None, "posZone": None, "score": None,
        "tags": [], "advice": _advice(None, None), "missing": missing,
        "dataDate": last["date"] if last else None, "tz": tz,
    }
    if len(closes) < 20 or px is None:
        if not row["missing"]:
            row["missing"] = (f"历史样本 {len(closes)} 天，积累中"
                              "（满 60 天出评分）")
        return row
    ma5, ma10 = _ma_at(closes, 5), _ma_at(closes, 10)
    ma20, ma60, ma250 = (_ma_at(closes, 20), _ma_at(closes, 60),
                         _ma_at(closes, 250))
    row["aboveMa250"] = None if ma250 is None else bool(px >= ma250)
    vols = [b["volume"] for b in bars]
    prev_vols = [v for v in vols[-6:-1] if v > 0]
    if vols and vols[-1] > 0 and len(prev_vols) >= 3:
        avg = sum(prev_vols) / len(prev_vols)
        # 量比 <0.3 多为盘中半日量，按缺失处理、评分折算（工作台口径）。
        if avg > 0 and vols[-1] / avg >= 0.3:
            row["volRatio"] = round(vols[-1] / avg, 2)
    win120 = closes[-120:]
    row["pos"] = round(sum(1 for v in win120 if v <= px) / len(win120) * 100)
    row["posZone"] = ("低位" if row["pos"] < 33 else
                      "中位" if row["pos"] < 67 else "高位")
    if len(closes) >= 60 and ma20 is not None and ma60 is not None:
        trend = 0
        if px >= ma20:
            trend += 10
        if ma5 is not None and ma10 is not None:
            if ma5 > ma10 > ma20:
                trend += 15
            elif ma5 > ma10 or ma10 > ma20:
                trend += 7
        if ma20 > ma60:
            trend += 10
        if ma250 is not None and px >= ma250:
            trend += 5
        elif ma250 is None:
            trend += 2
        momentum = (_interp(row["chg20"] or 0, [(-10, 0), (0, 12), (10, 25)])
                    + _interp(row["chg60"] or 0,
                              [(-15, 0), (0, 7), (15, 15)]))
        if row["volRatio"] is not None:
            vol_score = _interp(row["volRatio"],
                                [(0.5, 4), (1, 10), (1.5, 16), (2, 20)])
            vp = vol_score if (row["changePercent"] or 0) >= 0 \
                else 20 - vol_score * 0.6
            row["score"] = round(max(0, min(100, trend + momentum + vp)))
        else:
            row["score"] = round(max(0, min(100,
                                            (trend + momentum) / 80 * 100)))
    row["advice"] = _advice(row["score"], row["posZone"])
    tags = []
    dif, dea = _macd(closes)
    side, days = _cross_info(dif, dea)
    if days <= 5:
        tags.append("MACD金叉" if side == "buy" else "MACD死叉")
    if any(b["high"] > b["low"] for b in bars):
        ks, ds = _kdj(bars)
        side, days = _cross_info(ks, ds)
        if days <= 5:
            tags.append("KD金叉" if side == "buy" else "KD死叉")
    if ma20 is not None and len(closes) >= 60:
        bw = []
        for i in range(len(closes) - 60, len(closes)):
            w = closes[i - 19:i + 1]
            m = sum(w) / len(w)
            sd = math.sqrt(sum((v - m) ** 2 for v in w) / len(w))
            bw.append(4 * sd / m if m > 0 else 0)
        bw_pct = sum(1 for v in bw if v <= bw[-1]) / len(bw)
        w20 = closes[-20:]
        sd20 = math.sqrt(sum((v - ma20) ** 2 for v in w20) / len(w20))
        if bw_pct <= 0.2:
            tags.append("BOLL挤压")
        elif px > ma20 + 2 * sd20:
            tags.append("突破BOLL上轨")
        elif px < ma20 - 2 * sd20:
            tags.append("跌破BOLL下轨")
    if len(closes) >= 30:
        w30 = closes[-30:]
        head = sum(w30[:10]) / 10
        mid = sum(w30[10:20]) / 10
        tail = sum(w30[20:]) / 10
        if mid > head * 1.03 and mid > tail * 1.03:
            tags.append("圆弧顶雏形")
        elif mid < head * 0.97 and mid < tail * 0.97:
            tags.append("圆弧底雏形")
    if not tags and None not in (ma5, ma10, ma20):
        if ma5 > ma10 > ma20:
            tags.append("均线多头排列")
        elif ma5 < ma10 < ma20:
            tags.append("均线空头排列")
        else:
            tags.append("站上MA20" if px >= ma20 else "MA20下方")
    row["tags"] = tags[:2]
    return row


# ---------------- A股 16 指数诊断卡 ----------------
INDEX_DEFS = [
    ("sh000001", "上证指数"), ("sz399001", "深证成指"),
    ("sh000985", "中证全指"), ("sh000300", "沪深300"),
    ("sh000016", "上证50"), ("sh000510", "中证A500"),
    ("sh000905", "中证500"), ("sh000852", "中证1000"),
    ("sh000906", "中证800"), ("sz399005", "中小100"),
    ("sz399006", "创业板指"), ("sz399673", "创业板50"),
    ("sh000688", "科创50"), ("sh000698", "科创100"),
    ("bj899050", "北证50"), ("sz399303", "国证2000"),
]
MAJOR_CODES = {"sh000001", "sz399001", "sh000300", "sz399006", "sh000688"}


def _df_bars(df):
    return [{"date": d.strftime("%Y-%m-%d"), "open": float(o),
             "close": float(c), "high": float(h), "low": float(l),
             "volume": float(v)}
            for d, o, c, h, l, v in zip(df["date"], df["open"], df["close"],
                                        df["high"], df["low"],
                                        df["volume"])]


def _sina_kline(symbol, datalen=400):
    """新浪 CN_MarketData 日线（北证50 等腾讯历史缺失品种，工作台同源）。"""
    try:
        r = requests.get(
            "https://quotes.sina.cn/cn/api/openapi.php/"
            "CN_MarketDataService.getKLineData",
            params={"symbol": symbol, "scale": 240, "ma": "no",
                    "datalen": datalen},
            headers=_H, timeout=15)
        rows = ((r.json().get("result") or {}).get("data")) or []
        return [{"date": x["day"], "open": float(x["open"]),
                 "close": float(x["close"]), "high": float(x["high"]),
                 "low": float(x["low"]), "volume": float(x["volume"])}
                for x in rows]
    except Exception:  # noqa: BLE001
        return []


def index_diag_cards() -> dict:
    """16 张诊断卡（16 个真实指数，末位国证2000 sz399303），口径同工作台。"""
    from .index_diag import _fetch

    rows = []
    for symbol, name in INDEX_DEFS:
        if symbol.startswith("bj"):
            bars = _sina_kline(symbol)
        else:
            try:
                df = _fetch(symbol)
                bars = _df_bars(df) if df is not None else []
            except Exception:  # noqa: BLE001
                bars = []
        if len(bars) < 20:
            rows.append(diag_from_bars(
                symbol, name, [],
                missing="K线源暂时取不到，下一轮构建/页面轮询自动重试"))
        else:
            rows.append(diag_from_bars(symbol, name, bars))
    return {
        "rows": rows,
        "note": ("现价/涨跌幅与顶部指数条、大盘区同源实时覆盖（同一报价"
                 "层约 1 秒轮询（源约3秒一跳）轮询），评分等日线指标按卡片标注日期；评分 "
                 "0–100 = 均线排列 40 + 动量（20/60日）40 + 量价 20"
                 "（量比=当日量/前5日均量）；位置为近120日收盘分位；形态"
                 "只用 MACD/KD/BOLL/圆弧等主流指标事件；建议为规则模板，"
                 "非买卖指令，不进选股评分。北证50 历史走新浪日线，其余"
                 "走腾讯日线；国证2000（sz399303）为国证系列宽基，名称"
                 "与代码经新浪/腾讯双源核实。"),
    }


def market_direction(diag_rows) -> dict | None:
    """市场方向判定条：主要指数诊断评分均值（工作台同口径）。"""
    scores = [r["score"] for r in diag_rows
              if r["code"] in MAJOR_CODES and r.get("score") is not None]
    if not scores:
        return None
    avg = sum(scores) / len(scores)
    if avg >= 55:
        label, advice = "顺势做多", "主要指数评分偏强，顺势参与强势板块回调（规则模板）"
    elif avg >= 45:
        label, advice = "中性观望", "主要指数评分中性，精选个股、控制仓位（规则模板）"
    else:
        label, advice = "防守为主", "主要指数评分偏弱，防守为主、等企稳信号（规则模板）"
    return {"label": label, "advice": advice, "major_avg": round(avg, 1),
            "n": len(scores)}


# ---------------- 海外 15 指数 ----------------
OVERSEAS_DEFS = [
    ("HSI", "恒生指数", "rt_hkHSI", "hkHSI", "香港 · 北京时间"),
    ("HSCEI", "恒生国企", "rt_hkHSCEI", "hkHSCEI", "香港 · 北京时间"),
    ("HSTECH", "恒生科技", "rt_hkHSTECH", "hkHSTECH", "香港 · 北京时间"),
    ("HXC", "纳指中国金龙", None, "us.HXC", "美东时间"),
    ("DJI", "道琼斯", "gb_dji", "us.DJI", "美东时间"),
    ("IXIC", "纳指综合", "gb_ixic", "us.IXIC", "美东时间"),
    ("NDX", "纳指100", "gb_ndx", "us.NDX", "美东时间"),
    ("INX", "标普500", "gb_inx", "us.INX", "美东时间"),
    ("DAX", "德国DAX30", "znb_DAX", None, "欧洲中部时间"),
    ("CAC", "法国CAC40", "znb_CAC", None, "欧洲中部时间"),
    ("NKY", "日经225", "znb_NKY", None, "东京时间"),
    ("UKX", "英国富时100", "znb_UKX", None, "伦敦时间"),
    ("SENSEX", "印度孟买", "znb_SENSEX", None, "印度时间"),
    ("VNINDEX", "越南胡志明", "znb_VNINDEX", None, "越南时间"),
    ("IBOV", "巴西IBOVESPA", "znb_IBOV", None, "巴西时间"),
]


def _num(x):
    try:
        return float(x)
    except Exception:  # noqa: BLE001
        return 0.0


def _overseas_quotes() -> dict:
    out = {}
    codes = [d[2] for d in OVERSEAS_DEFS if d[2]]
    for _attempt in range(2):
        if out:
            break
        _overseas_quotes_once(codes, out)
    return out


def _overseas_quotes_once(codes, out) -> None:
    try:
        r = requests.get(f"https://hq.sinajs.cn/list={','.join(codes)}",
                         headers=_H, timeout=15)
        text = r.content.decode("gbk", errors="ignore")
        for key, _name, sina, _k, _tz in OVERSEAS_DEFS:
            if not sina:
                continue
            m = re.search(rf'hq_str_{sina}="([^"]*)"', text)
            raw = m.group(1) if m else ""
            if not raw:
                continue
            f = raw.split(",")
            if sina.startswith("rt_hk"):
                price = _num(f[6]) if len(f) > 8 else 0
                if price > 0:
                    out[key] = {"price": price, "chg": _num(f[8]),
                                "date": (f[16].replace("/", "-")
                                         if len(f) > 16 and f[16] else None)}
            elif sina.startswith("gb_"):
                price = _num(f[1]) if len(f) > 2 else 0
                if price > 0:
                    out[key] = {"price": price, "chg": _num(f[2]),
                                "date": f[3][:10] if len(f) > 3 else None}
            else:
                price = _num(f[1]) if len(f) > 3 else 0
                if price > 0:
                    date = f[6] if len(f) > 6 and re.fullmatch(
                        r"\d{4}-\d{2}-\d{2}", f[6]) else None
                    out[key] = {"price": price, "chg": _num(f[3]),
                                "date": date}
    except Exception:  # noqa: BLE001
        pass
    # 纳指中国金龙：新浪 gb_hxc 实为另一品种，改走腾讯 qt（工作台口径）。
    try:
        r = requests.get("https://qt.gtimg.cn/q=usHXC", headers=_QH,
                         timeout=10)
        m = re.search(r'="([^"]*)"', r.content.decode("gbk", errors="ignore"))
        f = m.group(1).split("~") if m else []
        if len(f) >= 38 and _num(f[3]) > 0:
            out["HXC"] = {"price": _num(f[3]), "chg": _num(f[32]),
                          "date": None}
    except Exception:  # noqa: BLE001
        pass


def _tencent_bars(symbol, count=320):
    hosts = ["https://web.ifzq.gtimg.cn", "https://ifzq.gtimg.cn",
             "https://proxy.finance.qq.com/ifzqgtimg"]
    for host in hosts:
        try:
            r = requests.get(f"{host}/appstock/app/fqkline/get",
                             params={"param": f"{symbol},day,,,{count},qfq"},
                             headers=_QH, timeout=15)
            node = (r.json().get("data") or {}).get(symbol) or {}
            rows = node.get("qfqday") or node.get("day") or []
            bars = [{"date": x[0], "open": float(x[1]), "close": float(x[2]),
                     "high": float(x[3]), "low": float(x[4]),
                     "volume": float(x[5]) if len(x) > 5 else 0}
                    for x in rows if len(x) >= 5]
            if bars:
                return bars
        except Exception:  # noqa: BLE001
            continue
    return []


def overseas_diag(prev_series: dict | None = None) -> dict:
    """海外 15 指数诊断卡。prev_series: 上一版积累序列
    {key: [{date, value}]}，欧亚 7 个逐日积累回读合并。"""
    quotes = _overseas_quotes()
    series = {k: list(v or []) for k, v in (prev_series or {}).items()}
    today = datetime.now(_TZ).strftime("%Y-%m-%d")
    rows = []
    for key, name, _sina, kline, tz in OVERSEAS_DEFS:
        q = quotes.get(key)
        price = q["price"] if q else None
        chg = q["chg"] if q else None
        if kline:
            bars = _tencent_bars(kline)
            if bars:
                row = diag_from_bars(key, name, bars, price=price,
                                     change_percent=chg, tz=tz)
                if q is None:
                    row["missing"] = ("现价暂时取不到（新浪全球行情未返回），"
                                      "下一轮自动重试")
                rows.append(row)
            else:
                rows.append(diag_from_bars(
                    key, name, [], price=price, change_percent=chg, tz=tz,
                    missing=("现价暂时取不到（新浪全球行情未返回），"
                             "下一轮自动重试" if q is None
                             else "历史K线暂时取不到")))
            continue
        # 欧亚：现价逐日积累成序列再算 5/20/60 日与位置/评分。
        acc = {s["date"]: s["value"] for s in series.get(key, [])
               if s.get("date") and s.get("value")}
        if q and q["price"] > 0:
            acc[q.get("date") or today] = q["price"]
        pts = [{"date": d, "value": acc[d]} for d in sorted(acc)][-400:]
        series[key] = pts
        bars = [{"date": p["date"], "open": p["value"], "close": p["value"],
                 "high": p["value"], "low": p["value"], "volume": 0}
                for p in pts]
        missing = ("现价暂时取不到（新浪全球行情未返回），下一轮自动重试"
                   if q is None else
                   (f"历史逐日积累中（已 {len(pts)} 天，满 60 天出评分；"
                    "5/20/60日与位置随样本补齐）") if len(pts) < 60 else None)
        rows.append(diag_from_bars(key, name, bars, price=price,
                                   change_percent=chg, tz=tz,
                                   missing=missing))
    return {
        "rows": rows, "series": series,
        "note": ("部分源失败时显示已取到的、缺失逐卡标注，不整块报错；"
                 "现价：新浪全球行情（hq.sinajs.cn，港股 rt_hk / 美股 gb_ / "
                 "欧亚 znb_），纳指中国金龙走腾讯 qt；港美历史走腾讯日线，"
                 "欧亚无免费历史源、靠每日收盘逐日积累（样本不足字段标"
                 "缺失）。评分/位置/建议口径与 A股指数诊断卡一致，规则模板"
                 "非买卖指令。各市场时区见卡片标注，涨跌幅为该市场当日"
                 "口径。"),
    }


# ---------------- ETF 买卖点信号 ----------------
def etf_signals(pool_rows, bars_of) -> dict:
    """pool_rows: [{c,s,n,p,pct,amount}]（成交额前 60）；
    bars_of(sym) -> bars 列表（取不到返回 []）。口径同工作台。"""
    rows = []
    for r in pool_rows:
        bars = bars_of(r["s"]) or []
        closes = [b["close"] for b in bars if b["close"] > 0]
        if len(closes) < 40:
            continue
        dif, dea = _macd(closes)
        ks, ds = _kdj(bars)
        rsi = _rsi(closes)
        mid = [v if v is not None else closes[i]
               for i, v in enumerate(_ma_series(closes, 20))]
        ma10 = [v if v is not None else closes[i]
                for i, v in enumerate(_ma_series(closes, 10))]
        ma30 = [v if v is not None else closes[i]
                for i, v in enumerate(_ma_series(closes, 30))]

        def mk(name, a, b, buy_label, sell_label):
            side, days = _cross_info(a, b)
            return {"name": name, "side": side, "days": days,
                    "label": buy_label if side == "buy" else sell_label}

        signals = [
            mk("MACD", dif, dea, "MACD金叉", "MACD死叉"),
            mk("KDJ", ks, ds, "KD金叉", "KD死叉"),
            mk("RSI", rsi, [50] * len(closes), "RSI站上50", "RSI跌破50"),
            mk("BOLL", closes, mid, "BOLL中轨上方", "BOLL中轨下方"),
        ]
        ma_side, ma_days = _cross_info(ma10, ma30)
        cross_close = closes[max(0, len(closes) - 1 - ma_days)]
        rows.append({
            "code": r["c"], "sym": r["s"], "name": r["n"],
            "price": _r2(r.get("p")), "changePercent": _r2(r.get("pct")),
            "amount": r.get("amount"), "signals": signals,
            "maHolding": ma_side == "buy", "maDays": ma_days,
            "maReturn": (round((closes[-1] / cross_close - 1) * 100, 2)
                         if ma_side == "buy" and cross_close > 0 else None),
            "freshness": min([s["days"] for s in signals] + [ma_days]),
        })
    rows.sort(key=lambda x: (x["freshness"], -(x["amount"] or 0)))
    return {
        "poolSize": len(pool_rows), "computed": len(rows),
        "todayBuy": sum(1 for r in rows
                        if any(s["side"] == "buy" and s["days"] == 0
                               for s in r["signals"])
                        or (r["maHolding"] and r["maDays"] == 0)),
        "todaySell": sum(1 for r in rows
                         if any(s["side"] == "sell" and s["days"] == 0
                                for s in r["signals"])
                         or (not r["maHolding"] and r["maDays"] == 0)),
        "holding": sum(1 for r in rows if r["maHolding"]),
        "rows": rows,
        "note": ("池口径：成交额前 60 只场内 ETF；信号只用主流指标"
                 "（MACD/KDJ/RSI/BOLL 金叉死叉状态+已持续天数）与双均线 "
                 "MA10/30（持仓/空仓+天数+持仓收益），不做 260 组指标全"
                 "组合扫描（过拟合）。信号为规则计算，非买卖指令。"),
    }
