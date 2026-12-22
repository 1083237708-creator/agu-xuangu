#!/usr/bin/env python3
"""国家队三模块构建：生成 <out>/national.json（网站 + 工作台共用）。

数据：app.national_team（交易所 ETF 份额 / 中金所会员排名 / 东财十大
流通股东，全部免费公开源）。深市 ETF 份额历史靠逐日积累：构建时先
回读上一版 national.json（优先线上已发布版，其次 --out 里的旧文件）
拿到 sz_history 再往后 append。

兜底规则：某模块本轮失败而上一版该模块是好的 → 沿用上一版该模块
并标 kept_from_prev/stale（模块内 date/period 是它自己的数据期）；
顶层 generated_at 只代表本轮构建，三模块全沿用时保留上一版
generated_at、另记 checked_at，绝不刷新顶层时间冒充数据更新；
三模块全失败且无旧版可用 → 不写文件、正常退出，绝不拿空数据冒充。
（2026-12-22「旧数据不许冒充今日」定版）
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime

try:
    from zoneinfo import ZoneInfo

    CST = ZoneInfo("Asia/Shanghai")
except Exception:  # noqa: BLE001
    from datetime import timezone

    CST = timezone.utc

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

LIVE_URL = "https://1083237708-creator.github.io/agu-xuangu/national.json"
MODULES = ("etf_flows", "citic", "holdings")


def _load_prev(out_dir: str) -> dict | None:
    """上一版 national.json：先线上已发布版（积累口径以线上为准），
    再本地 --out 旧文件。"""
    try:
        import requests

        r = requests.get(LIVE_URL, timeout=20,
                         headers={"User-Agent": "Mozilla/5.0"})
        if r.ok:
            doc = r.json()
            if isinstance(doc, dict) and "etf_flows" in doc:
                return doc
    except Exception:  # noqa: BLE001
        pass
    p = os.path.join(out_dir, "national.json")
    if os.path.exists(p):
        try:
            with open(p, encoding="utf-8") as f:
                return json.load(f)
        except Exception:  # noqa: BLE001
            pass
    return None


def build(out_dir: str) -> dict | None:
    """构建并写 national.json；返回写下的 doc，全失败无旧版时返回 None。"""
    from app.national_team import build_national_team

    prev = _load_prev(out_dir)
    doc = build_national_team(prev_doc=prev)
    kept = []
    if prev:
        for m in MODULES:
            new = doc.get(m) or {}
            old = prev.get(m) or {}
            if not new.get("source_ok") and old.get("source_ok"):
                old = dict(old)
                old["kept_from_prev"] = True
                old["stale"] = True
                old["stale_note"] = (
                    f"本轮构建失败，沿用上一版（数据日 "
                    f"{old.get('date') or old.get('period') or '未知'}，"
                    "非本轮更新）")
                doc[m] = old
                kept.append(m)
    if not any((doc.get(m) or {}).get("source_ok") for m in MODULES):
        print("[warn] 国家队三模块本轮全部失败且无旧版可用，"
              "national.json 保持不动", flush=True)
        return None
    now_str = datetime.now(CST).strftime("%Y-%m-%d %H:%M")
    if kept and len(kept) == len(MODULES) and prev.get("generated_at"):
        # 全沿用：顶层时间保留上一版，只记本轮检查时间，不冒充更新
        doc["generated_at"] = prev["generated_at"]
        doc["checked_at"] = now_str
    else:
        doc["generated_at"] = now_str
    if kept:
        doc["kept_from_prev"] = kept
    doc["stale_modules"] = [m for m in MODULES
                            if (doc.get(m) or {}).get("stale")
                            or not (doc.get(m) or {}).get("source_ok")]
    doc["module_dates"] = {
        m: (doc.get(m) or {}).get("date")
        or (doc.get(m) or {}).get("period") for m in MODULES}
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, "national.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, separators=(",", ":"))
    print(f"[info] national.json 已生成：etf={doc['etf_flows'].get('source_ok')}"
          f" citic={doc['citic'].get('source_ok')}"
          f" holdings={doc['holdings'].get('source_ok')}"
          f"（沿用旧版：{kept or '无'}）", flush=True)
    return doc


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(ROOT, "site"),
                    help="站点目录（写 <out>/national.json）")
    args = ap.parse_args()
    build(args.out)


if __name__ == "__main__":
    main()
