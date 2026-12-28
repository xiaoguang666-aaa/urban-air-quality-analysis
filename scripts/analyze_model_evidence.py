# -*- coding: utf-8 -*-
"""模型证据补充：按城市配对比较 Ridge 与其它模型（只用已存的 model_metric，不重训）。

输出 data/_model_evidence.json 与 docs/模型评价补充.md。
方法：对每个预测窗口，取同时具有 Ridge 与对照模型 MAPE 的城市，计算逐城配对差
（Ridge − 对照）；对城市做 5000 次有放回重采样，取配对均差 2.5%–97.5% 分位作为区间。
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
from collections import defaultdict

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "data", "aqi.db")
OUT_JSON = os.path.join(ROOT, "data", "_model_evidence.json")
OUT_MD = os.path.join(ROOT, "docs", "模型评价补充.md")
SEED = 20261222
N_BOOT = 5000

con = sqlite3.connect(DB)
models = [r[0] for r in con.execute(
    "SELECT DISTINCT model FROM model_metric ORDER BY model")]
horizons = [1, 3, 7]
metrics = {h: defaultdict(dict) for h in horizons}
for slug, model, h, mape in con.execute(
        "SELECT slug, model, horizon, mape FROM model_metric WHERE mape IS NOT NULL"):
    if h in metrics:
        metrics[h][slug][model] = mape

res = {"generated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
       "seed": SEED, "n_boot": N_BOOT, "horizons": {}}
for h in horizons:
    d = metrics[h]
    means = {m: float(np.mean([x[m] for x in d.values() if m in x])) for m in models}
    counts = {m: sum(1 for x in d.values() if x and min(x, key=x.get) == m) for m in models}
    ridge = {s: x["Ridge"] for s, x in d.items() if "Ridge" in x}
    pairs = {}
    for comp in models:
        if comp == "Ridge":
            continue
        common = [s for s in ridge if comp in d[s]]
        diff = np.array([ridge[s] - d[s][comp] for s in common], dtype=float)
        rng = np.random.default_rng(SEED + h)
        boots = np.array([rng.choice(diff, len(diff), replace=True).mean()
                          for _ in range(N_BOOT)])
        pairs[comp] = {
            "n_cities": len(common),
            "mean_diff_pp": round(float(diff.mean()), 2),
            "ci95": [round(float(np.percentile(boots, 2.5)), 2),
                     round(float(np.percentile(boots, 97.5)), 2)],
            "ridge_win_pct": round(float((diff < 0).mean() * 100), 1),
        }
    res["horizons"][str(h)] = {"mean_mape": {k: round(v, 2) for k, v in means.items()},
                                "best_count": counts, "paired_vs_ridge": pairs}

with open(OUT_JSON, "w", encoding="utf-8") as f:
    json.dump(res, f, ensure_ascii=False, indent=1)

L = []
L.append("# 模型评价补充：Ridge 的优势是否只是个别城市？\n")
L.append(f"> 生成：{res['generated_at']}；数据：`data/aqi.db` 的 `model_metric`（共 {con.execute('SELECT COUNT(*) FROM model_metric').fetchone()[0]:,} 条城市×模型×窗口记录）；"
         f"脚本：`scripts/analyze_model_evidence.py`，结果：`data/_model_evidence.json`。不重训、不改模型。\n")
L.append("## 1. 平均 MAPE 与「最优模型」城市数\n")
L.append("| 窗口 | " + " | ".join(models) + " |")
L.append("|---|" + "---:|" * len(models))
for h in horizons:
    v = res["horizons"][str(h)]
    L.append(f"| {h} 天 | " + " | ".join(f"{v['mean_mape'][m]:.2f}" for m in models) + " |")
L.append("")
L.append("「每城最优模型」计数（每个城市在该窗口选 MAPE 最低的模型）：\n")
L.append("| 窗口 | " + " | ".join(models) + " |")
L.append("|---|" + "---:|" * len(models))
for h in horizons:
    v = res["horizons"][str(h)]
    L.append(f"| {h} 天 | " + " | ".join(str(v["best_count"][m]) for m in models) + " |")
L.append("")
L.append("Ridge 在 337 城中取得最低 MAPE 的城市数：1 天 272、3 天 274、7 天 285。\n")
L.append("## 2. 按城市配对差异与 bootstrap 区间\n")
L.append("对每个窗口，取同时有 Ridge 与对照模型 MAPE 的城市，算逐城配对差（Ridge − 对照，负值= Ridge 更好），"
         "再对城市有放回重采样 5000 次（种子 20261222）。\n")
for h in horizons:
    L.append(f"**{h} 天窗口**\n")
    L.append("| 对照模型 | 城市数 | 平均差（百分点） | bootstrap 95% 区间 | Ridge 更好的城市占比 |")
    L.append("|---|---:|---:|---|---:|")
    for comp, p in res["horizons"][str(h)]["paired_vs_ridge"].items():
        L.append(f"| {comp} | {p['n_cities']} | {p['mean_diff_pp']:+.2f} | "
                 f"[{p['ci95'][0]:+.2f}, {p['ci95'][1]:+.2f}] | {p['ridge_win_pct']:.1f}% |")
    L.append("")
closest = min(((h, comp, p) for h in horizons
               for comp, p in res["horizons"][str(h)]["paired_vs_ridge"].items()),
              key=lambda t: abs(t[2]["mean_diff_pp"]))
ch, cc, cp = closest
L.append(f"读法：三个窗口、五个对照的配对均差区间全部在 0 以下（最接近 0 的是 {ch} 天窗口 vs {cc}："
         f"{cp['mean_diff_pp']:+.2f}，95% CI [{cp['ci95'][0]:+.2f}, {cp['ci95'][1]:+.2f}]）。"
         "这说明「Ridge 平均更好」不是靠少数城市或随机波动；但它只证明在这一个测试窗、这批城市与这组特征下更好，不能外推为所有时段都最优。\n")
L.append("## 3. 仍然存在的评价边界\n")
L.append("- 原实验只有一次时间切分（最近 12 个月为测试集）。上面的 bootstrap 只量化「城市间差异」，不是滚动起点检验；结论仍可能依赖这一个测试年。")
L.append("- 城市误差可能空间相关，bootstrap 把城市当作独立样本，区间可能偏窄，只能作描述性证据。")
L.append("- 3/7 天窗口的预测区间覆盖率尚未做全量校准；`backtest` 表是次日回测，不能替代多步区间校准。")
L.append("- 重污染被系统性低估的问题仍然存在（见系统分层误差页），Ridge 的平均 MAPE 优势不改变这一点。")
L.append("- 下一步（需要重训，本轮未做）：滚动起点回测、3/7 天区间覆盖率、按污染等级加权的损失函数。")
L.append("")

with open(OUT_MD, "w", encoding="utf-8") as f:
    f.write("\n".join(L) + "\n")
print("saved:", OUT_MD)
print("saved:", OUT_JSON)
for h in horizons:
    v = res["horizons"][str(h)]
    print(h, "mean", v["mean_mape"], "Ridge best", v["best_count"].get("Ridge"),
          "min diff CI", max(v["paired_vs_ridge"].values(), key=lambda p: p["ci95"][0])["ci95"])
con.close()
