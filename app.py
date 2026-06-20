from __future__ import annotations

import json
import math
import random
import re
from collections import Counter
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

app = FastAPI(title="吃什麼 API")

try:
    import numpy as np
    from scipy.spatial import cKDTree
except Exception:
    np = None
    cKDTree = None

BASE_DIR = Path(__file__).resolve().parent
FRONTEND_DIR = BASE_DIR / "frontend"

PRIMARY_DATA_FILE = BASE_DIR / "data" / "taiwan_all.geojson"
LEGACY_DATA_FILE = Path(r"C:\Users\User\Desktop\餐廳\export (1).geojson")
FALLBACK_DATA_FILE = BASE_DIR / "export (1).geojson"
for _candidate in (PRIMARY_DATA_FILE, LEGACY_DATA_FILE, FALLBACK_DATA_FILE):
    if _candidate.exists():
        DATA_FILE = _candidate
        break
else:
    DATA_FILE = PRIMARY_DATA_FILE

DEFAULT_AREA = "台北市信義區"
DEFAULT_CENTER = [25.0330, 121.5654]
DEFAULT_ZOOM = 12
MIN_RADIUS_KM = 0.3
DEFAULT_RADIUS_KM = 2.0
MAX_RADIUS_KM = 20.0
UNKNOWN_AREA = "未標註區域"

KNN_NEIGHBORS = 7

EATERY_AMENITIES = {"restaurant", "fast_food", "food_court"}
COFFEE_CUISINE_TOKENS = {"cafe", "coffee", "coffee_shop", "coffeeshop"}
COFFEE_TEXT_KEYWORDS = (
    "cafe",
    "café",
    "coffee",
    "咖啡",
    "starbucks",
    "louisa",
    "cama",
    "85度c",
    "85°c",
    "85c",
)
CLOSED_TEXT_KEYWORDS = (
    "permanently closed",
    "closed down",
    "已歇業",
    "永久歇業",
    "停業",
    "結束營業",
)

TW_COUNTIES = (
    "基隆市",
    "台北市",
    "新北市",
    "桃園市",
    "新竹市",
    "新竹縣",
    "苗栗縣",
    "台中市",
    "彰化縣",
    "南投縣",
    "雲林縣",
    "嘉義市",
    "嘉義縣",
    "台南市",
    "高雄市",
    "屏東縣",
    "宜蘭縣",
    "花蓮縣",
    "台東縣",
    "澎湖縣",
    "金門縣",
    "連江縣",
)
VALID_TW_COUNTIES = set(TW_COUNTIES)
DISTRICT_TOKEN_RE = re.compile(r"([^\d\s,，]{1,12}(?:區|鄉|鎮|市))")
COUNTY_FROM_AREA_RE = re.compile(r"^(.+?[市縣])")


class DrawRequest(BaseModel):
    mode: Literal["area", "map"]
    area: str | None = None
    center_lat: float | None = None
    center_lng: float | None = None
    radius_km: float | None = None


def clean_text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def normalize_city(city: Any) -> str:
    return clean_text(city).replace("臺", "台")


def normalize_county(value: Any) -> str:
    county = normalize_city(value)
    return county if county in VALID_TW_COUNTIES else ""


def extract_county_from_text(value: Any) -> str:
    text = normalize_city(value)
    for county in TW_COUNTIES:
        if county in text:
            return county
    return ""


def normalize_district(value: Any) -> str:
    district_text = normalize_city(value)
    for match in DISTRICT_TOKEN_RE.finditer(district_text):
        token = clean_text(match.group(1))
        if token in VALID_TW_COUNTIES:
            continue
        return token
    return ""


def extract_county_from_area(area: Any) -> str:
    text = normalize_city(area)
    match = COUNTY_FROM_AREA_RE.match(text)
    if not match:
        return ""
    county = clean_text(match.group(1))
    return county if county in VALID_TW_COUNTIES else ""


def build_area(props: dict[str, Any]) -> str:
    county = ""
    for key in ("county_name", "addr:city", "is_in:city", "addr:county", "addr:state"):
        county = normalize_county(props.get(key))
        if county:
            break
    if not county:
        county = extract_county_from_text(props.get("addr:full"))

    district = ""
    for key in ("addr:district", "addr:suburb", "addr:town", "addr:village"):
        district = normalize_district(props.get(key))
        if district:
            break
    if not district:
        district = normalize_district(props.get("addr:full"))

    if district and county:
        if district.startswith(county):
            district = district[len(county) :].strip()
        return f"{county}{district}" if district else f"{county}未分區"

    if county:
        return f"{county}未分區"

    return UNKNOWN_AREA


def build_address(props: dict[str, Any]) -> str:
    full = clean_text(props.get("addr:full"))
    if full:
        return full

    return "".join(
        part
        for part in [
            clean_text(props.get("addr:postcode")),
            normalize_city(props.get("addr:city")),
            normalize_district(props.get("addr:district")),
            clean_text(props.get("addr:street")),
            clean_text(props.get("addr:housenumber")),
        ]
        if part
    )


