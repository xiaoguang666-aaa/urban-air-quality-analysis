# -*- coding: utf-8 -*-
"""时序预测实验：特征构造、多模型对比、多步预测与递归外推。

设置（见开题报告 3.2 节第 4 项、4.4 节）：
  * 预测对象：单城市 AQI 日序列
  * 预测窗口：1 天、3 天、7 天
  * 训练/测试划分：按时间外推，最近 12 个月为测试集
  * 特征：滞后项、滑动统计、日历周期、污染物协同特征、年份趋势
  * 模型：HistGradientBoosting、RandomForest、MLP、Ridge、季节朴素、持续性

关键约束：特征在 t 时刻只使用 t 及之前的信息，标签为 t+h 的 AQI，
严格避免前视泄漏（见报告 6.2 节难点 3）。

用法：
    python scripts/train_models.py                 # 全部城市
    python scripts/train_models.py --cities zhengzhou,kaifeng
"""
import argparse
import datetime as dt
import json
import math
import os
import sqlite3
import sys

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor, RandomForestRegressor
from sklearn.impute import SimpleImputer
from sklearn.linear_model import Ridge
from sklearn.neural_network import MLPRegressor
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

DB = os.path.join(ROOT, "data", "aqi.db")
HORIZONS = (1, 3, 7)
TEST_DAYS = 365          # 测试集为最近 12 个月
FORECAST_DAYS = 7        # 递归外推 7 天
MIN_TRAIN = 400          # 训练样本下限，不足则跳过该城市
BASE_YEAR = 2014         # 年份趋势基准年（数据集起始年）
POLLS = ["pm25", "pm10", "no2", "so2", "co", "o3"]

DDL = """
DROP TABLE IF EXISTS model_metric;
DROP TABLE IF EXISTS forecast;
DROP TABLE IF EXISTS backtest;
DROP TABLE IF EXISTS model_importance;
DROP TABLE IF EXISTS model_level_error;

CREATE TABLE model_metric(
  slug TEXT, model TEXT, horizon INTEGER,
  rmse REAL, mae REAL, mape REAL, n_test INTEGER,
  test_start TEXT, test_end TEXT,
  PRIMARY KEY(slug, model, horizon)
);
CREATE TABLE forecast(
  slug TEXT, model TEXT, target_date TEXT, horizon INTEGER,
  yhat REAL, lo REAL, hi REAL
);
CREATE TABLE backtest(
  slug TEXT, model TEXT, date TEXT, actual REAL, pred REAL
);
CREATE TABLE model_importance(
  slug TEXT, model TEXT, feature TEXT,
  importance REAL, importance_std REAL, rank INTEGER,
  PRIMARY KEY(slug, model, feature)
);
CREATE TABLE model_level_error(
  slug TEXT, model TEXT, horizon INTEGER, level TEXT,
  n INTEGER, rmse REAL, mae REAL, mape REAL, bias REAL,
  PRIMARY KEY(slug, model, horizon, level)
);
"""

# 按污染等级分层报告误差（开题报告 4.4 节：避免总体指标掩盖重污染时段的偏差）
GRADE_NAMES = ["优", "良", "轻度污染", "中度污染", "重度污染", "严重污染"]


def grade_of(value):
    """AQI 数值 -> 等级名称（HJ 633—2012 六级）。"""
    for bound, name in zip((50, 100, 150, 200, 300), GRADE_NAMES):
        if value <= bound:
            return name
    return GRADE_NAMES[-1]


def stratified_metrics(y_true, y_pred):
    """按实际 AQI 等级分层计算误差。

    返回 [(level, n, rmse, mae, mape, bias), ...]，bias 为平均有符号误差（预测−实际），
    正值表示系统性高估、负值表示低估。
    """
    y = np.asarray(y_true, dtype=float)
    p = np.asarray(y_pred, dtype=float)
    mask = ~(np.isnan(y) | np.isnan(p))
    y, p = y[mask], p[mask]
    out = []
    for name in GRADE_NAMES:
        sel = np.array([grade_of(v) == name for v in y])
        if sel.sum() < 3:
            continue
        yy, pp = y[sel], p[sel]
        err = pp - yy
        out.append((
            name, int(sel.sum()),
            round(float(np.sqrt(np.mean(err ** 2))), 2),
            round(float(np.mean(np.abs(err))), 2),
            round(float(np.mean(np.abs(err / np.maximum(np.abs(yy), 1e-6))) * 100), 2),
            round(float(np.mean(err)), 2),
        ))
    return out


