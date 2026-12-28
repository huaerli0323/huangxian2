"""航线规划工具注册表：几何生成、安全校验、气象/设备查询、平台写入与本地降级。"""
from __future__ import annotations

import json
import math
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

import requests

import db
import platform_client
import settings

MAX_ALTITUDE = 120.0
MAX_RADIUS = 1000.0
DEFAULT_CENTER = {"lng": 116.4074, "lat": 39.9042}

# 示例数据仅在未配置低空平台，或平台接口失败时使用。
DEMO_NO_FLY_ZONES = [(116.4000, 39.9042, 120.0)]
DEMO_DEVICES = [
    {"id": "DJI-Dock-01", "name": "1号机场", "status": "在线", "battery": 92, "lng": 116.4074, "lat": 39.9042},
    {"id": "DJI-Dock-02", "name": "2号机场", "status": "在线", "battery": 78, "lng": 116.4090, "lat": 39.9030},
]
DEMO_WEATHER = {
    "wind_speed": 4.2,
    "wind_gusts": 6.0,
    "weather": "晴",
    "temp": 22,
    "humidity": 46,
    "safe": True,
    "source": "示例数据（实时气象不可用）",
}

# 语音/自然语言里常见城市，演示模式可直接识别；真实模型也可把 city 传给工具。
CITY_COORDS = {
    "北京": (39.9042, 116.4074), "上海": (31.2304, 121.4737), "广州": (23.1291, 113.2644),
    "深圳": (22.5431, 114.0579), "杭州": (30.2741, 120.1551), "成都": (30.5728, 104.0668),
    "重庆": (29.5630, 106.5516), "武汉": (30.5928, 114.3055), "西安": (34.3416, 108.9398),
    "南京": (32.0603, 118.7969), "苏州": (31.2989, 120.5853), "天津": (39.3434, 117.3616),
    "长沙": (28.2282, 112.9388), "郑州": (34.7466, 113.6254), "济南": (36.6512, 117.1201),
    "青岛": (36.0671, 120.3826), "合肥": (31.8206, 117.2272), "福州": (26.0745, 119.2965),
    "厦门": (24.4798, 118.0894), "昆明": (25.0389, 102.7183), "贵阳": (26.6470, 106.6302),
    "南宁": (22.8170, 108.3665), "海口": (20.0440, 110.1999), "三亚": (18.2528, 109.5119),
    "兰州": (36.0611, 103.8343), "西宁": (36.6171, 101.7782), "银川": (38.4872, 106.2309),
    "太原": (37.8706, 112.5489), "石家庄": (38.0428, 114.5149), "哈尔滨": (45.8038, 126.5350),
    "长春": (43.8171, 125.3235), "沈阳": (41.8057, 123.4315), "大连": (38.9140, 121.6147),
    "宁波": (29.8683, 121.5440), "无锡": (31.4912, 120.3119), "珠海": (22.2710, 113.5767),
    "桂林": (25.2736, 110.2900), "洛阳": (34.6197, 112.4540), "拉萨": (29.6525, 91.1721),
    "绵阳": (31.4678, 104.6790), "宜宾": (28.7516, 104.6434), "乐山": (29.5522, 103.7656),
    "香港": (22.3193, 114.1694), "澳门": (22.1987, 113.5439), "台北": (25.0330, 121.5654),
    # 常见景区 / 地标，演示模式可直接识别
    "青城山": (30.9000, 103.5700), "都江堰": (31.0004, 103.6208),
    "峨眉山": (29.5517, 103.3333), "九寨沟": (33.2600, 103.9200),
    "黄龙": (32.7500, 103.9000), "四姑娘山": (31.1000, 102.9000),
    "武夷山": (27.7500, 117.7000), "黄山": (30.1333, 118.1667),
    "泰山": (36.2560, 117.1010), "华山": (34.4777, 110.0888),
    "西湖": (30.2430, 120.1490), "故宫": (39.9163, 116.3972),
    "天安门": (39.9087, 116.3975), "外滩": (31.2397, 121.4900),
}

