"""HTTP 接口：本地 Web 界面 + 任务 API。"""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import threading
import time
import uuid
from typing import Optional
from urllib.parse import quote

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import APP_NAME, __version__, paths
from .asr import ASRError, ASRClient
from .audio import AUDIO_EXTS, fmt_srt_time
from .config import ConfigStore
from .jobs import JobManager
from .summarize import LLMError, chat

config = ConfigStore()
manager = JobManager(config)

app = FastAPI(title=APP_NAME, version=__version__, docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=paths.static_dir()), name="static")


@app.get("/")
def index():
    return FileResponse(os.path.join(paths.static_dir(), "index.html"))


@app.get("/api/ping")
def ping():
    return {"ok": True, "name": APP_NAME, "version": __version__}


@app.get("/api/state")
def state():
    data = config.public()
    data["jobs"] = manager.list()
    data["stats"] = manager.stats()
    data["version"] = __version__
    data["data_dir"] = paths.data_dir()
    return data


@app.post("/api/config")
def update_config(patch: dict):
    config.update(patch)
    return config.public()


@app.post("/api/config/test")
def test_config(body: dict):
    target = (body or {}).get("target")
    try:
        if target == "asr":
            cfg = config.get("asr")
            if not cfg.get("api_key"):
                raise ASRError("请先填写语音识别 API Key 并保存")
            result = ASRClient(cfg).test()
            return {"ok": True, "message": result.get("message", "连接正常")}
        if target == "llm":
            cfg = config.get("llm")
            if not cfg.get("api_key"):
                raise LLMError("请先填写大模型 API Key 并保存")
            reply = chat(cfg, [{"role": "user", "content": "只回复两个字：正常"}],
                         max_tokens=16)
            return {"ok": True, "message": f"连接正常，模型回复：{reply.strip()[:40]}"}
        raise HTTPException(400, "未知的测试目标")
    except (ASRError, LLMError) as e:
        return JSONResponse({"ok": False, "message": str(e)}, status_code=200)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"ok": False, "message": f"测试失败：{e}"}, status_code=200)


@app.get("/api/jobs")
def list_jobs():
    return {"jobs": manager.list()}


@app.get("/api/jobs/{jid}")
def get_job(jid: str, light: int = 0):
    job = manager.public(jid, light=bool(light))
    if not job:
        raise HTTPException(404, "任务不存在")
    return job


def _save_upload(file: UploadFile) -> str:
    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in AUDIO_EXTS:
        raise HTTPException(400, f"不支持的文件类型：{ext or '未知'}")
    upload_dir = os.path.join(paths.data_dir(), "uploads")
    os.makedirs(upload_dir, exist_ok=True)
    dest = os.path.join(upload_dir, f"{uuid.uuid4().hex}{ext}")
    with open(dest, "wb") as out:
        while True:
            chunk = file.file.read(4 * 1024 * 1024)
            if not chunk:
                break
            out.write(chunk)
    return dest


@app.post("/api/jobs")
async def create_job(
    file: Optional[UploadFile] = File(None),
    path: str = Form(""),
    title: str = Form(""),
    language: str = Form("zh"),
    chunk_seconds: int = Form(600),
):
    source = (path or "").strip().strip('"')
    upload_name = ""
    if file is not None and file.filename:
        upload_name = file.filename
        source = await asyncio.to_thread(_save_upload, file)
    if not source:
        raise HTTPException(400, "请选择音频文件或填写本机文件路径")
    ext = os.path.splitext(source)[1].lower()
    if ext and ext not in AUDIO_EXTS:
        raise HTTPException(400, f"不支持的文件类型：{ext}")
    if chunk_seconds not in (300, 600, 900, 1200):
        chunk_seconds = 600
    if not (title or "").strip() and upload_name:
        title = os.path.splitext(os.path.basename(upload_name))[0]
    try:
        brief = manager.create(source, title=title or None,
                               options={"language": language or "zh",
                                        "chunk_seconds": chunk_seconds})
    except FileNotFoundError as e:
        raise HTTPException(400, str(e))
    return {"job": brief}


@app.post("/api/pick-file")
async def pick_file():
    path = await asyncio.to_thread(_pick_file_dialog)
    return {"path": path or ""}