def parse_cuisine_tokens(cuisine_value: Any) -> set[str]:
    cuisine_text = clean_text(cuisine_value).lower()
    if not cuisine_text:
        return set()
    return {token for token in re.split(r"[\s,;/]+", cuisine_text) if token}


def is_coffee_shop(props: dict[str, Any]) -> bool:
    amenity = clean_text(props.get("amenity")).lower()
    if amenity == "cafe":
        return True

    cuisine_tokens = parse_cuisine_tokens(props.get("cuisine"))
    if cuisine_tokens.intersection(COFFEE_CUISINE_TOKENS):
        return True

    text_blob = " ".join(
        [
            clean_text(props.get("name")),
            clean_text(props.get("brand")),
            clean_text(props.get("operator")),
            clean_text(props.get("shop")),
            clean_text(props.get("description")),
        ]
    ).lower()
    return any(keyword in text_blob for keyword in COFFEE_TEXT_KEYWORDS)


def is_disused(props: dict[str, Any]) -> bool:
    for key in ("disused:amenity", "abandoned:amenity", "was:amenity"):
        if clean_text(props.get(key)):
            return True
    return False


def is_likely_closed(props: dict[str, Any]) -> bool:
    if is_disused(props):
        return True
    if clean_text(props.get("end_date")):
        return True

    opening_hours = clean_text(props.get("opening_hours")).lower()
    if opening_hours in {"closed", "off"}:
        return True
    if "permanently closed" in opening_hours:
        return True

    text_blob = " ".join(
        [
            clean_text(props.get("name")),
            clean_text(props.get("description")),
            clean_text(props.get("note")),
            clean_text(props.get("fixme")),
            clean_text(props.get("disused:name")),
        ]
    ).lower()
    return any(keyword in text_blob for keyword in CLOSED_TEXT_KEYWORDS)


def approx_distance_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    dlat = (lat1 - lat2) * 111.0
    dlng = (lng1 - lng2) * 111.0 * math.cos(math.radians((lat1 + lat2) / 2))
    return math.sqrt(dlat * dlat + dlng * dlng)


def fill_missing_area_with_knn(items: list[dict[str, Any]]) -> int:
    unknown_indexes = [i for i, r in enumerate(items) if r["area"] == UNKNOWN_AREA]
    known_items = [
        r for r in items if r["area"] != UNKNOWN_AREA and extract_county_from_area(r["area"])
    ]
    if not known_items or not unknown_indexes:
        return 0

    assigned = 0

    # 優先用 KDTree 對未知點做最近鄰投票推估縣市；沒有 scipy 時退化為縣市中心點推估。
    if np is not None and cKDTree is not None:
        known_coords = np.array([[r["lat"], r["lng"]] for r in known_items], dtype=float)
        known_counties = [extract_county_from_area(r["area"]) for r in known_items]
        tree = cKDTree(known_coords)

        unknown_coords = np.array(
            [[items[i]["lat"], items[i]["lng"]] for i in unknown_indexes], dtype=float
        )
        k = min(KNN_NEIGHBORS, len(known_items))
        _, neighbor_idx = tree.query(unknown_coords, k=k)

        if k == 1:
            neighbor_idx = neighbor_idx[:, None]

        for row, item_idx in enumerate(unknown_indexes):
            neighbors = [int(n) for n in neighbor_idx[row]]
            votes = Counter(known_counties[n] for n in neighbors if known_counties[n])
            if not votes:
                continue
            winner_county, _ = votes.most_common(1)[0]
            items[item_idx]["area"] = f"{winner_county}未分區"
            assigned += 1

        return assigned

    county_sums: dict[str, tuple[float, float, int]] = {}
    for record in known_items:
        county = extract_county_from_area(record["area"])
        if not county:
            continue
        lat_sum, lng_sum, cnt = county_sums.get(county, (0.0, 0.0, 0))
        county_sums[county] = (
            lat_sum + float(record["lat"]),
            lng_sum + float(record["lng"]),
            cnt + 1,
        )

    county_centers: dict[str, tuple[float, float]] = {
        county: (lat_sum / cnt, lng_sum / cnt)
        for county, (lat_sum, lng_sum, cnt) in county_sums.items()
        if cnt > 0
    }
    if not county_centers:
        return 0

    for item_idx in unknown_indexes:
        current = items[item_idx]
        lat = float(current["lat"])
        lng = float(current["lng"])
        winner_county, _ = min(
            county_centers.items(),
            key=lambda kv: approx_distance_km(lat, lng, kv[1][0], kv[1][1]),
        )
        current["area"] = f"{winner_county}未分區"
        assigned += 1

    return assigned