SHAPE_LABEL = {"circle": "圆形", "rect": "矩形", "line": "直线"}
TOOL_LABELS = {
    "plan_route": "规划航线",
    "check_no_fly_zone": "查询禁飞区",
    "get_weather": "查询气象",
    "list_devices": "查询设备",
    "save_route": "保存航线",
}

WMO_DESC = {
    0: "晴", 1: "基本晴", 2: "多云", 3: "阴", 45: "雾", 48: "冻雾",
    51: "毛毛雨", 53: "小雨", 55: "中雨", 56: "冻雨", 57: "强冻雨",
    61: "小雨", 63: "中雨", 65: "大雨", 66: "冻雨", 67: "强冻雨",
    71: "小雪", 73: "中雪", 75: "大雪", 77: "雪粒", 80: "阵雨", 81: "强阵雨",
    82: "暴雨", 85: "阵雪", 86: "强阵雪", 95: "雷阵雨", 96: "雷阵雨伴冰雹", 99: "强雷暴伴冰雹",
}
UNSAFE_CODES = {65, 67, 75, 77, 82, 86, 95, 96, 99}

_WEATHER_CACHE: dict[tuple, tuple[float, dict]] = {}
_WEATHER_LOCK = threading.Lock()


class ToolError(RuntimeError):
    pass


@dataclass
class RunContext:
    """一次对话/Agent 运行的上下文，避免并发请求共用全局 LAST_ROUTE。"""

    last_route: dict | None = None
    last_route_id: str | None = None
    last_route_saved: bool = False
    zones: dict | None = None
    logs: list = field(default_factory=list)


# ============ 基础工具 ============
def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _num(value: Any, default: float, *, low: float | None = None, high: float | None = None) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = float(default)
    if not math.isfinite(number):
        number = float(default)
    if low is not None:
        number = max(low, number)
    if high is not None:
        number = min(high, number)
    return number


def _int(value: Any, default: int, *, low: int, high: int) -> int:
    try:
        number = int(round(float(value)))
    except (TypeError, ValueError):
        number = int(default)
    return max(low, min(high, number))


