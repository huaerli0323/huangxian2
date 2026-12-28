"""运行配置：环境变量提供默认值，网页「模型设置」可覆盖并保存到 data/settings.json。"""
from __future__ import annotations

import copy
import json
import os
import threading
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("DATA_DIR") or (BASE_DIR / "data"))
SETTINGS_FILE = DATA_DIR / "settings.json"

try:  # 有 .env 时自动加载；未安装 python-dotenv 时忽略
    from dotenv import load_dotenv

    load_dotenv(BASE_DIR / ".env", override=False)
except Exception:
    # 没装 python-dotenv 时的轻量兜底：支持 KEY=VALUE、引号和 # 注释
    _env_file = BASE_DIR / ".env"
    if _env_file.exists():
        try:
            for _line in _env_file.read_text(encoding="utf-8").splitlines():
                _line = _line.strip()
                if not _line or _line.startswith("#") or "=" not in _line:
                    continue
                _key, _value = _line.split("=", 1)
                _value = _value.strip().strip('"').strip("'")
                if _key.strip() and not os.environ.get(_key.strip()):
                    os.environ[_key.strip()] = _value
        except Exception:
            pass

PROVIDERS = {
    "deepseek": {
        "label": "DeepSeek",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "needs_key": True,
        "hint": "高性价比，中文与工具调用表现稳定",
    },
    "qwen": {
        "label": "通义千问（阿里云百炼）",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-plus",
        "needs_key": True,
        "hint": "兼容 OpenAI 接口，可选 qwen-plus / qwen-max / qwen-turbo",
    },
    "zhipu": {
        "label": "智谱 GLM",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "model": "glm-4-flash",
        "needs_key": True,
        "hint": "glm-4-flash 免费额度友好",
    },
    "moonshot": {
        "label": "Kimi / Moonshot",
        "base_url": "https://api.moonshot.cn/v1",
        "model": "moonshot-v1-8k",
        "needs_key": True,
        "hint": "长上下文，中文理解好",
    },
    "siliconflow": {
        "label": "硅基流动 SiliconFlow",
        "base_url": "https://api.siliconflow.cn/v1",
        "model": "Qwen/Qwen2.5-7B-Instruct",
        "needs_key": True,
        "hint": "汇聚多种开源模型，OpenAI 兼容",
    },
    "openai": {
        "label": "OpenAI",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini",
        "needs_key": True,
        "hint": "官方接口，需要可访问的国际网络",
    },
    "ollama": {
        "label": "Ollama 本地模型",
        "base_url": "http://localhost:11434/v1",
        "model": "qwen3:8b",
        "needs_key": False,
        "hint": "无需 API Key，先在电脑上执行 ollama pull qwen3:8b",
    },
    "custom": {
        "label": "自定义 OpenAI 兼容接口",
        "base_url": "",
        "model": "",
        "needs_key": True,
        "hint": "任何兼容 /chat/completions 与 tools 的服务均可",
    },
}

_LEGACY_PROVIDER_ENVS = {
    "deepseek": "DEEPSEEK_API_KEY",
    "qwen": "DASHSCOPE_API_KEY",
    "zhipu": "ZHIPUAI_API_KEY",
    "moonshot": "MOONSHOT_API_KEY",
    "siliconflow": "SILICONFLOW_API_KEY",
}


