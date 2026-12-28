# -*- coding: utf-8 -*-
"""数据库查询层：为 REST 接口提供已聚合、可直接序列化的结果。

设计原则：
  * 前端只请求预聚合结果，明细按需下钻（报告 6.2 节难点 4）；
  * 所有函数返回纯 Python 结构，便于 jsonify；
  * 查询结果带简单内存缓存，避免同一请求重复扫表。
"""
from __future__ import annotations

import datetime as dt
import functools
import json
import os
import re
import sqlite3
import threading

from . import standards

DB_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "data", "aqi.db")

_local = threading.local()
_cache: dict = {}
_cache_lock = threading.Lock()


class ReadWriteLock:
    """读写锁：多个查询可并发持读锁；切换数据时由更新线程独占写锁。

    写者优先（有写者等待时新读者排队），避免更新切换被持续不断的查询饿死。
    """

    def __init__(self):
        self._cond = threading.Condition()
        self._readers = 0
        self._writer = False
        self._waiting_writers = 0

    def acquire_read(self):
        with self._cond:
            while self._writer or self._waiting_writers:
                self._cond.wait()
            self._readers += 1

    def release_read(self):
        with self._cond:
            self._readers -= 1
            if self._readers == 0:
                self._cond.notify_all()

    def acquire_write(self):
        with self._cond:
            self._waiting_writers += 1
            try:
                while self._writer or self._readers:
                    self._cond.wait()
                self._writer = True
            finally:
                self._waiting_writers -= 1

    def release_write(self):
        with self._cond:
            self._writer = False
            self._cond.notify_all()

    def __enter__(self):
        self.acquire_write()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.release_write()


# 所有 API 读请求在请求期间持读锁（可并发）；更新数据/切换数据库时由更新线程独占写锁，
# 避免切换瞬间读到半新半旧的数据，同时不再把所有 API 请求全局串行化。
API_LOCK = ReadWriteLock()


def set_db_path(path: str):
    """运行时切换分析库路径（更新数据后使用），并清空结果缓存。"""
    global DB_PATH
    DB_PATH = path
    clear_cache()


def _conn() -> sqlite3.Connection:
    con = getattr(_local, "con", None)
    if con is None or getattr(_local, "con_path", None) != DB_PATH:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass
        con = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
        con.row_factory = sqlite3.Row
        _local.con = con
        _local.con_path = DB_PATH
    return con


def query(sql: str, params=()) -> list[dict]:
    return [dict(r) for r in _conn().execute(sql, params).fetchall()]


def cached(key, fn):
    """按 key 缓存一次计算结果（进程内，重启失效；数据由构建脚本离线更新）。"""
    with _cache_lock:
        if key in _cache:
            return _cache[key]
    value = fn()
    with _cache_lock:
        _cache[key] = value
    return value


def clear_cache():
    with _cache_lock:
        _cache.clear()


# --------------------------------------------------------------------------
# 元信息与数据总览
# --------------------------------------------------------------------------
def meta() -> dict:
    def _q():
        m = {r["key"]: r["value"] for r in query("SELECT key, value FROM meta")}
        cities = query("""
            SELECT c.slug, c.name, c.province, c.province_short, c.cluster,
                   c.lon, c.lat, c.aqi_mean, c.pm25_mean, c.good_rate, c.heavy_days,
                   c.rows, c.first_date, c.last_date
            FROM city c ORDER BY c.aqi_mean ASC
        """)
        years = [r["year"] for r in query("SELECT DISTINCT year FROM agg_year ORDER BY year")]
        models = [r["model"] for r in query(
            "SELECT DISTINCT model FROM model_metric ORDER BY model")]
        # 完整年份：该年各城市最大记录天数不少于 330（用于前端默认选中完整年，
        # 避免把当年不完整数据的均值当作年度结论）
        # 完整年份：历史年份至少 330 天（源站个别年份全城只有 354 天）；
        # 数据截止日所在年要求 ≥360 天，避免把只到 11 月的当年误当完整全年。
        cand = query("SELECT year, MAX(n) AS n FROM agg_year GROUP BY year HAVING MAX(n) >= 330 "
                     "ORDER BY year")
        try:
            end_year = int(str(m.get("global_end") or "")[:4])
        except ValueError:
            end_year = None
        full = [r["year"] for r in cand
                if end_year is None or r["year"] < end_year or r["n"] >= 360]
        return {"meta": m, "cities": cities, "years": years,
                "full_years": full, "models": models}
    return cached("meta", _q)


