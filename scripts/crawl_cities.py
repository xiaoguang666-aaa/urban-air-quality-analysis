# -*- coding: utf-8 -*-
"""通用城市空气质量日度抓取器（增量、断点续抓、可并发、可限定范围）。

用法：
    python crawl_cities.py                               # 抓取全部 337 个城市
    python crawl_cities.py --province 河南                # 抓整个省
    python crawl_cities.py --cities zhengzhou,luoyang     # 抓指定城市
    python crawl_cities.py --skip-complete --workers 2    # 跳过已抓完的城市，2 线程

设计要点：
  * 城市字典来自 data/cities.json（由站点空气质量索引页解析得到，含拼音与省份）。
  * 每个城市一个 CSV，按日期去重增量写入；中断后重跑自动跳过已有日期。
  * 断点续抓：某一月份若已有 28 天以上记录，视为已抓完，不再重复请求；
    配合 --skip-complete 可跳过整座已完成的城市。
  * 单次请求失败重试 2 次，仍失败则记录并跳过，不影响整体。
  * 每线程限速 0.45 秒/次，遵守站点访问频率。
"""
import argparse
import calendar
import csv
import json
import os
import re
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

try:
    import requests
except ImportError:  # 无 requests 时退回 urllib
    requests = None

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "data", "aqi")
CITIES_JSON = os.path.join(ROOT, "data", "cities.json")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
HEADER = ["date", "aqi", "level", "rank", "pm25", "pm10", "no2", "so2", "co", "o3"]

# 索引页把直辖市与重点城市放在无省份标题的块里，这里补齐归属
PROVINCE_FIX = {
    "beijing": "北京市", "tianjin": "天津市", "shanghai": "上海市", "chongqing": "重庆市",
    "guangzhou": "广东省", "shenzhen": "广东省", "hangzhou": "浙江省", "chengdu": "四川省",
}

# 一个月有 28 天以上记录即认为该月已抓完（2 月最少 28 天）
MONTH_COMPLETE = 28
# 整座城市已完成的判定：末条记录不早于该日期
COMPLETE_AFTER = "2026-09-01"

_print_lock = threading.Lock()
_session_local = threading.local()


def say(msg):
    with _print_lock:
        print(msg, flush=True)


def months(start, end):
    y, m = start
    while (y, m) <= end:
        yield y, m
        m += 1
        if m == 13:
            y, m = y + 1, 1


def parse_month(text):
    y, m = text.split("-")
    return int(y), int(m)


def fetch(url, timeout=10):
    # 2026-12 起站点把 http 301 到 https，且每次新建 TLS 连接很慢；
    # 用线程本地 requests.Session 复用连接并直接走 https。
    url = url.replace("http://www.tianqihoubao.com", "https://www.tianqihoubao.com", 1)
    if requests is not None:
        s = getattr(_session_local, "s", None)
        if s is None:
            s = requests.Session()
            s.headers.update({"User-Agent": UA,
                              "Referer": "https://www.tianqihoubao.com/aqi/"})
            _session_local.s = s
        r = s.get(url, timeout=timeout)
        r.raise_for_status()
        return r.content
    req = urllib.request.Request(
        url, headers={"User-Agent": UA, "Referer": "https://www.tianqihoubao.com/aqi/"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def parse(html):
    rows = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S):
        cells = [
            re.sub(r"<[^>]+>", "", c).replace("\n", " ").replace("\u3000", "").strip()
            for c in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)
        ]
        if len(cells) >= 10 and re.match(r"^\d{4}-\d{2}-\d{2}$", cells[0]):
            rows.append(cells[:10])
    return rows


def load_cities():
    with open(CITIES_JSON, encoding="utf-8") as f:
        cities = json.load(f)
    for c in cities:
        if c["province"] == "?":
            c["province"] = PROVINCE_FIX.get(c["slug"], "其他")
    return cities


