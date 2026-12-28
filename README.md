# 城市空气质量时空分析与可视化系统

一个面向本科毕业设计的空气质量数据分析与可视化项目。系统使用公开日度空气质量数据，完成数据治理、污染过程识别、多模型预测对照和分层误差评价，并通过本地化的 Flask + SQLite + ECharts 页面展示结果。

> **项目状态**：当前仓库是可离线运行的原型与复现实验代码。开题评审后，研究方向按导师意见收窄为 **《基于时空特征挖掘的城市空气质量多维分析与误差诊断》**：复用已有数据、数据库、六模型和离线系统，以“总体预测表现与重污染日实际表现的差异”为主线开展误差诊断。重污染样本加权 Ridge 仅作为可选探索，不是毕业前提，也不存在“校正已经有效”的结论。

## 界面预览

| 数据总览 | 时空格局 |
|---|---|
| ![数据总览](docs/screenshots/01_数据总览.png) | ![时空格局](docs/screenshots/02_时空格局.png) |
| **多区域对比** | **污染过程** |
| ![多区域对比](docs/screenshots/03_多区域对比.png) | ![污染过程](docs/screenshots/04_污染过程.png) |
| **未来 7 天 AQI 预测** | **报告导出** |
| ![预测](docs/screenshots/05_智能预测.png) | ![报告导出](docs/screenshots/06_报告导出.png) |

## 主要功能

1. **数据总览**：城市数、有效记录数、时间范围、缺测率、AQI 等级构成、数据台账。
2. **时空格局**：任意起止日期的全国/河南地图、城市排名、月度趋势、热力图和月份/星期变化。
3. **多区域对比**：最多 6 个城市的污染物结构、浓度对比、趋势和对比表。
4. **污染过程**：按城市、年份、最短持续天数筛选污染过程，查看时间轴、频次、峰值和明细。
5. **AQI 预测展示**：未来 7 天预测及区间、六模型在 1/3/7 天窗口的指标、次日回测、特征重要性和分层误差。
6. **报告导出**：质量、年度、污染事件、模型评价、特征重要性、分层误差等 CSV。

界面和接口均可在无外网连接时使用；首次安装 Python 依赖和下载数据需要网络。

## 快速开始

### 1. 环境

- Python 3.12+（开发与回测在 Windows / Python 3.14 上完成）
- 普通 PC 即可，不需要 GPU
- Git、可选的 GitHub CLI

```bash
git clone https://github.com/xiaoguang666-aaa/urban-air-quality-analysis.git
cd urban-air-quality-analysis

python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
# Windows cmd:        .venv\Scripts\activate.bat
# macOS/Linux:        source .venv/bin/activate

pip install -r requirements.txt
```

### 2. 获取运行数据

Git 仓库不直接保存较大的 SQLite 数据库和原始抓取表；它们作为本仓库 **v1.0.0 Release** 的公开附件提供，下载脚本会校验 SHA-256：

```bash
python scripts/download_release_data.py
```

该命令下载 `aqi.db.gz`，解压为 `data/aqi.db`（约 240 MB），并校验解压后数据库的 SHA-256。也可从 Releases 页面手动下载 `aqi.db.gz` 后解压到 `data/aqi.db`。

如需从原始 CSV 重建数据库，可下载原始表：

```bash
python scripts/download_release_data.py --raw
```

### 3. 启动

```bash
python app.py
```

浏览器打开 <http://127.0.0.1:5000>。Windows 也可双击 `启动系统.bat`（需先完成数据下载）。

## 数据来源、范围与限制

- **来源**：天气后报公开空气质量历史栏目（`https://www.tianqihoubao.com/aqi/`），按城市 × 月份抓取静态日度表。它是第三方聚合数据，不是本仓库作者产生的原始监测数据，也不是官方实时发布接口。
- **范围**：实际入库覆盖 337 个地级及以上城市，2014-01-01 至 2026-09-30，共 1,469,106 条有效日度记录，约 12.7 年。
- **字段**：日期、AQI、质量等级、全国排名，以及 PM2.5、PM10、NO2、SO2、CO、O3。
- **缺失**：整体缺测率约 2.37%；缺测逐城标记，不随意插补。2014 年仅有 164 城，2026 年仅有 1—9 月，各年覆盖城市数不一致，长期比较采用同口径或同期。
- **口径提示**：第三方 O3 列与官方日最大 8 小时滑动平均口径不完全一致；涉及臭氧及优良率的结论只作参考。PM2.5 与重污染识别结论在 2023—2025 年公报对照中基本一致，详细差异见 `docs/交叉校验.md`。
- **用途限制**：数据与模型结果仅供学习、教学和科研复现，不用于商业再分发，不替代生态环境部门或商业机构的正式监测、预报和健康建议。第三方数据权利归原来源，详见 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)。

### 数据发布资产

| 文件 | 内容 | 解压后 |
|---|---|---:|
| `aqi.db.gz` | 可直接运行的 SQLite 分析库，含明细、预聚合、污染过程、模型结果 | 约 240 MB |
| `raw-aqi-csv.zip` | 抓取得到的城市原始 CSV，可用于 `build_data.py` 重建 | 约 61 MB |

`aqi.db` 解压后的 SHA-256：
`371f1a9b438e595ad14b34e809741013dac8337e28678f4b6644b67864abb66a`

## 数据库与模型概要

SQLite 分析库有 14 张表，核心表包括：

