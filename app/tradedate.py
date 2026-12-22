"""交易日日期闸门 + 涨停池内容回验（2026-12-22「昨池标今日」事故防再犯）。

事故：盘前（08:26 CST）构建时，东财涨停池按「今日」请求返回的是昨日
池内容，旧代码把请求日期直接写成数据日期（eff），昨日 86 只池被标成
今日。用户定版：收盘立马更新、旧数据不许冒充今日。

三道闸（mood / sentiment / intraday / sector 共用，口径与
tools/build_site._expected_trade_date 一致，该函数已改为委托本模块）：
1. 预期交易日闸门：Asia/Shanghai 工作日且 ≥09:25 才算「今日」，
   盘前/周末预期 = 上一工作日，绝不先请求今日再贴今日标签。
   （法定节假日无免费日历源，靠第 2 道内容回验兜底。）
2. 池内容回验：请求某日池后，必须再请求上一工作日池比对——代码集
   与封板签名（连板数/首次封板时间）完全相同 ⇒ 源把上一交易日池
   冒充了请求日，eff 回退到上一工作日并继续向前回验，直到内容
   不同（真正的那一天）或回溯耗尽。回验不到（上一日池取不到）
   标 verified=False，调用方不得据此写「今日」历史条目。
3. 时区统一 Asia/Shanghai：禁止 date.today()/datetime.now() 裸用
   （Actions 为 UTC，裸用会把盘后误判成未开盘、把日期差一天）。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

CST = ZoneInfo("Asia/Shanghai")
OPEN_MIN = 9 * 60 + 25  # 09:25 竞价结束，今日池自此才可能存在


def now_cst(now: datetime | None = None) -> datetime:
    """统一 CST 当前时间。传入 naive datetime 按 CST 墙钟理解
    （与 build_site 旧范式兼容）；aware 的换算到 CST。"""
    if now is None:
        return datetime.now(CST)
    if now.tzinfo is None:
        return now.replace(tzinfo=CST)
    return now.astimezone(CST)


def prev_weekday(d: date) -> date:
    d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def expected_trade_date(now: datetime | None = None) -> date:
    """预期交易日：CST 工作日且已过 09:25 → 今天；否则上一工作日。

    盘中/收盘后 = 今日（收盘后即今日定版）；盘前/周末 = 上一工作日。
    节假日不在此处理（无免费日历源），由池内容回验兜底。
    """
    n = now_cst(now)
    d = n.date()
    if d.weekday() < 5 and (n.hour * 60 + n.minute) >= OPEN_MIN:
        return d
    return prev_weekday(d)


def _norm_fbt(v) -> str:
    """首次封板时间归一：AKShare '093000'/push2ex 93000/'09:30:00'
    统一成 6 位数字串；缺失返回 ''。"""
    s = "".join(ch for ch in str(v or "") if ch.isdigit())
    return s.zfill(6) if s else ""


def pool_fingerprint(rows) -> frozenset:
    """涨停池内容指纹：{(代码, 连板数, 首次封板时间)}。

    只用跨通道（AKShare/push2ex）口径一致的字段；封板资金/涨跌幅
    在盘中会变、两通道取整也不同，不进指纹，避免误判「不同日」。
    """
    out = set()
    for r in rows or []:
        code = str(r.get("code") or "").strip().zfill(6)
        if not code.strip("0"):
            continue
        try:
            lbc = int(r.get("lbc") or 0)
        except (TypeError, ValueError):
            lbc = 0
        out.add((code, lbc, _norm_fbt(r.get("fbt"))))
    return frozenset(out)


def pools_same_content(rows_a, rows_b) -> bool:
    """两池是否同一交易日内容：代码集相同且封板签名相同。

    代码集相同但封板时间全缺失时退化为代码集+连板数比对（指纹
    本身即含连板数）；任一为空返回 False（空池不构成「相同」证据，
    由调用方按缺失处理）。
    """
    fa, fb = pool_fingerprint(rows_a), pool_fingerprint(rows_b)
    if not fa or not fb:
        return False
    return fa == fb


def resolve_pool(fetch, rows_of, now: datetime | None = None,
                 max_back_weekdays: int = 8):
    """按预期交易日取池并回验，返回 (payload, eff_date|None, meta)。

    fetch(d: date) -> payload|None：按日期取池（payload 形态由调用方
    定，rows_of(payload) -> 涨停行 list，空/None 视为该日无池）。
    meta: {expected_date, eff_date, stale, verified, note}
      stale    eff 不是 CST 今日（盘前/周末/节假日/源滞后）即 True，
               页面与 JSON 必须明示，不得标今日。
      verified 已与上一工作日池比对且内容不同（确为 eff 日池）；
               上一日池取不到或回溯耗尽时 False。
    """
    n = now_cst(now)
    today = n.date()
    exp = expected_trade_date(n)
    cache: dict[date, object] = {}

    def get(d: date):
        if d not in cache:
            try:
                cache[d] = fetch(d)
            except Exception:  # noqa: BLE001
                cache[d] = None
        return cache[d]

    def rows(d: date):
        p = get(d)
        if p is None:
            return []
        try:
            return rows_of(p) or []
        except Exception:  # noqa: BLE001
            return []

    # 从预期日向前找第一个非空池（节假日/源滞后时逐日回退）
    cand = exp
    payload = None
    for _ in range(max_back_weekdays + 1):
        if rows(cand):
            payload = get(cand)
            break
        cand = prev_weekday(cand)
    if payload is None:
        return None, None, {
            "expected_date": exp.isoformat(), "eff_date": None,
            "stale": True, "verified": False,
            "note": (f"预期交易日 {exp.isoformat()} 起向前 "
                     f"{max_back_weekdays} 个工作日涨停池均未取到，"
                     "本轮标缺失、不标今日"),
        }

    # 内容回验：与上一工作日池相同 ⇒ 源拿上一交易日池冒充请求日，
    # eff 回退并继续比对（节假日连休时逐日退到真正交易日）。
    verified = False
    rolled = []
    for _ in range(max_back_weekdays + 1):
        prev = prev_weekday(cand)
        prev_rows = rows(prev)
        if not prev_rows:
            # 上一日池取不到：无法证明不是冒充。重试一次防瞬时失败，
            # 仍空则 verified=False（不写今日历史、明示未回验）。
            cache.pop(prev, None)
            prev_rows = rows(prev)
            if not prev_rows:
                break
        if pools_same_content(rows(cand), prev_rows):
            rolled.append(cand.isoformat())
            cand = prev
            payload = get(cand) or payload
            continue
        verified = True
        break

    stale = cand < today
    notes = []
    if rolled:
        notes.append(
            f"请求 {'/'.join(rolled)} 池与上一交易日内容完全相同"
            f"（代码集+封板时间一致），判定为旧池冒充，"
            f"数据日回退为 {cand.isoformat()}")
    if cand < exp:
        notes.append(f"预期交易日 {exp.isoformat()} 池未取到/未更新，"
                     f"实际数据日 {cand.isoformat()}（stale）")
    elif stale:
        notes.append(f"盘前/休市时段，数据日为上一交易日 "
                     f"{cand.isoformat()}（stale，非今日）")
    if not verified:
        notes.append("上一交易日池未取到，池日期未完成内容回验"
                     "（verified=false，不写今日历史）")
    return payload, cand, {
        "expected_date": exp.isoformat(), "eff_date": cand.isoformat(),
        "stale": stale, "verified": verified,
        "note": "；".join(notes),
    }