def _number_or_none(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _city_center(name: str) -> dict | None:
    name = (name or "").strip()
    if not name:
        return None
    if name in CITY_COORDS:
        lat, lng = CITY_COORDS[name]
        return {"lng": lng, "lat": lat}
    for city, (lat, lng) in sorted(CITY_COORDS.items(), key=lambda item: len(item[0]), reverse=True):
        if city in name:
            return {"lng": lng, "lat": lat}
    return None


def resolve_center(args: dict) -> dict:
    center = args.get("center")
    if isinstance(center, dict):
        lng, lat = _number_or_none(center.get("lng")), _number_or_none(center.get("lat"))
        if lng is not None and lat is not None:
            return {"lng": round(lng, 7), "lat": round(lat, 7)}
    by_city = _city_center(str(args.get("city") or ""))
    if by_city:
        return by_city
    return dict(DEFAULT_CENTER)


def resolve_end(args: dict, center: dict) -> dict:
    end = args.get("end")
    if isinstance(end, dict):
        lng, lat = _number_or_none(end.get("lng")), _number_or_none(end.get("lat"))
        if lng is not None and lat is not None:
            return {"lng": round(lng, 7), "lat": round(lat, 7)}
    by_city = _city_center(str(args.get("end_city") or ""))
    if by_city:
        return by_city
    return {"lng": round(center["lng"] + 0.002, 7), "lat": center["lat"]}


def offset_meters(lng: float, lat: float, dx: float, dy: float) -> tuple[float, float]:
    d_lat = dy / 111320.0
    d_lng = dx / (111320.0 * math.cos(math.radians(lat)))
    return round(lng + d_lng, 7), round(lat + d_lat, 7)


def haversine_m(lng1: float, lat1: float, lng2: float, lat2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def _normalize_shape(value: Any) -> str:
    text = str(value or "").strip().lower()
    if text in ("rect", "rectangle", "矩形", "方形", "方框"):
        return "rect"
    if text in ("line", "直线", "航段", "往返"):
        return "line"
    return "circle"


def _shape_n(value: Any, default: int, shape: str) -> int:
    low = 2 if shape == "line" else 3
    return _int(value, default, low=low, high=80)


def _altitude(args: dict) -> float:
    return _num(args.get("altitude"), 60.0, low=1.0, high=2000.0)


def _speed(args: dict) -> float:
    return _num(args.get("speed"), 5.0, low=0.5, high=30.0)


def build_waypoints(p: dict) -> list[dict]:
    shape = _normalize_shape(p.get("shape"))
    center = resolve_center(p)
    lng, lat = center["lng"], center["lat"]
    alt, speed = _altitude(p), _speed(p)
    heading = _num(p.get("heading"), 0.0, low=-360.0, high=360.0)
    n = _shape_n(p.get("waypoint_count"), 8, shape)
    points: list[tuple[float, float]] = []

    if shape == "circle":
        radius = _num(p.get("radius"), 200.0, low=1.0, high=100000.0)
        for i in range(n):
            angle = 2 * math.pi * i / n
            points.append(offset_meters(lng, lat, radius * math.cos(angle), radius * math.sin(angle)))
    elif shape == "rect":
        width = _num(p.get("width"), 200.0, low=1.0, high=100000.0)
        height = _num(p.get("height"), 300.0, low=1.0, high=100000.0)
        w, h = width / 2, height / 2
        corners = [(-w, -h), (w, -h), (w, h), (-w, h)]
        points = [offset_meters(lng, lat, dx, dy) for dx, dy in corners]
        points.append(points[0])
    else:
        end = resolve_end(p, center)
        for i in range(n):
            t = i / (n - 1)
            points.append(
                (
                    round(lng + (end["lng"] - lng) * t, 7),
                    round(lat + (end["lat"] - lat) * t, 7),
                )
            )
    return [{"lng": x, "lat": y, "alt": alt, "heading": heading, "speed": speed} for x, y in points]


def _is_closed(shape: str) -> bool:
    return shape in ("circle", "rect")


def _path_distance(waypoints: list[dict], closed: bool) -> float:
    total = 0.0
    count = len(waypoints)
    for i in range(count - 1):
        a, b = waypoints[i], waypoints[i + 1]
        total += haversine_m(a["lng"], a["lat"], b["lng"], b["lat"])
    if closed and count > 2:
        a, b = waypoints[-1], waypoints[0]
        total += haversine_m(a["lng"], a["lat"], b["lng"], b["lat"])
    return total


def _segment_points(a: dict, b: dict, step_m: float = 15.0) -> list[tuple[float, float]]:
    dist = haversine_m(a["lng"], a["lat"], b["lng"], b["lat"])
    count = max(1, int(math.ceil(dist / step_m)))
    return [
        (a["lng"] + (b["lng"] - a["lng"]) * i / count, a["lat"] + (b["lat"] - a["lat"]) * i / count)
        for i in range(1, count)
    ]


def _distance_to_zone(lng: float, lat: float, zone: dict) -> float:
    return haversine_m(lng, lat, zone["lng"], zone["lat"])


def _validate(waypoints: list[dict], shape: str, effective_radius: float, radius_requested: float, zones: list[dict]) -> tuple[list[str], list[dict]]:
    issues: list[str] = []
    violations: list[dict] = []
    alt = waypoints[0]["alt"] if waypoints else 0.0

    if alt > MAX_ALTITUDE:
        issues.append(f"飞行高度 {alt:g}m 超过合规上限 {MAX_ALTITUDE:g}m")
        violations.append({"type": "altitude", "value": alt, "limit": MAX_ALTITUDE})
    if shape == "circle" and radius_requested > MAX_RADIUS:
        issues.append(f"圆形航线半径 {radius_requested:g}m 超过上限 {MAX_RADIUS:g}m")
        violations.append({"type": "radius", "value": radius_requested, "limit": MAX_RADIUS})

    for zi, zone in enumerate(zones):
        inside: list[int] = []
        nearest = float("inf")
        for wi, wp in enumerate(waypoints):
            dist = _distance_to_zone(wp["lng"], wp["lat"], zone)
            nearest = min(nearest, dist)
            if dist < zone["radius_m"]:
                inside.append(wi)
        if inside:
            indexes = "、".join(str(i + 1) for i in inside[:5])
            more = " 等" if len(inside) > 5 else ""
            depth = max(0.0, zone["radius_m"] - nearest)
            issues.append(
                f"航点 {indexes}{more} 落入禁飞区 {zi + 1}（最近航点深入区内约 {depth:.0f}m）"
            )
            violations.append(
                {
                    "type": "no_fly",
                    "zone_index": zi,
                    "zone": dict(zone),
                    "kind": "waypoint",
                    "waypoint_indexes": inside,
                    "nearest_m": round(nearest, 1),
                }
            )
            continue

        # 航点都在区外，但航段可能横穿禁飞区
        segments = [(i, i + 1) for i in range(len(waypoints) - 1)]
        if _is_closed(shape) and len(waypoints) > 2:
            segments.append((len(waypoints) - 1, 0))
        hit_segments: list[int] = []
        for ai, bi in segments:
            for lng, lat in _segment_points(waypoints[ai], waypoints[bi]):
                if _distance_to_zone(lng, lat, zone) < zone["radius_m"]:
                    hit_segments.append(ai + 1)
                    break
        if hit_segments:
            seg_text = "、".join(str(i) for i in hit_segments[:5])
            issues.append(f"航段 {seg_text} 穿过禁飞区 {zi + 1}")
            violations.append(
                {
                    "type": "no_fly",
                    "zone_index": zi,
                    "zone": dict(zone),
                    "kind": "segment",
                    "segment_indexes": hit_segments,
                }
            )
    return issues, violations


def geometry_route(args: dict, zones: list[dict]) -> dict:
    """只做几何与安全计算，不落库、不调用平台，可用于预览。"""
    if not isinstance(args, dict):
        args = {}
    shape = _normalize_shape(args.get("shape"))
    center = resolve_center(args)
    waypoints = build_waypoints(args)
    closed = _is_closed(shape)
    distance = _path_distance(waypoints, closed)
    speed = _speed(args)
    effective_radius = max(
        (haversine_m(center["lng"], center["lat"], wp["lng"], wp["lat"]) for wp in waypoints),
        default=0.0,
    )
    radius_requested = _num(args.get("radius"), 200.0, low=1.0, high=100000.0)
    issues, violations = _validate(waypoints, shape, effective_radius, radius_requested, zones)

    params = {
        "route_name": str(args.get("route_name") or "").strip() or "Agent 规划航线",
        "shape": shape,
        "center": center,
        "radius": round(radius_requested, 2),
        "width": round(_num(args.get("width"), 200.0, low=1.0, high=100000.0), 2),
        "height": round(_num(args.get("height"), 300.0, low=1.0, high=100000.0), 2),
        "altitude": _altitude(args),
        "speed": speed,
        "waypoint_count": _shape_n(args.get("waypoint_count"), 8, shape),
        "heading": _num(args.get("heading"), 0.0, low=-360.0, high=360.0),
    }
    if shape == "line":
        params["end"] = resolve_end(args, center)

    route = {
        "route_name": params["route_name"],
        "shape": shape,
        "shape_label": SHAPE_LABEL[shape],
        "center": center,
        "parameters": params,
        "waypoints": waypoints,
        "safety_passed": len(issues) == 0,
        "issues": issues,
        "violations": violations,
        "zones_checked": [{**zone, "index": i + 1} for i, zone in enumerate(zones)],
        "stats": {
            "waypoint_count": len(waypoints),
            "distance_m": round(distance, 1),
            "duration_s": round(distance / speed, 1) if speed > 0 else None,
            "max_radius_m": round(effective_radius, 1),
            "altitude_m": params["altitude"],
            "speed_mps": speed,
        },
    }
    return route


# ============ 外部数据适配（带降级） ============
def fetch_devices() -> dict:
    client = platform_client.get_client()
    if client:
        payload = client.get_json("/api/device/online")
        rows = platform_client._extract_list(payload) if payload is not None else []
        devices = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            devices.append(
                {
                    "id": str(row.get("deviceSn") or row.get("sn") or row.get("id") or ""),
                    "name": str(row.get("deviceName") or row.get("name") or row.get("sn") or "设备"),
                    "status": str(row.get("status") or "在线"),
                    "battery": row.get("battery") if row.get("battery") is not None else row.get("batteryLevel", "未知"),
                    "lng": row.get("longitude") if row.get("longitude") is not None else row.get("lng"),
                    "lat": row.get("latitude") if row.get("latitude") is not None else row.get("lat"),
                }
            )
        if devices:
            return {"devices": devices, "count": len(devices), "source": "低空平台 /api/device/online"}
    return {"devices": [dict(item) for item in DEMO_DEVICES], "count": len(DEMO_DEVICES), "source": "示例数据"}


def fetch_no_fly_zones(ctx: RunContext | None = None) -> dict:
    if ctx and ctx.zones is not None:
        return ctx.zones
    client = platform_client.get_client()
    zones: list[dict] = []
    source = "示例数据"
    if client:
        payload = client.get_json("/api/areas")
        rows = platform_client._extract_list(payload) if payload is not None else []
        for row in rows:
            if not isinstance(row, dict):
                continue
            lng = _number_or_none(row.get("longitude") if row.get("longitude") is not None else row.get("lng"))
            lat = _number_or_none(row.get("latitude") if row.get("latitude") is not None else row.get("lat"))
            if lng is None or lat is None:
                continue
            radius = _number_or_none(
                row.get("radius") if row.get("radius") is not None else row.get("radiusM")
            ) or 150.0
            zones.append({"lng": round(lng, 7), "lat": round(lat, 7), "radius_m": round(max(10.0, radius), 1)})
        if zones:
            source = "低空平台 /api/areas"
    if not zones:
        zones = [
            {"lng": z[0], "lat": z[1], "radius_m": z[2]}
            for z in DEMO_NO_FLY_ZONES
        ]
    result = {
        "no_fly_zones": [{**zone, "index": i + 1} for i, zone in enumerate(zones)],
        "count": len(zones),
        "source": source,
    }
    if ctx is not None:
        ctx.zones = result
    return result


def _weather_safety(wind: float, gust: float, code: int, temp: float) -> bool:
    return wind <= 10.8 and gust <= 13.8 and code not in UNSAFE_CODES and temp > -10


def fetch_weather(center: dict | None = None) -> dict:
    """优先查 Open-Meteo 实时气象；网络不可用时退回示例数据。"""
    center = center or DEFAULT_CENTER
    key = (round(center["lat"], 3), round(center["lng"], 3))
    now = time.time()
    with _WEATHER_LOCK:
        cached = _WEATHER_CACHE.get(key)
        if cached and now - cached[0] < 300:
            return dict(cached[1])

    fallback = {**DEMO_WEATHER, "center": center}
    try:
        resp = requests.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": center["lat"],
                "longitude": center["lng"],
                "current": "temperature_2m,relative_humidity_2m,apparent_temperature,weather_code,wind_speed_10m,wind_gusts_10m",
                "wind_speed_unit": "ms",
                "timezone": "auto",
            },
            timeout=4.5,
        )
        resp.raise_for_status()
        current = resp.json().get("current") or {}
        code = int(current.get("weather_code") or 0)
        wind = round(float(current.get("wind_speed_10m") or 0.0), 1)
        gust = round(float(current.get("wind_gusts_10m") or wind), 1)
        temp = round(float(current.get("temperature_2m") or 0.0), 1)
        result = {
            "center": center,
            "temperature": temp,
            "temp": temp,
            "apparent_temperature": round(float(current.get("apparent_temperature") or temp), 1),
            "humidity": int(round(float(current.get("relative_humidity_2m") or 0))),
            "wind_speed": wind,
            "wind_gusts": gust,
            "weather_code": code,
            "weather": WMO_DESC.get(code, f"天气代码 {code}"),
            "safe": _weather_safety(wind, gust, code, temp),
            "observed_at": str(current.get("time") or ""),
            "source": "Open-Meteo 实时气象",
        }
        with _WEATHER_LOCK:
            _WEATHER_CACHE[key] = (now, dict(result))
        return result
    except Exception as exc:  # 外部气象服务失败不影响规划
        print(f"[气象] Open-Meteo 查询失败，降级示例数据：{exc}", flush=True)
        return fallback


