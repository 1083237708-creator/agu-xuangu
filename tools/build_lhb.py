#!/usr/bin/env python3
"""晚间龙虎榜整版刷新（含三件套 suite：每日/异动、席位统计、个股累计）：只更新 <out>/lhb.json（配合 lhb-evening 工作流的
合并部署：下载最近发布的整站为基底、只换 lhb.json、校验后重新部署）。

幂等规则（用户定）：抓"最新可得交易日"的完整榜单，与现有 lhb.json 比——
新日期、或同日期且上榜只数更多（更全）才覆盖；否则原样保留旧文件。
官方榜单傍晚才发布：18:00 班可能只拿到上一交易日榜（页面如实标注该
日期），18:45 兜底班拿到当日更全的榜再覆盖。抓取失败/空榜 → 不写文件、
正常退出，绝不拿空榜冒充当日。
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


def _load_codes() -> set[str]:
    p = os.path.join(ROOT, "tools", "mainboard_codes.txt")
    out = set()
    with open(p, encoding="utf-8") as f:
        for line in f:
            code = line.strip()
            if code:
                out.add(code[-6:])
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(ROOT, "site"),
                    help="站点目录（读写 <out>/lhb.json）")
    args = ap.parse_args()
    path = os.path.join(args.out, "lhb.json")

    from app.lhb import fetch_lhb_suite

    board = fetch_lhb_suite(_load_codes())
    if not board.get("source_ok") or not board.get("date") \
            or not board.get("stocks"):
        print(f"[warn] 本班未拿到有效榜单（{board.get('note') or '空榜'}），"
              f"lhb.json 保持不动", flush=True)
        return
    board["generated_at"] = datetime.now(CST).strftime("%Y-%m-%d %H:%M")

    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                old = json.load(f) or {}
            if old.get("source_ok") and old.get("date"):
                # 旧版无三件套 suite 时同日期也覆盖升级（2026-12-11）
                if board["date"] < old["date"] or (
                        board["date"] == old["date"]
                        and board["count"] <= int(old.get("count") or 0)
                        and old.get("suite")):
                    print(f"[info] 现有榜单 {old['date']}（{old.get('count')} 只）"
                          f"不旧于本班 {board['date']}（{board['count']} 只），"
                          f"保持不动", flush=True)
                    return
        except Exception:  # noqa: BLE001
            pass  # 旧文件损坏 → 直接覆盖
    os.makedirs(args.out, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(board, f, ensure_ascii=False, separators=(",", ":"))
    print(f"[done] lhb.json 已更新：榜单日期 {board['date']}，"
          f"{board['count']} 只 → {path}", flush=True)


if __name__ == "__main__":
    main()
