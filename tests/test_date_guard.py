"""「昨池标今日」日期冒充回归测试（2026-12-22 事故）。

场景：12-22 08:26 盘前构建，东财按今日请求返回 12-21 池内容，
旧代码把 86 只昨日池标 date=2026-12-22。修复后必须：
盘前 eff=上一交易日标 stale；盘中源冒充时内容回验回退；
正常今日池 eff=今日；history 未回验不写、未来条目剔除。
运行：.venv/bin/python -m unittest tests.test_date_guard -v
"""
from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timezone
from unittest import mock
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

CST = ZoneInfo("Asia/Shanghai")
PREOPEN = datetime(2026, 12, 22, 8, 26, tzinfo=CST)   # 周二盘前（事故时刻）
INTRADAY = datetime(2026, 12, 22, 10, 0, tzinfo=CST)
AFTER_CLOSE = datetime(2026, 12, 22, 15, 20, tzinfo=CST)


def zt_rows(seed: int, n: int = 5) -> list[dict]:
    return [{"code": f"{600000 + seed * 100 + i:06d}", "name": f"股{i}",
             "chg": 10.0, "lbc": 1 + (i % 3), "fund": 1e8,
             "fbt": f"09{30 + i:02d}00", "industry": "测试",
             "zbc": 0, "ylbc": 1}
            for i in range(n)]


def mood_pools(seed: int) -> dict:
    return {"zt": zt_rows(seed), "zb": [], "dt_n": 3,
            "prev": [], "source": "test"}


def sent_pools(seed: int) -> dict:
    rows = zt_rows(seed)
    return {"zt": {"rows": rows, "tc": len(rows)},
            "zb": {"rows": [], "tc": 0},
            "dt": {"rows": [], "tc": 3},
            "prev": {"rows": [], "tc": 0}}


# 12-18 周五 seed=1，12-21 周一 seed=2，12-22 周二 seed=3
SEED = {"20261218": 1, "20261221": 2, "20261222": 3}


def fetch_mood_normal(ds: str):
    return mood_pools(SEED[ds]) if ds in SEED else None


def fetch_mood_stale_today(ds: str):
    """源冒充：请求 12-22 返回 12-21 内容。"""
    if ds == "20261222":
        return mood_pools(2)
    return fetch_mood_normal(ds)


def fetch_sent_normal(ds: str):
    return sent_pools(SEED.get(ds, 9))


def fetch_sent_stale_today(ds: str):
    if ds == "20261222":
        return sent_pools(2)
    return fetch_sent_normal(ds)


class TestExpectedTradeDate(unittest.TestCase):
    def test_preopen_is_prev_weekday(self):
        from app.tradedate import expected_trade_date
        self.assertEqual(expected_trade_date(PREOPEN).isoformat(),
                         "2026-12-21")

    def test_intraday_and_close_is_today(self):
        from app.tradedate import expected_trade_date
        self.assertEqual(expected_trade_date(INTRADAY).isoformat(),
                         "2026-12-22")
        self.assertEqual(expected_trade_date(AFTER_CLOSE).isoformat(),
                         "2026-12-22")

    def test_weekend_and_utc_conversion(self):
        from app.tradedate import expected_trade_date
        sat = datetime(2026, 12, 26, 12, 0, tzinfo=CST)
        self.assertEqual(expected_trade_date(sat).isoformat(),
                         "2026-12-25")
        # Actions 为 UTC：01:30 UTC = 09:30 CST，已开盘算今日
        utc = datetime(2026, 12, 22, 1, 30, tzinfo=timezone.utc)
        self.assertEqual(expected_trade_date(utc).isoformat(),
                         "2026-12-22")
        # 16:30 UTC = 次日 00:30 CST，预期仍是 12-22（上一工作日）
        utc2 = datetime(2026, 12, 22, 16, 30, tzinfo=timezone.utc)
        self.assertEqual(expected_trade_date(utc2).isoformat(),
                         "2026-12-22")


class TestMoodFindPools(unittest.TestCase):
    def test_preopen_yesterday_pool_not_labeled_today(self):
        from app.mood import _find_pools
        pools, eff, meta = _find_pools(now=PREOPEN,
                                       fetch_fn=fetch_mood_stale_today)
        self.assertIsNotNone(pools)
        self.assertEqual(eff, "2026-12-21")
        self.assertTrue(meta["stale"])
        self.assertTrue(meta["verified"])
        self.assertEqual(meta["expected_date"], "2026-12-21")

    def test_intraday_stale_pool_rolled_back_by_content(self):
        from app.mood import _find_pools
        pools, eff, meta = _find_pools(now=INTRADAY,
                                       fetch_fn=fetch_mood_stale_today)
        self.assertEqual(eff, "2026-12-21")
        self.assertTrue(meta["stale"])
        self.assertTrue(meta["verified"])
        self.assertIn("冒充", meta["note"])

    def test_normal_today_pool_is_today(self):
        from app.mood import _find_pools
        pools, eff, meta = _find_pools(now=AFTER_CLOSE,
                                       fetch_fn=fetch_mood_normal)
        self.assertEqual(eff, "2026-12-22")
        self.assertFalse(meta["stale"])
        self.assertTrue(meta["verified"])


