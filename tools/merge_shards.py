"""分片汇总（daily-site 拆分并行构建）：把 N 个分片 job 的 site/ 产物
合并成完整站点。分片各自跑 stock 的 tools/build_site.py（主板/专区只含
本片股票），凡依赖全集的产物都在这里重算或合并，口径与单机版一致：

  - data/<code>.json、data/x/<code>.json：各片股票集互不相交，直接合并
    （顺带一遍读取聚合策略回放统计与公告/新闻/龙虎榜/精算计数）；
  - categories.json / boards.json / strategies.json：从合并后的搜索条目
    + 个股 ss 字段重聚合。榜单定义（SIG_DEFS / FM_DEFS / STRAT_META /
    榜单标题与口径注记）与 build_site.py main() 内定义逐字一致——
    ⚠️ 改 build_site 的榜单口径时必须同步改这里；
  - index.json / xindex.json：由合并条目重组（top100、trade_date 取众数、
    stats 汇总，字段集与单机版相同）；
  - lhb.json：以全量主板名单重新拉整版榜（mb 标记口径才正确；个股 lhb
    段已由各分片写回个股 JSON，不受影响）；
  - intraday.json / xintraday.json：以合并后的站点为基底、走
    build_intraday 同一通道重生成收盘快照（失败时同一派生兜底）；
  - allmarket_codes.json：重新枚举（新浪全市场快照优先，兜底口径与
    build_site 一致）；
  - market.json / indices.json / sector_signals.json / idxdata/ /
    etf.json / etfdata/ / index.html / refdata.json 等与股票集无关的
    产物：各分片相同，取 0 号分片（generated_at 统一改写为汇总时刻）；
  - tf/：个股只属一个分片、覆盖集互不相交，直接并集。

用法：python tools/merge_shards.py --shards-dir _shards --out site \
        --shards 12
分片目录约定：<shards-dir>/site-shard-<k>/ 为第 k 片的 site/ 内容。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from collections import Counter
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

# 汇总环节自己重算/重写的文件（不从 0 号分片拷贝）
RECOMPUTED_FILES = {
    "index.json", "xindex.json", "lhb.json", "categories.json",
    "boards.json", "strategies.json", "intraday.json", "xintraday.json",
    "allmarket_codes.json",
}
# 拷贝后把顶层 generated_at 统一为汇总时刻的文件
PATCH_TS_FILES = {"market.json", "indices.json", "sector_signals.json",
                  "refdata.json"}

# —— 与 build_site.py main() 逐字一致的榜单定义（改一处必须同步另一处） ——
SIG_DEFS = [
    ("td_buy", "神奇九转买入", "神奇九转（TD 序列）买入结构完成"),
    ("macd_cross", "MACD 金叉", "DIF 今日上穿 DEA"),
    ("boll_break", "布林带上轨突破", "收盘今日上穿布林上轨（20,2）"),
    ("rsi_rebound", "RSI 超卖反弹", "RSI(14) 昨日 <30、今日拐头向上"),
    ("kdj_cross", "KDJ 金叉", "K 今日上穿 D 且 K<50"),
    ("vol_break60", "放量突破 MA60", "收盘上穿 MA60 且量比 ≥1.5"),
]
FM_DEFS = [
    ("break60", "放量突破60日线", "收盘上穿 MA60，量比 ≥1.8"),
    ("pullback20", "缩量回踩20日线不破",
     "近 3 日回踩 MA20（低点在均线 -1.5%~+2% 内）不破、今日成交量 ≤0.7×5 日均量、MA20 上行且收盘在 MA60 上方"),
    ("macd_zero_cross", "MACD零轴上金叉", "DIF、DEA 均 >0 且 DIF 今日上穿 DEA"),
    ("sanxian", "三线开花",
     "MA120 与 MA250 粘合（差 <3%），MA20 位于两者上方且上行，收盘站上 MA20"),
    ("nianhe", "均线粘合放量突破",
     "昨日 MA5/10/20/60 最大价差 <4%，今日收盘站上四线且量比 ≥1.5"),
]
STRAT_META = {
    "趋势突破式": ("趋势", "收盘价创近 60 日新高、成交量放大到平时的 1.5 倍以上——突破平台往上冲的第一天。"),
    "量价异动式": ("量价", "先悄悄缩量横盘很久，突然放出 2 倍以上的量大涨 3% 以上——资金开始动手。"),
    "超跌反弹式": ("反转", "连跌到神奇九转买入结构完成（跌过头了）、当天不再创新低——超跌后容易反弹。"),
    "趋势确认式": ("趋势", "股价站上 34 日均线、均线还在往上走，MACD 或短均线至少一个配合多头——趋势确认。"),
    "涨停打板式": ("强势", "当天涨停（涨幅 9.5% 以上）、放量、且位置不在近 120 日的高位区——强势打板。"),
    "横盘突破式": ("趋势", "横盘平台窄幅震荡（振幅 15% 内）后收盘突破平台上沿、放量 1.5 倍——蓄势突破。"),
    "空中加油式": ("量价", "前面已涨过一段（15% 以上），回踩 10 天不破 20 日线、缩量，今天重新放量上涨——中继加油。"),
    "圆弧底式": ("反转", "走势走出圆弧底形态——慢慢跌不动了、开始磨底回升。"),
    "缺口战法式": ("强势", "向上跳空缺口不回补、缺口上方站稳——强势缺口跟随。"),
    "均线粘合放量突破式": ("趋势", "5/10/20/60 日均线粘在一起（差 <4%）后，收盘一举站上四线并放量——粘合突破。"),
    "MACD零轴上金叉式": ("技术", "MACD 的 DIF、DEA 都在零轴上方（强势区）时 DIF 上穿 DEA 金叉。"),
    "缩量回踩20日线式": ("量价", "上升趋势里缩量回踩 20 日线不破（量缩到 5 日均量的 0.7 倍内）——回踩低吸点。"),
    "三线开花式": ("趋势", "120 日与 250 日均线粘合，20 日线从上方张口上行——三线开花。"),
    "放量突破60日线式": ("趋势", "收盘上穿 60 日线（牛熊线）且放量 1.8 倍以上。"),
    "老鸭头式": ("形态", "均线走出老鸭头形状：冲高、回踩不破 60 日线、再重新金叉放量——二次起飞。"),
    "单阳不破式": ("形态", "一根大阳线后，几根 K 线横盘不跌破这根阳线的低点——强势整理。"),
    "多方炮式": ("形态", "两根阳线夹一根阴线（阳-阴-阳）——多方炮看涨组合。"),
    "平台突破式": ("趋势", "平台箱体整理后放量突破箱体上沿。"),
    "黄金坑式": ("反转", "急跌砸出一个坑后快速收回、量能萎缩到地量——黄金坑。"),
    "海底捞月式": ("反转", "长期均线走平后，短均线下穿再上穿形成捞月形态——底部转强。"),
    "仙人指路式": ("形态", "冲高留长上影线试盘，次日不跌反涨——主力试盘后的指路。"),
    "金蜘蛛式": ("形态", "5/10/20 日均线在同一点附近先后金叉、向上发散——金蜘蛛。"),
}
NEW13 = {"均线粘合放量突破式", "MACD零轴上金叉式", "缩量回踩20日线式",
         "三线开花式", "放量突破60日线式", "老鸭头式", "单阳不破式",
         "多方炮式", "平台突破式", "黄金坑式", "海底捞月式",
         "仙人指路式", "金蜘蛛式"}


def _load(p: str):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def _dump(obj, p: str) -> None:
    with open(p, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shards-dir", required=True)
    ap.add_argument("--out", default=os.path.join(ROOT, "site"))
    ap.add_argument("--shards", type=int, required=True)
    args = ap.parse_args()
    t0 = time.time()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")

    shard_dirs = [os.path.join(args.shards_dir, f"site-shard-{k}")
                  for k in range(args.shards)]
    for k, sd in enumerate(shard_dirs):
        if not os.path.isfile(os.path.join(sd, "index.json")):
            raise SystemExit(f"分片 {k} 缺 index.json（{sd}），汇总中止")

    import build_site as bs  # 常量与昨日对比函数与单机版同源

    out = args.out
    data_dir = os.path.join(out, "data")
    x_dir = os.path.join(data_dir, "x")
    os.makedirs(x_dir, exist_ok=True)

    # —— 1) 合并个股文件 + 收集搜索条目 + 聚合计数 ——
    search_idx: list[dict] = []
    x_idx: list[dict] = []
    shard_indexes: list[dict] = []
    shard_xindexes: list[dict | None] = []
    strat_stats: dict = {}
    ann_stocks = news_stocks = lhb_stocks = chan_ok = x_chan_ok = 0
    x_chan_seen = False
    seen_main: dict[str, int] = {}
    seen_x: dict[str, int] = {}

    def _inspect(rec: dict, is_x: bool) -> None:
        nonlocal ann_stocks, news_stocks, lhb_stocks, chan_ok, x_chan_ok
        nonlocal x_chan_seen
        for _sr in rec.get("ss") or []:
            _st = strat_stats.setdefault(
                _sr.get("name"), {"w5": [], "w20": [], "trig": 0})
            _st["trig"] += int(_sr.get("triggers") or 0)
            if (_sr.get("triggers") or 0) >= 5:
                if _sr.get("win5") is not None:
                    _st["w5"].append(float(_sr["win5"]))
                if _sr.get("win20") is not None:
                    _st["w20"].append(float(_sr["win20"]))
        if rec.get("announcements"):
            ann_stocks += 1
        if rec.get("news"):
            news_stocks += 1
        if (rec.get("lhb") or {}).get("records"):
            lhb_stocks += 1
        cp = rec.get("chan_precision")
        if is_x:
            if cp is not None:
                x_chan_seen = True
                if cp.get("available"):
                    x_chan_ok += 1
        elif cp and cp.get("available"):
            chan_ok += 1

    for k, sd in enumerate(shard_dirs):
        idx = _load(os.path.join(sd, "index.json"))
        shard_indexes.append(idx)
        search_idx.extend(idx.get("search", []))
        xi = None
        xi_path = os.path.join(sd, "xindex.json")
        if os.path.isfile(xi_path):
            xi = _load(xi_path)
            x_idx.extend(xi.get("search", []))
        else:
            print(f"[warn] 分片 {k} 无 xindex.json，专区按空处理", flush=True)
        shard_xindexes.append(xi)
        sd_data = os.path.join(sd, "data")
        for fn in sorted(os.listdir(sd_data)):
            if not fn.endswith(".json"):
                continue
            code = fn[:-5]
            if code in seen_main:
                print(f"[warn] 主板 {code} 在分片 {seen_main[code]} 与 {k} "
                      "重复，后者覆盖", flush=True)
            seen_main[code] = k
            src = os.path.join(sd_data, fn)
            _inspect(_load(src), is_x=False)
            shutil.copyfile(src, os.path.join(data_dir, fn))
        sd_x = os.path.join(sd_data, "x")
        if os.path.isdir(sd_x):
            for fn in sorted(os.listdir(sd_x)):
                if not fn.endswith(".json"):
                    continue
                code = fn[:-5]
                if code in seen_x:
                    print(f"[warn] 专区 {code} 在分片 {seen_x[code]} 与 {k} "
                          "重复，后者覆盖", flush=True)
                seen_x[code] = k
                src = os.path.join(sd_x, fn)
                _inspect(_load(src), is_x=True)
                shutil.copyfile(src, os.path.join(x_dir, fn))
    print(f"[info] 个股合并完成：主板 {len(seen_main)} 只 / 专区 "
          f"{len(seen_x)} 只，搜索条目 {len(search_idx)} / {len(x_idx)}",
          flush=True)

    by_score = sorted(search_idx, key=lambda x: -x["sc"])

    # —— 2) 分类榜单 / 单项榜 / 策略库（与 build_site 同口径重聚合） ——
    from app.patterns import PATTERN_GROUPS
    from app.strategies import STRATEGIES as _STRATS

    categories: list[dict] = []

    def _board(key: str, title: str, note: str, codes: list[str]) -> None:
        categories.append({"key": key, "title": title, "note": note,
                           "count": len(codes), "codes": codes[:300]})

    for g in PATTERN_GROUPS:
        _board(f"pat:{g}", f"形态 · {g}", "",
               [e["c"] for e in by_score if g in e.get("pg", [])])
    for key, title, note in SIG_DEFS:
        _board(f"sig:{key}", f"信号 · {title}", note,
               [e["c"] for e in by_score if key in e.get("sg", [])])
    for tname in sorted({t for e in search_idx for t in e.get("tc", [])}):
        _board(f"tac:{tname}", f"战法 · {tname}", "日线近似识别",
               [e["c"] for e in by_score if tname in e.get("tc", [])])
    for key, title, note in FM_DEFS:
        _board(f"fm:{key}", f"公式 · {title}", note,
               [e["c"] for e in by_score if key in e.get("fm", [])])
    for sname, _fn in _STRATS:
        if sname in NEW13:
            continue
        _board(f"strat:{sname}", f"战法 · {sname}", "命名战法当日命中",
               [e["c"] for e in by_score if sname in e.get("st", [])])
    _dump({"generated_at": now_str, "boards": categories},
          os.path.join(out, "categories.json"))
    print(f"[info] categories.json：{len(categories)} 个榜单", flush=True)

    def _top20(key: str, valkey: str) -> list[dict]:
        rows = [e for e in search_idx if e.get(valkey) is not None]
        rows.sort(key=lambda e: -e[valkey])
        return [{"c": e["c"], "v": e[valkey],
                 **({"d": e["csd"]} if key == "capital" else {})}
                for e in rows[:20]]

    boards = {
        "generated_at": now_str,
        "boards": {
            "capital": {"title": "资金榜 · 超大单 3 日净流入",
                        "note": "新浪 MoneyFlow 超大单口径，3 日净额（亿元）；"
                                "日期为各股资金流最新日期",
                        "rows": _top20("capital", "cap3")},
            "turnover": {"title": "换手榜 · 收盘换手率",
                         "note": "收盘换手率（%）：腾讯快照口径，缺失时以当日成交量/流通股本自算兜底；盘中口径见盘中页换手榜",
                         "rows": _top20("turnover", "turn")},
            "pattern": {"title": "形态榜 · 形态分",
                        "note": "引擎形态分（K线/均线/底部形态综合）",
                        "rows": _top20("pattern", "scp")},
            "tech": {"title": "技术榜 · 技术分",
                     "note": "引擎技术分（63 项指标状态加权）",
                     "rows": _top20("tech", "sct")},
        },
    }
    _dump(boards, os.path.join(out, "boards.json"))
    print("[info] boards.json 已生成", flush=True)

    import statistics as _stats

    strat_lib = []
    for _sname, _fn in _STRATS:
        _fam, _plain = STRAT_META.get(_sname, ("其他", ""))
        _hits = [e["c"] for e in by_score if _sname in e.get("st", [])]
        _agg = strat_stats.get(_sname, {"w5": [], "w20": [], "trig": 0})
        _sample = len(_agg["w5"])
        strat_lib.append({
            "name": _sname, "family": _fam, "plain": _plain,
            "hits": len(_hits), "codes": _hits[:300],
            "win5_med": round(_stats.median(_agg["w5"]), 1) if _sample >= 10 else None,
            "win20_med": round(_stats.median(_agg["w20"]), 1) if _sample >= 10 else None,
            "sample_stocks": _sample, "triggers_total": _agg["trig"],
        })
    strategies_doc = {
        "generated_at": now_str,
        "composite_card": {
            "title": "多维共振综合评分（本站综合分构成）",
            "plain": ("一只股票的综合分由四块加权：形态（K 线与均线形态）"
                      "25%、技术（63 项指标状态）30%、理论（缠论/江恩/道氏/"
                      "波浪四论方向）30%、资金（新浪超大单口径）15%；资金"
                      "数据缺失时改为形态 30% / 技术 35% / 理论 35%。"
                      "另有两条修正：命中战法 ≥2 式加 3 分；近 5 日跌幅 "
                      "≥12% 触发风控、综合分封顶 52。15 个来源的方向投票"
                      "构成共振（多/空/中性计数在个股页公示）。"),
        },
        "strategies": strat_lib,
        "note": ("今日命中 = 当日收盘满足该式入场条件的股票数（全市场主板"
                 "非 ST）；历史胜率 = 触发 ≥5 次的股票各自回放 5/20 日"
                 "胜率的中位数，样本股 <10 只时显示「胜率统计中（样本"
                 "不足）」。回放出场口径：收盘连续 2 日跌破 MA20 或持有"
                 "满 20 个交易日（统一口径，见个股页策略信号）。"),
    }
    _dump(strategies_doc, os.path.join(out, "strategies.json"))
    print(f"[info] strategies.json：{len(strat_lib)} 式", flush=True)

    # —— 3) 与股票集无关的产物：取 0 号分片 ——
    sd0 = shard_dirs[0]
    for name in sorted(os.listdir(sd0)):
        if name in RECOMPUTED_FILES or name in ("data", "tf"):
            continue
        src = os.path.join(sd0, name)
        dst = os.path.join(out, name)
        if os.path.isdir(src):
            shutil.copytree(src, dst, dirs_exist_ok=True)
        else:
            shutil.copyfile(src, dst)
    for name in PATCH_TS_FILES:
        p = os.path.join(out, name)
        if os.path.isfile(p):
            try:
                doc = _load(p)
                if isinstance(doc, dict) and "generated_at" in doc:
                    doc["generated_at"] = now_str
                    _dump(doc, p)
            except Exception:  # noqa: BLE001
                pass
    print("[info] 0 号分片的市场级/ETF/模板产物已拷贝", flush=True)

    # —— 4) tf 并集合并 + 分片 stats 汇总素材 ——
    tf_dir = os.path.join(out, "tf")
    os.makedirs(tf_dir, exist_ok=True)
    tf_files = 0
    for sd in shard_dirs:
        sd_tf = os.path.join(sd, "tf")
        if not os.path.isdir(sd_tf):
            continue
        for fn in os.listdir(sd_tf):
            if fn.endswith(".json"):
                shutil.copyfile(os.path.join(sd_tf, fn),
                                os.path.join(tf_dir, fn))
                tf_files += 1
    print(f"[info] tf 并集：{tf_files} 个文件", flush=True)

    def _stat_sum(key: str):
        return sum((ix.get("stats") or {}).get(key) or 0
                   for ix in shard_indexes)

    tf_tiers: dict[str, int] = {}
    for ix in shard_indexes:
        for k, v in ((ix.get("stats") or {}).get("tf_tiers") or {}).items():
            tf_tiers[k] = tf_tiers.get(k, 0) + int(v or 0)

    # —— 5) 龙虎榜整版：全量主板名单重拉（mb 标记口径） ——
    lhb_board_date = ""
    try:
        from app.lhb import fetch_market_board

        board = fetch_market_board({e["c"] for e in search_idx},
                                   seat_cache={})
        board["generated_at"] = now_str
        _dump(board, os.path.join(out, "lhb.json"))
        lhb_board_date = board.get("date", "")
        print(f"[info] lhb.json 整版榜单重拉：日期 {lhb_board_date}，"
              f"{board.get('count', 0)} 只，"
              f"source_ok={board.get('source_ok')}", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"[warn] 龙虎榜整版重拉异常：{str(e)[:120]}", flush=True)
        _dump({"date": "", "source_ok": False, "stocks": [], "count": 0,
               "note": f"汇总环节龙虎榜拉取失败：{str(e)[:80]}",
               "source": "东方财富数据中心 datacenter-web"
                         "（RPT_DAILYBILLBOARD_DETAILSNEW + 买卖席位明细）",
               "generated_at": now_str},
              os.path.join(out, "lhb.json"))
        lhb_board_date = (shard_indexes[0].get("stats") or {}).get(
            "lhb_board_date", "")

    # —— 5b) 国家队三模块 national.json（2026-12-09 用户批准自建）：
    #    ETF 日频动向 + 中信期货席位 + 国家队个股季度持仓；构建与兜底
    #    规则在 tools/build_national_team.py（失败沿用线上上一版）。 ——
    try:
        import build_national_team as bnt

        bnt.build(out)
    except Exception as e:  # noqa: BLE001
        print(f"[warn] 国家队模块构建异常（不中断）：{str(e)[:120]}",
              flush=True)

    # —— 6) 全市场代码表（与 build_site 同口径重枚举） ——
    try:
        _am_syms = None
        _am_src = ""
        try:
            import akshare as _ak_am

            _spot = _ak_am.stock_zh_a_spot_sina()
            if _spot is not None and len(_spot) >= 4500:
                _am_syms = sorted(set(_spot["代码"].astype(str)))
                _am_src = "新浪全市场快照枚举（含北交所）"
        except Exception:  # noqa: BLE001
            _am_syms = None
        if not _am_syms:
            _am_syms = sorted({e["s"] for e in search_idx}
                              | {e["s"] for e in x_idx})
            _am_src = "本站主板+专区名单（新浪枚举失败兜底，缺北交所）"
        _dump({"generated_at": now_str, "count": len(_am_syms),
               "symbols": _am_syms, "source": _am_src},
              os.path.join(out, "allmarket_codes.json"))
        print(f"[info] allmarket_codes.json：{len(_am_syms)} 只"
              f"（{_am_src}）", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"[warn] 全市场代码表失败（不中断）：{str(e)[:100]}",
              flush=True)

    # —— 7) xindex.json + index.json 重组 ——
    indices = shard_indexes[0].get("indices", [])
    top100 = [e["s"] for e in by_score[:100]]
    date_counts = Counter(e.get("d") for e in search_idx if e.get("d"))
    trade_date = date_counts.most_common(1)[0][0] if date_counts else ""
    fresh_counts = Counter(e.get("fr") for e in search_idx)

    x_by_score = sorted(x_idx, key=lambda e: -e["sc"])
    x_date_counts = Counter(e.get("d") for e in x_idx if e.get("d"))
    x_counts_ok = {k: sum(1 for e in x_idx if e["bd"] == k)
                   for k in bs.EXP_LABELS}
    x_failed = [c for xi in shard_xindexes if xi
                for c in xi.get("failed", [])]
    x_skip_nd = [c for xi in shard_xindexes if xi
                 for c in xi.get("skipped_no_data", [])]
    x_skip_sh = [c for xi in shard_xindexes if xi
                 for c in xi.get("skipped_short_history", [])]
    x_elapsed = round(max(((xi or {}).get("elapsed_s") or 0)
                          for xi in shard_xindexes), 1)
    x_note = next((xi.get("note") for xi in shard_xindexes if xi), "")
    xindex = {
        "generated_at": now_str,
        "trade_date": (x_date_counts.most_common(1)[0][0]
                       if x_date_counts else ""),
        "total": len(x_idx) + len(x_failed) + len(x_skip_nd)
                 + len(x_skip_sh),
        "ok": len(x_idx),
        "failed": x_failed,
        "skipped_no_data": x_skip_nd,
        "skipped_short_history": x_skip_sh,
        "counts": x_counts_ok,
        "elapsed_s": x_elapsed,
        "top50": [e["s"] for e in x_by_score[:50]],
        "boards": {k: [e["s"] for e in x_by_score if e["bd"] == k][:50]
                   for k in bs.EXP_LABELS},
        "search": sorted(x_idx, key=lambda e: e["c"]),
        "note": x_note,
    }
    if x_idx or x_failed or x_skip_nd or x_skip_sh:
        _dump(xindex, os.path.join(out, "xindex.json"))
        print(f"[info] xindex.json：专区 {len(x_idx)} 只", flush=True)

    elapsed = round(max(((ix.get("stats") or {}).get("elapsed_s") or 0)
                        for ix in shard_indexes) + (time.time() - t0), 1)
    total_main = int(_stat_sum("total"))
    stats = {
        "total": total_main,
        "ok": len(search_idx),
        "failed": [c for ix in shard_indexes
                   for c in (ix.get("stats") or {}).get("failed", [])],
        "skipped_no_data": [c for ix in shard_indexes
                            for c in (ix.get("stats") or {}).get(
                                "skipped_no_data", [])],
        "skipped_short_history": [c for ix in shard_indexes
                                  for c in (ix.get("stats") or {}).get(
                                      "skipped_short_history", [])],
        "elapsed_s": elapsed,
        "per_stock_s": round(elapsed / max(total_main, 1), 3),
        "announcements_source_ok": any(
            (ix.get("stats") or {}).get("announcements_source_ok")
            for ix in shard_indexes),
        "announcements_stocks": ann_stocks,
        "news_top_n": bs.NEWS_TOP_N,
        "news_stocks": news_stocks,
        "news_elapsed_s": round(float(_stat_sum("news_elapsed_s")), 1),
        "chan_precision_stocks": chan_ok,
        "fresh_ok": fresh_counts.get("ok", 0),
        "fresh_live": fresh_counts.get("live", 0),
        "fresh_stale": fresh_counts.get("stale", 0),
        "lhb_source_ok": any((ix.get("stats") or {}).get("lhb_source_ok")
                             for ix in shard_indexes),
        "lhb_stocks": lhb_stocks,
        "lhb_board_date": lhb_board_date,
        "categories": len(categories),
    }
    if x_chan_seen:
        stats["chan_precision_x_stocks"] = x_chan_ok
    if any("tf_stocks" in (ix.get("stats") or {}) for ix in shard_indexes):
        stats["tf_stocks"] = int(_stat_sum("tf_stocks"))
        stats["tf_tiers"] = tf_tiers
    if any("tf_x_stocks" in (ix.get("stats") or {})
           for ix in shard_indexes):
        stats["tf_x_stocks"] = int(_stat_sum("tf_x_stocks"))
    _ref = (shard_indexes[0].get("stats") or {}).get("refdata")
    if _ref:
        stats["refdata"] = _ref

    index = {
        "generated_at": now_str,
        "trade_date": trade_date,
        "indices": indices,
        "top100": top100,
        "search": sorted(search_idx, key=lambda x: x["c"]),
        "stats": stats,
    }
    if x_idx or x_failed or x_skip_nd or x_skip_sh:
        index["expansion"] = {
            "ok": len(x_idx), "failed": len(x_failed),
            "skipped": len(x_skip_nd) + len(x_skip_sh),
            "counts": x_counts_ok, "trade_date": xindex["trade_date"],
            "elapsed_s": x_elapsed}
    try:
        name_of = {e["s"]: e["n"] for e in search_idx}
        index["changes"] = bs._changes_vs_baseline(top100, categories,
                                                   name_of)
        _ch = index["changes"]
        print(f"[info] 昨日对比：基线 {_ch.get('baseline_date')}", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"[warn] 昨日对比异常（不中断）：{str(e)[:100]}", flush=True)
        index["changes"] = {"baseline_date": None, "note": "暂无昨日基线"}
    _dump(index, os.path.join(out, "index.json"))
    print(f"[info] index.json：主板 {len(search_idx)} 只，"
          f"trade_date {trade_date}", flush=True)

    # —— 8) 收盘快照（以合并站点为基底重生成，与 build_site 尾段同通道） ——
    try:
        import build_intraday as bi

        snap = bi.build_snapshot(out_dir=out)
        snap["mode"] = "close"
        bi.write_snapshot(snap, os.path.join(out, "intraday.json"))
        print("[info] intraday.json 收盘快照已生成（实时行情口径）",
              flush=True)
        if x_idx:
            try:
                zentries = [{"c": e["c"], "s": e["s"], "bd": e["bd"]}
                            for e in x_idx]
                zsnap = bi.build_zone_snapshot(zentries)
                zsnap["mode"] = "close"
                bi.write_snapshot(zsnap,
                                  os.path.join(out, "xintraday.json"))
                print("[info] xintraday.json 专区收盘快照已生成"
                      "（实时行情口径）", flush=True)
            except Exception as e:  # noqa: BLE001
                print(f"[warn] 专区收盘快照失败（不中断）：{str(e)[:100]}",
                      flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"[warn] intraday 收盘快照拉行情失败，改用 index 数据派生："
              f"{str(e)[:100]}", flush=True)
        rows = [{
            "c": x["c"], "s": x["s"], "n": x["n"], "p": x["p"],
            "pct": x["chg"],
            "amount": int(x["p"] * x["vol"] * 100) if x.get("vol") else None,
            "turnover": None,
        } for x in search_idx]
        by_pct = sorted(rows, key=lambda r: -(r["pct"] or 0))
        snap = {
            "generated_at": now_str, "mode": "close",
            "indices": [{"code": i["code"], "name": i["name"],
                         "close": i["close"], "chg": i["chg"]}
                        for i in indices],
            "breadth": {"total": len(rows),
                        "up": sum(1 for r in rows if (r["pct"] or 0) > 0),
                        "down": sum(1 for r in rows if (r["pct"] or 0) < 0),
                        "flat": sum(1 for r in rows if (r["pct"] or 0) == 0),
                        "caliber": "本站覆盖（主板非ST，index 派生口径）",
                        "source": "日构建 index 数据派生（实时行情未取到时的兜底）"},
            "limit_caliber": ("主板非ST口径：涨跌幅 ±9.7% 近似判定"
                              "（index 派生）；全市场口径见盘中快照通道"),
            "limit_up": sum(1 for r in rows if (r["pct"] or 0) >= 9.7),
            "limit_down": sum(1 for r in rows if (r["pct"] or 0) <= -9.7),
            "top_gainers": by_pct[:20], "top_losers": by_pct[-20:][::-1],
            "top_amount": sorted((r for r in rows if r["amount"]),
                                 key=lambda r: -r["amount"])[:20],
            "top_turnover": [],
            "sentiment": None, "news": [], "news_jin10": [],
            "sector_funds": [], "seal_top": [], "seal_book": {},
            "order_alerts": [],
            "order_book_note": "派生口径快照无五档盘口数据，封单榜以盘中快照为准",
        }
        _dump(snap, os.path.join(out, "intraday.json"))
        print("[info] intraday.json 收盘快照已生成（index 派生口径）",
              flush=True)
        if x_idx:
            try:
                import build_intraday as bi

                zrows = [{
                    "c": x["c"], "s": x["s"], "n": x["n"], "p": x["p"],
                    "pct": x["chg"],
                    "amount": (int(x["p"] * x["vol"] * 100)
                               if x.get("vol") else None),
                    "turnover": x.get("turn"), "bd": x["bd"],
                } for x in x_idx]
                zsnap = bi.assemble_zone_snapshot(zrows, {}, [], [],
                                                  mode="close")
                _dump(zsnap, os.path.join(out, "xintraday.json"))
                print("[info] xintraday.json 专区收盘快照已生成"
                      "（index 派生口径）", flush=True)
            except Exception as e2:  # noqa: BLE001
                print(f"[warn] 专区派生快照失败（不中断）：{str(e2)[:100]}",
                      flush=True)

    print(f"[done] 汇总完成：主板 {len(search_idx)} 只 + 专区 "
          f"{len(x_idx)} 只，汇总耗时 {time.time() - t0:.0f}s → {out}",
          flush=True)


if __name__ == "__main__":
    main()
