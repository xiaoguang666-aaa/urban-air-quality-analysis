# -*- coding: utf-8 -*-
"""预聚合立方体构建：把清洗后的明细写入 SQLite。

表设计对应开题报告 4.3 节：
  city          城市字典（名称、省份、城市群、经纬度）
  daily         明细（城市 × 日期）
  agg_year      年度立方体
  agg_month     年月立方体
  agg_dow       星期立方体
  agg_season    各月常年立方体（跨年合并）
  episode       污染过程事件表
  quality       数据质量报告
  meta          构建元信息

预聚合的意义：前端只请求聚合结果，明细按需下钻，
使百万行级数据在前端仍能秒开（见报告 6.2 节难点 4）。
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3

from . import episodes as ep_mod
from . import standards

SCHEMA = """
DROP TABLE IF EXISTS city;
DROP TABLE IF EXISTS daily;
DROP TABLE IF EXISTS agg_year;
DROP TABLE IF EXISTS agg_month;
DROP TABLE IF EXISTS agg_dow;
DROP TABLE IF EXISTS agg_season;
DROP TABLE IF EXISTS episode;
DROP TABLE IF EXISTS quality;
DROP TABLE IF EXISTS meta;

CREATE TABLE city(
  slug TEXT PRIMARY KEY, name TEXT, province TEXT, province_short TEXT,
  cluster TEXT, lon REAL, lat REAL,
  rows INTEGER, first_date TEXT, last_date TEXT,
  aqi_mean REAL, pm25_mean REAL, good_rate REAL, heavy_days INTEGER
);

CREATE TABLE daily(
  slug TEXT NOT NULL, date TEXT NOT NULL, year INTEGER, month INTEGER,
  dow INTEGER, doy INTEGER, aqi INTEGER, level TEXT, rank INTEGER,
  pm25 REAL, pm10 REAL, no2 REAL, so2 REAL, co REAL, o3 REAL,
  primary_pol TEXT, primary_iaqi REAL, composite_aqi REAL,
  PRIMARY KEY(slug, date)
);
CREATE INDEX idx_daily_date ON daily(date);
CREATE INDEX idx_daily_year ON daily(slug, year);

CREATE TABLE agg_year(
  slug TEXT, year INTEGER, n INTEGER,
  aqi_mean REAL, pm25_mean REAL, pm10_mean REAL, no2_mean REAL,
  so2_mean REAL, co_mean REAL, o3_mean REAL,
  good_rate REAL, heavy_days INTEGER,
  pm25_dominant REAL, o3_dominant REAL,
  rank_mean REAL,
  PRIMARY KEY(slug, year)
);

CREATE TABLE agg_month(
  slug TEXT, year INTEGER, month INTEGER, n INTEGER,
  aqi_mean REAL, pm25_mean REAL, o3_mean REAL, good_rate REAL,
  PRIMARY KEY(slug, year, month)
);

CREATE TABLE agg_dow(
  slug TEXT, dow INTEGER, n INTEGER,
  aqi_mean REAL, pm25_mean REAL, o3_mean REAL,
  PRIMARY KEY(slug, dow)
);

CREATE TABLE agg_season(
  slug TEXT, month INTEGER, n INTEGER,
  aqi_mean REAL, pm25_mean REAL, o3_mean REAL, good_rate REAL,
  PRIMARY KEY(slug, month)
);

CREATE TABLE episode(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  slug TEXT, start_date TEXT, end_date TEXT, days INTEGER,
  peak_aqi INTEGER, peak_date TEXT, peak_level TEXT, mean_aqi REAL,
  primary_pol TEXT, primary_label TEXT, primary_share REAL,
  heavy_days INTEGER, year INTEGER
);
CREATE INDEX idx_ep_slug ON episode(slug, year);

CREATE TABLE quality(
  slug TEXT PRIMARY KEY, rows INTEGER, expected_days INTEGER,
  missing_days INTEGER, missing_rate REAL, first_date TEXT, last_date TEXT,
  gap_flagged INTEGER, gap_rate REAL, duplicates INTEGER, dropped INTEGER,
  good_rate REAL, aqi_mean REAL, pm25_mean REAL, heavy_days INTEGER
);

CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
"""


def _mean(values):
    vals = [v for v in values if v is not None]
    return round(sum(vals) / len(vals), 2) if vals else None


def _dominant(values, target, total_polluted):
    if not total_polluted:
        return 0.0
    return round(sum(1 for v in values if v == target) / total_polluted, 3)


def build(data: dict, quals: dict, city_dict: dict, db_path: str,
          global_start: dt.date, global_end: dt.date) -> dict:
    """写入全部表，返回构建摘要。"""
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    if os.path.exists(db_path):
        os.remove(db_path)
    con = sqlite3.connect(db_path)
    con.executescript(SCHEMA)

    city_rows, daily_rows = [], []
    year_rows, month_rows, dow_rows, season_rows = [], [], [], []
    episode_rows = []
    quality_rows = []

    for slug, rows in data.items():
        info = city_dict.get(slug, {})
        city_rows.append((
            slug, info.get("name", slug), info.get("province"), info.get("province_short"),
            info.get("cluster"), info.get("lon"), info.get("lat"),
            len(rows), rows[0]["date"].isoformat(), rows[-1]["date"].isoformat(),
            _mean([r["aqi"] for r in rows]), _mean([r["pm25"] for r in rows]),
            round(sum(1 for r in rows if r["aqi"] <= standards.GOOD_THRESHOLD) / len(rows) * 100, 2),
            sum(1 for r in rows if r["aqi"] > standards.HEAVY_THRESHOLD),
        ))

        for r in rows:
            daily_rows.append((
                slug, r["date"].isoformat(), r["year"], r["month"], r["dow"], r["doy"],
                r["aqi"], r["level"], int(r["rank"]) if r["rank"] is not None else None,
                r["pm25"], r["pm10"], r["no2"], r["so2"], r["co"], r["o3"],
                r["primary"], r["primary_iaqi"], r["composite_aqi"],
            ))

        # ---- 年度立方体 ----
        by_year = {}
        for r in rows:
            by_year.setdefault(r["year"], []).append(r)
        for y, rs in sorted(by_year.items()):
            polluted = [r for r in rs if r["aqi"] > standards.GOOD_THRESHOLD]
            ranks = [r["rank"] for r in rs if r["rank"] is not None]
            year_rows.append((
                slug, y, len(rs),
                _mean([r["aqi"] for r in rs]), _mean([r["pm25"] for r in rs]),
                _mean([r["pm10"] for r in rs]), _mean([r["no2"] for r in rs]),
                _mean([r["so2"] for r in rs]), _mean([r["co"] for r in rs]),
                _mean([r["o3"] for r in rs]),
                round(sum(1 for r in rs if r["aqi"] <= standards.GOOD_THRESHOLD) / len(rs) * 100, 2),
                sum(1 for r in rs if r["aqi"] > standards.HEAVY_THRESHOLD),
                _dominant([r["primary"] for r in polluted], "pm25", len(polluted)),
                _dominant([r["primary"] for r in polluted], "o3", len(polluted)),
                _mean(ranks),
            ))

        # ---- 年月立方体 ----
        by_ym = {}
        for r in rows:
            by_ym.setdefault((r["year"], r["month"]), []).append(r)
        for (y, m), rs in sorted(by_ym.items()):
            month_rows.append((
                slug, y, m, len(rs),
                _mean([r["aqi"] for r in rs]), _mean([r["pm25"] for r in rs]),
                _mean([r["o3"] for r in rs]),
                round(sum(1 for r in rs if r["aqi"] <= standards.GOOD_THRESHOLD) / len(rs) * 100, 2),
            ))

        # ---- 星期立方体 ----
        by_dow = {}
        for r in rows:
            by_dow.setdefault(r["dow"], []).append(r)
        for d_, rs in sorted(by_dow.items()):
            dow_rows.append((slug, d_, len(rs), _mean([r["aqi"] for r in rs]),
                             _mean([r["pm25"] for r in rs]), _mean([r["o3"] for r in rs])))

        # ---- 各月常年立方体 ----
        by_m = {}
        for r in rows:
            by_m.setdefault(r["month"], []).append(r)
        for m, rs in sorted(by_m.items()):
            season_rows.append((
                slug, m, len(rs), _mean([r["aqi"] for r in rs]),
                _mean([r["pm25"] for r in rs]), _mean([r["o3"] for r in rs]),
                round(sum(1 for r in rs if r["aqi"] <= standards.GOOD_THRESHOLD) / len(rs) * 100, 2),
            ))

        # ---- 污染过程 ----
        for e in ep_mod.identify(rows):
            episode_rows.append((
                slug, e["start_date"], e["end_date"], e["days"], e["peak_aqi"],
                e["peak_date"], e["peak_level"], e["mean_aqi"], e["primary"],
                e["primary_label"], e["primary_share"], e["heavy_days"], e["year"],
            ))

        # ---- 质量报告 ----
        q = quals.get(slug, {})
        quality_rows.append((
            slug, q.get("rows"), q.get("expected_days"), q.get("missing_days"),
            q.get("missing_rate"), q.get("first_date"), q.get("last_date"),
            q.get("gap_flagged"), q.get("gap_rate"), q.get("duplicates"),
            q.get("dropped"), q.get("good_rate"), q.get("aqi_mean"),
            q.get("pm25_mean"), q.get("heavy_days"),
        ))

    INSERTS = [
        ("city",
         "slug,name,province,province_short,cluster,lon,lat,rows,first_date,last_date,"
         "aqi_mean,pm25_mean,good_rate,heavy_days", city_rows),
        ("daily",
         "slug,date,year,month,dow,doy,aqi,level,rank,pm25,pm10,no2,so2,co,o3,"
         "primary_pol,primary_iaqi,composite_aqi", daily_rows),
        ("agg_year",
         "slug,year,n,aqi_mean,pm25_mean,pm10_mean,no2_mean,so2_mean,co_mean,o3_mean,"
         "good_rate,heavy_days,pm25_dominant,o3_dominant,rank_mean", year_rows),
        ("agg_month",
         "slug,year,month,n,aqi_mean,pm25_mean,o3_mean,good_rate", month_rows),
        ("agg_dow", "slug,dow,n,aqi_mean,pm25_mean,o3_mean", dow_rows),
        ("agg_season",
         "slug,month,n,aqi_mean,pm25_mean,o3_mean,good_rate", season_rows),
        ("quality",
         "slug,rows,expected_days,missing_days,missing_rate,first_date,last_date,"
         "gap_flagged,gap_rate,duplicates,dropped,good_rate,aqi_mean,pm25_mean,heavy_days",
         quality_rows),
    ]
    for table, colspec, payload in INSERTS:
        cols = [c.strip() for c in colspec.split(",")]
        sql = f"INSERT INTO {table} ({colspec}) VALUES ({','.join(['?'] * len(cols))})"
        for i, row in enumerate(payload):
            if len(row) != len(cols):
                raise ValueError(f"{table} 第 {i} 行字段数 {len(row)} 与表列数 {len(cols)} 不一致")
        con.executemany(sql, payload)
    con.executemany(
        "INSERT INTO episode (slug,start_date,end_date,days,peak_aqi,peak_date,peak_level,"
        "mean_aqi,primary_pol,primary_label,primary_share,heavy_days,year) "
        "VALUES (" + ",".join(["?"] * 13) + ")", episode_rows)

    summary = {
        "cities": len(data),
        "rows": sum(len(v) for v in data.values()),
        "episodes": len(episode_rows),
        "years": len({r[1] for r in year_rows}),
        "global_start": global_start.isoformat(),
        "global_end": global_end.isoformat(),
        "built_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    meta = dict(summary)
    meta["standards"] = "GB 3095—2012 / HJ 633—2012"
    for k, v in meta.items():
        con.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (k, str(v)))
    con.commit()
    con.close()
    return summary
