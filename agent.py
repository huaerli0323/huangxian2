"""Agent 主循环：OpenAI 兼容 Function Calling + 无 Key 演示模式 + prompt 降级。"""
from __future__ import annotations

import copy
import json
import math
import re
import time

from openai import (
    APIConnectionError,
    APIStatusError,
    AuthenticationError,
    BadRequestError,
    NotFoundError,
    OpenAI,
    PermissionDeniedError,
    RateLimitError,
)

import settings
import tools

SYSTEM_PROMPT = """你是「云翼 SkyRoute」无人机航线规划 Agent，用中文为用户规划安全、合规的航线。

工作流程：
1. 用户要规划或调整航线时，先调用 check_no_fly_zone 和 get_weather 了解禁飞区与气象，再调用 plan_route。
2. 形状映射：绕一圈/环绕/圆形 → circle；矩形/方形 → rect；直线/从A到B → line（起点用 center 或 city，终点用 end_city 或 end）。
3. 如果 plan_route 返回 safety_passed=false，必须根据 violations 调整参数后重新规划，最多重试 3 次：
   - altitude 超限 → 降低到 110 米以内；radius 超限 → 缩小到 900 米以内；
   - no_fly → 根据 zone 的位置把 center 往远离禁飞区的方向平移，直线航线同时平移 end。
4. 只有 safety_passed=true 后才调用 save_route。用户明确说「只规划、不保存」时不要调用 save_route。
5. 全部完成后，用清晰的 Markdown 中文总结：航线参数、航点数、航程、安全校验、避让调整过程、保存结果。只引用工具真实返回的数据，不要编造。

其他规则：
- 用户没给坐标或城市时，使用默认中心 center={"lng":116.4074,"lat":39.9042}。
- 用户提到中文城市名时，把城市名传给 city / end_city，不要自己猜测经纬度。
- 只问天气、禁飞区或设备时，只调用对应工具，不要规划航线。
- 用户说「保存刚才的航线」时，直接调用 save_route。
- 不要输出 <think> 标签或原始 JSON 工具调用。"""

DISPATCH_PROMPT = SYSTEM_PROMPT + """

当前模型不支持原生 tools，请改用 JSON 决策。每一步只输出一个严格 JSON 对象，不要输出 Markdown 代码块或额外文字：
- 调用工具：{"tool":"工具名","args":{...},"reason":"简短中文原因"}
- 回答用户：{"tool":"answer","answer":"完整中文回答（可用 Markdown）"}

可用工具：
- plan_route(args)：生成航点并校验，参数 route_name, city, center{lng,lat}, shape(circle/rect/line), radius, width, height, altitude, speed, waypoint_count, heading, end_city, end{lng,lat}
- check_no_fly_zone({})
- get_weather({"city":"北京"}) 或 get_weather({})
- list_devices({})
- save_route({})"""


# ============ 客户端与错误 ============
def _make_client(cfg: dict) -> OpenAI:
    api_key = cfg.get("api_key") or ("local" if settings.is_local_url(cfg.get("base_url", "")) else "not-configured")
    return OpenAI(
        api_key=api_key,
        base_url=cfg.get("base_url") or None,
        timeout=120.0,
        max_retries=1,
    )


def _friendly_error(exc: Exception) -> str:
    if isinstance(exc, AuthenticationError):
        return "API Key 无效或已过期，请在「模型设置」中检查密钥。"
    if isinstance(exc, PermissionDeniedError):
        return "当前账号没有调用该模型的权限，请检查模型名或账号权限。"
    if isinstance(exc, NotFoundError):
        return "模型或接口不存在，请检查模型名与 Base URL（通常以 /v1 结尾）。"
    if isinstance(exc, RateLimitError):
        return "模型服务限流或账户额度不足，请稍后重试或检查余额。"
    if isinstance(exc, APIConnectionError):
        return "无法连接模型服务，请检查 Base URL、网络或本地模型是否已启动。"
    if isinstance(exc, BadRequestError):
        text = str(exc)
        if "context" in text.lower() and "length" in text.lower():
            return "对话上下文过长，请新建对话或缩短描述后重试。"
        return "模型服务拒绝了本次请求，请检查模型名、参数或是否支持工具调用。"
    if isinstance(exc, APIStatusError):
        return f"模型服务返回错误（HTTP {exc.status_code}），请稍后重试。"
    return f"模型调用失败：{type(exc).__name__}: {str(exc)[:220]}"


