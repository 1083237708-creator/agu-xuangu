"""全市场广度（沪深京三市）：新浪全市场快照自算涨跌家数。

口径：AKShare stock_zh_a_spot_sina（新浪全市场实时快照，含北交所），
按涨跌幅正负统计 up/down/flat。行数不足 MIN_ROWS 判定源异常、返回
None，绝不用残缺数据冒充全市场。供盘后情绪（app/sentiment）与日构建
枚举全市场名单使用；盘中快照的广度走腾讯批量行情同一批拉取
（tools/build_intraday，含北交所代码表时同为三市口径），两条路线
口径同为全市场、来源不同、各自在产物里标注。
"""
from __future__ import annotations

MIN_ROWS = 4500

CALIBER = "全市场（沪深京）"
SOURCE = "新浪全市场快照（AKShare stock_zh_a_spot_sina）自算"


def full_market_breadth() -> dict | None:
    """{total, up, down, flat, up_ratio, caliber, source}；失败返回 None。"""
    try:
        import akshare as ak
        import pandas as pd

        df = ak.stock_zh_a_spot_sina()
        if df is None or len(df) < MIN_ROWS:
            return None
        chg = pd.to_numeric(df["涨跌幅"], errors="coerce").dropna()
        if len(chg) < MIN_ROWS:
            return None
        up = int((chg > 0).sum())
        down = int((chg < 0).sum())
        total = int(len(chg))
        return {"total": total, "up": up, "down": down,
                "flat": total - up - down,
                "up_ratio": round(up / total * 100, 1),
                "caliber": CALIBER, "source": SOURCE}
    except Exception:  # noqa: BLE001
        return None
