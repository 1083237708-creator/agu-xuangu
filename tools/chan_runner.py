# -*- coding: utf-8 -*-
"""缠论精算执行脚本（chan.py 多级别联立）——在 chanpy 的 .venv 里运行。

由 app/chan_precision.py 以子进程调用（隔离两个环境的依赖版本）：
    <chanpy-src>/.venv/bin/python tools/chan_runner.py sh600519
stdout 只输出一行 JSON（结果或 {"available": false, "error": ...}），
诊断信息一律走 stderr。

喂数：外部喂入（trigger_step + trigger_load），K 线走 AKShare 新浪通道
（stock_zh_a_hist_sina / stock_zh_a_hist_min_sina），绝不用 chan.py 内置
AKSHARE 源（走东财，本机 502）。配置与安装冒烟脚本 smoke_test.py 保持
一致：bi_strict、macd_algo="peak"、bs_type="1,2,3a,1p,2s,3b"、
zs_algo="normal"、kl_data_check=False（30 分钟数据起始晚于日线，必须关）。
级别：[日线, 30分钟]；日线取最近 320 根（与冒烟口径一致）。
"""
import json
import os
import sys
import time
from collections import defaultdict
from datetime import date, timedelta

CHANPY_HOME = os.environ.get(
    "CHANPY_HOME", os.path.expanduser("~/workspace/quant-tools/chanpy-src"))
sys.path.insert(0, CHANPY_HOME)

DAY_BARS = 320

_TYPE_LABEL = {"1": "一类", "1p": "一类（盘整背驰）", "2": "二类",
               "2s": "类二类", "3a": "三类", "3b": "三类"}


def _fmt_time(t) -> str:
    return str(t).replace("/", "-")


def _bsp_dict(bsp) -> dict:
    types = [t.value for t in bsp.type]
    label = "·".join(_TYPE_LABEL.get(x, x) for x in types)
    label += "买点" if bsp.is_buy else "卖点"
    return {"date": _fmt_time(bsp.klu.time), "is_buy": bool(bsp.is_buy),
            "types": types, "type_label": label,
            "price": round(float(bsp.klu.close), 2)}


def _level_dict(kl) -> dict:
    zs = None
    if kl.zs_list.zs_lst:
        z = kl.zs_list.zs_lst[-1]
        zs = {"low": round(float(z.low), 2), "high": round(float(z.high), 2),
              "mid": round(float(z.mid), 2),
              "begin": _fmt_time(z.begin.time),
              "end": _fmt_time(z.end.time) if z.end is not None else None,
              "is_sure": bool(z.is_sure)}
    bsps = kl.bs_point_lst.getSortedBspList()
    recent = [_bsp_dict(b) for b in bsps[-5:]]
    return {"zs": zs, "bsp_recent": recent,
            "latest_bsp": recent[-1] if recent else None,
            "counts": {"bi": len(kl.bi_list.bi_list),
                       "seg": len(kl.seg_list.lst),
                       "zs": len(kl.zs_list.zs_lst),
                       "bsp": len(bsps)}}


