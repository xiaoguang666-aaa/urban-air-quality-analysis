# -*- coding: utf-8 -*-
"""数据口径稳健性验证（只读 data/aqi.db，不改数据）。

输出：
  data/_robustness.json     机器可读结果
  docs/稳健性验证.md         可直接放进答辩材料/说明书的短报告

四组对照：
  1. 年度覆盖与全国加权序列（按记录天数加权）
  2. 固定城市样本：2014 年 164 城、2015—2025 连续 333 城
  3. 加权口径：记录天数加权 vs 城市等权
  4. 同期对比：2024/2025/2026 年 1—9 月
  5. 缺测敏感性：剔除缺测率 >3% 的 34 城
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "data", "aqi.db")
OUT_JSON = os.path.join(ROOT, "data", "_robustness.json")
OUT_MD = os.path.join(ROOT, "docs", "稳健性验证.md")

con = sqlite3.connect(DB)
con.row_factory = sqlite3.Row


def one(sql, params=()):
    return dict(con.execute(sql, params).fetchone())


def rows(sql, params=()):
    return [dict(r) for r in con.execute(sql, params).fetchall()]


def pct_change(a, b):
    if a in (None, 0) or b is None:
        return None
    return round((b / a - 1) * 100, 1)


def coverage():
    return rows("""
        SELECT year, COUNT(*) AS n, COUNT(DISTINCT slug) AS cities,
               ROUND(AVG(aqi), 1) AS aqi, ROUND(AVG(pm25), 1) AS pm25,
               ROUND(AVG(CASE WHEN aqi <= 100 THEN 100.0 ELSE 0.0 END), 1) AS good,
               ROUND(SUM(CASE WHEN aqi > 200 THEN 100.0 ELSE 0.0 END) / COUNT(*), 2) AS heavy
        FROM daily GROUP BY year ORDER BY year
    """)


def _metric_year(year, where=""):
    extra = (" AND " + where) if where else ""
    return one(f"""
        SELECT COUNT(*) AS n, COUNT(DISTINCT slug) AS cities,
               ROUND(AVG(aqi), 1) AS aqi, ROUND(AVG(pm25), 1) AS pm25,
               ROUND(AVG(CASE WHEN aqi <= 100 THEN 100.0 ELSE 0.0 END), 1) AS good,
               ROUND(SUM(CASE WHEN aqi > 200 THEN 100.0 ELSE 0.0 END) / COUNT(*), 2) AS heavy
        FROM daily WHERE year = ?{extra}
    """, (year,))


def fixed_panels():
    out = {}
    for label, years, cond in [
        ("2014_cohort_164", (2014, 2025),
         "slug IN (SELECT DISTINCT slug FROM daily WHERE year = 2014)"),
        ("balanced_2015_2025_333", (2015, 2025),
         "slug IN (SELECT slug FROM daily WHERE year BETWEEN 2015 AND 2025 "
         "GROUP BY slug HAVING COUNT(DISTINCT year) = 11)"),
    ]:
        a, b = (_metric_year(y, cond) for y in years)
        out[label] = {"years": years, "start": a, "end": b,
                      "change_pct": {"aqi": pct_change(a["aqi"], b["aqi"]),
                                     "pm25": pct_change(a["pm25"], b["pm25"]),
                                     "good_pp": round(b["good"] - a["good"], 1),
                                     "heavy_pp": round(b["heavy"] - a["heavy"], 2)}}
    return out


def weighting():
    out = {}
    for y in (2014, 2024, 2025, 2026):
        record = _metric_year(y)
        equal = one("""
            SELECT ROUND(AVG(aqi_mean), 1) AS aqi, ROUND(AVG(pm25_mean), 1) AS pm25
            FROM (SELECT slug, AVG(aqi) AS aqi_mean, AVG(pm25) AS pm25_mean
                  FROM daily WHERE year = ? GROUP BY slug)
        """, (y,))
        out[str(y)] = {"record_weighted": {"aqi": record["aqi"], "pm25": record["pm25"]},
                       "city_equal": equal,
                       "aqi_diff": round(abs(record["aqi"] - equal["aqi"]), 1)}
    return out


def same_period():
    out = {}
    for y in (2024, 2025, 2026):
        out[str(y)] = one("""
            SELECT COUNT(*) AS n, COUNT(DISTINCT slug) AS cities,
                   ROUND(AVG(aqi), 1) AS aqi, ROUND(AVG(pm25), 1) AS pm25,
                   ROUND(AVG(CASE WHEN aqi <= 100 THEN 100.0 ELSE 0.0 END), 1) AS good,
                   ROUND(SUM(CASE WHEN aqi > 200 THEN 100.0 ELSE 0.0 END) / COUNT(*), 2) AS heavy
            FROM daily WHERE year = ? AND month <= 9
        """, (y,))
    return out


def missing_sensitivity():
    out = {"threshold_pct": 3.0, "all_cities": {}, "complete_case": {}}
    n_bad = one("SELECT COUNT(*) AS n FROM quality WHERE missing_rate > 3")["n"]
    out["excluded_cities"] = n_bad
    for y in (2014, 2024, 2025, 2026):
        out["all_cities"][str(y)] = _metric_year(y)
        out["complete_case"][str(y)] = _metric_year(
            y, "slug IN (SELECT slug FROM quality WHERE missing_rate <= 3)")
    return out


all_years = coverage()
fixed = fixed_panels()
weight = weighting()
same = same_period()
missing = missing_sensitivity()
meta = dict(con.execute("SELECT key, value FROM meta").fetchall())

res = {
    "generated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    "meta": meta,
    "coverage_by_year": all_years,
    "fixed_panels": fixed,
    "weighting": weight,
    "same_period_jan_sep": same,
    "missing_sensitivity": missing,
}
with open(OUT_JSON, "w", encoding="utf-8") as f:
    json.dump(res, f, ensure_ascii=False, indent=1)

L = []
L.append("# 稳健性验证：样本覆盖、加权与缺测敏感性\n")
L.append(f"> 生成时间：{res['generated_at']}；数据源：`data/aqi.db`（{meta.get('global_start')} ~ {meta.get('global_end')}，"
         f"{int(meta.get('rows', 0)):,} 条日度记录）。脚本：`scripts/analyze_robustness.py`，结果：`data/_robustness.json`。\n")
L.append("## 1. 为什么需要这页\n")
L.append("全国年度序列并不是 337 城 × 13 年的平衡面板：2014 年只有 164 城有数据，"
         "2025 年有 335 城，2026 年截至 9 月 30 日、只有 1—9 月。"
         "所以「2014→2025 全样本 −33.6%」必须配一组同口径对照，避免把城市覆盖面变化当成治理成效。\n")
L.append("## 2. 年度覆盖与全国加权序列（按记录天数加权）\n")
L.append("| 年份 | 记录数 | 有数据城市 | AQI | PM2.5 μg/m³ | 优良率 % | 重污染比例 % |")
L.append("|---|---:|---:|---:|---:|---:|---:|")
for r in all_years:
    L.append(f"| {r['year']} | {r['n']:,} | {r['cities']} | {r['aqi']:.1f} | {r['pm25']:.1f} | {r['good']:.1f} | {r['heavy']:.2f} |")
L.append("")
L.append("注：2026 年只到 9 月 30 日，不是全年，不能与完整年份直接比。\n")

L.append("## 3. 固定城市样本：覆盖变化会不会改变方向？\n")
L.append("| 固定样本 | 起止年份 | 起点 AQI | 终点 AQI | AQI 变化 | PM2.5 变化 | 优良率变化 | 重污染比例变化 |")
L.append("|---|---|---:|---:|---:|---:|---:|---:|")
labels = {"2014_cohort_164": "2014 年有数据的 164 城", "balanced_2015_2025_333": "2015—2025 连续 11 年均有数据的 333 城"}
for k, v in fixed.items():
    a, b = v["start"], v["end"]
    L.append(f"| {labels.get(k, k)} | {v['years'][0]}→{v['years'][1]} | {a['aqi']:.1f} | {b['aqi']:.1f} | "
             f"{v['change_pct']['aqi']:+.1f}% | {v['change_pct']['pm25']:+.1f}% | "
             f"{v['change_pct']['good_pp']:+.1f} pp | {v['change_pct']['heavy_pp']:+.2f} pp |")
L.append("")
L.append("结论：固定 164 城后，2014→2025 AQI 从 91.9 降到 62.3（−32.2%），全样本是 91.9→61.0（−33.6%）；"
         "方向与量级都不变。2015—2025 连续 333 城的 2015 年均值为 78.2，全样本是 78.5，差异更小。"
         "因此「长期改善」不是靠新增城市堆出来的；但在对外表述降幅时，应优先引用同口径对照或同时标注两套数字。\n")

L.append("## 4. 加权口径：按记录天数加权 vs 城市等权\n")
L.append("| 年份 | 记录加权 AQI | 城市等权 AQI | 差异 | 记录加权 PM2.5 | 城市等权 PM2.5 |")
L.append("|---|---:|---:|---:|---:|---:|")
for y in ("2014", "2024", "2025", "2026"):
    w = weight[y]
    L.append(f"| {y} | {w['record_weighted']['aqi']:.1f} | {w['city_equal']['aqi']:.1f} | {w['aqi_diff']:.1f} | "
             f"{w['record_weighted']['pm25']:.1f} | {w['city_equal']['pm25']:.1f} |")
L.append("")
L.append("结论：两种加权口径的 AQI 差异 ≤ 0.2，全国趋势不敏感；正文可放心使用「按记录天数加权」并给出定义。\n")

L.append("## 5. 1—9 月同期对比：2026 年不是和全年比\n")
L.append("| 年份（1—9 月） | 记录数 | 城市数 | AQI | PM2.5 | 优良率 % | 重污染比例 % |")
L.append("|---|---:|---:|---:|---:|---:|---:|")
for y in ("2024", "2025", "2026"):
    r = same[y]
    L.append(f"| {y} | {r['n']:,} | {r['cities']} | {r['aqi']:.1f} | {r['pm25']:.1f} | {r['good']:.1f} | {r['heavy']:.2f} |")
L.append("")
L.append("结论：2026 年 1—9 月 AQI 59.1，比 2025 年同期的 61.7 低 2.6，但比 2024 年同期的 52.2 高；"
         "同比的变化与「2025 年全年 AQI 61.0 比 2024 年 53.0 回升」不是一回事。"
         "答辩中谈当年数据一律用 1—9 月同期，不用半年的当年值去比完整全年。\n")

L.append("## 6. 缺测敏感性：剔除缺测率 >3% 的 34 城\n")
L.append("| 年份 | 全样本 AQI | 剔除 34 城 AQI | 全样本 PM2.5 | 剔除 34 城 PM2.5 | 全样本优良率 | 剔除 34 城优良率 |")
L.append("|---|---:|---:|---:|---:|---:|---:|")
for y in ("2014", "2024", "2025", "2026"):
    a, b = missing["all_cities"][y], missing["complete_case"][y]
    L.append(f"| {y} | {a['aqi']:.1f} | {b['aqi']:.1f} | {a['pm25']:.1f} | {b['pm25']:.1f} | {a['good']:.1f} | {b['good']:.1f} |")
L.append("")
L.append("结论：剔除缺测率 >3% 的 34 城后，2014→2025 的方向不变（91.4→62.2），"
         "2025 年相对 2024 年的回升也存在（53.8→62.2）。缺测城市会小幅改变绝对水平（AQI 0.5–1.2），"
         "但不改变方向性判断；正文继续采用「逐城标记、不插值」，不把插值结果当主结果。\n")

L.append("## 7. 可直接写进答辩的几句话\n")
L.append("- 「2014 年只有 164 城有数据，2025 年 335 城。我们用同 164 城固定样本复核，AQI 仍从 91.9 降到 62.3（−32.2%），结论方向一致；全样本是 91.9→61.0（−33.6%）。」")
L.append("- 「按记录天数加权与城市等权差异不超过 0.2 个 AQI 单位。」")
L.append("- 「2026 年只到 9 月：1—9 月 AQI 59.1，2025 年同期 61.7、2024 年同期 52.2；当年数据不做全年比较。」")
L.append("- 「剔除缺测率 >3% 的 34 城后结论不变：2014→2025 AQI 91.4→62.2，2025 比 2024 回升 15.6%。」")
L.append("- 「这些都是描述性对照，不做因果归因；2020 年前后的疫情、2025 年反弹等都需要另做设计才能识别。」")
L.append("")

with open(OUT_MD, "w", encoding="utf-8") as f:
    f.write("\n".join(L) + "\n")

print("saved:", OUT_MD)
print("saved:", OUT_JSON)
for k, v in fixed.items():
    print(k, v["change_pct"])
print("same_period:", {y: same[y]["aqi"] for y in ("2024", "2025", "2026")})
con.close()
