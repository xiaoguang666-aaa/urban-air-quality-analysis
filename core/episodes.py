# -*- coding: utf-8 -*-
"""连续污染过程识别。

定义（见开题报告 3.2 节第 3 项）：连续 3 天及以上 AQI > 100 构成一次污染过程。
过程属性包括起止日期、持续天数、峰值 AQI 与峰值日期、首要污染物与过程均 AQI。
"""
from __future__ import annotations

import datetime as dt
from collections import Counter

from . import standards


def identify(rows: list[dict], min_days: int = standards.EPISODE_MIN_DAYS,
             threshold: int = standards.EPISODE_AQI) -> list[dict]:
    """从按日期升序的记录中识别污染过程。"""
    episodes, buf = [], []

    def flush(buf):
        if len(buf) < min_days:
            return
        peak = max(buf, key=lambda r: r["aqi"])
        prims = Counter(r["primary"] for r in buf if r.get("primary"))
        slugs = standards.POLLUTANT_LABELS
        top = prims.most_common(1)
        episodes.append({
            "slug": buf[0]["slug"],
            "start_date": buf[0]["date"].isoformat(),
            "end_date": buf[-1]["date"].isoformat(),
            "days": len(buf),
            "peak_aqi": peak["aqi"],
            "peak_date": peak["date"].isoformat(),
            "peak_level": standards.grade_of(peak["aqi"]),
            "mean_aqi": round(sum(r["aqi"] for r in buf) / len(buf), 1),
            "primary": top[0][0] if top else None,
            "primary_label": slugs.get(top[0][0]) if top else None,
            "primary_share": round(top[0][1] / len(buf), 2) if top else None,
            "heavy_days": sum(1 for r in buf if r["aqi"] > standards.HEAVY_THRESHOLD),
            "year": buf[0]["date"].year,
        })

    prev_date = None
    for r in rows:
        over = r["aqi"] > threshold
        # 日期不连续时先结束当前过程，避免跨缺测拼接
        if buf and prev_date is not None and (r["date"] - prev_date).days != 1:
            flush(buf)
            buf = []
        if over:
            buf.append(r)
        else:
            flush(buf)
            buf = []
        prev_date = r["date"]
    flush(buf)
    return episodes


def year_stats(episodes: list[dict]) -> list[dict]:
    """按年份汇总过程频次与强度。"""
    by = {}
    for e in episodes:
        y = e["year"]
        d = by.setdefault(y, {"year": y, "count": 0, "days": 0, "peak_aqi": 0, "heavy_days": 0})
        d["count"] += 1
        d["days"] += e["days"]
        d["peak_aqi"] = max(d["peak_aqi"], e["peak_aqi"])
        d["heavy_days"] += e["heavy_days"]
    out = []
    for y in sorted(by):
        d = by[y]
        d["mean_days"] = round(d["days"] / d["count"], 1) if d["count"] else 0.0
        out.append(d)
    return out


def sync_series(rows_by_city: dict, cities: list[str], threshold: int = standards.EPISODE_AQI) -> list[dict]:
    """区域同步性：逐日统计有多少城市 AQI 超过阈值，用于刻画区域同步污染。"""
    counts = {}
    for slug in cities:
        for r in rows_by_city.get(slug, []):
            if r["aqi"] > threshold:
                counts[r["date"]] = counts.get(r["date"], 0) + 1
    return [{"date": d.isoformat(), "count": c} for d, c in sorted(counts.items())]