def _pick_file_dialog() -> str:
    if sys.platform == "win32":
        script = (
            "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8;"
            "Add-Type -AssemblyName System.Windows.Forms;"
            "$d = New-Object System.Windows.Forms.OpenFileDialog;"
            "$d.Title = '选择录音或视频文件';"
            "$d.Filter = '音频/视频|*.mp3;*.wav;*.m4a;*.aac;*.flac;*.ogg;*.wma;*.amr;*.mp4;*.mkv;*.mov;*.avi;*.webm|所有文件|*.*';"
            "if ($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) "
            "{ [Console]::Out.Write($d.FileName) }"
        )
        try:
            p = subprocess.run(["powershell", "-NoProfile", "-STA", "-Command", script],
                               capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=600,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return (p.stdout or "").strip()
        except Exception:
            return ""
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        p = filedialog.askopenfilename(title="选择录音或视频文件")
        root.destroy()
        return p or ""
    except Exception:
        return ""


@app.post("/api/jobs/{jid}/cancel")
def cancel_job(jid: str):
    manager.cancel(jid)
    return {"ok": True}


@app.post("/api/jobs/{jid}/retry")
def retry_job(jid: str):
    try:
        return {"job": manager.retry(jid)}
    except KeyError:
        raise HTTPException(404, "任务不存在")
    except RuntimeError as e:
        raise HTTPException(400, str(e))


@app.post("/api/jobs/{jid}/summarize")
def regenerate(jid: str):
    try:
        return {"job": manager.regenerate_summary(jid)}
    except KeyError:
        raise HTTPException(404, "任务不存在")
    except RuntimeError as e:
        raise HTTPException(400, str(e))


@app.put("/api/jobs/{jid}/transcript")
def update_transcript(jid: str, body: dict):
    text = str((body or {}).get("text") or "")
    try:
        manager.update_transcript(jid, text)
    except KeyError:
        raise HTTPException(404, "任务不存在")
    except RuntimeError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "word_count": len(text)}


@app.delete("/api/jobs/{jid}")
def delete_job(jid: str):
    job = manager.get(jid)
    if not job:
        raise HTTPException(404, "任务不存在")
    manager.cancel(jid)
    manager.remove(jid)
    src = job.get("source_path") or ""
    upload_dir = os.path.join(paths.data_dir(), "uploads")
    if src and os.path.abspath(src).startswith(os.path.abspath(upload_dir)):
        try:
            os.remove(src)
        except OSError:
            pass
    return {"ok": True}


@app.get("/api/jobs/{jid}/export")
def export_job(jid: str, format: str = "md"):
    job = manager.get(jid)
    if not job:
        raise HTTPException(404, "任务不存在")
    title = job.get("title") or "会议纪要"
    safe_name = "".join(c for c in title if c not in '\\/:*?"<>|').strip() or "会议纪要"
    if format == "txt":
        body = job.get("transcript") or ""
        suffix, mime = ".txt", "text/plain; charset=utf-8"
    elif format == "srt":
        lines = []
        for i, seg in enumerate(job.get("segments") or [], start=1):
            lines.append(str(i))
            lines.append(f"{fmt_srt_time(seg['start'])} --> {fmt_srt_time(seg['end'])}")
            lines.append(seg["text"])
            lines.append("")
        body = "\n".join(lines)
        suffix, mime = ".srt", "text/plain; charset=utf-8"
    else:
        body = job.get("summary") or job.get("transcript") or ""
        suffix, mime = ".md", "text/markdown; charset=utf-8"
    if not body:
        raise HTTPException(400, "内容为空，暂无可导出的结果")
    filename = quote(safe_name + suffix)
    headers = {"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"}
    return Response(content=body.encode("utf-8"), media_type=mime, headers=headers)


@app.post("/api/open-folder")
def open_folder(body: dict):
    target = (body or {}).get("path") or paths.data_dir()
    target = os.path.abspath(target)
    if not os.path.exists(target):
        raise HTTPException(400, "路径不存在")
    try:
        if sys.platform == "win32":
            if os.path.isfile(target):
                subprocess.Popen(["explorer", "/select,", target])
            else:
                os.startfile(target)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", target])
        else:
            subprocess.Popen(["xdg-open", target])
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"无法打开目录：{e}")
    return {"ok": True}


@app.get("/api/jobs/{jid}/source")
def open_source(jid: str):
    job = manager.get(jid)
    if not job:
        raise HTTPException(404, "任务不存在")
    src = job.get("source_path")
    if not src or not os.path.exists(src):
        raise HTTPException(400, "源文件不存在")
    return open_folder({"path": src})


@app.post("/api/quit")
def quit_app():
    def _stop():
        time.sleep(0.5)
        os._exit(0)

    threading.Thread(target=_stop, daemon=True).start()
    return {"ok": True}
