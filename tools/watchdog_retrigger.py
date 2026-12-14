#!/usr/bin/env python3
"""A股公开站 watchdog：盘后发现线上 trade_date stale 则推送触发文件重建。

用法：工作日 15:40 起每 15 分钟跑一次（Muse cron 调用）。
- 目标交易日 = 最近已收盘工作日（15:00 前算前一工作日，周末回退周五）。
- 线上 index.json trade_date == 目标 → 静默退出 0。
- stale 且本地无未提交改动冲突 → 更新 .github/trigger-daily-site.txt
  并 commit+push（push 触发 daily-site）。同一目标日只触发一次
  （触发文件内容含目标日，已含则跳过，避免重复全量构建）。
"""
import datetime, json, os, subprocess, sys, urllib.request
from zoneinfo import ZoneInfo

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TRIGGER = os.path.join(REPO, ".github/trigger-daily-site.txt")
ENV = dict(os.environ, GIT_SSH_COMMAND=(
    "ssh -i /home/hatch/.ssh/id_ed25519 -o IdentitiesOnly=yes "
    "-o UserKnownHostsFile=/home/hatch/.ssh/known_hosts "
    "-o StrictHostKeyChecking=accept-new"))

def target_date(now):
    d = now.date()
    if now.time() < datetime.time(15, 0):
        d -= datetime.timedelta(days=1)
    while d.weekday() >= 5:
        d -= datetime.timedelta(days=1)
    return d.isoformat()

def main():
    now = datetime.datetime.now(ZoneInfo("Asia/Shanghai"))
    target = target_date(now)
    try:
        req = urllib.request.Request(
            "https://1083237708-creator.github.io/agu-xuangu/index.json",
            headers={"User-Agent": "agu-watchdog"})
        with urllib.request.urlopen(req, timeout=30) as r:
            live = json.load(r).get("trade_date", "")
    except Exception as e:
        print(f"watchdog: live check failed ({e}), skip"); return 0
    if live == target:
        print(f"watchdog: live={live} target={target} fresh"); return 0
    cur = open(TRIGGER).read() if os.path.exists(TRIGGER) else ""
    if f"target={target}" in cur:
        print(f"watchdog: stale live={live} target={target} already retriggered today")
        return 0
    print(f"watchdog: STALE live={live} target={target}, retriggering via push")
    with open(TRIGGER, "w") as f:
        f.write(f"retrigger target={target} at={now.isoformat()}\n")
    for cmd in (["git", "add", ".github/trigger-daily-site.txt"],
                ["git", "commit", "-m", f"watchdog重触发daily-site {target}"],
                ["git", "push", "origin", "main"]):
        r = subprocess.run(cmd, cwd=REPO, env=ENV, capture_output=True, text=True)
        print(" ".join(cmd), r.returncode, (r.stdout + r.stderr)[-300:])
        if r.returncode != 0:
            return 1
    return 0

if __name__ == "__main__":
    sys.exit(main())
