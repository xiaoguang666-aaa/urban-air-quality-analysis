# -*- coding: utf-8 -*-
"""生成数据字典：docs/数据字典.md 与 data/data_dictionary.json。

内容：
  1. 数据源与采集口径
  2. 原始字段（抓取所得 10 列）
  3. 派生字段（清洗后补出）
  4. SQLite 分析库各表的字段清单（由 PRAGMA table_info 读取，保证与库一致）
  5. 指标口径（等级、优良率、重污染、污染过程等）

用法：python scripts/build_dictionary.py
"""
import json
import os
import sqlite3
import sys
import datetime as dt

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

DB = os.path.join(ROOT, "data", "aqi.db")
OUT_MD = os.path.join(ROOT, "docs", "数据字典.md")
OUT_JSON = os.path.join(ROOT, "data", "data_dictionary.json")

# ---- 原始字段（站点日度表）----
RAW_FIELDS = [
    ("date", "日期", "YYYY-MM-DD", "—", "监测日期，主键组成部分"),
    ("aqi", "空气质量指数", "整数", "—", "0–500，按 HJ 633—2012 分级"),
    ("level", "质量等级", "文本", "—", "优/良/轻度污染/中度污染/重度污染/严重污染"),
    ("rank", "全国排名", "整数", "—", "当天 AQI 在全国城市中的排名（站点公布值）"),
    ("pm25", "PM2.5 24 小时平均", "浮点", "μg/m³", "细颗粒物"),
    ("pm10", "PM10 24 小时平均", "浮点", "μg/m³", "可吸入颗粒物"),
    ("no2", "NO2 24 小时平均", "浮点", "μg/m³", "二氧化氮"),
    ("so2", "SO2 24 小时平均", "浮点", "μg/m³", "二氧化硫"),
    ("co", "CO 24 小时平均", "浮点", "mg/m³", "一氧化碳"),
    ("o3", "O3 日最大 8 小时平均", "浮点", "μg/m³", "臭氧"),
]

# ---- 派生字段 ----
DERIVED_FIELDS = [
    ("year / month / dow / doy", "整数", "由 date 派生：年、月、星期（1=周一）、年内日序"),
    ("primary_pol", "文本", "首要污染物：六项污染物按 HJ 633—2012 计算 IAQI 后取最大者；最大 IAQI > 50 才认定"),
    ("primary_iaqi", "浮点", "首要污染物的 IAQI 值"),
    ("composite_aqi", "浮点", "由六项污染物反算的 AQI（= max IAQI），用于与公布 AQI 交叉校验"),
    ("gap_flagged", "布尔", "|composite_aqi − aqi| > 30 时标记为口径偏差（实测约 1.6% 记录）"),
    ("level（重标）", "文本", "以 aqi 为准重新标注等级，保证与分级标准一致"),
]

# ---- 表说明 ----
TABLE_NOTES = {
    "city": "城市字典：名称、拼音 slug、省份、城市群、经纬度与年度汇总",
    "daily": "清洗后的日度明细（城市 × 日期），一行一天",
    "agg_year": "年度预聚合立方体（城市 × 年）",
    "agg_month": "年月预聚合立方体（城市 × 年 × 月）",
    "agg_dow": "星期预聚合立方体（城市 × 星期）",
    "agg_season": "各月多年平均立方体（城市 × 月份）",
    "episode": "连续污染过程事件表",
    "quality": "逐城市数据质量报告",
    "model_metric": "预测模型评价：城市 × 模型 × 预测窗口的 RMSE/MAE/MAPE",
    "forecast": "未来 1–7 天 AQI 预测值及 5%–95% 区间",
    "backtest": "次日预测回测明细（实际值 vs 预测值）",
    "model_importance": "置换特征重要性：打乱该特征后 MAE 的增量",
    "model_level_error": "按实际 AQI 等级分层的误差（RMSE/MAE/MAPE/bias）",
    "meta": "构建元信息（城市数、记录数、构建时间、标准版本）",
}

