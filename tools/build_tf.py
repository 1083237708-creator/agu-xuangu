"""个股分时/分钟图数据生成器（详情页分时图区）：tf/<6位代码>.json。

数据源（2026-12-02 本机实测，腾讯 ifzq，与美股的假分钟线不同，A股为
真分钟数据）：
- 分时线：appstock/app/minute/query?code=<symbol>
  → data[symbol].data.data = ["HHMM 价格 累计量 累计额", ...]（267 点/日，
  含 09:30 集合竞价点），昨收取同响应 qt[symbol][4]。量为累计值，
  本模块差分成每分钟量；均价线 a = 累计额 / (累计量 × 100)（当日 VWAP，
  供详情页分时图画均价线，单位异常时回落现价，见 _fetch_minute）。
- 分钟 K 线：appstock/app/kline/mkline?param=<symbol>,m5,,320
  → data[symbol].m5 = [[YYYYMMDDHHmm, 开, 收, 高, 低, 量(手), {}, ...]]
  m5/m15/m30/m60 均实测可用；**不复权口径**（mkline 无前复权版本，
  与日线前复权在除权日附近可能有小幅跳空，页面标注）。
  web.ifzq.gtimg.cn 偶发断连，主机按 web → 裸域 → proxy 三入口轮换。

覆盖范围：综合评分 Top100 ∪ 成交额 Top50（约 120~150 只）。日构建
（build_site）给种子，盘中快照通道（build_intraday）按同一覆盖刷新；
写入既有合并部署目录的 tf/ 子目录，不新造部署体系。单只失败跳过。
"""
from __future__ import annotations

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import requests

_HOSTS = ["https://web.ifzq.gtimg.cn", "https://ifzq.gtimg.cn",
          "https://proxy.finance.qq.com/ifzqgtimg"]
_H = {"Referer": "https://gu.qq.com/", "User-Agent": "Mozilla/5.0"}
KEEP = {"m5": 240, "m15": 200, "m30": 160, "m60": 120}
SRC_NOTE = "腾讯 ifzq 分钟线：分时=minute/query，分钟K=mkline（不复权）"


def _get_json(path: str, params: dict, timeout: int = 12) -> dict | None:
    last = None
    for host in _HOSTS:
        try:
            r = requests.get(f"{host}{path}", params=params, headers=_H,
                             timeout=timeout)
            return r.json()
        except Exception as e:  # noqa: BLE001
            last = e
    print(f"[warn] tf 接口三入口均失败 {path}：{str(last)[:80]}", flush=True)
    return None


def _fetch_minute(symbol: str) -> dict | None:
    d = _get_json("/appstock/app/minute/query", {"code": symbol})
    node = ((d or {}).get("data") or {}).get(symbol) or {}
    rows = ((node.get("data") or {}).get("data")) or []
    if not rows:
        return None
    qt = (node.get("qt") or {}).get(symbol) or []
    prev = None
    try:
        prev = float(qt[4]) if len(qt) > 4 and qt[4] else None
    except Exception:  # noqa: BLE001
        prev = None
    t, c, v, a = [], [], [], []
    cum_prev = 0.0
    for row in rows:
        parts = str(row).split()
        if len(parts) < 3:
            continue
        try:
            price, cum = float(parts[1]), float(parts[2])
        except Exception:  # noqa: BLE001
            continue
        hhmm = parts[0].zfill(4)
        t.append(f"{hhmm[:2]}:{hhmm[2:]}")
        c.append(round(price, 2))
        v.append(int(max(cum - cum_prev, 0)))
        cum_prev = cum
        # 均价线（当日 VWAP）：第 4 字段为累计成交额（元），累计量为手
        # （1 手 = 100 股）→ 均价 = 累计额 / (累计量 × 100)。带 sanity
        # 兜底：算出的均价与现价偏离过半（单位口径异常）时回落现价，
        # 绝不画离谱的均价线。
        avg = price
        if len(parts) >= 4 and cum > 0:
            try:
                cand = float(parts[3]) / (cum * 100)
                if 0.5 * price <= cand <= 2.0 * price:
                    avg = cand
            except Exception:  # noqa: BLE001
                avg = price
        a.append(round(avg, 3))
    if not t:
        return None
    # _qt：同响应 qt 快照数组（五档/委比/量比等），供盘口判读用；
    # build_tf_for 写盘前 pop 掉，不落进 tf json 本体。
    return {"t": t, "c": c, "v": v, "a": a, "prev": prev, "_qt": qt}


