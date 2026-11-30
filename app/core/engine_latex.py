"""LaTeX 翻译流水线：源码 → 分段 → LLM 翻译 → 回填 → Tectonic 编译 → 产物。

产物：
- 译文 PDF（Tectonic 编译）
- 翻译后源码 zip（编译失败时的兜底，也供用户自行修改）
- HTML 双语对照页（段落级左右对照）

实现说明：翻译后的内容直接覆写 work 目录中的 .tex 原文件，
保证多文件项目的 \\input/\\include 引用仍然有效，主文件可直接编译。
"""
from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import zipfile
from pathlib import Path

from . import arxiv as arxiv_mod
from . import config as config_mod
from . import tasks
from . import tex_parser
from .engine_pdf import resolve_tectonic
from .translator import Translator

ROOT = Path(__file__).resolve().parent.parent.parent
IS_WINDOWS = os.name == "nt"
TECTONIC = resolve_tectonic()

# 无控制台打包模式下，子进程默认会弹黑窗；统一静默启动
NO_WINDOW = subprocess.CREATE_NO_WINDOW if IS_WINDOWS else 0

CTEX_LINE = (
    "\\usepackage[UTF8, fontset=windows]{ctex}"
    if IS_WINDOWS
    else "\\usepackage[UTF8]{ctex}"  # Linux/macOS 用 ctex 自带 Fandol 字体
)


# ---------------------------------------------------------------- 中文支持注入

# pdflatex 时代的 Type1 字体包 → XeTeX 下需换成系统原生 OpenType 字体
LEGACY_FONT_PKGS = {
    "times": "main", "mathptmx": "main", "txfonts": "main",
    "newtxtext": "main", "newtx": "main",
    "helvet": "sans", "phv": "sans",
    "courier": "mono", "pcr": "mono",
}
# Windows 用系统自带字体；Linux 容器装 fonts-liberation 后用同度量替代
FONT_CMDS = (
    {
        "main": "\\setmainfont{Times New Roman}",
        "sans": "\\setsansfont{Arial}",
        "mono": "\\setmonofont{Courier New}",
    }
    if IS_WINDOWS
    else {
        "main": "\\setmainfont{Liberation Serif}",
        "sans": "\\setsansfont{Liberation Sans}",
        "mono": "\\setmonofont{Liberation Mono}",
    }
)
# XeTeX 下会与 TS1/Type1 回退字体冲突、或无意义的包：直接禁用
REMOVE_PKGS = {"microtype"}

# Tectonic 内不带的字体宏包 → 注入等效降级定义
PKG_FALLBACKS = {
    "bbm": "\\providecommand{\\mathbbm}[1]{\\mathbf{1}}",  # 黑板粗体降级为粗体
}

_LEGACY_FONT_RE = re.compile(r"\\(?:usepackage|RequirePackage)(\[[^\]]*\])?\{([^{}]*)\}")


def _strip_legacy_fonts(text: str) -> tuple[str, list[str]]:
    """剔除 legacy 字体包与不兼容包，返回 (新文本, 需要注入的 setfont 行)。"""
    wanted: set[str] = set()

    def _sub(m: re.Match) -> str:
        opts, group = m.group(1) or "", m.group(2)
        names = [n.strip() for n in group.split(",")]
        keep, hit_font, hit_remove = [], [], []
        for n in names:
            base = n.strip("*")
            if base in LEGACY_FONT_PKGS:
                hit_font.append(base)
                wanted.add(LEGACY_FONT_PKGS[base])
            elif base in REMOVE_PKGS:
                hit_remove.append(base)
            else:
                keep.append(n)
        if not (hit_font or hit_remove):
            return m.group(0)
        if keep:
            return f"\\usepackage{opts}{{{','.join(keep)}}}"
        dropped = hit_font + hit_remove
        return f"% [paper-translator] 已移除不兼容包: {','.join(dropped)}"

    text = _LEGACY_FONT_RE.sub(_sub, text)
    return text, [FONT_CMDS[w] for w in sorted(wanted)]


# 匹配「未被注释的」\documentclass（CVPR 等模板常有注释掉的备选 class 行）
_DOCCLASS_RE = re.compile(r"^(?!\s*%)[ \t]*\\documentclass(\[[^\]]*\])?\{[^}]*\}", re.M)
_PDFOUTPUT_RE = re.compile(r"(?m)^([ \t]*)\\pdfoutput\s*=\s*\d+.*$")


