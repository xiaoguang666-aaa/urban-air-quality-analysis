-- 城市空气质量次日预测误差复核（SQLite，只读查询）
-- 约定：
--   backtest.date 是预测原点t；actual是t+1实际AQI；pred是Ridge等学习模型的预测。
--   持续性基线Persistence取原点t当天实际AQI作为t+1预测，即 daily(t).aqi。
--   重度污染：HJ 633—2012，201 <= 实际AQI <= 300（不含严重污染>300）。
--   86个城市：model_level_error 中 Ridge、horizon=1、level='重度污染' 有记录的城市。
-- 用法：sqlite3 -header -column data/aqi.db < docs/次日预测误差复核.sql

-- A. 全期回测：337城同口径（内连接可取得原点AQI的日期；仅5条因原点缺测无持续性预测）
WITH paired AS (
  SELECT b.slug, b.date, b.actual, b.pred, d.aqi AS persist
  FROM backtest b JOIN daily d ON d.slug=b.slug AND d.date=b.date
  WHERE b.model='Ridge'
), per_city AS (
  SELECT slug, avg(abs(pred-actual)) AS mae_ridge, avg(abs(persist-actual)) AS mae_persist
  FROM paired GROUP BY slug
)
SELECT 'A_all337_city_equal' AS scope, count(*) AS cities,
       round(avg(mae_ridge),2) AS ridge_mae, round(avg(mae_persist),2) AS persistence_mae
FROM per_city;

-- B. 同一评价口径限制到86个有重度样本的城市
WITH heavy_cities AS (
  SELECT DISTINCT slug FROM model_level_error
  WHERE model='Ridge' AND horizon=1 AND level='重度污染'
), paired AS (
  SELECT b.slug, b.date, b.actual, b.pred, d.aqi AS persist
  FROM backtest b JOIN daily d ON d.slug=b.slug AND d.date=b.date
  WHERE b.model='Ridge'
), per_city AS (
  SELECT slug, avg(abs(pred-actual)) AS mae_ridge, avg(abs(persist-actual)) AS mae_persist
  FROM paired WHERE slug IN (SELECT slug FROM heavy_cities) GROUP BY slug
)
SELECT 'B_86_city_equal_fullperiod' AS scope, count(*) AS cities,
       round(avg(mae_ridge),2) AS ridge_mae, round(avg(mae_persist),2) AS persistence_mae
FROM per_city;

-- C. 86城中重度污染日（201—300）逐日预测误差及低估次数
WITH heavy_cities AS (
  SELECT DISTINCT slug FROM model_level_error
  WHERE model='Ridge' AND horizon=1 AND level='重度污染'
), paired AS (
  SELECT b.slug,b.date,b.actual,b.pred,d.aqi AS persist
  FROM backtest b JOIN daily d ON d.slug=b.slug AND d.date=b.date
  WHERE b.model='Ridge' AND b.actual>200 AND b.actual<=300
)
SELECT 'C_86_heavy_days_pooled' AS scope, count(*) AS city_days,
       round(avg(abs(pred-actual)),2) AS ridge_mae_day_weighted,
       round(avg(abs(persist-actual)),2) AS persistence_mae_day_weighted,
       sum(CASE WHEN pred<actual THEN 1 ELSE 0 END) AS ridge_underpred_days,
       sum(CASE WHEN persist<actual THEN 1 ELSE 0 END) AS persistence_underpred_days
FROM paired WHERE slug IN (SELECT slug FROM heavy_cities);

-- D. 86城内部：全期Ridge更准 且 重度日持续性更准 的城市数
WITH heavy_cities AS (
  SELECT DISTINCT slug FROM model_level_error
  WHERE model='Ridge' AND horizon=1 AND level='重度污染'
), paired AS (
  SELECT b.slug,b.date,b.actual,b.pred,d.aqi AS persist
  FROM backtest b JOIN daily d ON d.slug=b.slug AND d.date=b.date
  WHERE b.model='Ridge' AND b.slug IN (SELECT slug FROM heavy_cities)
), full_city AS (
  SELECT slug, avg(abs(pred-actual)) AS rm, avg(abs(persist-actual)) AS pm
  FROM paired GROUP BY slug
), heavy_city AS (
  SELECT slug, avg(abs(pred-actual)) AS rm, avg(abs(persist-actual)) AS pm
  FROM paired WHERE actual>200 AND actual<=300 GROUP BY slug
)
SELECT 'D_86_cities_two_conditions' AS scope,
       sum(CASE WHEN f.rm<f.pm AND h.pm<h.rm THEN 1 ELSE 0 END) AS both_conditions_cities,
       count(*) AS cities_with_heavy_days
FROM full_city f JOIN heavy_city h USING(slug);

-- E. 城市等权重度日MAE：等价于读取仓库既有 model_level_error（Ridge/Persistence,horizon=1,重度污染）
SELECT model, count(*) AS cities, sum(n) AS city_days,
       round(avg(mae),2) AS city_equal_heavy_mae,
       round(avg(bias),2) AS city_equal_heavy_bias,
       round(sum(n*mae)/sum(n),2) AS day_weighted_heavy_mae
FROM model_level_error
WHERE horizon=1 AND level='重度污染' AND model IN ('Ridge','Persistence')
GROUP BY model ORDER BY model;
