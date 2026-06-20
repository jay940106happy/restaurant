from __future__ import annotations

import argparse
import json
import random
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests


OVERPASS_ENDPOINTS = [
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://lz4.overpass-api.de/api/interpreter",
    "https://z.overpass-api.de/api/interpreter",
    "https://overpass-api.de/api/interpreter",
]


@dataclass(frozen=True)
class County:
    code: str
    name: str


COUNTIES: list[County] = [
    County("TW-KEE", "基隆市"),
    County("TW-TPE", "臺北市"),
    County("TW-NWT", "新北市"),
    County("TW-TAO", "桃園市"),
    County("TW-HSZ", "新竹市"),
    County("TW-HSQ", "新竹縣"),
    County("TW-MIA", "苗栗縣"),
    County("TW-TXG", "臺中市"),
    County("TW-CHA", "彰化縣"),
    County("TW-NAN", "南投縣"),
    County("TW-YUN", "雲林縣"),
    County("TW-CYI", "嘉義市"),
    County("TW-CYQ", "嘉義縣"),
    County("TW-TNN", "臺南市"),
    County("TW-KHH", "高雄市"),
    County("TW-PIF", "屏東縣"),
    County("TW-ILA", "宜蘭縣"),
    County("TW-HUA", "花蓮縣"),
    County("TW-TTT", "臺東縣"),
    County("TW-PEN", "澎湖縣"),
    County("TW-KIN", "金門縣"),
    County("TW-LIE", "連江縣"),
]


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="抓取全台各縣市餐飲 POI（Overpass），輸出到 data/ 並合併。"
    )
    parser.add_argument(
        "--data-dir",
        default="data",
        help="輸出資料夾（預設: data）",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=300,
        help="每次 HTTP 請求 timeout 秒數（預設: 300）",
    )
    parser.add_argument(
        "--query-timeout",
        type=int,
        default=240,
        help="Overpass 查詢 timeout（秒，預設: 240）",
    )
    parser.add_argument(
        "--max-retries",
        type=int,
        default=6,
        help="重試輪數（每一輪會嘗試所有 endpoint，預設: 6）",
    )
    parser.add_argument(
        "--sleep",
        type=float,
        default=1.5,
        help="每個縣市間隔秒數（預設: 1.5）",
    )
    parser.add_argument(
        "--endpoint-sleep",
        type=float,
        default=0.6,
        help="同一輪不同 endpoint 間隔秒數（預設: 0.6）",
    )
    parser.add_argument(
        "--skip-existing",
        action="store_true",
        help="若縣市 GeoJSON 已存在就跳過抓取",
    )
    parser.add_argument(
        "--only",
        default="",
        help="只抓指定縣市代碼，逗號分隔，例如: TW-TPE,TW-NWT",
    )
    parser.add_argument(
        "--include-cuisine-only",
        action="store_true",
        help="加入 cuisine-only 查詢（資料較多，但更容易 timeout）",
    )
    return parser.parse_args()


def build_query(
    county_code: str,
    query_timeout: int,
    include_cuisine_only: bool,
) -> str:
    cuisine_block = (
        '  nwr(area.searchArea)["cuisine"]["name"]["amenity"!~"."]["shop"!~"."];\n'
        if include_cuisine_only
        else ""
    )
    return f"""
[out:json][timeout:{query_timeout}][maxsize:1073741824];

rel["boundary"="administrative"]["ISO3166-2"="{county_code}"];
map_to_area->.searchArea;

(
  nwr(area.searchArea)["amenity"~"^(restaurant|cafe|fast_food|food_court|bar|pub|ice_cream)$"];
  nwr(area.searchArea)["shop"~"^(bakery|coffee|deli|confectionery|tea)$"];
{cuisine_block.rstrip()}
);

out center tags qt;
""".strip()