def prepare_compile(main_tex_path: Path, chinese: bool = True) -> list[str]:
    """编译前预处理：剔除不兼容包 + legacy 字体替换 + 中文支持注入。返回日志信息。"""
    text = main_tex_path.read_text(encoding="utf-8", errors="ignore")
    msgs: list[str] = []

    is_ctex_doc = bool(re.search(r"\\documentclass(\[[^\]]*\])?\{ctex", text))
    text, font_lines = _strip_legacy_fonts(text)
    if font_lines:
        msgs.append(
            "已替换 legacy 字体包 → "
            + ", ".join(f.split("{")[1].rstrip("}") for f in font_lines)
        )

    # Tectonic 缺字体宏包 → 降级定义
    for pkg, fallback in PKG_FALLBACKS.items():
        pattern = re.compile(
            r"\\(?:usepackage|RequirePackage)(\[[^\]]*\])?\{" + pkg + r"\}"
        )
        if pattern.search(text):
            text = pattern.sub(f"% [paper-translator] 已移除缺字体宏包: {pkg}", text)
            m = _DOCCLASS_RE.search(text)
            if m:
                text = text[: m.end()] + "\n" + fallback + text[m.end():]
            msgs.append(f"宏包 {pkg} 的字体 Tectonic 不内置，已注入降级定义")

    # \pdfoutput 是 pdftex 原语，XeTeX 下无意义，注释掉
    text, n_pdfoutput = _PDFOUTPUT_RE.subn(
        r"\1% [paper-translator] \\pdfoutput 已禁用（XeTeX 引擎）", text
    )

    injection: list[str] = []
    has_ctex = is_ctex_doc or bool(re.search(r"\\usepackage(\[[^\]]*\])?\{ctex\}", text))
    if chinese and not has_ctex:
        injection.append(CTEX_LINE)
        msgs.append("已注入 ctex 中文排版支持")
    if font_lines:
        if not has_ctex:
            injection.append("\\usepackage{fontspec}")
        injection.extend(font_lines)

    if injection:
        m = _DOCCLASS_RE.search(text)
        if m:
            text = text[: m.end()] + "\n" + "\n".join(injection) + text[m.end():]
    main_tex_path.write_text(text, encoding="utf-8")
    return msgs


# ---------------------------------------------------------------- 翻译与回填