def _default_llm() -> dict:
    """从环境变量生成默认大模型配置，推荐使用 LLM_*，同时兼容 OPENAI_*。"""
    provider = (os.environ.get("LLM_PROVIDER") or "").strip().lower()
    explicit_base = (os.environ.get("LLM_BASE_URL") or "").strip()
    explicit_key = (os.environ.get("LLM_API_KEY") or "").strip()
    explicit_model = (os.environ.get("LLM_MODEL") or "").strip()

    # 1) 显式 LLM_* 配置
    if provider or explicit_base or explicit_key or explicit_model:
        if not provider:
            provider = _infer_provider(explicit_base, explicit_model)
        preset = PROVIDERS.get(provider, PROVIDERS["custom"])
        key = explicit_key
        if not key:
            legacy_env = _LEGACY_PROVIDER_ENVS.get(provider)
            key = (os.environ.get(legacy_env, "") if legacy_env else "").strip()
        base = explicit_base or preset["base_url"]
        model = explicit_model or preset["model"]
        return _llm_dict(provider, base, key, model)

    # 2) 兼容原项目的 OPENAI_* 配置
    openai_key = (os.environ.get("OPENAI_API_KEY") or "").strip()
    openai_base = (os.environ.get("OPENAI_BASE_URL") or "").strip()
    openai_model = (os.environ.get("OPENAI_MODEL") or "").strip()
    if openai_key or openai_base or openai_model:
        inferred = _infer_provider(openai_base, openai_model)
        if inferred == "custom" and not openai_base:
            inferred = "openai"
        preset = PROVIDERS[inferred]
        return _llm_dict(
            inferred,
            openai_base or preset["base_url"],
            openai_key,
            openai_model or preset["model"],
        )

    # 3) 各家常见 Key 环境变量
    for name, env_name in _LEGACY_PROVIDER_ENVS.items():
        key = (os.environ.get(env_name) or "").strip()
        if key:
            preset = PROVIDERS[name]
            return _llm_dict(name, preset["base_url"], key, preset["model"])

    # 4) Ollama 本地模型（无需 Key）
    if os.environ.get("OLLAMA_MODEL") or os.environ.get("OLLAMA_BASE_URL"):
        base = (os.environ.get("OLLAMA_BASE_URL") or "http://localhost:11434").rstrip("/") + "/v1"
        return _llm_dict("ollama", base, "", os.environ.get("OLLAMA_MODEL") or "qwen3:8b")

    # 5) 默认进入演示模式（还没填 Key）
    preset = PROVIDERS["deepseek"]
    return _llm_dict("deepseek", preset["base_url"], "", preset["model"])


def _llm_dict(provider: str, base_url: str, api_key: str, model: str) -> dict:
    return {
        "provider": provider,
        "base_url": (base_url or "").strip(),
        "api_key": (api_key or "").strip(),
        "model": (model or "").strip(),
        "temperature": 0.2,
    }


def _infer_provider(base_url: str, model: str = "") -> str:
    text = f"{base_url} {model}".lower()
    if "deepseek" in text:
        return "deepseek"
    if "dashscope" in text or "aliyuncs" in text:
        return "qwen"
    if "bigmodel" in text or "zhipu" in text:
        return "zhipu"
    if "moonshot" in text or model.lower().startswith("kimi"):
        return "moonshot"
    if "siliconflow" in text:
        return "siliconflow"
    if "openai.com" in text or model.lower().startswith("gpt-"):
        return "openai"
    if "localhost" in text or "127.0.0.1" in text:
        return "ollama"
    return "custom"


def _default_platform() -> dict:
    return {
        "base_url": (os.environ.get("PLATFORM_BASE_URL") or "").strip().rstrip("/"),
        "username": (os.environ.get("PLATFORM_USERNAME") or "").strip(),
        "password": (os.environ.get("PLATFORM_PASSWORD") or "").strip(),
        "token": (os.environ.get("PLATFORM_TOKEN") or "").strip(),
    }


def _fresh_defaults() -> dict:
    return {"llm": _default_llm(), "platform": _default_platform()}


def _read_file() -> dict:
    if not SETTINGS_FILE.exists():
        return {}
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception as exc:  # 配置损坏时不影响启动
        print(f"[settings] 读取 {SETTINGS_FILE} 失败，使用环境变量：{exc}", flush=True)
        return {}


def _merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for section in ("llm", "platform"):
        if isinstance(override.get(section), dict):
            out[section].update(override[section])
    return out