def fetch_overpass_json(
    session: requests.Session,
    query: str,
    timeout: int,
    max_retries: int,
    endpoint_sleep: float,
) -> tuple[dict[str, Any], str]:
    last_error: str | None = None

    for round_idx in range(1, max_retries + 1):
        endpoint_order = OVERPASS_ENDPOINTS[:]
        random.shuffle(endpoint_order)

        for endpoint in endpoint_order:
            try:
                response = session.post(
                    endpoint,
                    data=query.encode("utf-8"),
                    timeout=(20, timeout),
                )

                if response.status_code == 200:
                    content_type = response.headers.get("Content-Type", "")
                    try:
                        return response.json(), endpoint
                    except json.JSONDecodeError:
                        snippet = response.text[:300].replace("\n", " ")
                        last_error = (
                            f"JSONDecodeError from {endpoint}"
                            f" (content-type={content_type}); body starts with: {snippet}"
                        )
                elif response.status_code in {429, 500, 502, 503, 504}:
                    last_error = f"HTTP {response.status_code} from {endpoint}"
                else:
                    snippet = response.text[:300].replace("\n", " ")
                    last_error = (
                        f"HTTP {response.status_code} from {endpoint}; body: {snippet}"
                    )

            except requests.RequestException as exc:
                last_error = f"{type(exc).__name__} from {endpoint}: {exc}"

            time.sleep(max(0.0, endpoint_sleep))

        backoff = min(2**round_idx, 20) + random.random()
        print(f"  重試輪次 {round_idx}/{max_retries}，{last_error}，等待 {backoff:.1f}s")
        time.sleep(backoff)

    raise RuntimeError(last_error or "unknown fetch error")


def overpass_to_geojson(raw: dict[str, Any], county: County) -> dict[str, Any]:
    features: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for element in raw.get("elements", []):
        element_type = element.get("type")
        element_id = element.get("id")
        if not element_type or element_id is None:
            continue

        lat: float | None = None
        lng: float | None = None

        if element_type == "node":
            lat = element.get("lat")
            lng = element.get("lon")
        else:
            center = element.get("center") or {}
            lat = center.get("lat")
            lng = center.get("lon")

        if lat is None or lng is None:
            continue

        osm_id = f"{element_type}/{element_id}"
        if osm_id in seen_ids:
            continue
        seen_ids.add(osm_id)

        properties = dict(element.get("tags") or {})
        properties["@id"] = osm_id
        properties["county_code"] = county.code
        properties["county_name"] = county.name

        features.append(
            {
                "type": "Feature",
                "id": osm_id,
                "properties": properties,
                "geometry": {
                    "type": "Point",
                    "coordinates": [float(lng), float(lat)],
                },
            }
        )

    return {
        "type": "FeatureCollection",
        "generator": "get_data.py",
        "source": "OpenStreetMap / Overpass API",
        "timestamp": raw.get("osm3s", {}).get("timestamp_osm_base", now_iso()),
        "county_code": county.code,
        "county_name": county.name,
        "features": features,
    }


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def merge_geojson_files(
    county_geojson_files: list[Path],
    output_file: Path,
) -> tuple[int, int]:
    merged_features: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    input_count = 0

    for file in county_geojson_files:
        if not file.exists():
            continue
        payload = json.loads(file.read_text(encoding="utf-8"))

        for feature in payload.get("features", []):
            input_count += 1
            feature_id = feature.get("id") or feature.get("properties", {}).get("@id")
            if not feature_id:
                continue
            if feature_id in seen_ids:
                continue
            seen_ids.add(feature_id)
            merged_features.append(feature)

    merged = {
        "type": "FeatureCollection",
        "generator": "get_data.py",
        "source": "OpenStreetMap / Overpass API",
        "created_at": now_iso(),
        "feature_count": len(merged_features),
        "features": merged_features,
    }
    write_json(output_file, merged)
    return input_count, len(merged_features)


