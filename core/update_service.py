# -*- coding: utf-8 -*-
"""后台数据更新服务：抓取最新月份 → 重建分析库 → 原子切换 → 重训模型。

设计要点：
  * 抓取与重建在临时库 `data/_update_build.db` 上进行，前台仍读旧库，不阻塞浏览；
  * 切换时由 queries.API_LOCK 独占，用 ATTACH + 事务把数据表批量替换进线上库，
    避免 Windows 下「删除/覆盖被 SQLite 连接占用的文件」失败；
  * 数据切换后旧模型结果仍保留，但 meta.model_data_end < meta.global_end → 前端提示「模型过期」；
  * 重训在临时库上跑（scripts/train_models.py --db ...），完成后只切换 5 张模型表；
  * 抓取只写 `data/_update_staging/aqi` 暂存目录；校验通过后与数据库一起提交，
    失败或中断时线上 CSV 与数据库都保持原样；
  * 任务状态落盘到 `data/_update_state.json`，切换过程写 `_update_journal.json`，
    服务重启时可识别上次中断并恢复到一致状态。
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import crawl_cities as crawler  # noqa: E402
from core import aggregate, ingest, queries  # noqa: E402

DATA_DIR = os.path.join(ROOT, "data")
AQI_DIR = os.path.join(DATA_DIR, "aqi")
CITY_DICT = os.path.join(DATA_DIR, "city_dict.json")
TEMP_DB = os.path.join(DATA_DIR, "_update_build.db")
BACKUP_DIR = os.path.join(DATA_DIR, "backups")
STAGING_DIR = os.path.join(DATA_DIR, "_update_staging")
STAGING_AQI_DIR = os.path.join(STAGING_DIR, "aqi")
STAGING_OLD_AQI_DIR = os.path.join(STAGING_DIR, "aqi_old")
STATE_FILE = os.path.join(DATA_DIR, "_update_state.json")
JOURNAL_FILE = os.path.join(DATA_DIR, "_update_journal.json")

# 目标月至少覆盖 95% 的「活跃城市」（当前 global_end 当天有记录的城市）才允许切换。
MIN_TARGET_COVERAGE = 0.95

DATA_TABLES = ["city", "daily", "agg_year", "agg_month", "agg_dow",
               "agg_season", "episode", "quality", "meta"]
MODEL_TABLES = ["model_metric", "forecast", "backtest", "model_importance",
                "model_level_error"]
MODEL_META_KEYS = ["model_data_end", "model_trained_at"]

MODES = {"full": "更新数据并重训模型", "data": "仅更新数据", "train": "仅重新训练模型"}
WORKERS = 2

_STATE_LOCK = threading.RLock()
_state = {
    "state": "idle", "mode": None, "job_id": None,
    "stage": None, "stage_label": "", "message": "尚未执行过更新",
    "progress": 0, "total": 0, "unit": "",
    "added_rows": 0, "requests": 0, "failures": 0,
    "target_end": None, "data_end": None, "model_data_end": None,
    "started_at": None, "finished_at": None, "trained": False,
    "log": [],
}
_job_seq = 0


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _persist_state_locked():
    """把内存状态原子写入 STATE_FILE（失败不影响任务本身）。"""
    try:
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_state, f, ensure_ascii=False, indent=1)
        os.replace(tmp, STATE_FILE)
    except OSError:
        pass


def _log(msg):
    with _STATE_LOCK:
        _state["log"].append(f"{time.strftime('%H:%M:%S')} {msg}")
        if len(_state["log"]) > 80:
            _state["log"] = _state["log"][-80:]
        _persist_state_locked()


def _set(**kw):
    with _STATE_LOCK:
        _state.update(kw)
        _persist_state_locked()


def status() -> dict:
    with _STATE_LOCK:
        out = dict(_state)
        out["log"] = list(_state["log"])[-40:]
        return out


def _add_months(y, m, delta):
    idx = y * 12 + (m - 1) + delta
    return idx // 12, idx % 12 + 1


def _meta_of(path):
    try:
        con = sqlite3.connect(path, timeout=15)
        m = {r[0]: r[1] for r in con.execute("SELECT key, value FROM meta")}
        con.close()
        return m
    except Exception:
        return {}


# --------------------------------------------------------------------------
# 落盘状态、切换日志与启动恢复
# --------------------------------------------------------------------------
def _read_journal():
    try:
        with open(JOURNAL_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _write_journal(payload):
    tmp = JOURNAL_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
    os.replace(tmp, JOURNAL_FILE)


def _clear_journal():
    try:
        os.remove(JOURNAL_FILE)
    except OSError:
        pass


def _cleanup_staging():
    try:
        shutil.rmtree(STAGING_DIR)
    except OSError:
        pass


_RECOVERY_DONE = False


def recover_on_start():
    """服务启动时调用：恢复上次中断的任务状态，保证库与 CSV 回到一致状态。

    - ``publishing_csv``：数据库已切换，补完 AQI 目录的原子改名即可提交；
    - 其它阶段：用备份还原数据库（若已开始切换），并丢弃暂存目录；
    - 内存中的 running 状态在重启后一律转为 error，不会假装任务还在跑。
    """
    global _RECOVERY_DONE, _job_seq
    if _RECOVERY_DONE:
        return
    _RECOVERY_DONE = True
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            saved = json.load(f)
        if isinstance(saved, dict):
            with _STATE_LOCK:
                for k in list(_state):
                    if k in saved:
                        _state[k] = saved[k]
                _job_seq = int(saved.get("job_id") or 0)
    except (OSError, ValueError):
        pass

    journal = _read_journal()
    if journal:
        phase = journal.get("phase")
        msg = ""
        try:
            if phase == "publishing_csv":
                # DB 已经切到新版本；只需把 CSV 目录切换做完（可重复执行）
                if os.path.isdir(STAGING_AQI_DIR):
                    if os.path.isdir(AQI_DIR):
                        if os.path.isdir(STAGING_OLD_AQI_DIR):
                            shutil.rmtree(STAGING_OLD_AQI_DIR)
                        os.replace(AQI_DIR, STAGING_OLD_AQI_DIR)
                    os.replace(STAGING_AQI_DIR, AQI_DIR)
                msg = "上次更新在切换 CSV 时中断，启动时已自动补完数据切换；请检查模型是否过期并重新训练"
            else:
                # 抓取/建库阶段，或数据库刚切换但 CSV 还未开始：回滚数据库
                backup = journal.get("backup")
                if backup:
                    bp = os.path.join(BACKUP_DIR, os.path.basename(str(backup)))
                    if os.path.exists(bp):
                        shutil.copy2(bp, queries.DB_PATH)
                if not os.path.isdir(AQI_DIR) and os.path.isdir(STAGING_OLD_AQI_DIR):
                    os.replace(STAGING_OLD_AQI_DIR, AQI_DIR)
                msg = "上次更新任务异常中断，未提交的暂存数据已丢弃；线上库与 CSV 保持原样"
            _cleanup_staging()
        except Exception as e:  # pragma: no cover - 仅异常路径
            msg = f"启动恢复上次更新时出错：{e}"
        _clear_journal()
        with _STATE_LOCK:
            if _state.get("state") == "running":
                _state.update(state="error", stage="error", stage_label="上次任务中断",
                              message=msg, finished_at=_now())
                _persist_state_locked()
    elif _state.get("state") == "running":
        with _STATE_LOCK:
            _state.update(state="error", stage="error", stage_label="上次任务中断",
                          message="服务重启，上次更新任务中断；未提交的暂存数据已丢弃",
                          finished_at=_now())
            _persist_state_locked()

    # 没有切换日志时，残留的暂存目录一定是未提交的残留；直接清理
    if os.path.isdir(STAGING_DIR):
        _cleanup_staging()
    try:
        os.remove(TEMP_DB)
    except OSError:
        pass


# --------------------------------------------------------------------------
# 低层：把临时库的若干张表替换进线上库（事务内完成）
# --------------------------------------------------------------------------
def copy_tables(src_path, dst_path, tables, preserve_meta_keys=None):
    """把 src 中的指定表复制覆盖到 dst（同一文件事务内），并重建对应索引。

    只在 queries.API_LOCK 保护下调用；失败会整体回滚。
    """
    dst = sqlite3.connect(dst_path, timeout=60, isolation_level=None)
    dst.execute("PRAGMA busy_timeout=60000")
    old_meta = {}
    if "meta" in tables and preserve_meta_keys:
        try:
            for k in preserve_meta_keys:
                row = dst.execute("SELECT value FROM main.meta WHERE key=?", (k,)).fetchone()
                if row:
                    old_meta[k] = row[0]
        except sqlite3.OperationalError:
            pass
    dst.execute("ATTACH DATABASE ? AS src", (src_path,))
    dst.execute("BEGIN IMMEDIATE")
    try:
        for t in tables:
            row = dst.execute(
                "SELECT sql FROM src.sqlite_master WHERE type='table' AND name=?", (t,)).fetchone()
            if not row or not row[0]:
                raise RuntimeError(f"临时库缺少表：{t}")
            dst.execute(f'DROP TABLE IF EXISTS main."{t}"')
            dst.execute(row[0])
            dst.execute(f'INSERT INTO main."{t}" SELECT * FROM src."{t}"')
            idx_rows = dst.execute(
                "SELECT sql FROM src.sqlite_master WHERE type='index' AND tbl_name=? "
                "AND sql IS NOT NULL", (t,)).fetchall()
            for (sql,) in idx_rows:
                dst.execute(sql)
        if "meta" in tables and old_meta:
            for k, v in old_meta.items():
                dst.execute("INSERT OR REPLACE INTO main.meta VALUES (?,?)", (k, v))
        dst.execute("COMMIT")
    except Exception:
        dst.execute("ROLLBACK")
        raise
    finally:
        dst.execute("DETACH DATABASE src")
        dst.close()


def _backup_live():
    os.makedirs(BACKUP_DIR, exist_ok=True)
    fn = os.path.join(BACKUP_DIR, f"aqi_{time.strftime('%Y%m%d_%H%M%S')}_pre_update.db")
    shutil.copy2(queries.DB_PATH, fn)
    # 只保留最近 3 个备份
    backups = sorted(f for f in os.listdir(BACKUP_DIR) if f.endswith(".db"))
    for f in backups[:-3]:
        try:
            os.remove(os.path.join(BACKUP_DIR, f))
        except OSError:
            pass
    _log(f"已备份线上库：{os.path.basename(fn)}")
    return fn


def _copy_db(src, dst):
    if os.path.exists(dst):
        os.remove(dst)
    s = sqlite3.connect(src, timeout=30)
    d = sqlite3.connect(dst)
    s.backup(d)
    d.close()
    s.close()


# --------------------------------------------------------------------------
# 第 1 步：探测源站最新发布月份
# --------------------------------------------------------------------------
def detect_latest_month():
    today = dt.date.today()
    for back in range(0, 4):
        y, m = _add_months(today.year, today.month, -back)
        url = f"http://www.tianqihoubao.com/aqi/zhengzhou-{y}{m:02d}.html"
        try:
            rows = crawler.parse(crawler.fetch(url, timeout=25).decode("utf-8", "ignore"))
        except Exception as e:
            _log(f"探测 {y}-{m:02d} 失败：{type(e).__name__}")
            continue
        if rows:
            _log(f"源站最新发布月份：{y}-{m:02d}（{len(rows)} 天）")
            return (y, m), len(rows)
    return None, 0


# --------------------------------------------------------------------------
# 暂存目录：抓取只写这里，线上 CSV 保持不动；校验通过才提交
# --------------------------------------------------------------------------
def _prepare_staging():
    if os.path.isdir(STAGING_DIR):
        shutil.rmtree(STAGING_DIR)
    os.makedirs(STAGING_DIR)
    shutil.copytree(AQI_DIR, STAGING_AQI_DIR)
    n = sum(1 for f in os.listdir(STAGING_AQI_DIR) if f.endswith(".csv"))
    _log(f"已建立抓取暂存目录：{n} 个城市 CSV，线上数据未动")


def _validate_staging(target):
    """提交前校验：不丢行、不倒退、目标月覆盖率达到阈值。返回指标供日志/测试。"""
    old_meta = _meta_of(queries.DB_PATH)
    old_end = old_meta.get("global_end", "")
    try:
        old_total = int(old_meta.get("rows") or 0)
    except (TypeError, ValueError):
        old_total = 0
    con = sqlite3.connect(queries.DB_PATH)
    old = {r[0]: (r[1], r[2]) for r in
           con.execute("SELECT slug, rows, last_date FROM quality")}
    con.close()

    new_seen = {}
    for fn in os.listdir(STAGING_AQI_DIR):
        if fn.endswith(".csv"):
            new_seen[fn[:-4]] = crawler.read_seen(os.path.join(STAGING_AQI_DIR, fn))
    missing = sorted(set(old) - set(new_seen))
    if missing:
        raise RuntimeError(f"暂存校验未通过：缺少 {len(missing)} 个城市 CSV（{missing[:3]}…），不切换")
    shrunk = [s for s in old if len(new_seen[s]) < old[s][0]]
    regressed = [s for s in old if old[s][1] and (not new_seen[s] or max(new_seen[s]) < old[s][1])]
    if shrunk or regressed:
        raise RuntimeError(f"暂存校验未通过：{len(shrunk)} 城记录数减少、{len(regressed)} 城截止日倒退，不切换")
    new_total = sum(len(v) for v in new_seen.values())
    if new_total < old_total:
        raise RuntimeError(f"暂存校验未通过：总记录数从 {old_total:,} 变为 {new_total:,}，不切换")

    active = [s for s, v in old.items() if v[1] == old_end]
    prefix = f"{target[0]}-{target[1]:02d}-"
    covered = sum(1 for s in active if any(d.startswith(prefix) for d in new_seen[s]))
    ratio = covered / len(active) if active else 0.0
    if ratio < MIN_TARGET_COVERAGE:
        raise RuntimeError(
            f"暂存校验未通过：目标月 {target[0]}-{target[1]:02d} 仅覆盖 {covered}/{len(active)} 个活跃城市"
            f"（{ratio:.1%}，要求 ≥{MIN_TARGET_COVERAGE:.0%}），可能是源站限流或尚未发布，未切换")
    _log(f"暂存校验通过：{new_total:,} 条；目标月 {target[0]}-{target[1]:02d} 覆盖 "
         f"{covered}/{len(active)} 个活跃城市（{ratio:.1%}）")
    return {"rows": new_total, "old_rows": old_total, "covered": covered,
            "active": len(active), "coverage": round(ratio, 4)}


# --------------------------------------------------------------------------
# 第 2 步：多线程增量抓取
# --------------------------------------------------------------------------
def _last_seen_month(slug, aqi_dir=None):
    path = os.path.join(aqi_dir or AQI_DIR, f"{slug}.csv")
    seen = crawler.read_seen(path)
    if not seen:
        return None
    mn = max(seen)
    return int(mn[:4]), int(mn[5:7])


def _crawl_latest(target, aqi_dir=None):
    cities = crawler.load_cities()
    aqi_dir = aqi_dir or AQI_DIR
    total = len(cities)
    _set(stage="crawling", stage_label="抓取最新月份数据", progress=0, total=total, unit="城市")
    min_start = _add_months(target[0], target[1], -2)   # 最多回补 3 个月，避免为历史缺口大量请求
    added = requests = failures = 0
    processed = 0
    failed_cities = []

    def work(city):
        last = _last_seen_month(city["slug"], aqi_dir)
        # 已有目标月份的数据（当月可能只发布到月中）则本轮不再重复请求
        if last and last >= target:
            return city, 0, 0, 0, 0
        start = last if last and last >= min_start else min_start
        if start > target:
            return city, 0, 0, 0, 0
        return (city,) + crawler.crawl_one(city, start, target, skip_months=True,
                                           wait=0.9, retries=3, timeout=25,
                                           out_dir=aqi_dir)

    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        futs = [ex.submit(work, c) for c in cities]
        for fut in as_completed(futs):
            processed += 1
            try:
                city, n, ad, rq, fl = fut.result()
            except Exception as e:
                failures += 1
                _log(f"抓取异常：{type(e).__name__}: {e}")
                _set(progress=processed)
                continue
            added += ad
            requests += rq
            failures += fl
            _set(progress=processed, added_rows=added, requests=requests, failures=failures)
            if fl > 0:
                failed_cities.append(city)
            if ad > 0:
                _log(f"{city['name']} +{ad} 条")
    # 第二轮：对失败的页面放慢节奏重试一次
    if failed_cities:
        _log(f"第一轮有 {len(failed_cities)} 城存在失败页面，稍候单线程重试")
        _set(stage_label="重试失败城市（限速重抓）", progress=0, total=len(failed_cities))
        time.sleep(8)
        for i, city in enumerate(failed_cities, 1):
            last = _last_seen_month(city["slug"], aqi_dir)
            start = last if last and last >= min_start else min_start
            try:
                n, ad, rq, fl = crawler.crawl_one(city, start, target, skip_months=True,
                                                  wait=1.8, retries=2, timeout=35,
                                                  out_dir=aqi_dir)
            except Exception:
                ad = rq = 0
                fl = 1
            added += ad
            requests += rq
            failures += fl
            _set(progress=i, added_rows=added, requests=requests, failures=failures)
            if ad > 0:
                _log(f"重试 {city['name']} +{ad} 条")
    return added, requests, failures, total


# --------------------------------------------------------------------------
# 第 3 步：用全部 CSV 重建临时分析库
# --------------------------------------------------------------------------
def _build_temp_db(aqi_dir=None):
    _set(stage="rebuilding", stage_label="重建分析库（明细 / 预聚合 / 污染过程 / 质量）",
         progress=0, total=0, unit="")
    with open(CITY_DICT, encoding="utf-8") as f:
        city_dict = {c["slug"]: c for c in json.load(f)}
    data, quals = ingest.load_all(aqi_dir or AQI_DIR, city_dict)
    if not data:
        raise RuntimeError("没有可用的 CSV 数据")
    global_end = max(r[-1]["date"] for r in data.values())
    global_start = min(r[0]["date"] for r in data.values())
    for slug, rows in data.items():
        quals[slug] = ingest.quality_with_coverage(quals[slug], rows, global_end)
        runs = ingest.missing_runs(rows, rows[0]["date"], rows[-1]["date"]) if rows else []
        quals[slug]["missing_runs"] = [{"start": a, "end": b, "days": c} for a, b, c in runs][:20]
        quals[slug]["missing_runs_total"] = len(runs)
    summary = aggregate.build(data, quals, city_dict, TEMP_DB, global_start, global_end)
    _log(f"临时库重建完成：{summary['cities']} 城，{summary['rows']:,} 条，"
         f"过程 {summary['episodes']:,} 次")
    return summary, quals


def _swap_data(summary, quals):
    _set(stage="switching_data", stage_label="切换到新数据", progress=0, total=0)
    target_end = summary.get("global_end")
    backup = None
    with queries.API_LOCK:
        backup = _backup_live()
        journal = {"job_id": _state.get("job_id"), "phase": "db_swapping",
                   "backup": os.path.basename(backup), "target_end": target_end,
                   "at": _now()}
        _write_journal(journal)
        try:
            copy_tables(TEMP_DB, queries.DB_PATH, DATA_TABLES,
                        preserve_meta_keys=MODEL_META_KEYS)
            journal["phase"] = "publishing_csv"
            _write_journal(journal)
            # 用目录改名把「暂存 CSV」整体换成线上 CSV；同盘改名是原子的。
            if os.path.isdir(STAGING_OLD_AQI_DIR):
                shutil.rmtree(STAGING_OLD_AQI_DIR)
            os.replace(AQI_DIR, STAGING_OLD_AQI_DIR)
            try:
                os.replace(STAGING_AQI_DIR, AQI_DIR)
            except Exception:
                os.replace(STAGING_OLD_AQI_DIR, AQI_DIR)   # 目录换到一半失败，立刻回退
                raise
            journal["phase"] = "committed"
            _write_journal(journal)
            queries.clear_cache()
        except Exception:
            # 事务/目录切换失败：从备份把旧数据表写回（同一文件内事务，避免 Windows 占用）
            try:
                if os.path.isdir(STAGING_OLD_AQI_DIR):
                    if os.path.isdir(AQI_DIR):
                        failed_dir = os.path.join(STAGING_DIR, "aqi_failed")
                        if os.path.isdir(failed_dir):
                            shutil.rmtree(failed_dir)
                        os.replace(AQI_DIR, failed_dir)
                    os.replace(STAGING_OLD_AQI_DIR, AQI_DIR)
                copy_tables(backup, queries.DB_PATH, DATA_TABLES)
                queries.clear_cache()
            except Exception as re:
                _log(f"回滚也失败：{type(re).__name__}: {re}")
            _clear_journal()
            raise
    # 同步文档用的质量/构建摘要
    try:
        with open(os.path.join(DATA_DIR, "_quality.json"), "w", encoding="utf-8") as f:
            json.dump(quals, f, ensure_ascii=False, indent=1)
        with open(os.path.join(DATA_DIR, "_build_summary.json"), "w", encoding="utf-8") as f:
            json.dump(summary, f, ensure_ascii=False, indent=1)
    except Exception:
        pass
    _set(data_end=summary.get("global_end"))
    _log(f"线上库已切换到新数据：截至 {summary.get('global_end')}")
    _cleanup_staging()
    _clear_journal()


# --------------------------------------------------------------------------
# 第 4 步：在临时库上重训模型，完成后切换模型表
# --------------------------------------------------------------------------
def _train_temp():
    _set(stage="training", stage_label="重新训练模型（约 25 分钟；数据已可正常浏览）",
         progress=0, total=337, unit="城市")
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    cmd = [sys.executable, os.path.join(ROOT, "scripts", "train_models.py"), "--db", TEMP_DB]
    proc = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf-8", errors="replace", env=env, bufsize=1)
    last_marked = 0
    if proc.stdout is not None:
        for line in proc.stdout:
            line = line.rstrip()
            m = re.search(r"\[(\d+)/(\d+)\]", line)
            if m:
                i, n = int(m.group(1)), int(m.group(2))
                _set(progress=i, total=n)
                if i - last_marked >= 25 or i == n:
                    _log(f"模型训练进度 {i}/{n}")
                    last_marked = i
            elif line.strip() and ("完成" in line or "MAPE" in line or "失败" in line):
                _log(line[:160])
    rc = proc.wait()
    if rc != 0:
        raise RuntimeError(f"模型训练失败（退出码 {rc}）")


def _swap_models():
    _set(stage="switching_models", stage_label="切换模型结果", progress=0, total=0)
    with queries.API_LOCK:
        copy_tables(TEMP_DB, queries.DB_PATH, MODEL_TABLES)
        src = sqlite3.connect(TEMP_DB)
        dst = sqlite3.connect(queries.DB_PATH)
        for key in MODEL_META_KEYS:
            row = src.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            if row:
                dst.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, row[0]))
        dst.commit()
        src.close()
        dst.close()
        queries.clear_cache()


# --------------------------------------------------------------------------
# 任务编排
# --------------------------------------------------------------------------
def _run_job(job_id, mode, target_month=None):
    try:
        added = 0
        if mode in ("full", "data"):
            _set(stage="probing", stage_label="探测源站最新发布月份", progress=0, total=0)
            if target_month:
                try:
                    y, m = target_month.split("-")
                    target = (int(y), int(m))
                    _log(f"使用指定的目标月份：{target_month}")
                except Exception:
                    raise RuntimeError("target 格式应为 YYYY-MM")
            else:
                target, ndays = detect_latest_month()
            if not target:
                raise RuntimeError("无法探测源站最新月份（网络不可用或站点改版）")
            cur = _meta_of(queries.DB_PATH).get("global_end", "")
            tgt_s = f"{target[0]}-{target[1]:02d}"
            if cur and cur[:7] >= tgt_s:
                raise RuntimeError(f"未探测到比库内数据（截至 {cur}）更新的月份："
                                   f"当前只探到 {tgt_s}，源站可能限流或尚未发布新月份，请稍后重试")
            _set(target_end=f"{target[0]}-{target[1]:02d}")
            _prepare_staging()
            _write_journal({"job_id": job_id, "phase": "staging",
                            "target_end": tgt_s, "started_at": _now()})
            added, requests, failures, total = _crawl_latest(target, STAGING_AQI_DIR)
            _log(f"抓取完成：新增 {added} 条，请求 {requests} 次，失败 {failures} 次")
            if failures:
                raise RuntimeError(
                    f"抓取有 {failures} 个失败页面，无法保证目标月完整；"
                    f"本次未切换，线上数据保持不变（暂存目录已丢弃）")
            if added == 0:
                _cleanup_staging()
                _clear_journal()
                m = _meta_of(queries.DB_PATH)
                _set(state="done", stage="done", stage_label="完成",
                     message=f"已是最新：源站最新月份 {target[0]}-{target[1]:02d}，"
                             f"库内无新增记录（数据截至 {m.get('global_end')}）",
                     data_end=m.get("global_end"), model_data_end=m.get("model_data_end"),
                     finished_at=_now())
                return
            stats = _validate_staging(target)
            _set(message=f"暂存校验通过：目标月覆盖 {stats['covered']}/{stats['active']} 个活跃城市")
            summary, quals = _build_temp_db(STAGING_AQI_DIR)
            _swap_data(summary, quals)
            _set(stage="data_ready", stage_label="数据已更新，准备重训模型",
                 message=f"数据已更新至 {summary['global_end']}（新增 {added} 条）；"
                         f"模型结果暂时过期，正在重新训练")
        if mode in ("full", "train"):
            if mode == "train":
                _set(stage="preparing", stage_label="准备训练数据快照", progress=0, total=0)
                with queries.API_LOCK:
                    _copy_db(queries.DB_PATH, TEMP_DB)
                _set(added_rows=0, requests=0, failures=0)
            _train_temp()
            _swap_models()
            _set(trained=True)
        m = _meta_of(queries.DB_PATH)
        if mode == "train":
            msg = f"模型已重新训练：数据截至 {m.get('model_data_end')}"
        elif mode == "data":
            msg = (f"数据已更新至 {m.get('global_end')}，新增 {added} 条；"
                   f"预测模型尚未重训（可在智能预测页重新训练）")
        else:
            msg = (f"更新完成：数据截至 {m.get('global_end')}，新增 {added} 条；"
                   f"模型已重新训练（截至 {m.get('model_data_end')}）")
        _set(state="done", stage="done", stage_label="完成", message=msg,
             data_end=m.get("global_end"), model_data_end=m.get("model_data_end"),
             progress=0, total=0, finished_at=_now())
        _log("任务完成")
        # 清理临时库
        try:
            if os.path.exists(TEMP_DB):
                os.remove(TEMP_DB)
        except OSError:
            pass
    except Exception as e:
        _log(f"任务失败：{e}")
        # 失败时清理未提交的暂存与临时库；线上库/CSV 已由 _swap_data 回滚或从未改动。
        _cleanup_staging()
        _clear_journal()
        try:
            if os.path.exists(TEMP_DB):
                os.remove(TEMP_DB)
        except OSError:
            pass
        _set(state="error", stage="error", stage_label="失败",
             message=f"更新失败：{e}", finished_at=_now())


def start_update(mode="full", target_month=None):
    global _job_seq
    if mode not in MODES:
        raise ValueError("mode 必须是 full / data / train 之一")
    if target_month is not None:
        mm = re.fullmatch(r"(\d{4})-(\d{2})", str(target_month))
        if not mm or not 1 <= int(mm.group(2)) <= 12:
            raise ValueError("target 格式应为 YYYY-MM（月份 01–12）")
    with _STATE_LOCK:
        if _state["state"] == "running":
            raise RuntimeError("已有更新任务在运行，请等待完成")
        _job_seq += 1
        jid = _job_seq
        _state.update({
            "state": "running", "mode": mode, "job_id": jid,
            "stage": "starting", "stage_label": "启动更新任务", "message": MODES[mode],
            "progress": 0, "total": 0, "unit": "",
            "added_rows": 0, "requests": 0, "failures": 0,
            "target_end": None, "data_end": None, "model_data_end": None,
            "started_at": _now(), "finished_at": None, "trained": False, "log": [],
        })
    t = threading.Thread(target=_run_job, args=(jid, mode, target_month), daemon=True,
                         name=f"update-job-{jid}")
    t.start()
    return status()