- `daily`：城市日度明细（1,469,106 行）
- `agg_year` / `agg_season` / `agg_month` / `agg_dow`：年度、季节、月度、星期预聚合
- `episode`：连续污染过程（22,338 次）
- `model_metric` / `model_level_error` / `model_importance` / `backtest` / `forecast`：预测实验、分层误差、特征重要性、逐日回测与未来预测
- `city` / `quality` / `meta`：城市字典、质量检查、版本元信息

完整字段和口径见 [`docs/数据字典.md`](docs/数据字典.md)。

### 已有基线结果（337 城城市级平均）

| 模型 | 1 天 MAPE | 3 天 MAPE | 7 天 MAPE |
|---|---:|---:|---:|
| Ridge | **21.99%** | **28.93%** | **30.18%** |
| RandomForest | 23.53% | 32.96% | 34.88% |
| HistGradientBoosting | 23.77% | 33.32% | 34.99% |
| MLP | 23.85% | 31.50% | 34.30% |
| Persistence（持续性基线） | 23.62% | 36.44% | 39.67% |
| SeasonalNaive（季节朴素基线） | 44.23% | 44.30% | 44.15% |

数据划分按时间顺序，各城市最近约 365 天为测试期；所有特征仅使用预测原点及之前的信息。指标有 RMSE、MAE、MAPE，并保存特征重要性、逐日回测与按实际污染等级的分层误差。`model_metric`、`model_level_error` 共覆盖 6 模型 × 3 窗口的城市级结果；`backtest` 为其中 4 个学习模型的次日逐日预测。

### 当前研究主线：误差诊断

总体 MAPE 最低不等于重污染日可靠。按实际数据库独立复算：

- Ridge 在 1/3/7 天的总体平均 MAPE 为 **21.99% / 28.93% / 30.18%**，六个模型中最低；
- 全期次日回测中，337 城的城市等权 MAE：Ridge **13.02**、持续性基线 **13.95**；为分析重度日，限定到有足够重度样本的同一 86 城，整体 MAE 为 **19.23 / 20.73**；
- 只看这 86 城的 **723 个重度污染城市-日（AQI 201—300）**：Ridge 城市等权 MAE **132.31**、持续性 **110.26**；按日加权为 **113.65 / 93.84**；
- 86 城中有 **74 城**出现“全期 Ridge 更准、重度日持续性更准”；723 个重度日中 Ridge 低估 **700 次**，持续性也低估 **519 次**；
- 重度日样本各城中位仅 5 天，城市等权与按日加权结果有差距，报告须同时给出；持续性也倾向报低，说明存在共同预测难点，不能把全部低估都归因于模型“向均值收缩”；
- 上述是已有测试时段的描述性结果，成因及跨时段稳定性仍需进一步研究，不是新算法或校正有效的证明。

后续拟从五个维度诊断：污染等级、城市空间、时间季节、预测期限、污染过程阶段。重点是**污染突然加重与持续污染时的误差差异**，把已有过程识别、时空分析和预测模型结合；加权 Ridge 只作可选探索，即使改进不理想，误差诊断仍构成论文成果。方法与结果见 [`误差诊断选题依据及独立复核`](docs/误差诊断选题依据_独立复核.md)，复核SQL见 [`次日预测误差复核.sql`](docs/次日预测误差复核_独立核验.sql)。

相关技术报告：[`模型评价补充`](docs/模型评价补充.md)、[`稳健性验证`](docs/稳健性验证.md)、[`测试报告`](docs/测试报告.md)。

## 复现实验与开发

```bash
# 使用原始 CSV 走完整管线：建库 → 训练/评价 → 数据字典 → 官方公报校验
python scripts/run_pipeline.py

# 若尚未抓取 CSV：从公开页面抓取（受第三方站点可达性、限速影响）
python scripts/run_pipeline.py --crawl --workers 2
```

全部 337 城 × 6 模型 × 3 窗口的训练耗时依赖机器配置（原开发机约二十余分钟），单城市调试可运行 `python scripts/train_models.py --cities zhengzhou`。预测输出与统计结果可用 `scripts/analyze_model_evidence.py`、`scripts/analyze_robustness.py`、`scripts/selftest.py` 复核。

当前仓库已有六模型基线与结果汇总，尚未实现后续计划中的五维误差诊断脚本、过程阶段误差对照、预测页面扩展和可选加权 Ridge 实验；这些是协作者后续可继续开发的部分。

### 目录结构

```text
app.py                      Flask 入口与 API/导出
core/                       查询、聚合、入库、污染过程识别与更新服务
templates/index.html        前端页面
static/                     本地 CSS/JS、ECharts、GeoJSON 地图
scripts/crawl_cities.py     公开日度页抓取器
scripts/build_data.py       CSV → SQLite/预聚合/事件
scripts/train_models.py     六模型 × 三窗口实验与回测
scripts/analyze_*.py        模型证据、稳健性复核
scripts/selftest.py         API/响应/一致性检查
scripts/run_pipeline.py     端到端调度
data/aqi.db                 运行时下载（不在 Git 历史中）
docs/                       数据字典、验证与测试说明、界面截图
```

## 协作

- 公开仓库的协作者可直接创建分支、提交和发起 Pull Request；建议主分支保持可运行，小步提交并写清改动目的。
- 运行数据和大型公共文件不提交到 Git；新增派生数据时记录生成脚本和校验值。
- 提交前请确认不包含个人身份信息、签名、账号令牌或未授权转载的文献全文。

## License

项目自写代码采用 MIT License；第三方组件与数据不适用该许可，详见 [`LICENSE`](LICENSE) 与 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)。
