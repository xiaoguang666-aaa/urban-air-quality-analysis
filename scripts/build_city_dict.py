# -*- coding: utf-8 -*-
"""构建城市字典：名称、拼音、省份、经纬度、城市群归属。

坐标来源：阿里云 DataV 行政区划 GeoJSON（省级文件内含各地级市中心点）。
输出：data/city_dict.json
"""
import json
import os
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GEO = os.path.join(ROOT, "static", "geo")
SITE_CITIES = os.path.join(ROOT, "data", "cities.json")
OUT = os.path.join(ROOT, "data", "city_dict.json")

PROVINCE_CODES = {
    "北京市": "110000", "天津市": "120000", "河北省": "130000", "山西省": "140000",
    "内蒙古自治区": "150000", "辽宁省": "210000", "吉林省": "220000", "黑龙江省": "230000",
    "上海市": "310000", "江苏省": "320000", "浙江省": "330000", "安徽省": "340000",
    "福建省": "350000", "江西省": "360000", "山东省": "370000", "河南省": "410000",
    "湖北省": "420000", "湖南省": "430000", "广东省": "440000", "广西壮族自治区": "450000",
    "海南省": "460000", "重庆市": "500000", "四川省": "510000", "贵州省": "520000",
    "云南省": "530000", "西藏自治区": "540000", "陕西省": "610000", "甘肃省": "620000",
    "青海省": "630000", "宁夏回族自治区": "640000", "新疆维吾尔自治区": "650000",
    "台湾省": "710000", "香港特别行政区": "810000", "澳门特别行政区": "820000",
}

# 直辖市与重点城市在索引页无省份归属，手工补齐
PROVINCE_FIX = {
    "beijing": "北京市", "tianjin": "天津市", "shanghai": "上海市", "chongqing": "重庆市",
    "guangzhou": "广东省", "shenzhen": "广东省", "hangzhou": "浙江省", "chengdu": "四川省",
}

# 城市群归属（用于城市群分层分析）
CLUSTER = {
    "河南": "中原城市群",
    "北京": "京津冀", "天津": "京津冀", "河北": "京津冀",
    "上海": "长三角", "江苏": "长三角", "浙江": "长三角", "安徽": "长三角",
    "广东": "珠三角",
    "四川": "成渝", "重庆": "成渝",
}
PROV_SHORT = {
    "北京市": "北京", "天津市": "天津", "上海市": "上海", "重庆市": "重庆",
    "河北省": "河北", "山西省": "山西", "内蒙古自治区": "内蒙古", "辽宁省": "辽宁",
    "吉林省": "吉林", "黑龙江省": "黑龙江", "江苏省": "江苏", "浙江省": "浙江",
    "安徽省": "安徽", "福建省": "福建", "江西省": "江西", "山东省": "山东",
    "河南省": "河南", "湖北省": "湖北", "湖南省": "湖南", "广东省": "广东",
    "广西壮族自治区": "广西", "海南省": "海南", "四川省": "四川", "贵州省": "贵州",
    "云南省": "云南", "西藏自治区": "西藏", "陕西省": "陕西", "甘肃省": "甘肃",
    "青海省": "青海", "宁夏回族自治区": "宁夏", "新疆维吾尔自治区": "新疆",
    "台湾省": "台湾", "香港特别行政区": "香港", "澳门特别行政区": "澳门",
}

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"


def fetch_json(url, cache_path):
    if os.path.exists(cache_path):
        with open(cache_path, encoding="utf-8") as f:
            return json.load(f)
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.loads(r.read().decode("utf-8"))
    os.makedirs(os.path.dirname(cache_path), exist_ok=True)
    with open(cache_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    return data


def norm(name):
    """统一城市名：去掉「特别行政区/自治州/地区/市/盟/州」等后缀。"""
    for suf in ("特别行政区", "自治州", "地区", "市", "盟", "州"):
        if name.endswith(suf) and len(name) > len(suf):
            return name[: -len(suf)]
    return name


def match_center(site_name, prov_short, by_prov, global_names):
    """在省内优先匹配，其次全国匹配；支持「站点名是行政区名前缀」的情况。

    例：「延边」匹配「延边朝鲜族自治州」，「伊犁哈萨克州」匹配「伊犁哈萨克自治州」。
    """
    key = norm(site_name)
    cands = by_prov.get(prov_short, [])
    for geo_full, coord in cands:
        if norm(geo_full) == key:
            return coord
    for geo_full, coord in cands:
        g = norm(geo_full)
        if g.startswith(key) or key.startswith(g):
            return coord
    for geo_full, coord in global_names:
        if norm(geo_full) == key:
            return coord
    for geo_full, coord in global_names:
        g = norm(geo_full)
        if g.startswith(key) or key.startswith(g):
            return coord
    return None


def main():
    by_prov = {}          # 省简称 -> [(行政区全名, (lon,lat)), ...]
    global_names = []     # 全国 [(全名, 坐标), ...]
    for prov, code in PROVINCE_CODES.items():
        if code in ("110000", "120000", "310000", "500000"):
            continue
        url = f"https://geo.datav.aliyun.com/areas_v3/bound/{code}_full.json"
        path = os.path.join(GEO, "provinces", f"{code}.json")
        try:
            data = fetch_json(url, path)
        except Exception as e:
            print(f"  skip {prov}: {e}")
            continue
        ps = PROV_SHORT.get(prov, prov)
        bucket = by_prov.setdefault(ps, [])
        for feat in data.get("features", []):
            p = feat.get("properties", {})
            c = p.get("center")
            if p.get("name") and c:
                bucket.append((p["name"], (c[0], c[1])))
                global_names.append((p["name"], (c[0], c[1])))
        print(f"  {prov}: {len(data.get('features', []))} features")

    # 直辖市与省直辖县级单位：从省文件或国家级文件补
    extra = {
        "北京": (116.4074, 39.9042), "天津": (117.1902, 39.1256),
        "上海": (121.4737, 31.2304), "重庆": (106.5049, 29.5332),
        "济源": (112.5900, 35.0904), "库尔勒": (86.1459, 41.7640),
        "莱芜": (117.6771, 36.2144), "海南": (100.6177, 36.2844),
    }

    with open(SITE_CITIES, encoding="utf-8") as f:
        site = json.load(f)

    dict_rows, missing = [], []
    for c in site:
        slug, name = c["slug"], c["name"]
        prov = c["province"]
        if prov == "?":
            prov = PROVINCE_FIX.get(slug, "其他")
        prov_short = PROV_SHORT.get(prov, prov)
        coord = match_center(name, prov_short, by_prov, global_names)
        if coord is None:
            coord = extra.get(name)
        if coord is None:
            missing.append(name)
            coord = (None, None)
        dict_rows.append({
            "slug": slug, "name": name, "province": prov, "province_short": prov_short,
            "lon": coord[0], "lat": coord[1],
            "cluster": CLUSTER.get(prov_short, "其他"),
        })

    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(dict_rows, f, ensure_ascii=False, indent=1)
    print(f"cities={len(dict_rows)} with_coords={len(dict_rows)-len(missing)} missing={len(missing)}")
    if missing:
        print("missing coords:", missing[:30])


if __name__ == "__main__":
    main()