class TestMoodHistoryGuard(unittest.TestCase):
    def _build(self, now, fetch_fn, prev_doc):
        import app.mood as mood

        thermo = {"temp": 50, "stage": "中性", "zt_n": 5,
                  "zb_rate": 10.0, "zb_codes_today": ["600001"]}
        valuation = {"erp": {"erp": 3.0},
                     "fear_greed": {"score": 50.0},
                     "erp_seed": [], "margin_ratio_today": 8.0}
        with mock.patch.object(mood, "_build_thermo",
                               return_value=dict(thermo)), \
                mock.patch.object(mood, "_margin_series",
                                  return_value=[]), \
                mock.patch.object(mood, "_build_valuation",
                                  return_value=dict(valuation)), \
                mock.patch.object(mood, "_build_extras",
                                  return_value={}):
            return mood.build_mood_doc(prev_doc=prev_doc, now=now,
                                       pool_fetch=fetch_fn)

    def test_preopen_purges_polluted_today_entry(self):
        prev = {"history": {"days": [
            {"date": "2026-12-21", "temp": 40, "stage": "低迷",
             "zt_n": 86, "zb_rate": 20.0, "erp": None, "fg": None,
             "margin_ratio": None, "nh_ratio": None},
            # 旧冒充残留：12-21 池被写成 12-22 条目
            {"date": "2026-12-22", "temp": 40, "stage": "低迷",
             "zt_n": 86, "zb_rate": 20.0, "erp": None, "fg": None,
             "margin_ratio": None, "nh_ratio": None},
        ]}}
        doc = self._build(PREOPEN, fetch_mood_stale_today, prev)
        self.assertEqual(doc["date"], "2026-12-21")
        self.assertTrue(doc["stale"])
        dates = [d["date"] for d in doc["history"]["days"]]
        self.assertNotIn("2026-12-22", dates)
        self.assertIn("2026-12-21", dates)
        self.assertTrue(any("剔除未来日期" in m
                            for m in doc["missing"]))

    def test_unverified_today_not_written_to_history(self):
        def fetch(ds):
            # 今日有池，上一交易日池取不到 → 无法回验
            return mood_pools(3) if ds == "20261222" else None
        doc = self._build(INTRADAY, fetch, prev_doc=None)
        self.assertEqual(doc["date"], "2026-12-22")
        self.assertFalse(doc["verified"])
        self.assertFalse(doc["history_written"])
        dates = [d["date"] for d in doc["history"]["days"]]
        self.assertNotIn("2026-12-22", dates)

    def test_normal_today_written(self):
        doc = self._build(AFTER_CLOSE, fetch_mood_normal, prev_doc=None)
        self.assertEqual(doc["date"], "2026-12-22")
        self.assertFalse(doc["stale"])
        self.assertTrue(doc["history_written"])
        dates = [d["date"] for d in doc["history"]["days"]]
        self.assertIn("2026-12-22", dates)


class TestSentimentAndIntraday(unittest.TestCase):
    def test_sentiment_stale_pool_rolled_back(self):
        from app.sentiment import compute_sentiment
        out = compute_sentiment(now=INTRADAY,
                                fetch_fn=fetch_sent_stale_today,
                                breadth_fn=lambda: None)
        self.assertEqual(out["date"], "2026-12-21")
        self.assertTrue(out["stale"])
        self.assertTrue(out["verified"])

    def test_sentiment_normal_today(self):
        from app.sentiment import compute_sentiment
        out = compute_sentiment(now=AFTER_CLOSE,
                                fetch_fn=fetch_sent_normal,
                                breadth_fn=lambda: None)
        self.assertEqual(out["date"], "2026-12-22")
        self.assertFalse(out["stale"])

    def test_sentiment_no_pool_date_missing_not_today(self):
        from app.sentiment import compute_sentiment
        empty = lambda ds: {"zt": {"rows": [], "tc": 0},  # noqa: E731
                            "zb": {"rows": [], "tc": 0},
                            "dt": {"rows": [], "tc": 0},
                            "prev": {"rows": [], "tc": 0}}
        out = compute_sentiment(now=INTRADAY, fetch_fn=empty,
                                breadth_fn=lambda: None)
        self.assertIsNone(out["date"])
        self.assertTrue(out["stale"])

    def test_intraday_stale_pool_rolled_back(self):
        import build_intraday as bi
        out = bi._intraday_sentiment(now=INTRADAY,
                                     fetch_fn=fetch_sent_stale_today)
        self.assertEqual(out["date"], "2026-12-21")
        self.assertTrue(out["stale"])
        self.assertTrue(out["verified"])

    def test_intraday_preopen_is_yesterday(self):
        import build_intraday as bi
        out = bi._intraday_sentiment(now=PREOPEN,
                                     fetch_fn=fetch_sent_stale_today)
        self.assertEqual(out["date"], "2026-12-21")
        self.assertTrue(out["stale"])

    def test_intraday_normal_today(self):
        import build_intraday as bi
        out = bi._intraday_sentiment(now=AFTER_CLOSE,
                                     fetch_fn=fetch_sent_normal)
        self.assertEqual(out["date"], "2026-12-22")
        self.assertFalse(out["stale"])