def _load() -> dict:
    data = _merge(_fresh_defaults(), _read_file())
    # 类型与范围兜底
    llm = data["llm"]
    llm["provider"] = str(llm.get("provider") or "custom").strip().lower()
    if llm["provider"] not in PROVIDERS:
        llm["provider"] = "custom"
    for key in ("base_url", "api_key", "model"):
        llm[key] = str(llm.get(key) or "").strip()
    try:
        llm["temperature"] = min(1.5, max(0.0, float(llm.get("temperature", 0.2))))
    except (TypeError, ValueError):
        llm["temperature"] = 0.2
    platform = data["platform"]
    for key in ("base_url", "username", "password", "token"):
        platform[key] = str(platform.get(key) or "").strip()
    platform["base_url"] = platform["base_url"].rstrip("/")
    return data


_STATE: dict | None = None
_LOCK = threading.RLock()


def get_settings() -> dict:
    global _STATE
    with _LOCK:
        if _STATE is None:
            _STATE = _load()
        return copy.deepcopy(_STATE)


def _persist(state: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(SETTINGS_FILE)


def _secret_update(current: str, incoming, clear_flag=False) -> str:
    if clear_flag:
        return ""
    if incoming is None:
        return current
    value = str(incoming).strip()
    if not value:
        return current
    # 前端展示的是掩码，不能把掩码当成新密钥写回
    if set(value) <= {"*", "•", "·"}:
        return current
    return value


def update_settings(payload: dict) -> dict:
    """合并保存配置。空密钥表示保持原值，clear_* 为 True 时才清空。"""
    global _STATE
    if not isinstance(payload, dict):
        raise ValueError("配置格式不正确")
    with _LOCK:
        state = _load()
        incoming_llm = payload.get("llm") if isinstance(payload.get("llm"), dict) else {}
        if incoming_llm:
            llm = state["llm"]
            if incoming_llm.get("provider") is not None:
                provider = str(incoming_llm["provider"]).strip().lower()
                if provider not in PROVIDERS:
                    raise ValueError("不支持的模型服务商")
                llm["provider"] = provider
            if incoming_llm.get("base_url") is not None:
                llm["base_url"] = str(incoming_llm["base_url"]).strip().rstrip("/")
            if incoming_llm.get("model") is not None:
                llm["model"] = str(incoming_llm["model"]).strip()
            if incoming_llm.get("temperature") is not None:
                try:
                    llm["temperature"] = min(1.5, max(0.0, float(incoming_llm["temperature"])))
                except (TypeError, ValueError):
                    raise ValueError("temperature 必须是 0~1.5 之间的数字")
            llm["api_key"] = _secret_update(
                llm["api_key"], incoming_llm.get("api_key"), bool(incoming_llm.get("clear_api_key"))
            )

        incoming_platform = payload.get("platform") if isinstance(payload.get("platform"), dict) else {}
        if incoming_platform:
            platform = state["platform"]
            if incoming_platform.get("base_url") is not None:
                platform["base_url"] = str(incoming_platform["base_url"]).strip().rstrip("/")
            if incoming_platform.get("username") is not None:
                platform["username"] = str(incoming_platform["username"]).strip()
            platform["password"] = _secret_update(
                platform["password"],
                incoming_platform.get("password"),
                bool(incoming_platform.get("clear_password")),
            )
            platform["token"] = _secret_update(
                platform["token"],
                incoming_platform.get("token"),
                bool(incoming_platform.get("clear_token")),
            )

        for section_name, urls in (("llm", ("base_url",)), ("platform", ("base_url",))):
            url = state[section_name]["base_url"]
            if url and not (url.startswith("http://") or url.startswith("https://")):
                label = "大模型 Base URL" if section_name == "llm" else "低空平台地址"
                raise ValueError(f"{label} 需要以 http:// 或 https:// 开头")

        _persist(state)
        _STATE = state
        return public_settings()


def effective_llm(override: dict | None = None) -> dict:
    """返回生效的模型配置；override 中缺失或为空的密钥沿用已保存值（用于测试连接）。"""
    base = get_settings()["llm"]
    if not isinstance(override, dict):
        return base
    out = copy.deepcopy(base)
    for key in ("provider", "base_url", "model"):
        if override.get(key) not in (None, ""):
            out[key] = str(override[key]).strip()
    if override.get("provider"):
        out["provider"] = str(override["provider"]).strip().lower()
    if out["provider"] not in PROVIDERS:
        out["provider"] = base["provider"]
    if override.get("temperature") is not None:
        try:
            out["temperature"] = min(1.5, max(0.0, float(override["temperature"])))
        except (TypeError, ValueError):
            pass
    out["api_key"] = _secret_update(base["api_key"], override.get("api_key"), bool(override.get("clear_api_key")))
    out["base_url"] = (override.get("base_url") or base["base_url"] or "").strip().rstrip("/")
    out["model"] = str(override.get("model") or base["model"] or "").strip()
    return out


def effective_platform(override: dict | None = None) -> dict:
    base = get_settings()["platform"]
    if not isinstance(override, dict):
        return base
    out = copy.deepcopy(base)
    if override.get("base_url") not in (None, ""):
        out["base_url"] = str(override["base_url"]).strip().rstrip("/")
    if override.get("username") not in (None, ""):
        out["username"] = str(override["username"]).strip()
    out["password"] = _secret_update(base["password"], override.get("password"), bool(override.get("clear_password")))
    out["token"] = _secret_update(base["token"], override.get("token"), bool(override.get("clear_token")))
    return out


def is_local_url(url: str) -> bool:
    text = (url or "").lower()
    return "://localhost" in text or "://127.0.0.1" in text or "://0.0.0.0" in text or "://host.docker.internal" in text


def is_llm_ready(cfg: dict | None = None) -> bool:
    cfg = cfg or get_settings()["llm"]
    if not cfg.get("base_url") or not cfg.get("model"):
        return False
    return bool(cfg.get("api_key")) or bool(cfg.get("provider") == "ollama") or is_local_url(cfg.get("base_url", ""))


def _mask(secret: str) -> str:
    if not secret:
        return ""
    if len(secret) <= 4:
        return "••••"
    return "••••" + secret[-4:]


def public_settings() -> dict:
    state = get_settings()
    llm, platform = state["llm"], state["platform"]
    return {
        "llm": {
            "provider": llm["provider"],
            "base_url": llm["base_url"],
            "model": llm["model"],
            "temperature": llm["temperature"],
            "api_key_hint": _mask(llm["api_key"]),
            "has_api_key": bool(llm["api_key"]),
            "ready": is_llm_ready(llm),
        },
        "platform": {
            "base_url": platform["base_url"],
            "username": platform["username"],
            "password_hint": _mask(platform["password"]),
            "has_password": bool(platform["password"]),
            "token_hint": _mask(platform["token"]),
            "has_token": bool(platform["token"]),
            "configured": bool(platform["base_url"]),
        },
        "providers": copy.deepcopy(PROVIDERS),
    }


def whisper_config() -> dict:
    return {
        "model_path": (os.environ.get("WHISPER_MODEL_PATH") or "").strip(),
        "base_model": (os.environ.get("WHISPER_BASE_MODEL") or "openai/whisper-small").strip(),
    }


def admin_password() -> str:
    """公网部署时用于保护「模型/平台设置」接口的管理员密码；留空表示不启用鉴权（仅限本地开发）。"""
    return (os.environ.get("ADMIN_PASSWORD") or "").strip()


def rate_limit_per_minute() -> int:
    """每个 IP 每分钟允许的对话请求数；<=0 表示不限制。"""
    try:
        return max(0, int(os.environ.get("RATE_LIMIT_PER_MINUTE", "15")))
    except (TypeError, ValueError):
        return 15
