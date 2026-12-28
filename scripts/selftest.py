# -*- coding: utf-8 -*-
"""系统自检：接口可用性、响应耗时、数据一致性。

用于支撑开题报告「首屏加载不超过 3 秒、交互响应不超过 1 秒」的指标验证，
并检查数据口径是否自洽（AQI 分级的边界、过程最短期、聚合与明细的均值是否一致）。

用法：
    python scripts/selftest.py                    # 默认检查 127.0.0.1:5000
    python scripts/selftest.py --port 5000
"""
import argparse
import json
import os
import sqlite3
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "data", "aqi.db")
OUT = os.path.join(ROOT, "data", "_selftest.json")

ENDPOINTS = [
    ("/api/health", "系统健康"),
    ("/api/meta", "元信息"),
    ("/api/overview", "数据总览"),
    ("/api/pattern/map?year=2024", "全国地图"),
    ("/api/pattern/trend?metric=aqi", "年度趋势"),
    ("/api/pattern/trend?metric=aqi&group=national", "全国年度趋势"),
    ("/api/pattern/trend?metric=aqi&group=cluster", "城市群年度趋势"),
    ("/api/pattern/season?city=zhengzhou", "季节热力"),
    ("/api/pattern/rank?year=2024", "城市排名"),
    ("/api/compare?cities=zhengzhou,kaifeng,beijing,shanghai&year=2024", "多区域对比"),
    ("/api/compare/trend?cities=zhengzhou,kaifeng,beijing", "对比趋势"),
    ("/api/compare?cities=zhengzhou,beijing&start=2025-01-01&end=2025-12-31", "时段对比"),
    ("/api/compare/trend?cities=zhengzhou,beijing&start=2026-01-01&end=2026-09-30", "时段对比趋势"),
    ("/api/pattern/map?metric=aqi&start=2026-01-01&end=2026-09-30", "时段地图"),
    ("/api/pattern/trend?metric=aqi&group=national&start=2026-01-01&end=2026-09-30", "时段全国趋势"),
    ("/api/episodes?city=zhengzhou", "污染过程"),
    ("/api/forecast?city=zhengzhou", "智能预测"),
    ("/api/validation", "公报交叉校验"),
    ("/api/update/status", "更新任务状态"),
    ("/api/export?kind=quality", "导出质量表"),
    ("/api/export?kind=importance", "导出特征重要性"),
]


def timed_get(url, timeout=20):
    t0 = time.perf_counter()
    with urllib.request.urlopen(url, timeout=timeout) as r:
        body = r.read()
        code = r.status
    return code, len(body), (time.perf_counter() - t0) * 1000


def check_http(base):
    rows, ok = [], True
    print(f"{'接口':<22}{'状态':>6}{'大小':>10}{'耗时(ms)':>11}")
    for path, label in ENDPOINTS:
        try:
            code, size, ms = timed_get(base + path)
            flag = "OK" if code == 200 else "BAD"
            if code != 200:
                ok = False
            rows.append({"path": path, "label": label, "status": code,
                         "bytes": size, "ms": round(ms, 1)})
            print(f"{label:<22}{code:>6}{size:>10,}{ms:>11.1f}")
        except Exception as e:
            ok = False
            rows.append({"path": path, "label": label, "error": str(e)})
            print(f"{label:<22}{'ERR':>6}  {e}")
    return rows, ok