def _looks_like_tools_unsupported(exc: BadRequestError) -> bool:
    text = str(exc).lower()
    return any(word in text for word in ("tool", "function", "tool_choice"))


def test_llm(override: dict | None = None) -> dict:
    """测试模型连接（不落库、不保存 draft）。"""
    cfg = settings.effective_llm(override)
    if not settings.is_llm_ready(cfg):
        return {"ok": False, "message": "请先填写 API Key（Ollama 本地模型可留空）以及 Base URL、模型名"}
    t0 = time.time()
    try:
        client = _make_client(cfg)
        resp = client.chat.completions.create(
            model=cfg["model"],
            messages=[{"role": "user", "content": "请只回复：连接成功"}],
            max_tokens=32,
            temperature=0,
        )
        content = (resp.choices[0].message.content or "").strip()
        return {
            "ok": True,
            "message": f"连接成功：{content[:60] or '模型已响应'}",
            "model": cfg["model"],
            "latency_ms": round((time.time() - t0) * 1000),
        }
    except Exception as exc:
        return {
            "ok": False,
            "message": _friendly_error(exc),
            "model": cfg.get("model"),
            "latency_ms": round((time.time() - t0) * 1000),
        }


def current_status() -> dict:
    cfg = settings.get_settings()["llm"]
    ready = settings.is_llm_ready(cfg)
    return {
        "mode": "llm" if ready else "demo",
        "model": cfg.get("model") if ready else None,
        "provider": cfg.get("provider"),
    }


# ============ 工具调用 ============
def _call_tool(name: str, arguments: dict, ctx: tools.RunContext, step: int) -> dict:
    t0 = time.time()
    try:
        result = tools.execute(name, arguments, ctx)
        ok = not (isinstance(result, dict) and (result.get("ok") is False or "error" in result))
    except Exception as exc:  # execute 本身会兜底，这里再保险一层
        result, ok = {"error": str(exc)}, False
    log = {
        "step": step,
        "tool": name,
        "label": tools.TOOL_LABELS.get(name, name),
        "arguments": arguments,
        "result": result,
        "ok": ok,
        "elapsed_ms": round((time.time() - t0) * 1000),
    }
    ctx.logs.append(log)
    return log


def _latest_route(logs: list[dict]) -> dict | None:
    for log in reversed(logs or []):
        if log.get("tool") == "plan_route" and isinstance(log.get("result"), dict) and log["result"].get("waypoints"):
            return log["result"]
    return None


def _history_messages(history: list | None) -> list[dict]:
    out = []
    for item in (history or [])[-10:]:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        content = item.get("content")
        if role in ("user", "assistant") and isinstance(content, str) and content.strip():
            out.append({"role": role, "content": content})
    return out


def _with_route(result: dict, ctx: tools.RunContext) -> dict:
    result.setdefault("logs", ctx.logs)
    result["route"] = _latest_route(ctx.logs)
    return result


# ============ LLM：原生 Function Calling ============
def _run_native(question: str, history: list | None, cfg: dict, ctx: tools.RunContext) -> dict:
    client = _make_client(cfg)
    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    messages.extend(_history_messages(history))
    messages.append({"role": "user", "content": question})
    step = 1

    for _round in range(8):
        resp = client.chat.completions.create(
            model=cfg["model"],
            messages=messages,
            tools=tools.tools_schema(),
            tool_choice="auto",
            temperature=cfg.get("temperature", 0.2),
        )
        msg = resp.choices[0].message
        calls = msg.tool_calls or []
        messages.append(msg)
        if not calls:
            content = (msg.content or "").strip()
            return {
                "answer": content or "（模型没有返回内容，请换个问法或检查模型是否支持工具调用）",
                "logs": ctx.logs,
                "mode": "llm",
                "engine": "function_calling",
            }
        for call in calls:
            name = call.function.name
            raw_args = call.function.arguments or "{}"
            try:
                args = json.loads(raw_args) if raw_args.strip() else {}
            except (TypeError, ValueError):
                args = {}
            if not isinstance(args, dict):
                args = {}
            log = _call_tool(name, args, ctx, step)
            step += 1
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call.id,
                    "content": json.dumps(log["result"], ensure_ascii=False, default=str),
                }
            )
    return {
        "answer": "已达到最大工具调用轮次（8 轮），请把需求拆小一些后再试。",
        "logs": ctx.logs,
        "mode": "llm",
        "engine": "function_calling",
    }


