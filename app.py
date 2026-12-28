"""云翼 SkyRoute Agent 平台服务：FastAPI + SQLite 会话 + SSE + 网站前端。"""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from collections import defaultdict, deque
from pathlib import Path

import uvicorn
from fastapi import Body, FastAPI, File, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import agent
import db
import platform_client
import settings
import tools
import voice

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
APP_VERSION = "2.0.0"

app = FastAPI(title="云翼 SkyRoute · 自然语言航线规划 Agent", version=APP_VERSION)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
db.init_db()


# ============ 公网部署安全：管理员鉴权 + 简单限流 ============
def _require_admin(x_admin_password: str | None) -> None:
    required = settings.admin_password()
    if required and x_admin_password != required:
        raise HTTPException(status_code=401, detail="需要管理员密码（请求头 X-Admin-Password）")


_rate_hits: dict[str, deque] = defaultdict(deque)
_rate_lock = threading.Lock()


def _rate_limit(request: Request) -> None:
    limit = settings.rate_limit_per_minute()
    if limit <= 0:
        return
    # 反向代理（Render/nginx 等）后面的真实 IP；未代理时退回 socket 地址
    forwarded = request.headers.get("x-forwarded-for", "")
    ip = forwarded.split(",")[0].strip() if forwarded else (request.client.host if request.client else "unknown")
    now = time.time()
    with _rate_lock:
        queue = _rate_hits[ip]
        while queue and now - queue[0] > 60.0:
            queue.popleft()
        if len(queue) >= limit:
            raise HTTPException(status_code=429, detail="请求过于频繁，请稍后再试")
        queue.append(now)


# ============ 请求模型 ============
class ChatRequest(BaseModel):
    question: str | None = None
    message: str | None = None
    history: list = []


class ConvChatRequest(BaseModel):
    question: str | None = None
    message: str | None = None


def _question_of(req: ChatRequest | ConvChatRequest) -> str:
    return (req.question if req.question is not None else req.message or "").strip()


# ============ 页面与基础信息 ============
@app.get("/")
def index():
    return FileResponse(
        STATIC_DIR / "index.html",
        headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
    )


@app.get("/favicon.ico")
def favicon():
    icon = STATIC_DIR / "favicon.svg"
    if icon.exists():
        return FileResponse(icon, media_type="image/svg+xml")
    return Response(status_code=204)


def _health_payload() -> dict:
    status = agent.current_status()
    public = settings.public_settings()
    return {
        "status": "ok",
        "version": APP_VERSION,
        "mode": status["mode"],
        "model": status["model"],
        "provider": status["provider"],
        "model_ready": status["mode"] == "llm",
        "platform_connected": platform_client.is_configured(),
        "platform_mode": "低空平台直连" if platform_client.is_configured() else "示例数据",
        "whisper_ready": voice.is_ready(),
        "whisper_label": voice.model_label(),
        "tools": tools.tool_names(),
        "tool_specs": tools.TOOL_SPECS,
        "settings": public,
    }


@app.get("/api/health")
def health():
    return _health_payload()


@app.get("/api/config")
def config():
    """兼容原单文件版本的 /api/config。"""
    status = agent.current_status()
    return {
        "platform_connected": platform_client.is_configured(),
        "whisper_ready": voice.is_ready(),
        "model": status["model"],
        "mode": status["mode"],
    }


@app.get("/api/tools")
def list_tools():
    return {"tools": tools.TOOL_SPECS}


# ============ 模型/平台设置 ============
@app.get("/api/settings")
def get_settings():
    data = settings.public_settings()
    data["whisper_ready"] = voice.is_ready()
    data["whisper_label"] = voice.model_label()
    data["status"] = agent.current_status()
    return data


@app.post("/api/settings")
def save_settings(payload: dict = Body(...), x_admin_password: str | None = Header(default=None)):
    _require_admin(x_admin_password)
    try:
        public = settings.update_settings(payload)
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"ok": False, "message": str(exc)})
    platform_client.reset_token_cache()
    health_data = _health_payload()
    return {"ok": True, "message": "设置已保存", "settings": public, "health": health_data}


@app.post("/api/settings/test")
def test_settings(payload: dict | None = Body(default=None), x_admin_password: str | None = Header(default=None)):
    _require_admin(x_admin_password)
    payload = payload if isinstance(payload, dict) else {}
    draft = payload.get("llm") if isinstance(payload.get("llm"), dict) else payload
    return agent.test_llm(draft)


@app.post("/api/settings/test-platform")
def test_platform(payload: dict | None = Body(default=None), x_admin_password: str | None = Header(default=None)):
    _require_admin(x_admin_password)
    payload = payload if isinstance(payload, dict) else {}
    draft = payload.get("platform") if isinstance(payload.get("platform"), dict) else payload
    return platform_client.test_connection(draft)


# ============ 兼容旧版非会话接口 ============
@app.post("/api/chat")
def chat(req: ChatRequest, request: Request):
    _rate_limit(request)
    question = _question_of(req)
    if not question:
        return JSONResponse(status_code=400, content={"answer": "请输入你的飞行需求", "logs": [], "route": None})
    return agent.run_agent(question, req.history)


# ============ 会话管理 ============
@app.get("/api/conversations")
def conversations():
    return {"conversations": db.list_conversations()}


@app.post("/api/conversations")
def create_conversation():
    return db.new_conversation(uuid.uuid4().hex[:12])


@app.get("/api/conversations/{conv_id}")
def conversation_detail(conv_id: str):
    detail = db.get_conversation(conv_id)
    if not detail:
        return JSONResponse(status_code=404, content={"error": "会话不存在"})
    return detail


