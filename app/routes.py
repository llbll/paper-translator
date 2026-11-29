"""FastAPI 路由：任务创建/查询/文件下载/配置管理 + 静态前端。"""
from __future__ import annotations

import asyncio
import shutil
import sys
import uuid
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .core import arxiv as arxiv_mod
from .core import config as config_mod
from .core import engine_pdf, engine_latex
from .core import tasks
from .core import translator as translator_mod
from .core.translator import Translator

FROZEN = getattr(sys, "frozen", False)
if FROZEN:
    ROOT = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
else:
    ROOT = Path(__file__).resolve().parent.parent  # app/ 的上一级 = 项目根目录
UPLOAD_DIR = config_mod.DATA_DIR / ".cache" / "uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="论文翻译工具")

# 浏览器插件 / 本地工具页跨域访问
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------------------------------------------------------------- 任务执行壳

async def _run_latex(tid: str, source: str, cfg: dict, output_mode: str = "full") -> None:
    tasks.update(tid, status="running")
    try:
        await engine_latex.run_latex_task(tid, source, cfg=cfg, output_mode=output_mode)
    except Exception as e:  # noqa: BLE001
        tasks.update(tid, status="error", error=str(e))
        tasks.log(tid, f"任务失败: {e}")


async def _run_pdf(tid: str, input_path: Path, cfg: dict) -> None:
    tasks.update(tid, status="running")
    try:
        if (cfg.get("protocol") or "openai") != "openai":
            raise RuntimeError(
                "PDF 翻译引擎（BabelDOC）暂只支持「OpenAI 兼容」协议，"
                "请在设置中切换协议后再试（LaTeX 路线支持全部三种协议）"
            )
        tasks.set_progress(tid, 1, "检查 API 连通性…")
        await engine_latex.preflight_llm(cfg)
        output_dir = Path(cfg["output_dir"]) / tid
        outputs = await engine_pdf.translate_pdf(tid, input_path, output_dir, cfg)
        for p in outputs:
            tasks.add_result(tid, p.name, str(p), "pdf")
        tasks.set_progress(tid, 100, "完成")
        tasks.update(tid, status="done")
    except Exception as e:  # noqa: BLE001
        tasks.update(tid, status="error", error=str(e))
        tasks.log(tid, f"任务失败: {e}")


# ---------------------------------------------------------------- 任务 API

@app.post("/api/tasks")
async def create_task(
    type: str = "arxiv",
    source: str = "",
    output_mode: str = "full",
    file: UploadFile | None = None,
):
    """创建翻译任务。

    type: arxiv | latex | pdf
    source: arXiv 链接/ID 或本地路径（file 未传时必填）
    output_mode: full（译文+原文+对照）| zh（仅译文），仅 LaTeX 路线有效
    file: 上传的 .pdf / .zip / .tar.gz / .tex
    """
    cfg = config_mod.load()
    if not cfg.get("api_key"):
        raise HTTPException(400, "请先在设置中填写 API Key")
    if output_mode not in ("full", "zh"):
        output_mode = "full"

    if file is not None:
        suffix = Path(file.filename or "upload.bin").suffix.lower()
        if type == "pdf" and suffix != ".pdf":
            raise HTTPException(400, "PDF 翻译任务请上传 .pdf 文件")
        if type in ("latex", "arxiv") and suffix not in (".zip", ".tar", ".gz", ".tgz", ".tex"):
            raise HTTPException(400, "LaTeX 翻译请上传 .zip/.tar.gz/.tex 文件")
        dest = UPLOAD_DIR / f"{uuid.uuid4().hex[:8]}_{Path(file.filename).name}"
        with open(dest, "wb") as f:
            shutil.copyfileobj(file.file, f)

        if type == "pdf":
            task = tasks.create("pdf", file.filename)
            asyncio.create_task(_run_pdf(task["id"], dest, cfg))
        else:
            task = tasks.create("latex", file.filename)
            asyncio.create_task(_run_latex(task["id"], str(dest), cfg, output_mode))
        return task

    if not source.strip():
        raise HTTPException(400, "请填写 arXiv 链接/ID 或上传文件")

    source = source.strip()
    if type == "pdf":
        p = Path(source)
        if not p.exists() or p.suffix.lower() != ".pdf":
            raise HTTPException(400, f"PDF 文件不存在或类型不符: {source}")
        task = tasks.create("pdf", p.name)
        asyncio.create_task(_run_pdf(task["id"], p, cfg))
        return task

    # arxiv / latex 统一走 latex 流水线
    try:
        arxiv_mod.normalize_arxiv_id(source)
    except ValueError:
        if not Path(source).exists():
            raise HTTPException(400, "不是有效的 arXiv 链接/ID，也不是存在的本地文件")
    task = tasks.create("latex", source[:60])
    asyncio.create_task(_run_latex(task["id"], source, cfg, output_mode))
    return task


