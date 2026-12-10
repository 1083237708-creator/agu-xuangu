#!/usr/bin/env python3
"""论坛栏数据构建：forum.json（人物静态资料 + 龙虎榜席位近5日记录）。

人物/分组/徽章/口径与血洗上证工作台论坛栏一致，静态资料在
tools/forum_people.json（2026-12-10 调研底稿 forum-traders-ashare.md）。
席位记录抓看盘吧龙虎榜「知名游资」汇总表（kanpanba.com/lhb/日期，
免登录 SSR 页），只取龙虎榜派 10 位，近 5 个交易日；解析口径与
工作台服务端一致。席位对应真人是市场俗称、非官方确认；仅上榜
个股当日买卖、非完整持仓；逐股只列净额，买入/卖出总额该源未
拆分·缺失，不由净额反推。抓取全失败时回退到线上已发布 forum.json
的席位数据并标 stale；再失败则如实标缺失，绝不编造。
"""
import argparse
import datetime
import json
import os
import re
import sys
import urllib.request

PERSONS = ["章盟主", "赵老哥", "方新侠", "陈小群", "作手新一",
           "呼家楼", "余哥", "92科比", "瑞鹤仙", "小鳄鱼"]
PREV_URL = "https://1083237708-creator.github.io/agu-xuangu/forum.json"
NET_RE = re.compile(r"^[+-][\d.]+(亿|万)$")


def parse_kanpanba(html):
    text = re.sub(r"<script[\s\S]*?</script>", "\n", html, flags=re.I)
    text = re.sub(r"<style[\s\S]*?</style>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "\n", text)
    for a, b in [("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">"),
                 ("&quot;", '"'), ("&#39;", "'"), ("&nbsp;", " ")]:
        text = text.replace(a, b)
    lines = [l.strip() for l in text.split("\n") if l.strip()]
    if "知名游资" not in lines:
        return None
    start = lines.index("知名游资")
    end = lines.index("上榜个股", start) if "上榜个股" in lines[start:] else -1
    body = lines[start + 4: end if end > start else start + 4 + 300]
    rows = []
    for i in range(0, len(body) - 2, 3):
        person, net, stocks_text = body[i], body[i + 1], body[i + 2]
        if not NET_RE.match(net):
            break
        if person not in PERSONS:
            continue
        rows.append({"person": person, "netText": net,
                     "stocks": [s.strip() for s in stocks_text.split("、") if s.strip()]})
    codes = {}
    for i in range(len(lines) - 1):
        code, name = lines[i + 1], lines[i]
        if re.fullmatch(r"\d{6}", code) and 2 <= len(name) <= 12 and not name.isdigit():
            codes.setdefault(name, code)
    trades = []
    cur_stock = cur_code = ""
    detail_start = end if end > start else len(lines)
    for i in range(detail_start, len(lines)):
        line = lines[i]
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        if re.fullmatch(r"\d{6}", nxt) and 2 <= len(line) <= 12:
            cur_stock, cur_code = line, nxt
            continue
        if not cur_stock:
            continue
        for person in PERSONS:
            m = re.search(re.escape(person) + r"\s*([+-][\d.]+(?:亿|万))", line)
            if not m and line == person:
                m = re.match(r"^([+-][\d.]+(?:亿|万))", nxt)
            if m:
                trades.append({"person": person, "stock": cur_stock,
                               "code": cur_code, "netText": m.group(1)})
    return {"rows": rows, "codes": codes, "trades": trades}


def fetch_day(date):
    req = urllib.request.Request(
        f"https://kanpanba.com/lhb/{date}",
        headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        html = r.read().decode("utf-8", "replace")
    parsed = parse_kanpanba(html)
    if parsed is None:
        return None
    return {"date": date, **parsed}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--site", default="site")
    args = ap.parse_args()
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, "forum_people.json"), encoding="utf-8") as f:
        people = json.load(f)

    today = datetime.datetime.now(
        datetime.timezone(datetime.timedelta(hours=8))).date()
    days, errors = [], []
    for i in range(12):
        if len(days) >= 5:
            break
        date = (today - datetime.timedelta(days=i)).isoformat()
        try:
            day = fetch_day(date)
        except Exception as e:  # noqa: BLE001 - 单日失败不拖垮整栏
            errors.append(f"{date}: {e}")
            continue
        if day:
            days.append(day)

    stale = False
    last_error = None
    if not days:
        last_error = "看盘吧抓取失败" + (f"（{errors[0]}）" if errors else "")
        try:
            req = urllib.request.Request(PREV_URL, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=30) as r:
                prev = json.loads(r.read().decode("utf-8"))
            if prev.get("days"):
                days = prev["days"]
                stale = True
        except Exception as e:  # noqa: BLE001
            last_error += f"；线上上一期回退也失败（{e}）"

    doc = {
        "generated_at": datetime.datetime.now(
            datetime.timezone(datetime.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M"),
        "source": people.get("source", ""),
        "groups": people["groups"],
        "days": days,
        "hasData": bool(days),
        "stale": stale,
        "lastError": last_error,
        "caliber": "席位记录来自看盘吧龙虎榜「知名游资」汇总表，盘后披露、"
                   "每日构建更新，非盘中实时；席位对应真人是市场俗称、非官方确认；"
                   "仅上榜个股当日买卖、非完整持仓；逐股只列净额，买入/卖出总额"
                   "该源未拆分·缺失，不由净额反推。",
    }
    os.makedirs(args.site, exist_ok=True)
    out = os.path.join(args.site, "forum.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False)
    print(f"forum.json: groups={len(doc['groups'])} persons="
          f"{sum(len(g['persons']) for g in doc['groups'])} days={len(days)} "
          f"stale={stale} err={last_error}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
