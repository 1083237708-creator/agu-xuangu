"""盘中快照生成器：只拉行情、不做分析 → intraday.json。

腾讯批量行情（qt.gtimg.cn）拉全部主板非 ST（tools/mainboard_codes.txt，
3126 只），本机同口径实测约 11 秒/轮。产物 intraday.json：
  generated_at 生成时间 / mode 快照类型（live 盘中 / close 收盘）
  indices      7 个指数现值与涨跌
  breadth      {total, up, down, flat} 全市场涨跌家数
  limit_up / limit_down  涨停/跌停家数（±9.7% 口径）
  top_gainers  涨幅榜 Top 50 / top_losers 跌幅榜 Top 30
  top_amount   成交额榜 Top 50 / top_turnover 换手率榜 Top 30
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


def build_snapshot(prev_seal: dict | None = None) -> dict:
    """拉全市场行情并组装快照 dict。解析数不足 MIN_COUNT 时抛 RuntimeError。

    prev_seal：上一快照的 seal_book（{6位代码: 封单额元}），用于算封单骤减；
    None 时 order_alerts 为空（首份快照无对比基准）。
    """
    codes = load_codes()
    symbols = [normalize(c) for c in codes]
    t0 = time.time()
    quotes = fetch_quotes(symbols)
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
    snap = {
        "generated_at": datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S"),
        "mode": "live",
        "indices": indices,
        "breadth": {"total": len(rows), "up": up, "down": down,
                    "flat": len(rows) - up - down},
        "limit_up": sum(1 for r in rows if r["pct"] >= LIMIT_PCT),
        "limit_down": sum(1 for r in rows if r["pct"] <= -LIMIT_PCT),
        "top_gainers": by_pct[:50],
        "top_losers": by_pct[-30:][::-1],
        "top_amount": sorted((r for r in rows if r["amount"] is not None),
                             key=lambda r: -r["amount"])[:50],
        "top_turnover": sorted((r for r in rows if r["turnover"] is not None),
                               key=lambda r: -r["turnover"])[:30],
        "seal_top": seal_rows[:20],
        "seal_book": seal_book,
        "order_alerts": order_alerts,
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


def main() -> None:
    global MIN_COUNT
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(ROOT, "site"),
                    help="输出目录（写入 <out>/intraday.json）")
    ap.add_argument("--min-count", type=int, default=MIN_COUNT)
    args = ap.parse_args()
    MIN_COUNT = args.min_count
    path = os.path.join(args.out, "intraday.json")
    prev_seal = None
    if os.path.exists(path):  # 读上一份快照的封单簿作骤减对比基准（覆盖前）
        try:
            with open(path, encoding="utf-8") as f:
                prev_seal = (json.load(f) or {}).get("seal_book")
        except Exception:  # noqa: BLE001
            prev_seal = None
    snap = build_snapshot(prev_seal=prev_seal)  # 数据不足会抛错 → 非零退出、不写文件
    write_snapshot(snap, path)
    print(f"[done] intraday.json → {path}（封单榜 {len(snap['seal_top'])} 条，"
          f"盘口异动 {len(snap['order_alerts'])} 条）", flush=True)


if __name__ == "__main__":
    main()
