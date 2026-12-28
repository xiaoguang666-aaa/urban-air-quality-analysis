# -*- coding: utf-8 -*-
"""数据读取与清洗。

清洗原则（依据 2026-10-25 实测结果制定）：
  * 实测 31,870 条记录中，无空值、无负值、无重复日期、无 AQI=0、无等级与 AQI 不一致；
  * 因此缺测表现为「整日无记录」而非「字段为空」，处理策略为标记日期而不插值；
  * 以六项污染物按 HJ 633—2012 反算 AQI，与公布 AQI 的中位偏差为 0，
    仅 1.63% 的记录偏差超过 30，标记为「口径偏差」供敏感性分析使用。
"""
from __future__ import annotations

import csv
import datetime as dt
import os
from collections import Counter

from . import standards

NUM_FIELDS = ["aqi", "rank", "pm25", "pm10", "no2", "so2", "co", "o3"]
# 反算 AQI 与公布 AQI 的偏差阈值（实测 p99 约为 30，超过即视为口径偏差）
GAP_FLAG = 30.0


def _num(value):
    if value is None:
        return None
    s = str(value).strip()
    if s in ("", "-", "--", "NA", "nan", "None"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def read_city(path: str, slug: str) -> tuple[list[dict], dict]:
    """读取单个城市 CSV，返回 (记录列表, 质量统计)。记录按日期升序。"""
    raw = []
    blanks = Counter()
    with open(path, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            aqi = _num(r.get("aqi"))
            date_s = (r.get("date") or "").strip()
            if aqi is None or not date_s:
                blanks["row_dropped"] += 1
                continue
            try:
                d = dt.date.fromisoformat(date_s)
            except ValueError:
                blanks["bad_date"] += 1
                continue
            rec = {"slug": slug, "date": d, "aqi": int(round(aqi)),
                   "level": (r.get("level") or "").strip()}
            for k in NUM_FIELDS[1:]:
                rec[k] = _num(r.get(k))
            raw.append(rec)

    # 去重：同一日期保留最后一条
    dedup, dup = {}, 0
    for rec in raw:
        if rec["date"] in dedup:
            dup += 1
        dedup[rec["date"]] = rec
    rows = [dedup[k] for k in sorted(dedup)]

    gap_flagged = 0
    for rec in rows:
        d = rec["date"]
        rec["year"] = d.year
        rec["month"] = d.month
        rec["dow"] = d.isoweekday()          # 1=周一 … 7=周日
        rec["doy"] = d.timetuple().tm_yday
        # 等级以 AQI 为准重新标注，避免个别口径不一致
        rec["level"] = standards.grade_of(rec["aqi"])
        prim, pval = standards.primary_pollutant(rec)
        # 按 HJ 633—2012，各项 IAQI 均不超过 50 时不设首要污染物
        if prim is not None and pval is not None and pval > 50:
            rec["primary"] = prim
            rec["primary_iaqi"] = pval
        else:
            rec["primary"] = None
            rec["primary_iaqi"] = pval
        comp = standards.composite_aqi(rec)
        rec["composite_aqi"] = comp
        if comp is not None and abs(comp - rec["aqi"]) > GAP_FLAG:
            gap_flagged += 1
        rec["gap_flagged"] = bool(comp is not None and abs(comp - rec["aqi"]) > GAP_FLAG)

    quality = {
        "slug": slug, "rows": len(rows), "duplicates": dup,
        "dropped": blanks.get("row_dropped", 0) + blanks.get("bad_date", 0),
        "gap_flagged": gap_flagged,
        "gap_rate": round(gap_flagged / len(rows) * 100, 2) if rows else 0.0,
    }
    return rows, quality


def quality_with_coverage(quality: dict, rows: list[dict], global_end: dt.date) -> dict:
    """补充起止日期、应有天数、缺测天数与缺测率。"""
    if not rows:
        quality.update(first_date=None, last_date=None, expected_days=0,
                       missing_days=0, missing_rate=100.0,
                       good_rate=0.0, aqi_mean=None, pm25_mean=None, heavy_days=0)
        return quality
    first, last = rows[0]["date"], rows[-1]["date"]
    expected = (global_end - first).days + 1
    missing = max(0, expected - len(rows))
    aqis = [r["aqi"] for r in rows]
    pm25 = [r["pm25"] for r in rows if r["pm25"] is not None]
    quality.update(
        first_date=first.isoformat(), last_date=last.isoformat(),
        expected_days=expected, missing_days=missing,
        missing_rate=round(missing / expected * 100, 2) if expected else 0.0,
        good_rate=round(sum(1 for a in aqis if a <= standards.GOOD_THRESHOLD) / len(aqis) * 100, 2),
        aqi_mean=round(sum(aqis) / len(aqis), 1),
        pm25_mean=round(sum(pm25) / len(pm25), 1) if pm25 else None,
        heavy_days=sum(1 for a in aqis if a > standards.HEAVY_THRESHOLD),
    )
    return quality


def missing_runs(rows: list[dict], first: dt.date, last: dt.date) -> list[tuple[str, str, int]]:
    """识别连续缺测区间，返回 [(起, 止, 天数)]。"""
    present = {r["date"] for r in rows}
    runs = []
    d = first
    while d <= last:
        if d not in present:
            start = d
            while d <= last and d not in present:
                d += dt.timedelta(days=1)
            end = d - dt.timedelta(days=1)
            runs.append((start.isoformat(), end.isoformat(), (end - start).days + 1))
        else:
            d += dt.timedelta(days=1)
    return runs


def load_all(aqi_dir: str, city_dict: dict) -> tuple[dict, dict]:
    """加载目录下全部城市 CSV。返回 {slug: rows} 与 {slug: quality}。"""
    data, quals = {}, {}
    for fn in sorted(os.listdir(aqi_dir)):
        if not fn.endswith(".csv"):
            continue
        slug = fn[:-4]
        if slug not in city_dict:
            continue
        rows, q = read_city(os.path.join(aqi_dir, fn), slug)
        if rows:
            data[slug], quals[slug] = rows, q
    return data, quals
