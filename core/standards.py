# -*- coding: utf-8 -*-
"""空气质量标准实现：AQI 分级与分指数（IAQI）计算。

依据：
  * GB 3095—2012《环境空气质量标准》
  * HJ 633—2012《环境空气质量指数（AQI）技术规定（试行）》
"""
from __future__ import annotations

import math

# AQI 六级分级（HJ 633—2012）
GRADES = [
    (0, 50, "优", "#00e400"),
    (51, 100, "良", "#e8e800"),
    (101, 150, "轻度污染", "#ff7e00"),
    (151, 200, "中度污染", "#ff0000"),
    (201, 300, "重度污染", "#99004c"),
    (301, 500, "严重污染", "#7e0023"),
]
GRADE_NAMES = ["优", "良", "轻度污染", "中度污染", "重度污染", "严重污染"]
# 重污染天数口径：AQI > 200（重度及以上）
HEAVY_THRESHOLD = 200
# 优良口径：AQI <= 100
GOOD_THRESHOLD = 100
# 污染过程定义：连续 3 天及以上 AQI > 100
EPISODE_MIN_DAYS = 3
EPISODE_AQI = 100

# IAQI 分段（HJ 633—2012 表 1）：IAQI 分界点
IAQI_LEVELS = [0, 50, 100, 150, 200, 300, 400, 500]

# 各污染物浓度分界点，与 IAQI_LEVELS 一一对应。
# PM2.5/PM10/SO2/NO2 取 24 小时平均限值；CO 取 24 小时平均（mg/m³）；
# O3 取日最大 8 小时滑动平均（HJ 633 表 1 中 8 小时分指数）。
BREAKPOINTS = {
    "pm25": [0, 35, 75, 115, 150, 250, 350, 500],
    "pm10": [0, 50, 150, 250, 350, 420, 500, 600],
    "so2": [0, 50, 150, 475, 800, 1600, 2100, 2620],
    "no2": [0, 40, 80, 180, 280, 565, 750, 940],
    "co": [0, 2, 4, 14, 24, 36, 48, 60],
    "o3": [0, 100, 160, 215, 265, 800, None, None],
}

POLLUTANT_LABELS = {
    "pm25": "PM2.5", "pm10": "PM10", "so2": "SO2",
    "no2": "NO2", "co": "CO", "o3": "O3",
}
POLLUTANTS = list(POLLUTANT_LABELS)

# 单位说明（用于前端标注）
UNITS = {"pm25": "μg/m³", "pm10": "μg/m³", "so2": "μg/m³",
         "no2": "μg/m³", "co": "mg/m³", "o3": "μg/m³"}

# GB 3095—2012 二级浓度限值，用于「污染物结构」对比：
#   PM2.5 / PM10 / SO2 / NO2 —— 年平均二级限值
#   CO —— 24 小时平均二级限值；O3 —— 日最大 8 小时平均二级限值
# 各污染物均无年均标准的项取相应历时限值，使雷达图各轴统一为「占限值比例」，
# 数值越低表示越清洁，避免不同量纲直接比较。
STANDARD_LIMITS = {"pm25": 35.0, "pm10": 70.0, "so2": 60.0,
                   "no2": 40.0, "co": 4.0, "o3": 160.0}
LIMIT_NOTE = ("PM2.5/PM10/SO2/NO2 为年均二级限值，CO 为 24 小时平均二级限值，"
              "O3 为日最大 8 小时平均二级限值（GB 3095—2012）。"
              "口径提示：第三方数据源的 O3 列明显偏低（P90 约 106 μg/m³），"
              "臭氧相关结论仅作参考，详见 docs/交叉校验.md")


def grade_of(aqi: float) -> str:
    """由 AQI 数值返回质量等级名称。"""
    for lo, hi, name, _ in GRADES:
        if aqi <= hi:
            return name
    return GRADE_NAMES[-1]


def grade_color(aqi: float) -> str:
    for lo, hi, _, color in GRADES:
        if aqi <= hi:
            return color
    return GRADES[-1][3]


def iaqi(pollutant: str, concentration: float) -> float | None:
    """单项污染物分指数 IAQI（HJ 633—2012 线性插值，向上取整）。"""
    if concentration is None:
        return None
    try:
        c = float(concentration)
    except (TypeError, ValueError):
        return None
    if math.isnan(c) or c < 0:
        return None
    bp = BREAKPOINTS.get(pollutant)
    if not bp:
        return None
    # 超出最高分界点按 500 计
    for i in range(len(IAQI_LEVELS) - 1):
        lo_c, hi_c = bp[i], bp[i + 1]
        if hi_c is None:
            return None
        if lo_c <= c <= hi_c:
            lo_i, hi_i = IAQI_LEVELS[i], IAQI_LEVELS[i + 1]
            value = (hi_i - lo_i) / (hi_c - lo_c) * (c - lo_c) + lo_i
            return float(math.ceil(value))
    if c > bp[-1]:
        return 500.0
    return None


def primary_pollutant(row: dict) -> tuple[str | None, float | None]:
    """计算首要污染物：IAQI 最大且大于 50 的污染物；全不超标时按最大 IAQI 给出。

    返回 (污染物字段名, 其 IAQI)。若所有污染物都无有效值返回 (None, None)。
    """
    best, best_val = None, -1.0
    for p in POLLUTANTS:
        v = iaqi(p, row.get(p))
        if v is None:
            continue
        if v > best_val:
            best, best_val = p, v
    if best is None:
        return None, None
    # 全部 IAQI <= 50 时按标准不设首要污染物，此处仍返回最大值供分析使用
    return best, best_val


def composite_aqi(row: dict) -> float | None:
    """由六项污染物反算 AQI，用于与实际 AQI 交叉校验。"""
    vals = [iaqi(p, row.get(p)) for p in POLLUTANTS]
    vals = [v for v in vals if v is not None]
    if not vals:
        return None
    return float(max(vals))