@app.get("/api/tasks")
async def list_tasks():
    return tasks.list_all()


@app.get("/api/tasks/{tid}")
async def get_task(tid: str):
    t = tasks.get(tid)
    if not t:
        raise HTTPException(404, "任务不存在")
    return t


@app.delete("/api/tasks/{tid}")
async def delete_task(tid: str):
    t = tasks.get(tid)
    if not t:
        raise HTTPException(404, "任务不存在")
    if t["status"] in ("queued", "running"):
        raise HTTPException(400, "任务运行中，无法删除")
    tasks.remove(tid)
    return {"ok": True}


@app.get("/api/tasks/{tid}/files/{name}")
async def task_file(tid: str, name: str):
    """下载/预览任务产物。仅允许 results 中登记过的文件名。"""
    t = tasks.get(tid)
    if not t:
        raise HTTPException(404, "任务不存在")
    result = next((r for r in t["results"] if r["name"] == name), None)
    if not result:
        raise HTTPException(404, "文件不存在")

    path = Path(result["path"])
    if not path.exists():
        raise HTTPException(404, "文件已被清理")

    media = {
        ".pdf": "application/pdf",
        ".html": "text/html",
        ".zip": "application/zip",
    }
    suffix = path.suffix.lower()
    if suffix == ".zip":
        return FileResponse(path, filename=name)
    if suffix == ".html":
        return FileResponse(path, media_type="text/html")
    return FileResponse(path, media_type=media.get(suffix, "application/octet-stream"))


@app.post("/api/models")
async def list_models(body: dict | None = None):
    """按协议拉取服务商的可用模型列表。

    body 可传 {base_url, api_key, protocol}（用表单当前值，便于保存前验证）；
    缺省回退到已保存配置。
    """
    body = body or {}
    patch = {
        k: body[k]
        for k in ("base_url", "api_key", "protocol")
        if body.get(k)
    }
    if not patch.get("api_key") and not config_mod.load().get("api_key"):
        raise HTTPException(400, "请先填写 API Key")
    try:
        ids = await translator_mod.list_available_models(patch)
        return {"ok": True, "models": ids}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"获取模型列表失败: {e}")

# ---------------------------------------------------------------- 配置 API

@app.get("/api/config")
async def get_config():
    return {
        "config": config_mod.masked(),
        "tectonic_ready": (ROOT / "vendor" / "bin" / "tectonic.exe").exists(),
    }


@app.post("/api/config")
async def save_config(patch: dict):
    if "api_key" in patch and patch["api_key"] in ("", None) :
        # 前端把脱敏 key 原样传回时不覆盖真实 key
        patch.pop("api_key")
    cfg = config_mod.save(patch)
    return config_mod.masked(cfg)


@app.post("/api/config/test")
async def test_config():
    cfg = config_mod.load()
    if not cfg.get("api_key"):
        return JSONResponse({"ok": False, "error": "未配置 API Key"})
    tr = Translator(cfg=cfg)
    return await tr.test_connection()


# ---------------------------------------------------------------- 静态前端

app.mount("/", StaticFiles(directory=str(ROOT / "app" / "web"), html=True), name="web")