def read_seen(path):
    seen = set()
    if os.path.exists(path):
        with open(path, encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                if row.get("date"):
                    seen.add(row["date"])
    return seen


def city_is_complete(path):
    """该城市 CSV 是否已覆盖到结束日期。"""
    if not os.path.exists(path):
        return False
    seen = read_seen(path)
    if len(seen) < 3000:
        return False
    return max(seen) >= COMPLETE_AFTER


def crawl_one(city, start, end, skip_months=False, wait=0.45, retries=2, timeout=10,
              out_dir=None):
    """抓一个城市。返回 (rows, added, requests, failures)。

    out_dir 缺省时写 data/aqi（原行为）；更新服务传入暂存目录，
    抓取期间不碰线上 CSV，校验通过后才整体提交。
    """
    path = os.path.join(out_dir or OUT, f"{city['slug']}.csv")
    seen = read_seen(path)
    new_file = not os.path.exists(path)
    fh = open(path, "a", encoding="utf-8-sig" if new_file else "utf-8", newline="")
    writer = csv.writer(fh)
    if new_file:
        writer.writerow(HEADER)
    added = requests = failures = 0
    for y, m in months(start, end):
        if skip_months:
            prefix = f"{y}-{m:02d}-"
            have = sum(1 for d in seen if d.startswith(prefix))
            need = calendar.monthrange(y, m)[1]
            # 该月已基本完整（≥28 天且达到当月天数）则跳过请求
            if have >= MONTH_COMPLETE and have >= need:
                continue
        url = f"http://www.tianqihoubao.com/aqi/{city['slug']}-{y}{m:02d}.html"
        rows = []
        for attempt in range(1, retries + 1):
            try:
                rows = parse(fetch(url, timeout=timeout).decode("utf-8", "ignore"))
                requests += 1
                break
            except Exception:
                if attempt == retries:
                    failures += 1
                time.sleep(min(8.0, 1.5 * attempt))
        for r in rows:
            if r[0] not in seen:
                writer.writerow(r)
                seen.add(r[0])
                added += 1
        fh.flush()
        time.sleep(wait)
    fh.close()
    return len(seen), added, requests, failures


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--province", default=None)
    ap.add_argument("--cities", default=None)
    ap.add_argument("--start", default="2014-01")
    ap.add_argument("--end", default="2026-09")
    ap.add_argument("--skip-complete", action="store_true",
                    help="跳过已抓完（覆盖到结束日期）的城市")
    ap.add_argument("--workers", type=int, default=1, help="并发线程数，默认 1")
    ap.add_argument("--limit", type=int, default=0, help="最多处理多少个城市（调试用）")
    args = ap.parse_args()

    os.makedirs(OUT, exist_ok=True)
    all_cities = load_cities()
    if args.cities:
        wanted = [s.strip() for s in args.cities.split(",") if s.strip()]
        targets = [c for c in all_cities if c["slug"] in wanted]
    elif args.province:
        targets = [c for c in all_cities if c["province"] == args.province]
    else:
        targets = all_cities

    if args.skip_complete:
        before = len(targets)
        targets = [c for c in targets
                   if not city_is_complete(os.path.join(OUT, f"{c['slug']}.csv"))]
        say(f"skip-complete: {before} -> {len(targets)} 个待抓取")
    if args.limit:
        targets = targets[:args.limit]

    start, end = parse_month(args.start), parse_month(args.end)
    stats = {"requests": 0, "failures": 0, "cities": {}, "started": time.strftime("%Y-%m-%d %H:%M:%S")}
    t0 = time.time()
    say(f"targets={len(targets)} range={args.start}~{args.end} workers={args.workers}")

    def work(idx_city):
        idx, city = idx_city
        t = time.time()
        n, added, req, fail = crawl_one(city, start, end, skip_months=True)
        return idx, city, n, added, req, fail, time.time() - t

    done = 0
    if args.workers <= 1:
        for idx, city in enumerate(targets, 1):
            _, city, n, added, req, fail, dt = work((idx, city))
            stats["requests"] += req
            stats["failures"] += fail
            stats["cities"][city["slug"]] = {"name": city["name"], "province": city["province"],
                                             "rows": n, "added": added}
            done += 1
            say(f"[{done}/{len(targets)}] {city['name']}({city['slug']}) rows={n} +{added} "
                f"{dt:.0f}s req={req} fail={fail}")
    else:
        with ThreadPoolExecutor(max_workers=args.workers) as ex:
            futs = [ex.submit(work, (i, c)) for i, c in enumerate(targets, 1)]
            for fut in as_completed(futs):
                idx, city, n, added, req, fail, dt = fut.result()
                stats["requests"] += req
                stats["failures"] += fail
                stats["cities"][city["slug"]] = {"name": city["name"], "province": city["province"],
                                                 "rows": n, "added": added}
                done += 1
                say(f"[{done}/{len(targets)}] {city['name']}({city['slug']}) rows={n} +{added} "
                    f"{dt:.0f}s req={req} fail={fail}")

    stats["seconds"] = round(time.time() - t0, 1)
    stats["total_rows"] = sum(v["rows"] for v in stats["cities"].values())
    with open(os.path.join(OUT, "_crawl_cities_summary.json"), "w", encoding="utf-8") as f:
        json.dump(stats, f, ensure_ascii=False, indent=2)
    say(f"ALL DONE rows={stats['total_rows']} requests={stats['requests']} "
        f"failures={stats['failures']} seconds={stats['seconds']}")


if __name__ == "__main__":
    main()