async def translate_project(
    tid: str,
    src_dir: Path,
    cfg: dict,
    translator: Translator,
    progress_scale: float = 70.0,
) -> tuple[dict[Path, list[tuple[str, str]]], dict[Path, list[str]]]:
    """翻译 src_dir 下所有 .tex 文件并原地覆写。

    返回 ({文件: [(原文含占位符, 译文含占位符)]}, {文件: placeholders})。
    """
    tex_files = sorted(src_dir.rglob("*.tex"))
    if not tex_files:
        raise RuntimeError("项目中没有 .tex 文件")

    # 1. 解析全部文件
    parsed: dict[Path, tex_parser.ParseResult] = {}
    for f in tex_files:
        try:
            text = f.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            text = f.read_text(encoding="gbk", errors="ignore")
        parsed[f] = tex_parser.parse_tex(text)

    trans_blocks = [
        (f, b.text)
        for f, pr in parsed.items()
        for b in pr.blocks
        if b.kind == "translate"
    ]
    total = len(trans_blocks)
    tasks.log(tid, f"解析完成：{len(tex_files)} 个 tex 文件，{total} 个待翻译段落")

    if total == 0:
        tasks.log(tid, "没有检测到可翻译文本（可能是纯模板）")
        return {}, {f: pr.placeholders for f, pr in parsed.items()}

    # 2. 批量并发翻译
    originals = [t for _, t in trans_blocks]

    def on_progress(d: int, t: int) -> None:
        tasks.set_progress(tid, d / t * progress_scale, f"翻译段落 {d}/{t}")

    translated = await translator.translate_batch(originals, on_progress)
    failed_segments = sum(1 for t in translated if t is None)
    if failed_segments:
        tasks.log(tid, f"{failed_segments} 个段落翻译失败，保留原文")

    # 3. 校验占位符 + 回填
    pairs: dict[Path, list[tuple[str, str]]] = {}
    out_texts: dict[Path, list[str]] = {f: [] for f in tex_files}
    fixed = 0
    fallback = 0

    for (f, orig), tr in zip(trans_blocks, translated):
        pr = parsed[f]
        if tr is None:  # 该段翻译失败：保留原文
            tr = orig
        expected = tex_parser.extract_placeholders(orig)
        if not tex_parser.validate_translation(tr, expected):
            # 一次修复重试
            reminder = (
                orig
                + "\n\n[系统提示] 你上一轮的译文丢失或改动了保护标记 ⟦N⟧。"
                "请重新翻译，并原样保留全部保护标记，只输出译文。"
            )
            tr2 = await translator.translate(reminder)
            if tex_parser.validate_translation(tr2, expected):
                tr = tex_parser.normalize_placeholders(tr2, expected)
                fixed += 1
            else:
                fallback += 1
                tr = orig  # 兜底：该段保留原文
        else:
            tr = tex_parser.normalize_placeholders(tr, expected)
        out_texts[f].append(tex_parser.restore(tr, pr.placeholders))
        pairs.setdefault(f, []).append((orig, tr))

    if fixed or fallback:
        tasks.log(tid, f"占位符校验：{fixed} 段重试修复，{fallback} 段回退原文")

    # 4. 原地覆写 .tex（verbatim/translate 块按原顺序重组）
    for f, pr in parsed.items():
        idx = 0
        parts = []
        for b in pr.blocks:
            if b.kind == "translate":
                parts.append(out_texts[f][idx])
                idx += 1
            else:
                parts.append(b.text)
        f.write_text("".join(parts), encoding="utf-8")

    placeholders_map = {f: pr.placeholders for f, pr in parsed.items()}
    return pairs, placeholders_map


# ---------------------------------------------------------------- Tectonic 编译

CLASH_RE = re.compile(r"Option clash for package ([\w\*]+)")
FORMAT_ERR_RE = re.compile(r"could not open format file")
USEPKG_RE = re.compile(r"\\(?:usepackage|RequirePackage)(\[[^\]]*\])?\{([^{}]*)\}")

# tectonic 格式缓存（Windows / Linux XDG 布局都清，防止瞬态损坏与并发读写竞争）
TECTONIC_FORMAT_DIRS = [
    Path.home() / "AppData" / "Local" / "TectonicProject" / "Tectonic" / "formats",
    Path.home() / "AppData" / "Local" / "TectonicProject" / "Tectonic" / "cache" / "formats",
    Path.home() / ".cache" / "Tectonic",
    Path.home() / ".local" / "share" / "TectonicProject" / "Tectonic" / "cache" / "formats",
]

# 同一进程内编译串行化（tectonic 缓存不支持并发写入）
_COMPILE_LOCK = threading.Lock()


def _clear_format_cache() -> int:
    """清掉可能损坏的 tectonic 格式缓存，返回删除文件数。"""
    removed = 0
    for d in TECTONIC_FORMAT_DIRS:
        if not d.exists():
            continue
        for f in d.glob("*.fmt"):
            try:
                f.unlink()
                removed += 1
            except OSError:
                pass
    return removed


def _find_format_file() -> Path | None:
    """定位最新的已生成格式文件（*.fmt）。"""
    cands: list[Path] = []
    for d in TECTONIC_FORMAT_DIRS:
        if d.exists():
            cands.extend(d.glob("*.fmt"))
    return max(cands, key=lambda p: p.stat().st_mtime) if cands else None


def _bootstrap_format(tid: str) -> Path | None:
    """在无冲突的临时目录编译极小文档，促使 tectonic 生成格式缓存。"""
    tmp = Path(tempfile.mkdtemp(prefix="tectonic_fmt_"))
    probe = tmp / "probe.tex"
    probe.write_text(
        "\\documentclass{article}\n\\begin{document}\n\\end{document}\n",
        encoding="ascii",
    )
    tasks.log(tid, "首次构建 LaTeX 格式缓存（约 1-2 分钟）…")
    subprocess.run(
        [str(TECTONIC), str(probe)],
        cwd=str(tmp),
        capture_output=True,
        text=True,
        timeout=900,
        creationflags=NO_WINDOW,
    )
    shutil.rmtree(tmp, ignore_errors=True)
    return _find_format_file()


