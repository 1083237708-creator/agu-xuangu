"""情绪三模块 mood.json 独立构建（daily-site 汇总后一步）：

- 创新高占比：扫已合并站点的 data/<code>.json + data/x/<code>.json
  个股 K 线（收盘创近 130 日新高占比，本站覆盖期口径）；
- 历史积累：拉线上上一版 mood.json 合并历史（温度/ERP/恐贪逐日
  落盘），拉不到按首日处理；
- 调 app.mood.build_mood_doc 组装，写 <site>/mood.json。
  构建失败写 available=False 的缺失文档（前端如实显示缺失），
  不中断整站发布。

用法：python tools/build_mood.py --site site
"""
from __future__ import annotations

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

PAGES_BASE = "https://1083237708-creator.github.io/agu-xuangu"


def _fetch_deployed(name: str) -> dict | None:
    import requests as _rq

    try:
        r = _rq.get(f"{PAGES_BASE}/{name}", timeout=20,
                    headers={"User-Agent": "Mozilla/5.0"})
        if r.status_code == 200:
            return r.json()
    except Exception:  # noqa: BLE001
        pass
    return None


def _new_high_stats(site: str) -> dict | None:
    """扫个股 K 线算创新高占比：收盘 == 近 130 日最高收盘（且样本
    ≥60 根）的股票占比。主板 + 专区全集。"""
    total = hits = 0
    for sub in (os.path.join(site, "data"),
                os.path.join(site, "data", "x")):
        if not os.path.isdir(sub):
            continue
        for fn in os.listdir(sub):
            if not fn.endswith(".json"):
                continue
            try:
                with open(os.path.join(sub, fn), encoding="utf-8") as f:
                    rec = json.load(f)
                closes = ((rec.get("k") or {}).get("c")) or []
                closes = [c for c in closes if c is not None]
                if len(closes) < 60:
                    continue
                total += 1
                if closes[-1] >= max(closes):
                    hits += 1
            except Exception:  # noqa: BLE001
                continue
    if total < 500:
        return None
    return {"ratio": round(hits / total * 100, 2), "hits": hits,
            "total": total, "window": 130,
            "caliber": "本站主板+专区个股 K 线（近 130 个交易日）"}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--site", default=os.path.join(ROOT, "site"))
    args = ap.parse_args()
    out_path = os.path.join(args.site, "mood.json")
    try:
        from app.mood import build_mood_doc

        prev = _fetch_deployed("mood.json")
        nh = _new_high_stats(args.site)
        doc = build_mood_doc(prev_doc=prev, new_high=nh)
    except Exception as e:  # noqa: BLE001
        from app.tradedate import now_cst

        doc = {"available": False,
               "generated_at": now_cst().strftime("%Y-%m-%d %H:%M"),
               "date": None, "stale": True, "verified": False,
               "note": f"情绪模块构建异常：{str(e)[:120]}",
               "missing": ["mood 构建异常"]}
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, separators=(",", ":"))
    print(f"[info] mood.json 已生成：available={doc.get('available')}，"
          f"date={doc.get('date')}，expected={doc.get('expected_date')}，"
          f"stale={doc.get('stale')}，verified={doc.get('verified')}，"
          f"history_written={doc.get('history_written')}，"
          f"missing={doc.get('missing')}", flush=True)


if __name__ == "__main__":
    main()