# ============ LLM：不支持 tools 时的 JSON prompt 降级 ============
def _parse_json_object(raw: str) -> dict | None:
    text = re.sub(r"<think>.*?</think>", "", raw or "", flags=re.S).strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I | re.S).strip()
    for candidate in (text,):
        try:
            value = json.loads(candidate)
            return value if isinstance(value, dict) else None
        except ValueError:
            pass
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        try:
            value = json.loads(text[start : end + 1])
            return value if isinstance(value, dict) else None
        except ValueError:
            pass
    return None


def _run_prompt_fallback(question: str, history: list | None, cfg: dict, ctx: tools.RunContext) -> dict:
    client = _make_client(cfg)
    messages = [{"role": "system", "content": DISPATCH_PROMPT}]
    messages.extend(_history_messages(history))
    messages.append({"role": "user", "content": f"用户需求：{question}"})
    step = 1
    valid_tools = set(tools.tool_names())

    for _round in range(9):
        resp = client.chat.completions.create(
            model=cfg["model"],
            messages=messages,
            temperature=cfg.get("temperature", 0.2),
            max_tokens=1200,
        )
        raw = (resp.choices[0].message.content or "").strip()
        decision = _parse_json_object(raw)
        if decision is None:
            return {
                "answer": raw or "（模型没有返回内容）",
                "logs": ctx.logs,
                "mode": "llm",
                "engine": "prompt_fallback",
            }
        name = str(decision.get("tool") or "answer")
        if name == "answer":
            return {
                "answer": str(decision.get("answer") or raw),
                "logs": ctx.logs,
                "mode": "llm",
                "engine": "prompt_fallback",
            }
        if name not in valid_tools:
            messages.append({"role": "assistant", "content": raw})
            messages.append({"role": "user", "content": f"没有名为 {name} 的工具，请从可用工具中选择，或直接回答。"})
            continue
        args = decision.get("args") if isinstance(decision.get("args"), dict) else {}
        log = _call_tool(name, args, ctx, step)
        step += 1
        messages.append({"role": "assistant", "content": raw})
        messages.append(
            {
                "role": "user",
                "content": (
                    f"工具 {name} 返回：{json.dumps(log['result'], ensure_ascii=False, default=str)}\n"
                    "请继续下一步；若已完成，输出 {\"tool\":\"answer\",\"answer\":\"最终中文回答\"}。"
                ),
            }
        )
    return {
        "answer": "已达到最大工具调用轮次，请简化需求后重试。",
        "logs": ctx.logs,
        "mode": "llm",
        "engine": "prompt_fallback",
    }


# ============ 无 Key 演示模式：规则解析 + 自动避让 ============
_ZH_NUM = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _first_number(patterns: list[str], text: str) -> float | None:
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.I)
        if match:
            value = tools._number_or_none(match.group(1))
            if value is not None:
                return value
    return None


def _cities_in(text: str) -> list[str]:
    hits: list[tuple[int, str]] = []
    for city in CITY_NAMES:
        pos = text.find(city)
        if pos != -1:
            hits.append((pos, city))
    hits.sort(key=lambda item: item[0])
    ordered: list[str] = []
    for _, city in hits:
        if city not in ordered:
            ordered.append(city)
    return ordered


CITY_NAMES = sorted(tools.CITY_COORDS, key=len, reverse=True)


