"""策略体系：命名战法（六十五式），条件定义全部按公开技术分析常识自研。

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


# ================= 侦察整合轮扩充四十三式（22 → 65） =================
# 前十一式为已定接入（开源公式/书摘口径自研），后三十二式按
# quant-research/zhanfa-full-canon.md 全清单逐条形式化（出处见各函数
# docstring）；出处待核的 6 个（黑马草上飞/浪子回头/走四方/旱地拔葱/
# 金蛤蟆/精准线）按清单要求不接入。全部日线 OHLCV 判定，经典定义含
# 分时/竞价要素的在 desc 标明「日线近似」。战法只做结构识别，是研究
# 筛选工具，不构成买卖建议；胜率口径见策略库页（历史样本，不代表未来）。

def _lu(s_chg: pd.Series) -> pd.Series:
    """涨停日掩码（涨幅 ≥9.5%，与涨停打板式同口径；ST 5% 涨停不计）。"""
    return s_chg >= 9.5


def _chg_series(df: pd.DataFrame) -> pd.Series:
    return df["close"].pct_change() * 100


def _ema(c: pd.Series, n: int) -> pd.Series:
    return c.ewm(span=n, adjust=False).mean()


def s_pullback_year(df: pd.DataFrame) -> dict:
    """回踩年线：上升/走平年线（MA250）上方，近 5 日回踩年线一带不破、
    今日收阳站稳。年线为多空分界，回踩不破是中线低吸的经典结构。"""
    if len(df) < 260:
        return _insufficient()
    c = df["close"]
    ma250 = c.rolling(250).mean()
    trend_ok = float(ma250.iloc[-1]) >= float(ma250.iloc[-21]) * 0.995
    touched = any(float(df["low"].iloc[i]) <= float(ma250.iloc[i]) * 1.03
                  and float(df["low"].iloc[i]) >= float(ma250.iloc[i]) * 0.96
                  for i in (-5, -4, -3, -2, -1))
    hit = bool(trend_ok and touched and c.iloc[-1] > ma250.iloc[-1]
               and _chg(df) > 0)
    return {"hit": hit,
            "values": {"MA250": round(float(ma250.iloc[-1]), 2),
                       "距年线%": round((float(c.iloc[-1]) / float(ma250.iloc[-1]) - 1) * 100, 1)},
            "desc": "年线走平上行，近5日回踩年线（±3%）不破、今日收阳站稳"}


def s_apron(df: pd.DataFrame) -> dict:
    """停机坪：涨停后高位横盘 3~6 日不跌（收盘守在涨停收盘 95% 上方）、
    振幅收窄、量能递减——强势股空中加油前的停机坪整理。"""
    if len(df) < 30:
        return _insufficient()
    chg = _chg_series(df)
    n = len(df)
    for j in range(n - 3, n - 7, -1):
        if j < 1 or not _lu(chg.iloc[j:j + 1]).iloc[0]:
            continue
        seg = df.iloc[j + 1:]
        if len(seg) < 3:
            continue
        base = float(df["close"].iloc[j])
        holds = bool((seg["close"] >= base * 0.95).all())
        narrow = float(seg["close"].max() / seg["close"].min() - 1) <= 0.07
        v_at = float(df["volume"].iloc[j:j + 2].mean())
        v_now = float(seg["volume"].tail(2).mean())
        shrink = v_now < v_at
        if holds and narrow and shrink:
            return {"hit": True,
                    "values": {"停机坪天数": len(seg), "平台振幅%": round(float(seg["close"].max() / seg["close"].min() - 1) * 100, 1)},
                    "desc": f"涨停后横盘 {len(seg)} 日不破涨停收盘 95%、振幅收窄且缩量（停机坪）"}
        break
    return {"hit": False, "values": {}, "desc": "涨停后高位横盘不破、缩量整理（停机坪）"}


def s_lu_washout(df: pd.DataFrame) -> dict:
    """涨停洗盘：涨停次日收阴洗盘但不破涨停日半分位，其后 1~2 日阳线
    收复涨停收盘——洗盘结束再攻。"""
    if len(df) < 20:
        return _insufficient()
    chg = _chg_series(df)
    n = len(df)
    for back in (2, 3):
        j = n - 1 - back
        if j < 1 or not _lu(chg.iloc[j:j + 1]).iloc[0]:
            continue
        mid = (float(df["open"].iloc[j]) + float(df["close"].iloc[j])) / 2
        wash = float(df["close"].iloc[j + 1]) >= mid and chg.iloc[j + 1] < 2
        recover = float(df["close"].iloc[-1]) > float(df["close"].iloc[j]) \
            and float(df["close"].iloc[-1]) > float(df["open"].iloc[-1])
        if wash and recover:
            return {"hit": True, "values": {"洗盘守半分位": bool(wash)},
                    "desc": "涨停后阴线洗盘不破涨停日半分位，今日阳线收复涨停收盘（涨停洗盘）"}
    return {"hit": False, "values": {}, "desc": "涨停后洗盘不破半分位、再阳线收复（涨停洗盘）"}


def s_first_to_second(df: pd.DataFrame) -> dict:
    """一进二：昨日首板（此前 10 日无涨停），今日高开 ≥2% 并收盘二板。
    竞价要素日线不可见，以开盘跳空幅度近似，desc 已标明。"""
    if len(df) < 20:
        return _insufficient()
    chg = _chg_series(df)
    first = bool(_lu(chg.iloc[-2:-1]).iloc[0]) \
        and not bool(_lu(chg.iloc[-12:-2]).any())
    gap = float(df["open"].iloc[-1]) / float(df["close"].iloc[-2]) - 1
    hit = bool(first and gap >= 0.02 and _lu(chg.iloc[-1:]).iloc[0])
    return {"hit": hit, "values": {"今日高开%": round(gap * 100, 1)},
            "desc": "昨日首板、今日高开≥2%收盘二板（一进二；竞价强度以开盘跳空近似，日线口径）"}


def s_limitdown_mistake(df: pd.DataFrame) -> dict:
    """上升趋势跌停错杀：上升趋势（站上 MA60 且 MA60 上行）中单日跌停，
    1~3 日内收盘收复跌停前收盘——恐慌错杀后的修复确认。"""
    if len(df) < 70:
        return _insufficient()
    chg = _chg_series(df)
    c = df["close"]
    ma60 = c.rolling(60).mean()
    n = len(df)
    for j in range(n - 2, n - 5, -1):
        if j < 61 or chg.iloc[j] > -9.5:
            continue
        trend = float(c.iloc[j - 1]) > float(ma60.iloc[j - 1]) \
            and float(ma60.iloc[j - 1]) > float(ma60.iloc[j - 6])
        recover = float(c.iloc[-1]) >= float(c.iloc[j - 1]) * 0.99
        if trend and recover:
            return {"hit": True, "values": {"跌停日": str(df["date"].iloc[j])[:10] if "date" in df else ""},
                    "desc": "上升趋势中跌停后 3 日内收复跌停前收盘（跌停错杀修复）"}
    return {"hit": False, "values": {}, "desc": "上升趋势中跌停、快速收复（上升趋势跌停错杀）"}


def s_dragon_return(df: pd.DataFrame) -> dict:
    """龙回头：近 30 日有 ≥2 次涨停的强势股，自高点回撤 8%~25%，缩量
    回踩 MA10 一带，今日收阳转强。"""
    if len(df) < 40:
        return _insufficient()
    chg = _chg_series(df)
    c, v = df["close"], df["volume"]
    seg = df.tail(30)
    lu_n = int(_lu(_chg_series(seg)).sum())
    peak = float(seg["close"].max())
    retrace = (peak - float(c.iloc[-1])) / peak * 100
    ma10 = c.rolling(10).mean()
    near_ma10 = float(c.iloc[-1]) <= float(ma10.iloc[-1]) * 1.06 \
        and float(df["low"].tail(3).min()) <= float(ma10.tail(3).max()) * 1.02
    shrink = float(v.tail(5).mean()) < float(v.tail(30).mean()) * 0.75
    hit = bool(lu_n >= 2 and 8 <= retrace <= 25 and near_ma10 and shrink
               and _chg(df) > 0)
    return {"hit": hit,
            "values": {"近30日涨停": lu_n, "高点回撤%": round(retrace, 1)},
            "desc": "强势股（30日≥2涨停）回撤 8%~25%、缩量回踩 MA10，今日收阳（龙回头）"}


def s_first_yin(df: pd.DataFrame) -> dict:
    """首阴：≥2 连板后第一根阴线（收盘低于昨收且未涨停）——连板股的
    首阴日，高位分歧的第一天。"""
    if len(df) < 10:
        return _insufficient()
    chg = _chg_series(df)
    streak = 0
    for i in range(len(df) - 2, -1, -1):
        if _lu(chg.iloc[i:i + 1]).iloc[0]:
            streak += 1
        else:
            break
    hit = bool(streak >= 2 and chg.iloc[-1] < 0
               and not _lu(chg.iloc[-1:]).iloc[0])
    return {"hit": hit, "values": {"此前连板": streak},
            "desc": "≥2 连板后第一根阴线（首阴）"}


def _cross_three(df: pd.DataFrame):
    """一阳穿三线基础判定 → (hit, values)。口径同 ma_patterns 蛟龙出海。"""
    c = df["close"]
    ma5, ma10, ma20 = (c.rolling(5).mean(), c.rolling(10).mean(),
                       c.rolling(20).mean())
    prev_below = float(c.iloc[-2]) < min(float(ma5.iloc[-2]),
                                         float(ma10.iloc[-2]),
                                         float(ma20.iloc[-2]))
    now_above = float(c.iloc[-1]) > max(float(ma5.iloc[-1]),
                                        float(ma10.iloc[-1]),
                                        float(ma20.iloc[-1]))
    yang = float(c.iloc[-1]) > float(df["open"].iloc[-1])
    return bool(prev_below and now_above and yang), (ma5, ma10, ma20)


def s_one_yang_three(df: pd.DataFrame) -> dict:
    """一阳穿三线：一根阳线收盘同时上穿 MA5/10/20（昨日收盘在三线
    之下），量比 ≥1.2。"""
    if len(df) < 25:
        return _insufficient()
    base, _ = _cross_three(df)
    vr = _vr(df)
    hit = bool(base and vr >= 1.2)
    return {"hit": hit, "values": {"量比": round(vr, 2)},
            "desc": "阳线收盘一举上穿 MA5/10/20 且量比≥1.2（一阳穿三线）"}


def s_water_lily(df: pd.DataFrame) -> dict:
    """出水芙蓉：MA5/10/20 粘合（昨日价差 <3%）后，一根大阳（≥5%）
    穿三线且量比 ≥1.8——粘合后的出水一击。与一阳穿三线的区别在
    粘合前提与量价强度。"""
    if len(df) < 25:
        return _insufficient()
    base, (ma5, ma10, ma20) = _cross_three(df)
    lines_y = [float(ma5.iloc[-2]), float(ma10.iloc[-2]), float(ma20.iloc[-2])]
    spread = max(lines_y) / min(lines_y) - 1
    vr = _vr(df)
    hit = bool(base and spread < 0.03 and _chg(df) >= 5 and vr >= 1.8)
    return {"hit": hit,
            "values": {"昨日三线价差%": round(spread * 100, 1), "量比": round(vr, 2)},
            "desc": "三线粘合（价差<3%）后大阳穿三线、量比≥1.8（出水芙蓉）"}


def s_dragon_out(df: pd.DataFrame) -> dict:
    """蛟龙出海：一阳穿三线且位于低位（120 日位置 <50%）、量比 ≥2——
    长期潜伏后的出海一击。与出水芙蓉的区别在低位前提。"""
    if len(df) < 125:
        return _insufficient()
    base, _ = _cross_three(df)
    seg = df.tail(120)
    pos = (float(df["close"].iloc[-1]) - float(seg["low"].min())) \
        / max(float(seg["high"].max()) - float(seg["low"].min()), 1e-9)
    vr = _vr(df)
    hit = bool(base and pos < 0.5 and vr >= 2.0)
    return {"hit": hit,
            "values": {"120日位置": round(float(pos), 2), "量比": round(vr, 2)},
            "desc": "低位（120日位置<50%）一阳穿三线、量比≥2（蛟龙出海）"}


def s_lu_comeback(df: pd.DataFrame) -> dict:
    """涨停回马枪：涨停后 3~8 日回踩（不破涨停收盘 93%、缩量、回踩
    MA5/10 或涨停收盘一带），今日收盘重新站上涨停收盘、涨幅 >2%。"""
    if len(df) < 20:
        return _insufficient()
    chg = _chg_series(df)
    n = len(df)
    for j in range(n - 4, n - 10, -1):
        if j < 1 or not _lu(chg.iloc[j:j + 1]).iloc[0]:
            continue
        base = float(df["close"].iloc[j])
        seg = df.iloc[j + 1:-1]
        if not len(seg):
            continue
        holds = float(seg["close"].min()) >= base * 0.93
        shrink = float(seg["volume"].mean()) < float(df["volume"].iloc[j]) * 0.8
        hit = bool(holds and shrink and float(df["close"].iloc[-1]) > base
                   and _chg(df) > 2)
        return {"hit": hit, "values": {"回踩天数": len(seg)},
                "desc": "涨停后缩量回踩不破、今日收盘重上涨停收盘（涨停回马枪）"}
    return {"hit": False, "values": {}, "desc": "涨停后回踩不破再上攻（涨停回马枪）"}


# —— 涨停类（canon 一） ——

def s_double_cannon(df: pd.DataFrame) -> dict:
    """双响炮：首板后整理 <30 日（收盘守首板开盘×0.9、不超首板收盘
    ×1.15），今日再次涨停。出自通达信选股公式（alien-luxizhu/
    select-stock-tech）。"""
    if len(df) < 35:
        return _insufficient()
    chg = _chg_series(df)
    if not _lu(chg.iloc[-1:]).iloc[0]:
        return {"hit": False, "values": {}, "desc": "两涨停夹整理、再涨停触发（双响炮）"}
    n = len(df)
    for j in range(n - 2, max(n - 31, 0), -1):
        if not _lu(chg.iloc[j:j + 1]).iloc[0]:
            continue
        seg = df["close"].iloc[j + 1:-1]
        if len(seg) and (seg >= float(df["open"].iloc[j]) * 0.9).all() \
                and (seg <= float(df["close"].iloc[j]) * 1.15).all():
            return {"hit": True, "values": {"整理天数": len(seg)},
                    "desc": f"首板后整理 {len(seg)} 日不破位、今日再涨停（双响炮）"}
        break
    return {"hit": False, "values": {}, "desc": "两涨停夹整理、再涨停触发（双响炮）"}


def s_second_board_leader(df: pd.DataFrame) -> dict:
    """二板定龙头：昨日首板、今日二板且今日量 ≥昨日 1.5 倍。出自淘股吧
    游资战法汇编（赵老哥「二板定龙头」）；板块梯队跟风个股层不可验，
    以二板放量确认近似，梯队全貌看连板梯队榜。"""
    if len(df) < 15:
        return _insufficient()
    chg = _chg_series(df)
    two = bool(_lu(chg.iloc[-2:-1]).iloc[0]) and bool(_lu(chg.iloc[-1:]).iloc[0])
    vol_ok = float(df["volume"].iloc[-1]) >= float(df["volume"].iloc[-2]) * 1.5
    return {"hit": bool(two and vol_ok),
            "values": {"量比(二板/首板)": round(float(df["volume"].iloc[-1]) / max(float(df["volume"].iloc[-2]), 1), 2)},
            "desc": "二板且量能≥首板 1.5 倍（二板定龙头；板块梯队以梯队榜为准）"}


def s_leader_engulf(df: pd.DataFrame) -> dict:
    """龙头反包：强势股大阴线（≤-5%）后 1~3 日内大阳收盘反包阴线实体
    （收复其实顶=阴线开盘价）且放量。出自淘股吧游资战法汇编。"""
    if len(df) < 30:
        return _insufficient()
    chg = _chg_series(df)
    n = len(df)
    strong = bool(_lu(chg.iloc[-25:-3]).any()) or \
        float(df["close"].iloc[-4]) / float(df["close"].iloc[-24]) - 1 >= 0.2
    if not strong:
        return {"hit": False, "values": {}, "desc": "大阴后阳线反包实体（龙头反包）"}
    for j in range(n - 2, n - 5, -1):
        if chg.iloc[j] <= -5:
            top = float(df["open"].iloc[j])
            hit = bool(float(df["close"].iloc[-1]) >= top and _chg(df) >= 5
                       and _vr(df) >= 1.3)
            return {"hit": hit, "values": {"阴线跌幅%": round(float(chg.iloc[j]), 1)},
                    "desc": "强势股大阴后 3 日内大阳反包阴线实体（龙头反包）"}
    return {"hit": False, "values": {}, "desc": "大阴后阳线反包实体（龙头反包）"}


def s_second_wave(df: pd.DataFrame) -> dict:
    """二波战法：首波拉升（≥30%、含涨停）后回调 15%~35%，今日放量
    收盘突破首波前高。出自淘股吧游资战法汇编（章盟主/作手新一）。"""
    if len(df) < 60:
        return _insufficient()
    c = df["close"]
    win = df.iloc[-45:-9]
    p_idx = int(win["close"].idxmax()) if len(win) else -1
    pos = df.index.get_loc(p_idx) if p_idx in df.index else -1
    if pos < 25:
        return {"hit": False, "values": {}, "desc": "首波回调后突破前高（二波战法）"}
    peak = float(df["close"].iloc[pos])
    runup = peak / float(df["close"].iloc[pos - 25]) - 1
    after = df["close"].iloc[pos + 1:-1]
    trough = float(after.min()) if len(after) else peak
    pull = (peak - trough) / peak
    hit = bool(runup >= 0.3 and 0.15 <= pull <= 0.35
               and float(c.iloc[-1]) > peak and _vr(df) >= 1.5)
    return {"hit": hit,
            "values": {"首波涨幅%": round(runup * 100, 0), "回调%": round(pull * 100, 0)},
            "desc": "首波涨≥30%后回调 15%~35%，今日放量突破首波前高（二波）"}


def s_weak_to_strong(df: pd.DataFrame) -> dict:
    """弱转强：昨日烂板（涨停收盘但盘中大幅开板，低点较昨收涨幅
    <6%）或分歧大阴（≤-5%），今日高开 ≥3% 且收盘涨停。分时封单
    不可见，烂板以日线低点近似（desc 已标明）。出自淘股吧汇编。"""
    if len(df) < 25:
        return _insufficient()
    chg = _chg_series(df)
    prev_close = float(df["close"].iloc[-3])
    y_lu = bool(_lu(chg.iloc[-2:-1]).iloc[0])
    y_low_gain = float(df["low"].iloc[-2]) / prev_close - 1
    rotten = y_lu and y_low_gain < 0.06
    big_yin = chg.iloc[-2] <= -5
    gap = float(df["open"].iloc[-1]) / float(df["close"].iloc[-2]) - 1
    hit = bool((rotten or big_yin) and gap >= 0.03
               and _lu(chg.iloc[-1:]).iloc[0])
    return {"hit": hit, "values": {"今日高开%": round(gap * 100, 1)},
            "desc": "昨日烂板/分歧大阴、今日高开≥3%涨停（弱转强；烂板为日线近似口径）"}


def s_t_board(df: pd.DataFrame) -> dict:
    """T字板：开盘≈涨停价、盘中下探后回封、收盘涨停（日线 OHLC 近似：
    开盘与收盘均 ≥昨收×1.095，最低价较涨停价回落 ≥3%）。出自黑马
    王子量学汇编；真实回封过程需分时，desc 已标明。"""
    if len(df) < 10:
        return _insufficient()
    pc = float(df["close"].iloc[-2])
    o, cl, lo = (float(df["open"].iloc[-1]), float(df["close"].iloc[-1]),
                 float(df["low"].iloc[-1]))
    hit = bool(o >= pc * 1.095 and cl >= pc * 1.095 and lo <= pc * 1.065)
    return {"hit": hit,
            "values": {"盘中最大回落%": round((pc * 1.1 - lo) / (pc * 1.1) * 100, 1)},
            "desc": "开盘涨停、盘中下探、收盘回封涨停（T字板，日线近似）"}


# —— 均线类（canon 二，135 战法用 EMA13/34/55） ——

def s_hongxing(df: pd.DataFrame) -> dict:
    """红杏出墙：长期下跌后 EMA13 走平，今日收盘上穿 EMA13（昨日在其
    下）。出自宁俊明《135战法》抄底篇（公式 HX 已核）。"""
    if len(df) < 80:
        return _insufficient()
    c = df["close"]
    e13 = _ema(c, 13)
    cross = float(c.iloc[-2]) <= float(e13.iloc[-2]) \
        and float(c.iloc[-1]) > float(e13.iloc[-1])
    flat = float(e13.iloc[-1]) >= float(e13.iloc[-4]) * 0.998
    declined = float(c.iloc[-60]) > float(c.iloc[-20]) \
        or float(c.iloc[-1]) < float(c.tail(120)["high"].max()) * 0.75
    hit = bool(cross and flat and declined)
    return {"hit": hit, "values": {"EMA13": round(float(e13.iloc[-1]), 2)},
            "desc": "下跌后 13 日线走平、收盘上穿 13 日线（红杏出墙，135 战法）"}


def s_ants(df: pd.DataFrame) -> dict:
    """蚂蚁上树：13/34/55 三线粘合走平，近 5 日以小阳（0~5%）碎步沿
    55 线上行、量能温和台阶放大。出自《135战法》调整篇（公式 MYSS）。"""
    if len(df) < 70:
        return _insufficient()
    c, v = df["close"], df["volume"]
    e13, e34, e55 = _ema(c, 13), _ema(c, 34), _ema(c, 55)
    lines = [float(e13.iloc[-1]), float(e34.iloc[-1]), float(e55.iloc[-1])]
    spread = max(lines) / min(lines) - 1
    chg5 = _chg_series(df).tail(5)
    small_yang = int(((chg5 >= 0) & (chg5 <= 5)).sum())
    gain5 = float(c.iloc[-1]) / float(c.iloc[-6]) - 1
    vol_up = float(v.tail(5).mean()) > float(v.iloc[-10:-5].mean()) \
        and float(v.tail(5).mean()) < float(v.iloc[-10:-5].mean()) * 2
    hit = bool(spread < 0.10 and small_yang >= 4 and 0.03 <= gain5 <= 0.15
               and float(c.iloc[-1]) > float(e55.iloc[-1]) and vol_up)
    return {"hit": hit,
            "values": {"三线价差%": round(spread * 100, 1), "5日涨幅%": round(gain5 * 100, 1)},
            "desc": "三线粘合、5 日小阳碎步站上 55 线（蚂蚁上树，135 战法）"}


def s_hacker_click(df: pd.DataFrame) -> dict:
    """黑客点击：EMA13 贴近/上穿 EMA55（距离 <0.5%），今日开盘在 55 线
    上、收阴回踩不破 55 线。出自《135战法》转势篇（公式 HKDJ）。"""
    if len(df) < 70:
        return _insufficient()
    c = df["close"]
    e13, e55 = _ema(c, 13), _ema(c, 55)
    dist = abs(float(e13.iloc[-1]) - float(e55.iloc[-1])) / float(e55.iloc[-1])
    hit = bool(dist < 0.005 and float(df["open"].iloc[-1]) >= float(e55.iloc[-1])
               and float(c.iloc[-1]) < float(df["open"].iloc[-1])
               and float(df["low"].iloc[-1]) >= float(e55.iloc[-1]) * 0.99)
    return {"hit": hit, "values": {"13/55线距%": round(dist * 100, 2)},
            "desc": "13 线贴近 55 线、收阴回踩不破 55 线（黑客点击，135 战法）"}


def s_meikai(df: pd.DataFrame) -> dict:
    """梅开二度：EMA13 第二次上穿 EMA34（两次金叉间隔 ≥10 日），两次
    金叉之间股价始终运行在 EMA55 之上（容差 2%）。出自《135战法》
    攻击篇（公式 MKED）。"""
    if len(df) < 90:
        return _insufficient()
    c = df["close"]
    e13, e34, e55 = _ema(c, 13), _ema(c, 34), _ema(c, 55)
    cross_up = (e13 > e34) & (e13.shift(1) <= e34.shift(1))
    idx = [i for i in range(len(df)) if bool(cross_up.iloc[i])]
    if not idx:
        return {"hit": False, "values": {}, "desc": "13 线二次金叉 34 线且不下 55 线（梅开二度）"}
    g2 = idx[-1]
    prior = [i for i in idx if i <= g2 - 10]
    if not prior or len(df) - 1 - g2 > 2:
        return {"hit": False, "values": {}, "desc": "13 线二次金叉 34 线且不下 55 线（梅开二度）"}
    g1 = prior[-1]
    seg_ok = bool((c.iloc[g1:g2 + 1] >= e55.iloc[g1:g2 + 1] * 0.98).all())
    return {"hit": seg_ok, "values": {"金叉间隔": g2 - g1},
            "desc": "13 线第二次上穿 34 线、期间不下 55 线（梅开二度，135 战法）"}


def s_jiegan(df: pd.DataFrame) -> dict:
    """揭竿而起：13/34/55 三线高度粘合（昨日两两距离 <5%），今日阳线
    ≥3% 一举站上三线、创 5 日新高且放量。出自《135战法》攻击篇
    （公式 JG）。"""
    if len(df) < 70:
        return _insufficient()
    c = df["close"]
    e13, e34, e55 = _ema(c, 13), _ema(c, 34), _ema(c, 55)
    ly = [float(e13.iloc[-2]), float(e34.iloc[-2]), float(e55.iloc[-2])]
    spread = max(ly) / min(ly) - 1
    hit = bool(spread < 0.05 and _chg(df) >= 3
               and float(c.iloc[-1]) > max(float(e13.iloc[-1]), float(e34.iloc[-1]), float(e55.iloc[-1]))
               and float(c.iloc[-1]) >= float(c.tail(5).max())
               and _vr(df) >= 1.5)
    return {"hit": hit, "values": {"昨日三线价差%": round(spread * 100, 1)},
            "desc": "三线粘合<5%、阳线站上三线创 5 日新高（揭竿而起，135 战法）"}


def s_sanxian_push(df: pd.DataFrame) -> dict:
    """三线推进：13/34/55 三线多头顺上、股价沿 13 线推进，前期 60 日
    振幅 <30%。出自《135战法》攻击篇（公式 SXTJ）。"""
    if len(df) < 130:
        return _insufficient()
    c = df["close"]
    e13, e34, e55 = _ema(c, 13), _ema(c, 34), _ema(c, 55)
    order = float(e13.iloc[-1]) > float(e34.iloc[-1]) > float(e55.iloc[-1])
    rising = all(float(x.iloc[-1]) > float(x.iloc[-6]) for x in (e13, e34, e55))
    seg = df.iloc[-70:-10]
    amp = (float(seg["high"].max()) - float(seg["low"].min())) \
        / max(float(seg["low"].min()), 1e-9)
    hit = bool(order and rising and float(c.iloc[-1]) > float(e13.iloc[-1])
               and amp < 0.30)
    return {"hit": hit, "values": {"前期60日振幅%": round(amp * 100, 0)},
            "desc": "13/34/55 多头顺上、沿 13 线推进（三线推进，135 战法）"}


def s_toushi(df: pd.DataFrame) -> dict:
    """投石问路：EMA13 上穿 EMA34（≤2 日内），但 EMA13 仍在 EMA55
    之下的试探性金叉。出自《135战法》调整篇（公式 TSWL）。"""
    if len(df) < 70:
        return _insufficient()
    c = df["close"]
    e13, e34, e55 = _ema(c, 13), _ema(c, 34), _ema(c, 55)
    cross_recent = any(float(e13.iloc[i]) > float(e34.iloc[i])
                       and float(e13.iloc[i - 1]) <= float(e34.iloc[i - 1])
                       for i in (-1, -2, -3))
    hit = bool(cross_recent and float(e13.iloc[-1]) < float(e55.iloc[-1]))
    return {"hit": hit, "values": {},
            "desc": "13 线金叉 34 线但仍在 55 线之下（投石问路，135 战法）"}


def s_three_cross(df: pd.DataFrame) -> dict:
    """三金叉见底：底部区域 3 日内接连出现 5/10 均线金叉、5/10 均量线
    金叉、MACD 金叉。出自唐能通《短线是银》54 张王牌第 48 张。"""
    if len(df) < 70:
        return _insufficient()
    c, v = df["close"], df["volume"]

    def crossed(a: pd.Series, b: pd.Series) -> bool:
        return any(float(a.iloc[i]) > float(b.iloc[i])
                   and float(a.iloc[i - 1]) <= float(b.iloc[i - 1])
                   for i in (-1, -2, -3, -4))

    ma_ok = crossed(c.rolling(5).mean(), c.rolling(10).mean())
    vol_ok = crossed(v.rolling(5).mean(), v.rolling(10).mean())
    dif = _ema(c, 12) - _ema(c, 26)
    macd_ok = crossed(dif, dif.ewm(span=9, adjust=False).mean())
    ma60 = c.rolling(60).mean()
    bottom = float(c.iloc[-1]) < float(ma60.iloc[-1]) * 1.02
    hit = bool(ma_ok and vol_ok and macd_ok and bottom)
    return {"hit": hit,
            "values": {"均线金叉": bool(ma_ok), "均量金叉": bool(vol_ok), "MACD金叉": bool(macd_ok)},
            "desc": "底部 3 日内均线/均量/MACD 三金叉共振（三金叉见底）"}


def s_qinglong(df: pd.DataFrame) -> dict:
    """青龙取水：股价长期沿 MA60 起伏盘升（近 60 日多数收盘在 MA60
    ±8% 内、MA60 上行），近 5 日缩量回踩 MA60 一带（量芝麻点：最低量
    ≤0.5×20 日均量），今日收阳站回 MA60。出自《短线是银》第 47 张。"""
    if len(df) < 90:
        return _insufficient()
    c, v = df["close"], df["volume"]
    ma60 = c.rolling(60).mean()
    hug = float((abs(c.tail(60) / ma60.tail(60) - 1) <= 0.08).mean())
    rising = float(ma60.iloc[-1]) > float(ma60.iloc[-21])
    touched = any(float(df["low"].iloc[i]) <= float(ma60.iloc[i]) * 1.02
                  and float(df["low"].iloc[i]) >= float(ma60.iloc[i]) * 0.95
                  for i in (-5, -4, -3, -2, -1))
    dry = float(v.tail(5).min()) <= float(v.tail(20).mean()) * 0.5
    hit = bool(hug >= 0.6 and rising and touched and dry
               and float(c.iloc[-1]) > float(ma60.iloc[-1]) and _chg(df) > 0)
    return {"hit": hit, "values": {"沿60线贴合度": round(hug, 2)},
            "desc": "沿 60 线盘升、缩量回踩 60 线现量芝麻点后收阳（青龙取水）"}


def s_granville(df: pd.DataFrame) -> dict:
    """葛兰碧买点（MA60 法则组）：四类买点任一触发——①MA60 转升后
    股价上穿；②上升趋势回踩 MA60 不破收回；③跌破后 3 日内快速站回；
    ④负乖离 ≤-8% 后收阳回归。出自葛兰碧八大法则（买点部分）。"""
    if len(df) < 80:
        return _insufficient()
    c = df["close"]
    ma60 = c.rolling(60).mean()
    m = lambda i: float(ma60.iloc[i])  # noqa: E731
    cv = lambda i: float(c.iloc[i])  # noqa: E731
    which = ""
    if m(-1) > m(-6) and m(-6) <= m(-11) * 1.001 and cv(-2) <= m(-2) and cv(-1) > m(-1):
        which = "均线转升上穿"
    elif cv(-1) > m(-1) and m(-1) > m(-6) and any(
            float(df["low"].iloc[i]) <= m(i) * 1.02 and cv(i) >= m(i)
            for i in (-3, -2, -1)):
        which = "回踩不破"
    elif cv(-1) > m(-1) and any(cv(i) < m(i) for i in (-4, -3, -2)):
        which = "假跌破站回"
    elif cv(-2) <= m(-2) * 0.92 and m(-1) >= m(-6) * 0.998 and _chg(df) > 0:
        which = "负乖离回归"
    return {"hit": bool(which), "values": {"触发买点": which or "无"},
            "desc": "MA60 葛兰碧四类买点（转升上穿/回踩不破/假跌破/负乖离回归）"}


# —— 量价量学类（canon 三） ——

def _golden_pillar(df: pd.DataFrame, j: int) -> bool:
    """黄金柱判定（下标 j 为柱日）：倍量（≥前日 2 倍）或 60 日高量，
    其后 3 日收盘不破柱日开盘价（实底）且量逐日萎缩（末日量 < 首日）。"""
    v = df["volume"]
    if j < 1 or j + 3 >= len(df):
        return False
    is_double = float(v.iloc[j]) >= float(v.iloc[j - 1]) * 2
    is_high = float(v.iloc[j]) >= float(v.iloc[max(0, j - 60):j + 1].max()) * 0.999
    if not (is_double or is_high):
        return False
    base = float(df["open"].iloc[j])
    closes_ok = bool((df["close"].iloc[j + 1:j + 4] >= base).all())
    shrink = float(v.iloc[j + 3]) < float(v.iloc[j + 1])
    return closes_ok and shrink


def s_golden_pillar(df: pd.DataFrame) -> dict:
    """黄金柱：3 日前出现倍量/高量柱，其后 3 日收盘不破其实底、量逐日
    萎缩，今日确立为黄金柱（王牌柱）。出自黑马王子《量柱擒涨停》。"""
    if len(df) < 70:
        return _insufficient()
    j = len(df) - 4
    hit = _golden_pillar(df, j)
    return {"hit": bool(hit),
            "values": {"柱日量/前日量": round(float(df["volume"].iloc[j]) / max(float(df["volume"].iloc[j - 1]), 1), 2)},
            "desc": "倍量/高量柱后 3 日不破实底、缩量确立（黄金柱，量学）"}


def s_golden_line(df: pd.DataFrame) -> dict:
    """回踩黄金线：已确立的黄金柱（4~15 日前）画出黄金线（柱日开盘
    价），近 3 日缩量回踩该线不破、今日放量收阳。出自量学黄金战法
    （金线战法）。"""
    if len(df) < 80:
        return _insufficient()
    n = len(df)
    for j in range(n - 5, max(n - 16, 0), -1):
        if not _golden_pillar(df, j):
            continue
        line = float(df["open"].iloc[j])
        touched = any(float(df["low"].iloc[i]) <= line * 1.02
                      and float(df["low"].iloc[i]) >= line * 0.97
                      for i in (-3, -2, -1))
        hit = bool(touched and float(df["close"].iloc[-1]) > line
                   and _chg(df) > 0 and _vr(df) >= 1.3)
        return {"hit": hit, "values": {"黄金线": round(line, 2)},
                "desc": "缩量回踩黄金柱实底线不破、放量收阳（回踩黄金线，量学）"}
    return {"hit": False, "values": {}, "desc": "回踩黄金线不破再上行（量学金线战法）"}


def s_high_vol_hold(df: pd.DataFrame) -> dict:
    """高量不破：高量柱（倍量或 60 日高量）出现后数日，收盘始终不破
    该柱开盘价。出自量学「牛股三绝」（高量不破，后市必火）。与黄金柱
    的区别：本条是柱后持股/跟踪状态判定，不要求 3 日缩量确立。"""
    if len(df) < 70:
        return _insufficient()
    v = df["volume"]
    n = len(df)
    for j in range(n - 3, max(n - 11, 0), -1):
        is_double = float(v.iloc[j]) >= float(v.iloc[j - 1]) * 2
        is_high = float(v.iloc[j]) >= float(v.iloc[max(0, j - 60):j + 1].max()) * 0.999
        if not (is_double or is_high):
            continue
        base = float(df["open"].iloc[j])
        holds = bool((df["close"].iloc[j + 1:] >= base).all())
        return {"hit": holds, "values": {"高量柱实底": round(base, 2), "守住天数": n - 1 - j},
                "desc": "高量柱后收盘不破其实底（高量不破，量学牛股三绝）"}
    return {"hit": False, "values": {}, "desc": "高量柱后不破实底（高量不破，量学）"}


def s_extreme_yin(df: pd.DataFrame) -> dict:
    """极阴次阳：昨日放量大阴（≤-5%），今日阳线收复阴线实体一半以上
    （过半阴），盖过阴线实体为强势版。出自量学阴线战法。"""
    if len(df) < 25:
        return _insufficient()
    chg = _chg_series(df)
    big_yin = chg.iloc[-2] <= -5 and float(df["close"].iloc[-2]) < float(df["open"].iloc[-2])
    vol_up = float(df["volume"].iloc[-2]) >= float(df["volume"].iloc[-7:-2].mean()) * 1.3
    mid = (float(df["open"].iloc[-2]) + float(df["close"].iloc[-2])) / 2
    cover = float(df["close"].iloc[-1]) >= mid and float(df["close"].iloc[-1]) > float(df["open"].iloc[-1])
    strong = float(df["close"].iloc[-1]) > float(df["open"].iloc[-2])
    hit = bool(big_yin and vol_up and cover)
    return {"hit": hit, "values": {"强势版(盖过实体)": bool(strong)},
            "desc": "放量极阴次日阳线收复实体过半（极阴次阳，量学）"}


def s_fake_yin(df: pd.DataFrame) -> dict:
    """假阴真阳：昨日高开低走收阴但收盘高于前日收盘（假阴）、放量超
    前日；今日收盘过昨日实顶（开盘价）确认。出自量学阴线战法。"""
    if len(df) < 15:
        return _insufficient()
    o2, c2, pc = (float(df["open"].iloc[-2]), float(df["close"].iloc[-2]),
                  float(df["close"].iloc[-3]))
    fake = o2 > pc and c2 < o2 and c2 > pc \
        and float(df["volume"].iloc[-2]) > float(df["volume"].iloc[-3])
    hit = bool(fake and float(df["close"].iloc[-1]) > o2)
    return {"hit": hit, "values": {},
            "desc": "高开假阴放量、次日收盘过其实顶确认（假阴真阳，量学）"}


def s_hundred_low_vol(df: pd.DataFrame) -> dict:
    """百日低量：近 100 日最低量（容差 10%）出现于近 2 日，今日倍量
    阳线启动。出自量学 3121 战法（百日低量）。"""
    if len(df) < 105:
        return _insufficient()
    v = df["volume"]
    low100 = float(v.tail(100).min())
    recent_low = float(v.iloc[-2]) <= low100 * 1.1
    hit = bool(recent_low and float(v.iloc[-1]) >= float(v.iloc[-2]) * 2
               and _chg(df) >= 2)
    return {"hit": hit, "values": {"今日量/地量": round(float(v.iloc[-1]) / max(float(v.iloc[-2]), 1), 2)},
            "desc": "百日地量后倍量阳线启动（百日低量，量学 3121）"}


def s_ladder_vol(df: pd.DataFrame) -> dict:
    """梯量柱变态（梯四战法）：成交量三日逐日递增成梯，第四日股价不
    回落（量缩价稳或增量上行）。出自量学梯四战法（盯三防四）。"""
    if len(df) < 15:
        return _insufficient()
    v = df["volume"]
    ladder = float(v.iloc[-3]) >= float(v.iloc[-4]) * 1.1 \
        and float(v.iloc[-2]) >= float(v.iloc[-3]) * 1.1
    day4 = (_chg(df) >= 0 and float(v.iloc[-1]) < float(v.iloc[-2])) \
        or (_chg(df) > 0 and float(v.iloc[-1]) >= float(v.iloc[-2]))
    return {"hit": bool(ladder and day4), "values": {},
            "desc": "三日梯量上行、第四日不回落（梯量柱变态，量学梯四）"}


def s_aokou(df: pd.DataFrame) -> dict:
    """凹口淘金：突发长阴短柱（≤-6% 且量不放大）杀出凹口，以其收盘
    （实底）画平衡线，凹底缩量企稳后今日阳线启动。出自量学三凹淘金。"""
    if len(df) < 40:
        return _insufficient()
    chg = _chg_series(df)
    v = df["volume"]
    n = len(df)
    for j in range(n - 3, max(n - 13, 0), -1):
        if chg.iloc[j] > -6:
            continue
        short_vol = float(v.iloc[j]) <= float(v.iloc[max(0, j - 20):j].mean()) * 1.2
        if not short_vol:
            continue
        line = float(df["close"].iloc[j])
        seg = df["close"].iloc[j + 1:-1]
        calm = len(seg) and bool((abs(seg / line - 1) <= 0.06).all())
        hit = bool(calm and _chg(df) >= 2 and float(df["close"].iloc[-1]) > line)
        return {"hit": hit, "values": {"平衡线": round(line, 2)},
                "desc": "长阴短柱凹口、平衡线企稳后阳线启动（凹口淘金，量学）"}
    return {"hit": False, "values": {}, "desc": "急凹杀跌后平衡线企稳启动（凹口淘金，量学）"}


def s_long_leg(df: pd.DataFrame) -> dict:
    """长腿踩线：昨日长下影（≥2 倍实体）低点精准踩到关键线（MA20/
    MA60/近 60 日低点支撑，误差 ≤1.5%），今日收阳确认。出自量学
    三长兄弟（长腿踩线）。"""
    if len(df) < 65:
        return _insufficient()
    o, c, lo = (float(df["open"].iloc[-2]), float(df["close"].iloc[-2]),
                float(df["low"].iloc[-2]))
    body = abs(c - o)
    lower = min(o, c) - lo
    if body <= 0 or lower < 2 * body:
        return {"hit": False, "values": {}, "desc": "长下影踩关键线、次日收阳（长腿踩线，量学）"}
    ma20 = float(df["close"].rolling(20).mean().iloc[-2])
    ma60 = float(df["close"].rolling(60).mean().iloc[-2])
    sup = float(df["low"].iloc[-62:-2].min())
    on_line = any(abs(lo - x) / x <= 0.015 for x in (ma20, ma60, sup))
    hit = bool(on_line and float(df["close"].iloc[-1]) > float(df["open"].iloc[-1]))
    return {"hit": hit, "values": {"下影/实体": round(lower / body, 1)},
            "desc": "长下影低点踩 MA20/MA60/前低支撑、今日收阳（长腿踩线，量学）"}


def s_price_up_vol_down(df: pd.DataFrame) -> dict:
    """价升量缩（3121）：上升途中收盘创 20 日新高，而量能逐次萎缩
    （今日量 ≤前次新高日量的一半、5 日均量 <20 日均量×0.8），锁筹
    上行。出自量学 3121 战法（缩量 3121 近似口径）。"""
    if len(df) < 45:
        return _insufficient()
    c, v = df["close"], df["volume"]
    new_high = float(c.iloc[-1]) >= float(c.tail(20).max())
    prev_high_vol = float(v.iloc[-21:-1].max())
    shrink = float(v.iloc[-1]) <= prev_high_vol * 0.5 \
        and float(v.tail(5).mean()) < float(v.tail(20).mean()) * 0.8
    trend = float(c.iloc[-1]) > float(c.rolling(20).mean().iloc[-1])
    hit = bool(new_high and shrink and trend)
    return {"hit": hit, "values": {},
            "desc": "创 20 日新高而量能萎缩至半（价升量缩锁筹，量学 3121 近似）"}


# —— 形态突破类（canon 四） ——

def s_double_vol_peak(df: pd.DataFrame) -> dict:
    """倍量过左峰：今日量 ≥昨日 2 倍，收盘突破左侧峰顶（近 120 日内
    昨日之前最高价）。出自量学涨停基因（过左峰）。"""
    if len(df) < 60:
        return _insufficient()
    win = df.iloc[-121:-1] if len(df) >= 121 else df.iloc[:-1]
    peak = float(win["high"].max())
    hit = bool(float(df["volume"].iloc[-1]) >= float(df["volume"].iloc[-2]) * 2
               and float(df["close"].iloc[-1]) > peak
               and float(df["close"].iloc[-2]) <= peak)
    return {"hit": hit, "values": {"左峰": round(peak, 2)},
            "desc": "倍量收盘突破左侧峰顶（倍量过左峰，量学）"}


def s_double_yang(df: pd.DataFrame) -> dict:
    """接力小双阳：双底（近 40 日两低点相差 ≤2%、第二低点在近 8 日内）
    后，两根小阳接力上行（今昨皆阳、低点抬高）。出自量学接力小双阳。"""
    if len(df) < 45:
        return _insufficient()
    seg = df.tail(40)
    lows = seg["low"].values
    i2 = int(np.argmin(lows[-10:])) + len(lows) - 10
    first = lows[:i2 - 3] if i2 > 5 else np.array([])
    if not len(first):
        return {"hit": False, "values": {}, "desc": "双底后小双阳接力（接力小双阳，量学）"}
    i1 = int(np.argmin(first))
    w = abs(float(lows[i2]) - float(lows[i1])) / float(lows[i1]) <= 0.02
    yang2 = float(df["close"].iloc[-1]) > float(df["open"].iloc[-1]) \
        and float(df["close"].iloc[-2]) > float(df["open"].iloc[-2])
    rising = float(df["low"].iloc[-1]) > float(df["low"].iloc[-2])
    hit = bool(w and yang2 and rising
               and float(df["close"].iloc[-1]) > float(seg["close"].iloc[i2]))
    return {"hit": hit, "values": {},
            "desc": "双底后两小阳接力、低点抬高（接力小双阳，量学）"}


def s_jiatuo(df: pd.DataFrame) -> dict:
    """价托：MA5 依次上穿 MA10、MA20，MA10 上穿 MA20，三金叉在 10 日
    内围成封闭三角形（月价托），完成距今 ≤3 日、MA20 拐头向上。
    出自唐能通《短线是银》第 6 张（判定与图形战法价托同源）。"""
    from .patterns import tactic_patterns

    for h in tactic_patterns(df):
        if h["name"].startswith("价托"):
            return {"hit": True, "values": {"图形战法": "价托"},
                    "desc": h.get("desc") or "5/10/20 三金叉围成三角托（价托）"}
    return {"hit": False, "values": {"图形战法": "未命中"},
            "desc": "5/10/20 三金叉 10 日内围成封闭三角、MA20 拐头向上（价托）"}


# —— 其他（canon 五） ——

def s_macd_divergence(df: pd.DataFrame) -> dict:
    """MACD底背离：股价创 30 日新低而 DIF 不创新低，其后 DIF 上穿 DEA
    （≤2 日内）确认。出自通达信 MACD 顶底背离选股公式。"""
    if len(df) < 60:
        return _insufficient()
    c = df["close"]
    dif = _ema(c, 12) - _ema(c, 26)
    dea = dif.ewm(span=9, adjust=False).mean()
    recent_low_i = int(c.tail(4).idxmin())
    pos = df.index.get_loc(recent_low_i)
    if pos < 35:
        return {"hit": False, "values": {}, "desc": "价创新低而 DIF 不创新低、后金叉（MACD底背离）"}
    prior = c.iloc[pos - 30:pos - 3]
    p_pos = pos - 30 + int(prior.argmin())
    is_new_low = float(c.iloc[pos]) <= float(c.iloc[p_pos]) * 1.005
    div = float(dif.iloc[pos]) > float(dif.iloc[p_pos])
    cross = any(float(dif.iloc[i]) > float(dea.iloc[i])
                and float(dif.iloc[i - 1]) <= float(dea.iloc[i - 1])
                for i in range(pos, len(df))[-3:])
    hit = bool(is_new_low and div and cross)
    return {"hit": hit, "values": {},
            "desc": "股价 30 日新低、DIF 未创新低，金叉确认（MACD底背离）"}


def s_chips_dense(df: pd.DataFrame, chips: dict | None = None) -> dict:
    """筹码低位单峰密集：70% 筹码集中度 <10%（(85%分位-15%分位)/中价
    ×100），且密集区位于近 250 日振幅下半部。通达信 COST 口径本站无
    此函数，用本站换手衰减筹码模型（zone70）近似，口径已标明；
    筹码数据缺失时不命中。"""
    if chips is None or not chips.get("available"):
        return {"hit": False, "values": {"筹码": "缺失"},
                "desc": "筹码模型数据缺失，未判定（筹码低位单峰密集）"}
    z = chips.get("zone70") or [None, None]
    if z[0] is None or z[1] is None:
        return {"hit": False, "values": {"筹码": "缺失"},
                "desc": "筹码模型数据缺失，未判定（筹码低位单峰密集）"}
    mid = (z[0] + z[1]) / 2
    conc = (z[1] - z[0]) / mid * 100 if mid > 0 else 999
    seg = df.tail(250)
    lo250, hi250 = float(seg["low"].min()), float(seg["high"].max())
    low_pos = mid <= lo250 + (hi250 - lo250) * 0.5
    hit = bool(conc < 10 and low_pos)
    return {"hit": hit,
            "values": {"70%集中度%": round(conc, 1), "密集区中价": round(mid, 2)},
            "desc": "70% 筹码集中度<10% 且位于 250 日振幅下半部（低位单峰密集；本站换手衰减模型近似，非通达信 COST 口径）"}


def s_monthly_reversal(df: pd.DataFrame) -> dict:
    """月线反转：月收盘站上 5 月均线且 5 月均线由走平转上行（本月
    MA5 > 上月、上月较前月变化 ≤0.2%）。出自通达信公式收集站
    「月线反转选股」（陶博士体系）。月线由日线重采样，数据不足
    （<8 个月）不判定。"""
    if "date" not in df or len(df) < 160:
        return _insufficient()
    try:
        m = df.set_index(pd.to_datetime(df["date"]))["close"] \
            .resample("ME").last().dropna()
    except Exception:  # noqa: BLE001
        return _insufficient()
    if len(m) < 8:
        return _insufficient()
    ma5 = m.rolling(5).mean()
    hit = bool(float(m.iloc[-1]) > float(ma5.iloc[-1])
               and float(ma5.iloc[-1]) > float(ma5.iloc[-2])
               and float(ma5.iloc[-2]) <= float(ma5.iloc[-3]) * 1.002)
    return {"hit": hit,
            "values": {"5月均线": round(float(ma5.iloc[-1]), 2)},
            "desc": "月收盘站上 5 月线、5 月线由平转升（月线反转）"}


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
    ("回踩年线式", s_pullback_year),
    ("停机坪式", s_apron),
    ("涨停洗盘式", s_lu_washout),
    ("一进二式", s_first_to_second),
    ("跌停错杀式", s_limitdown_mistake),
    ("龙回头式", s_dragon_return),
    ("首阴式", s_first_yin),
    ("一阳穿三线式", s_one_yang_three),
    ("出水芙蓉式", s_water_lily),
    ("蛟龙出海式", s_dragon_out),
    ("涨停回马枪式", s_lu_comeback),
    ("双响炮式", s_double_cannon),
    ("二板定龙头式", s_second_board_leader),
    ("龙头反包式", s_leader_engulf),
    ("二波战法式", s_second_wave),
    ("弱转强式", s_weak_to_strong),
    ("T字板式", s_t_board),
    ("红杏出墙式", s_hongxing),
    ("蚂蚁上树式", s_ants),
    ("黑客点击式", s_hacker_click),
    ("梅开二度式", s_meikai),
    ("揭竿而起式", s_jiegan),
    ("三线推进式", s_sanxian_push),
    ("投石问路式", s_toushi),
    ("三金叉见底式", s_three_cross),
    ("青龙取水式", s_qinglong),
    ("葛兰碧买点式", s_granville),
    ("黄金柱式", s_golden_pillar),
    ("回踩黄金线式", s_golden_line),
    ("高量不破式", s_high_vol_hold),
    ("极阴次阳式", s_extreme_yin),
    ("假阴真阳式", s_fake_yin),
    ("百日低量式", s_hundred_low_vol),
    ("梯量柱式", s_ladder_vol),
    ("凹口淘金式", s_aokou),
    ("长腿踩线式", s_long_leg),
    ("价升量缩式", s_price_up_vol_down),
    ("倍量过左峰式", s_double_vol_peak),
    ("接力小双阳式", s_double_yang),
    ("价托式", s_jiatuo),
    ("MACD底背离式", s_macd_divergence),
    ("筹码低位单峰密集式", s_chips_dense),
    ("月线反转式", s_monthly_reversal),
]


def run_strategies(df: pd.DataFrame, chips: dict | None = None) -> dict:
    """chips：analyze 预先算好的筹码分布（供筹码低位单峰密集式用同一
    份模型结果，避免重复计算）；缺省 None 时该式按数据缺失不命中。"""
    results = []
    for name, fn in STRATEGIES:
        try:
            r = fn(df, chips) if fn is s_chips_dense else fn(df)
        except Exception as e:  # noqa: BLE001
            r = {"hit": False, "values": {}, "desc": f"计算失败: {e}"}
        results.append({"name": name, **r})
    hits = [r["name"] for r in results if r["hit"]]
    return {"total": len(STRATEGIES), "hits": hits, "hit_count": len(hits), "details": results}