def permutation_importance(pipe, X, y, n_repeats=3, seed=42):
    """置换重要性：逐列打乱取值后 MAE 的增量（越大越重要）。

    用测试集计算，模型无关，可解释为「该特征被随机打乱后预测误差上升多少」。
    返回 [(feature, mean, std), ...]。
    """
    rng = np.random.RandomState(seed)
    base = float(np.mean(np.abs(np.asarray(y, dtype=float) - np.asarray(pipe.predict(X), dtype=float))))
    rows = []
    for col in X.columns:
        vals = []
        for _ in range(n_repeats):
            Xp = X.copy()
            Xp[col] = rng.permutation(Xp[col].values)
            mae = float(np.mean(np.abs(np.asarray(y, dtype=float) - np.asarray(pipe.predict(Xp), dtype=float))))
            vals.append(mae - base)
        rows.append((col, float(np.mean(vals)), float(np.std(vals))))
    return rows


def load_series(con, slug):
    df = pd.read_sql_query(
        "SELECT date, aqi, pm25, pm10, no2, so2, co, o3 FROM daily WHERE slug=? ORDER BY date",
        con, params=(slug,))
    if df.empty:
        return df
    df["date"] = pd.to_datetime(df["date"])
    df = df.set_index("date")
    full = pd.date_range(df.index.min(), df.index.max(), freq="D")
    return df.reindex(full)


def _climatology(base: pd.DataFrame) -> pd.Series:
    """各「年-月」在**此前所有年份**上的累计均值，作为季节气候态特征。

    防泄漏：日期 t 的取值只用到 year < t.year 的同月均值，绝不包含当年或未来年份。
    没有这一项时，模型拿到的特征全部只描述「当前水平」，7 天外推会退化为一条直线。
    """
    idx = base.index
    aqi = base["aqi"]
    ym = aqi.groupby([idx.year, idx.month]).mean()      # MultiIndex (year, month)
    lookup = {}
    for m in range(1, 13):
        try:
            s = ym.xs(m, level=1).sort_index()
        except KeyError:
            continue
        cum = s.expanding().mean().shift(1)             # 截至上一年
        for y, v in cum.items():
            lookup[(int(y), m)] = v
    return pd.Series(
        [lookup.get((int(y), int(m))) for y, m in zip(idx.year, idx.month)],
        index=idx, dtype="float64")


def make_design(base: pd.DataFrame, horizon: int):
    """构造特征矩阵与标签。所有特征仅使用 t 及之前的信息。"""
    f = pd.DataFrame(index=base.index)
    aqi = base["aqi"]

    # 滞后项（t, t-1, ... t-6）
    for k in range(1, 8):
        f[f"aqi_lag{k}"] = aqi.shift(k - 1)

    # 滑动统计：窗口在 t 时刻结束，只含历史
    f["aqi_roll7_mean"] = aqi.rolling(7, min_periods=7).mean()
    f["aqi_roll7_std"] = aqi.rolling(7, min_periods=7).std()
    f["aqi_roll30_mean"] = aqi.rolling(30, min_periods=25).mean()
    f["aqi_roll30_std"] = aqi.rolling(30, min_periods=25).std()
    f["aqi_roll90_mean"] = aqi.rolling(90, min_periods=70).mean()

    # 日历周期
    idx = base.index
    f["month"] = idx.month
    f["dow"] = idx.dayofweek + 1        # 1=周一 … 7=周日
    f["doy"] = idx.dayofyear
    f["sin1"] = np.sin(2 * math.pi * idx.dayofyear / 365.25)
    f["cos1"] = np.cos(2 * math.pi * idx.dayofyear / 365.25)
    f["sin2"] = np.sin(4 * math.pi * idx.dayofyear / 365.25)
    f["cos2"] = np.cos(4 * math.pi * idx.dayofyear / 365.25)

    # 污染物协同特征（滞后 1 天）
    for p in POLLS:
        if p in base.columns:
            f[f"{p}_lag1"] = base[p].shift(1)

    # 年份趋势，用于刻画长时序非平稳（报告 6.2 节难点 2）
    f["year_idx"] = idx.year - BASE_YEAR

    # 季节气候态：同月历史均值与该均值之差，提供「这个季节通常多脏」的信息
    clim = _climatology(base)
    f["clim_month"] = clim
    f["clim_gap"] = aqi - clim

    y = aqi.shift(-horizon)
    return f, y