def _parse_demo_request(question: str) -> dict:
    text = question.strip()
    args: dict = {}
    cities = _cities_in(text)

    center = None
    coord = re.search(
        r"(?:经度|lng|lon)\s*[:：=]?\s*(-?\d+(?:\.\d+)?)\s*[,，\s]+\s*(?:纬度|lat)\s*[:：=]?\s*(-?\d+(?:\.\d+)?)",
        text,
        flags=re.I,
    )
    if coord:
        center = {"lng": float(coord.group(1)), "lat": float(coord.group(2))}
    if center is None:
        coord = re.search(
            r"(?:纬度|lat)\s*[:：=]?\s*(-?\d+(?:\.\d+)?)\s*[,，\s]+\s*(?:经度|lng|lon)\s*[:：=]?\s*(-?\d+(?:\.\d+)?)",
            text,
            flags=re.I,
        )
        if coord:
            center = {"lng": float(coord.group(2)), "lat": float(coord.group(1))}
    if center is None:
        coord = re.search(
            r"(?:坐标|经纬度)\s*[:：=]?\s*(-?\d+(?:\.\d+)?)\s*[,，]\s*(-?\d+(?:\.\d+)?)",
            text,
        )
        if coord:
            center = {"lng": float(coord.group(1)), "lat": float(coord.group(2))}

    pair = re.search(
        r"从\s*([\u4e00-\u9fa5]{2,10}?)\s*(?:飞(?:到|往|至)|到|至|前往)\s*([\u4e00-\u9fa5]{2,10}?)(?=[，,。；;\s]|高度|航点|速度|$)",
        text,
    )
    start_city = end_city = None
    if pair and tools._city_center(pair.group(1)) and tools._city_center(pair.group(2)):
        start_city, end_city = pair.group(1), pair.group(2)

    rect = any(word in text for word in ("矩形", "方形", "方框"))
    line_words = any(word in text for word in ("直线", "航段", "单程", "飞到", "飞往", "飞行到"))
    if rect:
        shape = "rect"
    elif start_city or line_words:
        shape = "line"
    else:
        shape = "circle"
    args["shape"] = shape

    if center:
        args["center"] = center
    elif start_city:
        args["city"] = start_city
    elif cities:
        args["city"] = cities[0]

    if shape == "line":
        if end_city:
            args["end_city"] = end_city
        elif len(cities) >= 2 and cities[0] != cities[1]:
            args["city"] = cities[0]
            args["end_city"] = cities[1]

    # 高度：支持米/m、km/千米/公里（后者换算为米），避免把「1km」读成「1 米」
    altitude = None
    _alt = re.search(
        r"(?:飞行高度|规划高度|高度|海拔)\s*(?:为|是|设为|调整到|[:：=])?\s*(\d+(?:\.\d+)?)\s*(km|千米|公里|米|m)?",
        text,
        flags=re.I,
    )
    if _alt:
        altitude = float(_alt.group(1))
        unit = (_alt.group(2) or "").lower()
        if unit in ("km", "千米", "公里"):
            altitude *= 1000
    if altitude is None:
        altitude = _first_number(
            [
                r"(\d+(?:\.\d+)?)\s*(?:米|m)\s*(?:高空|高度|高)",
                r"上空\s*(\d+(?:\.\d+)?)\s*(?:米|m)",
            ],
            text,
        )
    if altitude is not None:
        args["altitude"] = altitude

    radius = _first_number(
        [
            r"(?:半径|盘旋半径|绕飞半径)\s*(?:为|是|设为|[:：=])?\s*(\d+(?:\.\d+)?)\s*(?:米|m)?",
            r"(\d+(?:\.\d+)?)\s*(?:米|m)\s*(?:的)?半径",
        ],
        text,
    )
    if radius is not None and shape == "circle":
        args["radius"] = radius

    if shape == "rect":
        width = _first_number([r"宽(?:度)?\s*(?:为|是|设为|[:：=])?\s*(\d+(?:\.\d+)?)\s*(?:米|m)?"], text)
        height = _first_number([r"(?:长(?:度)?|纵长)\s*(?:为|是|设为|[:：=])?\s*(\d+(?:\.\d+)?)\s*(?:米|m)?"], text)
        if width is not None:
            args["width"] = width
        if height is not None:
            args["height"] = height

    count = _first_number(
        [
            r"(?:航点数?|航点数量|共)\s*(?:为|是|[:：=])?\s*(\d+)\s*个?",
            r"(\d+)\s*个航点",
        ],
        text,
    )
    if count is not None:
        args["waypoint_count"] = int(count)
    elif shape == "line" and start_city:
        args["waypoint_count"] = 5

    speed = _first_number(
        [
            r"(?:飞行速度|巡航速度|速度|航速)\s*(?:为|是|设为|[:：=])?\s*(\d+(?:\.\d+)?)\s*(?:m/s|米/秒|米每秒)?",
            r"(\d+(?:\.\d+)?)\s*(?:m/s|米/秒|米每秒)",
        ],
        text,
    )
    if speed is not None:
        args["speed"] = speed

    heading = _first_number([r"(?:航向|朝向)\s*(?:为|是|[:：=])?\s*(\d+(?:\.\d+)?)\s*(?:度|°)?"], text)
    if heading is not None:
        args["heading"] = heading

    named = re.search(r"(?:命名为|航线名(?:称)?(?:叫|为|是)?|叫做)\s*[「“\"']?([^」”\"'，。,；;\n]{2,24})", text)
    if named:
        args["route_name"] = named.group(1).strip()
    else:
        base = start_city or (cities[0] if cities else "办公区")
        args["route_name"] = f"{base}{tools.SHAPE_LABEL[shape]}训练航线"

    plan_words = ("规划", "绕", "盘旋", "半径", "高度", "矩形", "方形", "直线", "航点", "巡检", "航段", "飞到", "飞往", "飞行到")
    skip_save = any(word in text for word in ("不保存", "别保存", "先不保存", "不用保存", "只规划", "仅规划"))
    save_intent = (("保存" in text) or ("写入平台" in text) or ("存起来" in text)) and not skip_save
    plan_core = any(word in text for word in plan_words) or altitude is not None or radius is not None or start_city is not None
    # 「保存刚才的航线」只是在保存，不应被「航线」二字误判成重新规划
    wants_plan = plan_core or ("航线" in text and not save_intent)
    wants_save = save_intent
    wants_weather = any(word in text for word in ("天气", "气象", "风速", "温度", "下雨", "适航", "雷电", "雷雨", "暴雨", "大风", "台风", "冰雹", "雷暴"))
    wants_zones = any(word in text for word in ("禁飞", "限飞", "管制", "空域"))
    wants_devices = any(word in text for word in ("设备", "机场", "电量", "在线无人机"))
    danger_weather = any(word in text for word in ("雷电", "雷雨", "雷暴", "打雷", "暴雨", "大风", "台风", "冰雹", "暴雪"))

    return {
        "args": args,
        "city": start_city or (cities[0] if cities else None),
        "wants_plan": wants_plan,
        "wants_save": wants_save,
        "skip_save": skip_save,
        "wants_weather": wants_weather,
        "wants_zones": wants_zones,
        "wants_devices": wants_devices,
        "danger_weather": danger_weather,
    }


