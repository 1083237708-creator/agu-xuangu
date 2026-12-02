"""静态站生成器（全市场版）：跑 duowei-quant 引擎 → 生成静态站。

范围：全部主板非 ST（tools/mainboard_codes.txt，3126 只）。
产物：
  site/data/<6位代码>.json  每只股票一个独立文件（快照 + 130 日 K 线 +
                            综合评分/三层分/共振/形态/战法/四论/关键价位 +
                            announcements 公司公告 + news 个股新闻，仅参考、
                            不计入综合评分；评分榜 Top 100 另有
                            chan_precision 缠论精算段，chan.py 多级别联立，
                            同样不计入综合评分）
  site/index.json           搜索索引（代码/名称/评分/现价/涨跌幅）+ 评分榜
                            Top 100 + 指数条数据
  site/index.html           搜索优先的手机单页站（模板 tools/site_index_template.html）
  site/intraday.json        盘中页的收盘快照（mode=close；盘中由 intraday-snapshot
                            工作流单独刷新，两边部署互不冲掉对方文件）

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


def _r2(x) -> float | None:
    try:
        return round(float(x), 2)
    except Exception:  # noqa: BLE001
        return None


def _pct(close_series, n: int) -> float | None:
    if len(close_series) <= n:
        return None
    return _r2((float(close_series.iloc[-1]) / float(close_series.iloc[-1 - n]) - 1) * 100)


def _build_chart(data_mod, symbol: str) -> dict | None:
    df = data_mod.get_bars(symbol, count=CHART_DAYS + 80)
    if len(df) < 30:
        return None
    df = df.reset_index(drop=True)
    ma = {n: df["close"].rolling(n).mean() for n in (5, 10, 20, 60)}
    tail = df.tail(CHART_DAYS)
    idx = tail.index

    def arr(series):
        return [(_r2(series.loc[i]) if series.loc[i] == series.loc[i] else None) for i in idx]

    return {
        "d": [d.strftime("%m-%d") for d in tail["date"]],
        "o": [_r2(x) for x in tail["open"]], "h": [_r2(x) for x in tail["high"]],
        "l": [_r2(x) for x in tail["low"]], "c": [_r2(x) for x in tail["close"]],
        "v": [int(x) for x in tail["volume"]],
        "ma5": arr(ma[5]), "ma10": arr(ma[10]), "ma20": arr(ma[20]), "ma60": arr(ma[60]),
    }


def _process_one(symbol: str):
    """worker：分析一只股票，返回 (symbol, record|None, err|None)。"""
    try:
        from app import data as data_mod
        from app.analyze import analyze

        r = analyze(symbol, count=260, with_chan_precision=False)
        df = data_mod.get_bars(symbol, count=260)
        last = df.iloc[-1]
        th = r["theories"]
        rec = {
            "code": symbol, "plain": symbol[2:], "name": r["name"],
            "holding": symbol[2:] in HOLDINGS,
            "date": r["date"], "close": r["close"], "chg": r["change_pct"],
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
                    "sec": (r.get("capital") or {}).get("sector")},
            "dec": {"a": (r.get("decision") or {}).get("action"),
                    "trg": (r.get("decision") or {}).get("trigger"),
                    "tier": (r.get("decision") or {}).get("position_tier"),
                    "stop": ((r.get("decision") or {}).get("stop_loss") or {}).get("price"),
                    "flags": (r.get("decision") or {}).get("risk_flags", [])},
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
            "inds": [{"n": i["name"], "f": i["family"], "d": i["dir"], "txt": i["text"]}
                     for i in r["indicators"]["list"]],
            "k": _build_chart(data_mod, symbol),
        }
        if rec["k"] is None:
            return symbol, None, "K线不足"
        return symbol, rec, None
    except Exception as e:  # noqa: BLE001
        return symbol, None, str(e)[:120]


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


def _build_index(data_mod, symbol: str, name: str) -> dict | None:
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
        from app.sector import sector_decisions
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
            cap_mod.warm_ths_individual()  # 约 90s，仅作新浪资金流失败时的降级缓存
        except Exception:  # noqa: BLE001
            pass
        print(f"[info] v2 预热完成：情绪 {v2_market['sentiment'].get('phase')}"
              f" {v2_market['sentiment'].get('score')} 分，板块决策 "
              f"{len(v2_market['sector_decisions'].get('sectors', []))} 个，"
              f"耗时 {time.time() - t_pw:.0f}s", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"[warn] v2 预热异常（不中断，market.json 可能缺失）：{str(e)[:120]}",
              flush=True)

    print(f"[info] 全集 {len(syms)} 只，进程数 {args.procs}，开始分析…", flush=True)

    search_idx: list[dict] = []
    failed: list[str] = []
    done = 0
    with Pool(args.procs) as pool:
        for symbol, rec, err in pool.imap_unordered(_process_one, syms, chunksize=4):
            done += 1
            if rec is None:
                failed.append(symbol)
                print(f"[warn] {symbol} 失败跳过：{err}", flush=True)
                continue
            with open(os.path.join(data_dir, f"{rec['plain']}.json"), "w",
                      encoding="utf-8") as f:
                json.dump(rec, f, ensure_ascii=False, separators=(",", ":"))
            search_idx.append({
                "c": rec["plain"], "s": symbol, "n": rec["name"],
                "p": rec["close"], "chg": rec["chg"], "vol": rec["vol"],
                "chg5": rec["chg5"], "chg20": rec["chg20"],
                "sc": rec["score"]["c"], "lean": rec["score"]["lean"],
                "hold": rec["holding"],
            })
            if done % 200 == 0:
                el = time.time() - t0
                print(f"[info] {done}/{len(syms)}，成功 {len(search_idx)}，"
                      f"失败 {len(failed)}，已用 {el:.0f}s，"
                      f"单只均 {el / done:.2f}s（墙钟）", flush=True)

    indices = []
    for sym, name in INDICES:
        try:
            ix = _build_index(data_mod, sym, name)
            if ix:
                indices.append(ix)
        except Exception as e:  # noqa: BLE001
            print(f"[warn] 指数 {sym} 失败跳过：{e}", flush=True)

    # —— 参考信息：公司公告（全市场）+ 个股新闻（评分榜 Top N），不计入评分 ——
    ann_map: dict[str, list[dict]] = {}
    ann_ok = False
    try:
        ann_map, ann_ok = _fetch_announcements({e["c"] for e in search_idx})
    except Exception as e:  # noqa: BLE001
        print(f"[warn] 公告步骤异常，announcements 留空：{str(e)[:120]}", flush=True)
    top_news = [e["c"] for e in
                sorted(search_idx, key=lambda x: -x["sc"])[:NEWS_TOP_N]]
    news_map, news_secs = _fetch_news(top_news)
    for e in search_idx:  # 回写进每只股票的 data/<code>.json
        p = os.path.join(data_dir, f"{e['c']}.json")
        with open(p, encoding="utf-8") as f:
            rec = json.load(f)
        rec["announcements"] = ann_map.get(e["c"], [])
        rec["news"] = news_map.get(e["c"], [])
        with open(p, "w", encoding="utf-8") as f:
            json.dump(rec, f, ensure_ascii=False, separators=(",", ":"))

    top100 = [e["s"] for e in sorted(search_idx, key=lambda x: -x["sc"])[:100]]

    # —— 缠论精算（chan.py 多级别联立）：只对评分榜 Top 100 后处理，写入各自
    #    data/<code>.json 的 chan_precision（全市场 3126 只逐只跑太慢，不做）。
    #    子进程隔离调用 chanpy 环境；本机未部署（如 GitHub Actions）时整段
    #    跳过、前端显示缺失，不中断构建。
    chan_ok = 0
    try:
        from app.chan_precision import chan_env_available

        if chan_env_available():
            plain_of = {e["s"]: e["c"] for e in search_idx}
            with Pool(min(4, args.procs)) as pool:
                for symbol, cp in pool.imap_unordered(_chan_one, top100):
                    p = os.path.join(data_dir, f"{plain_of[symbol]}.json")
                    with open(p, encoding="utf-8") as f:
                        rec = json.load(f)
                    rec["chan_precision"] = cp
                    with open(p, "w", encoding="utf-8") as f:
                        json.dump(rec, f, ensure_ascii=False, separators=(",", ":"))
                    if cp.get("available"):
                        chan_ok += 1
            print(f"[info] 缠论精算完成：Top 100 中 {chan_ok} 只可用", flush=True)
        else:
            print("[warn] chan.py 环境未部署，跳过缠论精算（站点显示缺失）",
                  flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"[warn] 缠论精算步骤异常（不中断）：{str(e)[:120]}", flush=True)

    # data/<code>.json 以 symbol 为键供前端取用：索引里同时给 plain 与 symbol
    trade_date = ""
    elapsed = time.time() - t0
    index = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "trade_date": trade_date,
        "indices": indices,
        "top100": top100,
        "search": sorted(search_idx, key=lambda x: x["c"]),
        "stats": {"total": len(syms), "ok": len(search_idx), "failed": failed,
                  "elapsed_s": round(elapsed, 1),
                  "per_stock_s": round(elapsed / max(len(syms), 1), 3),
                  "announcements_source_ok": ann_ok,
                  "announcements_stocks": len(ann_map),
                  "news_top_n": NEWS_TOP_N, "news_stocks": len(news_map),
                  "news_elapsed_s": news_secs,
                  "chan_precision_stocks": chan_ok},
    }
    # trade_date 取任一成功个股文件的日期
    if search_idx:
        sample = os.path.join(data_dir, f"{search_idx[0]['c']}.json")
        with open(sample, encoding="utf-8") as f:
            index["trade_date"] = json.load(f).get("date", "")

    with open(os.path.join(args.out, "index.json"), "w", encoding="utf-8") as f:
        json.dump(index, f, ensure_ascii=False, separators=(",", ":"))

    # —— v2 市场级文件：情绪 + 外围 + 板块资金 Top10 + 板块决策榜（站点根目录，
    #    新增文件不影响 intraday 工作流校验：其只查 data/ 数量与 index/intraday 非空）
    if v2_market:
        market = {
            "generated_at": index["generated_at"], "trade_date": index["trade_date"],
            "sentiment": v2_market.get("sentiment"),
            "overseas": v2_market.get("overseas"),
            "sector_fund_top10": v2_market.get("sector_fund_top10", []),
            "sector_decisions": (v2_market.get("sector_decisions") or {}).get("sectors", []),
        }
        with open(os.path.join(args.out, "market.json"), "w", encoding="utf-8") as f:
            json.dump(market, f, ensure_ascii=False, separators=(",", ":"))
        print("[info] market.json 已生成（情绪/外围/板块资金/板块决策）", flush=True)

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

        snap = bi.build_snapshot()
        snap["mode"] = "close"
        bi.write_snapshot(snap, os.path.join(args.out, "intraday.json"))
        print("[info] intraday.json 收盘快照已生成（实时行情口径）", flush=True)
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
                        "flat": sum(1 for r in rows if (r["pct"] or 0) == 0)},
            "limit_up": sum(1 for r in rows if (r["pct"] or 0) >= 9.7),
            "limit_down": sum(1 for r in rows if (r["pct"] or 0) <= -9.7),
            "top_gainers": by_pct[:50], "top_losers": by_pct[-30:][::-1],
            "top_amount": sorted((r for r in rows if r["amount"]),
                                 key=lambda r: -r["amount"])[:50],
            "top_turnover": [],
            "seal_top": [], "seal_book": {}, "order_alerts": [],
            "order_book_note": "派生口径快照无五档盘口数据，封单榜以盘中快照为准",
        }
        with open(os.path.join(args.out, "intraday.json"), "w",
                  encoding="utf-8") as f:
            json.dump(snap, f, ensure_ascii=False, separators=(",", ":"))
        print("[info] intraday.json 收盘快照已生成（index 派生口径）", flush=True)

    print(f"[done] 成功 {len(search_idx)}/{len(syms)}（失败 {len(failed)}），"
          f"耗时 {elapsed:.0f}s，单只均 {elapsed / max(len(syms), 1):.2f}s（{args.procs} 进程墙钟），"
          f"全量外推约 {elapsed / max(len(syms), 1) * 3126 / 60:.0f} 分钟 → {args.out}", flush=True)


if __name__ == "__main__":
    main()
