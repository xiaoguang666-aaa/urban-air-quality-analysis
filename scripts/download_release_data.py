# -*- coding: utf-8 -*-
"""从本仓库 GitHub Release 下载运行所需数据。

用法：
    python scripts/download_release_data.py              # 下载并解压 aqi.db（约240 MB）
    python scripts/download_release_data.py --raw        # 仅下载并解压原始城市 CSV（约61 MB）
    python scripts/download_release_data.py --all        # 两者都下载

数据不是论文作者重新测量的原始监测值，而是公开第三方日度页面的整理结果；
仅供学习、教学和可复现实验使用，详见 README 的“数据来源、范围与限制”。
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import os
import shutil
import sys
import zipfile

import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
TAG = "v1.0.0"
BASE = f"https://github.com/xiaoguang666-aaa/urban-air-quality-analysis/releases/download/{TAG}"
ASSETS = {
    "db": {
        "name": "aqi.db.gz",
        "sha256": "750d30ca4b211659af2bf673633c8399e18ea2af7f68dde5cc036012f866ac5c",
        "final": os.path.join(DATA, "aqi.db"),
        "final_sha256": "371f1a9b438e595ad14b34e809741013dac8337e28678f4b6644b67864abb66a",
    },
    "raw": {
        "name": "raw-aqi-csv.zip",
        "sha256": "1c16c5b8811c48c09e0b5e9b1dd0bec22bb9ee522fc1dd0c6e052f8066d314ad",
    },
}


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def download(url: str, dst: str) -> None:
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = dst + ".part"
    print("Downloading:", url)
    with requests.get(url, stream=True, timeout=(15, 180)) as r:
        r.raise_for_status()
        total = int(r.headers.get("content-length") or 0)
        done = 0
        last_print = 0
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(chunk_size=1024 * 1024):
                if not chunk:
                    continue
                f.write(chunk)
                done += len(chunk)
                if done - last_print >= 8 * 1024 * 1024 or done == total:
                    pct = f" ({done / total * 100:5.1f}%)" if total else ""
                    print(f"  {done / 1048576:6.1f} MB{pct}", flush=True)
                    last_print = done
    os.replace(tmp, dst)


def get_asset(key: str) -> str:
    info = ASSETS[key]
    os.makedirs(DATA, exist_ok=True)
    path = os.path.join(DATA, info["name"])
    if os.path.exists(path) and sha256(path) == info["sha256"]:
        print("Already downloaded and checksum OK:", path)
        return path
    download(BASE + "/" + info["name"], path)
    actual = sha256(path)
    if actual != info["sha256"]:
        os.remove(path)
        raise RuntimeError(f"SHA256 mismatch for {info['name']}: {actual}")
    print("Checksum OK:", path)
    return path


def install_db() -> None:
    final = ASSETS["db"]["final"]
    expected = ASSETS["db"]["final_sha256"]
    if os.path.exists(final):
        if sha256(final) == expected:
            print("Database already ready:", final)
            return
        print("Existing data/aqi.db differs from release; it will be replaced after a verified download.")
    gz = get_asset("db")
    tmp = final + ".tmp"
    with gzip.open(gz, "rb") as src, open(tmp, "wb") as dst:
        shutil.copyfileobj(src, dst, length=1024 * 1024)
    actual = sha256(tmp)
    if actual != expected:
        os.remove(tmp)
        raise RuntimeError("Decompressed database SHA256 mismatch")
    os.replace(tmp, final)
    print("Database ready:", final)


def install_raw() -> None:
    zpath = get_asset("raw")
    target = os.path.join(DATA, "aqi")
    os.makedirs(target, exist_ok=True)
    with zipfile.ZipFile(zpath) as z:
        for name in z.namelist():
            norm = name.replace("\\", "/")
            if not norm.startswith("data/aqi/") or ".." in norm.split("/"):
                raise RuntimeError("Unexpected path in raw archive: " + name)
        z.extractall(ROOT)
    print("Raw CSV files ready under:", target)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", action="store_true", help="仅安装原始 CSV；不安装数据库")
    ap.add_argument("--all", action="store_true", help="数据库和原始 CSV 都下载")
    args = ap.parse_args()
    try:
        if args.all:
            install_db()
            install_raw()
        elif args.raw:
            install_raw()
        else:
            install_db()
    except Exception as exc:
        print("[download failed]", exc, file=sys.stderr)
        sys.exit(1)
