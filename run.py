"""程序入口：启动本地服务并自动打开浏览器。"""
from __future__ import annotations

import socket
import sys
import threading
import time
import webbrowser
from urllib.request import urlopen

HOST = "127.0.0.1"
DEFAULT_PORT = 8765


def _is_running(port: int) -> bool:
    try:
        with urlopen(f"http://{HOST}:{port}/api/ping", timeout=0.8) as resp:
            return b'"ok"' in resp.read(200)
    except Exception:
        return False


def _free_port(start: int) -> int:
    for port in range(start, start + 30):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind((HOST, port))
            except OSError:
                continue
            return port
    raise RuntimeError("没有可用端口，请关闭占用 8765-8795 的程序后重试")


def main() -> None:
    from app import APP_NAME, __version__, paths

    log_file = paths.setup_logging()
    print(f"{APP_NAME} v{__version__}")
    print(f"数据目录: {paths.data_dir()}")
    print(f"日志文件: {log_file}")

    if _is_running(DEFAULT_PORT):
        url = f"http://{HOST}:{DEFAULT_PORT}"
        print(f"程序已在运行，正在打开界面: {url}")
        webbrowser.open(url)
        return

    import uvicorn

    from app.main import app

    port = _free_port(DEFAULT_PORT)
    url = f"http://{HOST}:{port}"
    print(f"服务地址: {url}  （关闭本窗口即退出程序）")

    def _open() -> None:
        time.sleep(1.2)
        try:
            webbrowser.open(url)
        except Exception:
            pass

    threading.Thread(target=_open, daemon=True).start()
    uvicorn.run(app, host=HOST, port=port, log_config=None, access_log=False,
                loop="asyncio", http="h11")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # noqa: BLE001
        print(f"启动失败: {exc}", file=sys.stderr)
        if sys.platform == "win32" and sys.stdin is not None and sys.stdin.isatty():
            input("按回车键退出...")
        raise