class TestNationalTeamDates(unittest.TestCase):
    CAL = ["2026-12-18", "2026-12-21", "2026-12-22"]

    def test_sz_same_snapshot_not_labeled_today(self):
        from app.national_team import _sz_assign_date
        hist = {"159919": {"2026-12-21": 100.0}}
        assign, meta = _sz_assign_date(
            {"159919": 100.0}, hist, self.CAL,
            sse_dates={"2026-12-22"}, now=AFTER_CLOSE)
        self.assertIsNone(assign)
        self.assertEqual(meta["sz_date"], "2026-12-21")
        self.assertTrue(meta["stale"])

    def test_sz_changed_but_sse_unpublished_not_labeled_today(self):
        from app.national_team import _sz_assign_date
        hist = {"159919": {"2026-12-21": 100.0}}
        assign, meta = _sz_assign_date(
            {"159919": 110.0}, hist, self.CAL,
            sse_dates={"2026-12-21"}, now=AFTER_CLOSE)
        self.assertIsNone(assign)
        self.assertFalse(meta["verified"])
        self.assertTrue(meta["stale"])

    def test_sz_changed_and_sse_published_labeled_today(self):
        from app.national_team import _sz_assign_date
        hist = {"159919": {"2026-12-21": 100.0}}
        assign, meta = _sz_assign_date(
            {"159919": 110.0}, hist, self.CAL,
            sse_dates={"2026-12-21", "2026-12-22"}, now=AFTER_CLOSE)
        self.assertEqual(assign, "2026-12-22")
        self.assertFalse(meta["stale"])

    def test_sz_preopen_assigns_yesterday(self):
        from app.national_team import _sz_assign_date
        hist = {"159919": {"2026-12-18": 90.0}}
        assign, meta = _sz_assign_date(
            {"159919": 100.0}, hist, self.CAL,
            sse_dates={"2026-12-21"}, now=PREOPEN)
        self.assertEqual(assign, "2026-12-21")
        self.assertTrue(meta["stale"])  # 非今日，明示

    def test_citic_stale_rank_rolled_back(self):
        import pandas as pd

        from app.national_team import build_citic_futures

        def df_of(seed):
            return pd.DataFrame([{
                "variety": "IF", "long_party_name": "中信期货(代客)",
                "long_open_interest": 1000 + seed,
                "long_open_interest_chg": 10,
                "short_party_name": "中信期货(代客)",
                "short_open_interest": 2000 + seed,
                "short_open_interest_chg": 20}])

        def fetch(ds):
            if ds == "20261222":
                return df_of(2)  # 冒充：今日请求返回昨日排名
            return df_of(SEED.get(ds, 9))

        out = build_citic_futures(now=INTRADAY, fetch_fn=fetch)
        self.assertTrue(out["source_ok"])
        self.assertEqual(out["date"], "2026-12-21")
        self.assertTrue(out["stale"])
        self.assertTrue(out["verified"])

    def test_kept_modules_do_not_refresh_top_generated_at(self):
        import tempfile

        import build_national_team as bnt
        prev = {"generated_at": "2026-12-21 20:00",
                "etf_flows": {"source_ok": True, "date": "2026-12-21"},
                "citic": {"source_ok": True, "date": "2026-12-21"},
                "holdings": {"source_ok": True, "period": "2026-09-30"}}
        failed = {m: {"source_ok": False, "note": "fail"}
                  for m in bnt.MODULES}
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(bnt, "_load_prev", return_value=prev), \
                mock.patch("app.national_team.build_national_team",
                           return_value=dict(failed)):
            doc = bnt.build(td)
        self.assertEqual(doc["generated_at"], "2026-12-21 20:00")
        self.assertIn("checked_at", doc)
        self.assertEqual(sorted(doc["kept_from_prev"]),
                         sorted(bnt.MODULES))
        for m in bnt.MODULES:
            self.assertTrue(doc[m]["kept_from_prev"])
            self.assertTrue(doc[m]["stale"])


if __name__ == "__main__":
    unittest.main()