def overview() -> dict:
    def _q():
        rows = query("""
            SELECT c.slug, c.name, c.province_short, c.cluster,
                   q.rows AS n_rows, q.expected_days, q.missing_days, q.missing_rate,
                   q.gap_flagged, q.gap_rate, q.first_date, q.last_date,
                   q.good_rate, q.aqi_mean, q.pm25_mean, q.heavy_days
            FROM city c JOIN quality q ON c.slug = q.slug
            ORDER BY q.aqi_mean ASC
        """)
        levels = query("""
            SELECT level, COUNT(*) AS n FROM daily GROUP BY level
        """)
        order = {name: i for i, name in enumerate(standards.GRADE_NAMES)}
        levels.sort(key=lambda r: order.get(r["level"], 99))
        total = sum(r["n"] for r in levels) or 1
        for r in levels:
            r["share"] = round(r["n"] / total * 100, 2)
            r["color"] = next((c for _, _, n, c in standards.GRADES if n == r["level"]),
                              "#999")
        m = {r["key"]: r["value"] for r in query("SELECT key, value FROM meta")}
        gs = m.get("global_start")
        # 覆盖起点晚于全局起点的城市标记为「部分覆盖」，
        # 否则「缺测率 0%」会被误读为十三年数据完整
        for r in rows:
            r["partial"] = bool(gs and r["first_date"] and r["first_date"] > gs)
        totals = {
            "cities": len(rows),
            "rows": sum(r["n_rows"] or 0 for r in rows),
            "episodes": (query("SELECT COUNT(*) AS n FROM episode") or [{"n": 0}])[0]["n"],
            "partial": sum(1 for r in rows if r["partial"]),
        }
        totals["global_start"] = m.get("global_start")
        totals["global_end"] = m.get("global_end")
        totals["built_at"] = m.get("built_at")
        return {"totals": totals, "cities": rows, "levels": levels}
    return cached("overview", _q)


# --------------------------------------------------------------------------
# 时空格局
# --------------------------------------------------------------------------
def map_points(year: int | None = None, metric: str = "aqi",
               start: str | None = None, end: str | None = None) -> dict:
    """全国城市点位（散点）与河南省分市数据（分区着色）。

    传入 start / end（YYYY-MM-DD）时，按 daily 明细聚合该时段内的城市均值/计数，
    用于查看任意「选取的数据时期」；否则沿用年度/全时段预聚合。
    """
    def _q():
        if start and end:
            if metric == "good":
                val = "ROUND(AVG(CASE WHEN d.aqi<=100 THEN 100.0 ELSE 0.0 END),1)"
            elif metric == "heavy":
                val = "SUM(CASE WHEN d.aqi>200 THEN 1 ELSE 0 END)"
            elif metric == "pm25":
                val = "ROUND(AVG(d.pm25),1)"
            elif metric == "o3":
                val = "ROUND(AVG(d.o3),1)"
            else:
                val = "ROUND(AVG(d.aqi),1)"
            rows = query(f"""
                SELECT c.slug, c.name, c.province_short, c.cluster, c.lon, c.lat,
                       {val} AS value,
                       SUM(CASE WHEN d.aqi>200 THEN 1 ELSE 0 END) AS heavy_days,
                       ROUND(AVG(CASE WHEN d.aqi<=100 THEN 100.0 ELSE 0.0 END),1) AS good_rate,
                       COUNT(*) AS n
                FROM daily d JOIN city c ON c.slug = d.slug
                WHERE d.date BETWEEN ? AND ?
                GROUP BY c.slug
            """, (start, end))
            rows = [r for r in rows if r["value"] is not None]
            henan = [{"name": r["name"] + "市", "value": r["value"], "slug": r["slug"]}
                     for r in rows if r["province_short"] == "河南"]
            return {"points": rows, "henan": henan, "metric": metric, "year": None,
                    "start": start, "end": end, "mode": "range"}
        col = {"aqi": "aqi_mean", "pm25": "pm25_mean", "o3": "o3_mean",
               "good": "good_rate", "heavy": "heavy_days"}.get(metric, "aqi_mean")
        if year:
            rows = query(f"""
                SELECT c.slug, c.name, c.province_short, c.cluster, c.lon, c.lat,
                       a.{col} AS value, a.heavy_days, a.good_rate
                FROM agg_year a JOIN city c ON a.slug = c.slug
                WHERE a.year = ? AND a.{col} IS NOT NULL
            """, (year,))
        else:
            rows = query(f"""
                SELECT c.slug, c.name, c.province_short, c.cluster, c.lon, c.lat,
                       c.{col} AS value, c.heavy_days, c.good_rate
                FROM city c WHERE c.{col} IS NOT NULL
            """)
        henan = [{"name": r["name"] + "市", "value": r["value"], "slug": r["slug"]}
                 for r in rows if r["province_short"] == "河南"]
        return {"points": rows, "henan": henan, "metric": metric, "year": year, "mode": "year"}
    return cached(("map", year, metric, start, end), _q)