FIELD_NOTES = {
    "slug": "城市拼音标识（站点 URL 中的城市名）",
    "name": "城市中文名",
    "province": "所属省级行政区全称",
    "province_short": "省级行政区简称",
    "cluster": "城市群归属（中原城市群/京津冀/长三角/珠三角/成渝/其他）",
    "lon / lat": "经度 / 纬度（GCJ-02）",
    "rows": "有效记录条数",
    "n": "样本天数",
    "aqi_mean": "AQI 均值",
    "pm25_mean": "PM2.5 年均值（μg/m³）",
    "pm10_mean": "PM10 年均值（μg/m³）",
    "no2_mean": "NO2 年均值（μg/m³）",
    "so2_mean": "SO2 年均值（μg/m³）",
    "co_mean": "CO 年均值（mg/m³）",
    "o3_mean": "O3 年均值（μg/m³）",
    "good_rate": "优良率（AQI ≤ 100 的天数占比，%）",
    "heavy_days": "重污染天数（AQI > 200）",
    "pm25_dominant": "PM2.5 作为首要污染物的天数占比（仅统计超标日）",
    "o3_dominant": "O3 作为首要污染物的天数占比（仅统计超标日）",
    "rank_mean": "全国排名均值（站点公布）",
    "expected_days": "应有天数（首条记录到全局截止日）",
    "missing_days": "缺测天数 = 应有天数 − 记录数",
    "missing_rate": "缺测率（%）",
    "gap_flagged": "口径偏差记录数（反算 AQI 与公布值差 > 30）",
    "gap_rate": "口径偏差率（%）",
    "duplicates": "重复日期条数（去重前）",
    "dropped": "被丢弃的无效行数",
    "first_date / last_date": "该城市首/末条记录日期",
    "start_date / end_date": "污染过程起止日期",
    "days": "污染过程持续天数",
    "peak_aqi": "过程内峰值 AQI",
    "peak_date": "峰值出现日期",
    "peak_level": "峰值对应等级",
    "mean_aqi": "过程内 AQI 均值",
    "primary_label": "过程首要污染物（出现次数最多的）",
    "primary_share": "首要污染物占比",
    "model": "模型名（Ridge / HistGradientBoosting / RandomForest / MLP / Persistence / SeasonalNaive）",
    "horizon": "预测步长（天）",
    "rmse / mae / mape": "均方根误差 / 平均绝对误差 / 平均绝对百分比误差（%）",
    "n_test": "测试集样本数",
    "test_start / test_end": "测试集起止日期",
    "target_date": "预测目标日期",
    "yhat / lo / hi": "预测值 / 5% 分位下界 / 95% 分位上界",
    "actual / pred": "回测实际值 / 预测值",
    "feature": "特征列名（如 aqi_lag1、aqi_roll7_mean、pm25_lag1、clim_gap 等）",
    "importance": "置换重要性（MAE 增量，越大越重要）",
    "importance_std": "置换重要性的标准差",
    "rank": "重要性排名（1 为最重要）；在 daily 表中为站点公布的全国排名",
    "level": "AQI 等级",
    "bias": "平均有符号误差（预测−实际），负值表示系统性低估",
    "value": "meta 表的键值",
}


def table_info(con, table):
    rows = con.execute(f"PRAGMA table_info({table})").fetchall()
    return [(r[1], r[2], r[3], r[4]) for r in rows]  # name, type, notnull, dflt