# ============ 工具实现 ============
def _handler_plan_route(args: dict, ctx: RunContext) -> dict:
    zones_payload = fetch_no_fly_zones(ctx)
    route = geometry_route(args, zones_payload["no_fly_zones"])
    route["zones_source"] = zones_payload["source"]
    route["created_at"] = now_iso()
    route["route_id"] = None
    if route["safety_passed"]:
        route["route_id"] = uuid.uuid4().hex[:10]
        db.add_route(route, args)
        ctx.last_route = route
        ctx.last_route_id = route["route_id"]
        ctx.last_route_saved = False
    return route


def _handler_check_no_fly_zone(args: dict, ctx: RunContext) -> dict:
    return fetch_no_fly_zones(ctx)


def _handler_get_weather(args: dict, ctx: RunContext) -> dict:
    center = resolve_center(args)
    return fetch_weather(center)


def _handler_list_devices(args: dict, ctx: RunContext) -> dict:
    return fetch_devices()


def _handler_save_route(args: dict, ctx: RunContext) -> dict:
    route = ctx.last_route
    route_id = ctx.last_route_id
    if not route or not route_id:
        latest = db.latest_route()
        if latest:
            route, route_id = latest["route"], latest["id"]
    if not route or not route_id:
        return {"ok": False, "message": "还没有可保存的航线，请先规划一条航线"}
    if not route.get("safety_passed"):
        return {"ok": False, "message": "安全校验未通过，拒绝保存"}
    result = save_route_by_id(route_id)
    ctx.last_route_saved = bool(result.get("ok"))
    return result