def trend(metric: str = "aqi", cities: list[str] | None = None, group: str = "city",
          start: str | None = None, end: str | None = None) -> dict:
    """年度趋势。group='cluster' 时按城市群加权聚合，用于城市群尺度的对比分析。

    加权口径：以当年该城市群内各城市的记录天数 n 为权重，避免缺测多的城市被高估。
    """
    def _q():
        if start and end:
            expr = {
                "aqi": "ROUND(AVG(d.aqi),2)",
                "pm25": "ROUND(AVG(d.pm25),2)",
                "o3": "ROUND(AVG(d.o3),2)",
                "good": "ROUND(AVG(CASE WHEN d.aqi<=100 THEN 100.0 ELSE 0.0 END),2)",
                "heavy": "ROUND(SUM(CASE WHEN d.aqi>200 THEN 1 ELSE 0 END)*1.0/"
                         "COUNT(DISTINCT d.slug),2)",
            }.get(metric, "ROUND(AVG(d.aqi),2)")
            if group == "national":
                rows = query(f"""
                    SELECT substr(d.date,1,7) AS ym, {expr} AS value
                    FROM daily d WHERE d.date BETWEEN ? AND ? GROUP BY ym ORDER BY ym
                """, (start, end))
                ncity = query("SELECT COUNT(DISTINCT slug) AS n FROM daily "
                              "WHERE date BETWEEN ? AND ?", (start, end))[0]["n"]
                for r in rows:
                    r["name"] = f"全国（{ncity}市）"
                slug_of = {r["name"]: None for r in rows}
            elif group == "cluster":
                rows = query(f"""
                    SELECT c.cluster AS name, substr(d.date,1,7) AS ym,
                           {expr} AS value, COUNT(DISTINCT c.slug) AS ncity
                    FROM daily d JOIN city c ON c.slug = d.slug
                    WHERE d.date BETWEEN ? AND ? AND c.cluster IS NOT NULL
                          AND c.cluster <> '其他'
                    GROUP BY c.cluster, ym ORDER BY c.cluster, ym
                """, (start, end))
                cnt = {}
                for r in rows:
                    cnt[r["name"]] = r["ncity"]
                for r in rows:
                    r["name"] = f"{r['name']}（{cnt[r['name']]}市）"
                slug_of = {r["name"]: None for r in rows}
            else:
                sql = f"""
                    SELECT c.name, c.slug, substr(d.date,1,7) AS ym, {expr} AS value
                    FROM daily d JOIN city c ON c.slug = d.slug
                    WHERE d.date BETWEEN ? AND ?
                """
                params = [start, end]
                if cities:
                    sql += " AND c.slug IN (" + ",".join(["?"] * len(cities)) + ")"
                    params += list(cities)
                sql += " GROUP BY c.slug, ym ORDER BY c.name, ym"
                rows = query(sql, params)
                slug_of = {r["name"]: r["slug"] for r in rows}
            labels = sorted({r["ym"] for r in rows})
            series = {}
            for r in rows:
                s = series.setdefault(r["name"], {"slug": slug_of.get(r["name"]), "values": {}})
                s["values"][r["ym"]] = r["value"]
            return {"years": labels, "metric": metric, "group": group,
                    "granularity": "month", "start": start, "end": end,
                    "series": [{"name": k, "slug": v["slug"],
                                "data": [v["values"].get(y) for y in labels]}
                               for k, v in series.items()]}
        col = {"aqi": "aqi_mean", "pm25": "pm25_mean", "o3": "o3_mean",
               "good": "good_rate", "heavy": "heavy_days"}.get(metric, "aqi_mean")
        if group == "national":
            sql = f"""
                SELECT a.year, SUM(a.{col} * a.n) / SUM(a.n) AS value,
                       COUNT(DISTINCT a.slug) AS ncity
                FROM agg_year a WHERE a.{col} IS NOT NULL
                GROUP BY a.year ORDER BY a.year
            """
            rows = query(sql)
            maxn = max((r["ncity"] for r in rows), default=0)
            for r in rows:
                r["name"] = f"全国（{maxn}市）"
            slug_of = {"全国": None}
            for r in rows:
                slug_of[r["name"]] = None
        elif group == "cluster":
            sql = f"""
                SELECT c.cluster AS name, a.year,
                       SUM(a.{col} * a.n) / SUM(a.n) AS value,
                       COUNT(DISTINCT c.slug) AS ncity
                FROM agg_year a JOIN city c ON a.slug = c.slug
                WHERE a.{col} IS NOT NULL AND c.cluster IS NOT NULL AND c.cluster <> '其他'
                GROUP BY c.cluster, a.year ORDER BY c.cluster, a.year
            """
            rows = query(sql)
            slug_of = {}
            # 城市群里实际包含几个城市要标出来：若某城市群只有 1 个城市，
            # 「京津冀」这类名称会让人误以为是区域均值，必须让读者看到样本规模
            count_of = {}
            for r in rows:
                count_of[r["name"]] = r["ncity"]
            for r in rows:
                r["name"] = f"{r['name']}（{count_of[r['name']]}市）"
        else:
            sql = f"""
                SELECT c.name, c.slug, a.year, a.{col} AS value
                FROM agg_year a JOIN city c ON a.slug = c.slug
                WHERE a.{col} IS NOT NULL
            """
            params = []
            if cities:
                sql += " AND c.slug IN (" + ",".join(["?"] * len(cities)) + ")"
                params = cities
            sql += " ORDER BY c.name, a.year"
            rows = query(sql, params)
            slug_of = {r["name"]: r["slug"] for r in rows}
        years = sorted({r["year"] for r in rows})
        series: dict = {}
        for r in rows:
            s = series.setdefault(r["name"], {"slug": slug_of.get(r["name"]), "values": {}})
            s["values"][r["year"]] = r["value"]
        return {"years": years, "metric": metric, "group": group, "granularity": "year",
                "series": [{"name": k, "slug": v["slug"],
                            "data": [v["values"].get(y) for y in years]}
                           for k, v in series.items()]}
    return cached(("trend", metric, tuple(cities or ()), group, start, end), _q)


