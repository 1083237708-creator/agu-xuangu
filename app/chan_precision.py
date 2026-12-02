"""缠论精算层（chan.py 多级别联立）：单只股票的深度缠论证据段。

分工：theories 里的 czsc 做全市场快速粗筛；本模块只对单只股票跑
chan.py（Vespa314）日线 + 30 分钟多级别联立，给出双级别最新中枢、
最近买卖点与大小级别背离判断。结果只作独立证据段展示，**不并入
综合评分**（未回测前不动评分权重）。

隔离方式：chan.py 有自己的 .venv（~/workspace/quant-tools/chanpy-src），
本模块以子进程调用其 python 执行 tools/chan_runner.py 并回传 JSON，
避免两个环境的包版本互相污染。喂数走新浪通道外部喂入，不用 chan.py
内置东财源（本机 502）。

降级：环境未部署（如 GitHub Actions）、超时、数据不足一律返回
{"available": False, "note": ...}，不抛异常打断上层。
"""
from __future__ import annotations

import json
import os
import subprocess
import time

from .data import normalize

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUNNER = os.path.join(ROOT, "tools", "chan_runner.py")
CHANPY_HOME = os.environ.get(
    "CHANPY_HOME", os.path.expanduser("~/workspace/quant-tools/chanpy-src"))
_TTL = 6 * 3600  # 与日线缓存同口径：进程内缓存 6 小时
_cache: dict[str, tuple[float, dict]] = {}


def chan_env_available() -> bool:
    """chan.py 环境是否已部署（venv python + 源码入口都在）。"""
    py = os.path.join(CHANPY_HOME, ".venv", "bin", "python")
    return os.path.exists(py) and os.path.exists(os.path.join(CHANPY_HOME, "Chan.py"))


def chan_precision(code: str, timeout: int = 45, use_cache: bool = True) -> dict:
    """返回结构化精算结果；失败/缺失返回 {"available": False, "note": ...}。

    可用时字段：engine / levels{day, m30}（各含 zs 中枢、bsp_recent 最近 5 个
    买卖点、latest_bsp、counts）/ latest_summary 一句话 / divergence
    {flag, text} 大小级别背离 / compute_s 精算耗时 / elapsed_s 含子进程总耗时。
    """
    symbol = normalize(code)
    if use_cache:
        hit = _cache.get(symbol)
        if hit and time.time() - hit[0] < _TTL:
            return hit[1]
    if not chan_env_available():
        return {"available": False, "note": "chan.py 精算环境未部署（缺失）"}
    py = os.path.join(CHANPY_HOME, ".venv", "bin", "python")
    t0 = time.time()
    try:
        proc = subprocess.run(
            [py, RUNNER, symbol], capture_output=True, text=True,
            timeout=timeout, env={**os.environ, "CHANPY_HOME": CHANPY_HOME})
        lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
        res = json.loads(lines[-1])
    except subprocess.TimeoutExpired:
        return {"available": False, "note": f"精算超时（>{timeout}s），已降级缺失"}
    except Exception as e:  # noqa: BLE001
        return {"available": False, "note": f"精算调用失败：{str(e)[:100]}"}
    if not isinstance(res, dict) or not res.get("available"):
        note = res.get("error", "精算无结果") if isinstance(res, dict) else "精算无结果"
        return {"available": False, "note": f"精算无结果：{str(note)[:120]}"}
    res["elapsed_s"] = round(time.time() - t0, 1)
    if use_cache:
        _cache[symbol] = (time.time(), res)
    return res
