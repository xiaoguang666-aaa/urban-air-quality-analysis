# -*- coding: utf-8 -*-
"""空气质量多维分析系统的核心分析层。

模块划分：
  standards  标准与指标（AQI 分级、IAQI 计算、首要污染物）
  ingest     数据读取与清洗
  episodes   连续污染过程识别
  aggregate  预聚合立方体与 SQLite 构建
"""

__version__ = "1.0.0"
