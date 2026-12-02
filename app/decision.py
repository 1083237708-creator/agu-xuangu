"""量化实战决策层（v2 新增）：个股分析 + 情绪 + 资金 → 结构化决策。

输出：动作（买入/加仓/持有/减仓/回避）、触发条件、参考仓位档位（轻/中/重）、
止损位。全部为规则化量化输出，属工具信号而非投资建议（口径说明见此注释；
仓位档位只表示规则强度分档，不构成仓位建议）。

规则表（按顺序执行，后步只能收紧不能放松）：
1. 基础动作（综合分 composite）：
   ≥70 买入 ｜ 62-70 买入 ｜ 55-62 持有 ｜ 45-55 持有（弱） ｜ 38-45 减仓 ｜ <38 回避
   注：≥70 且已持有语境无区别，本工具无持仓输入，强势统一输出「买入」
   （报告/页面语境中持仓者可读作加仓，action_note 会注明）。
2. 风险封顶：score.risk_note 非空（5日暴跌封顶触发）→ 动作上限为减仓；
   且 composite<45 → 回避。
3. 资金修正：资金方向=-1 且动作为买入 → 降为持有（资金背离，不追）；
   资金方向=-1 且动作为持有（弱） → 降为减仓；资金分缺失不修正、只标注。
4. 情绪修正：退潮 → 整体降一档（买入→持有→减仓→回避）；
   分歧 → 买入降为持有；冰点 → 买入降为持有（composite≥75 极值除外）；
   高潮 → 动作不变，但仓位档封顶「中」并标注不追高。
仓位档：买入且 composite≥72 且资金分≥60 → 重；买入其余/持有且 composite≥60 → 中；
持有其余 → 轻；减仓 → 降至轻；回避 → 无。分歧/高潮封顶中，退潮封顶轻。
触发条件：买入 = 站稳压力位（levels.resistance）且量比>1.5（已站上则改为
回踩支撑不破）；持有 = 守支撑、破位转减仓、放量站稳压力升级买入；
减仓/回避 = 反弹至压力减仓、跌破止损离场。
止损位：levels.stop_ref（关键支撑下方 2%）与 现价-2×ATR14 取较高者
（更贴近现价者先触发），两个口径都输出备查。
"""
from __future__ import annotations

import re

_ORDER = ["回避", "减仓", "持有", "买入"]


def _downgrade(action: str, steps: int = 1) -> str:
    i = _ORDER.index(action)
    return _ORDER[max(0, i - steps)]


def _atr_from_indicators(indicators: dict) -> float | None:
    for it in (indicators or {}).get("list", []):
        if it.get("name") == "ATR":
            m = re.search(r"ATR\s+([\d.]+)", it.get("text", ""))
            if m:
                return float(m.group(1))
    return None


def _plan(action: str, price: float, trigger_price, stop_price,
          resistance, tier: str) -> dict:
    """交易计划（v4 新增，对齐群友截图格式）：方向/入场参考/止损/目标1/目标2/金字塔仓位。

    目标位口径：目标1 = 触发价上方最近压力位；目标2 = 目标1 上方按
    (目标1−入场) 等距延伸；压力位不高于入场价时目标1/2 按入场价
    +8%/+15% 兜底（targets_basis 写明）。金字塔仓位按仓位档给分批结构。
    """
    direction = {"买入": "做多", "持有": "持有观望", "减仓": "减仓",
                 "回避": "回避（不入场）"}.get(action, "观望")
    entry = trigger_price if trigger_price else price
    if resistance and entry and resistance > entry:
        t1 = resistance
        t2 = round(t1 + (t1 - entry), 2)
        t_basis = "目标1=最近压力位；目标2=等距延伸"
    elif entry:
        t1, t2 = round(entry * 1.08, 2), round(entry * 1.15, 2)
        t_basis = "无高于入场价的压力位，目标1/2 按入场价 +8%/+15% 兜底"
    else:
        t1 = t2 = None
        t_basis = "价格缺失，目标位未生成"
    pyramid = {
        "重": "金字塔：首笔 50% → 回踩确认加 30% → 突破目标1 后加 20%",
        "中": "金字塔：首笔 40% → 回踩确认加 30% → 站稳目标1 后加 30%",
        "轻": "金字塔：首笔 30% → 确认信号后加 30%（不追高补仓）",
        "轻（降至）": "只减不加：反弹分批减仓，不执行金字塔加仓",
        "无": "不建仓；出现触发条件再按轻仓金字塔执行",
    }.get(tier, "金字塔分批，首笔不超过计划仓位一半")
    return {"direction": direction, "entry": entry,
            "entry_basis": "触发价" if trigger_price else "现价",
            "stop_loss": stop_price, "target1": t1, "target2": t2,
            "targets_basis": t_basis, "pyramid": pyramid, "tier": tier}