def _compile_cmd(main_tex: Path, out_dir: Path) -> list[str]:
    """组装 tectonic 命令；工作目录存在与格式同名的 latex 文件/目录时显式指定格式路径。

    arXiv 源码包常见 latex/ 子目录，XeTeX 在当前目录搜索格式文件 latex
    时会误把目录当文件打开（os error 5），必须显式绕过。
    """
    cmd = [str(TECTONIC), "--outdir", str(out_dir), "--keep-logs"]
    if (main_tex.parent / "latex").exists():
        fmt = _find_format_file()
        if fmt is None:
            fmt = _bootstrap_format("compile")  # 无任务上下文的兜底
        if fmt is not None:
            cmd += ["-f", fmt.as_posix()]
    cmd.append(str(main_tex))
    return cmd


def _pkg_options(src: str, pkg: str) -> str:
    """收集源码中为 pkg 声明的所有 usepackage 选项（并集）。"""
    opts: list[str] = []
    for m in USEPKG_RE.finditer(src):
        names = [n.strip() for n in m.group(2).split(",")]
        if pkg in names and m.group(1):
            for o in m.group(1).strip("[]").split(","):
                o = o.strip()
                if o and o not in opts:
                    opts.append(o)
    return ",".join(opts)


def compile_pdf(tid: str, main_tex: Path, out_dir: Path) -> Path:
    """用 Tectonic 编译 main_tex，返回 PDF 路径。

    自愈重试：
    - Option clash → \\PassOptionsToPackage 前置注入后重试
    - could not open format file → 清格式缓存后重试（旧缓存损坏/并发写竞争）
    """
    if not TECTONIC.exists():
        raise RuntimeError(
            "未找到 Tectonic 编译器，请先运行: python scripts/setup_tectonic.py"
        )
    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    fixed_pkgs: set[str] = set()
    format_retried = False

    with _COMPILE_LOCK:
        for _attempt in range(6):
            cmd = _compile_cmd(main_tex, out_dir)
            proc = subprocess.run(
                cmd,
                cwd=str(main_tex.parent),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=900,
                creationflags=NO_WINDOW,
            )
            pdf = out_dir / (main_tex.stem + ".pdf")
            if pdf.exists():
                return pdf

            log_text = proc.stdout + "\n" + proc.stderr

            if FORMAT_ERR_RE.search(log_text) and not format_retried:
                format_retried = True
                n = _clear_format_cache()
                tasks.log(tid, f"检测到格式缓存异常（已清理 {n} 个文件），自动重试编译")
                time.sleep(2)
                continue

            clash = CLASH_RE.search(log_text)
            if clash:
                pkg = clash.group(1).rstrip("*")
                if pkg not in fixed_pkgs:
                    fixed_pkgs.add(pkg)
                    opts = _pkg_options(
                        main_tex.read_text(encoding="utf-8", errors="ignore"), pkg
                    )
                    if opts:
                        line = f"\\PassOptionsToPackage{{{opts}}}{{{pkg}}}\n"
                        text = main_tex.read_text(encoding="utf-8", errors="ignore")
                        m = _DOCCLASS_RE.search(text)
                        if m:
                            main_tex.write_text(
                                text[: m.start()] + line + text[m.start():],
                                encoding="utf-8",
                            )
                            tasks.log(tid, f"修复宏包选项冲突: {pkg} [{opts}] → 重试编译")
                            continue
            break

    err = _extract_tex_errors(log_text)
    raise RuntimeError("Tectonic 编译失败:\n" + (err or log_text[-1500:]))


def _extract_tex_errors(log_text: str) -> str:
    """从编译日志提取前几条错误，供界面展示。"""
    errors = []
    for m in re.finditer(r"^!(.*)$", log_text, re.M):
        errors.append("! " + m.group(1).strip())
    for m in re.finditer(r"^error:\s*(.*)$", log_text, re.M):
        errors.append("error: " + m.group(1).strip())
    seen: list[str] = []
    for e in errors:
        if e not in seen:
            seen.append(e)
    return "\n".join(seen[:8])