def season_heatmap(slug: str, start: str | None = None, end: str | None = None) -> dict:
    def _q():
        if start and end:
            # 与地图/排名/趋势一致：所选时段直接由 daily 明细聚合。
            # 月、星期廓线用「所选时段内」的逐日记录重算，缺月/缺星期返回 None 保持坐标对齐。
            rows = query("""
                SELECT year, month, ROUND(AVG(aqi), 2) AS aqi_mean,
                       ROUND(AVG(pm25), 2) AS pm25_mean, ROUND(AVG(o3), 2) AS o3_mean
                FROM daily WHERE slug = ? AND date BETWEEN ? AND ?
                GROUP BY year, month ORDER BY year, month
            """, (slug, start, end))
            years = sorted({r["year"] for r in rows})
            months = list(range(1, 13))
            data = [[m - 1, years.index(r["year"]), r["aqi_mean"]]
                    for r in rows if r["aqi_mean"] is not None for m in [r["month"]]]
            mp = query("""
                SELECT month, ROUND(AVG(aqi), 2) AS aqi_mean,
                       ROUND(AVG(pm25), 2) AS pm25_mean, ROUND(AVG(o3), 2) AS o3_mean,
                       ROUND(AVG(CASE WHEN aqi <= 100 THEN 100.0 ELSE 0.0 END), 1) AS good_rate
                FROM daily WHERE slug = ? AND date BETWEEN ? AND ?
                GROUP BY month ORDER BY month
            """, (slug, start, end))
            by_m = {r["month"]: r for r in mp}
            month_profile = [by_m.get(m, {"month": m, "aqi_mean": None, "pm25_mean": None,
                                          "o3_mean": None, "good_rate": None}) for m in months]
            dp = query("""
                SELECT dow, ROUND(AVG(aqi), 2) AS aqi_mean,
                       ROUND(AVG(pm25), 2) AS pm25_mean, ROUND(AVG(o3), 2) AS o3_mean
                FROM daily WHERE slug = ? AND date BETWEEN ? AND ?
                GROUP BY dow ORDER BY dow
            """, (slug, start, end))
            by_dow = {r["dow"]: r for r in dp}
            dow_profile = [by_dow.get(d, {"dow": d, "aqi_mean": None, "pm25_mean": None,
                                          "o3_mean": None}) for d in range(1, 8)]
            return {"years": years, "months": months, "data": data,
                    "month_profile": month_profile, "dow_profile": dow_profile,
                    "mode": "range", "start": start, "end": end}
        rows = query("""
            SELECT year, month, aqi_mean, pm25_mean, o3_mean
            FROM agg_month WHERE slug = ? ORDER BY year, month
        """, (slug,))
        years = sorted({r["year"] for r in rows})
        months = list(range(1, 13))
        data = [[m - 1, years.index(r["year"]), r["aqi_mean"]]
                for r in rows if r["aqi_mean"] is not None for m in [r["month"]]]
        return {"years": years, "months": months, "data": data,
                "month_profile": query("""
                    SELECT month, aqi_mean, pm25_mean, o3_mean, good_rate
                    FROM agg_season WHERE slug = ? ORDER BY month
                """, (slug,)),
                "dow_profile": query("""
                    SELECT dow, aqi_mean, pm25_mean, o3_mean
                    FROM agg_dow WHERE slug = ? ORDER BY dow
                """, (slug,)), "mode": "all"}
    return cached(("season", slug, start, end), _q)


