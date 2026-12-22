"""盘中快照生成器：只拉行情、不做分析 → intraday.json。

腾讯批量行情（qt.gtimg.cn）拉全部主板非 ST（tools/mainboard_codes.txt，
3126 只），本机同口径实测约 11 秒/轮。产物 intraday.json：
  generated_at 生成时间 / mode 快照类型（live 盘中 / close 收盘）
  indices      7 个指数现值与涨跌
  breadth      {total, up, down, flat, caliber, source} 全市场涨跌家数
               （ROUND6 口径统一：沪深京三市——名单优先基底站点
               allmarket_codes.json（含北交所，日构建发布），否则主板 ∪
               专区名单（沪深口径）；与主板行情同一批腾讯拉取、零额外
               请求。名单/源异常导致全市场不足 4500 只时降级为本站覆盖
               （主板非ST）口径并如实标注，绝不混口径）
  breadth_mainboard  主板非 ST 口径涨跌家数（对照保留）
  limit_up / limit_down  涨停/跌停家数（主板非 ST · ±9.7% 近似口径，
               见 limit_caliber；全市场家数见 sentiment 段东财四池）
  top_gainers  涨幅榜 Top 20 / top_losers 跌幅榜 Top 20
  top_amount   成交额榜 Top 20 / top_turnover 换手率榜 Top 20（ROUND5 起全榜 Top20）
  每条：{c 6位代码, s 带前缀代码, n 名称, p 现价, pct 涨跌幅%,
         amount 成交额(元), turnover 换手率%}
  seal_top     涨停封单榜 Top 20（v2）：买一价[9]/买一量[10] 自腾讯五档快照，
               封单额 = 买一价 × 买一量(手) × 100
  seal_book    全部涨停股封单额 {代码: 元}，供下一快照算封单骤减（体积 ~2KB）
  order_alerts 盘口异动（v2）：与上一快照 seal_book 对比，封单骤减 ≥50% 或
               已开板的上一快照涨停股，标注「封单骤减」/「涨停开板」
  口径声明：免费源只有五档快照 + 内外盘，没有逐笔 Level-2（见 order_book_note）。

数据护栏：解析到的股票 < MIN_COUNT（默认 2000）只 → 报错退出、不写文件，
避免把残缺快照部署上线。

专区同等待遇（ZONE-PARITY）：基底站点带 xindex.json 时，同一轮再生成
专区快照 xintraday.json（与 intraday.json 同结构、专区单独统计：创业板/
科创板涨跌停按 ±20% 判定、主板 ST 按 ±5%，阈值=限值-0.3，与主板 9.7
同口径），并按「专区综合 Top50 ∪ 专区成交额 Top50」刷新专区分时 tf/
（与日构建种子同一覆盖）。专区整段失败只跳过、保留上一版，绝不影响
主板快照。日构建（build_site）也会各产一份收盘口径的专区快照。

用法：python tools/build_intraday.py [--out site] [--min-count 2000]
可被 build_site.py import：build_snapshot() 返回 dict，write_snapshot() 落盘。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime

import requests

try:
    from zoneinfo import ZoneInfo

    CST = ZoneInfo("Asia/Shanghai")
except Exception:  # noqa: BLE001
    from datetime import timezone

    CST = timezone.utc

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CODES_FILE = os.path.join(ROOT, "tools", "mainboard_codes.txt")
_HEADERS = {"Referer": "https://gu.qq.com/", "User-Agent": "Mozilla/5.0"}
BATCH = 80
MIN_COUNT = 2000
LIMIT_PCT = 9.7

INDICES = [
    ("sh000001", "上证指数"), ("sz399001", "深证成指"),
    ("sh000300", "沪深300"), ("sz399006", "创业板指"),
    ("sh000016", "上证50"), ("sh000905", "中证500"), ("sh000852", "中证1000"),
]


def normalize(code: str) -> str:
    code = str(code).strip().lower()
    if code.startswith(("sh", "sz", "bj")):
        return code
    if code.startswith("6"):
        return "sh" + code
    return "sz" + code


def load_codes() -> list[str]:
    codes = []
    with open(CODES_FILE, encoding="utf-8") as f:
        for line in f:
            c = line.strip()
            if len(c) == 6 and c.isdigit() and c not in codes:
                codes.append(c)
    return codes


def _f(x) -> float | None:
    try:
        v = float(x)
        return v
    except Exception:  # noqa: BLE001
        return None


def _fetch_batch(session: requests.Session, symbols: list[str]) -> dict[str, list[str]]:
    """拉一批腾讯行情，返回 {symbol: 字段列表}。字段口径（~分隔）：
    [1]名称 [2]代码 [3]现价 [4]昨收 [32]涨跌幅% [37]成交额(万元) [38]换手率%。
    """
    url = "https://qt.gtimg.cn/q=" + ",".join(symbols)
    last_err = None
    for _ in range(2):
        try:
            # 本机共享出口代理单请求延迟可达 20s+，超时给足；Actions 直连时无此问题
            r = session.get(url, headers=_HEADERS, timeout=45)
            text = r.content.decode("gbk", errors="ignore")
            out: dict[str, list[str]] = {}
            for line in text.split(";"):
                line = line.strip()
                if not line.startswith("v_") or '="' not in line:
                    continue
                sym = line[2:line.index("=")]
                body = line[line.index('="') + 2:].rstrip('"')
                parts = body.split("~")
                if len(parts) > 38:
                    out[sym] = parts
            return out
        except Exception as e:  # noqa: BLE001
            last_err = e
            time.sleep(1)
    raise RuntimeError(f"批次拉取失败（{len(symbols)} 只）：{last_err}")


def fetch_quotes(symbols: list[str]) -> dict[str, list[str]]:
    """分批并发拉取（单批失败跳过、不中断；慢出口下顺序拉取会超时）。"""
    from concurrent.futures import ThreadPoolExecutor

    batches = [symbols[i:i + BATCH] for i in range(0, len(symbols), BATCH)]

    def one(batch: list[str]):
        try:
            return _fetch_batch(requests.Session(), batch)
        except Exception as e:  # noqa: BLE001
            print(f"[warn] {e}，该批跳过", flush=True)
            return {}

    all_q: dict[str, list[str]] = {}
    with ThreadPoolExecutor(max_workers=16) as ex:
        for part in ex.map(one, batches):
            all_q.update(part)
    return all_q


GOOD_KW = ("中标", "签约", "增持", "回购", "预增", "扭亏", "获批", "订单",
           "合作", "分红")


def _intraday_sentiment(now=None, fetch_fn=None) -> dict | None:
    """盘中情绪快照（push2ex 四池盘中口径）：涨停数/炸板率/最高连板/晋级率。

    与盘后 app/sentiment.py 的全量情绪周期评分是两套口径：这里只报四池
    原始量，不算综合分。失败返回 None（页面标缺失）。
    日期守卫（2026-12-22）：走 fetch_pools_verified——预期交易日
    闸门（CST ≥09:25 才算今日）+ 与上一交易日池内容回验；盘前/
    节假日拿到旧池时 date=实际数据日、stale=True 明示，不标今日。
    """
    try:
        if ROOT not in sys.path:
            sys.path.insert(0, ROOT)
        from app.sentiment import fetch_pools, fetch_pools_verified

        raw_fetch = fetch_fn or fetch_pools

        def _fetch_retry(ds: str) -> dict:
            pools = raw_fetch(ds)
            # push2ex 单池瞬时失败时该池 tc=None、rows=[]：整组重试
            # 一次；仍失败的池按缺失处理（None），绝不把失败误读成 0。
            if any((pools.get(k) or {}).get("tc") is None
                   for k in ("zt", "zb", "dt", "prev")):
                time.sleep(2)
                pools2 = raw_fetch(ds)
                for k in ("zt", "zb", "dt", "prev"):
                    if (pools.get(k) or {}).get("tc") is None \
                            and (pools2.get(k) or {}).get("tc") is not None:
                        pools[k] = pools2[k]
            return pools

        pools, eff_d, meta = fetch_pools_verified(
            now=now, fetch_fn=_fetch_retry)
        if pools is None or eff_d is None:
            print(f"[warn] 盘中情绪四池未取到：{meta.get('note')}",
                  flush=True)
            return None
        zt, zb, dt, prev = (pools.get(k) or {} for k in ("zt", "zb", "dt", "prev"))
        zt_rows, prev_rows = zt.get("rows") or [], prev.get("rows") or []
        n_zt = int(zt["tc"]) if zt.get("tc") is not None else len(zt_rows)
        n_zb = int(zb["tc"]) if zb.get("tc") is not None else None
        n_dt = int(dt["tc"]) if dt.get("tc") is not None else None
        zt_codes = {str(r.get("code")) for r in zt_rows}
        prev_codes = [str(r.get("code")) for r in prev_rows]
        promoted = sum(1 for cd in prev_codes if cd in zt_codes)
        prev_chgs = [r.get("chg") for r in prev_rows if r.get("chg") is not None]
        return {
            "date": eff_d.isoformat(),
            "expected_date": meta.get("expected_date"),
            "stale": meta.get("stale", True),
            "verified": meta.get("verified", False),
            "stale_note": meta.get("note", ""),
            "limit_up": n_zt, "broken": n_zb, "limit_down": n_dt,
            "broken_rate": round(n_zb / (n_zt + n_zb) * 100, 1)
            if (n_zb is not None and (n_zt + n_zb)) else None,
            "max_ladder": max((int(r.get("lbc") or 0) for r in zt_rows),
                              default=0),
            "promote_rate": round(promoted / len(prev_codes) * 100, 1)
            if prev_codes else None,
            "prev_count": int(prev["tc"]) if prev.get("tc") is not None
            else len(prev_codes),
            "prev_avg_chg": round(sum(prev_chgs) / len(prev_chgs), 2)
            if prev_chgs else None,
            "caliber": "盘中口径：东财 push2ex 涨停/炸板/跌停/昨涨停四池实时"
                       "抓取的原始量；与盘后 sentiment.py 全量情绪周期评分"
                       "（收盘定版）口径不同",
        }
    except Exception as e:  # noqa: BLE001
        print(f"[warn] 盘中情绪抓取失败：{str(e)[:100]}", flush=True)
        return None


def _cls_news(limit: int = 30) -> list[dict]:
    """财联社电报最近 limit 条：cls.cn roll API 直连优先（可翻页到 30 条），
    失败兜底 AKShare stock_news_global_cls（固定 20 条）。

    每条 {t 时间, title 标题/正文摘录, good 利好关键词命中}。利好仅按标题
    关键词（中标/签约/增持/回购/预增/扭亏/获批/订单/合作/分红）机械标注，
    未经核实；公司消息以巨潮公告为准。两路都失败返回空列表（页面标缺失）。
    """
    import hashlib
    from urllib.parse import urlencode

    items: list[dict] = []
    last_time = ""
    try:
        sess = requests.Session()
        while len(items) < limit:
            params = {"app": "CailianpressWeb", "category": "", "os": "web",
                      "refresh_type": "1", "rn": "20", "sv": "8.4.6",
                      "last_time": last_time}
            qs = urlencode(sorted(params.items()))
            sign = hashlib.md5(hashlib.sha1(qs.encode()).hexdigest()
                               .encode()).hexdigest()
            r = sess.get("https://www.cls.cn/v1/roll/get_roll_list",
                         params={**params, "sign": sign},
                         headers={"User-Agent": "Mozilla/5.0",
                                  "Referer": "https://www.cls.cn/telegraph"},
                         timeout=8)
            roll = ((r.json().get("data") or {}).get("roll_data")) or []
            if not roll:
                break
            for it in roll:
                text = (it.get("title") or it.get("content") or "").strip()
                if not text:
                    continue
                ct = it.get("ctime") or 0
                items.append({
                    "t": datetime.fromtimestamp(ct, CST).strftime("%H:%M")
                    if ct else "",
                    "title": text[:120],
                    "good": any(k in text for k in GOOD_KW),
                })
                last_time = str(ct)
            if len(roll) < 20:
                break
        if items:
            return items[:limit]
        raise RuntimeError("直连 roll API 返回空")
    except Exception as e:  # noqa: BLE001
        print(f"[warn] 财联社直连失败（{str(e)[:80]}），改走 AKShare 兜底",
              flush=True)
    try:
        import akshare as ak

        df = ak.stock_news_global_cls()
        out: list[dict] = []
        for _, row in df.iterrows():
            text = str(row.get("标题") or "").strip() \
                or str(row.get("内容") or "").strip()
            if not text:
                continue
            t = str(row.get("发布时间") or "")[11:16] \
                if len(str(row.get("发布时间") or "")) >= 16 else ""
            out.append({"t": t, "title": text[:120],
                        "good": any(k in text for k in GOOD_KW)})
        return out[:limit]
    except Exception as e:  # noqa: BLE001
        print(f"[warn] 财联社电报抓取失败：{str(e)[:100]}", flush=True)
        return []


def _jin10_news(limit: int = 30) -> list[dict]:
    """金十快讯最近 limit 条：https://www.jin10.com/flash_newest.js
    （免费无 key，返回 `var newest = [...]`，每条含 id/time/data）。

    按 id 去重（源本身按时间倒序，去重只防同批重复）；文本取 data.title
    优先、否则 data.content。利好标记与财联社同口径（标题关键词机械
    标注，未经核实）。抓取失败返回空列表（页面标缺失），不编造。
    """
    import re

    try:
        r = requests.get("https://www.jin10.com/flash_newest.js",
                         headers={"User-Agent": "Mozilla/5.0",
                                  "Referer": "https://www.jin10.com/"},
                         timeout=8)
        m = re.search(r"=\s*(\[.*\])\s*;?\s*$", r.text.strip(), re.S)
        if not m:
            raise RuntimeError("flash_newest.js 格式异常")
        raw = json.loads(m.group(1))
    except Exception as e:  # noqa: BLE001
        print(f"[warn] 金十快讯抓取失败：{str(e)[:100]}", flush=True)
        return []
    out: list[dict] = []
    seen: set[str] = set()
    for it in raw:
        fid = str(it.get("id") or "")
        if not fid or fid in seen:
            continue
        seen.add(fid)
        data = it.get("data") or {}
        text = (data.get("title") or data.get("content") or "").strip()
        if not text:
            continue
        t = str(it.get("time") or "")
        out.append({"t": t[11:16] if len(t) >= 16 else t,
                    "title": text[:120],
                    "good": any(k in text for k in GOOD_KW),
                    "src": "金十"})
        if len(out) >= limit:
            break
    return out


def _sector_funds() -> list[dict]:
    """同花顺行业资金盘中榜 Top10（与 app/capital.py 同口径）。失败返回 []。"""
    try:
        if ROOT not in sys.path:
            sys.path.insert(0, ROOT)
        from app.capital import sector_ranking

        ranking = sector_ranking(force=True) or []
        return [{"name": x["industry"], "net_yi": x["net_yi"],
                 "chg": x["chg"], "leader": x["leader"]}
                for x in ranking[:10]]
    except Exception as e:  # noqa: BLE001
        print(f"[warn] 行业资金榜抓取失败：{str(e)[:100]}", flush=True)
        return []


def fetch_overseas() -> dict | None:
    """外围行情（与 market.json 的 overseas 段同结构，app/overseas 同源）。"""
    try:
        if ROOT not in sys.path:
            sys.path.insert(0, ROOT)
        from app.overseas import get_overseas

        return get_overseas()
    except Exception as e:  # noqa: BLE001
        print(f"[warn] 外围行情抓取失败：{str(e)[:100]}", flush=True)
        return None


def update_overseas_only(out_dir: str) -> bool:
    """夜间模式：只更新 <out>/market.json 的 overseas 段，不动其他文件。

    供 21:30–04:00 美股时段低频班次使用；market.json 不存在或外围抓取
    失败时不写文件、返回 False（工作流据此跳过部署，绝不覆盖日间数据）。
    """
    path = os.path.join(out_dir, "market.json")
    ov = fetch_overseas()
    if not ov:
        return False
    market: dict = {}
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                market = json.load(f) or {}
        except Exception:  # noqa: BLE001
            market = {}
    market["overseas"] = ov
    market["generated_at"] = datetime.now(CST).strftime("%Y-%m-%d %H:%M")
    os.makedirs(out_dir, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(market, f, ensure_ascii=False, separators=(",", ":"))
    print(f"[done] market.json overseas 段已更新 → {path}", flush=True)
    return True


def load_allmarket_symbols(out_dir: str | None) -> tuple[list[str], bool]:
    """全市场代码表（带前缀）：优先基底站点 allmarket_codes.json
    （日构建以新浪全市场快照枚举发布，含北交所 bj 代码），文件缺失/
    规模不足时用 主板名单 ∪ 基底 xindex 专区名单 兜底（沪深口径）。
    返回 (symbols, has_bj)。"""
    if out_dir:
        try:
            with open(os.path.join(out_dir, "allmarket_codes.json"),
                      encoding="utf-8") as f:
                doc = json.load(f) or {}
            syms = [s for s in doc.get("symbols") or []
                    if isinstance(s, str) and len(s) == 8]
            if len(syms) >= 4500:
                return syms, any(s.startswith("bj") for s in syms)
        except Exception:  # noqa: BLE001
            pass
    syms = [normalize(c) for c in load_codes()]
    seen = set(syms)
    if out_dir:
        for e in load_zone_entries(out_dir):
            if e["s"] not in seen:
                seen.add(e["s"])
                syms.append(e["s"])
    return syms, False


def _breadth_from_quotes(quotes: dict, symbols: list[str]) -> dict:
    """从已拉到的腾讯行情 dict 算涨跌家数（有价且涨跌幅可得才计）。"""
    up = down = flat = 0
    for sym in symbols:
        p = quotes.get(sym)
        if not p:
            continue
        price, pct = _f(p[3]), _f(p[32])
        if price is None or price <= 0 or pct is None:
            continue
        if pct > 0:
            up += 1
        elif pct < 0:
            down += 1
        else:
            flat += 1
    return {"total": up + down + flat, "up": up, "down": down, "flat": flat}


def build_snapshot(prev_seal: dict | None = None,
                   out_dir: str | None = None) -> dict:
    """拉全市场行情并组装快照 dict。解析数不足 MIN_COUNT 时抛 RuntimeError。

    prev_seal：上一快照的 seal_book（{6位代码: 封单额元}），用于算封单骤减；
    None 时 order_alerts 为空（首份快照无对比基准）。
    out_dir：基底站点目录（读 allmarket_codes.json / xindex.json 算全
    市场广度）；None 时广度降级为本站名单口径并标注。
    """
    codes = load_codes()
    symbols = [normalize(c) for c in codes]
    t0 = time.time()
    all_syms, has_bj = load_allmarket_symbols(out_dir)
    extra = [s for s in all_syms if s not in set(symbols)]
    quotes = fetch_quotes(symbols + extra) if extra else fetch_quotes(symbols)
    rows: list[dict] = []
    seal_book: dict[str, int] = {}
    seal_rows: list[dict] = []
    name_by_code: dict[str, str] = {}
    for sym in symbols:
        p = quotes.get(sym)
        if not p:
            continue
        price = _f(p[3])
        if price is None or price <= 0:  # 停牌/无成交
            continue
        pct = _f(p[32])
        if pct is None:
            continue
        amt_wan = _f(p[37])
        rows.append({
            "c": sym[2:], "s": sym, "n": p[1], "p": round(price, 2),
            "pct": round(pct, 2),
            "amount": int(amt_wan * 10000) if amt_wan is not None else None,
            "turnover": _f(p[38]),
        })
        name_by_code[sym[2:]] = p[1]
        # 盘口（v2）：涨停股封单 = 买一价[9] × 买一量[10]（手）× 100
        if pct >= LIMIT_PCT:
            b1p, b1v = _f(p[9]), _f(p[10])
            if b1p and b1v:
                seal_amt = int(b1p * b1v * 100)
                seal_book[sym[2:]] = seal_amt
                seal_rows.append({"c": sym[2:], "s": sym, "n": p[1],
                                  "p": round(price, 2), "pct": round(pct, 2),
                                  "seal_vol": int(b1v), "seal_amt": seal_amt})
    seal_rows.sort(key=lambda r: -r["seal_amt"])
    # 封单骤减：上一快照封板、本快照封单额 ≤ 上次 50%（含已开板=封单归零）
    order_alerts: list[dict] = []
    if prev_seal:
        for code, prev_amt in prev_seal.items():
            if not prev_amt or prev_amt <= 0:
                continue
            now_amt = seal_book.get(code)
            if now_amt is None:
                order_alerts.append({
                    "c": code, "n": name_by_code.get(code, ""), "kind": "opened",
                    "label": "涨停开板", "prev_seal_amt": int(prev_amt),
                    "seal_amt": 0, "drop_pct": 100.0})
            elif now_amt <= prev_amt * 0.5:
                order_alerts.append({
                    "c": code, "n": name_by_code.get(code, ""), "kind": "shrunk",
                    "label": "封单骤减", "prev_seal_amt": int(prev_amt),
                    "seal_amt": int(now_amt),
                    "drop_pct": round((1 - now_amt / prev_amt) * 100, 1)})
        order_alerts.sort(key=lambda a: -a["prev_seal_amt"])
    if len(rows) < MIN_COUNT:
        raise RuntimeError(f"解析到 {len(rows)} 只 < {MIN_COUNT}，数据不足，放弃生成")
    up = sum(1 for r in rows if r["pct"] > 0)
    down = sum(1 for r in rows if r["pct"] < 0)
    # —— 全市场广度（ROUND6）：与主板同一批腾讯行情零额外请求；全市场
    #    名单不足/解析不足 4500 只时降级本站覆盖口径并如实标注。 ——
    _fb = _breadth_from_quotes(quotes, all_syms)
    if _fb["total"] >= 4500:
        _fb["caliber"] = "全市场（沪深京）" if has_bj else "沪深全市场（本站名单口径）"
        _fb["source"] = "腾讯批量行情自算"
    else:
        _fb = {"total": len(rows), "up": up, "down": down,
               "flat": len(rows) - up - down,
               "caliber": "本站覆盖（主板非ST）",
               "source": "腾讯批量行情自算（全市场名单未取到，降级口径）"}
    _full_breadth = _fb

    idx_quotes = fetch_quotes([s for s, _ in INDICES])
    indices = []
    for sym, name in INDICES:
        p = idx_quotes.get(sym)
        if not p:
            continue
        price, pct = _f(p[3]), _f(p[32])
        if price is None:
            continue
        indices.append({"code": sym, "name": name, "close": round(price, 2),
                        "chg": round(pct, 2) if pct is not None else None})

    by_pct = sorted(rows, key=lambda r: -r["pct"])
    now_cst = datetime.now(CST)
    snap = {
        "generated_at": now_cst.strftime("%Y-%m-%d %H:%M:%S"),
        # 15:00 后生成的快照即收盘定格（价格为当日最终行情）
        "mode": "close" if (now_cst.hour * 60 + now_cst.minute) >= 15 * 60
        else "live",
        "indices": indices,
        "breadth": _full_breadth,
        "breadth_mainboard": {"total": len(rows), "up": up, "down": down,
                              "flat": len(rows) - up - down,
                              "caliber": "主板非ST（本站分析覆盖）"},
        "limit_caliber": ("主板非ST口径：涨跌幅 ±9.7% 近似判定（腾讯五档"
                          "快照）；全市场涨停/跌停家数见盘中情绪段"
                          "（东财四池·全市场口径）"),
        "limit_up": sum(1 for r in rows if r["pct"] >= LIMIT_PCT),
        "limit_down": sum(1 for r in rows if r["pct"] <= -LIMIT_PCT),
        "top_gainers": by_pct[:20],
        "top_losers": by_pct[-20:][::-1],
        "top_amount": sorted((r for r in rows if r["amount"] is not None),
                             key=lambda r: -r["amount"])[:20],
        "top_turnover": sorted((r for r in rows if r["turnover"] is not None),
                               key=lambda r: -r["turnover"])[:20],
        "seal_top": seal_rows[:20],
        "seal_book": seal_book,
        "order_alerts": order_alerts,
        "sentiment": _intraday_sentiment(),
        "news": _cls_news(20),
        "news_jin10": _jin10_news(20),
        "sector_funds": _sector_funds(),
        "order_book_note": ("盘口口径：腾讯五档快照（买一价/买一量）+内外盘字段；"
                            "免费源无逐笔 Level-2，封单额=买一价×买一量×100，为快照近似"),
    }
    print(f"[info] 快照完成：解析 {len(rows)} 只，涨 {up} / 跌 {down}，"
          f"涨停 {snap['limit_up']} / 跌停 {snap['limit_down']}，"
          f"耗时 {time.time() - t0:.0f}s", flush=True)
    return snap


def write_snapshot(snap: dict, path: str) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(snap, f, ensure_ascii=False, separators=(",", ":"))


# ================= 专区快照（创业板/科创板/ST，与主板同等待遇） =================

def _zone_limit_pct(code: str, bd: str | None) -> float:
    """专区涨跌停判定阈值（%）：创业板/科创板 ±20%（含其 ST，2019/2020
    改革后 ST 与所在板块同限值），主板 ST ±5%，其余 ±10%。
    阈值 = 限值 - 0.3，与主板 LIMIT_PCT=9.7 同口径。"""
    if code.startswith(("688", "300", "301")):
        return 19.7
    if bd == "st":
        return 4.7
    return LIMIT_PCT


ZONE_CALIBER = (
    "非主板专区口径：创业板/科创板涨跌停按 ±20% 判定（其 ST 同为 ±20%），"
    "主板 ST 按 ±5%，阈值=限值-0.3（与主板 9.7 口径一致）；"
    "封单额=买一价×买一量×100（腾讯五档快照近似，免费源无逐笔 Level-2）")


def load_zone_entries(out_dir: str) -> list[dict]:
    """从基底站点的 xindex.json 读专区名单：[{c 6位代码, s 带前缀, bd}]。

    文件缺失/损坏返回 []（专区整段跳过，不影响主板快照）。"""
    try:
        with open(os.path.join(out_dir, "xindex.json"),
                  encoding="utf-8") as f:
            xi = json.load(f) or {}
    except Exception:  # noqa: BLE001
        return []
    out: list[dict] = []
    for e in xi.get("search") or []:
        if e.get("c") and e.get("s") and e.get("bd"):
            out.append({"c": e["c"], "s": e["s"], "bd": e["bd"]})
    return out


def assemble_zone_snapshot(rows: list[dict], seal_book: dict,
                           seal_rows: list[dict],
                           order_alerts: list[dict],
                           mode: str | None = None) -> dict:
    """把专区行情行组装成与 intraday.json 同结构的快照 dict（纯函数，
    盘中实时口径与日构建派生口径共用）。rows 每条须含 bd 字段。"""
    now_cst = datetime.now(CST)
    if mode is None:
        mode = "close" if (now_cst.hour * 60 + now_cst.minute) >= 15 * 60 \
            else "live"
    up = sum(1 for r in rows if r["pct"] > 0)
    down = sum(1 for r in rows if r["pct"] < 0)
    boards: dict[str, dict] = {}
    for bd in ("cyb", "kcb", "st"):
        br = [r for r in rows if r.get("bd") == bd]
        if not br:
            continue
        lim = _zone_limit_pct(br[0]["c"], bd)
        boards[bd] = {
            "total": len(br),
            "up": sum(1 for r in br if r["pct"] > 0),
            "down": sum(1 for r in br if r["pct"] < 0),
            "flat": sum(1 for r in br if r["pct"] == 0),
            "limit_up": sum(1 for r in br if r["pct"] >= lim),
            "limit_down": sum(1 for r in br if r["pct"] <= -lim),
        }
    by_pct = sorted(rows, key=lambda r: -r["pct"])
    return {
        "generated_at": now_cst.strftime("%Y-%m-%d %H:%M:%S"),
        "mode": mode,
        "universe": "expansion",
        "breadth": {"total": len(rows), "up": up, "down": down,
                    "flat": len(rows) - up - down},
        "boards": boards,
        "limit_up": sum(1 for r in rows
                        if r["pct"] >= _zone_limit_pct(r["c"], r.get("bd"))),
        "limit_down": sum(1 for r in rows
                          if r["pct"] <= -_zone_limit_pct(r["c"],
                                                          r.get("bd"))),
        "top_gainers": by_pct[:20],
        "top_losers": by_pct[-20:][::-1],
        "top_amount": sorted((r for r in rows if r["amount"] is not None),
                             key=lambda r: -r["amount"])[:20],
        "top_turnover": sorted((r for r in rows
                                if r["turnover"] is not None),
                               key=lambda r: -r["turnover"])[:20],
        "seal_top": seal_rows[:20],
        "seal_book": seal_book,
        "order_alerts": order_alerts,
        "caliber": ZONE_CALIBER,
        "order_book_note": ("盘口口径：腾讯五档快照（买一价/买一量）+内外盘"
                            "字段；免费源无逐笔 Level-2，封单额=买一价×"
                            "买一量×100，为快照近似"),
    }


def build_zone_snapshot(entries: list[dict],
                        prev_seal: dict | None = None) -> dict:
    """拉专区全量行情组装快照（与 build_snapshot 同构，专区单独统计）。

    解析数不足护栏（min(1000, max(100, 名单数//2))）时抛 RuntimeError，
    调用方据此跳过写文件、保留上一版。prev_seal 用法同主板（封单骤减）。"""
    symbols = [e["s"] for e in entries]
    t0 = time.time()
    quotes = fetch_quotes(symbols)
    rows: list[dict] = []
    seal_book: dict[str, int] = {}
    seal_rows: list[dict] = []
    name_by_code: dict[str, str] = {}
    for e in entries:
        sym = e["s"]
        p = quotes.get(sym)
        if not p:
            continue
        price = _f(p[3])
        if price is None or price <= 0:  # 停牌/无成交
            continue
        pct = _f(p[32])
        if pct is None:
            continue
        amt_wan = _f(p[37])
        code = sym[2:]
        rows.append({
            "c": code, "s": sym, "n": p[1], "p": round(price, 2),
            "pct": round(pct, 2),
            "amount": int(amt_wan * 10000) if amt_wan is not None else None,
            "turnover": _f(p[38]), "bd": e["bd"],
        })
        name_by_code[code] = p[1]
        if pct >= _zone_limit_pct(code, e["bd"]):
            b1p, b1v = _f(p[9]), _f(p[10])
            if b1p and b1v:
                seal_amt = int(b1p * b1v * 100)
                seal_book[code] = seal_amt
                seal_rows.append({"c": code, "s": sym, "n": p[1],
                                  "p": round(price, 2), "pct": round(pct, 2),
                                  "seal_vol": int(b1v), "seal_amt": seal_amt,
                                  "bd": e["bd"]})
    seal_rows.sort(key=lambda r: -r["seal_amt"])
    order_alerts: list[dict] = []
    if prev_seal:
        for code, prev_amt in prev_seal.items():
            if not prev_amt or prev_amt <= 0:
                continue
            now_amt = seal_book.get(code)
            if now_amt is None:
                order_alerts.append({
                    "c": code, "n": name_by_code.get(code, ""),
                    "kind": "opened", "label": "涨停开板",
                    "prev_seal_amt": int(prev_amt), "seal_amt": 0,
                    "drop_pct": 100.0})
            elif now_amt <= prev_amt * 0.5:
                order_alerts.append({
                    "c": code, "n": name_by_code.get(code, ""),
                    "kind": "shrunk", "label": "封单骤减",
                    "prev_seal_amt": int(prev_amt),
                    "seal_amt": int(now_amt),
                    "drop_pct": round((1 - now_amt / prev_amt) * 100, 1)})
        order_alerts.sort(key=lambda a: -a["prev_seal_amt"])
    # 防垃圾下限按比例定：解析数不到池子一半 = 行情源大面积失败才放弃；
    # 绝对下限会让小池（如子集验证/专区规模变化）永远生成不了快照
    need = max(1, len(entries) // 2)
    if len(rows) < need:
        raise RuntimeError(f"专区解析到 {len(rows)} 只 < {need}（池 "
                           f"{len(entries)} 只的一半），放弃生成")
    snap = assemble_zone_snapshot(rows, seal_book, seal_rows, order_alerts)
    print(f"[info] 专区快照完成：解析 {len(rows)} 只，涨停 "
          f"{snap['limit_up']} / 跌停 {snap['limit_down']}，"
          f"耗时 {time.time() - t0:.0f}s", flush=True)
    return snap


def zone_tf_coverage(out_dir: str, zsnap: dict | None) -> list[str]:
    """专区分时刷新覆盖：xindex 综合 Top50 ∪ 专区快照成交额 Top50
    （镜像主板「评分榜 ∪ 快照成交额榜」口径，与日构建种子一致）。"""
    syms: list[str] = []
    seen: set[str] = set()

    def add(s):
        if s and s not in seen:
            seen.add(s)
            syms.append(s)

    try:
        with open(os.path.join(out_dir, "xindex.json"),
                  encoding="utf-8") as f:
            xi = json.load(f) or {}
        for s in xi.get("top50") or []:
            add(s)
    except Exception:  # noqa: BLE001
        pass
    for r in (zsnap or {}).get("top_amount") or []:
        add(r.get("s"))
    return syms


def refresh_zone(out_dir: str) -> dict | None:
    """专区盘中刷新整段：写 xintraday.json + 刷新专区 tf/。

    基底无 xindex.json 时返回 None（跳过）；数据不足时 build_zone_snapshot
    抛错，调用方捕获后保留上一版、且不刷新 tf（避免用残缺快照选覆盖）。"""
    entries = load_zone_entries(out_dir)
    if not entries:
        print("[info] 基底无 xindex.json，本轮跳过专区快照", flush=True)
        return None
    xpath = os.path.join(out_dir, "xintraday.json")
    prev_seal = None
    if os.path.exists(xpath):  # 读上一份专区快照封单簿作骤减对比基准
        try:
            with open(xpath, encoding="utf-8") as f:
                prev_seal = (json.load(f) or {}).get("seal_book")
        except Exception:  # noqa: BLE001
            prev_seal = None
    zsnap = build_zone_snapshot(entries, prev_seal=prev_seal)
    write_snapshot(zsnap, xpath)
    print(f"[done] xintraday.json 专区快照 → {xpath}（封单榜 "
          f"{len(zsnap['seal_top'])} 条，盘口异动 "
          f"{len(zsnap['order_alerts'])} 条）", flush=True)
    try:
        import build_tf as bt

        cov = zone_tf_coverage(out_dir, zsnap)
        if cov:
            bt.build_tf_for(cov, out_dir)
            print(f"[done] 专区 tf 分时已随盘中通道刷新（覆盖 {len(cov)} 只）",
                  flush=True)
        else:
            print("[warn] 专区 tf 覆盖集合为空，本轮跳过", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"[warn] 专区 tf 刷新失败（保留上一版）：{str(e)[:100]}",
              flush=True)
    return zsnap


def main() -> None:
    global MIN_COUNT
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(ROOT, "site"),
                    help="输出目录（写入 <out>/intraday.json）")
    ap.add_argument("--min-count", type=int, default=MIN_COUNT)
    ap.add_argument("--overseas-only", action="store_true",
                    help="夜间模式：只更新 market.json 的 overseas 段后退出")
    args = ap.parse_args()
    MIN_COUNT = args.min_count
    if args.overseas_only:
        if not update_overseas_only(args.out):
            print("[warn] 外围更新失败，market.json 未改动", flush=True)
        return
    path = os.path.join(args.out, "intraday.json")
    prev_seal = None
    if os.path.exists(path):  # 读上一份快照的封单簿作骤减对比基准（覆盖前）
        try:
            with open(path, encoding="utf-8") as f:
                prev_seal = (json.load(f) or {}).get("seal_book")
        except Exception:  # noqa: BLE001
            prev_seal = None
    snap = build_snapshot(prev_seal=prev_seal, out_dir=args.out)  # 数据不足会抛错 → 非零退出、不写文件
    write_snapshot(snap, path)
    print(f"[done] intraday.json → {path}（封单榜 {len(snap['seal_top'])} 条，"
          f"盘口异动 {len(snap['order_alerts'])} 条）", flush=True)
    # —— ETF 专栏增补（v5）：复用本合并部署通道刷新 etf.json——只刷新行情，
    #    迷你走势与详情清单沿用上一版（prev）。构建失败时不写文件、保留
    #    上一版 etf.json，且不影响快照本身的成功退出。 ——
    try:
        import build_etf as be

        prev_etf = None
        epath = os.path.join(args.out, "etf.json")
        if os.path.exists(epath):
            try:
                with open(epath, encoding="utf-8") as f:
                    prev_etf = json.load(f)
            except Exception:  # noqa: BLE001
                prev_etf = None
        be.build_etf(args.out, with_sparks=False, prev=prev_etf)
        print("[done] etf.json 已随盘中通道刷新（行情口径）", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"[warn] ETF 刷新失败，保留上一版 etf.json：{str(e)[:100]}",
              flush=True)
    # —— 分时/分钟图刷新（v6）：复用本合并部署通道，覆盖与日构建一致
    #    （评分 Top100 读基底 index.json ∪ 本快照成交额 Top50），写 tf/。
    #    失败只跳过本轮 tf，不影响快照成功退出。 ——
    try:
        import build_tf as bt

        base_index = None
        ipath = os.path.join(args.out, "index.json")
        if os.path.exists(ipath):
            try:
                with open(ipath, encoding="utf-8") as f:
                    base_index = json.load(f)
            except Exception:  # noqa: BLE001
                base_index = None
        cov = bt.coverage_symbols(base_index, snap.get("top_amount"))
        if cov:
            bt.build_tf_for(cov, args.out)
            print(f"[done] tf 分时数据已随盘中通道刷新（覆盖 {len(cov)} 只）",
                  flush=True)
        else:
            print("[warn] tf 覆盖集合为空（无基底 index.json），本轮跳过",
                  flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"[warn] tf 分时刷新失败（保留上一版）：{str(e)[:100]}",
              flush=True)
    # —— 专区同等待遇（ZONE-PARITY）：专区快照 xintraday.json + 专区分时
    #    tf 刷新，与主板同一轮完成。整段失败只跳过、保留上一版，绝不影响
    #    主板快照的成功退出。 ——
    try:
        refresh_zone(args.out)
    except Exception as e:  # noqa: BLE001
        print(f"[warn] 专区盘中刷新失败（保留上一版）：{str(e)[:100]}",
              flush=True)


if __name__ == "__main__":
    main()
