"""可选的 Whisper 微调模型语音转写（懒加载，未安装依赖时不影响主服务）。"""
from __future__ import annotations

import io

import settings

_WHISPER = None
_WHISPER_ERROR = None


def is_ready() -> bool:
    cfg = settings.whisper_config()
    return bool(cfg["model_path"])


def model_label() -> str:
    path = settings.whisper_config()["model_path"]
    if not path:
        return ""
    name = path.replace("\\", "/").rstrip("/").split("/")[-1]
    return f"Whisper 微调模型（{name}）"


def get_whisper():
    global _WHISPER, _WHISPER_ERROR
    if _WHISPER is not None:
        return _WHISPER
    cfg = settings.whisper_config()
    if not cfg["model_path"]:
        raise RuntimeError("未配置 WHISPER_MODEL_PATH，请填入微调模型 final 文件夹路径后重启服务")
    try:
        import numpy as np
        import soundfile as sf
        import torch
        from transformers import WhisperForConditionalGeneration, WhisperProcessor

        processor = WhisperProcessor.from_pretrained(cfg["base_model"], language="chinese", task="transcribe")
        model = WhisperForConditionalGeneration.from_pretrained(cfg["model_path"])
        model.config.forced_decoder_ids = None
        _WHISPER = (processor, model, sf, torch, np)
        return _WHISPER
    except Exception as exc:
        _WHISPER_ERROR = str(exc)
        raise RuntimeError(f"加载 Whisper 模型失败：{exc}") from exc


def transcribe_audio_bytes(data: bytes) -> str:
    if not data:
        raise RuntimeError("没有收到音频数据")
    processor, model, sf, torch, np = get_whisper()
    audio, sr = sf.read(io.BytesIO(data), dtype="float32")
    if getattr(audio, "ndim", 1) > 1:
        audio = audio.mean(axis=1)
    if sr != 16000:
        # 简单线性重采样到 16k，避免额外依赖 librosa
        x = np.linspace(0, len(audio) - 1, int(len(audio) * 16000 / sr))
        audio = np.interp(x, np.arange(len(audio)), audio).astype("float32")
    inputs = processor.feature_extractor(audio, sampling_rate=16000, return_tensors="pt")
    with torch.no_grad():
        ids = model.generate(**inputs)
    return processor.tokenizer.batch_decode(ids, skip_special_tokens=True)[0].strip()
