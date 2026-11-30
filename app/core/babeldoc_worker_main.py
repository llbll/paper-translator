"""BabelDOC 工作进程主逻辑（源码模式与打包模式共用）。

源码模式：scripts/babeldoc_worker.py 作为入口脚本调用。
打包模式：PaperTranslator.exe --babeldoc-worker <json> 由启动器路由到此。
输出协议：stdout 逐行 JSON 事件（progress / error / result）。
"""
import faulthandler
import json
import multiprocessing
import sys
from pathlib import Path

# 诊断兜底：5 分钟未完成则把全线程堆栈写入文件（不退出）
STACK_FILE = Path(__file__).resolve().parent.parent / ".cache" / "worker_stack.txt"
STACK_FILE.parent.mkdir(parents=True, exist_ok=True)
faulthandler.dump_traceback_later(300, file=open(STACK_FILE, "w", encoding="utf-8"))


def _silence_multiprocessing() -> None:
    """无控制台打包模式下，babeldoc 内部 multiprocessing 子进程会弹黑窗。

    multiprocessing.popen_spawn_win32 调用 `_winapi.CreateProcess` 时
    creationflags 硬编码为 0；这里包装该调用，注入 CREATE_NO_WINDOW。
    """
    if sys.platform != "win32":
        return
    import subprocess

    import multiprocessing.popen_spawn_win32 as spawn_mod

    if getattr(spawn_mod, "_paper_translator_patched", False):
        return
    real_winapi = spawn_mod._winapi
    orig_create = real_winapi.CreateProcess

    def quiet_create_process(app_name, cmd_line, proc_attrs, thread_attrs, inherit, flags, env, cwd, startup_info):
        return orig_create(
            app_name, cmd_line, proc_attrs, thread_attrs, inherit,
            flags | subprocess.CREATE_NO_WINDOW, env, cwd, startup_info,
        )

    class _WinapiProxy:
        """只覆盖 CreateProcess，其余属性透传——作用域限于 multiprocessing spawn。"""
        CreateProcess = staticmethod(quiet_create_process)

        def __getattr__(self, name):
            return getattr(real_winapi, name)

    spawn_mod._winapi = _WinapiProxy()
    spawn_mod._paper_translator_patched = True


STAGE_ZH = {
    "Parse PDF": "解析 PDF",
    "DetectScannedFile": "检测扫描件",
    "Parse Page Layout": "版面分析",
    "Translate Paragraphs": "翻译段落",
    "Typesetting": "排版",
    "Save PDF": "保存 PDF",
}


def emit(obj: dict) -> None:
    print(json.dumps(obj, ensure_ascii=False), flush=True)


def patch_babeldoc_save() -> None:
    """跳过 fontTools 字体子集化与子进程式保存。

    大 CJK 字体（15-25MB）的纯 Python 子集化需数分钟 CPU。此处：
    - 子集化整体跳过（产物大几 MB，换回几十秒速度）
    - 保存改为进程内 pymupdf 直存（原生 C 实现，秒级），失败回退 clean=False
    """
    import pymupdf

    from babeldoc.format.pdf.document_il.backend import pdf_creater

    def no_subset(pdf, translation_config, tag=""):
        return pdf

    def inline_save(
        pdf,
        output_path,
        translation_config,
        garbage: int = 1,
        deflate: bool = True,
        clean: bool = True,
        deflate_fonts: bool = True,
        linear: bool = False,
        timeout: int = 120,
        tag: str = "",
    ) -> bool:
        try:
            pdf.save(
                output_path,
                garbage=garbage,
                deflate=deflate,
                clean=clean,
                deflate_fonts=deflate_fonts,
                linear=linear,
            )
            return True
        except Exception:  # noqa: BLE001
            try:
                pdf.save(
                    output_path,
                    garbage=garbage,
                    deflate=deflate,
                    clean=False,
                    deflate_fonts=deflate_fonts,
                    linear=linear,
                )
                return True
            except Exception:  # noqa: BLE001
                return False

    pdf_creater.PDFCreater.subset_fonts_in_subprocess = staticmethod(no_subset)
    pdf_creater.PDFCreater.save_pdf_with_timeout = staticmethod(inline_save)


def run(payload: dict) -> None:
    from babeldoc.format.pdf.high_level import translate
    from babeldoc.format.pdf.translation_config import (
        TranslationConfig,
        WatermarkOutputMode,
    )
    from babeldoc.progress_monitor import ProgressMonitor
    from babeldoc.translator.translator import (
        OpenAITranslator,
        set_translate_rate_limiter,
    )

    patch_babeldoc_save()
    _silence_multiprocessing()

    # 注入进度回调（同步路径默认不传回调）
    last_overall = {"v": -1.0}

    def on_progress(**kwargs) -> None:
        overall = kwargs.get("overall_progress")
        if overall is None:
            return
        if kwargs.get("type") == "progress_update" and abs(overall - last_overall["v"]) < 1.0:
            return
        last_overall["v"] = overall
        stage = STAGE_ZH.get(kwargs.get("stage", ""), kwargs.get("stage", ""))
        emit({"type": "progress", "overall": float(overall), "stage": stage})

    def on_finish(**kwargs) -> None:
        if kwargs.get("type") == "error":
            emit({"type": "error", "error": str(kwargs.get("error"))})

    _orig_init = ProgressMonitor.__init__

    def patched_init(self, stages, progress_change_callback=None, finish_callback=None, **kw):
        _orig_init(
            self,
            stages,
            progress_change_callback=on_progress,
            finish_callback=on_finish,
            **kw,
        )

    ProgressMonitor.__init__ = patched_init

    translator = OpenAITranslator(
        lang_in=payload["lang_in"],
        lang_out=payload["lang_out"],
        model=payload["model"],
        base_url=payload["base_url"] or None,
        api_key=payload["api_key"] or None,
    )
    set_translate_rate_limiter(max(1, int(payload.get("concurrency", 6)) // 2))

    config = TranslationConfig(
        translator=translator,
        input_file=payload["input"],
        lang_in=payload["lang_in"],
        lang_out=payload["lang_out"],
        doc_layout_model=None,
        output_dir=payload["output_dir"],
        watermark_output_mode=WatermarkOutputMode.NoWatermark,
    )

    result = translate(config)
    emit({
        "type": "result",
        "mono": str(result.mono_pdf_path or ""),
        "dual": str(result.dual_pdf_path or ""),
    })




def main(payload_json: str) -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    try:
        payload = json.loads(payload_json)
        run(payload)
    except Exception as e:  # noqa: BLE001
        emit({"type": "error", "error": repr(e)})
        sys.exit(1)
