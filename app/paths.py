"""路径与运行环境：兼容源码运行和 PyInstaller 打包后的 exe。"""
from __future__ import annotations

import logging
import logging.handlers
import os
import shutil
import sys

APP_DIR_NAME = "HuiJi"


def resource_dir() -> str:
    """打包后为解包临时目录（_MEIPASS），源码运行时为项目根目录。"""
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(sys.executable)))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def exe_dir() -> str:
    """exe 所在目录（源码运行时为项目根目录）。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def data_dir() -> str:
    """用户数据目录：Windows 为 %APPDATA%\\HuiJi，其他系统为 ~/.huiji。"""
    d = os.environ.get("HUIJI_DATA_DIR")
    if not d:
        if sys.platform == "win32":
            base = os.environ.get("APPDATA") or os.path.expanduser("~")
            d = os.path.join(base, APP_DIR_NAME)
        else:
            d = os.path.join(os.path.expanduser("~"), ".huiji")
    os.makedirs(d, exist_ok=True)
    return d


def jobs_dir() -> str:
    d = os.path.join(data_dir(), "jobs")
    os.makedirs(d, exist_ok=True)
    return d


def static_dir() -> str:
    return os.path.join(resource_dir(), "app", "static")


def ffmpeg_path() -> str:
    """优先使用随程序分发的 ffmpeg，其次系统 PATH 中的 ffmpeg。"""
    exe_name = "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"
    candidates = [
        os.path.join(exe_dir(), exe_name),
        os.path.join(exe_dir(), "ffmpeg", "bin", exe_name),
        os.path.join(resource_dir(), exe_name),
        shutil.which("ffmpeg") or "",
    ]
    for c in candidates:
        if c and os.path.isfile(c):
            return c
    raise RuntimeError(
        "未找到 ffmpeg。请确认 ffmpeg.exe 与程序放在同一目录，或已安装 ffmpeg 并加入系统 PATH。"
    )


def setup_logging() -> str:
    log_dir = os.path.join(data_dir(), "logs")
    os.makedirs(log_dir, exist_ok=True)
    log_file = os.path.join(log_dir, "app.log")
    root = logging.getLogger()
    if root.handlers:
        return log_file
    root.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    fh = logging.handlers.RotatingFileHandler(
        log_file, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8"
    )
    fh.setFormatter(fmt)
    root.addHandler(fh)
    # 打包为无控制台窗口时 stdout 可能为 None
    if sys.stdout is not None and sys.stdout.isatty():
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        root.addHandler(sh)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    return log_file
