"""分片准备（daily-site 拆分并行构建）：在分片 job 里、跑 build_site.py
之前执行，只改 CI 工作区文件，不改仓库内容。

做两件事：
1. 主板：把 tools/mainboard_codes.txt（提交版全量名单）按文件顺序等分成
   N 片，将第 k 片写回该文件 —— build_site.py 的 load_codes() 与
   build_intraday 的名单都只读到本片（分片自己的收盘快照只覆盖本片，
   汇总 job 会以全集重生成，不影响最终产物）。
2. 专区：调用 build_site.load_expansion_universe（与构建完全同源的腾讯
   枚举 + 全量主板排除集）得到专区全集，按 int(code) % N == k 分配本片。
   取模分配是纯函数：各分片独立枚举的结果略有出入也不会造成边界
   错位、重复或整段丢失（某只票只可能属于一片）。本片名单写
   shard_zone_codes.txt（逗号分隔），工作流以 --codes 传入
   build_site.py（走其 forced 通道，与子集验证同一路径）。

枚举总数低于 build_site 的 EXP_MIN_TOTAL（1500）时直接失败退出：
宁可整班构建失败、线上保持上一版，也不用残缺名单发布缩水专区。

用法：python tools/shard_prepare.py --shard 0 --shards 12
"""
from __future__ import annotations

import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

ZONE_CODES_FILE = os.path.join(ROOT, "shard_zone_codes.txt")


def main_slice(codes: list[str], shard: int, shards: int) -> list[str]:
    """按文件顺序等分：前 rem 片各多一只，切片互不相交且并集为全集。"""
    n = len(codes)
    base, rem = divmod(n, shards)
    start = shard * base + min(shard, rem)
    size = base + (1 if shard < rem else 0)
    return codes[start:start + size]


def zone_slice(universe: list[dict], shard: int, shards: int) -> list[str]:
    """按代码数值取模分配（纯函数，与枚举顺序/完整度无关）。"""
    return [u["code"] for u in universe if int(u["code"]) % shards == shard]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shard", type=int, required=True)
    ap.add_argument("--shards", type=int, required=True)
    args = ap.parse_args()
    if not (0 <= args.shard < args.shards):
        raise SystemExit(f"shard {args.shard} 不在 [0, {args.shards}) 内")

    import build_site as bs

    full_codes = bs.load_codes()
    mine_main = main_slice(full_codes, args.shard, args.shards)
    with open(bs.CODES_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(mine_main) + "\n")
    print(f"[shard {args.shard}/{args.shards}] 主板本片 {len(mine_main)} 只"
          f"（全量 {len(full_codes)} 只），已写回 "
          f"{os.path.relpath(bs.CODES_FILE, ROOT)}", flush=True)

    universe = bs.load_expansion_universe(set(full_codes))
    if len(universe) < bs.EXP_MIN_TOTAL:
        raise SystemExit(
            f"专区枚举仅 {len(universe)} 只 < {bs.EXP_MIN_TOTAL}，"
            "疑似抓取异常，整班中止（不发布残缺专区）")
    mine_zone = zone_slice(universe, args.shard, args.shards)
    if not mine_zone:
        raise SystemExit("本片专区名单为空，分配异常，整班中止")
    with open(ZONE_CODES_FILE, "w", encoding="utf-8") as f:
        f.write(",".join(mine_zone))
    from collections import Counter

    cnt = Counter(u["cat"] for u in universe
                  if int(u["code"]) % args.shards == args.shard)
    print(f"[shard {args.shard}/{args.shards}] 专区本片 {len(mine_zone)} 只"
          f"（全集 {len(universe)} 只：创业板 {cnt.get('cyb', 0)} / 科创板 "
          f"{cnt.get('kcb', 0)} / ST {cnt.get('st', 0)}），已写 "
          f"{os.path.relpath(ZONE_CODES_FILE, ROOT)}", flush=True)


if __name__ == "__main__":
    main()