def run(symbol: str) -> dict:
    import akshare as ak

    from Chan import CChan
    from ChanConfig import CChanConfig
    from Common.CEnum import AUTYPE, DATA_FIELD, DATA_SRC, KL_TYPE
    from Common.CTime import CTime
    from KLine.KLine_Unit import CKLine_Unit

    def make_klu(t, o, h, l, c, vol, turnover=0.0, turnrate=0.0):
        return CKLine_Unit({
            DATA_FIELD.FIELD_TIME: t,
            DATA_FIELD.FIELD_OPEN: float(o), DATA_FIELD.FIELD_HIGH: float(h),
            DATA_FIELD.FIELD_LOW: float(l), DATA_FIELD.FIELD_CLOSE: float(c),
            DATA_FIELD.FIELD_VOLUME: float(vol),
            DATA_FIELD.FIELD_TURNOVER: float(turnover),
            DATA_FIELD.FIELD_TURNRATE: float(turnrate),
        })

    end = (date.today() + timedelta(days=1)).strftime("%Y%m%d")
    df_day = ak.stock_zh_a_hist_sina(symbol=symbol, start_date="20240901",
                                     end_date=end, adjust="qfq")
    if df_day is None or len(df_day) < 60:
        return {"available": False,
                "error": f"日线数据不足（{0 if df_day is None else len(df_day)} 根）"}
    df_day = df_day.tail(DAY_BARS).reset_index(drop=True)

    try:
        df_30m = ak.stock_zh_a_hist_min_sina(symbol=symbol, period="30",
                                             adjust="qfq")
    except Exception as e:  # noqa: BLE001
        print(f"[chan_runner] 30分钟线拉取失败，降级单级别：{e}", file=sys.stderr)
        df_30m = None
    has_m30 = df_30m is not None and len(df_30m) > 0

    m30_by_date: dict[str, list] = defaultdict(list)
    if has_m30:
        for _, r in df_30m.iterrows():
            dstr, tstr = str(r["day"]).split(" ")
            y, mo, d = map(int, dstr.split("-"))
            hh, mm = map(int, tstr.split(":")[:2])
            m30_by_date[dstr].append(make_klu(
                CTime(y, mo, d, hh, mm), r["open"], r["high"], r["low"],
                r["close"], r["volume"], r.get("amount", 0.0)))

    config = CChanConfig({
        "bi_strict": True,
        "trigger_step": True,
        "divergence_rate": float("inf"),
        "bsp2_follow_1": False,
        "bsp3_follow_1": False,
        "min_zs_cnt": 0,
        "bs1_peak": False,
        "macd_algo": "peak",
        "bs_type": "1,2,3a,1p,2s,3b",
        "print_warning": False,
        "zs_algo": "normal",
        "kl_data_check": False,
    })
    lv_list = [KL_TYPE.K_DAY, KL_TYPE.K_30M] if has_m30 else [KL_TYPE.K_DAY]
    chan = CChan(code=symbol, data_src=DATA_SRC.AKSHARE, lv_list=lv_list,
                 config=config, autype=AUTYPE.QFQ)

    for _, r in df_day.iterrows():
        d = r["date"]
        feed = {KL_TYPE.K_DAY: [make_klu(
            CTime(d.year, d.month, d.day, 0, 0), r["open"], r["high"],
            r["low"], r["close"], r["volume"], r.get("amount", 0.0),
            r.get("turnover", 0.0))]}
        key = f"{d.year:04d}-{d.month:02d}-{d.day:02d}"
        if has_m30 and key in m30_by_date:
            feed[KL_TYPE.K_30M] = m30_by_date[key]
        chan.trigger_load(feed)

    day = _level_dict(chan[0])
    m30 = _level_dict(chan[1]) if has_m30 else None

    parts = []
    ld = day["latest_bsp"]
    if ld:
        parts.append(f"日线最新买卖点 {ld['date']} {ld['type_label']} @{ld['price']}")
    else:
        parts.append("日线暂无买卖点")
    if m30 and m30["latest_bsp"]:
        lm = m30["latest_bsp"]
        parts.append(f"30分钟最新买卖点 {lm['date']} {lm['type_label']} @{lm['price']}")
    summary = "；".join(parts)

    divergence = {"flag": None, "text": ""}
    if ld and m30 and m30["latest_bsp"]:
        lm = m30["latest_bsp"]
        if ld["is_buy"] != lm["is_buy"]:
            divergence = {"flag": True,
                          "text": (f"大小级别背离：日线最新为"
                                   f"{'买点' if ld['is_buy'] else '卖点'}、"
                                   f"30分钟最新为{'买点' if lm['is_buy'] else '卖点'}，"
                                   f"方向相反")}
        else:
            divergence = {"flag": False,
                          "text": ("大小级别同向：日线与30分钟最新买卖点均为"
                                   f"{'买点' if ld['is_buy'] else '卖点'}方向")}

    return {"available": True, "engine": "chan.py 多级别联立（日线+30分钟）",
            "levels": {"day": day, "m30": m30},
            "latest_summary": summary, "divergence": divergence}


def main() -> None:
    t0 = time.time()
    symbol = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        res = run(symbol)
    except Exception as e:  # noqa: BLE001
        res = {"available": False, "error": f"{type(e).__name__}: {str(e)[:200]}"}
    res["compute_s"] = round(time.time() - t0, 1)
    print(json.dumps(res, ensure_ascii=False))


if __name__ == "__main__":
    main()
