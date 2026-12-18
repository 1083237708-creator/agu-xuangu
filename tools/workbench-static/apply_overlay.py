"""把血洗工作台静态 overlay（bundle + snapshot）盖到 site/ 上再部署。

公开站一期（2026-12-18）：index.html = 工作台 client bundle 原样 +
shim（api 改读 snapshot/ 快照 JSON）；数据 JSON 路径不变
（data/、index.json 等照旧生成，工作台反向同步依赖）。
所有部署工作流在 upload-pages-artifact 前调用本脚本；
overlay 缺失时只警告不失败，避免拖垮数据部署。

用法：python tools/workbench-static/apply_overlay.py [site_dir]
"""
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
OVERLAY = os.path.join(HERE, "overlay")


def main() -> int:
    site = sys.argv[1] if len(sys.argv) > 1 else "site"
    if not os.path.isfile(os.path.join(OVERLAY, "index.html")):
        print("[warn] workbench-static overlay missing, keep original index.html")
        return 0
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
    n = sum(len(files) for _, _, files in os.walk(os.path.join(site, "snapshot")))
    print(f"[info] workbench-static overlay applied: snapshot files={n}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
