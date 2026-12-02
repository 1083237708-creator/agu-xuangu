"""智能选股：候选池（沪深主板非 ST，按成交额取前 N）→ 逐只综合分析 → 按综合评分排序。

范围锁死：沪市 600/601/603/605、深市 000/001/002/003，排除 ST/*ST、科创、创业、北交。
"""
from __future__ import annotations

from . import data as data_mod
from .analyze import analyze

MAIN_BOARD = (("sh", ("600", "601", "603", "605")), ("sz", ("000", "001", "002", "003")))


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


def screen(top_n: int = 80, result_n: int = 20, strategy_filter: str | None = None) -> list[dict]:
    pool = candidate_pool(top_n)
    results = []
    for item in pool:
        try:
            r = analyze(item["code"], count=260)
        except Exception:
            continue
        if strategy_filter and strategy_filter not in r["strategies"]["hits"]:
            continue
        results.append({
            "code": r["code"], "name": r["name"], "close": r["close"],
            "change_pct": r["change_pct"],
            "pattern_score": r["score"]["pattern_score"],
            "tech_score": r["score"]["tech_score"],
            "theory_score": r["score"]["theory_score"],
            "composite": r["score"]["composite"],
            "lean": r["score"]["lean"], "action_ref": r["score"]["action_ref"],
            "resonance": r["resonance"]["text"],
            "strategies_hit": r["strategies"]["hits"],
            "support": r["levels"]["support"], "resistance": r["levels"]["resistance"],
            "stop_ref": r["levels"]["stop_ref"], "target_ref": r["levels"]["target_ref"],
            "risk_reward": r["levels"]["risk_reward"],
        })
    results.sort(key=lambda x: -x["composite"])
    return results[:result_n]
