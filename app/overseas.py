"""外围市场（v2 新增）：隔夜全球快照 + 板块顺风/逆风映射，全部免费源。

数据源：新浪财经全球行情（hq.sinajs.cn，本机实测可用；腾讯美股口径超时率高，
故以新浪为主源）。字段口径：
- 美股指数 gb_*：[1] 现价、[2] 涨跌幅%（道指/纳指/标普/费城半导体/中概金龙 HXC）
- 富时 A50 期货 hf_CHA50CFD：[0] 最新价、[7] 昨收，自算涨跌幅
- 日经 znb_NKY：[1] 现价、[3] 涨跌幅%；恒生 rt_hkHSI：[6] 现价、[8] 涨跌幅%
任一品种拉不到 → 该项缺失并标注，不编造。

板块映射（经验映射，写死在此并注明：基于产业链与指数成分的常识对应，
非统计拟合）：同花顺行业 → 驱动指数（费半/纳指/A50/恒生）。
标签阈值（经验值）：驱动指数涨跌幅 ≥+1.0% 顺风、≤-1.0% 逆风（A50 用 ±0.5%，
因其隔夜波动通常更小），其余中性。
"""
from __future__ import annotations

import re
from datetime import datetime
from zoneinfo import ZoneInfo

_TZ = ZoneInfo("Asia/Shanghai")

import requests

from . import data as data_mod

_H = {"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn/"}
CACHE_TTL = 6 * 3600

# 同花顺行业名（去罗马数字后缀后的基名）→ 驱动指数键
SECTOR_DRIVER = {
    # 费城半导体 → 半导体链 / CPO / 光模块 / 消费电子
    "半导体": "sox", "元件": "sox", "光学光电子": "sox", "消费电子": "sox",
    "通信设备": "sox", "电子化学品": "sox", "其他电子": "sox", "集成电路": "sox",
    # 纳斯达克 → AI 算力 / 软件 / 互联网
    "计算机设备": "nasdaq", "软件开发": "nasdaq", "IT服务": "nasdaq",
    "通信服务": "nasdaq", "自动化设备": "nasdaq", "军工电子": "nasdaq",
    "互联网电商": "nasdaq", "游戏": "nasdaq", "文化传媒": "nasdaq",
    # 富时 A50 → 权重蓝筹
    "银行": "a50", "证券": "a50", "保险": "a50", "白酒": "a50",
    "白色家电": "a50", "房地产开发": "a50", "食品加工": "a50",
    "饮料制造": "a50", "煤炭开采加工": "a50", "石油加工贸易": "a50",
    "建筑装饰": "a50", "水泥": "a50", "钢铁": "a50", "乘用车": "a50",
    # 恒生 → 港股映射重的医药/汽车
    "化学制药": "hsi", "生物制品": "hsi", "汽车整车": "hsi", "医疗器械": "hsi",
}
DRIVER_NAMES = {"sox": "费城半导体", "nasdaq": "纳斯达克", "a50": "富时A50期货",
                "hsi": "恒生指数"}
THRESH = {"sox": 1.0, "nasdaq": 1.0, "a50": 0.5, "hsi": 1.0}

_ITEMS = [("dji", "道琼斯"), ("nasdaq", "纳斯达克"), ("spx", "标普500"),
          ("sox", "费城半导体"), ("hxc", "中概金龙"), ("a50", "富时A50期货"),
          ("nikkei", "日经225"), ("hsi", "恒生指数")]


def _fetch_sina() -> dict:
    lst = "gb_dji,gb_ixic,gb_inx,gb_sox,gb_hxc,hf_CHA50CFD,znb_NKY,rt_hkHSI"
    r = requests.get(f"https://hq.sinajs.cn/list={lst}", headers=_H, timeout=15)
    text = r.content.decode("gbk", errors="ignore")
    raw = {}
    for m in re.finditer(r'hq_str_(\w+)="([^"]*)"', text):
        raw[m.group(1)] = m.group(2).split(",")
    items = {}

    def gb(key, name):
        p = raw.get(key)
        if p and len(p) > 2:
            try:
                items[name] = {"price": float(p[1]), "chg": float(p[2])}
            except Exception:  # noqa: BLE001
                pass

    gb("gb_dji", "dji")
    gb("gb_ixic", "nasdaq")
    gb("gb_inx", "spx")
    gb("gb_sox", "sox")
    gb("gb_hxc", "hxc")
    p = raw.get("hf_CHA50CFD")
    if p and len(p) > 7:
        try:
            cur, prev = float(p[0]), float(p[7])
            items["a50"] = {"price": cur, "chg": round((cur / prev - 1) * 100, 2)}
        except Exception:  # noqa: BLE001
            pass
    p = raw.get("znb_NKY")
    if p and len(p) > 3:
        try:
            items["nikkei"] = {"price": float(p[1]), "chg": float(p[3])}
        except Exception:  # noqa: BLE001
            pass
    p = raw.get("rt_hkHSI")
    if p and len(p) > 8:
        try:
            items["hsi"] = {"price": float(p[6]), "chg": float(p[8])}
        except Exception:  # noqa: BLE001
            pass
    return {k: {"name": dict(_ITEMS)[k], **v} for k, v in items.items()}