def rank(year: int | None = None, metric: str = "aqi",
         start: str | None = None, end: str | None = None) -> dict:
    def _q():
        if start and end:
            expr = {
                "aqi": "ROUND(AVG(d.aqi),1)",
                "pm25": "ROUND(AVG(d.pm25),1)",
                "o3": "ROUND(AVG(d.o3),1)",
                "good": "ROUND(AVG(CASE WHEN d.aqi<=100 THEN 100.0 ELSE 0.0 END),1)",
                "heavy": "SUM(CASE WHEN d.aqi>200 THEN 1 ELSE 0 END)",
            }.get(metric, "ROUND(AVG(d.aqi),1)")
            rows = query(f"""
                SELECT c.name, c.slug, c.province_short, {expr} AS value,
                       COUNT(*) AS n
                FROM daily d JOIN city c ON c.slug = d.slug
                WHERE d.date BETWEEN ? AND ?
                GROUP BY c.slug ORDER BY value DESC
            """, (start, end))
            rows = [r for r in rows if r["value"] is not None]
            return {"items": rows, "year": None, "metric": metric,
                    "start": start, "end": end, "mode": "range"}
        col = {"aqi": "aqi_mean", "pm25": "pm25_mean", "o3": "o3_mean",
               "good": "good_rate", "heavy": "heavy_days"}.get(metric, "aqi_mean")
        if year:
            rows = query(f"""
                SELECT c.name, c.slug, c.province_short, a.{col} AS value
                FROM agg_year a JOIN city c ON a.slug = c.slug
                WHERE a.year = ? AND a.{col} IS NOT NULL
                ORDER BY a.{col} DESC
            """, (year,))
        else:
            rows = query(f"""
                SELECT c.name, c.slug, c.province_short, c.{col} AS value
                FROM city c WHERE c.{col} IS NOT NULL ORDER BY c.{col} DESC
            """)
        return {"items": rows, "year": year, "metric": metric, "mode": "year"}
    return cached(("rank", year, metric, start, end), _q)


# --------------------------------------------------------------------------
# 多区域对比
# --------------------------------------------------------------------------
def compare(slugs: list[str], year: int | None = None,
            start: str | None = None, end: str | None = None) -> dict:
    def _q():
        if not slugs:
            return {"cities": [], "radar": None, "trend": None, "note": standards.LIMIT_NOTE}
        ph = ",".join(["?"] * len(slugs))
        if start and end:
            rows = query(f"""
                SELECT c.name, c.slug, c.province_short, c.cluster, c.lon, c.lat,
                       COUNT(*) AS n,
                       ROUND(AVG(d.aqi),1) AS aqi_mean,
                       ROUND(AVG(d.pm25),1) AS pm25_mean,
                       ROUND(AVG(d.pm10),1) AS pm10_mean,
                       ROUND(AVG(d.no2),1) AS no2_mean,
                       ROUND(AVG(d.so2),1) AS so2_mean,
                       ROUND(AVG(d.co),2) AS co_mean,
                       ROUND(AVG(d.o3),1) AS o3_mean,
                       ROUND(AVG(CASE WHEN d.aqi<=100 THEN 100.0 ELSE 0.0 END),2) AS good_rate,
                       SUM(CASE WHEN d.aqi>200 THEN 1 ELSE 0 END) AS heavy_days,
                       ROUND(SUM(CASE WHEN d.aqi>100 AND d.primary_pol='pm25' THEN 1 ELSE 0 END)*1.0/
                             NULLIF(SUM(CASE WHEN d.aqi>100 THEN 1 ELSE 0 END),0),3) AS pm25_dominant,
                       ROUND(SUM(CASE WHEN d.aqi>100 AND d.primary_pol='o3' THEN 1 ELSE 0 END)*1.0/
                             NULLIF(SUM(CASE WHEN d.aqi>100 THEN 1 ELSE 0 END),0),3) AS o3_dominant,
                       ROUND(AVG(d.rank),1) AS rank_mean,
                       SUM(CASE WHEN d.aqi>100 THEN 1 ELSE 0 END) AS polluted_days
                FROM daily d JOIN city c ON c.slug = d.slug
                WHERE c.slug IN ({ph}) AND d.date BETWEEN ? AND ?
                GROUP BY c.slug
            """, slugs + [start, end])
        elif year:
            rows = query(f"""
                SELECT c.name, c.slug, c.province_short, c.cluster, c.lon, c.lat,
                       a.aqi_mean, a.pm25_mean, a.pm10_mean, a.no2_mean, a.so2_mean,
                       a.co_mean, a.o3_mean, a.good_rate, a.heavy_days,
                       a.pm25_dominant, a.o3_dominant, a.rank_mean, a.n
                FROM agg_year a JOIN city c ON a.slug = c.slug
                WHERE c.slug IN ({ph}) AND a.year = ?
            """, slugs + [year])
        else:
            rows = query(f"""
                SELECT c.name, c.slug, c.province_short, c.cluster, c.lon, c.lat,
                       c.aqi_mean, c.pm25_mean, NULL AS pm10_mean, NULL AS no2_mean,
                       NULL AS so2_mean, NULL AS co_mean, NULL AS o3_mean,
                       c.good_rate, c.heavy_days, NULL AS pm25_dominant,
                       NULL AS o3_dominant, NULL AS rank_mean, c.rows AS n
                FROM city c WHERE c.slug IN ({ph})
            """, slugs)
        order = {s: i for i, s in enumerate(slugs)}
        rows.sort(key=lambda r: order.get(r["slug"], 99))
        # 被选中但在该年份没有数据的城市，前端需要明确提示，而不是静默消失
        got = {r["slug"] for r in rows}
        missing = [s for s in slugs if s not in got]
        # 雷达：各污染物占 GB 3095 二级限值比例（%），统一为「越低越清洁」
        radar_series = []
        for r in rows:
            vals = []
            for p in standards.POLLUTANTS:
                v = r.get(f"{p}_mean")
                lim = standards.STANDARD_LIMITS[p]
                vals.append(round(v / lim * 100, 1) if v is not None else None)
            radar_series.append({"name": r["name"], "value": vals})
        return {
            "cities": rows,
            "missing": missing,
            "mode": "range" if (start and end) else ("year" if year else "all"),
            "start": start, "end": end,
            "radar": {"indicators": [standards.POLLUTANT_LABELS[p] for p in standards.POLLUTANTS],
                      "limits": standards.STANDARD_LIMITS,
                      "series": radar_series},
            "note": standards.LIMIT_NOTE,
        }
    return cached(("compare", tuple(slugs), year, start, end), _q)


