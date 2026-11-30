"""PDF 翻译引擎：封装 BabelDOC（沉浸式翻译团队开源）。

- 保留公式/图表/排版，输出 单语译文 PDF + 双语对照 PDF
- 以独立工作进程（scripts/babeldoc_worker.py）方式调用：babeldoc 的
  字体内嵌/PDF 清理步骤使用 multiprocessing spawn 子进程，在 Windows
  Web 服务器进程内会死锁；顶层脚本方式运行则一切正常（实测 33s 完成）
- 父进程读取 worker 的 stdout JSON 事件行回传进度，并施加总超时
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import tasks

ROOT = Path(__file__).resolve().parent.parent.parent
WORKER = ROOT / "scripts" / "babeldoc_worker.py"

# PyInstaller 打包模式：资源与编译器随包分发
FROZEN = getattr(sys, "frozen", False)
BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent if FROZEN else ROOT))

if FROZEN:
    # 打包模式：不再用脚本文件，改为 `软件本体 --babeldoc-worker <json>` 自路由
    WORKER_CMD = lambda payload: [sys.executable, "--babeldoc-worker", payload]
else:
    WORKER_CMD = lambda payload: [sys.executable, str(WORKER), payload]

# 单个 PDF 任务的总超时（秒）；babeldoc 内部已有分阶段超时，这里兜底
WORKER_TIMEOUT = 1800


def resolve_tectonic() -> Path:
    """定位 Tectonic 编译器：打包模式取随包资源，源码模式取 vendor/bin。"""
    if FROZEN:
        p = BUNDLE_DIR / "vendor" / "bin" / "tectonic.exe"
        if p.exists():
            return p
    return ROOT / "vendor" / "bin" / "tectonic.exe"


def _translate_pdf_sync(
    tid: str, input_path: Path, output_dir: Path, cfg: dict
) -> list[Path]:
    import shutil

    payload = {
        "input": str(input_path.resolve()),
        "output_dir": str(output_dir),
        "lang_in": cfg.get("source_lang", "English"),
        "lang_out": cfg.get("target_lang", "简体中文"),
        "model": cfg.get("model", ""),
        "base_url": cfg.get("base_url", ""),
        "api_key": cfg.get("api_key", ""),
        "concurrency": cfg.get("concurrency", 6),
    }

    env = {**os.environ, "HF_ENDPOINT": os.environ.get("HF_ENDPOINT", "https://hf-mirror.com")}
    proc = subprocess.Popen(
        WORKER_CMD(json.dumps(payload, ensure_ascii=False)),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        cwd=str(BUNDLE_DIR if FROZEN else ROOT),
        # 无控制台模式下避免弹出黑窗
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )

    watchdog = threading.Timer(WORKER_TIMEOUT, proc.kill)
    watchdog.daemon = True
    watchdog.start()

    result: dict | None = None
    errors: list[str] = []
    try:
        for line in proc.stdout:  # type: ignore[union-attr]
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue  # babeldoc 自身的日志输出
            etype = ev.get("type")
            if etype == "progress":
                tasks.set_progress(tid, float(ev["overall"]), ev.get("stage", ""))
            elif etype == "error":
                errors.append(str(ev.get("error")))
            elif etype == "result":
                result = ev
    finally:
        watchdog.cancel()

    code = proc.wait(timeout=30)
    if result is None:
        tail = (errors[-1] if errors else f"退出码 {code}")[:500]
        raise RuntimeError(f"PDF 翻译失败: {tail}")

    # 重命名为友好文件名
    stem = input_path.stem
    outputs: list[Path] = []
    for src, new_name in (
        (result.get("mono"), f"{stem}_中文译文.pdf"),
        (result.get("dual"), f"{stem}_双语对照.pdf"),
    ):
        if src and Path(src).exists():
            dest = output_dir / new_name
            Path(src).replace(dest)
            outputs.append(dest)
    if not outputs:
        raise RuntimeError("BabelDOC 未产出 PDF 文件")
    return outputs


async def translate_pdf(
    tid: str,
    input_path: Path,
    output_dir: Path,
    cfg: dict,
) -> list[Path]:
    """翻译单个 PDF，返回产物路径列表 [译文, 双语]。"""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    started = time.time()
    try:
        outputs = await asyncio.to_thread(
            _translate_pdf_sync, tid, input_path, output_dir, cfg
        )
        tasks.log(tid, f"BabelDOC 完成，用时 {time.time() - started:.0f} 秒")
        return outputs
    except subprocess.TimeoutExpired:
        raise RuntimeError("PDF 翻译超时（30 分钟）") from None


def warmup_async() -> None:
    """后台预热 BabelDOC 模型与字体（不阻塞启动）。"""
    import threading

    def _run() -> None:
        try:
            from babeldoc.assets.assets import warmup

            warmup()
        except Exception:  # noqa: BLE001 - 预热失败不致命，翻译时会按需下载
            pass

    threading.Thread(target=_run, daemon=True).start()