@app.delete("/api/conversations/{conv_id}")
def remove_conversation(conv_id: str):
    db.delete_conversation(conv_id)
    return {"ok": True}


@app.post("/api/conversations/{conv_id}/chat")
def conversation_chat(conv_id: str, req: ConvChatRequest, request: Request):
    _rate_limit(request)
    conv = db.get_conversation(conv_id)
    if not conv:
        return JSONResponse(status_code=404, content={"error": "会话不存在"})
    question = _question_of(req)
    if not question:
        return JSONResponse(status_code=400, content={"error": "问题不能为空"})
    history = [{"role": m["role"], "content": m["content"]} for m in conv["messages"]]
    result = agent.run_agent(question, history)
    db.add_message(conv_id, "user", question)
    db.add_message(conv_id, "assistant", result.get("answer", ""), result.get("logs", []))
    return result


def _sse(event: str, data) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"


@app.post("/api/conversations/{conv_id}/chat/stream")
def conversation_chat_stream(conv_id: str, req: ConvChatRequest, request: Request):
    """SSE：先确认收到，再推送工具日志、航线结果，最后逐段输出回答文本。"""
    _rate_limit(request)
    conv = db.get_conversation(conv_id)
    if not conv:
        return JSONResponse(status_code=404, content={"error": "会话不存在"})
    question = _question_of(req)
    if not question:
        return JSONResponse(status_code=400, content={"error": "问题不能为空"})
    history = [{"role": m["role"], "content": m["content"]} for m in conv["messages"]]

    def gen():
        yield _sse("start", {"conv_id": conv_id, "at": time.time()})
        try:
            result = agent.run_agent(question, history)
            db.add_message(conv_id, "user", question)
            db.add_message(conv_id, "assistant", result.get("answer", ""), result.get("logs", []))
        except Exception as exc:  # 理论上 agent 已兜底，这里防止流中断
            print(f"[SSE] 处理失败：{exc}", flush=True)
            result = {
                "answer": f"服务处理失败：{exc}",
                "logs": [],
                "mode": agent.current_status()["mode"],
                "engine": "error",
                "error": True,
                "route": None,
            }
            yield _sse("log", {"step": 0, "tool": "internal", "label": "内部错误", "arguments": {}, "result": {"error": str(exc)}, "ok": False, "elapsed_ms": 0})
            yield _sse("delta", result["answer"])
            yield _sse("done", {"mode": result.get("mode"), "engine": result.get("engine"), "error": True, "conv_id": conv_id})
            return

        for log in result.get("logs", []):
            yield _sse("log", log)
        text = result.get("answer") or ""
        for i in range(0, len(text), 6):
            yield _sse("delta", text[i : i + 6])
            time.sleep(0.012)
        yield _sse(
            "done",
            {
                "mode": result.get("mode"),
                "engine": result.get("engine"),
                "error": bool(result.get("error")),
                "conv_id": conv_id,
                "route": result.get("route"),
            },
        )

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )


# ============ 航线预览、保存、导出 ============
@app.get("/api/preview")
def preview(
    shape: str = "circle",
    radius: float = 200.0,
    altitude: float = 60.0,
    width: float = 300.0,
    height: float = 400.0,
    count: int = 8,
    city: str | None = None,
):
    args: dict = {
        "route_name": "实时预览航线",
        "shape": shape,
        "radius": radius,
        "altitude": altitude,
        "width": width,
        "height": height,
        "waypoint_count": count,
    }
    if city:
        args["city"] = city.strip()
    return tools.preview_route(args)


@app.get("/api/routes")
def routes(limit: int = 20):
    return {"routes": db.list_routes(max(1, min(limit, 100)))}


@app.get("/api/routes/{route_id}")
def route_detail(route_id: str):
    record = db.get_route(route_id)
    if not record:
        return JSONResponse(status_code=404, content={"error": "航线不存在"})
    return record


@app.post("/api/routes/{route_id}/save")
def save_route(route_id: str, force: bool = False):
    result = tools.save_route_by_id(route_id, force=force)
    return result


@app.get("/api/routes/{route_id}/download")
def download_route(route_id: str):
    record = db.get_route(route_id)
    if not record:
        return JSONResponse(status_code=404, content={"error": "航线不存在"})
    payload = json.dumps(record["route"], ensure_ascii=False, indent=2)
    return Response(
        content=payload,
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="skyroute-{route_id}.json"'},
    )


# ============ 可选语音转写 ============
@app.post("/api/transcribe")
async def transcribe(file: UploadFile = File(...)):
    try:
        data = await file.read()
        text = voice.transcribe_audio_bytes(data)
        return {"text": text}
    except Exception as exc:
        return {"text": "", "error": str(exc)}


if __name__ == "__main__":
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8000"))
    status = agent.current_status()
    print("=" * 60)
    print("  云翼 SkyRoute · 自然语言航线规划 Agent 平台")
    print(f"  浏览器打开: http://127.0.0.1:{port}")
    print(f"  模型模式: {'LLM · ' + str(status['model']) if status['mode'] == 'llm' else '演示模式（未配置模型 Key）'}")
    print(f"  低空平台: {'已配置 · ' + settings.get_settings()['platform']['base_url'] if platform_client.is_configured() else '未配置（使用示例数据）'}")
    print(f"  Whisper 语音: {'已配置' if voice.is_ready() else '未配置'}")
    print("=" * 60)
    uvicorn.run(app, host=host, port=port)
