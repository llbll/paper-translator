"""LaTeX 翻译流水线：源码 → 分段 → LLM 翻译 → 回填 → Tectonic 编译 → 产物。

产物：
- 译文 PDF（Tectonic 编译，排版与原文一致）
- 原文 PDF（用于网页左右对照）
- 翻译后源码 zip（编译失败时的兜底，也供用户自行编译）
- HTML 双语对照页（段落级左右对照）

编译架构：「源码不动，兼容层注入，能用则用」
- 原始 .tex/.cls/.sty 一个字都不改（翻译只替换正文文字）
- 新增一个动态生成的 pt_compat.tex 存放 XeTeX 兼容存根
- 编译的是主文件副本 *_pt.tex（原文件 + 顶部一行 \\input{pt_compat} + 中文支持）
- 先原样编译；失败才按报错精准追加存根重试 → 95% 论文零修复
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
from .ai_fixer import ai_fix
from .engine_pdf import resolve_tectonic
from .translator import Translator

ROOT = Path(__file__).resolve().parent.parent.parent
IS_WINDOWS = os.name == "nt"
TECTONIC = resolve_tectonic()

# 无控制台打包模式下，子进程默认会弹黑窗；统一静默启动
NO_WINDOW = subprocess.CREATE_NO_WINDOW if IS_WINDOWS else 0

# ---------------------------------------------------------------- 字体映射

# pdflatex 时代的 Type1 字体包 → XeTeX 下用系统 OpenType 同度量字体
LEGACY_FONT_PKGS = {
    "times": "main", "mathptmx": "main", "txfonts": "main",
    "newtxtext": "main", "newtx": "main",
    "helvet": "sans", "phv": "sans",
    "courier": "mono", "pcr": "mono",
}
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

# 匹配「未被注释的」\documentclass（CVPR 等模板常有注释掉的备选 class 行）
_DOCCLASS_RE = re.compile(r"^(?!\s*%)[ \t]*\\documentclass(\[[^\]]*\])?\{[^}]*\}", re.M)
_LEGACY_FONT_RE = re.compile(r"\\(?:usepackage|RequirePackage)(\[[^\]]*\])?\{([^{}]*)\}")
USEPKG_RE = _LEGACY_FONT_RE

CTEX_LINE = (
    "\\usepackage[UTF8, fontset=windows]{ctex}"
    if IS_WINDOWS
    else "\\usepackage[UTF8]{ctex}"  # Linux/macOS 用 ctex 自带 Fandol 字体
)


def _legacy_fonts_needed(text: str) -> list[str]:
    """主文件（或其 .cls）加载了 legacy Type1 字体包时，返回对应 fontspec 字体声明。"""
    wanted: set[str] = set()
    for m in _LEGACY_FONT_RE.finditer(text):
        for n in m.group(2).split(","):
            base = n.strip().strip("*")
            if base in LEGACY_FONT_PKGS:
                wanted.add(LEGACY_FONT_PKGS[base])
    return [FONT_CMDS[w] for w in sorted(wanted)]


# ---------------------------------------------------------------- XeTeX 兼容层
#
# 存根规则：(名称, 触发报错正则, LaTeX 代码, 日志说明)
# 初始为空 → 原样编译能过就不加任何东西；失败才按报错匹配追加。

STUB_RULES: list[tuple[str, re.Pattern[str], str, str]] = [
    (
        "microtype",
        re.compile(r"Package microtype Error|DisableLigatures", re.I),
        # microtype 在 XeTeX 下 DisableLigatures 等命令会抛 Error。
        # 关键：模板 .cls 常在类加载时就调用（如 fairmeta.cls 第 26 行），
        # \AtBeginDocument 太晚；用 package/microtype/after 钩子在包加载完立即覆盖，
        # 无论该包是被主文件、.cls 还是 .sty 加载的。
        r"""% microtype：XeTeX 下部分命令不可用，加载后立即置空