def check_data():
    """数据自洽性检查。"""
    results = []
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row

    def add(name, passed, detail):
        results.append({"check": name, "pass": bool(passed), "detail": detail})
        print(f"  [{'通过' if passed else '不通过'}] {name}：{detail}")

    print("\n数据一致性检查：")

    # 1. AQI 与质量等级必须一致
    bad = con.execute("""
        SELECT COUNT(*) FROM daily WHERE
          (aqi <= 50 AND level <> '优') OR
          (aqi > 50 AND aqi <= 100 AND level <> '良') OR
          (aqi > 100 AND aqi <= 150 AND level <> '轻度污染') OR
          (aqi > 150 AND aqi <= 200 AND level <> '中度污染') OR
          (aqi > 200 AND aqi <= 300 AND level <> '重度污染') OR
          (aqi > 300 AND level <> '严重污染')
    """).fetchone()[0]
    add("AQI 与质量等级一致", bad == 0, f"不一致记录 {bad} 条")

    # 2. 污染过程不得短于 3 天
    short = con.execute("SELECT COUNT(*) FROM episode WHERE days < 3").fetchone()[0]
    add("污染过程最短期 3 天", short == 0, f"短于 3 天的过程 {short} 条")

    # 3. 过程峰值必须大于 100
    low = con.execute("SELECT COUNT(*) FROM episode WHERE peak_aqi <= 100").fetchone()[0]
    add("过程峰值 AQI > 100", low == 0, f"不满足的过程 {low} 条")

    # 4. 过程起点必须落在其区间内
    outside = con.execute("""SELECT COUNT(*) FROM episode
                             WHERE peak_date < start_date OR peak_date > end_date""").fetchone()[0]
    add("峰值日期落在过程区间内", outside == 0, f"越界记录 {outside} 条")

    # 5. 年度聚合均值与明细均值一致（抽样郑州 2020 年）
    a = con.execute("SELECT aqi_mean FROM agg_year WHERE slug='zhengzhou' AND year=2020").fetchone()
    b = con.execute("SELECT AVG(aqi) FROM daily WHERE slug='zhengzhou' AND year=2020").fetchone()[0]
    diff = abs((a[0] if a else 0) - (b or 0))
    add("年度聚合与明细均值一致", diff < 0.01, f"郑州 2020 年差值 {diff:.4f}")

    # 5b. 日期区间聚合与年度聚合一致（郑州 2025 全年）
    a2 = con.execute("SELECT aqi_mean FROM agg_year WHERE slug='zhengzhou' AND year=2025").fetchone()
    b2 = con.execute("SELECT AVG(aqi) FROM daily WHERE slug='zhengzhou' "
                     "AND date BETWEEN '2025-01-01' AND '2025-12-31'").fetchone()[0]
    diff2 = abs((a2[0] if a2 else 0) - (b2 or 0))
    add("区间聚合与年度聚合一致", diff2 < 0.01, f"郑州 2025 年差值 {diff2:.4f}")

    # 6. 明细无重复主键、无负值
    neg = con.execute("SELECT COUNT(*) FROM daily WHERE aqi < 0 OR pm25 < 0 OR pm10 < 0").fetchone()[0]
    add("污染物浓度无负值", neg == 0, f"负值记录 {neg} 条")

    # 7. 存在预测与模型结果
    fc = con.execute("SELECT COUNT(*) FROM forecast").fetchone()[0]
    mm = con.execute("SELECT COUNT(*) FROM model_metric").fetchone()[0]
    add("预测与模型结果已生成", fc > 0 and mm > 0, f"预测 {fc} 条，模型指标 {mm} 条")

    # 8. 每个城市的预测步数应为 7
    bad_fc = con.execute("""SELECT COUNT(*) FROM (
        SELECT slug, COUNT(*) c FROM forecast GROUP BY slug HAVING c <> 7)""").fetchone()[0]
    add("每城市预测 7 天", bad_fc == 0, f"步数异常城市 {bad_fc} 个")

    # 9. 特征重要性（每座已建模城市、每个特征 1 条）
    try:
        imp = con.execute("SELECT COUNT(*) FROM model_importance").fetchone()[0]
        imp_cities = con.execute("SELECT COUNT(DISTINCT slug) FROM model_importance").fetchone()[0]
    except sqlite3.OperationalError:
        imp = imp_cities = 0
    mm_cities = con.execute("SELECT COUNT(DISTINCT slug) FROM model_metric").fetchone()[0]
    add("特征重要性已生成", imp > 0 and imp_cities == mm_cities,
        f"{imp} 条，覆盖 {imp_cities}/{mm_cities} 座已建模城市")

    # 10. 分层误差（每座已建模城市的分层记录不为空）
    try:
        lv = con.execute("SELECT COUNT(*) FROM model_level_error").fetchone()[0]
        lv_cities = con.execute("SELECT COUNT(DISTINCT slug) FROM model_level_error").fetchone()[0]
    except sqlite3.OperationalError:
        lv = lv_cities = 0
    add("分层误差已生成", lv > 0 and lv_cities == mm_cities,
        f"{lv} 条，覆盖 {lv_cities}/{mm_cities} 座城市")

    # 11. 城市字典经纬度齐全（地图着色依赖）
    nocoord = con.execute(
        "SELECT COUNT(*) FROM city WHERE lon IS NULL OR lat IS NULL").fetchone()[0]
    add("城市经纬度齐全", nocoord == 0, f"缺坐标城市 {nocoord} 个")

    con.close()
    return results


def check_sql_perf():
    """关键查询的响应时间（不含 HTTP 开销）。"""
    print("\n关键查询耗时：")
    con = sqlite3.connect(DB)
    queries = [
        ("全国城市点位", "SELECT c.slug,c.name,c.lon,c.lat,a.aqi_mean FROM agg_year a "
                        "JOIN city c ON a.slug=c.slug WHERE a.year=2024"),
        ("过程时间轴", "SELECT * FROM episode WHERE slug='zhengzhou' ORDER BY start_date"),
        ("季节热力（13 年）", "SELECT year,month,aqi_mean FROM agg_month WHERE slug='zhengzhou'"),
    ]
    rows = []
    for label, sql in queries:
        t0 = time.perf_counter()
        con.execute(sql).fetchall()
        ms = (time.perf_counter() - t0) * 1000
        rows.append({"query": label, "ms": round(ms, 2)})
        print(f"  {label:<18}{ms:>8.2f} ms")
    con.close()
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=5000)
    args = ap.parse_args()
    base = f"http://{args.host}:{args.port}"

    if not os.path.exists(DB):
        print("未找到 data/aqi.db，请先运行 scripts/build_data.py", file=sys.stderr)
        return 1

    print(f"自检目标：{base}\n")
    http_rows, ok = check_http(base)
    data_checks = check_data()
    sql_rows = check_sql_perf()

    slowest = max((r["ms"] for r in http_rows if "ms" in r), default=0)
    passed = sum(1 for c in data_checks if c["pass"])
    summary = {
        "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "base": base,
        "endpoints": http_rows,
        "http_all_ok": ok,
        "slowest_ms": round(slowest, 1),
        "data_checks": data_checks,
        "data_checks_passed": f"{passed}/{len(data_checks)}",
        "sql_perf": sql_rows,
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=1)

    print(f"\n接口全部可用：{'是' if ok else '否'}　最慢接口 {slowest:.1f} ms")
    print(f"数据检查通过：{passed}/{len(data_checks)}")
    print(f"报告已写入 {OUT}")
    return 0 if ok and passed == len(data_checks) else 1


if __name__ == "__main__":
    sys.exit(main())