def main() -> int:
    args = parse_args()

    data_dir = Path(args.data_dir)
    raw_dir = data_dir / "raw"
    counties_dir = data_dir / "counties"
    merged_file = data_dir / "taiwan_all.geojson"
    manifest_file = data_dir / "manifest.json"

    if args.only.strip():
        wanted = {item.strip().upper() for item in args.only.split(",") if item.strip()}
        counties = [county for county in COUNTIES if county.code in wanted]
        missing = wanted - {county.code for county in counties}
        if missing:
            print(f"警告：找不到以下縣市代碼：{', '.join(sorted(missing))}")
        if not counties:
            print("沒有可處理的縣市，結束。")
            return 1
    else:
        counties = COUNTIES

    data_dir.mkdir(parents=True, exist_ok=True)
    raw_dir.mkdir(parents=True, exist_ok=True)
    counties_dir.mkdir(parents=True, exist_ok=True)

    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": "taiwan-food-fetcher/1.0 (+https://overpass-turbo.eu/)"
        }
    )

    results: list[dict[str, Any]] = []
    county_geojson_files: list[Path] = []

    print(f"開始抓取，縣市數量: {len(counties)}")

    for idx, county in enumerate(counties, start=1):
        county_raw_file = raw_dir / f"{county.code}.overpass.json"
        county_geojson_file = counties_dir / f"{county.code}.geojson"
        county_geojson_files.append(county_geojson_file)

        if args.skip_existing and county_geojson_file.exists():
            payload = json.loads(county_geojson_file.read_text(encoding="utf-8"))
            count = len(payload.get("features", []))
            print(f"[{idx:02d}/{len(counties)}] 跳過 {county.name} ({county.code})，已存在 {count} 筆")
            results.append(
                {
                    "county_code": county.code,
                    "county_name": county.name,
                    "status": "skipped",
                    "features": count,
                    "raw_file": str(county_raw_file),
                    "geojson_file": str(county_geojson_file),
                }
            )
            continue

        print(f"[{idx:02d}/{len(counties)}] 抓取 {county.name} ({county.code})")

        query = build_query(
            county.code,
            args.query_timeout,
            include_cuisine_only=args.include_cuisine_only,
        )

        try:
            raw, endpoint = fetch_overpass_json(
                session=session,
                query=query,
                timeout=args.timeout,
                max_retries=args.max_retries,
                endpoint_sleep=args.endpoint_sleep,
            )
            write_json(county_raw_file, raw)

            geojson = overpass_to_geojson(raw, county)
            write_json(county_geojson_file, geojson)

            feature_count = len(geojson.get("features", []))
            print(f"  完成: {feature_count} 筆 (endpoint: {endpoint})")

            results.append(
                {
                    "county_code": county.code,
                    "county_name": county.name,
                    "status": "ok",
                    "features": feature_count,
                    "endpoint": endpoint,
                    "raw_file": str(county_raw_file),
                    "geojson_file": str(county_geojson_file),
                }
            )

        except Exception as exc:
            print(f"  失敗: {exc}")
            results.append(
                {
                    "county_code": county.code,
                    "county_name": county.name,
                    "status": "error",
                    "error": str(exc),
                    "raw_file": str(county_raw_file),
                    "geojson_file": str(county_geojson_file),
                }
            )

        time.sleep(max(0.0, args.sleep))

    success_files = sorted(counties_dir.glob("TW-*.geojson"))
    merged_input_count, merged_unique_count = merge_geojson_files(
        success_files,
        merged_file,
    )

    manifest = {
        "generated_at": now_iso(),
        "data_dir": str(data_dir.resolve()),
        "raw_dir": str(raw_dir.resolve()),
        "counties_dir": str(counties_dir.resolve()),
        "merged_file": str(merged_file.resolve()),
        "total_counties_requested": len(counties),
        "total_counties_ok": sum(1 for item in results if item["status"] == "ok"),
        "total_counties_skipped": sum(
            1 for item in results if item["status"] == "skipped"
        ),
        "total_counties_error": sum(
            1 for item in results if item["status"] == "error"
        ),
        "merged_feature_input_count": merged_input_count,
        "merged_feature_unique_count": merged_unique_count,
        "merged_source_files_count": len(success_files),
        "results": results,
    }
    write_json(manifest_file, manifest)

    print("\n=== 完成 ===")
    print(f"縣市成功: {manifest['total_counties_ok']}, 失敗: {manifest['total_counties_error']}")
    print(f"合併輸出: {merged_file} (去重後 {merged_unique_count} 筆)")
    print(f"摘要: {manifest_file}")

    return 0 if manifest["total_counties_error"] == 0 else 2


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\n使用者中斷。")
        raise SystemExit(130)