# ---------------------------------------------------------------- HTML 双语对照

_HTML_TMPL = """<!DOCTYPE html>
<html lang="zh">
<head>
<meta charset="utf-8">
<title>{title} - 双语对照</title>
<style>
  body {{ font-family: "Microsoft YaHei", sans-serif; margin: 0; background: #f5f6f8; }}
  header {{ padding: 18px 24px; background: #1f2937; color: #fff; }}
  header h1 {{ margin: 0; font-size: 18px; }}
  main {{ max-width: 1200px; margin: 0 auto; padding: 20px; }}
  .row {{ display: flex; gap: 12px; margin-bottom: 12px; }}
  .col {{ flex: 1; background: #fff; border-radius: 8px; padding: 14px 16px;
          box-shadow: 0 1px 3px rgba(0,0,0,.08); line-height: 1.75;
          overflow-wrap: anywhere; }}
  .col.src {{ color: #374151; }}
  .col.dst {{ color: #111827; background: #ecfdf5; }}
  .no {{ color: #9ca3af; font-size: 12px; }}
  .hint2 {{ color: #9ca3af; font-size: 12px; margin: 0 0 12px; }}
</style>
</head>
<body>
<header><h1>{title} · 双语对照（共 {n} 段）</h1></header>
<main>
{rows}
</main>
</body>
</html>
"""


def _inline_tex_to_html(text: str) -> str:
    import html

    return html.escape(text).replace("\n", "<br>")


# 含这些结构的行属于图表/环境骨架，在对照页里是噪声（图表以译文 PDF 为准）
_NOISE_RE = re.compile(
    r"\\(begin\{(figure|table|tabular|wraptable|wrapfigure|sidewaystable|sidewaysfigure)\}"
    r"|includegraphics|end\{(figure|table|tabular)\}|centering|hline|caption\*)"
)


def render_bilingual_html(
    title: str,
    pairs: dict[Path, list[tuple[str, str]]],
    placeholders_map: dict[Path, list[str]],
) -> str:
    """段落级左右对照 HTML（自动跳过图表骨架行）。"""
    rows = []
    idx = 0
    skipped = 0
    for f, plist in pairs.items():
        phs = placeholders_map.get(f, [])
        for src, dst in plist:
            s_restored = tex_parser.restore(src, phs)
            if _NOISE_RE.search(s_restored):
                skipped += 1
                continue
            s = _inline_tex_to_html(s_restored)
            d = _inline_tex_to_html(tex_parser.restore(dst, phs))
            rows.append(
                f'<div class="row"><div class="col src"><span class="no">#{idx + 1}</span><br>{s}</div>'
                f'<div class="col dst"><span class="no">译文</span><br>{d}</div></div>'
            )
            idx += 1
    if skipped:
        rows.insert(0, f'<p class="hint2">已省略 {skipped} 行图表/环境骨架 —— 图表请看译文 PDF（排版与原文一致）</p>')
    return _HTML_TMPL.format(title=title, n=idx, rows="\n".join(rows))


# ---------------------------------------------------------------- 打包源码

