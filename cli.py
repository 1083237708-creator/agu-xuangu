"""命令行入口：
  python cli.py analyze sh000001     # 个股/指数综合分析（JSON 摘要）
  python cli.py screen 20            # 智能选股 Top N
"""
import json
import sys

from app.analyze import analyze
from app.screen import screen


def main() -> None:
    if len(sys.argv) < 2:
        print(__doc__)
        return
    cmd = sys.argv[1]
    if cmd == "analyze":
        r = analyze(sys.argv[2] if len(sys.argv) > 2 else "sh000001")
        r.pop("chart", None)
        print(json.dumps(r, ensure_ascii=False, indent=2, default=str))
    elif cmd == "screen":
        n = int(sys.argv[2]) if len(sys.argv) > 2 else 20
        for i, row in enumerate(screen(result_n=n), 1):
            print(f"{i:>2} {row['name']}({row['code']}) 综合 {row['composite']} {row['lean']} "
                  f"形态 {row['pattern_score']} 技术 {row['tech_score']} 共振 {row['resonance']} "
                  f"战法 {row['strategies_hit']} 支撑 {row['support']['price']} 压力 {row['resistance']['price']}")
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