def _adjust_args(route: dict, args: dict) -> dict | None:
    """演示模式自动避让：一次只处理一个违规项，最多由上层重试 3 次。"""
    violations = route.get("violations") or []
    if not violations:
        return None
    new = copy.deepcopy(args)
    first = violations[0]

    if first["type"] == "altitude":
        new["altitude"] = round(min(110.0, tools.MAX_ALTITUDE - 10), 1)
        return new
    if first["type"] == "radius":
        current = tools._num(args.get("radius"), 200.0)
        new["radius"] = round(min(900.0, max(50.0, current * 0.5)), 1)
        return new

    no_fly = next((item for item in violations if item["type"] == "no_fly"), None)
    if not no_fly:
        return None
    zone = no_fly["zone"]
    center = route["center"]
    dx = (center["lng"] - zone["lng"]) * 111320.0 * math.cos(math.radians(center["lat"]))
    dy = (center["lat"] - zone["lat"]) * 111320.0
    dist = math.hypot(dx, dy)
    if dist < 1.0:
        ux, uy = 1.0, 0.0
        dist = 0.0
    else:
        ux, uy = dx / dist, dy / dist
    effective = float((route.get("stats") or {}).get("max_radius_m") or 0.0)
    need = effective + float(zone.get("radius_m") or 0.0) + 40.0
    shift = max(80.0, need - dist)
    nx, ny = tools.offset_meters(center["lng"], center["lat"], ux * shift, uy * shift)
    new["center"] = {"lng": nx, "lat": ny}
    new.pop("city", None)
    end = (route.get("parameters") or {}).get("end")
    if route.get("shape") == "line" and isinstance(end, dict):
        new["end"] = {
            "lng": round(end["lng"] + (nx - center["lng"]), 7),
            "lat": round(end["lat"] + (ny - center["lat"]), 7),
        }
        new.pop("end_city", None)
    return new