def compare_trend(slugs: list[str], start: str | None = None, end: str | None = None) -> dict:
    """多城市演变：未指定日期时按年（预聚合表）；指定 start/end 时按月从明细聚合。"""
    def _q():
        if not slugs:
            return {"years": [], "series": []}
        ph = ",".join(["?"] * len(slugs))
        if start and end:
            rows = query(f"""
                SELECT c.name, c.slug, substr(d.date,1,7) AS ym,
                       ROUND(AVG(d.aqi),1) AS aqi, ROUND(AVG(d.pm25),1) AS pm25,
                       ROUND(AVG(d.o3),1) AS o3
                FROM daily d JOIN city c ON c.slug = d.slug
                WHERE c.slug IN ({ph}) AND d.date BETWEEN ? AND ?
                GROUP BY c.slug, ym ORDER BY c.slug, ym
            """, slugs + [start, end])
            labels = sorted({r["ym"] for r in rows})
            series: dict = {}
            for r in rows:
                s = series.setdefault(r["name"], {"slug": r["slug"], "aqi": {}, "pm25": {}, "o3": {}})
                s["aqi"][r["ym"]] = r["aqi"]
                s["pm25"][r["ym"]] = r["pm25"]
                s["o3"][r["ym"]] = r["o3"]
            out = [{"name": k, "slug": v["slug"],
                    "aqi": [v["aqi"].get(y) for y in labels],
                    "pm25": [v["pm25"].get(y) for y in labels],
                    "o3": [v["o3"].get(y) for y in labels]} for k, v in series.items()]
            return {"years": labels, "series": out, "granularity": "month",
                    "start": start, "end": end}
        rows = query(f"""
            SELECT c.name, c.slug, a.year, a.aqi_mean, a.pm25_mean, a.o3_mean,
                   a.good_rate, a.heavy_days
            FROM agg_year a JOIN city c ON a.slug = c.slug
            WHERE c.slug IN ({ph}) ORDER BY a.year
        """, slugs)
        years = sorted({r["year"] for r in rows})
        series: dict = {}
        for r in rows:
            s = series.setdefault(r["name"], {"slug": r["slug"], "aqi": {}, "pm25": {}, "o3": {}})
            s["aqi"][r["year"]] = r["aqi_mean"]
            s["pm25"][r["year"]] = r["pm25_mean"]
            s["o3"][r["year"]] = r["o3_mean"]
        out = [{"name": k, "slug": v["slug"],
                "aqi": [v["aqi"].get(y) for y in years],
                "pm25": [v["pm25"].get(y) for y in years],
                "o3": [v["o3"].get(y) for y in years]} for k, v in series.items()]
        return {"years": years, "series": out, "granularity": "year"}
    return cached(("ctrend", tuple(slugs), start, end), _q)


