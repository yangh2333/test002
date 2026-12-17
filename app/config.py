"""配置读写：语音识别（OpenAI 兼容接口）与大模型（OpenAI 兼容接口）。"""
from __future__ import annotations

import copy
import json
import os
import threading

from . import paths

DEFAULTS = {
    "asr": {
        "base_url": "https://api.siliconflow.cn/v1",
        "api_key": "",
        "model": "FunAudioLLM/SenseVoiceSmall",
        "language": "zh",
        "chunk_seconds": 600,
        "concurrency": 3,
    },
    "llm": {
        "base_url": "https://api.deepseek.com/v1",
        "api_key": "",
        "model": "deepseek-chat",
        "wire_api": "chat",
        "temperature": 0.3,
        "window_chars": 6000,
        "concurrency": 2,
        "max_tokens": 4000,
    },
}

ASR_PRESETS = [
    {"name": "硅基流动 SiliconFlow", "base_url": "https://api.siliconflow.cn/v1",
     "model": "FunAudioLLM/SenseVoiceSmall"},
    {"name": "OpenAI Whisper", "base_url": "https://api.openai.com/v1", "model": "whisper-1"},
    {"name": "Groq Whisper", "base_url": "https://api.groq.com/openai/v1", "model": "whisper-large-v3"},
    {"name": "自定义", "base_url": "", "model": ""},
]

LLM_PRESETS = [
    {"name": "DeepSeek", "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat",
     "wire_api": "chat"},
    {"name": "通义千问 DashScope", "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
     "model": "qwen-plus", "wire_api": "chat"},
    {"name": "Kimi Moonshot", "base_url": "https://api.moonshot.cn/v1", "model": "moonshot-v1-32k",
     "wire_api": "chat"},
    {"name": "智谱 GLM", "base_url": "https://open.bigmodel.cn/api/paas/v4", "model": "glm-4-plus",
     "wire_api": "chat"},
    {"name": "OpenAI", "base_url": "https://api.openai.com/v1", "model": "gpt-4o-mini",
     "wire_api": "chat"},
    {"name": "Codex 网关（Responses）", "base_url": "",
     "model": "gpt-5-codex", "wire_api": "responses"},
    {"name": "自定义", "base_url": "", "model": ""},
]


def _deep_merge(base: dict, patch: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (patch or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


class ConfigStore:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._path = os.path.join(paths.data_dir(), "config.json")
        self._data = self._load()

    def _load(self) -> dict:
        data = copy.deepcopy(DEFAULTS)
        if os.path.isfile(self._path):
            try:
                with open(self._path, "r", encoding="utf-8") as f:
                    data = _deep_merge(data, json.load(f))
            except Exception:
                pass
        return data

    def _save(self) -> None:
        tmp = self._path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self._data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self._path)

    def get(self, section: str) -> dict:
        with self._lock:
            return copy.deepcopy(self._data.get(section, {}))

    def update(self, patch: dict) -> None:
        with self._lock:
            for section in ("asr", "llm"):
                if section in (patch or {}):
                    incoming = dict(patch[section])
                    clear = bool(incoming.pop("clear_key", False))
                    key = incoming.pop("api_key", None)
                    merged = _deep_merge(self._data.get(section, {}), incoming)
                    if clear:
                        merged["api_key"] = ""
                    elif key:
                        merged["api_key"] = str(key).strip()
                    self._data[section] = merged
            self._save()

    def public(self) -> dict:
        """给前端的配置：Key 只返回是否已设置。"""
        with self._lock:
            out = {}
            for section in ("asr", "llm"):
                cfg = copy.deepcopy(self._data.get(section, {}))
                key = cfg.pop("api_key", "")
                cfg["has_key"] = bool(key)
                out[section] = cfg
            return {"config": out, "presets": {"asr": ASR_PRESETS, "llm": LLM_PRESETS}}