def decide(r: dict) -> dict:
    """r = analyze() 的完整结果（含 score/capital/sentiment/levels）。"""
    sc = r.get("score", {}) or {}
    comp = sc.get("composite", 0)
    res = r.get("resonance", {}) or {}
    cap = r.get("capital", {}) or {}
    cap_score, cap_dir = cap.get("score"), cap.get("dir")
    phase = (r.get("sentiment", {}) or {}).get("phase")
    levels = r.get("levels", {}) or {}
    price = r.get("close") or 0
    sup = (levels.get("support") or {}).get("price")
    res_p = (levels.get("resistance") or {}).get("price")
    stop_ref = levels.get("stop_ref")
    ev: list[str] = []
    flags: list[str] = []

    # 1. 基础动作
    if comp >= 62:
        action = "买入"
    elif comp >= 55:
        action = "持有"
    elif comp >= 45:
        action = "持有"
        flags.append("综合分处于弱持有区（45-55）")
    elif comp >= 38:
        action = "减仓"
    else:
        action = "回避"
    ev.append(f"综合分 {comp}（共振 多{res.get('bull', 0)}/空{res.get('bear', 0)}/中{res.get('neutral', 0)}）"
              f"→ 基础动作 {action}")

    # 2. 风险封顶
    if sc.get("risk_note"):
        flags.append(f"风险提示：{sc['risk_note']}")
        if _ORDER.index(action) > _ORDER.index("减仓"):
            action = "减仓"
            ev.append("暴跌风险封顶触发：动作上限收紧为减仓")
        if comp < 45:
            action = "回避"

    # 3. 资金修正
    if cap_dir == -1 and action == "买入":
        action = "持有"
        flags.append(f"资金背离：资金分 {cap_score} 偏空，买入降级为持有等确认")
        ev.append("资金修正：买入 → 持有")
    elif cap_dir == -1 and action == "持有" and comp < 55:
        action = "减仓"
        ev.append("资金修正：弱持有 + 资金偏空 → 减仓")
    if cap_score is None:
        flags.append("资金数据缺失：资金修正未启用")

    # 4. 情绪修正
    if phase == "退潮":
        new = _downgrade(action)
        if new != action:
            ev.append(f"情绪修正：退潮期整体降一档 {action} → {new}")
            action = new
        flags.append("市场情绪退潮：防守优先")
    elif phase == "分歧" and action == "买入":
        action = "持有"
        ev.append("情绪修正：分歧期买入 → 持有（等分歧确认）")
    elif phase == "冰点" and action == "买入" and comp < 75:
        action = "持有"
        ev.append("情绪修正：冰点期买入 → 持有（只做极值观察）")
    elif phase == "高潮":
        flags.append("情绪高潮：不新增追高，仓位封顶中档")

    # 仓位档
    if action == "买入":
        tier = "重" if (comp >= 72 and (cap_score or 0) >= 60) else "中"
    elif action == "持有":
        tier = "中" if comp >= 60 else "轻"
    elif action == "减仓":
        tier = "轻（降至）"
    else:
        tier = "无"
    if phase in ("分歧", "高潮") and tier == "重":
        tier = "中"
    if phase == "退潮" and tier in ("重", "中"):
        tier = "轻"
    ev.append(f"参考仓位档：{tier}（规则分档）")

    # 触发条件
    vr = (cap.get("vol", {}) or {}).get("vol_ratio5")
    vr_txt = f"（当日量比 {vr}）" if vr else ""
    if action == "买入":
        if res_p and price >= res_p * 0.995:
            trigger = (f"已临近/站上压力位 {res_p}：放量确认（量比>1.5{vr_txt}）即触发；"
                       f"或回踩支撑 {sup} 不破低吸")
            t_price = res_p
        elif res_p:
            trigger = f"站稳压力位 {res_p} 且量比>1.5{vr_txt} 触发买入；未触发不追高"
            t_price = res_p
        else:
            trigger = f"放量（量比>1.5{vr_txt}）且不破支撑 {sup} 触发"
            t_price = sup
    elif action == "持有":
        trigger = (f"守住支撑 {sup} 持有；放量站稳 {res_p} 可升级买入；"
                   f"跌破止损位转减仓")
        t_price = sup
    elif action == "减仓":
        trigger = f"反弹至压力位 {res_p} 附近减仓；跌破止损位无条件离场"
        t_price = res_p
    else:
        trigger = f"无买点：重新站上 {res_p} 且资金转正再评估"
        t_price = res_p

    # 止损位
    atr = _atr_from_indicators(r.get("indicators", {}))
    atr_stop = round(price - 2 * atr, 2) if (atr and price) else None
    cands = [x for x in (stop_ref, atr_stop) if x]
    stop_price = max(cands) if cands else None
    stop = {"price": stop_price,
            "basis": "关键支撑下方2% 与 现价-2×ATR14 取较高者（先触发者）",
            "support_ref": stop_ref, "atr_ref": atr_stop,
            "atr14": atr}

    return {"action": action,
            "action_note": "未持有者按买入读；已持有且动作为买入者可读作加仓（工具无持仓输入）",
            "plan": _plan(action, price, t_price, stop_price, res_p, tier),
            "trigger": trigger, "trigger_price": t_price,
            "position_tier": tier, "stop_loss": stop,
            "resistance": res_p, "support": sup,
            "evidence": ev, "risk_flags": flags,
            "inputs": {"composite": comp, "capital_score": cap_score,
                       "capital_dir": cap_dir, "sentiment_phase": phase}}


if __name__ == "__main__":
    import json
    import sys

    from .analyze import analyze

    print(json.dumps(decide(analyze(sys.argv[1] if len(sys.argv) > 1 else "600183")),
                     ensure_ascii=False, indent=1))