\makeatletter
\AddToHook{package/microtype/after}{%
  \renewcommand*\DisableLigatures[2][]{}%
  \renewcommand*\microtypesetup[1]{}%
  \renewcommand*\microtypecontext[1]{}%
}
\makeatother
""",
        "microtype 命令存根化（XeTeX 下 DisableLigatures 不可用）",
    ),
    (
        "bbm",
        re.compile(r"bbm10|Font file name \"bbm|bbm.*not found|Cannot use XeTeXglyph with bbm", re.I),
        # bbm 字体 Tectonic 不内置，黑板粗体降级为粗体（包加载后立即覆盖）
        r"""% bbm 字体不内置，黑板粗体降级
\makeatletter
\AddToHook{package/bbm/after}{\DeclareRobustCommand{\mathbbm}[1]{\mathbf{#1}}}
\makeatother
""",
        "bbm 黑板粗体降级为粗体",
    ),
    (
        "pdfoutput",
        re.compile(r"\\pdfoutput|Undefined control sequence[\s\S]{0,80}pdfoutput", re.I),
        # \pdfoutput 是 pdftex 原语，XeTeX 下置空
        "\\providecommand{\\pdfoutput}{}\n",
        "pdfoutput 原语置空",
    ),
    (
        "inputenc",
        re.compile(r"Package inputenc Error|inputenc.*utf8|Package fontenc Error", re.I),
        # pdflatex 时代的编码包：XeTeX 原生 UTF-8，伪装已加载避免冲突
        "\\makeatletter\n\\@namedef{ver@inputenc.sty}{2021/01/01}\n"
        "\\@namedef{ver@fontenc.sty}{2021/01/01}\n\\makeatother\n",
        "inputenc/fontenc 置空（XeTeX 原生 UTF-8）",
    ),
]
# 注：自定义 Type1 字体（Unable to find TFM file "xxx"）是动态规则，
# 字体名取自报错，在 compile_pdf 中单独处理。

# 不带 .tex 后缀：Tectonic 对 \input{xxx.tex} 在部分场景会报 primary input not available
COMPAT_INPUT = "\\input{pt_compat}"


def build_compile_copy(
    main_tex: Path,
    chinese: bool,
    stub_names: list[str],
    extra_stubs: list[str] | None = None,
    post_class_extra: list[str] | None = None,
) -> Path:
    """生成编译副本 *_pt.tex 与兼容层 pt_compat.tex。原文件零改动。

    副本结构：
        \\input{pt_compat}            ← 兼容层（存根 + Option clash 选项前置）
        \\documentclass{...}          ← 原文件内容原样（.cls 的声明在此执行完）
        <post_class_extra>            ← 需要在模板声明之后覆盖的补丁（如字体族重声明）
        \\usepackage{ctex} ...        ← 中文支持（仅译文副本）
        ...原文件剩余内容原样...
    """
    text = main_tex.read_text(encoding="utf-8", errors="ignore")
    src_dir = main_tex.parent

    stubs = [code for n, _, code, _ in STUB_RULES if n in stub_names]
    compat = "% [paper-translator] XeTeX 兼容层（自动生成，按报错动态追加）\n\\makeatletter\n"
    compat += "".join(stubs)
    if extra_stubs:
        compat += "".join(extra_stubs)
    compat += "\\makeatother\n"
    (src_dir / "pt_compat.tex").write_text(compat, encoding="utf-8")

    m = _DOCCLASS_RE.search(text)
    if not m:
        copy = src_dir / (main_tex.stem + "_pt.tex")
        copy.write_text(text, encoding="utf-8")
        return copy.resolve()

    inject_after = ""
    if post_class_extra:
        inject_after += "\n" + "".join(post_class_extra)
    if chinese:
        inject_after += "\n" + CTEX_LINE
        font_lines = _legacy_fonts_needed(text)
        for cls in src_dir.glob("*.cls"):
            font_lines += _legacy_fonts_needed(cls.read_text(encoding="utf-8", errors="ignore"))
        font_lines = list(dict.fromkeys(font_lines))
        if font_lines:
            inject_after += "\n\\usepackage{fontspec}\n" + "\n".join(font_lines)

    new_text = (
        text[: m.start()]
        + COMPAT_INPUT + "\n"
        + text[m.start(): m.end()]
        + inject_after
        + text[m.end():]
    )
    copy = src_dir / (main_tex.stem + "_pt.tex")
    copy.write_text(new_text, encoding="utf-8")
    return copy.resolve()  # 绝对路径：Tectonic 按 cwd 解析相对输入路径会出错


def prepare_compile(main_tex_path: Path, chinese: bool = True) -> list[str]:
    """兼容旧调用：新架构不再修改原文件，预处理由 compile_pdf 内部完成。"""
    return []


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

TECTONIC_FORMAT_DIRS = [
    Path.home() / "AppData" / "Local" / "TectonicProject" / "Tectonic" / "formats",
    Path.home() / "AppData" / "Local" / "TectonicProject" / "Tectonic" / "cache" / "formats",
    Path.home() / ".cache" / "Tectonic",
    Path.home() / ".local" / "share" / "TectonicProject" / "Tectonic" / "cache" / "formats",
]
_COMPILE_LOCK = threading.Lock()


def _clear_format_cache() -> int:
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
    cands: list[Path] = []
    for d in TECTONIC_FORMAT_DIRS:
        if d.exists():
            cands.extend(d.glob("*.fmt"))
    return max(cands, key=lambda p: p.stat().st_mtime) if cands else None


def _bootstrap_format(tid: str) -> Path | None:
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
    """组装 tectonic 命令；工作目录存在与格式同名的 latex 文件/目录时显式指定格式路径。"""
    cmd = [str(TECTONIC), "--outdir", str(out_dir), "--keep-logs"]
    if (main_tex.parent / "latex").exists():
        fmt = _find_format_file()
        if fmt is None:
            fmt = _bootstrap_format("compile")
        if fmt is not None:
            cmd += ["-f", fmt.as_posix()]
    cmd.append(str(main_tex))
    return cmd


def _collect_opts_recursive(src_dir: Path, pkg: str) -> str:
    """在 src_dir 的 .tex/.cls/.sty 中收集 pkg 的所有 usepackage 选项（并集）。

    跳过兼容层与编译副本自身，避免把上次注入的选项再收集进去。
    """
    opts: list[str] = []
    files = [*src_dir.rglob("*.tex"), *src_dir.rglob("*.cls"), *src_dir.rglob("*.sty")]
    for f in files:
        if f.name == "pt_compat.tex" or f.stem.endswith("_pt"):
            continue
        try:
            t = f.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for m in USEPKG_RE.finditer(t):
            names = [n.strip() for n in m.group(2).split(",")]
            if pkg in names and m.group(1):
                for o in m.group(1).strip("[]").split(","):
                    o = o.strip()
                    if o and o not in opts:
                        opts.append(o)
    return ",".join(opts)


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


def compile_pdf(tid: str, main_tex: Path, out_dir: Path, chinese: bool = True,
                cfg: dict | None = None) -> Path:
    """编译主文件的兼容层副本，返回 PDF 路径。原文件零改动。

    自愈链（能用则用，逐级升级）：
      第 0 轮  原样编译（空兼容层 + 中文支持）
      第 1 环  规则匹配：microtype/bbm/pdfoutput/Option clash…（快、零成本）
      第 2 环  AI 诊断：规则搞不定的报错交给 LLM，返回兼容层补丁（最多 2 轮）
    """
    if not TECTONIC.exists():
        raise RuntimeError("未找到 Tectonic 编译器，请先运行: python scripts/setup_tectonic.py")
    main_tex = Path(main_tex).resolve()
    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    stub_names: list[str] = []
    extra_stubs: list[str] = []        # 放 \documentclass 之前（存根 / PassOptions）
    post_class_extra: list[str] = []   # 放 \documentclass 之后（覆盖模板声明）
    clash_fixed: set[str] = set()
    tfm_fixed: set[str] = set()
    format_retried = False
    ai_rounds = 0
    log_text = ""

    with _COMPILE_LOCK:
        for _attempt in range(8):
            copy = build_compile_copy(main_tex, chinese, stub_names, extra_stubs, post_class_extra)
            # 每轮前清掉上一轮可能残留的 pdf，避免误判成功
            (out_dir / (copy.stem + ".pdf")).unlink(missing_ok=True)
            proc = subprocess.run(
                _compile_cmd(copy, out_dir),
                cwd=str(main_tex.parent),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=900,
                creationflags=NO_WINDOW,
            )
            pdf = out_dir / (copy.stem + ".pdf")
            if pdf.exists():
                return pdf

            log_text = proc.stdout + "\n" + proc.stderr
            applied = False

            # 格式缓存异常 → 清缓存重试
            if FORMAT_ERR_RE.search(log_text) and not format_retried:
                format_retried = True
                n = _clear_format_cache()
                tasks.log(tid, f"检测到格式缓存异常（已清理 {n} 个文件），自动重试")
                time.sleep(2)
                continue

            # ---- 第 1 环：规则匹配（静态存根）----
            for name, pat, _, desc in STUB_RULES:
                if name in stub_names:
                    continue
                if pat.search(log_text):
                    stub_names.append(name)
                    tasks.log(tid, f"自动修复：{desc}")
                    applied = True
                    break

            # ---- 第 1 环：动态规则 —— 自定义 Type1 字体（字体名取自报错）----
            # 模板用 \DeclareFontShape{T1}{xxx} + \pdfmapline 声明的字体，XeTeX 下
            # \pdfmapline 不生效 → 映射不建立 → xdvipdfmx 找不到 TFM。
            # 修复：在 \documentclass 之后（.cls 的声明已执行完）把该族重声明为
            # Tectonic 内置的 Times T1 度量（ptmr8t 等），保证 TFM 存在。
            if not applied:
                tfm = re.search(r'Unable to find TFM file "([\w\-]+)"', log_text)
                if tfm and tfm.group(1) not in tfm_fixed:
                    family = tfm.group(1)
                    tfm_fixed.add(family)
                    post_class_extra.append(
                        "\\makeatletter\n"
                        f"\\DeclareFontFamily{{T1}}{{{family}}}{{}}\n"
                        f"\\DeclareFontShape{{T1}}{{{family}}}{{m}}{{n}}{{<-> ptmr8t}}{{}}\n"
                        f"\\DeclareFontShape{{T1}}{{{family}}}{{b}}{{n}}{{<-> ptmb8t}}{{}}\n"
                        f"\\DeclareFontShape{{T1}}{{{family}}}{{m}}{{it}}{{<-> ptmri8t}}{{}}\n"
                        f"\\DeclareFontShape{{T1}}{{{family}}}{{b}}{{it}}{{<-> ptmbi8t}}{{}}\n"
                        f"\\DeclareFontShape{{T1}}{{{family}}}{{m}}{{sc}}{{<-> ptmrc8t}}{{}}\n"
                        "\\makeatother\n"
                    )
                    tasks.log(tid, f"自动修复：自定义字体 {family} → Times（内置 TFM）")
                    applied = True

            if not applied:
                clash = CLASH_RE.search(log_text)
                if clash:
                    pkg = clash.group(1).rstrip("*")
                    if pkg not in clash_fixed:
                        clash_fixed.add(pkg)
                        opts = _collect_opts_recursive(main_tex.parent, pkg)
                        if opts:
                            extra_stubs.append(f"\\PassOptionsToPackage{{{opts}}}{{{pkg}}}\n")
                            tasks.log(tid, f"自动修复：宏包选项冲突 {pkg} [{opts}]")
                            applied = True

            # ---- 第 2 环：AI 诊断 ----
            if not applied and cfg and ai_rounds < 2:
                ai_rounds += 1
                tasks.log(tid, f"规则无法匹配该错误，AI 诊断中（第 {ai_rounds} 轮）…")
                try:
                    patch = asyncio.run(ai_fix(
                        cfg, main_tex, log_text,
                        existing_stubs="\n".join(extra_stubs),
                    ))
                except Exception as e:  # noqa: BLE001
                    patch = None
                    tasks.log(tid, f"AI 诊断异常: {e}")
                if patch:
                    extra_stubs.append(patch.rstrip() + "\n")
                    tasks.log(tid, "AI 已生成兼容补丁，重试编译")
                    applied = True
                else:
                    tasks.log(tid, "AI 未能给出补丁")

            if not applied:
                break

    err = _extract_tex_errors(log_text)
    raise RuntimeError("Tectonic 编译失败:\n" + (err or log_text[-1500:]))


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
    """打包整个源码目录（含翻译后 tex、图片、bst/bib 等编译资源）。

    排除编译副本与兼容层，保持与作者原始源码结构一致。
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in sorted(src_dir.rglob("*")):
            if not f.is_file():
                continue
            if f.name == "pt_compat.tex" or f.stem.endswith("_pt"):
                continue  # 编译辅助文件不入包
            zf.write(f, f.relative_to(src_dir))
    return dest


# ---------------------------------------------------------------- 任务入口

async def preflight_llm(cfg: dict) -> None:
    """任务开始前的 LLM 连通性预检：Key 无效/欠费时立即失败，避免任务卡在翻译阶段。"""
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

    output_mode: zh = 仅译文 PDF；full = 译文 + 原文（网页左右对照）。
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

    # 1. 获取源码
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

    # 1.5 翻译前快照原始源码（用于编译原文 PDF）
    orig_dir = work_dir / "src_original"
    orig_main: Path | None = None
    if output_mode == "full" and not mock:
        await asyncio.to_thread(shutil.copytree, src_dir, orig_dir, dirs_exist_ok=True)
        orig_main = orig_dir / main_tex.relative_to(src_dir)
        tasks.log(tid, "已保留原始源码（用于输出原文 PDF）")

    # 2. 翻译（原地覆写正文，源码结构不变）
    translator = Translator(cfg=cfg, mock=mock)
    pairs, ph_map = await translate_project(tid, src_dir, cfg, translator, progress_scale=70.0)

    # 3. 编译译文（兼容层注入 + 按报错自愈重试；放线程避免冻结服务）
    zh_pdf: Path | None = None
    if not mock:
        try:
            tasks.set_progress(tid, 75, "编译译文 PDF…")
            zh_pdf = await asyncio.to_thread(
                compile_pdf, tid, main_tex, output_dir, True, cfg
            )
            renamed = output_dir / f"{main_tex.stem}_中文译文.pdf"
            await asyncio.to_thread(zh_pdf.replace, renamed)
            zh_pdf = renamed
            tasks.add_result(tid, renamed.name, str(renamed), "pdf")
            tasks.log(tid, f"编译成功: {renamed.name}")
        except Exception as e:  # noqa: BLE001
            tasks.log(tid, f"译文编译失败（可下载翻译后源码 zip 自行处理）: {e}")

    # 4. 编译原文 PDF（网页左右对照用）
    if output_mode == "full" and not mock and orig_main is not None and orig_main.exists():
        try:
            tasks.set_progress(tid, 90, "编译原文 PDF…")
            orig_pdf = await asyncio.to_thread(
                compile_pdf, tid, orig_main, output_dir, False, cfg
            )
            renamed = output_dir / f"{orig_main.stem}_原文.pdf"
            await asyncio.to_thread(orig_pdf.replace, renamed)
            tasks.add_result(tid, renamed.name, str(renamed), "pdf")
            tasks.log(tid, f"原文编译成功: {renamed.name}")
        except Exception as e:  # noqa: BLE001
            tasks.log(tid, f"原文编译失败（不影响译文）: {e}")

    # 5. 源码 zip（不含编译副本与兼容层）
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