HANDLERS: dict[str, Callable[[dict, RunContext], dict]] = {
    "plan_route": _handler_plan_route,
    "check_no_fly_zone": _handler_check_no_fly_zone,
    "get_weather": _handler_get_weather,
    "list_devices": _handler_list_devices,
    "save_route": _handler_save_route,
}


def execute(name: str, args: Any, ctx: RunContext | None = None) -> dict:
    """执行工具并统一异常为 {"error": ...}，Agent 负责计时与日志。"""
    ctx = ctx or RunContext()
    handler = HANDLERS.get(name)
    if not handler:
        return {"error": f"未知工具 {name}"}
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return {"error": f"工具 {name} 的参数必须是 JSON 对象"}
    try:
        result = handler(args, ctx)
        return result if isinstance(result, dict) else {"result": result}
    except Exception as exc:
        print(f"[工具 {name}] 执行失败：{exc}", flush=True)
        return {"error": str(exc)}


def save_route_by_id(route_id: str, force: bool = False) -> dict:
    """保存指定航线：配置了低空平台则 POST /api/routes，并始终写一份本地 JSON 备份。"""
    record = db.get_route(route_id)
    if not record:
        return {"ok": False, "message": "航线不存在或已被删除"}
    route = record["route"]
    if not route.get("safety_passed"):
        return {"ok": False, "message": "安全校验未通过，拒绝保存", "route_id": route_id}

    platform_configured = platform_client.is_configured()
    previous = record.get("save_result") or {}
    if record.get("saved") and not force:
        # 已经写入平台就直接返回；此前只保存到本地、现在补配了平台则继续尝试写入平台
        if previous.get("target") == "platform" or not platform_configured:
            return {**previous, "ok": True, "already_saved": True, "message": previous.get("message", "航线已保存")}

    wps = route.get("waypoints") or []
    if not wps:
        return {"ok": False, "message": "没有可保存的航点", "route_id": route_id}
    body = {
        "routeName": route.get("route_name", "Agent 航线"),
        "routeType": "waypoint",
        "waypoints": json.dumps(wps, ensure_ascii=False),
        "waypointCount": len(wps),
        "globalHeight": wps[0]["alt"],
        "autoFlightSpeed": wps[0]["speed"],
        "finishAction": "HOVER",
    }

    # 本地备份（平台写入失败时它就是最终保存位置）
    local_path = db.ROUTES_DIR / f"{route_id}.json"
    try:
        db.ROUTES_DIR.mkdir(parents=True, exist_ok=True)
        local_path.write_text(json.dumps(route, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as exc:
        print(f"[保存] 本地备份失败：{exc}", flush=True)

    result: dict
    if platform_configured:
        client = platform_client.get_client()
        try:
            response = client.post_json("/api/routes", body) if client else {}
            detail = json.dumps(response, ensure_ascii=False)[:240]
            result = {
                "ok": True,
                "message": "航线已写入低空平台 /api/routes，并已生成本地备份",
                "detail": detail,
                "target": "platform",
                "route_id": route_id,
            }
        except Exception as exc:
            print(f"[平台接口] POST /api/routes 失败，降级本地：{exc}", flush=True)
            result = {
                "ok": True,
                "message": "低空平台写入失败，已降级保存到本地 backups（data/routes）",
                "detail": str(exc)[:240],
                "target": "local",
                "route_id": route_id,
            }
    else:
        result = {
            "ok": True,
            "message": "已保存到本地 data/routes（未配置低空平台地址）",
            "target": "local",
            "route_id": route_id,
        }
    db.mark_route_saved(route_id, result)
    return result


def preview_route(args: dict) -> dict:
    zones = [{"lng": z[0], "lat": z[1], "radius_m": z[2]} for z in DEMO_NO_FLY_ZONES]
    route = geometry_route(args, zones)
    route["zones_source"] = "示例数据（实时预览）"
    return route


TOOL_SPECS: list[dict] = [
    {
        "name": "plan_route",
        "description": (
            "根据参数生成精确航点，并检查高度、半径以及是否碰撞/穿越禁飞区。"
            "用户没给坐标和城市时使用默认中心（北京 116.4074, 39.9042）。"
            "如果返回 safety_passed=false，应根据 violations 调整参数后重新调用。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "route_name": {"type": "string", "description": "航线名称，如「园区巡检航线」"},
                "city": {"type": "string", "description": "中文城市名，会映射到内置坐标；如北京、上海、成都"},
                "center": {
                    "type": "object",
                    "description": "中心点经纬度，优先于 city",
                    "properties": {"lng": {"type": "number"}, "lat": {"type": "number"}},
                },
                "shape": {"type": "string", "enum": ["circle", "rect", "line"], "description": "航线形状：圆形/矩形/直线"},
                "radius": {"type": "number", "description": "圆形半径（米），默认 200，最大 1000"},
                "width": {"type": "number", "description": "矩形宽度（米），默认 200"},
                "height": {"type": "number", "description": "矩形长度（米），默认 300"},
                "altitude": {"type": "number", "description": "飞行高度（米），默认 60，最大 120"},
                "speed": {"type": "number", "description": "飞行速度（米/秒），默认 5"},
                "waypoint_count": {"type": "integer", "description": "航点数量（圆形/直线），默认 8"},
                "heading": {"type": "number", "description": "航向角（度），默认 0"},
                "end_city": {"type": "string", "description": "直线航线终点城市名，如上海"},
                "end": {
                    "type": "object",
                    "description": "直线航线终点经纬度，优先于 end_city；不传则默认在中心点向东约 180 米",
                    "properties": {"lng": {"type": "number"}, "lat": {"type": "number"}},
                },
            },
        },
    },
    {
        "name": "check_no_fly_zone",
        "description": "查询禁飞区 / 限制区列表及其中心坐标、半径。规划前应先调用。",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "get_weather",
        "description": "查询指定城市或坐标的实时气象与是否适航（风速、阵风、温度、湿度、天气）。",
        "parameters": {
            "type": "object",
            "properties": {
                "city": {"type": "string", "description": "城市名，如北京、成都"},
                "center": {
                    "type": "object",
                    "properties": {"lng": {"type": "number"}, "lat": {"type": "number"}},
                },
            },
        },
    },
    {
        "name": "list_devices",
        "description": "查询在线无人机 / 机场设备、状态与电量。",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "save_route",
        "description": "把最近一次规划且安全校验通过的航线保存到低空平台（未配置平台则保存到本地）。",
        "parameters": {"type": "object", "properties": {}},
    },
]


def tools_schema() -> list[dict]:
    return [{"type": "function", "function": spec} for spec in TOOL_SPECS]


def tool_names() -> list[str]:
    return [spec["name"] for spec in TOOL_SPECS]
