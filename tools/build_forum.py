#!/usr/bin/env python3
"""论坛栏数据构建：forum.json（人物静态资料 + 龙虎榜席位近5日记录
+ 复利杯每日持仓三源）。

人物/分组/徽章/口径与血洗上证工作台论坛栏一致（39 人四组，
2026-12-10 删除抖音/小红书派整组），静态资料在
tools/forum_people.json（调研底稿 forum-traders-ashare.md）。
席位记录抓看盘吧龙虎榜「知名游资」汇总表（kanpanba.com/lhb/日期，
免登录 SSR 页），只取龙虎榜派 10 位，近 5 个交易日；解析口径与
工作台服务端一致。席位对应真人是市场俗称、非官方确认；仅上榜
个股当日买卖、非完整持仓；逐股只列净额，买入/卖出总额该源未
拆分·缺失，不由净额反推。
每日持仓三源（2026-12-10 实测配方 research_notes/forum-holdings-1210）：
顽主杯战报（雪球账号 1997137383 每日帖，排名表为比赛系统截图，
原图展示不 OCR、附原帖链接，数据截至当日 16:00）；淘股吧单吊
龙头v 每日汇总持仓截图整组展示（自报未经核实、不逐人配图）；
集思录周更汇总记录约 30 条（jisilu.cn/question/426441，自报）。
任一源抓取失败回退线上已发布 forum.json 对应部分并标 stale/记
错误；再失败如实标缺失，绝不编造。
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
IPHONE_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
             "AppleWebKit/605.1.15 (KHTML, like Gecko) "
             "Version/17.0 Mobile/15E148 Safari/604.1")
CST = datetime.timezone(datetime.timedelta(hours=8))


def forum_fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": IPHONE_UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")


def html_to_lines(html):
    text = re.sub(r"<script[\s\S]*?</script>", "\n", html, flags=re.I)
    text = re.sub(r"<style[\s\S]*?</style>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "\n", text)
    for a, b in [("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">"),
                 ("&quot;", '"'), ("&#39;", "'"), ("&nbsp;", " ")]:
        text = text.replace(a, b)
    return [l.strip() for l in text.split("\n") if l.strip()]


def xueqiu_post_text(html):
    fallback = None
    for m in re.finditer(r'"text":("(?:\\.|[^"\\])*")', html):
        try:
            val = json.loads(m.group(1))
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(val, str) or len(val) < 200:
            continue
        if "xqimg.imedao.com" in val:
            return val
        if fallback is None:
            fallback = val
    return fallback


def fetch_wanzhu():
    home = forum_fetch("https://www.xueqiu.com/u/1997137383")
    ids = []
    for m in re.finditer(r"1997137383/(\d{6,})", home):
        if m.group(1) not in ids:
            ids.append(m.group(1))
        if len(ids) >= 4:
            break
    if not ids:
        raise RuntimeError("雪球顽主杯主页未找到战报帖")
    fallback = None
    for pid in ids[:3]:
        url = f"https://www.xueqiu.com/1997137383/{pid}"
        html = forum_fetch(url)
        m = re.search(r"<title>([^<]*)</title>", html)
        title = (m.group(1).strip() if m else "顽主杯战报")
        title = title.split("免责声明")[0].strip() or "顽主杯战报"
        cm = re.search(r'"created_at":(\d{13})', html)
        if cm:
            date = datetime.datetime.fromtimestamp(
                int(cm.group(1)) / 1000, CST).strftime("%Y-%m-%d")
        else:
            date = datetime.datetime.now(CST).strftime("%Y-%m-%d")
        text = xueqiu_post_text(html) or ""
        imgs = re.findall(r'<img[^>]+src="([^"]+)"', text)
        sizes = []
        ps = re.search(r'"pic_sizes":(\[.*?\])', html)
        if ps:
            try:
                sizes = json.loads(ps.group(1))
            except Exception:  # noqa: BLE001
                sizes = []
        if len(sizes) == len(imgs):
            tall = [u for u, s in zip(imgs, sizes)
                    if (s.get("height") or 0) >= 1500]
        else:
            tall = imgs
        report = {"title": title, "date": date, "url": url,
                  "images": tall[:24]}
        if "顽主杯" in title and report["images"]:
            return report
        if fallback is None and report["images"]:
            fallback = report
    if fallback:
        return fallback
    raise RuntimeError("雪球顽主杯最新帖未解析到战报表图")


def fetch_tgb():
    blog = forum_fetch("https://m.tgb.cn/blog/11316302")
    m = re.search(r'href="/a/([A-Za-z0-9]+)"', blog)
    if not m:
        raise RuntimeError("淘股吧单吊龙头v博客未找到最新汇总帖")
    url = f"https://m.tgb.cn/a/{m.group(1)}"
    html = forum_fetch(url)
    tm = re.search(r"<title>([^<]*)</title>", html)
    title = tm.group(1).strip() if tm else "每日实盘选手汇总"
    title = re.sub(r"_[^_]*_淘股吧$", "", title).strip() or "每日实盘选手汇总"
    lines = html_to_lines(html)
    date = datetime.datetime.now(CST).strftime("%Y-%m-%d")
    for l in lines:
        dm = re.match(r"^(\d{2})-(\d{2})-(\d{2})\s+\d{2}:\d{2}$", l)
        if dm:
            date = f"20{dm.group(1)}-{dm.group(2)}-{dm.group(3)}"
            break
    roster = []
    for i in range(len(lines) - 1):
        if re.match(r"^[一二]、(龙头选手|逻辑潜伏)", lines[i]):
            nxt = lines[i + 1]
            if nxt and len(nxt) <= 200:
                roster.append(nxt)
    images = []
    for im in re.finditer(
            r"https://image\.tgb\.cn/img/\d{4}/\d{2}/\d{2}/[^\"'\s]+_760w\.png",
            html):
        if im.group(0) not in images:
            images.append(im.group(0))
        if len(images) >= 30:
            break
    if not images:
        raise RuntimeError("淘股吧汇总帖未解析到持仓截图")
    return {"title": title, "date": date, "url": url,
            "roster": "；".join(roster), "images": images}


def fetch_jisilu():
    url = "https://www.jisilu.cn/question/426441"
    lines = html_to_lines(forum_fetch(url))
    rows = []
    data_re = re.compile(r"^(-?[\d.]+%)\s+(-?[\d.]+%)\s+([\d.]+%)\s*(.*)$")
    for i, header in enumerate(lines):
        if not re.search(r"(周收益|本月增幅)", header) or "仓位" not in header:
            continue
        if i + 1 >= len(lines):
            continue
        dm = data_re.match(lines[i + 1])
        if not dm:
            continue
        date = ""
        for j in range(i + 2, min(i + 6, len(lines))):
            d = re.match(r"^(\d{4}-\d{2}-\d{2})", lines[j])
            if d:
                date = d.group(1)
                break
        if not date or date < "2024-01-01":
            continue
        user = ""
        for j in range(i - 1, max(-1, i - 9), -1):
            if lines[j].startswith("赞同来自"):
                user = lines[j - 1] if j > 0 else ""
                break
        if not user:
            for j in range(i - 1, max(-1, i - 5), -1):
                l = lines[j]
                if l and l != "、" and not l.startswith("更多") \
                        and not re.fullmatch(r"\d+", l):
                    user = l
                    break
        if not user:
            continue
        rows.append({"user": user, "week": dm.group(1), "year": dm.group(2),
                     "position": dm.group(3),
                     "holdings": "、".join(dm.group(4).split()),
                     "date": date})
    if not rows:
        raise RuntimeError("集思录汇总帖未解析到实盘记录")
    rows.sort(key=lambda r: r["date"], reverse=True)
    seen, kept = set(), []
    for r in rows:
        if r["user"] in seen:
            continue
        seen.add(r["user"])
        kept.append(r)
        if len(kept) >= 30:
            break
    return {"url": url, "rows": kept}


def fetch_holdings(prev):
    """三源逐个抓取，失败回退上一版对应部分并记错误。"""
    prev = prev or {}
    doc, errors = {}, {}
    for key, fn, label in [("wanzhu", fetch_wanzhu, "顽主杯战报"),
                           ("tgb", fetch_tgb, "淘股吧汇总"),
                           ("jisilu", fetch_jisilu, "集思录汇总")]:
        try:
            doc[key] = fn()
            errors[key] = None
        except Exception as e:  # noqa: BLE001 - 单源失败不拖垮整栏
            doc[key] = prev.get(key)
            errors[key] = f"{label}抓取失败（{e}）" + (
                "，以下为上一期数据" if doc[key] else "，暂缺失")
    doc["errors"] = errors
    return doc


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

    prev = None
    try:
        req = urllib.request.Request(PREV_URL, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=30) as r:
            prev = json.loads(r.read().decode("utf-8"))
    except Exception:  # noqa: BLE001 - 首构建无线上版属正常
        prev = None

    stale = False
    last_error = None
    if not days:
        last_error = "看盘吧抓取失败" + (f"（{errors[0]}）" if errors else "")
        if prev and prev.get("days"):
            days = prev["days"]
            stale = True
        else:
            last_error += "；线上上一期回退也失败或无数据"

    holdings = fetch_holdings((prev or {}).get("holdings"))

    doc = {
        "generated_at": datetime.datetime.now(CST).strftime("%Y-%m-%d %H:%M"),
        "source": people.get("source", ""),
        "groups": people["groups"],
        "days": days,
        "hasData": bool(days),
        "stale": stale,
        "lastError": last_error,
        "holdings": holdings,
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
          f"stale={stale} err={last_error} holdings="
          f"wanzhu={len((holdings.get('wanzhu') or {}).get('images') or [])}图 "
          f"tgb={len((holdings.get('tgb') or {}).get('images') or [])}图 "
          f"jisilu={len((holdings.get('jisilu') or {}).get('rows') or [])}条 "
          f"herr={holdings['errors']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
