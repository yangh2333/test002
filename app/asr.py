"""语音识别客户端：调用 OpenAI 兼容的 /audio/transcriptions 接口。"""
from __future__ import annotations

import os
import time
from typing import List

import httpx


class ASRError(RuntimeError):
    pass


class _Retryable(Exception):
    def __init__(self, message: str, wait: float = 0.0):
        super().__init__(message)
        self.wait = wait


def _err_text(resp: httpx.Response) -> str:
    try:
        data = resp.json()
        if isinstance(data, dict):
            err = data.get("error")
            if isinstance(err, dict):
                return str(err.get("message") or err)
            if err:
                return str(err)
            if data.get("message"):
                return str(data["message"])
        return resp.text[:300]
    except Exception:
        return (resp.text or "")[:300]


def _parse_segments(data: dict, offset: float, fallback_len: float) -> List[dict]:
    segs: List[dict] = []
    raw = data.get("segments")
    if isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            text = str(item.get("text") or "").strip()
            if not text:
                continue
            try:
                start = float(item.get("start") or 0) + offset
                end = float(item.get("end") or 0) + offset
            except (TypeError, ValueError):
                start, end = offset, offset + fallback_len
            if end < start:
                end = start
            segs.append({"start": round(start, 2), "end": round(end, 2), "text": text})
    if not segs:
        text = str(data.get("text") or "").strip()
        if text:
            segs.append({"start": round(offset, 2),
                         "end": round(offset + fallback_len, 2), "text": text})
    return segs


class ASRClient:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.base_url = str(cfg.get("base_url") or "").rstrip("/")
        self.model = str(cfg.get("model") or "")
        self.api_key = str(cfg.get("api_key") or "")
        self.language = str(cfg.get("language") or "")
        self.timeout = httpx.Timeout(connect=20.0, read=900.0, write=120.0, pool=30.0)

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.api_key}"}

    def transcribe(self, path: str, offset: float, chunk_len: float) -> List[dict]:
        last_error = ""
        for attempt in range(4):
            try:
                return self._post_once(path, offset, chunk_len)
            except _Retryable as e:
                last_error = str(e)
                if attempt == 3:
                    break
                time.sleep(e.wait or (5 * (attempt + 1)))
        raise ASRError(last_error or "语音识别失败")

    def _post_once(self, path: str, offset: float, chunk_len: float) -> List[dict]:
        url = f"{self.base_url}/audio/transcriptions"
        data = {
            "model": self.model,
            "response_format": "verbose_json",
            "temperature": "0",
        }
        if self.language and self.language != "auto":
            data["language"] = self.language
        mime = "audio/mpeg" if path.lower().endswith(".mp3") else "audio/wav"

        try:
            with open(path, "rb") as fh:
                files = {"file": (os.path.basename(path), fh, mime)}
                resp = httpx.post(url, headers=self._headers(), data=data,
                                  files=files, timeout=self.timeout)
        except httpx.TimeoutException:
            raise _Retryable("语音识别请求超时（网络较慢或服务繁忙），正在重试")
        except httpx.HTTPError as e:
            raise _Retryable(f"无法连接语音识别服务：{e.__class__.__name__}（请检查网络与 Base URL）")

        if resp.status_code == 400 and "verbose_json" in data["response_format"]:
            # 部分服务不支持 verbose_json，退回 json 再试一次
            body = _err_text(resp).lower()
            if "response_format" in body or "verbose_json" in body:
                data["response_format"] = "json"
                try:
                    with open(path, "rb") as fh:
                        files = {"file": (os.path.basename(path), fh, mime)}
                        resp = httpx.post(url, headers=self._headers(), data=data,
                                          files=files, timeout=self.timeout)
                except httpx.HTTPError as e:
                    raise _Retryable(f"无法连接语音识别服务：{e.__class__.__name__}")

        if resp.status_code in (401, 403):
            raise ASRError("语音识别 API Key 无效或无权限，请在「设置」中重新填写")
        if resp.status_code == 404:
            raise ASRError("语音识别接口地址不存在，请检查 Base URL（应类似 https://api.xxx.com/v1）")
        if resp.status_code == 413:
            raise ASRError("音频分片体积过大被服务拒绝，请在设置中减小分片时长")
        if resp.status_code == 429:
            raise _Retryable("语音识别请求过于频繁（429），正在限速重试", wait=15)
        if resp.status_code >= 500:
            raise _Retryable(f"语音识别服务暂时不可用（{resp.status_code}），正在重试", wait=10)
        if resp.status_code >= 400:
            raise ASRError(f"语音识别失败（{resp.status_code}）：{_err_text(resp)}")

        try:
            payload = resp.json()
        except Exception:
            raise ASRError("语音识别返回内容不是 JSON，请确认接口地址与模型名称")
        if not isinstance(payload, dict):
            raise ASRError("语音识别返回格式异常")
        return _parse_segments(payload, offset, chunk_len)

    def test(self) -> dict:
        """探测服务可用性：GET /models，部分服务不支持时视为可用。"""
        url = f"{self.base_url}/models"
        try:
            resp = httpx.get(url, headers=self._headers(), timeout=httpx.Timeout(20.0))
        except httpx.HTTPError as e:
            raise ASRError(f"无法连接语音识别服务：{e.__class__.__name__}")
        if resp.status_code in (401, 403):
            raise ASRError("API Key 无效或无权限")
        if resp.status_code == 404:
            return {"ok": True, "message": "接口可达（该服务未提供模型列表，将在转写时校验）"}
        if resp.status_code >= 400:
            raise ASRError(f"服务返回 {resp.status_code}：{_err_text(resp)}")
        return {"ok": True, "message": "语音识别服务连通"}
