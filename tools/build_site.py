"""静态站生成器（全市场版）：跑 duowei-quant 引擎 → 生成静态站。

范围：全部主板非 ST（tools/mainboard_codes.txt，3126 只）。
产物：
  site/data/<6位代码>.json  每只股票一个独立文件（快照 + 130 日 K 线 +
                            综合评分/三层分/共振/形态/战法/四论/关键价位）
  site/index.json           搜索索引（代码/名称/评分/现价/涨跌幅）+ 评分榜
                            Top 100 + 指数条数据
  site/index.html           搜索优先的手机单页站（模板 tools/site_index_template.html）

多进程并行（进程数 = CPU 核数），单只失败跳过计数、不中断。
数据为当日收盘后静态快照，非实时行情。

用法：python tools/build_site.py [--out site] [--limit N] [--procs N]
"""
from __future__ import annotations

import argparse
import json
import os
import time
from datetime import datetime
from multiprocessing import Pool

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
import sys  # noqa: E402

sys.path.insert(0, ROOT)

HOLDINGS = {"603278", "002820", "000889"}  # 大业股份 / 桂发祥 / 中嘉博创
CHART_DAYS = 130
CODES_FILE = os.path.join(ROOT, "tools", "mainboard_codes.txt")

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

        r = analyze(symbol, count=260)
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
                      "lean": r["score"]["lean"], "action": r["score"]["action_ref"],
                      "risk": r["score"].get("risk_note", "")},
            "res": {"bull": r["resonance"]["bull"], "bear": r["resonance"]["bear"],
                    "neu": r["resonance"]["neutral"], "total": r["resonance"]["total"],
                    "text": r["resonance"]["text"], "voters": r["resonance"]["voters"]},
            "lvl": {"sup": r["levels"]["support"], "res": r["levels"]["resistance"],
                    "stop": r["levels"]["stop_ref"], "target": r["levels"]["target_ref"],
                    "rr": r["levels"]["risk_reward"],
                    "all_sup": r["levels"]["all_supports"],
                    "all_res": r["levels"]["all_resistances"]},
            "pats": [{"n": h["name"], "k": h["kind"], "d": h["dir"], "ago": h.get("ago", 0)}
                     for h in r["patterns"]["hits"]],
            "pat_bull": r["patterns"]["bullish"], "pat_bear": r["patterns"]["bearish"],
            "strats": r["strategies"]["hits"],
            "th": [
                {"k": "缠论", "d": th["chan"]["dir"], "txt": th["chan"].get("summary", "")},
                {"k": "江恩", "d": th["gann"]["dir"], "txt": th["gann"].get("summary", "")},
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
                "p": rec["close"], "chg": rec["chg"],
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

    top100 = [e["s"] for e in sorted(search_idx, key=lambda x: -x["sc"])[:100]]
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
                  "per_stock_s": round(elapsed / max(len(syms), 1), 3)},
    }
    # trade_date 取任一成功个股文件的日期
    if search_idx:
        sample = os.path.join(data_dir, f"{search_idx[0]['c']}.json")
        with open(sample, encoding="utf-8") as f:
            index["trade_date"] = json.load(f).get("date", "")

    with open(os.path.join(args.out, "index.json"), "w", encoding="utf-8") as f:
        json.dump(index, f, ensure_ascii=False, separators=(",", ":"))
    tpl = os.path.join(ROOT, "tools", "site_index_template.html")
    with open(tpl, encoding="utf-8") as f:
        html = f.read()
    with open(os.path.join(args.out, "index.html"), "w", encoding="utf-8") as f:
        f.write(html)

    print(f"[done] 成功 {len(search_idx)}/{len(syms)}（失败 {len(failed)}），"
          f"耗时 {elapsed:.0f}s，单只均 {elapsed / max(len(syms), 1):.2f}s（{args.procs} 进程墙钟），"
          f"全量外推约 {elapsed / max(len(syms), 1) * 3126 / 60:.0f} 分钟 → {args.out}", flush=True)


if __name__ == "__main__":
    main()
