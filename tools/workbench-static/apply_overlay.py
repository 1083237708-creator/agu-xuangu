"""把血洗工作台静态 overlay（bundle + snapshot）盖到 site/ 上再部署。

公开站一期（2026-12-18）：index.html = 工作台 client bundle 原样 +
shim（api 改读 snapshot/ 快照 JSON）；数据 JSON 路径不变
（data/、index.json 等照旧生成，工作台反向同步依赖）。
所有部署工作流在 upload-pages-artifact 前调用本脚本；
overlay/snapshot 缺失或为空=真错误退出1(2027-01-01改:假成功
会让旧站冒充新版发布,推送/部署失败必须报错不许报成功)。

用法：python tools/workbench-static/apply_overlay.py [site_dir]
"""
import json
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
OVERLAY = os.path.join(HERE, "overlay")


def _scrub(obj) -> int:
    """删个股持仓布尔标记 holding/hold（公开站脱敏 2026-12-18）。

    只删 bool 值：ETF 信号 holding 计数、国家队 holdings 模块等
    公开口径数字/对象不受影响。返回删除个数。
    """
    removed = 0
    if isinstance(obj, dict):
        for key in ("holding", "hold"):
            if isinstance(obj.get(key), bool):
                del obj[key]
                removed += 1
        for value in obj.values():
            removed += _scrub(value)
    elif isinstance(obj, list):
        for value in obj:
            removed += _scrub(value)
    return removed


def scrub_site(site: str) -> int:
    """部署前清洗 site 下全部 JSON 的个股持仓标记（含旧数据包）。"""
    total = 0
    for root, _dirs, files in os.walk(site):
        for name in files:
            if not name.endswith(".json"):
                continue
            path = os.path.join(root, name)
            try:
                with open(path, encoding="utf-8") as f:
                    text = f.read()
                if '"holding"' not in text and '"hold"' not in text:
                    continue
                data = json.loads(text)
            except Exception:
                continue
            removed = _scrub(data)
            if removed:
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False,
                              separators=(",", ":"))
                total += removed
    return total


def main() -> int:
    site = sys.argv[1] if len(sys.argv) > 1 else "site"
    if not os.path.isfile(os.path.join(OVERLAY, "index.html")):
        print("[error] workbench-static overlay missing, refuse to deploy stale site")
        return 1
    snap = os.path.join(OVERLAY, "snapshot")
    if not os.path.isdir(snap) or not os.listdir(snap):
        print("[error] workbench-static snapshot missing/empty, refuse to deploy")
        return 1
    os.makedirs(site, exist_ok=True)
    shutil.copyfile(os.path.join(OVERLAY, "index.html"),
                    os.path.join(site, "index.html"))
    for name in ("assets", "snapshot"):
        src = os.path.join(OVERLAY, name)
        if os.path.isdir(src):
            dst = os.path.join(site, name)
            if os.path.isdir(dst):
                shutil.rmtree(dst)
            shutil.copytree(src, dst)
    # ETF 专栏已取消（2026-12-26）：底站残留 etf.json/etfdata 一并删，
    # 不让旧数据包继续挂在公开站上（国家队份额 national.json 不动）。
    etf_json = os.path.join(site, "etf.json")
    if os.path.isfile(etf_json):
        os.remove(etf_json)
    etfdata = os.path.join(site, "etfdata")
    if os.path.isdir(etfdata):
        shutil.rmtree(etfdata)
    scrubbed = scrub_site(site)
    n = sum(len(files) for _, _, files in os.walk(os.path.join(site, "snapshot")))
    print(f"[info] workbench-static overlay applied: snapshot files={n}, "
          f"holding marks scrubbed={scrubbed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
