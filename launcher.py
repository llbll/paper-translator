"""Paper Translator Windows 启动器（打包入口 / 本地开发也可用）。

打包模式（PyInstaller）：
    PaperTranslator.exe                 → 托盘常驻 + 自动打开浏览器
    PaperTranslator.exe --babeldoc-worker '<json>'
                                        → 引擎工作进程（由引擎自身启动）

源码模式：
    python launcher.py                  → 等价于 python server.py + 自动开浏览器
"""
import multiprocessing
import os
import socket
import sys
import threading
import webbrowser
from pathlib import Path


def _data_dir() -> Path:
    base = Path(
        os.environ.get("PAPER_DATA_DIR")
        or (Path(os.environ.get("LOCALAPPDATA", Path.home())) / "PaperTranslator")
    )
    base.mkdir(parents=True, exist_ok=True)
    return base


def _find_free_port(start: int = 8900) -> int:
    for port in range(start, start + 50):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return start


def _wait_http(port: int, timeout: float = 60.0) -> bool:
    import time

    deadline = time.time() + timeout
    while time.time() < deadline:
        with socket.socket() as s:
            s.settimeout(1)
            try:
                s.connect(("127.0.0.1", port))
                return True
            except OSError:
                time.sleep(0.3)
    return False


def _run_worker(payload_json: str) -> None:
    """BabelDOC 工作进程入口（打包模式自路由）。"""
    from app.core.babeldoc_worker_main import main

    main(payload_json)


def _serve(port: int) -> None:
    import uvicorn

    from app.routes import app as fastapi_app  # noqa: E402

    # log_config=None：跳过 uvicorn 的日志系统初始化（它会探测 stdout.isatty()），
    # 无控制台环境下更稳；日志已由 launcher 重定向到文件，异常由 Python 自身打印。
    uvicorn.run(fastapi_app, host="127.0.0.1", port=port, log_config=None)


def _tray(port: int) -> None:
    """托盘常驻（Windows）。"""
    try:
        import pystray
        from PIL import Image, ImageDraw
    except ImportError:
        return

    url = f"http://127.0.0.1:{port}"

    def on_open(icon, item) -> None:
        webbrowser.open(url)

    def on_exit(icon, item) -> None:
        icon.stop()
        os._exit(0)

    img = Image.new("RGB", (64, 64), (37, 99, 235))
    d = ImageDraw.Draw(img)
    d.rectangle([8, 26, 56, 34], fill="white")
    d.rectangle([8, 40, 40, 48], fill="white")
    d.polygon([(20, 10), (44, 10), (44, 26), (20, 26)], outline="white", width=3)

    menu = pystray.Menu(
        pystray.MenuItem("打开翻译界面", on_open, default=True),
        pystray.MenuItem("退出", on_exit),
    )
    pystray.Icon("PaperTranslator", img, "Paper Translator 论文翻译", menu).run()


def _redirect_streams(log_path: Path) -> None:
    """无控制台打包模式下 sys.stdout/stderr 为 None：
    uvicorn 日志初始化会调用 stdout.isatty() 直接崩溃。重定向到日志文件，
    既消除崩溃，也让后续错误有迹可查。
    """
    log = open(log_path, "a", encoding="utf-8", buffering=1)

    def _is_broken(stream) -> bool:
        if stream is None:
            return True
        try:
            return stream.fileno() == -1
        except (OSError, AttributeError, ValueError):
            return True

    if _is_broken(sys.stdout):
        sys.stdout = log
    if _is_broken(sys.stderr):
        sys.stderr = log


def main() -> None:
    multiprocessing.freeze_support()

    # 打包模式工作进程自路由（worker 由父进程提供 stdout 管道，无需重定向）
    if "--babeldoc-worker" in sys.argv:
        payload = sys.argv[sys.argv.index("--babeldoc-worker") + 1]
        _run_worker(payload)
        return

    # 数据目录必须先于 app 模块导入设定（config 在 import 时读取）
    data_dir = _data_dir()
    os.environ["PAPER_DATA_DIR"] = str(data_dir)
    os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
    _redirect_streams(data_dir / "launcher.log")

    port = _find_free_port(int(os.environ.get("PAPER_PORT", "8900")))
    (Path(os.environ["PAPER_DATA_DIR"]) / "port.txt").write_text(str(port), encoding="utf-8")

    # 自动打开浏览器（等服务就绪）
    threading.Thread(
        target=lambda: (_wait_http(port), webbrowser.open(f"http://127.0.0.1:{port}")),
        daemon=True,
    ).start()

    # 托盘在主线程（Windows 消息循环），服务在后台线程
    if getattr(sys, "frozen", False) or os.environ.get("PAPER_TRAY") == "1":
        tray_thread = threading.Thread(target=_tray, args=(port,), daemon=True)
        tray_thread.start()

    _serve(port)


if __name__ == "__main__":
    main()
