"""任务管理：注册 / 进度 / 日志 / 历史（json 持久化）。

任务在 FastAPI 进程内以 asyncio 任务执行；崩溃恢复不做（重启丢运行态，历史保留）。
历史文件跟随数据目录（云部署时持久化）。
"""
from __future__ import annotations

import json
import threading
import time
import uuid
from typing import Any, Callable

from . import config as config_mod

HISTORY = config_mod.DATA_DIR / ".cache" / "tasks.json"

# status: queued | running | done | error
TASKS: dict[str, dict[str, Any]] = {}
_LOCK = threading.Lock()
# 一次性脚本置 False，避免污染服务端任务历史
PERSIST_ENABLED = True


def _persist() -> None:
    if not PERSIST_ENABLED:
        return
    HISTORY.parent.mkdir(parents=True, exist_ok=True)
    # 合并写入：保留文件中其他进程的记录，内存中同 id 的以内存为准
    try:
        existing = json.loads(HISTORY.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        existing = {}
    merged = dict(existing)
    for tid, t in TASKS.items():
        merged[tid] = {k: v for k, v in t.items() if k != "cancel"}
    HISTORY.write_text(
        json.dumps(merged, ensure_ascii=False, indent=1), encoding="utf-8"
    )


def _load_history() -> None:
    if HISTORY.exists() and not TASKS:
        try:
            data = json.loads(HISTORY.read_text(encoding="utf-8"))
            for tid, t in data.items():
                if t.get("status") in ("queued", "running"):
                    t["status"] = "error"
                    t["error"] = "服务重启，任务中断"
            TASKS.update(data)
        except Exception:  # noqa: BLE001
            pass


_load_history()


def create(
    task_type: str,
    title: str,
    options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    tid = uuid.uuid4().hex[:12]
    task = {
        "id": tid,
        "type": task_type,
        "title": title,
        "status": "queued",
        "progress": 0.0,
        "message": "",
        "log": [],
        "results": [],  # [{name, path, kind: pdf|html|zip|tex}]
        "options": options or {},
        "created": time.time(),
        "updated": time.time(),
    }
    with _LOCK:
        TASKS[tid] = task
        _persist()
    return task


def get(tid: str) -> dict[str, Any] | None:
    return TASKS.get(tid)


def remove(tid: str) -> None:
    with _LOCK:
        TASKS.pop(tid, None)
        _persist()


def list_all(limit: int = 50) -> list[dict[str, Any]]:
    tasks = sorted(TASKS.values(), key=lambda t: t["created"], reverse=True)
    return tasks[:limit]


def update(tid: str, **fields: Any) -> None:
    with _LOCK:
        t = TASKS.get(tid)
        if not t:
            return
        t.update(fields)
        t["updated"] = time.time()
        _persist()


def log(tid: str, message: str) -> None:
    """追加一行日志（含时间戳），并作为最新 message 展示。"""
    line = f"[{time.strftime('%H:%M:%S')}] {message}"
    with _LOCK:
        t = TASKS.get(tid)
        if not t:
            return
        t["log"].append(line)
        # 限制日志长度，防止大任务撑爆
        if len(t["log"]) > 400:
            t["log"] = t["log"][-300:]
        t["message"] = message
        t["updated"] = time.time()
        _persist()


def set_progress(tid: str, pct: float, message: str | None = None) -> None:
    fields: dict[str, Any] = {"progress": round(min(max(pct, 0.0), 100.0), 1)}
    if message:
        fields["message"] = message
    update(tid, **fields)


def add_result(tid: str, name: str, path: str, kind: str) -> None:
    with _LOCK:
        t = TASKS.get(tid)
        if not t:
            return
        t["results"].append({"name": name, "path": path, "kind": kind})
        t["updated"] = time.time()
        _persist()


def progress_cb(tid: str, scale: float = 100.0, prefix: str = "") -> Callable[[int, int], None]:
    """生成 (done, total) → 进度更新 的回调。scale<100 时只占任务总进度的一部分。"""

    def cb(done: int, total: int) -> None:
        if total <= 0:
            return
        set_progress(tid, done / total * scale, prefix + f"{done}/{total}")

    return cb