def _fetch_mkline(symbol: str, per: str) -> dict | None:
    d = _get_json("/appstock/app/kline/mkline",
                  {"param": f"{symbol},{per},,{320}"})
    node = ((d or {}).get("data") or {}).get(symbol) or {}
    rows = node.get(per) or []
    if not rows:
        return None
    rows = rows[-KEEP[per]:]
    # 键名与日线图一致（d/o/h/l/c/v），详情页直接复用 drawKline/setupKline
    out = {"d": [], "o": [], "h": [], "l": [], "c": [], "v": []}
    for r in rows:
        # [YYYYMMDDHHmm, 开, 收, 高, 低, 量(手), {}, ...]
        try:
            ts = str(r[0])
            out["d"].append(f"{ts[4:6]}-{ts[6:8]} {ts[8:10]}:{ts[10:12]}")
            out["o"].append(round(float(r[1]), 2))
            out["c"].append(round(float(r[2]), 2))
            out["h"].append(round(float(r[3]), 2))
            out["l"].append(round(float(r[4]), 2))
            out["v"].append(int(float(r[5])))
        except Exception:  # noqa: BLE001
            continue
    return out if out["d"] else None


def fetch_tf(symbol: str) -> dict | None:
    """一只股票的全档位分时数据；分时与分钟K全军覆没才返回 None。"""
    rec: dict = {}
    m = _fetch_minute(symbol)
    if m:
        rec["minute"] = m
    for per in ("m5", "m15", "m30", "m60"):
        k = _fetch_mkline(symbol, per)
        if k:
            rec[per] = k
    return rec or None


def build_tf_for(symbols: list[str], out_dir: str) -> dict:
    """批量生成 tf/<6位>.json，返回 {"ok": n, "want": m, "tiers": {...}}。"""
    tf_dir = os.path.join(out_dir, "tf")
    os.makedirs(tf_dir, exist_ok=True)
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    tiers = {"minute": 0, "m5": 0, "m15": 0, "m30": 0, "m60": 0}

    def one(symbol: str):
        try:
            rec = fetch_tf(symbol)
            if not rec:
                return symbol, False
            # —— 分时+盘口综合判读（规则打分）：judge 挂 rec["judge"]，
            #    计算异常只让判读缺失，绝不影响分时数据本体。
            _qt = None
            if rec.get("minute"):
                _qt = rec["minute"].pop("_qt", None)
            try:
                import sys as _sys

                _root = os.path.dirname(os.path.dirname(
                    os.path.abspath(__file__)))
                if _root not in _sys.path:
                    _sys.path.insert(0, _root)
                from app.intraday_judge import judge_book, judge_minute

                rec["judge"] = {
                    "minute": judge_minute(rec.get("minute")),
                    "book": judge_book(_qt),
                    "generated_at": now,
                    "caliber": "盘中随快照链刷新；收盘后为当日终盘判读",
                }
            except Exception as e:  # noqa: BLE001
                rec["judge"] = {
                    "minute": {"available": False,
                               "missing": f"判读计算异常：{str(e)[:60]}"},
                    "book": {"available": False,
                             "missing": f"判读计算异常：{str(e)[:60]}"},
                    "generated_at": now,
                    "caliber": "盘中随快照链刷新；收盘后为当日终盘判读",
                }
            for k in tiers:
                if k in rec:
                    tiers[k] += 1
            payload = {"code": symbol[2:], "symbol": symbol,
                       "generated_at": now, "src": SRC_NOTE, **rec}
            with open(os.path.join(tf_dir, f"{symbol[2:]}.json"), "w",
                      encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False,
                          separators=(",", ":"))
            return symbol, True
        except Exception as e:  # noqa: BLE001
            print(f"[warn] tf {symbol} 失败跳过：{str(e)[:80]}", flush=True)
            return symbol, False

    ok = 0
    with ThreadPoolExecutor(max_workers=12) as ex:
        for _sym, good in ex.map(one, symbols):
            ok += 1 if good else 0
    print(f"[info] tf 分时数据：{ok}/{len(symbols)} 只生成，档位覆盖 {tiers}",
          flush=True)
    return {"ok": ok, "want": len(symbols), "tiers": tiers}


def coverage_symbols(index: dict | None, amount_rows: list[dict] | None,
                     search: list[dict] | None = None) -> list[str]:
    """覆盖集合：综合评分 Top100（index.top100）∪ 成交额 Top50。

    成交额来源二选一：盘中快照行（amount_rows，含 s 字段）或日构建的
    search 索引（amount ≈ 现价 × 成交量(手) × 100）。
    """
    syms: list[str] = []
    seen: set[str] = set()

    def add(s):
        if s and s not in seen:
            seen.add(s)
            syms.append(s)

    for s in (index or {}).get("top100", []):
        add(s)
    if amount_rows:
        for r in amount_rows[:50]:
            add(r.get("s"))
    elif search:
        by_amt = sorted(search,
                        key=lambda e: -((e.get("p") or 0) * (e.get("vol") or 0)))
        for e in by_amt[:50]:
            add(e.get("s"))
    return syms


if __name__ == "__main__":
    import sys

    sym = sys.argv[1] if len(sys.argv) > 1 else "sh600183"
    t0 = time.time()
    rec = fetch_tf(sym)
    for k, v in (rec or {}).items():
        n = len(v.get("d") or v.get("c") or [])
        print(k, "bars:", n)
    print(f"耗时 {time.time() - t0:.1f}s")
