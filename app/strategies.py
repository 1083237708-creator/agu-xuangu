"""策略体系：命名战法（二十二式），条件定义全部按公开技术分析常识自研。

原九式为形态/量价结构识别；v5 扩充十三式——五式与 build_site 的公式选股
同源同口径（均线粘合放量突破 / MACD零轴上金叉 / 缩量回踩20日线 / 三线开花 /
放量突破60日线，公式定义见 tools/build_site.py 的 FM_DEFS），八式由
patterns.tactic_patterns 的图形战法提升为正式战法（老鸭头 / 单阳不破 /
多方炮 / 平台突破 / 黄金坑 / 海底捞月 / 仙人指路 / 金蜘蛛，判定直接复用
tactic_patterns 的命中结果，保证与分类榜单的图形战法榜同源一致）。
战法只做形态/量价结构识别，是研究筛选工具，不构成买卖建议。
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .indicators import td_sequential
from .patterns import bottom_patterns


def _vr(df: pd.DataFrame) -> float:
    """量比：最新量 / 前 5 日均量。"""
    v = df["volume"]
    return float(v.iloc[-1] / v.iloc[-6:-1].mean()) if len(v) > 6 else 1.0


def _chg(df: pd.DataFrame) -> float:
    return float(df["close"].pct_change().iloc[-1] * 100)


def s_trend_breakout(df: pd.DataFrame) -> dict:
    prior_high = float(df["high"].iloc[-61:-1].max()) if len(df) >= 61 else float(df["high"].iloc[:-1].max())
    close = float(df["close"].iloc[-1])
    vr = _vr(df)
    hit = close > prior_high and vr >= 1.5
    return {"hit": bool(hit), "values": {"前60日高点": round(prior_high, 2), "收盘": round(close, 2), "量比": round(vr, 2)},
            "desc": "收盘突破近60日高点且量比≥1.5"}


def s_volume_surge(df: pd.DataFrame) -> dict:
    v = df["volume"]
    quiet_vol = v.iloc[-40:-10].mean()
    base_vol = v.iloc[-70:-40].mean() if len(df) >= 70 else v.iloc[:-40].mean()
    seg = df.iloc[-30:-1]
    narrow = (seg["high"].max() - seg["low"].min()) / seg["close"].iloc[-1] < 0.12
    vr = _vr(df)
    chg = _chg(df)
    hit = quiet_vol < base_vol * 0.85 and narrow and vr >= 2.0 and chg > 3
    return {"hit": bool(hit), "values": {"缩量比": round(float(quiet_vol / base_vol), 2), "30日振幅%": round(float((seg["high"].max() - seg["low"].min()) / seg["close"].iloc[-1] * 100), 1), "量比": round(vr, 2), "涨幅%": round(chg, 2)},
            "desc": "长期缩量+波动收窄后放量上涨（量比≥2、涨幅>3%）"}


def s_oversold_rebound(df: pd.DataFrame) -> dict:
    td = td_sequential(df)
    no_new_low = float(df["low"].iloc[-1]) >= float(df["low"].iloc[-2])
    hit = td["buy_done"] and no_new_low
    return {"hit": bool(hit), "values": {"九转买计数": td["buy_count"], "九转完成": td["buy_done"], "今日未创新低": bool(no_new_low)},
            "desc": "神奇九转下降结构9完成（近3日）且次日不创新低"}


def s_trend_confirm34(df: pd.DataFrame) -> dict:
    ma34 = df["close"].rolling(34).mean()
    above = float(df["close"].iloc[-1]) > float(ma34.iloc[-1])
    rising = float(ma34.iloc[-1]) > float(ma34.iloc[-6])
    ema12 = df["close"].ewm(span=12, adjust=False).mean()
    ema26 = df["close"].ewm(span=26, adjust=False).mean()
    dif = ema12 - ema26
    dea = dif.ewm(span=9, adjust=False).mean()
    macd_ok = float(dif.iloc[-1]) > float(dea.iloc[-1])
    ma_bull = float(df["close"].rolling(5).mean().iloc[-1]) > float(df["close"].rolling(10).mean().iloc[-1])
    hit = above and rising and (macd_ok or ma_bull)
    return {"hit": bool(hit), "values": {"MA34": round(float(ma34.iloc[-1]), 2), "站上MA34": bool(above), "MA34上行": bool(rising), "MACD多头": bool(macd_ok)},
            "desc": "站上34日均线且均线向上，MACD或短均线多头确认（34日信号过滤）"}


def s_limit_up(df: pd.DataFrame) -> dict:
    chg = _chg(df)
    vr = _vr(df)
    seg = df.tail(120)
    pos = (float(df["close"].iloc[-1]) - seg["low"].min()) / max(seg["high"].max() - seg["low"].min(), 1e-9)
    hit = chg >= 9.5 and vr >= 1.2 and pos < 0.85
    return {"hit": bool(hit), "values": {"涨幅%": round(chg, 2), "量比": round(vr, 2), "120日位置": round(float(pos), 2)},
            "desc": "涨停/近涨停（≥9.5%）+量比≥1.2+非高位（120日位置<85%）"}


def s_platform_breakout(df: pd.DataFrame) -> dict:
    plat = df.iloc[-21:-1]
    width = (plat["high"].max() - plat["low"].min()) / plat["close"].iloc[-1]
    top = float(plat["high"].max())
    close = float(df["close"].iloc[-1])
    vr = _vr(df)
    hit = width <= 0.15 and close > top and vr >= 1.5
    return {"hit": bool(hit), "values": {"平台振幅%": round(float(width) * 100, 1), "平台上沿": round(top, 2), "量比": round(vr, 2)},
            "desc": "20日平台振幅≤15%，放量突破平台上沿"}


def s_relay_pullback(df: pd.DataFrame) -> dict:
    if len(df) < 60:
        return {"hit": False, "values": {}, "desc": "数据不足"}
    runup = df.iloc[-50:-10]
    gain = (runup["close"].iloc[-1] / runup["close"].iloc[0] - 1) * 100
    pull = df.iloc[-10:]
    ma20 = df["close"].rolling(20).mean()
    hold_ma20 = float(pull["close"].min()) >= float(ma20.iloc[-10:].min()) * 0.99
    shrink = float(pull["volume"].iloc[:-1].mean()) < float(df["volume"].iloc[-30:-10].mean())
    chg = _chg(df)
    restart = chg > 2 and float(df["volume"].iloc[-1]) > float(df["volume"].iloc[-2])
    hit = gain >= 15 and hold_ma20 and shrink and restart
    return {"hit": bool(hit), "values": {"前段涨幅%": round(float(gain), 1), "回踩守MA20": bool(hold_ma20), "回踩缩量": bool(shrink), "今日涨幅%": round(chg, 2)},
            "desc": "上涨≥15%后缩量回踩不破MA20，今日放量重启（涨幅>2%）"}


def s_arc_bottom(df: pd.DataFrame) -> dict:
    hits = bottom_patterns(df)
    arc = any(h["name"] == "圆弧底" for h in hits)
    vol_ok = float(df["volume"].tail(5).mean()) > float(df["volume"].tail(20).mean()) * 1.05
    return {"hit": bool(arc and vol_ok), "values": {"圆弧底形态": bool(arc), "量能温和放大": bool(vol_ok)},
            "desc": "圆弧底形态成立且近5日量能温和放大"}


def s_gap_up(df: pd.DataFrame) -> dict:
    prev_high = float(df["high"].iloc[-2])
    today_open = float(df["open"].iloc[-1])
    today_low = float(df["low"].iloc[-1])
    gap = today_open > prev_high
    unfilled = today_low >= prev_high
    vr = _vr(df)
    hit = gap and unfilled and _chg(df) > 0 and vr >= 1.2
    return {"hit": bool(hit), "values": {"缺口%": round((today_open / prev_high - 1) * 100, 2), "缺口未回补": bool(unfilled), "量比": round(vr, 2)},
            "desc": "向上跳空缺口当日不回补且量比≥1.2"}


# ================= v5 扩充十三式 =================
# —— 五式：公式选股同源（定义与 tools/build_site.py 的 _signal_flags / FM_DEFS 一致） ——

def _insufficient() -> dict:
    return {"hit": False, "values": {}, "desc": "数据不足"}


def s_break60(df: pd.DataFrame) -> dict:
    """放量突破60日线式：收盘今日上穿 MA60 且量比 ≥1.8（公式 break60 同口径）。"""
    if len(df) < 65:
        return _insufficient()
    c = df["close"]
    ma60 = c.rolling(60).mean()
    vr = _vr(df)
    hit = bool(c.iloc[-2] <= ma60.iloc[-2] and c.iloc[-1] > ma60.iloc[-1] and vr >= 1.8)
    return {"hit": hit, "values": {"MA60": round(float(ma60.iloc[-1]), 2), "量比": round(vr, 2)},
            "desc": "收盘上穿 MA60 且量比≥1.8"}


def s_nianhe_breakout(df: pd.DataFrame) -> dict:
    """均线粘合放量突破式：昨日 MA5/10/20/60 四线最大价差 <4%（粘合），今日
    收盘站上四线且量比 ≥1.5（公式 nianhe 同口径）。"""
    if len(df) < 65:
        return _insufficient()
    c = df["close"]
    ma = {n: c.rolling(n).mean() for n in (5, 10, 20, 60)}
    lines_y = [float(ma[n].iloc[-2]) for n in (5, 10, 20, 60)]
    spread = max(lines_y) / min(lines_y) - 1
    above = float(c.iloc[-1]) > max(float(ma[n].iloc[-1]) for n in (5, 10, 20, 60))
    vr = _vr(df)
    hit = bool(spread < 0.04 and above and vr >= 1.5)
    return {"hit": hit, "values": {"昨日四线价差%": round(spread * 100, 1), "量比": round(vr, 2)},
            "desc": "四线粘合（价差<4%）后放量站上四线（量比≥1.5）"}


def s_macd_zero_cross(df: pd.DataFrame) -> dict:
    """MACD零轴上金叉式：DIF、DEA 均 >0 且 DIF 今日上穿 DEA（公式
    macd_zero_cross 同口径；零轴上金叉=强势区内的二次启动）。"""
    if len(df) < 40:
        return _insufficient()
    c = df["close"]
    dif = c.ewm(span=12, adjust=False).mean() - c.ewm(span=26, adjust=False).mean()
    dea = dif.ewm(span=9, adjust=False).mean()
    hit = bool(dif.iloc[-2] <= dea.iloc[-2] and dif.iloc[-1] > dea.iloc[-1]
               and dif.iloc[-1] > 0 and dea.iloc[-1] > 0)
    return {"hit": hit, "values": {"DIF": round(float(dif.iloc[-1]), 3), "DEA": round(float(dea.iloc[-1]), 3)},
            "desc": "DIF/DEA 均在零轴上方，DIF 今日上穿 DEA"}


def s_pullback20(df: pd.DataFrame) -> dict:
    """缩量回踩20日线式：MA20 上行、收盘在 MA60 上方，近 3 日低点回踩 MA20
    （低点在均线 -1.5%~+2% 区间）不破，今日收盘不低于 MA20 且成交量
    ≤0.7×前 5 日均量（公式 pullback20 同口径）。"""
    if len(df) < 65:
        return _insufficient()
    c, v = df["close"], df["volume"]
    ma20 = c.rolling(20).mean()
    ma60 = c.rolling(60).mean()
    vol5 = float(v.iloc[-6:-1].mean()) if len(v) >= 6 else 0.0
    touched = any(float(df["low"].iloc[i]) <= float(ma20.iloc[i]) * 1.02
                  and float(df["low"].iloc[i]) >= float(ma20.iloc[i]) * 0.985
                  for i in (-3, -2, -1))
    hit = bool(ma20.iloc[-1] > ma20.iloc[-6] and c.iloc[-1] > ma60.iloc[-1]
               and touched and c.iloc[-1] >= ma20.iloc[-1]
               and vol5 > 0 and float(v.iloc[-1]) <= 0.7 * vol5)
    return {"hit": hit, "values": {"MA20": round(float(ma20.iloc[-1]), 2),
                                   "量/5日均量": round(float(v.iloc[-1]) / vol5, 2) if vol5 > 0 else None},
            "desc": "上升趋势缩量回踩 MA20 不破（量≤0.7×5日均量）"}


def s_sanxian(df: pd.DataFrame) -> dict:
    """三线开花式：MA120 与 MA250 粘合（价差 <3%），MA20 位于两者上方且
    上行，收盘站上 MA20（公式 sanxian 同口径；需 ≥255 根）。"""
    if len(df) < 255:
        return _insufficient()
    c = df["close"]
    ma20 = c.rolling(20).mean()
    ma120 = c.rolling(120).mean()
    ma250 = c.rolling(250).mean()
    if np.isnan(ma250.iloc[-1]) or ma250.iloc[-1] <= 0:
        return _insufficient()
    spread = max(ma120.iloc[-1], ma250.iloc[-1]) / min(ma120.iloc[-1], ma250.iloc[-1]) - 1
    hit = bool(spread < 0.03 and ma20.iloc[-1] > ma120.iloc[-1]
               and ma20.iloc[-1] > ma250.iloc[-1] and ma20.iloc[-1] > ma20.iloc[-6]
               and c.iloc[-1] > ma20.iloc[-1])
    return {"hit": hit, "values": {"120/250价差%": round(float(spread) * 100, 1)},
            "desc": "MA120/250 粘合，MA20 在其上方上行且收盘站上 MA20"}


# —— 八式：图形战法提升（判定直接复用 patterns.tactic_patterns，日线近似） ——

def _tactic_strategy(df: pd.DataFrame, tactic_name: str, fallback_desc: str):
    """以 tactic_patterns 的同名命中作为战法判定（与图形战法榜同源）。"""
    from .patterns import tactic_patterns

    for h in tactic_patterns(df):
        if h["name"] == tactic_name:
            return {"hit": True, "values": {"图形战法": tactic_name},
                    "desc": h.get("desc") or fallback_desc}
    return {"hit": False, "values": {"图形战法": "未命中"},
            "desc": fallback_desc}


def s_duck_head(df: pd.DataFrame) -> dict:
    return _tactic_strategy(df, "老鸭头",
                            "MA5/10 在 MA60 上方金叉冲高、死叉回踩不破 MA60 一带、再金叉成鸭嘴且温和放量（日线近似）")


def s_single_yang(df: pd.DataFrame) -> dict:
    return _tactic_strategy(df, "单阳不破",
                            "大阳线（≥6%）后 4~9 日横盘不破阳线低点，今日收阳回到阳线收盘上方（日线近似）")


def s_multi_cannon(df: pd.DataFrame) -> dict:
    return _tactic_strategy(df, "多方炮",
                            "两阳夹一阴：中间阴线收盘不落出首阳实体，第三阳收盘越过首阳收盘（日线近似）")


def s_platform_breakout2(df: pd.DataFrame) -> dict:
    return _tactic_strategy(df, "平台突破",
                            "40 日平台振幅≤13%，今日放量（≥1.3×5日均量）收盘突破平台高点且昨日未突破（日线近似；与横盘突破式的 20 日平台口径不同）")


def s_golden_pit(df: pd.DataFrame) -> dict:
    return _tactic_strategy(df, "黄金坑",
                            "自阶段高点挖坑跌幅≥12% 后，收盘回到坑口（高点 97%）上方且较坑底回升≥8%（日线近似）")


def s_sea_moon(df: pd.DataFrame) -> dict:
    return _tactic_strategy(df, "海底捞月",
                            "MA13 死叉 MA34 后再金叉，MA55 走平上行，收盘站上 MA13（日线近似）")


def s_fairy_guide(df: pd.DataFrame) -> dict:
    return _tactic_strategy(df, "仙人指路",
                            "上升趋势中长上影探路：上影≥2×实体且≥1.5%、量比≤2.5（日线近似，经典定义含分时冲高回落）")


def s_golden_spider(df: pd.DataFrame) -> dict:
    return _tactic_strategy(df, "金蜘蛛",
                            "MA5/10/20 三金叉 4 日内重叠成点（交叉价差≤2%），均线向上发散（日线近似）")


STRATEGIES = [
    ("趋势突破式", s_trend_breakout),
    ("量价异动式", s_volume_surge),
    ("超跌反弹式", s_oversold_rebound),
    ("趋势确认式", s_trend_confirm34),
    ("涨停打板式", s_limit_up),
    ("横盘突破式", s_platform_breakout),
    ("空中加油式", s_relay_pullback),
    ("圆弧底式", s_arc_bottom),
    ("缺口战法式", s_gap_up),
    ("均线粘合放量突破式", s_nianhe_breakout),
    ("MACD零轴上金叉式", s_macd_zero_cross),
    ("缩量回踩20日线式", s_pullback20),
    ("三线开花式", s_sanxian),
    ("放量突破60日线式", s_break60),
    ("老鸭头式", s_duck_head),
    ("单阳不破式", s_single_yang),
    ("多方炮式", s_multi_cannon),
    ("平台突破式", s_platform_breakout2),
    ("黄金坑式", s_golden_pit),
    ("海底捞月式", s_sea_moon),
    ("仙人指路式", s_fairy_guide),
    ("金蜘蛛式", s_golden_spider),
]


def run_strategies(df: pd.DataFrame) -> dict:
    results = []
    for name, fn in STRATEGIES:
        try:
            r = fn(df)
        except Exception as e:  # noqa: BLE001
            r = {"hit": False, "values": {}, "desc": f"计算失败: {e}"}
        results.append({"name": name, **r})
    hits = [r["name"] for r in results if r["hit"]]
    return {"total": len(STRATEGIES), "hits": hits, "hit_count": len(hits), "details": results}