def metrics(y, yhat):
    y = np.asarray(y, dtype=float)
    yhat = np.asarray(yhat, dtype=float)
    m = ~(np.isnan(y) | np.isnan(yhat))
    y, yhat = y[m], yhat[m]
    if len(y) == 0:
        return None
    rmse = float(np.sqrt(np.mean((y - yhat) ** 2)))
    mae = float(np.mean(np.abs(y - yhat)))
    denom = np.where(np.abs(y) < 1e-6, np.nan, np.abs(y))
    mape = float(np.nanmean(np.abs((y - yhat) / denom)) * 100)
    return {"rmse": round(rmse, 2), "mae": round(mae, 2), "mape": round(mape, 2), "n": len(y)}


def build_models(seed=42):
    """
    Ridge 为线性基线，MLP 为神经网络，HGB 与 RF 为树模型（对应报告 2.2 节的对比设计）。
    本机 Python 3.14 无 LightGBM 发行版，故以 sklearn 的 HGB 作为梯度提升树实现。
    """
    return {
        "HistGradientBoosting": Pipeline([
            ("imp", SimpleImputer(strategy="median")),
            ("m", HistGradientBoostingRegressor(
                max_iter=300, learning_rate=0.06, max_depth=6,
                min_samples_leaf=15, random_state=seed)),
        ]),
        "RandomForest": Pipeline([
            ("imp", SimpleImputer(strategy="median")),
            ("m", RandomForestRegressor(
                n_estimators=150, max_depth=None, min_samples_leaf=2,
                n_jobs=-1, random_state=seed)),
        ]),
        "MLP": Pipeline([
            ("imp", SimpleImputer(strategy="median")),
            ("sc", StandardScaler()),
            ("m", MLPRegressor(hidden_layer_sizes=(64, 32), activation="relu",
                               alpha=1e-3, learning_rate_init=5e-3,
                               max_iter=400, early_stopping=True,
                               n_iter_no_change=20, random_state=seed)),
        ]),
        "Ridge": Pipeline([
            ("imp", SimpleImputer(strategy="median")),
            ("sc", StandardScaler()),
            ("m", Ridge(alpha=1.0)),
        ]),
    }


