"""板块买卖点信号系统（超越轮新增）：同花顺 90 行业的双指标信号状态机。

与「行业指数概览」（评分）分工：概览回答「哪个行业强」，本模块回答
「哪个行业现在处于可持有/刚买入/刚卖出/止损/空仓」——信号状态口径。

方法（全部写明，不冒充任何原版系统）：
- 指标对（5 组，指标均为基础量价自算，与引擎注册表同名同参数）：
  DMA+DPO、TRIX+WR、DMA+SAR、BIAS+BBI、EXPMA+BIAS。每指标给出逐日
  「多头」布尔：DMA(10,50)>其 10 日均线；DPO(20)>0；TRIX(12,9)>
  TRIX 信号线；WR(14)>-50；SAR 在价下；BIAS(12)>0；BBI(3,6,12,24)
  价在其上；EXPMA(12,50) 快线>慢线。
- 状态机：一对指标同为多头 = 做多状态。进入做多 → 买入（入场价=当日
  收盘）；任一转空 → 卖出离场；持仓中收盘跌破入场价 -8% → 止损离场
  （止损后须等做多状态先消失再重新成立才允许再入场，防反复打脸）。
- 选对：每行业在其近 400 日历史上把 5 组全回测一遍，按总收益（复利）
  最高选定该行业的指标对（并列时取交易次数多者）；全部组交易 <2 次
  时取交易最多的一组并标 low_sample。选法在此公示，页面同步标注。
- 推荐均线：(5,20)/(10,30)/(20,60)/(60,120)/(120,250) 五组双均线
  交叉系统同样回测，总收益最高者为该行业推荐均线（样本不足的组跳过）。
- 系统级回测有效性面板：把全部行业「选定指标对」的已平仓交易汇总
  （未平仓不计），统一口径统计：交易次数、胜率、平均持有天数、平均
  收益、盈亏比（平均盈利/|平均亏损|）、盈利因子、按平仓日排序复利
  权益曲线的最大回撤、夏普（单笔收益均值/标准差 × sqrt(252/平均持有
  天数) 年化近似）。有效性判定：样本 <30 笔 → 「样本不足」；胜率
  <45% 或平均收益 ≤0 → 「有效性不足，仅供参考」；其余 → 「有效性
  尚可，仍须结合评分与盘面」。差就如实标，不粉饰。

数据：同花顺行业指数日 K（AKShare stock_board_industry_index_ths，
近 730 天窗口取尾 400 根），文件缓存 6 小时（键 ths_sig_<行业>），
与 sector.py 共用串行锁（py_mini_racer 线程不安全）。取不到序列的
行业 series_ok=False、状态标缺失，不编造。
"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from . import data as data_mod
from .sector import _AK_LOCK, _summary

_TZ = ZoneInfo("Asia/Shanghai")
_TTL = 6 * 3600
STOP_LOSS = 0.08  # 持仓止损线：入场价 -8%


# ---------------- 数据 ----------------

def _sig_series(name: str) -> pd.DataFrame | None:
    """同花顺行业指数日 K（近 400 根）：date/open/high/low/close/volume。"""
    key = f"ths_sig_{name}"
    cached = data_mod.json_cache_get(key, _TTL)
    if cached:
        try:
            df = pd.DataFrame(cached, columns=["date", "open", "high", "low",
                                               "close", "volume"])
            df["date"] = pd.to_datetime(df["date"])
            if len(df) >= 130:
                return df
        except Exception:  # noqa: BLE001
            pass
    try:
        import akshare as ak
        from datetime import date, timedelta

        end = date.today()
        with _AK_LOCK:
            raw = ak.stock_board_industry_index_ths(
                symbol=name, start_date=(end - timedelta(days=730)).strftime("%Y%m%d"),
                end_date=end.strftime("%Y%m%d"))
        if raw is None or len(raw) < 130:
            return None
        out = pd.DataFrame({
            "date": pd.to_datetime(raw["日期"]),
            "open": pd.to_numeric(raw["开盘价"], errors="coerce"),
            "high": pd.to_numeric(raw["最高价"], errors="coerce"),
            "low": pd.to_numeric(raw["最低价"], errors="coerce"),
            "close": pd.to_numeric(raw["收盘价"], errors="coerce"),
            "volume": pd.to_numeric(raw["成交量"], errors="coerce"),
        }).dropna().tail(400).reset_index(drop=True)
        if len(out) < 130:
            return None
        data_mod.json_cache_set(key, [[d.strftime("%Y-%m-%d"), float(o), float(h),
                                       float(l), float(cc), float(vv)]
                                      for d, o, h, l, cc, vv in
                                      zip(out["date"], out["open"], out["high"],
                                          out["low"], out["close"], out["volume"])])
        return out
    except Exception:  # noqa: BLE001
        return None


# ---------------- 指标多头序列 ----------------

def _ma(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n).mean()


def _ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False).mean()


def _bull_dma(c: pd.Series) -> np.ndarray:
    dma = _ma(c, 10) - _ma(c, 50)
    return (dma > _ma(dma, 10)).values


def _bull_dpo(c: pd.Series) -> np.ndarray:
    dpo = c - _ma(c, 20).shift(11)
    return (dpo > 0).values


def _bull_trix(c: pd.Series) -> np.ndarray:
    e3 = _ema(_ema(_ema(c, 12), 12), 12)
    trix = e3.pct_change() * 100
    return (trix > _ma(trix, 9)).values


def _bull_wr(df: pd.DataFrame) -> np.ndarray:
    hh = df["high"].rolling(14).max()
    ll = df["low"].rolling(14).min()
    wr = (hh - df["close"]) / (hh - ll).replace(0, np.nan) * -100
    return (wr > -50).values


def _sar(df: pd.DataFrame) -> np.ndarray:
    """抛物线 SAR（标准算法：AF 0.02 起步、步长 0.02、上限 0.2）。"""
    h = df["high"].values.astype(float)
    l = df["low"].values.astype(float)
    n = len(df)
    sar = np.full(n, np.nan)
    if n < 3:
        return sar
    uptrend = h[1] > h[0]
    ep = h[1] if uptrend else l[1]
    af = 0.02
    sar[1] = l[0] if uptrend else h[0]
    for i in range(2, n):
        prev = sar[i - 1]
        cur = prev + af * (ep - prev)
        if uptrend:
            cur = min(cur, l[i - 1], l[i - 2])
            if l[i] < cur:  # 翻转为空头
                uptrend = False
                cur = ep
                ep = l[i]
                af = 0.02
            elif h[i] > ep:
                ep = h[i]
                af = min(af + 0.02, 0.2)
        else:
            cur = max(cur, h[i - 1], h[i - 2])
            if h[i] > cur:  # 翻转为多头
                uptrend = True
                cur = ep
                ep = h[i]
                af = 0.02
            elif l[i] < ep:
                ep = l[i]
                af = min(af + 0.02, 0.2)
        sar[i] = cur
    return sar


def _bull_sar(df: pd.DataFrame) -> np.ndarray:
    return (df["close"].values > _sar(df))


def _bull_bias(c: pd.Series) -> np.ndarray:
    bias = (c - _ma(c, 12)) / _ma(c, 12) * 100
    return (bias > 0).values


def _bull_bbi(c: pd.Series) -> np.ndarray:
    bbi = (_ma(c, 3) + _ma(c, 6) + _ma(c, 12) + _ma(c, 24)) / 4
    return (c > bbi).values


def _bull_expma(c: pd.Series) -> np.ndarray:
    return (_ema(c, 12) > _ema(c, 50)).values


def _pair_bulls(df: pd.DataFrame) -> dict[str, np.ndarray]:
    c = df["close"].astype(float)
    b = {
        "DMA": _bull_dma(c), "DPO": _bull_dpo(c), "TRIX": _bull_trix(c),
        "WR": _bull_wr(df), "SAR": _bull_sar(df), "BIAS": _bull_bias(c),
        "BBI": _bull_bbi(c), "EXPMA": _bull_expma(c),
    }
    pairs = {
        "DMA+DPO": b["DMA"] & b["DPO"],
        "TRIX+WR": b["TRIX"] & b["WR"],
        "DMA+SAR": b["DMA"] & b["SAR"],
        "BIAS+BBI": b["BIAS"] & b["BBI"],
        "EXPMA+BIAS": b["EXPMA"] & b["BIAS"],
    }
    return {k: np.nan_to_num(v, nan=False).astype(bool) for k, v in pairs.items()}


# ---------------- 状态机与回测 ----------------

def _run_machine(long_state: np.ndarray, close: np.ndarray,
                 dates: list[str]) -> dict:
    """双指标做多状态机：返回交易列表 + 当前状态。

    入场：long_state False→True（且未被止损封锁）；离场：long_state
    True→False（cross）或收盘 ≤ 入场价×(1-8%)（stop，封锁再入场直至
    long_state 回落为 False）。未平仓交易 open=True、不计入回测统计。
    """
    trades: list[dict] = []
    pos = None  # (entry_idx, entry_price)
    blocked = False
    n = len(close)
    for i in range(n):
        ls = bool(long_state[i])
        if not ls:
            blocked = False
        if pos is None:
            if ls and not blocked and i > 0 and not bool(long_state[i - 1]):
                pos = (i, float(close[i]))
        else:
            ei, ep = pos
            if close[i] <= ep * (1 - STOP_LOSS):
                trades.append({"entry_date": dates[ei], "entry": round(ep, 2),
                               "exit_date": dates[i], "exit": round(float(close[i]), 2),
                               "ret": round((close[i] / ep - 1) * 100, 2),
                               "days": i - ei, "reason": "stop", "open": False})
                pos, blocked = None, True
            elif not ls:
                trades.append({"entry_date": dates[ei], "entry": round(ep, 2),
                               "exit_date": dates[i], "exit": round(float(close[i]), 2),
                               "ret": round((close[i] / ep - 1) * 100, 2),
                               "days": i - ei, "reason": "cross", "open": False})
                pos = None
    cur: dict
    if pos is not None:
        ei, ep = pos
        held = n - 1 - ei
        cur = {"status": "买入" if held == 0 else "持有",
               "trigger_date": dates[ei], "days_held": held,
               "entry": round(ep, 2),
               "open_ret": round((close[-1] / ep - 1) * 100, 2)}
    else:
        last = trades[-1] if trades else None
        if last and last["exit_date"] == dates[-1]:
            cur = {"status": "止损" if last["reason"] == "stop" else "卖出",
                   "trigger_date": last["exit_date"], "days_held": 0,
                   "entry": last["entry"], "open_ret": None}
        else:
            cur = {"status": "空仓等待", "trigger_date": None, "days_held": 0,
                   "entry": None, "open_ret": None,
                   "last_exit": last["exit_date"] if last else None}
    return {"trades": trades, "current": cur}


def _pair_stats(trades: list[dict]) -> dict:
    closed = [t for t in trades if not t["open"]]
    if not closed:
        return {"trades": 0, "win_rate": None, "avg_ret": None, "total_ret": 0.0}
    rets = [t["ret"] for t in closed]
    eq = 1.0
    for r in rets:
        eq *= 1 + r / 100
    return {"trades": len(closed),
            "win_rate": round(sum(1 for r in rets if r > 0) / len(rets) * 100, 1),
            "avg_ret": round(float(np.mean(rets)), 2),
            "total_ret": round((eq - 1) * 100, 2)}


def _rec_ma(df: pd.DataFrame) -> str | None:
    """推荐均线：五组双均线交叉系统回测总收益最高者。"""
    c = df["close"].astype(float)
    dates = [d.strftime("%Y-%m-%d") for d in df["date"]]
    best, best_ret = None, -1e18
    for fast, slow in ((5, 20), (10, 30), (20, 60), (60, 120), (120, 250)):
        if len(df) < slow + 20:
            continue
        state = (_ma(c, fast) > _ma(c, slow)).values
        state = np.nan_to_num(state, nan=False).astype(bool)
        res = _run_machine(state, c.values, dates)
        st = _pair_stats(res["trades"])
        if st["trades"] >= 1 and st["total_ret"] > best_ret:
            best, best_ret = f"MA{fast}/{slow}", st["total_ret"]
    return best


def _industry_signal(name: str, df: pd.DataFrame) -> dict:
    dates = [d.strftime("%Y-%m-%d") for d in df["date"]]
    close = df["close"].astype(float).values
    pairs = _pair_bulls(df)
    results = {}
    for pname, state in pairs.items():
        res = _run_machine(state, close, dates)
        results[pname] = (res, _pair_stats(res["trades"]))
    # 选对：交易 ≥2 次的组里总收益最高（并列取交易多）；全 <2 次取交易最多
    eligible = {k: v for k, v in results.items() if v[1]["trades"] >= 2}
    low_sample = not eligible
    pool = eligible or results
    chosen = max(pool, key=lambda k: (pool[k][1]["total_ret"], pool[k][1]["trades"]))
    res, st = results[chosen]
    cur = res["current"]
    return {
        "industry": name, "series_ok": True,
        "pair": chosen, "low_sample": low_sample,
        "status": cur["status"], "trigger_date": cur["trigger_date"],
        "days_held": cur["days_held"], "entry": cur["entry"],
        "open_ret": cur.get("open_ret"), "last_exit": cur.get("last_exit"),
        "close": round(float(close[-1]), 2), "date": dates[-1],
        "rec_ma": _rec_ma(df),
        "pair_stats": st,
        "_closed": [t for t in res["trades"] if not t["open"]],
    }


def _system_panel(all_closed: list[dict]) -> dict:
    """全部行业选定指标对的已平仓交易汇总统计（统一口径）。"""
    if not all_closed:
        return {"trades": 0, "verdict": "样本不足", "warn": True,
                "note": "无已平仓交易，系统有效性无法评估"}
    rets = np.array([t["ret"] for t in all_closed], dtype=float)
    days = np.array([t["days"] for t in all_closed], dtype=float)
    wins, losses = rets[rets > 0], rets[rets <= 0]
    win_rate = round(len(wins) / len(rets) * 100, 1)
    avg_ret = round(float(rets.mean()), 2)
    avg_hold = round(float(days.mean()), 1)
    pf = round(float(wins.sum() / abs(losses.sum())), 2) if len(losses) and losses.sum() != 0 else None
    plr = round(float(wins.mean() / abs(losses.mean())), 2) if len(wins) and len(losses) and losses.mean() != 0 else None
    # 权益曲线：按平仓日期排序逐笔复利
    eq, peak, max_dd = 1.0, 1.0, 0.0
    for t in sorted(all_closed, key=lambda x: x["exit_date"]):
        eq *= 1 + t["ret"] / 100
        peak = max(peak, eq)
        max_dd = min(max_dd, eq / peak - 1)
    sharpe = None
    if rets.std(ddof=1) > 0 and avg_hold > 0:
        sharpe = round(float(rets.mean() / rets.std(ddof=1)
                             * np.sqrt(252 / avg_hold)), 2)
    if len(rets) < 30:
        verdict, warn = "样本不足", True
    elif win_rate < 45 or avg_ret <= 0:
        verdict, warn = "有效性不足，仅供参考", True
    else:
        verdict, warn = "有效性尚可，仍须结合评分与盘面", False
    return {"trades": len(rets), "win_rate": win_rate, "avg_ret": avg_ret,
            "avg_hold_days": avg_hold, "max_drawdown_pct": round(max_dd * 100, 1),
            "sharpe": sharpe, "profit_factor": pf, "pl_ratio": plr,
            "total_ret_pct": round((eq - 1) * 100, 1),
            "verdict": verdict, "warn": warn,
            "note": ("统计口径：全部行业各自选定指标对的历史已平仓交易汇总"
                     "（行业指数日线，近 400 日；未平仓不计）；夏普为单笔"
                     "收益年化近似。回测不等于未来表现。")}


_STATUS_ORDER = {"买入": 0, "持有": 1, "卖出": 2, "止损": 3, "空仓等待": 4}


def sector_signals(names: list[str] | None = None) -> dict:
    """全部（或指定）同花顺行业的信号状态 + 系统回测有效性面板。"""
    if names is None:
        rows = _summary()
        names = [r["industry"] for r in rows] if rows else []
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=8) as ex:
        series_map = dict(zip(names, ex.map(_sig_series, names)))
    out, all_closed = [], []
    for name in names:
        df = series_map.get(name)
        if df is None or len(df) < 130:
            out.append({"industry": name, "series_ok": False, "status": "缺失",
                        "note": "行业指数序列取不到"})
            continue
        try:
            sig = _industry_signal(name, df)
            all_closed.extend(sig.pop("_closed"))
            out.append(sig)
        except Exception as e:  # noqa: BLE001
            out.append({"industry": name, "series_ok": False, "status": "缺失",
                        "note": f"计算失败：{str(e)[:60]}"})
    out.sort(key=lambda x: (_STATUS_ORDER.get(x.get("status"), 9),
                            -(x.get("days_held") or 0)))
    counts: dict[str, int] = {}
    for x in out:
        counts[x["status"]] = counts.get(x["status"], 0) + 1
    return {
        "industries": out, "counts": counts, "total": len(out),
        "system": _system_panel(all_closed),
        "generated_at": datetime.now(_TZ).strftime("%Y-%m-%d %H:%M"),
        "source": "同花顺行业指数日K（AKShare）",
        "note": ("信号口径：一对指标同为多头 = 做多；任一转空离场；持仓跌破"
                 "入场价 -8% 止损。每行业的指标对由其自身近 400 日历史回测"
                 "在 5 组中选优（总收益最高），非统一参数；推荐均线同理。"
                 "本系统为规则回测，信号仅供参考。"),
    }


if __name__ == "__main__":
    import json
    import sys

    test_names = sys.argv[1:] or ["半导体", "白酒", "医药生物"]
    out = sector_signals(test_names)
    print(json.dumps(out, ensure_ascii=False, indent=1)[:5000])