def _change_text(prev_args: dict, next_args: dict) -> str:
    changes = []
    if tools._num(prev_args.get("altitude"), 60) != tools._num(next_args.get("altitude"), 60):
        changes.append(f"高度调整为 {tools._num(next_args.get('altitude'), 60):g}m")
    if "radius" in next_args and tools._num(prev_args.get("radius"), 200) != tools._num(next_args.get("radius"), 200):
        changes.append(f"半径调整为 {tools._num(next_args.get('radius'), 200):g}m")
    prev_center, next_center = prev_args.get("center"), next_args.get("center")
    if isinstance(next_center, dict) and prev_center != next_center:
        changes.append("中心点向外平移避让")
    return "、".join(changes) or "参数微调"


def _fmt_duration(seconds: float | None) -> str:
    if seconds is None:
        return "未知"
    seconds = int(round(seconds))
    if seconds < 60:
        return f"{seconds} 秒"
    return f"{seconds // 60} 分 {seconds % 60} 秒"


def _fmt_distance(distance_m: float | None) -> str:
    try:
        value = float(distance_m or 0)
    except (TypeError, ValueError):
        value = 0.0
    if value >= 1000:
        return f"{value / 1000:,.2f} km"
    return f"{value:.0f} m"


def _weather_line(weather: dict, with_heading: bool = True) -> list[str]:
    temp = weather.get("temperature", weather.get("temp"))
    lines = []
    if with_heading:
        lines.append("### 🌤️ 气象与适航")
    lines.append(
        f"- **天气**：{weather.get('weather', '未知')}，**温度** {temp}°C，"
        f"**风速** {weather.get('wind_speed', '—')} m/s，**阵风** {weather.get('wind_gusts', '—')} m/s，"
        f"**湿度** {weather.get('humidity', '—')}%"
    )
    if weather.get("safe"):
        lines.append("- **适航判断**：✅ 当前气象条件适航")
    else:
        lines.append("- **适航判断**：⚠️ 当前气象条件不适航，建议暂缓飞行")
    lines.append(f"- **数据来源**：{weather.get('source', '未知')}")
    return lines


def _zones_lines(payload: dict, with_heading: bool = True) -> list[str]:
    zones = payload.get("no_fly_zones") or []
    lines = []
    if with_heading:
        lines.append("### 🚧 禁飞 / 限制区")
    lines.append(f"- 共 **{len(zones)}** 处，来源：{payload.get('source', '未知')}")
    for zone in zones[:8]:
        lines.append(
            f"- 区域 {zone.get('index', '-')}：中心 ({zone['lng']:.5f}, {zone['lat']:.5f})，半径 {zone['radius_m']:g}m"
        )
    if len(zones) > 8:
        lines.append(f"- 其余 {len(zones) - 8} 处已省略")
    return lines


def _devices_lines(payload: dict, with_heading: bool = True) -> list[str]:
    devices = payload.get("devices") or []
    lines = []
    if with_heading:
        lines.append("### 🛩️ 设备状态")
    lines.append(f"- 来源：{payload.get('source', '未知')}，共 {len(devices)} 台")
    for device in devices[:10]:
        position = ""
        if device.get("lng") is not None and device.get("lat") is not None:
            position = f" · 位置 ({device['lng']}, {device['lat']})"
        lines.append(
            f"- **{device.get('name', '设备')}**（{device.get('id', '-')}）· {device.get('status', '未知')} · 电量 {device.get('battery', '未知')}%{position}"
        )
    return lines


def _plan_summary(route: dict, prefix: str = "") -> list[str]:
    params = route.get("parameters") or {}
    stats = route.get("stats") or {}
    center = route.get("center") or {}
    shape = route.get("shape", "circle")
    lines = [
        f"{prefix}- **航线名称**：{route.get('route_name', 'Agent 规划航线')}",
        f"{prefix}- **航线形状**：{route.get('shape_label', tools.SHAPE_LABEL.get(shape, shape))}",
        f"{prefix}- **中心点**：经度 {center.get('lng')}，纬度 {center.get('lat')}",
    ]
    if shape == "circle":
        lines.append(f"{prefix}- **半径**：{params.get('radius', '—')} m")
    elif shape == "rect":
        lines.append(f"{prefix}- **矩形尺寸**：宽 {params.get('width', '—')} m × 长 {params.get('height', '—')} m")
    elif shape == "line" and isinstance(params.get("end"), dict):
        lines.append(f"{prefix}- **终点**：经度 {params['end'].get('lng')}，纬度 {params['end'].get('lat')}")
    lines.append(
        f"{prefix}- **航点数**：{stats.get('waypoint_count', len(route.get('waypoints') or []))} 个，"
        f"**飞行高度**：{params.get('altitude', '—')} m，**速度**：{params.get('speed', '—')} m/s"
    )
    lines.append(
        f"{prefix}- **预计航程**：{_fmt_distance(stats.get('distance_m'))}（约 {_fmt_duration(stats.get('duration_s'))}）"
    )
    return lines


