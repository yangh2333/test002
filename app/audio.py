"""音频处理：读取时长、转码并切分为适合上传的分片。"""
from __future__ import annotations

import os
import re
import subprocess
import threading
from typing import Callable, List, Optional

from .paths import ffmpeg_path

_DUR_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_OUT_TIME_RE = re.compile(r"out_time=(\d+):(\d+):(\d+(?:\.\d+)?)")

AUDIO_EXTS = {
    ".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".oga", ".opus", ".wma",
    ".amr", ".aiff", ".aif", ".mp4", ".mkv", ".mov", ".avi", ".webm", ".ts", ".flv",
}


def _run_probe(src: str) -> str:
    ff = ffmpeg_path()
    p = subprocess.run(
        [ff, "-hide_banner", "-nostdin", "-i", src],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    return (p.stderr or "") + "\n" + (p.stdout or "")


def probe_duration(src: str) -> float:
    out = _run_probe(src)
    m = _DUR_RE.search(out)
    if not m:
        raise RuntimeError("无法识别音频时长，文件可能损坏或不是支持的音视频格式")
    seconds = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    if seconds <= 0:
        raise RuntimeError("音频时长为 0，文件可能为空")
    return seconds


def probe_info(src: str) -> dict:
    out = _run_probe(src)
    info = {"has_audio": "Audio:" in out, "duration": None}
    m = _DUR_RE.search(out)
    if m:
        info["duration"] = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    return info


def _clean_dir(path: str) -> None:
    for name in os.listdir(path):
        try:
            os.remove(os.path.join(path, name))
        except OSError:
            pass


def extract_chunks(
    src: str,
    out_dir: str,
    segment_seconds: int,
    duration: Optional[float] = None,
    on_progress: Optional[Callable[[float], None]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> List[str]:
    """用一次 ffmpeg 处理把任意格式音频转成 16k 单声道并按固定时长切分。

    返回按顺序排列的分片文件列表。
    """
    os.makedirs(out_dir, exist_ok=True)
    _clean_dir(out_dir)
    ff = ffmpeg_path()
    base = [
        ff, "-hide_banner", "-nostdin", "-y", "-i", src,
        "-vn", "-sn", "-dn", "-map", "0:a:0", "-ac", "1", "-ar", "16000",
    ]
    tail = [
        "-f", "segment", "-segment_time", str(int(segment_seconds)),
        "-reset_timestamps", "1", "-progress", "pipe:1", "-nostats",
    ]
    # 优先 mp3（体积小、识别接口普遍支持），失败时退回 wav
    attempts = [
        (["-c:a", "libmp3lame", "-b:a", "64k"], "part_%04d.mp3"),
        (["-c:a", "pcm_s16le"], "part_%04d.wav"),
    ]
    last_log = ""
    for extra, pattern in attempts:
        _clean_dir(out_dir)
        cmd = base + extra + tail + [os.path.join(out_dir, pattern)]
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
        )
        err_lines: List[str] = []

        def _drain():
            try:
                for line in proc.stderr:  # type: ignore[union-attr]
                    err_lines.append(line)
                    if len(err_lines) > 200:
                        del err_lines[:100]
            except Exception:
                pass

        t = threading.Thread(target=_drain, daemon=True)
        t.start()
        canceled = False
        try:
            for line in proc.stdout:  # type: ignore[union-attr]
                if cancel_event is not None and cancel_event.is_set():
                    canceled = True
                    proc.kill()
                    break
                m = _OUT_TIME_RE.search(line)
                if m and duration and on_progress:
                    cur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
                    on_progress(max(0.0, min(1.0, cur / duration)))
            proc.wait()
        finally:
            t.join(timeout=2)
        if canceled:
            raise InterruptedError("任务已取消")
        if proc.returncode == 0:
            files = sorted(
                os.path.join(out_dir, n) for n in os.listdir(out_dir)
                if n.lower().endswith((".mp3", ".wav"))
            )
            if not files:
                raise RuntimeError("音频切分为空，文件可能没有音轨")
            if on_progress:
                on_progress(1.0)
            return files
        last_log = "".join(err_lines[-30:])
        if "Unknown encoder" not in last_log and "libmp3lame" not in last_log:
            break
    raise RuntimeError("音频转码失败：\n" + last_log.strip()[-800:])


def fmt_hms(seconds: float) -> str:
    seconds = max(0, int(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def fmt_srt_time(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    ms = int(round((seconds - int(seconds)) * 1000))
    h, rem = divmod(int(seconds), 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"
