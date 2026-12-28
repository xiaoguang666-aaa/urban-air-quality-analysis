# -*- coding: utf-8 -*-
"""城市空气质量多维分析与可视化系统 —— Flask 服务入口。

启动：
    python app.py                 # http://127.0.0.1:5000
    python app.py --port 8000

说明：系统完全离线运行，ECharts 与中国地图 GeoJSON 均已本地化（static/vendor、static/geo），
不依赖任何外网 CDN，可在答辩现场断网环境演示（报告 5.6 节风险应对）。
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import os
import sys

from flask import Flask, Response, g, jsonify, render_template, request

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

from core import queries, update_service  # noqa: E402

update_service.recover_on_start()

app = Flask(__name__, static_folder=os.path.join(ROOT, "static"),
            template_folder=os.path.join(ROOT, "templates"))
app.config["JSON_AS_ASCII"] = False
app.json.ensure_ascii = False

MAX_COMPARE = 6


def _cities_param(default=None):
    raw = request.args.get("cities", "").strip()
    if not raw:
        return list(default or [])
    slugs = [s.strip() for s in raw.split(",") if s.strip()]
    seen, out = set(), []
    for s in slugs:
        if s not in seen:
            seen.add(s)
            out.append(s)
    return out[:MAX_COMPARE]


def _int_param(name, default=None, lo=None, hi=None):
    raw = request.args.get(name)
    if raw in (None, "", "all"):
        return default
    try:
        v = int(raw)
    except ValueError:
        return default
    if lo is not None and v < lo:
        return lo
    if hi is not None and v > hi:
        return hi
    return v


def _range_params():
    """读取 start/end 日期范围。返回 (start, end, error_response)。"""
    raw_s = (request.args.get("start") or "").strip()
    raw_e = (request.args.get("end") or "").strip()
    if not raw_s and not raw_e:
        return None, None, None
    if not raw_s or not raw_e:
        return None, None, (jsonify({"ok": False, "error": "start 与 end 必须同时提供"}), 400)
    try:
        d1 = dt.date.fromisoformat(raw_s)
        d2 = dt.date.fromisoformat(raw_e)
    except ValueError:
        return None, None, (jsonify({"ok": False, "error": "日期格式应为 YYYY-MM-DD"}), 400)
    if d1 > d2:
        return None, None, (jsonify({"ok": False, "error": "起始日期不能晚于结束日期"}), 400)
    return d1.isoformat(), d2.isoformat(), None


def api(fn, *args, **kwargs):
    """统一包装：捕获异常并返回结构化的 500 信息，便于前端提示。"""
    try:
        return jsonify(fn(*args, **kwargs))
    except Exception as e:  # pragma: no cover
        app.logger.exception("接口异常")
        return jsonify({"ok": False, "error": f"{type(e).__name__}: {e}"}), 500


# --------------------------------------------------------------------------
# 页面
# --------------------------------------------------------------------------
@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/health")
def health():
    return jsonify({"ok": True, "db": os.path.exists(queries.DB_PATH),
                    "db_mb": round(os.path.getsize(queries.DB_PATH) / 1048576, 2)
                    if os.path.exists(queries.DB_PATH) else 0})


# --------------------------------------------------------------------------
# 1. 数据总览
# --------------------------------------------------------------------------
@app.route("/api/meta")
def api_meta():
    return api(queries.meta)


@app.route("/api/overview")
def api_overview():
    return api(queries.overview)


# --------------------------------------------------------------------------
# 2. 时空格局
# --------------------------------------------------------------------------
@app.route("/api/pattern/map")
def api_map():
    year = _int_param("year", None, 2000, 2100)
    metric = request.args.get("metric", "aqi")
    start, end, err = _range_params()
    if err:
        return err
    return api(queries.map_points, year, metric, start, end)


@app.route("/api/pattern/trend")
def api_trend():
    metric = request.args.get("metric", "aqi")
    cities = _cities_param()
    group = request.args.get("group", "city")
    if group not in ("city", "cluster", "national"):
        group = "city"
    start, end, err = _range_params()
    if err:
        return err
    return api(queries.trend, metric, cities or None, group, start, end)


@app.route("/api/pattern/season")
def api_season():
    slug = request.args.get("city", "zhengzhou")
    start, end, err = _range_params()
    if err:
        return err
    return api(queries.season_heatmap, slug, start, end)


@app.route("/api/pattern/rank")
def api_rank():
    year = _int_param("year", None, 2000, 2100)
    metric = request.args.get("metric", "aqi")
    start, end, err = _range_params()
    if err:
        return err
    return api(queries.rank, year, metric, start, end)


# --------------------------------------------------------------------------
# 3. 多区域对比
# --------------------------------------------------------------------------
@app.route("/api/compare")
def api_compare():
    year = _int_param("year", None, 2000, 2100)
    start, end, err = _range_params()
    if err:
        return err
    return api(queries.compare, _cities_param(), year, start, end)


@app.route("/api/compare/trend")
def api_compare_trend():
    start, end, err = _range_params()
    if err:
        return err
    return api(queries.compare_trend, _cities_param(), start, end)


# --------------------------------------------------------------------------
# 4. 污染过程
# --------------------------------------------------------------------------
@app.route("/api/episodes")
def api_episodes():
    slug = request.args.get("city") or None
    year = _int_param("year", None, 2000, 2100)
    min_days = _int_param("min_days", 0, 0, 60)
    return api(queries.episodes, slug, year, min_days)


# --------------------------------------------------------------------------
# 5. 智能预测
# --------------------------------------------------------------------------
@app.route("/api/forecast")
def api_forecast():
    slug = request.args.get("city", "zhengzhou")
    return api(queries.forecast, slug)


# --------------------------------------------------------------------------
# 6. 报告导出
# --------------------------------------------------------------------------
@app.route("/api/validation")
def api_validation():
    return api(queries.validation)


# --------------------------------------------------------------------------
# 7. 数据更新（后台任务：抓取最新月份 → 重建分析库 → 重训模型）
# --------------------------------------------------------------------------
@app.route("/api/update/status")
def api_update_status():
    return jsonify(update_service.status())


@app.route("/api/update/start", methods=["POST"])
def api_update_start():
    payload = request.get_json(silent=True) or {}
    mode = payload.get("mode") or request.args.get("mode", "full")
    target = payload.get("target") or request.args.get("target")
    try:
        st = update_service.start_update(mode, target)
        return jsonify({"ok": True, "status": st})
    except RuntimeError as e:
        return jsonify({"ok": False, "error": str(e),
                        "status": update_service.status()}), 409
    except ValueError as e:
        return jsonify({"ok": False, "error": str(e)}), 400


# --------------------------------------------------------------------------
# 6. 报告导出
# --------------------------------------------------------------------------
@app.route("/api/export")
def api_export():
    kind = request.args.get("kind", "quality")
    slug = request.args.get("city") or None
    year = _int_param("year", None, 2000, 2100)
    try:
        header, rows = queries.export_rows(kind, slug, year)
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500
    buf = io.StringIO()
    buf.write("\ufeff")          # BOM，保证 Excel 正确识别 UTF-8 中文
    w = csv.writer(buf)
    w.writerow(header)
    w.writerows(rows)
    fname = f"{kind}_{slug or 'all'}.csv"
    return Response(
        buf.getvalue(), mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{fname}"})


@app.after_request
def _no_cache_api(resp):
    if request.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


@app.before_request
def _api_read_lock():
    """API 读请求持有共享读锁（可并发）；数据切换时由更新线程独占写锁。"""
    if request.path.startswith("/api/") and not request.path.startswith("/api/update/"):
        queries.API_LOCK.acquire_read()
        g._api_locked = True


@app.teardown_request
def _api_read_unlock(exc):
    if getattr(g, "_api_locked", False):
        try:
            queries.API_LOCK.release_read()
        except RuntimeError:
            pass
        g._api_locked = False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=5000)
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()
    if not os.path.exists(queries.DB_PATH):
        print("未找到分析库 data/aqi.db，请先运行：python scripts/build_data.py",
              file=sys.stderr)
        return 1
    print(f"系统已启动： http://{args.host}:{args.port}")
    app.run(host=args.host, port=args.port, debug=args.debug, threaded=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