def _demo_mode(question: str) -> dict:
    ctx = tools.RunContext()
    parsed = _parse_demo_request(question)
    args = parsed["args"]
    step = 1

    def run(name: str, payload: dict | None = None) -> dict:
        nonlocal step
        log = _call_tool(name, payload or {}, ctx, step)
        step += 1
        return log

    def base_result(answer: str) -> dict:
        return {
            "answer": answer,
            "logs": ctx.logs,
            "mode": "demo",
            "engine": "demo",
            "route": _latest_route(ctx.logs),
        }

    city = parsed.get("city")
    weather_args = {"city": city} if city else {}

    if parsed["wants_plan"]:
        zones_log = run("check_no_fly_zone")
        weather_log = run("get_weather", weather_args)
        if parsed["wants_devices"]:
            run("list_devices")

        attempts: list[dict] = []
        current = copy.deepcopy(args)
        for _ in range(4):
            log = run("plan_route", current)
            attempts.append(log)
            result = log.get("result") or {}
            if log.get("ok") and result.get("safety_passed"):
                break
            next_args = _adjust_args(result, current)
            if not next_args:
                break
            current = next_args

        final = attempts[-1].get("result") or {}
        final_ok = bool(attempts[-1].get("ok") and final.get("safety_passed"))
        save_log = None
        if final_ok and not parsed["skip_save"] and not parsed["danger_weather"]:
            save_log = run("save_route")

        lines: list[str] = []
        if parsed["danger_weather"]:
            lines.append("### ⚠️ 检测到雷电 / 强对流等恶劣天气，不建议起飞")
            lines.append("- 为安全起见，本次只做规划与风险提示，**未自动保存航线**。")
            lines.append("- 请结合实时气象确认适航条件后再执行；接入大模型或低空平台后可获取真实气象数据。")
            lines.append("")
        if final_ok:
            lines.append("### ✅ 航线已规划完成")
            lines.extend(_plan_summary(final))
            if len(attempts) > 1:
                first_issues = "；".join((attempts[0].get("result") or {}).get("issues") or []) or "安全校验未通过"
                changes = []
                for i in range(1, len(attempts)):
                    changes.append(_change_text(attempts[i - 1].get("arguments") or {}, attempts[i].get("arguments") or {}))
                lines.append(
                    f"- **自动避让**：第 1 次规划未通过（{first_issues}），系统自动调整（{'；'.join(changes)}）后，"
                    f"第 {len(attempts)} 次规划通过安全校验"
                )
            lines.append("- **安全校验**：✅ 通过（高度、半径、禁飞区 / 航段穿越检查均正常）")
            lines.append(f"- **禁飞区检查**：{len(final.get('zones_checked') or [])} 处（{final.get('zones_source', '未知')}）")
            lines.extend(_weather_line(weather_log.get("result") or {}, with_heading=False)[:1])
            if save_log:
                save_result = save_log.get("result") or {}
                mark = "✅" if save_result.get("ok") else "❌"
                lines.append(f"- **保存结果**：{mark} {save_result.get('message', '未知')}")
                if save_result.get("detail") and save_result.get("target") == "local":
                    lines.append(f"- **降级原因**：{save_result['detail']}")
            elif parsed["skip_save"]:
                lines.append("- **保存结果**：已按你的要求只规划、不保存")
        else:
            lines.append("### ⚠️ 航线暂未通过安全校验，未保存")
            issues = final.get("issues") or ["未知安全违规"]
            lines.append("- **未通过原因**：")
            for issue in issues[:6]:
                lines.append(f"  - {issue}")
            if len(attempts) > 1:
                lines.append(f"- **自动重试**：已尝试 {len(attempts)} 次（初始规划 + 最多 3 次自动调整）仍未通过")
            else:
                lines.append("- **自动重试**：当前违规无法通过自动平移/缩放消除")
            lines.append("- **建议**：降低高度到 120m 以内、缩小半径到 1000m 以内，或更换中心点 / 起终点后再试")
            if final.get("parameters"):
                lines.append("- **最近一次参数**：")
                lines.extend(_plan_summary(final, prefix="  "))
        lines.append("")
        lines.append("> ℹ️ 当前为**演示模式**（规则解析），只按固定句式理解地点、高度、半径等参数；"
                     "像「5 个雷电」这类自由描述无法理解。在右上角「模型设置」接入大模型后即可听懂自然语言。")
        return base_result("\n".join(lines))

    if parsed["wants_zones"] or parsed["wants_weather"] or parsed["wants_devices"] or parsed["wants_save"]:
        lines: list[str] = []
        if parsed["wants_zones"]:
            zones_log = run("check_no_fly_zone")
            lines.extend(_zones_lines(zones_log.get("result") or {}))
        if parsed["wants_weather"]:
            weather_log = run("get_weather", weather_args)
            if lines:
                lines.append("")
            lines.extend(_weather_line(weather_log.get("result") or {}))
        if parsed["wants_devices"]:
            devices_log = run("list_devices")
            if lines:
                lines.append("")
            lines.extend(_devices_lines(devices_log.get("result") or {}))
        if parsed["wants_save"] and not parsed["wants_plan"]:
            save_log = run("save_route")
            save_result = save_log.get("result") or {}
            if lines:
                lines.append("")
            lines.append("### 💾 保存结果")
            mark = "✅" if save_result.get("ok") else "❌"
            lines.append(f"- {mark} {save_result.get('message', '未知')}")
            if save_result.get("detail") and save_result.get("target") == "local":
                lines.append(f"- 降级原因：{save_result['detail']}")
        return base_result("\n".join(lines))

    answer = (
        "### 👋 你好，我是云翼航线规划 Agent\n"
        "当前是**演示模式**（还没有配置大模型 API Key），我可以用规则解析并演示完整规划流程；"
        "在右上角「模型设置」接入任意 OpenAI 兼容大模型后，就能理解更自由的自然语言。\n\n"
        "试试这些需求：\n"
        "- 在办公区上空 60 米绕一圈，半径 200 米\n"
        "- 规划一个矩形航线，宽 300 米、长 400 米，高度 80 米\n"
        "- 从北京飞到上海，高度 100 米，5 个航点\n"
        "- 查一下禁飞区和天气\n"
        "- 查看在线设备\n"
        "- 保存刚才的航线"
    )
    return base_result(answer)