def zip_translated_sources(src_dir: Path, dest: Path) -> Path:
    """打包整个源码目录（含翻译后 tex、图片、bst/bib 等编译资源）。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in sorted(src_dir.rglob("*")):
            if f.is_file():
                zf.write(f, f.relative_to(src_dir))
    return dest


# ---------------------------------------------------------------- 任务入口

async def preflight_llm(cfg: dict) -> None:
    """任务开始前的 LLM 连通性预检：Key 无效/欠费时立即失败，避免任务卡在翻译阶段。"""
    from .translator import Translator

    tr = Translator(cfg=cfg)
    res = await tr.test_connection()
    if not res["ok"]:
        raise RuntimeError(
            "API 连通性预检失败，请到「设置」页检查 API Key / 模型后重试。\n"
            f"错误详情: {res['error']}"
        )


async def run_latex_task(
    tid: str,
    source: str,
    cfg: dict | None = None,
    mock: bool = False,
    output_mode: str = "full",
) -> None:
    """完整 LaTeX 翻译任务。source 为 arXiv 链接/ID/本地 zip/tex 路径。

    output_mode: zh = 仅译文 PDF；full = 译文 + 原文 + 逐页对照 PDF。
    """
    cfg = cfg or config_mod.load()

    # 0. 连通性预检（mock 模式跳过）
    if not mock:
        tasks.set_progress(tid, 1, "检查 API 连通性…")
        await preflight_llm(cfg)
        tasks.log(tid, "API 连通性预检通过")

    output_dir = Path(cfg["output_dir"]) / tid
    work_dir = output_dir / "work"
    work_dir.mkdir(parents=True, exist_ok=True)

    # 1. 获取源码（同步网络/解压操作放入线程，避免阻塞事件循环）
    tasks.set_progress(tid, 2, "获取 LaTeX 源码")
    src_dir, main_tex, arxiv_id = await asyncio.to_thread(
        arxiv_mod.fetch_arxiv_project, source, work_dir
    )
    title = (
        await asyncio.to_thread(arxiv_mod.get_paper_title, arxiv_id)
        if arxiv_id else main_tex.stem
    )
    tasks.update(tid, title=title)
    tasks.log(tid, f"主文件: {main_tex.relative_to(src_dir)}")

    # 1.5 full 模式：翻译前快照原始源码（用于编译原文 PDF）
    orig_dir = work_dir / "src_original"
    orig_main: Path | None = None
    if output_mode == "full" and not mock:
        await asyncio.to_thread(shutil.copytree, src_dir, orig_dir, dirs_exist_ok=True)
        rel = main_tex.relative_to(src_dir)
        orig_main = orig_dir / rel
        tasks.log(tid, "已保留原始源码（用于输出原文 PDF）")

    # 2. 翻译（原地覆写）
    translator = Translator(cfg=cfg, mock=mock)
    pairs, ph_map = await translate_project(tid, src_dir, cfg, translator, progress_scale=70.0)

    # 3. 编译译文：中文支持注入 + legacy 字体替换
    for msg in prepare_compile(main_tex, chinese=True):
        tasks.log(tid, msg)

    # 4. 编译（mock 模式跳过；编译进程可能持续数分钟，必须放线程避免冻结服务）
    zh_pdf: Path | None = None
    if not mock:
        try:
            zh_pdf = await asyncio.to_thread(compile_pdf, tid, main_tex, output_dir)
            renamed = output_dir / f"{main_tex.stem}_中文译文.pdf"
            await asyncio.to_thread(zh_pdf.replace, renamed)
            zh_pdf = renamed
            tasks.add_result(tid, renamed.name, str(renamed), "pdf")
            tasks.log(tid, f"编译成功: {renamed.name}")
        except Exception as e:  # noqa: BLE001
            tasks.log(tid, f"译文编译失败（可下载翻译后源码 zip 自行处理）: {e}")
    else:
        tasks.log(tid, "[mock] 跳过编译")

    # 4.5 full 模式：编译原文 PDF（网页对照 = 左右分屏双视图，无需合并文件）
    if output_mode == "full" and not mock:
        if orig_main is not None and orig_main.exists():
            try:
                for msg in prepare_compile(orig_main, chinese=False):
                    tasks.log(tid, f"[原文] {msg}")
                orig_pdf = await asyncio.to_thread(compile_pdf, tid, orig_main, output_dir)
                renamed = output_dir / f"{orig_main.stem}_原文.pdf"
                await asyncio.to_thread(orig_pdf.replace, renamed)
                tasks.add_result(tid, renamed.name, str(renamed), "pdf")
                tasks.log(tid, f"原文编译成功: {renamed.name}")
            except Exception as e:  # noqa: BLE001
                tasks.log(tid, f"原文编译失败（不影响译文）: {e}")

    # 5. 源码 zip
    zip_path = output_dir / "translated_source.zip"
    await asyncio.to_thread(zip_translated_sources, src_dir, zip_path)
    tasks.add_result(tid, zip_path.name, str(zip_path), "zip")

    # 6. HTML 双语对照
    if pairs:
        html = render_bilingual_html(title, pairs, ph_map)
        html_path = output_dir / "bilingual.html"
        html_path.write_text(html, encoding="utf-8")
        tasks.add_result(tid, html_path.name, str(html_path), "html")

    tasks.set_progress(tid, 100, "完成")
    tasks.update(tid, status="done")
