"""AI 编译修复：规则匹配搞不定的 LaTeX 报错，交给 LLM 诊断并给出兼容层补丁。

自愈链的最后一环：
  规则匹配（快、零成本）→ 无匹配 → AI 诊断（读日志 + 导言区 + .cls 关键段）
  → 返回纯 LaTeX 代码 → 写入 pt_compat.tex → 重试编译

约束：AI 的输出只进兼容层，源码依然零改动。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from .translator import Translator

AI_FIX_PROMPT = """你是一位 LaTeX 编译错误诊断专家，精通 XeLaTeX / Tectonic 引擎与各类会议模板的兼容性问题。

## 背景
一份为 pdfLaTeX 编写的 arXiv 论文源码，现在要用 **XeTeX (Tectonic)** 引擎重新编译（为了支持中文）。源码本身**不能修改**，你只能提供一段 LaTeX 代码，它会被放在 `\\documentclass` 之前执行（兼容层），用来消除下面的编译错误。

## 编译报错（截取关键部分）
{errors}

## 主文件导言区（前 80 行）
```latex
{preamble}
```
{cls_section}
## 兼容层中已有的补丁（这些已生效，不要重复）
```latex
{existing_stubs}
```

## 你的任务
给出一段**最小化**的 LaTeX 兼容补丁，消除上述错误。严格要求：

1. **只输出 LaTeX 代码**，不要任何解释、markdown 围栏或注释说明
2. 补丁会在 `\\documentclass` 之前执行，此时：
   - 可以用 `\\AddToHook{{package/<pkg>/after}}{{...}}` 在某个包加载后立即覆盖其命令（**优先用这个**，因为模板 .cls 里也可能加载该包）
   - 可以用 `\\@namedef{{ver@<pkg>.sty}}{{...}}` 伪装某包已加载，使其变成空操作（需包在 `\\makeatletter...\\makeatother` 内）
   - 可以用 `\\providecommand` 提前定义缺失的命令
   - 不要用 `\\usepackage`（此时 documentclass 还没执行）；不要假设任何包已加载
3. 只修复报错指出的问题，不要做无关改动；不要试图"改进"排版
4. 如果错误与字体相关（T1/TS1 编码、Type1 字体、`times` 包等），用 fontspec 或 `\\@namedef` 方式处理，不要删源码
5. 如果你认为该错误无法通过兼容层解决，只输出一行：`NOFIX`

常见错误速查：
- `Package microtype Error` / `DisableLigatures` → `\\AddToHook{{package/microtype/after}}{{\\renewcommand*\\DisableLigatures[2][]{{}}}}`
- `Font shape ... undefined` / T1 编码 → `\\@namedef{{ver@fontenc.sty}}{{...}}` + fontspec 字体声明
- `Cannot use XeTeXglyph with ...` → 该 Type1 字体不可用，`\\@namedef{{ver@<pkg>.sty}}{{...}}` 让字体包空操作
- `Option clash for package X` → `\\PassOptionsToPackage{{<opts>}}{{X}}`
- `\\pdfoutput` → `\\providecommand{{\\pdfoutput}}{{}}`
- `Undefined control sequence \\xxx` 来自某 .sty → `\\providecommand{{\\xxx}}{{}}` 空操作
"""


def _read_preamble(main_tex: Path, max_lines: int = 80) -> str:
    text = main_tex.read_text(encoding="utf-8", errors="ignore")
    lines = text.splitlines()
    # 取到 \begin{document} 之前，最多 max_lines 行
    end = next((i for i, l in enumerate(lines) if "\\begin{document}" in l), len(lines))
    return "\n".join(lines[: min(end, max_lines)])


def _read_cls_context(src_dir: Path, errors: str, max_lines: int = 60) -> str:
    """报错指向的 .cls/.sty 文件（取报错行附近 ±15 行）。"""
    # 形如 "fairmeta.cls:26:" 或 "(fairmeta.cls" 的文件名
    m = re.search(r"([\w\-]+\.cls):(\d+)", errors)
    if not m:
        return ""
    fname, lineno = m.group(1), int(m.group(2))
    f = src_dir / fname
    if not f.exists():
        return ""
    lines = f.read_text(encoding="utf-8", errors="ignore").splitlines()
    lo, hi = max(0, lineno - 16), min(len(lines), lineno + 15)
    body = "\n".join(f"{i+1:>4}: {lines[i]}" for i in range(lo, hi))
    return f"\n## 报错所在模板文件 `{fname}`（第 {lineno} 行附近）\n```latex\n{body}\n```\n"


def _extract_errors(log_text: str, max_chars: int = 3500) -> str:
    """提取日志中的错误段：`!` 开头的 TeX 错误 + 前后各几行，去掉噪声。"""
    lines = log_text.splitlines()
    hits = [i for i, l in enumerate(lines) if l.startswith("!") or l.startswith("error:")]
    if not hits:
        return log_text[-max_chars:]
    out: list[str] = []
    for i in hits[:6]:
        seg = lines[max(0, i - 2): i + 8]
        out.append("\n".join(seg))
    text = "\n\n...\n\n".join(out)
    return text[-max_chars:]


async def ai_fix(
    cfg: dict,
    main_tex: Path,
    log_text: str,
    existing_stubs: str,
) -> str | None:
    """让 LLM 诊断编译错误，返回兼容层补丁代码；无法修复返回 None。"""
    errors = _extract_errors(log_text)
    if not errors.strip():
        return None
    prompt = AI_FIX_PROMPT.format(
        errors=errors,
        preamble=_read_preamble(main_tex),
        cls_section=_read_cls_context(main_tex.parent, log_text),
        existing_stubs=existing_stubs.strip() or "(空)",
    )
    tr = Translator(cfg=cfg)
    try:
        reply = await tr._chat_raw(
            "你是 LaTeX 编译错误诊断专家，只输出 LaTeX 代码。",
            prompt,
        )
    except Exception:  # noqa: BLE001
        return None
    reply = reply.strip()
    if not reply or reply == "NOFIX" or "NOFIX" in reply[:40]:
        return None
    # 剥掉可能的 markdown 围栏
    reply = re.sub(r"^```(?:latex|tex)?\s*\n|\n```\s*$", "", reply).strip()
    # 安全检查：拒绝高风险补丁（写文件/执行系统命令/重定义核心命令）
    if re.search(r"\\(immediate\w*\s+)?(write18|input|include|openout|catcode)", reply):
        return None
    # 重定义 LaTeX 核心排版命令（\color/\textbf/\section…）风险极高：
    # 会悄悄改变全文排版，且往往是在"绕"问题而非修根因。
    # 只允许通过 \AddToHook{package/x/after} 定向覆盖某个包内的命令。
    core_cmds = re.findall(
        r"\\(?:renewcommand|RenewDocumentCommand|def|gdef|DeclareRobustCommand)\s*\\?"
        r"(color|textbf|textit|section|subsection|caption|label|ref|cite|usepackage|documentclass)\b",
        reply,
    )
    if core_cmds:
        return None
    # 补丁过长（>40 行）大概率是过度工程，拒绝
    if reply.count("\n") > 40:
        return None
    return reply
