# -*- coding: utf-8 -*-
"""数据管线：CSV → 清洗 → 预聚合立方体 → 污染过程 → SQLite。

用法：
    python scripts/build_data.py

输入：
    data/aqi/*.csv          抓取得到的原始日度记录
    data/city_dict.json     城市字典（含省份、城市群、经纬度）
输出：
    data/aqi.db             SQLite 分析库（明细 + 预聚合表 + 事件表 + 质量表）
    data/_quality.json      数据质量报告
    data/_build_summary.json 构建摘要
"""
import datetime as dt
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core import aggregate, ingest  # noqa: E402


def main():
    aqi_dir = os.path.join(ROOT, "data", "aqi")
    dict_path = os.path.join(ROOT, "data", "city_dict.json")
    db_path = os.path.join(ROOT, "data", "aqi.db")

    with open(dict_path, encoding="utf-8") as f:
        city_dict = {c["slug"]: c for c in json.load(f)}

    print(f"加载城市目录：{aqi_dir}")
    data, quals = ingest.load_all(aqi_dir, city_dict)
    if not data:
        print("没有可用的 CSV 数据", file=sys.stderr)
        return 1

    global_end = max(r[-1]["date"] for r in data.values())
    print(f"城市数={len(data)} 总记录={sum(len(v) for v in data.values()):,} 全局截止={global_end}")

    for slug, rows in data.items():
        quals[slug] = ingest.quality_with_coverage(quals[slug], rows, global_end)
        runs = ingest.missing_runs(rows, rows[0]["date"], rows[-1]["date"]) if rows else []
        quals[slug]["missing_runs"] = [{"start": a, "end": b, "days": c} for a, b, c in runs][:20]
        quals[slug]["missing_runs_total"] = len(runs)

    summary = aggregate.build(data, quals, city_dict, db_path,
                              min(r[0]["date"] for r in data.values()), global_end)

    with open(os.path.join(ROOT, "data", "_quality.json"), "w", encoding="utf-8") as f:
        json.dump(quals, f, ensure_ascii=False, indent=1)
    with open(os.path.join(ROOT, "data", "_build_summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=1)

    size_mb = os.path.getsize(db_path) / 1024 / 1024
    print(f"已写入 {db_path}（{size_mb:.2f} MB）")
    print(json.dumps(summary, ensure_ascii=False))

    print("\n各城市质量：")
    print(f"{'城市':<8}{'记录':>7}{'缺测':>7}{'缺测率':>8}{'优良率':>8}{'AQI':>7}{'PM2.5':>8}{'重污染':>7}")
    for slug in sorted(quals, key=lambda s: city_dict[s]["name"]):
        q = quals[slug]
        print(f"{city_dict[slug]['name']:<8}{q['rows']:>7}{q.get('missing_days', 0):>7}"
              f"{q.get('missing_rate', 0):>7.2f}%{q.get('good_rate', 0):>7.1f}%"
              f"{q.get('aqi_mean', 0):>7.1f}{q.get('pm25_mean', 0):>8.1f}{q.get('heavy_days', 0):>7}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