def run_city(con, slug, name, models_seed=42):
    base = load_series(con, slug)
    if base.empty or base["aqi"].notna().sum() < MIN_TRAIN:
        return None

    out_metrics, out_forecast, out_backtest = [], [], []
    out_level, out_importance = [], []
    h1_data = None
    resid_by_h = {}
    best_choice = {}

    for h in HORIZONS:
        X, y = make_design(base, h)
        target = y
        # 历史窗口不足的行不参与：要求 30 日滑动统计可用
        valid = target.notna() & X["aqi_roll30_mean"].notna()
        # 测试集：原点日期落在最近 12 个月内
        cutoff = base.index.max() - pd.Timedelta(days=TEST_DAYS)
        test_mask = valid & (target.index > cutoff)
        train_mask = valid & (~test_mask)
        if train_mask.sum() < MIN_TRAIN or test_mask.sum() < 30:
            continue

        Xtr, ytr = X[train_mask], target[train_mask]
        Xte, yte = X[test_mask], target[test_mask]
        if h == 1:
            h1_data = (Xtr, ytr, Xte, yte)

        # 朴素基线：原点 i 处的可用信息分别为「最后观测值」与「去年同期」
        persist = base["aqi"].reindex(target.index)[test_mask]
        seasonal = base["aqi"].shift(365 - h).reindex(target.index)[test_mask]
        for nm, pred in (("Persistence", persist), ("SeasonalNaive", seasonal)):
            if pred.notna().sum() < 30:
                continue
            m = metrics(yte, pred)
            if m:
                out_metrics.append((slug, nm, h, m["rmse"], m["mae"], m["mape"], m["n"],
                                    yte.index.min().date().isoformat(),
                                    yte.index.max().date().isoformat()))
                for lv, n, rmse, mae, mape, bias in stratified_metrics(yte, pred):
                    out_level.append((slug, nm, h, lv, n, rmse, mae, mape, bias))

        for nm, pipe in build_models(models_seed).items():
            try:
                pipe.fit(Xtr, ytr)
                pred = pipe.predict(Xte)
            except Exception as e:
                print(f"    {slug} {nm} h={h} 训练失败: {e}", flush=True)
                continue
            m = metrics(yte, pred)
            if not m:
                continue
            out_metrics.append((slug, nm, h, m["rmse"], m["mae"], m["mape"], m["n"],
                                yte.index.min().date().isoformat(),
                                yte.index.max().date().isoformat()))
            for lv, n, rmse, mae, mape, bias in stratified_metrics(yte, pred):
                out_level.append((slug, nm, h, lv, n, rmse, mae, mape, bias))
            if h == 1:
                for d, a, p in zip(yte.index, yte.values, pred):
                    out_backtest.append((slug, nm, d.date().isoformat(), float(a), float(p)))
            # 记录各窗口的残差分位数，用于给出随预测步长变化的区间
            resid = np.asarray(yte, dtype=float) - np.asarray(pred, dtype=float)
            resid = resid[~np.isnan(resid)]
            if len(resid) > 30:
                resid_by_h[(nm, h)] = (float(np.quantile(resid, 0.05)),
                                       float(np.quantile(resid, 0.95)))
            best_choice.setdefault(nm, []).append(m["mape"])

    if not out_metrics:
        return None

    # ---- 选择递归外推模型：三个窗口 MAPE 均值最小 ----
    scored = []
    for nm, mapes in best_choice.items():
        if len(mapes) == len(HORIZONS):
            scored.append((float(np.mean(mapes)), nm))
    chosen = min(scored)[1] if scored else "Ridge"

    # ---- 特征重要性：对入选模型在 h=1 的测试集上做置换重要性 ----
    if h1_data is not None:
        Xtr, ytr, Xte, yte = h1_data
        try:
            imp_pipe = build_models(models_seed)[chosen]
            imp_pipe.fit(Xtr, ytr)
            rows = permutation_importance(imp_pipe, Xte, yte, n_repeats=3)
            rows.sort(key=lambda r: r[1], reverse=True)
            for rank, (feat, mean, std) in enumerate(rows, 1):
                out_importance.append((slug, chosen, feat,
                                       round(float(mean), 4), round(float(std), 4), rank))
        except Exception as e:
            print(f"    {slug} 置换重要性计算失败: {e}", flush=True)

    # ---- 直接多步预测：为 1~7 天各训练一个模型，各自从最后一天直接外推 ----
    # 不用递归，是因为递归把预测值写回滞后特征后误差自我强化，序列会被拉向均值，
    # 七天路径几乎走平（实测递归方案下预测值在 58~62 之间波动，看不到日内变化）。
    def band_for(step):
        """按已知窗口的残差分位数线性插值，得到逐步变宽的预测区间。"""
        known = {h: resid_by_h[(chosen, h)] for h in HORIZONS if (chosen, h) in resid_by_h}
        if not known:
            return (-20.0, 20.0)
        hs = sorted(known)
        if step <= hs[0]:
            return known[hs[0]]
        if step >= hs[-1]:
            return known[hs[-1]]
        for a, b in zip(hs, hs[1:]):
            if a <= step <= b:
                t = (step - a) / (b - a)
                return (known[a][0] + (known[b][0] - known[a][0]) * t,
                        known[a][1] + (known[b][1] - known[a][1]) * t)
        return known[hs[-1]]

    fc_rows = []
    fam = build_models(models_seed)
    for step in range(1, FORECAST_DAYS + 1):
        X, y = make_design(base, step)
        valid = y.notna() & X["aqi_roll30_mean"].notna()
        if valid.sum() < MIN_TRAIN:
            continue
        p = fam[chosen]
        try:
            p.fit(X[valid], y[valid])
            yhat = float(p.predict(X.iloc[[-1]])[0])
        except Exception as e:
            print(f"    {slug} 外推模型 {chosen} h={step} 拟合失败: {e}", flush=True)
            continue
        lo_d, hi_d = band_for(step)
        target_date = (base.index.max() + pd.Timedelta(days=step)).date().isoformat()
        fc_rows.append((slug, chosen, target_date, step,
                        round(yhat, 1), round(yhat + lo_d, 1), round(yhat + hi_d, 1)))
    return out_metrics, out_backtest, fc_rows, chosen, out_level, out_importance


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cities", default=None)
    ap.add_argument("--db", default=None,
                    help="训练所用 SQLite 路径；默认 data/aqi.db。更新数据时指向临时库，不影响线上库")
    args = ap.parse_args()

    db_path = args.db or DB
    con = sqlite3.connect(db_path)
    con.executescript(DDL)
    cities = con.execute("SELECT slug, name FROM city ORDER BY rows DESC").fetchall()
    if args.cities:
        wanted = {s.strip() for s in args.cities.split(",")}
        cities = [c for c in cities if c[0] in wanted]

    all_m, all_b, all_f, all_lv, all_imp = [], [], [], [], []
    for i, (slug, name) in enumerate(cities, 1):
        t0 = dt.datetime.now()
        r = run_city(con, slug, name)
        if not r:
            print(f"[{i}/{len(cities)}] {name} 跳过（数据不足）", flush=True)
            continue
        m, b, f, chosen, lv, imp = r
        all_m += m
        all_b += b
        all_f += f
        all_lv += lv
        all_imp += imp
        best1 = min([x for x in m if x[2] == 1], key=lambda x: x[5], default=None)
        print(f"[{i}/{len(cities)}] {name}: {len(m)} 条指标, 外推模型={chosen}, "
              f"次日最优={best1[1] if best1 else '-'} MAPE={best1[5] if best1 else '-'}% "
              f"({(dt.datetime.now()-t0).seconds}s)", flush=True)

    con.executemany(
        "INSERT OR REPLACE INTO model_metric VALUES (?,?,?,?,?,?,?,?,?)", all_m)
    con.executemany("INSERT INTO forecast VALUES (?,?,?,?,?,?,?)", all_f)
    con.executemany("INSERT INTO backtest VALUES (?,?,?,?,?)", all_b)
    con.executemany("INSERT INTO model_level_error VALUES (?,?,?,?,?,?,?,?,?)", all_lv)
    con.executemany("INSERT INTO model_importance VALUES (?,?,?,?,?,?)", all_imp)
    con.commit()
    # 记录模型对应的数据截止日与训练时间：数据更新后据此判断预测结果是否过期
    max_date = con.execute("SELECT MAX(date) FROM daily").fetchone()[0]
    con.execute("INSERT OR REPLACE INTO meta VALUES ('model_data_end', ?)", (str(max_date),))
    con.execute("INSERT OR REPLACE INTO meta VALUES ('model_trained_at', ?)",
                (dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),))
    con.commit()

    # ---- 汇总最优模型 ----
    rows = con.execute("""
        SELECT model, horizon, AVG(mape) AS m, COUNT(*) AS n
        FROM model_metric GROUP BY model, horizon ORDER BY horizon, m
    """).fetchall()
    print("\n各模型平均 MAPE（%）:")
    print(f"{'模型':<22}{'h=1':>9}{'h=3':>9}{'h=7':>9}")
    by = {}
    for model, h, m, n in rows:
        by.setdefault(model, {})[h] = (m, n)
    for model in sorted(by, key=lambda k: by[k].get(1, (999,))[0]):
        vals = [by[model].get(h, (float("nan"), 0))[0] for h in HORIZONS]
        print(f"{model:<22}" + "".join(f"{v:>9.2f}" for v in vals))
    con.close()

    with open(os.path.join(ROOT, "data", "_model_results.json"), "w", encoding="utf-8") as f:
        json.dump({"metrics": len(all_m), "forecasts": len(all_f), "model_data_end": str(max_date),
                   "level_errors": len(all_lv), "importances": len(all_imp),
                   "by_model": {k: {str(h): round(v[0], 2) for h, v in d.items()}
                                for k, d in by.items()}}, f, ensure_ascii=False, indent=1)
    print(f"\n完成：指标 {len(all_m)} 条，外推 {len(all_f)} 条，回测 {len(all_b)} 条，"
          f"分层误差 {len(all_lv)} 条，特征重要性 {len(all_imp)} 条")


if __name__ == "__main__":
    main()