# ============ 对外入口 ============
def run_agent(question: str, history: list | None = None) -> dict:
    """返回 answer / logs / mode / engine / route；任何模型异常都转为可读提示。"""
    question = (question or "").strip()
    if not question:
        return {"answer": "请输入你的飞行需求，例如「规划一条半径 200 米的圆形航线」。", "logs": [], "mode": current_status()["mode"], "engine": "none", "route": None}

    cfg = settings.get_settings()["llm"]
    if not settings.is_llm_ready(cfg):
        return _demo_mode(question)

    ctx = tools.RunContext()
    try:
        try:
            result = _run_native(question, history, cfg, ctx)
        except BadRequestError as exc:
            if _looks_like_tools_unsupported(exc) and not ctx.logs:
                print("[Agent] 模型不支持原生 tools，降级为 JSON prompt 决策", flush=True)
                result = _run_prompt_fallback(question, history, cfg, ctx)
            else:
                raise
        return _with_route(result, ctx)
    except Exception as exc:
        print(f"[Agent] 模型调用失败：{type(exc).__name__}: {exc}", flush=True)
        return {
            "answer": (
                f"### ⚠️ 模型调用失败\n{_friendly_error(exc)}\n\n"
                "请点击右上角「模型设置」检查服务商、Base URL、模型名和 API Key；"
                "也可以先清空 Key 使用演示模式。"
            ),
            "logs": ctx.logs,
            "mode": "llm",
            "engine": "error",
            "error": True,
            "route": _latest_route(ctx.logs),
        }