def load_restaurants() -> list[dict[str, Any]]:
    if not DATA_FILE.exists():
        raise FileNotFoundError(f"找不到資料檔：{DATA_FILE}")

    with DATA_FILE.open(encoding="utf-8") as f:
        data = json.load(f)

    items: list[dict[str, Any]] = []
    for feature in data.get("features", []):
        props = feature.get("properties", {})
        geom = feature.get("geometry", {})
        coords = geom.get("coordinates")

        amenity = clean_text(props.get("amenity")).lower()
        if amenity not in EATERY_AMENITIES:
            continue
        if is_likely_closed(props) or is_coffee_shop(props):
            continue
        if not isinstance(coords, list) or len(coords) < 2:
            continue

        name = clean_text(props.get("name"))
        if not name:
            continue

        try:
            lng = float(coords[0])
            lat = float(coords[1])
        except (TypeError, ValueError):
            continue

        items.append(
            {
                "name": name,
                "lat": lat,
                "lng": lng,
                "area": build_area(props),
                "category": clean_text(props.get("cuisine")) or amenity,
                "address": build_address(props),
                "phone": clean_text(props.get("phone") or props.get("contact:phone")),
                "opening_hours": clean_text(props.get("opening_hours")),
                "website": clean_text(
                    props.get("website") or props.get("contact:website")
                ),
                "check_date": clean_text(props.get("check_date")),
                "osm_id": clean_text(props.get("@id")),
            }
        )

    return items


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    to_rad = math.radians
    dlat = to_rad(lat2 - lat1)
    dlng = to_rad(lng2 - lng1)
    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(to_rad(lat1)) * math.cos(to_rad(lat2)) * math.sin(dlng / 2) ** 2
    )
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return 6371.0 * c


def clamp_radius_km(value: float) -> float:
    return max(MIN_RADIUS_KM, min(MAX_RADIUS_KM, value))


def get_area_candidates(area: str) -> list[dict[str, Any]]:
    return [r for r in restaurants if r["area"] == area]


def get_radius_candidates(
    center_lat: float, center_lng: float, radius_km: float
) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    for restaurant in restaurants:
        distance_km = haversine_km(
            center_lat,
            center_lng,
            float(restaurant["lat"]),
            float(restaurant["lng"]),
        )
        if distance_km <= radius_km:
            item = dict(restaurant)
            item["distance_km"] = round(distance_km, 4)
            candidates.append(item)
    return candidates


restaurants = load_restaurants()
imputed_area_count = fill_missing_area_with_knn(restaurants)
area_counts = Counter(r["area"] for r in restaurants)
areas = sorted(area_counts.keys())
default_area = DEFAULT_AREA if DEFAULT_AREA in area_counts else (areas[0] if areas else "")

if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")


@app.get("/", include_in_schema=False)
def home() -> FileResponse:
    index_file = FRONTEND_DIR / "index.html"
    if not index_file.exists():
        raise HTTPException(status_code=500, detail="找不到 frontend/index.html")
    return FileResponse(index_file)


@app.get("/api/meta")
def api_meta() -> dict[str, Any]:
    return {
        "total_restaurants": len(restaurants),
        "imputed_area_count": imputed_area_count,
        "default_area": default_area,
        "default_center": DEFAULT_CENTER,
        "default_zoom": DEFAULT_ZOOM,
        "min_radius_km": MIN_RADIUS_KM,
        "default_radius_km": DEFAULT_RADIUS_KM,
        "max_radius_km": MAX_RADIUS_KM,
        "areas": [{"name": area, "count": area_counts[area]} for area in areas],
    }


@app.get("/api/restaurants")
def api_restaurants(
    area: str | None = None,
    limit: int = Query(default=200, ge=1, le=5000),
) -> dict[str, Any]:
    filtered = restaurants if not area else [r for r in restaurants if r["area"] == area]
    return {
        "count": len(filtered),
        "items": filtered[:limit],
    }


@app.post("/api/draw")
def api_draw(payload: DrawRequest) -> dict[str, Any]:
    if payload.mode == "area":
        area = clean_text(payload.area)
        if not area:
            raise HTTPException(status_code=400, detail="area 模式需要提供 area")

        candidates = get_area_candidates(area)
        if not candidates:
            raise HTTPException(status_code=404, detail="此區域沒有可抽取餐廳")

        winner = dict(random.choice(candidates))
        return {
            "mode": "area",
            "candidate_count": len(candidates),
            "winner": winner,
        }

    if payload.center_lat is None or payload.center_lng is None:
        raise HTTPException(status_code=400, detail="map 模式需要提供中心點座標")

    radius_km = clamp_radius_km(float(payload.radius_km or DEFAULT_RADIUS_KM))
    candidates = get_radius_candidates(
        float(payload.center_lat),
        float(payload.center_lng),
        radius_km,
    )
    if not candidates:
        raise HTTPException(status_code=404, detail="此範圍內沒有可抽取餐廳")

    winner = dict(random.choice(candidates))
    return {
        "mode": "map",
        "radius_km": radius_km,
        "center": {"lat": float(payload.center_lat), "lng": float(payload.center_lng)},
        "candidate_count": len(candidates),
        "winner": winner,
    }


@app.get("/api/health")
def api_health() -> dict[str, Any]:
    return {
        "status": "ok",
        "data_file": str(DATA_FILE),
        "frontend_exists": FRONTEND_DIR.exists(),
    }
