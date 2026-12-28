"""低空平台适配器：自动登录、统一鉴权、失败时由调用方降级到示例数据。"""
from __future__ import annotations

import threading
import time
from typing import Any

import requests

import settings

_TIMEOUT = (6, 15)


class PlatformError(RuntimeError):
    """低空平台接口调用失败。"""


def _extract_list(payload: Any) -> list:
    """兼容直接数组、{data: []}、{data: {records/list/rows: []}} 等常见分页结构。"""
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("data", "records", "list", "rows", "items", "result"):
            value = payload.get(key)
            if isinstance(value, list):
                return value
            if isinstance(value, dict):
                nested = _extract_list(value)
                if nested:
                    return nested
    return []


def _find_token(payload: Any) -> str:
    candidates = []
    if isinstance(payload, dict):
        candidates.append(payload)
        data = payload.get("data")
        if isinstance(data, dict):
            candidates.append(data)
        result = payload.get("result")
        if isinstance(result, dict):
            candidates.append(result)
    for box in candidates:
        for key in ("accessToken", "access_token", "token", "jwt", "Authorization"):
            value = box.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip().removeprefix("Bearer ").strip()
    return ""


class PlatformClient:
    """一个低空平台会话。token 按 (地址, 账号, 密码) 缓存，避免每次工具调用都登录。"""

    _tokens: dict[tuple, str] = {}
    _token_lock = threading.Lock()

    def __init__(self, cfg: dict | None = None):
        self.cfg = cfg or settings.get_settings()["platform"]
        self.base_url = (self.cfg.get("base_url") or "").strip().rstrip("/")
        self.username = (self.cfg.get("username") or "").strip()
        self.password = (self.cfg.get("password") or "").strip()
        self.static_token = (self.cfg.get("token") or "").strip()
        self.session = requests.Session()
        self.session.trust_env = False

    @property
    def configured(self) -> bool:
        return bool(self.base_url)

    def _cache_key(self) -> tuple:
        return (self.base_url, self.username, self.password)

    def _get_token(self, force_refresh: bool = False) -> str:
        if self.static_token:
            return self.static_token
        if not (self.username and self.password):
            return ""
        key = self._cache_key()
        with self._token_lock:
            cached = self._tokens.get(key)
            if cached and not force_refresh:
                return cached
            try:
                resp = self.session.post(
                    self.base_url + "/api/auth/login",
                    json={"username": self.username, "password": self.password},
                    timeout=_TIMEOUT,
                )
            except requests.RequestException as exc:
                raise PlatformError(f"无法连接低空平台：{exc}") from exc
            if resp.status_code >= 400:
                raise PlatformError(f"平台登录失败（HTTP {resp.status_code}）：{resp.text[:200]}")
            try:
                token = _find_token(resp.json())
            except ValueError:
                token = ""
            if not token:
                raise PlatformError(f"平台登录响应中没有 token 字段：{resp.text[:200]}")
            self._tokens[key] = token
            return token

    def _headers(self, force_refresh: bool = False) -> dict:
        headers = {"Content-Type": "application/json"}
        token = self._get_token(force_refresh=force_refresh)
        if token:
            headers["Authorization"] = "Bearer " + token
        return headers

    def _request(self, method: str, path: str, *, json_body: dict | None = None, timeout=_TIMEOUT):
        if not self.configured:
            raise PlatformError("未配置低空平台地址")
        url = self.base_url + path
        try:
            resp = self.session.request(method, url, headers=self._headers(), json=json_body, timeout=timeout)
            # 登录态过期时清缓存并重试一次（仅在账号密码自动登录模式下）
            if resp.status_code == 401 and self.username and self.password and not self.static_token:
                resp = self.session.request(
                    method, url, headers=self._headers(force_refresh=True), json=json_body, timeout=timeout
                )
        except requests.RequestException as exc:
            raise PlatformError(f"请求低空平台失败：{exc}") from exc
        if resp.status_code >= 400:
            raise PlatformError(f"低空平台返回 HTTP {resp.status_code}：{resp.text[:240]}")
        if not resp.content:
            return {}
        try:
            return resp.json()
        except ValueError:
            return {"raw": resp.text[:500]}

    def get_json(self, path: str, *, silent: bool = True, timeout=_TIMEOUT):
        """GET 请求；silent=True 时失败返回 None，由调用方降级到示例数据。"""
        try:
            return self._request("GET", path, timeout=timeout)
        except PlatformError as exc:
            if not silent:
                raise
            print(f"[平台接口] GET {path} 失败，降级示例数据：{exc}", flush=True)
            return None

    def post_json(self, path: str, body: dict, *, timeout=(6, 30)):
        return self._request("POST", path, json_body=body, timeout=timeout)

    def test_connection(self) -> dict:
        """测试地址、登录与设备接口是否可达。不会写入任何数据。"""
        if not self.configured:
            return {"ok": False, "message": "请先填写低空平台地址"}
        t0 = time.time()
        try:
            payload = self._request("GET", "/api/device/online")
            devices = _extract_list(payload)
            elapsed = round((time.time() - t0) * 1000)
            return {
                "ok": True,
                "message": f"连接成功，设备接口返回 {len(devices)} 条数据",
                "latency_ms": elapsed,
            }
        except PlatformError as exc:
            return {"ok": False, "message": str(exc), "latency_ms": round((time.time() - t0) * 1000)}


def get_client(cfg: dict | None = None) -> PlatformClient | None:
    client = PlatformClient(cfg)
    return client if client.configured else None


def is_configured(cfg: dict | None = None) -> bool:
    return bool(((cfg or settings.get_settings()["platform"]).get("base_url") or "").strip())


def reset_token_cache() -> None:
    with PlatformClient._token_lock:
        PlatformClient._tokens.clear()


def test_connection(override: dict | None = None) -> dict:
    cfg = settings.effective_platform(override)
    return PlatformClient(cfg).test_connection()