# --------------------------------------------------------------------------
# 污染过程
# --------------------------------------------------------------------------
def episodes(slug: str | None = None, year: int | None = None,
             min_days: int = 0, limit: int = 400) -> dict:
    def _q():
        where, params = ["days >= ?"], [min_days]
        if slug:
            where.append("e.slug = ?")
            params.append(slug)
        if year:
            where.append("e.year = ?")
            params.append(year)
        sql = f"""
            SELECT e.*, c.name
            FROM episode e JOIN city c ON e.slug = c.slug
            WHERE {' AND '.join(where)}
            ORDER BY e.peak_aqi DESC LIMIT {int(limit)}
        """
        events = query(sql, params)
        # 年度统计（按选定城市或全部）
        if slug:
            stats = query("""
                SELECT year, COUNT(*) AS count, SUM(days) AS days,
                       MAX(peak_aqi) AS peak_aqi, SUM(heavy_days) AS heavy_days,
                       ROUND(AVG(days), 1) AS mean_days
                FROM episode WHERE slug = ? AND days >= ?
                GROUP BY year ORDER BY year
            """, (slug, min_days))
            region = query("SELECT province_short FROM city WHERE slug = ?", (slug,))
            region_name = region[0]["province_short"] if region else None
            sync = _sync_monthly(region_name)
        else:
            stats = query("""
                SELECT year, COUNT(*) AS count, SUM(days) AS days,
                       MAX(peak_aqi) AS peak_aqi, SUM(heavy_days) AS heavy_days,
                       ROUND(AVG(days), 1) AS mean_days
                FROM episode WHERE days >= ? GROUP BY year ORDER BY year
            """, (min_days,))
            region_name = "全部城市"
            sync = _sync_monthly(None)
        # 首要污染物构成
        mix = query("""
            SELECT primary_label, COUNT(*) AS n FROM episode
            WHERE primary_label IS NOT NULL {extra}
            GROUP BY primary_label ORDER BY n DESC
        """.format(extra="AND slug = ?" if slug else ""), ((slug,) if slug else ()))
        return {"events": events, "year_stats": stats, "sync": sync,
                "region": region_name, "primary_mix": mix,
                "definition": f"连续 {standards.EPISODE_MIN_DAYS} 天及以上 AQI > {standards.EPISODE_AQI}"}
    return cached(("episodes", slug, year, min_days, limit), _q)


def _sync_monthly(region_short: str | None) -> list[dict]:
    """区域同步性：按月统计「同期 AQI 超标的城市数」的均值与峰值。

    逐日序列在十余年跨度上会有四千多个点，画出来是一堵密不透风的墙；
    按月聚合后季节同步特征清晰可读，且与「污染季」的管理口径一致。
    """
    if region_short:
        sub = """
            SELECT d.date AS date, COUNT(*) AS cnt
            FROM daily d JOIN city c ON d.slug = c.slug
            WHERE d.aqi > ? AND c.province_short = ?
            GROUP BY d.date
        """
        params = (standards.EPISODE_AQI, region_short)
    else:
        sub = """
            SELECT date, COUNT(*) AS cnt FROM daily WHERE aqi > ? GROUP BY date
        """
        params = (standards.EPISODE_AQI,)
    return query(f"""
        SELECT substr(date, 1, 7) AS ym,
               ROUND(AVG(cnt), 2) AS avg_count,
               MAX(cnt) AS max_count,
               COUNT(*) AS days
        FROM ({sub}) GROUP BY ym ORDER BY ym
    """, params)


# --------------------------------------------------------------------------
# 智能预测
# --------------------------------------------------------------------------
def forecast(slug: str) -> dict:
    def _q():
        # 近 90 天历史：既保证能看到季节走势，又让 7 天预测段在图上占足够比例
        hist = query("""
            SELECT date, aqi FROM daily WHERE slug = ? ORDER BY date DESC LIMIT 90
        """, (slug,))
        hist.reverse()
        fc = query("""
            SELECT target_date, horizon, yhat, lo, hi, model FROM forecast
            WHERE slug = ? ORDER BY horizon
        """, (slug,))
        metrics = query("""
            SELECT model, horizon, rmse, mae, mape, n_test, test_start, test_end
            FROM model_metric WHERE slug = ? ORDER BY horizon, mape
        """, (slug,))
        model = fc[0]["model"] if fc else None
        bt = query("""
            SELECT date, actual, pred FROM backtest
            WHERE slug = ? AND model = ? ORDER BY date
        """, (slug, model)) if model else []
        # 各窗口最优模型
        best = {}
        for h in (1, 3, 7):
            cand = [m for m in metrics if m["horizon"] == h]
            if cand:
                best[str(h)] = min(cand, key=lambda x: x["mape"])
        # 特征重要性（置换重要性）与按污染等级分层的误差
        importance = query("""
            SELECT feature, importance, importance_std, rank
            FROM model_importance WHERE slug = ? AND model = ? ORDER BY rank
        """, (slug, model)) if model else []
        level_errors = query("""
            SELECT horizon, level, n, rmse, mae, mape, bias
            FROM model_level_error WHERE slug = ? AND model = ?
        """, (slug, model)) if model else []
        order = {name: i for i, name in enumerate(standards.GRADE_NAMES)}
        level_errors.sort(key=lambda r: (r["horizon"], order.get(r["level"], 99)))
        m = {r["key"]: r["value"] for r in query("SELECT key, value FROM meta")}
        data_end = m.get("global_end")
        model_data_end = m.get("model_data_end")
        # 数据更新后、模型尚未重训：预测结果对应的数据截止日早于当前数据截止日
        stale = bool(model_data_end and data_end and model_data_end < data_end)
        return {"history": hist, "forecast": fc, "metrics": metrics,
                "backtest": bt, "model": model, "best": best,
                "importance": importance, "level_errors": level_errors,
                "stale": stale, "data_end": data_end,
                "model_data_end": model_data_end,
                "model_trained_at": m.get("model_trained_at"),
                "note": "1~7 天各自独立建模的直接多步外推；"
                        "区间由测试集残差 5%–95% 分位数按步长插值确定"}
    return cached(("forecast", slug), _q)


