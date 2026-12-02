"""数据层：日线 K 线（腾讯为主源，AKShare 备胎）+ 本地文件缓存。

数据源全部免费、无需 token：腾讯 ifzq / 新浪（经 AKShare）。
代码格式：带前缀 sh600000 / sz000001 / sz002685；裸 6 位数字自动补前缀
（6 开头→sh，0/3 开头→sz）。指数请用带前缀形式，如 sh000001。
"""
from __future__ import annotations

import os
import time

import pandas as pd
import requests

CACHE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "cache")
os.makedirs(CACHE_DIR, exist_ok=True)
CACHE_TTL = 6 * 3600  # 缓存 6 小时
_HEADERS = {"Referer": "https://gu.qq.com/", "User-Agent": "Mozilla/5.0"}


def normalize(code: str) -> str:
    code = str(code).strip().lower()
    if code.startswith(("sh", "sz", "bj")):
        return code
    if code.startswith("6"):
        return "sh" + code
    return "sz" + code


def _tencent_kline(symbol: str, count: int = 400) -> pd.DataFrame:
    hosts = ["https://web.ifzq.gtimg.cn", "https://ifzq.gtimg.cn",
             "https://proxy.finance.qq.com/ifzqgtimg"]
    last_err = None
    for host in hosts:
        try:
            r = requests.get(f"{host}/appstock/app/fqkline/get",
                             params={"param": f"{symbol},day,,,{count},qfq"},
                             headers=_HEADERS, timeout=15)
            payload = r.json()
            node = (payload.get("data") or {}).get(symbol) or {}
            rows = node.get("qfqday") or node.get("day") or []
            if not rows:
                raise RuntimeError("空数据")
            rows = [r[:6] for r in rows]  # 个别股票行带第 7 字段，只取前 6 列
            df = pd.DataFrame(rows, columns=["date", "open", "close", "high", "low", "volume"])
            df["date"] = pd.to_datetime(df["date"])
            for c in ["open", "close", "high", "low", "volume"]:
                df[c] = pd.to_numeric(df[c], errors="coerce")
            return df.dropna().reset_index(drop=True)
        except Exception as e:  # noqa: BLE001
            last_err = e
    raise RuntimeError(f"腾讯K线三入口均失败: {last_err}")


def _akshare_kline(symbol: str, count: int = 400) -> pd.DataFrame:
    import akshare as ak

    _cols = ["date", "open", "close", "high", "low", "volume"]
    if symbol in ("sh000001", "sh000016", "sh000300", "sh000905", "sz399001", "sz399006"):
        try:
            raw = ak.stock_zh_index_daily(symbol=symbol)
        except KeyError:
            return pd.DataFrame(columns=_cols)
        if raw is None or len(raw) == 0:
            # 无数据（如从未上市交易的空壳代码）：返回带列名的空表，
            # 由 get_bars 统一抛「数据不足（0 根）」，不要在这里 KeyError
            return pd.DataFrame(columns=_cols)
        df = raw[_cols].copy()
    else:
        # akshare >=1.20.46：stock_zh_a_daily 已更名为 stock_zh_a_hist_sina（新浪源，中文列名）
        try:
            raw = ak.stock_zh_a_hist_sina(symbol=symbol, adjust="qfq")
        except KeyError:
            # akshare 内部解析新浪空响应（空壳代码无任何历史数据）时以
            # KeyError('date') 失败；归一化为 0 根空表，交 get_bars 收口
            return pd.DataFrame(columns=_cols)
        if raw is None or len(raw) == 0:
            # 同上：空壳代码新浪返回空响应，归一化为 0 根空表
            return pd.DataFrame(columns=_cols)
        rename = {"日期": "date", "开盘": "open", "收盘": "close", "最高": "high",
                  "最低": "low", "成交量": "volume"}
        raw = raw.rename(columns=rename)
        df = raw[["date", "open", "close", "high", "low", "volume"]].copy()
    df["date"] = pd.to_datetime(df["date"])
    return df.tail(count).reset_index(drop=True)


def get_bars(code: str, count: int = 400, use_cache: bool = True) -> pd.DataFrame:
    """取日线 DataFrame：date/open/close/high/low/volume（前复权），按日期升序。"""
    symbol = normalize(code)
    cache_file = os.path.join(CACHE_DIR, f"{symbol}.csv")
    if use_cache and os.path.exists(cache_file) and time.time() - os.path.getmtime(cache_file) < CACHE_TTL:
        df = pd.read_csv(cache_file, parse_dates=["date"])
        if len(df) >= 60:
            return df.tail(count).reset_index(drop=True)
    try:
        df = _tencent_kline(symbol, count)
        source = "tencent"
    except Exception:
        df = _akshare_kline(symbol, count)
        source = "akshare"
    if len(df) < 30:
        raise RuntimeError(f"{symbol} 数据不足（{len(df)} 根）")
    df.attrs["source"] = source
    try:
        df.to_csv(cache_file, index=False)
    except Exception:
        pass
    return df


_NAME_CACHE: dict[str, str] = {}


def get_name(code: str) -> str:
    symbol = normalize(code)
    if symbol in _NAME_CACHE:
        return _NAME_CACHE[symbol]
    name = symbol
    try:
        r = requests.get(f"https://qt.gtimg.cn/q={symbol}", headers=_HEADERS, timeout=10)
        text = r.content.decode("gbk", errors="ignore")
        parts = text.split("~")
        if len(parts) > 1 and parts[1]:
            name = parts[1]
    except Exception:
        pass
    _NAME_CACHE[symbol] = name
    return name


def json_cache_get(key: str, ttl: float):
    """v2 共享文件缓存：读 CACHE_DIR/v2_<key>.json，未过期返回 data，否则 None。

    建站时由主进程先预热（情绪/外围/板块资金等全市场数据），多进程 worker
    只读不写，避免 3126 只股票重复拉同一份全市场数据。
    """
    import json

    path = os.path.join(CACHE_DIR, f"v2_{key}.json")
    try:
        if os.path.exists(path) and time.time() - os.path.getmtime(path) < ttl:
            with open(path, encoding="utf-8") as f:
                return json.load(f).get("data")
    except Exception:  # noqa: BLE001
        pass
    return None


def json_cache_set(key: str, data) -> None:
    import json

    path = os.path.join(CACHE_DIR, f"v2_{key}.json")
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"ts": time.time(), "data": data}, f, ensure_ascii=False)
    except Exception:  # noqa: BLE001
        pass


def spot_snapshot() -> pd.DataFrame:
    """全市场实时快照（新浪源，经 AKShare），用于选股候选池。"""
    import akshare as ak

    try:
        return ak.stock_zh_a_spot_sina()  # akshare >=1.20.46 改名
    except AttributeError:
        return ak.stock_zh_a_spot()
