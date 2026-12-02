"""智能选股：候选池（沪深主板非 ST，按成交额取前 N）→ 逐只综合分析 → 按综合评分排序。

范围锁死：沪市 600/601/603/605、深市 000/001/002/003，排除 ST/*ST、科创、创业、北交。

v2 两点升级：
1. 情绪门槛：入选综合分下限 SCREEN_BASE_MIN=45；当日情绪 phase=退潮 时自动
   提高到 50 并在结果里注明（threshold_note）；过滤后为空则回退取综合分前 3 只
   并标注「未达门槛观察」。
2. pattern-first 模式（screen_patterns）：形态做一等公民——按形态类别分组输出
   （突破型 / 底背离与底部形态 / 旗形整理 / 涨停跟随 / 趋势跟随 / 风险形态 / 其他），
   每只标注命中形态名与形态分；分组来自 patterns.classify_group，底背离并入
   缠论底背驰信号，涨停跟随按当日涨幅≥9.5% 或战法「涨停打板式」命中判定。
"""
from __future__ import annotations

from . import data as data_mod
from .analyze import analyze
from .patterns import PATTERN_GROUPS
from .sentiment import get_sentiment

MAIN_BOARD = (("sh", ("600", "601", "603", "605")), ("sz", ("000", "001", "002", "003")))
SCREEN_BASE_MIN = 45
EBB_MIN = 50  # 退潮期门槛


def is_main_board_non_st(code: str, name: str) -> bool:
    if "ST" in str(name).upper():
        return False
    code = str(code).lower()
    for prefix, heads in MAIN_BOARD:
        if code.startswith(prefix) and code[2:5] in heads:
            return True
    return False


def candidate_pool(top_n: int = 80) -> list[dict]:
    spot = data_mod.spot_snapshot()
    rows = []
    code_col = "代码" if "代码" in spot.columns else spot.columns[0]
    name_col = "名称" if "名称" in spot.columns else spot.columns[1]
    amt_col = "成交额" if "成交额" in spot.columns else None
    for _, r in spot.iterrows():
        code, name = str(r[code_col]).lower(), str(r[name_col])
        if is_main_board_non_st(code, name):
            rows.append({"code": code, "name": name,
                         "amount": float(r[amt_col]) if amt_col else 0.0})
    rows.sort(key=lambda x: -x["amount"])
    return rows[:top_n]


def _row(r: dict, sentiment: dict, floor: int, note: str) -> dict:
    return {
        "code": r["code"], "name": r["name"], "close": r["close"],
        "change_pct": r["change_pct"],
        "pattern_score": r["score"]["pattern_score"],
        "tech_score": r["score"]["tech_score"],
        "theory_score": r["score"]["theory_score"],
        "capital_score": r["score"].get("capital_score"),
        "composite": r["score"]["composite"],
        "lean": r["score"]["lean"], "action_ref": r["score"]["action_ref"],
        "decision_action": (r.get("decision") or {}).get("action"),
        "resonance": r["resonance"]["text"],
        "strategies_hit": r["strategies"]["hits"],
        "support": r["levels"]["support"], "resistance": r["levels"]["resistance"],
        "stop_ref": r["levels"]["stop_ref"], "target_ref": r["levels"]["target_ref"],
        "risk_reward": r["levels"]["risk_reward"],
        "sentiment_phase": sentiment.get("phase"),
        "sentiment_score": sentiment.get("score"),
        "threshold": floor, "threshold_note": note,
    }


def screen(top_n: int = 80, result_n: int = 20, strategy_filter: str | None = None) -> list[dict]:
    sentiment = get_sentiment()
    phase = sentiment.get("phase")
    floor = EBB_MIN if phase == "退潮" else SCREEN_BASE_MIN
    note = (f"情绪{phase}：退潮期门槛由 {SCREEN_BASE_MIN} 提高到 {EBB_MIN}"
            if phase == "退潮" else f"情绪{phase}：常规门槛 {SCREEN_BASE_MIN}")
    pool = candidate_pool(top_n)
    results = []
    for item in pool:
        try:
            r = analyze(item["code"], count=260, with_chan_precision=False)
        except Exception:
            continue
        if strategy_filter and strategy_filter not in r["strategies"]["hits"]:
            continue
        results.append(_row(r, sentiment, floor, note))
    results.sort(key=lambda x: -x["composite"])
    passed = [x for x in results if x["composite"] >= floor]
    if not passed and results:
        passed = results[:3]
        for x in passed:
            x["threshold_note"] = note + "；全池未达门槛，回退前 3 只作未达门槛观察"
    return passed[:result_n]


def screen_patterns(top_n: int = 80, per_group: int = 10) -> dict:
    """形态优先选股：按形态类别分组，每组内按形态分（并列看综合分）排序。"""
    sentiment = get_sentiment()
    pool = candidate_pool(top_n)
    groups: dict[str, list[dict]] = {g: [] for g in PATTERN_GROUPS}
    for item in pool:
        try:
            r = analyze(item["code"], count=260, with_chan_precision=False)
        except Exception:
            continue
        base = {"code": r["code"], "name": r["name"], "close": r["close"],
                "change_pct": r["change_pct"],
                "pattern_score": r["score"]["pattern_score"],
                "composite": r["score"]["composite"],
                "capital_score": r["score"].get("capital_score"),
                "decision_action": (r.get("decision") or {}).get("action")}
        by_group: dict[str, list[str]] = {}
        for h in r["patterns"]["hits"]:
            by_group.setdefault(h.get("group", "其他形态"), []).append(h["name"])
        chan_sig = (r["theories"].get("chan") or {}).get("last_signal", "")
        if "底背驰" in chan_sig:
            by_group.setdefault("底背离与底部形态", []).append("缠论底背驰")
        if r["change_pct"] >= 9.5 or "涨停打板式" in r["strategies"]["hits"]:
            by_group.setdefault("涨停跟随", []).append(
                f"当日涨幅{r['change_pct']:+.1f}%" if r["change_pct"] >= 9.5 else "战法:涨停打板式")
        for g, names in by_group.items():
            row = dict(base)
            row["pattern_names"] = names
            row["group"] = g
            groups.setdefault(g, []).append(row)
    for g in groups:
        groups[g].sort(key=lambda x: (-x["pattern_score"], -x["composite"]))
        groups[g] = groups[g][:per_group]
    return {"mode": "pattern",
            "groups": {g: rows for g, rows in groups.items() if rows},
            "sentiment_phase": sentiment.get("phase"),
            "sentiment_score": sentiment.get("score"),
            "pool": top_n}