# --------------------------------------------------------------------------
# 导出
# --------------------------------------------------------------------------
def validation() -> dict:
    """官方公报交叉校验结果（由 scripts/validate_official.py 生成）。"""
    path = os.path.join(os.path.dirname(DB_PATH), "_validation.json")

    def _q():
        if not os.path.exists(path):
            return {"rows": [], "ok": 0, "total": 0}
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    stamp = os.path.getmtime(path) if os.path.exists(path) else 0
    return cached(("validation", stamp), _q)


def export_rows(kind: str, slug: str | None = None, year: int | None = None) -> tuple:
    """返回 (表头, 数据行) 供 CSV 导出。"""
    if kind == "quality":
        rows = overview()["cities"]
        header = ["城市", "省份", "城市群", "记录数", "应有天数", "缺测天数", "缺测率%",
                  "口径偏差数", "口径偏差率%", "起", "止", "优良率%", "AQI均值",
                  "PM2.5均值", "重污染天数"]
        data = [[r["name"], r["province_short"], r["cluster"], r["n_rows"],
                 r["expected_days"], r["missing_days"], r["missing_rate"],
                 r["gap_flagged"], r["gap_rate"], r["first_date"], r["last_date"],
                 r["good_rate"], r["aqi_mean"], r["pm25_mean"], r["heavy_days"]]
                for r in rows]
        return header, data
    if kind == "episodes":
        rows = episodes(slug=slug, year=year, limit=100000)["events"]
        header = ["城市", "开始", "结束", "持续天数", "峰值AQI", "峰值日期", "峰值等级",
                  "过程均值", "首要污染物", "重污染天数"]
        data = [[r["name"], r["start_date"], r["end_date"], r["days"], r["peak_aqi"],
                 r["peak_date"], r["peak_level"], r["mean_aqi"],
                 r["primary_label"], r["heavy_days"]] for r in rows]
        return header, data
    if kind == "yearly":
        where, params = "", []
        if slug:
            where, params = "WHERE a.slug = ?", [slug]
        rows = query(f"""
            SELECT c.name, a.* FROM agg_year a JOIN city c ON a.slug = c.slug
            {where} ORDER BY c.name, a.year
        """, params)
        header = ["城市", "年份", "天数", "AQI均值", "PM2.5", "PM10", "NO2", "SO2",
                  "CO", "O3", "优良率%", "重污染天数"]
        data = [[r["name"], r["year"], r["n"], r["aqi_mean"], r["pm25_mean"],
                 r["pm10_mean"], r["no2_mean"], r["so2_mean"], r["co_mean"],
                 r["o3_mean"], r["good_rate"], r["heavy_days"]] for r in rows]
        return header, data
    if kind == "importance":
        rows = query("""
            SELECT c.name, i.model, i.feature, i.importance, i.importance_std, i.rank
            FROM model_importance i JOIN city c ON i.slug = c.slug
            ORDER BY c.name, i.rank
        """)
        header = ["城市", "模型", "特征", "重要性(MAE增量)", "标准差", "排名"]
        data = [[r["name"], r["model"], r["feature"], r["importance"],
                 r["importance_std"], r["rank"]] for r in rows]
        return header, data
    if kind == "level_error":
        rows = query("""
            SELECT c.name, e.model, e.horizon, e.level, e.n, e.rmse, e.mae, e.mape, e.bias
            FROM model_level_error e JOIN city c ON e.slug = c.slug
            ORDER BY c.name, e.model, e.horizon, e.n DESC
        """)
        header = ["城市", "模型", "预测窗口", "实际等级", "样本数", "RMSE", "MAE", "MAPE%", "平均偏差"]
        data = [[r["name"], r["model"], r["horizon"], r["level"], r["n"],
                 r["rmse"], r["mae"], r["mape"], r["bias"]] for r in rows]
        return header, data
    if kind == "metrics":
        rows = query("""
            SELECT c.name, m.* FROM model_metric m JOIN city c ON m.slug = c.slug
            ORDER BY c.name, m.model, m.horizon
        """)
        header = ["城市", "模型", "预测窗口", "RMSE", "MAE", "MAPE%", "测试样本",
                  "测试起", "测试止"]
        data = [[r["name"], r["model"], r["horizon"], r["rmse"], r["mae"], r["mape"],
                 r["n_test"], r["test_start"], r["test_end"]] for r in rows]
        return header, data
    return ["错误"], [["未知的导出类型: " + str(kind)]]


def dump_json(data, path):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
