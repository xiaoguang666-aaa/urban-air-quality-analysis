# -*- coding: utf-8 -*-
"""端到端管线：抓取 → 建库 → 建模 → 数据字典 → 官方公报交叉校验。

用法：
    python scripts/run_pipeline.py              # 用现有 CSV 重建全部结果
    python scripts/run_pipeline.py --crawl      # 先抓取（跳过已完成城市）再重建
    python scripts/run_pipeline.py --crawl --workers 2

每一步都是独立脚本，可单独运行；本脚本只负责顺序调度与计时。
"""
import argparse
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")


def run(script, *args):
    cmd = [sys.executable, os.path.join(SCRIPTS, script), *args]
    print("\n" + "=" * 70)
    print(f"$ {' '.join([os.path.basename(sys.executable), script, *args])}")
    print("=" * 70, flush=True)
    t0 = time.time()
    r = subprocess.run(cmd, cwd=ROOT)
    if r.returncode != 0:
        print(f"[失败] {script} 退出码 {r.returncode}", file=sys.stderr)
        sys.exit(r.returncode)
    print(f"[完成] {script} 用时 {time.time() - t0:.1f}s", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--crawl", action="store_true", help="先抓取缺失城市")
    ap.add_argument("--workers", type=int, default=2)
    args = ap.parse_args()

    if args.crawl:
        run("crawl_cities.py", "--skip-complete", "--workers", str(args.workers))
    run("build_data.py")
    run("train_models.py")
    run("build_dictionary.py")
    run("validate_official.py")
    print("\n管线全部完成。")


if __name__ == "__main__":
    main()