def _tag(driver: str, chg: float | None) -> str:
    if chg is None:
        return "缺失"
    t = THRESH.get(driver, 1.0)
    return "顺风" if chg >= t else ("逆风" if chg <= -t else "中性")


def sector_tag(industry: str | None, items: dict | None = None) -> dict | None:
    """按经验映射给某同花顺行业打隔夜标签；无映射/无数据返回 None 或缺失标注。"""
    if not industry:
        return None
    base = re.sub(r"[ⅡⅢIV]+$", "", str(industry))
    driver = SECTOR_DRIVER.get(base) or SECTOR_DRIVER.get(str(industry))
    if not driver:
        return None
    if items is None:
        items = get_overseas().get("items", {})
    it = items.get(driver)
    chg = it["chg"] if it else None
    return {"industry": industry, "driver": DRIVER_NAMES[driver],
            "driver_chg": chg, "label": _tag(driver, chg),
            "basis": "经验映射（产业链/指数成分常识对应，非统计拟合）"}


def compute_overseas() -> dict:
    items = _fetch_sina()
    tags = {}
    for ind, drv in SECTOR_DRIVER.items():
        it = items.get(drv)
        tags[ind] = {"driver": DRIVER_NAMES[drv],
                     "driver_chg": it["chg"] if it else None,
                     "label": _tag(drv, it["chg"] if it else None)}
    # 一句话结论：点名最强/最弱驱动与受影响方向
    def f(key):
        it = items.get(key)
        return f"{it['chg']:+.2f}%" if it else "缺失"

    sox, nas, a50 = items.get("sox"), items.get("nasdaq"), items.get("a50")
    bits = []
    if sox:
        bits.append(f"费半 {sox['chg']:+.2f}% → 半导体/CPO/光模块"
                    f"{'顺风' if sox['chg'] >= 1 else ('逆风' if sox['chg'] <= -1 else '中性')}")
    if nas:
        bits.append(f"纳指 {nas['chg']:+.2f}% → AI算力/消费电子"
                    f"{'顺风' if nas['chg'] >= 1 else ('逆风' if nas['chg'] <= -1 else '中性')}")
    if a50:
        bits.append(f"A50 {a50['chg']:+.2f}% → 权重蓝筹"
                    f"{'顺风' if a50['chg'] >= 0.5 else ('逆风' if a50['chg'] <= -0.5 else '中性')}")
    conclusion = ("隔夜：" + "；".join(bits) + "。") if bits else "隔夜外围数据缺失（新浪全球行情未取到）。"
    return {
        "items": items, "conclusion": conclusion, "sector_tags": tags,
        "evidence": [f"{dict(_ITEMS)[k]} {v['chg']:+.2f}%（新浪全球行情）"
                     for k, v in items.items()]
        + ([f"缺失品种：{'、'.join(dict(_ITEMS)[k] for k, _ in _ITEMS if k not in items)}"]
           if len(items) < len(_ITEMS) else []),
        "generated_at": datetime.now(_TZ).strftime("%Y-%m-%d %H:%M"),
        "source": "新浪财经全球行情 hq.sinajs.cn（gb_*/hf_CHA50CFD/znb_NKY/rt_hkHSI）",
    }


def get_overseas(force: bool = False) -> dict:
    if not force:
        cached = data_mod.json_cache_get("overseas", CACHE_TTL)
        if cached:
            return cached
    try:
        out = compute_overseas()
    except Exception as e:  # noqa: BLE001
        return {"items": {}, "conclusion": "隔夜外围数据缺失（拉取失败）。",
                "sector_tags": {}, "evidence": [f"外围拉取失败：{str(e)[:100]}"],
                "generated_at": datetime.now(_TZ).strftime("%Y-%m-%d %H:%M"), "source": "缺失"}
    data_mod.json_cache_set("overseas", out)
    return out


if __name__ == "__main__":
    import json

    print(json.dumps(get_overseas(force=True), ensure_ascii=False, indent=1))