def main():
    con = sqlite3.connect(DB)
    # sqlite_sequence 是 SQLite 为 AUTOINCREMENT 建的内部表，不属于业务表
    tables = [r[0] for r in con.execute(
        "SELECT name FROM sqlite_master WHERE type='table' "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    meta = {r[0]: r[1] for r in con.execute("SELECT key, value FROM meta")}

    md = []
    md.append("# 数据字典")
    md.append("")
    md.append("城市空气质量多维分析与可视化系统 · 数据集说明")
    md.append("")
    md.append(f"> 生成时间：{dt.datetime.now().strftime('%Y-%m-%d %H:%M')}　"
              f"数据覆盖：{meta.get('global_start', '')} ~ {meta.get('global_end', '')}　"
              f"城市 {meta.get('cities', '')} 个　记录 {meta.get('rows', '')} 条")
    md.append("")
    md.append("## 1. 数据来源与采集")
    md.append("")
    md.append("- **来源**：天气后报城市空气质量栏目（tianqihoubao.com/aqi），公开日度数据，无需注册。")
    md.append("- **采集方式**：按「城市 × 月份」抓取静态 HTML 表格，每日一行。")
    md.append("- **范围**：2014-01-01 ~ 2026-09-30，覆盖全国 337 个地级及以上城市。")
    md.append("- **限速与续抓**：每线程 0.45 秒/次；增量写入、按日期去重，中断后可断点续抓。")
    md.append("- **口径依据**：GB 3095—2012《环境空气质量标准》、HJ 633—2012《环境空气质量指数（AQI）技术规定（试行）》。")
    md.append("")
    md.append("## 2. 原始字段（每城市一个 CSV，10 列）")
    md.append("")
    md.append("| 字段 | 含义 | 类型 | 单位 | 说明 |")
    md.append("|---|---|---|---|---|")
    for f, name, typ, unit, note in RAW_FIELDS:
        md.append(f"| `{f}` | {name} | {typ} | {unit} | {note} |")
    md.append("")
    md.append("## 3. 派生字段（清洗阶段计算）")
    md.append("")
    md.append("| 字段 | 类型 | 说明 |")
    md.append("|---|---|---|")
    for f, typ, note in DERIVED_FIELDS:
        md.append(f"| `{f}` | {typ} | {note} |")
    md.append("")
    md.append("## 4. 指标口径")
    md.append("")
    md.append("| 指标 | 定义 |")
    md.append("|---|---|")
    md.append("| AQI 分级 | 优 0–50；良 51–100；轻度污染 101–150；中度污染 151–200；重度污染 201–300；严重污染 >300 |")
    md.append("| 首要污染物 | 六项污染物分别按 HJ 633—2012 分段线性插值求 IAQI，取最大者；最大 IAQI > 50 才认定 |")
    md.append("| 优良率 | AQI ≤ 100 的天数 ÷ 有效记录天数 × 100% |")
    md.append("| 重污染天数 | AQI > 200 的天数 |")
    md.append("| 污染过程 | 连续 3 天及以上 AQI > 100；统计起止、持续天数、峰值 AQI、峰值日期、过程均值、首要污染物 |")
    md.append("| 缺测率 | (应有天数 − 实际记录数) ÷ 应有天数；不插值，仅标记 |")
    md.append("| 口径偏差 | 由六项污染物反算的 AQI 与公布 AQI 相差超过 30，标记为口径偏差 |")
    md.append("| 污染物结构 | 各污染物年均浓度 ÷ GB 3095—2012 二级限值（PM2.5 35、PM10 70、SO2 60、NO2 40、CO 4、O3 160） |")
    md.append("| 预测窗口 | 1 / 3 / 7 天；测试集为最近 12 个月，时间外推划分 |")
    md.append("")
    md.append("## 5. 分析库表结构（data/aqi.db）")
    md.append("")
    md.append(f"共 {len(tables)} 张表：")
    md.append("")
    for t in tables:
        md.append(f"### `{t}` — {TABLE_NOTES.get(t, '')}")
        md.append("")
        md.append("| 字段 | 类型 | 说明 |")
        md.append("|---|---|---|")
        for name, typ, _, _ in table_info(con, t):
            note = FIELD_NOTES.get(name, FIELD_NOTES.get(
                name.replace("primary_pol", "primary"), ""))
            md.append(f"| `{name}` | {typ} | {note} |")
        md.append("")

    md.append("## 6. 城市字典字段（data/city_dict.json）")
    md.append("")
    md.append("| 字段 | 说明 |")
    md.append("|---|---|")
    for f in ["slug", "name", "province", "province_short", "lon", "lat", "cluster"]:
        md.append(f"| `{f}` | {FIELD_NOTES.get(f, '')} |")
    md.append("")
    md.append("## 7. 数据文件清单")
    md.append("")
    md.append("| 文件 | 说明 |")
    md.append("|---|---|")
    md.append("| `data/aqi/*.csv` | 原始日度记录，每城市一个文件 |")
    md.append("| `data/cities.json` | 站点城市索引（337 个，含拼音与省份） |")
    md.append("| `data/city_dict.json` | 城市字典（补经纬度与城市群） |")
    md.append("| `data/aqi.db` | SQLite 分析库（明细 + 预聚合 + 事件 + 模型） |")
    md.append("| `data/_quality.json` | 逐城市质量报告 |")
    md.append("| `data/_selftest.json` | 系统自检结果 |")
    md.append("")

    os.makedirs(os.path.dirname(OUT_MD), exist_ok=True)
    with open(OUT_MD, "w", encoding="utf-8") as f:
        f.write("\n".join(md))

    # JSON 版：供程序读取 / 前端展示
    payload = {
        "generated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "meta": meta,
        "raw_fields": [{"field": f, "name": n, "type": t, "unit": u, "note": d}
                       for f, n, t, u, d in RAW_FIELDS],
        "derived_fields": [{"field": f, "type": t, "note": d} for f, t, d in DERIVED_FIELDS],
        "tables": {t: {"note": TABLE_NOTES.get(t, ""),
                       "columns": [{"name": n, "type": ty} for n, ty, _, _ in table_info(con, t)]}
                   for t in tables},
    }
    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)

    con.close()
    print(f"saved: {OUT_MD}")
    print(f"saved: {OUT_JSON}  ({len(tables)} 张表)")


if __name__ == "__main__":
    main()
