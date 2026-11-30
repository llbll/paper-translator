"""tex_parser 边界用例测试：覆盖真实论文中的疑难 LaTeX 结构。

每个用例校验：① 重建逐字节一致 ② 数学/引用等保护到位 ③ 可翻译内容完整。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.core.tex_parser import (  # noqa: E402
    parse_tex, restore, validate_translation, extract_placeholders,
)

CASES = [
    # (名称, 片段, 期望保留原文子串, 期望出现在翻译块的内容)
    (
        "嵌套结构命令",
        r"\textbf{bold \emph{inner} tail} end",
        [],
        ["bold", "inner", "tail"],
    ),
    (
        "natbib 可选参数引用",
        r"as shown \citep[see][p.~3]{key2019} here",
        [r"\citep[see][p.~3]{key2019}"],
        ["as shown", "here"],
    ),
    (
        "转义美元符号",
        r"it costs \$5 and \$10 total",
        [r"\$"],
        ["it costs"],
    ),
    (
        "verbatim 环境",
        "before\n\\begin{verbatim}\ndef f(x): # $not math$\n\\end{verbatim}\nafter",
        ["def f(x): # $not math$"],
        ["before", "after"],
    ),
    (
        "href 双参数",
        r"see \href{https://example.com/a?b=1}{the link} ok",
        ["https://example.com/a?b=1", "the link"],
        ["see"],
    ),
    (
        "章节标题含数学",
        r"\section{The $k$-means method}",
        ["$k$"],
        ["-means method"],
    ),
    (
        "表格内容",
        "\\begin{tabular}{cc}\nA & B \\\\\nC & D \\\\\n\\end{tabular}",
        [],
        ["A", "B", "C", "D"],
    ),
    (
        "item 可选参数",
        "\\begin{itemize}\n\\item[+] plus one\n\\item plain\n\\end{itemize}",
        ["\\item[+]"],
        ["plus one", "plain"],
    ),
    (
        "公式内注释与中文已有文本",
        "模型输入 $x$ 与 \\cite{zhang} 的结果 % 内部注释\n一致。",
        ["% 内部注释"],
        ["模型输入", "一致"],
    ),
    (
        "includegraphics 带命令参数",
        r"\includegraphics[width=\textwidth]{figs/demo.png}",
        [r"\includegraphics[width=\textwidth]{figs/demo.png}"],
        [],
    ),
    (
        "未知自定义环境",
        "in \\begin{myenv}custom body\\end{myenv} out",
        ["\\begin{myenv}"],
        ["custom body"],
    ),
    (
        "脚注内引用",
        r"text\footnote{see \cite{wang2020} details}",
        [r"\cite{wang2020}"],
        ["text", "see", "details"],
    ),
    (
        "newcommand 深层嵌套",
        r"\newcommand{\fig}[2]{\includegraphics[width=#1]{#2}}",
        [r"\newcommand{\fig}[2]{\includegraphics[width=#1]{#2}}"],
        [],
    ),
    (
        "par 命令切段",
        "first paragraph\\par second one",
        [],
        ["first paragraph", "second one"],
    ),
    (
        "displaymath 与 multline",
        "\\[ a + b \\]\ntext between\n\\begin{multline}\nx \\\\ y\n\\end{multline}\ntail",
        ["a + b", "x \\\\ y"],
        ["text between", "tail"],
    ),
]

failures = []
for name, src, must_keep, must_translate in CASES:
    res = parse_tex(src)
    # ① 重建逐字节一致
    rebuilt = "".join(
        restore(b.text, res.placeholders) if b.kind == "translate" else b.text
        for b in res.blocks
    )
    if rebuilt != src:
        diffs = next(
            (k for k, (a, b_) in enumerate(zip(src, rebuilt)) if a != b_),
            min(len(src), len(rebuilt)),
        )
        failures.append(f"[{name}] 重建不一致 @{diffs}: {src[max(0,diffs-15):diffs+25]!r}")
        continue
    # ② 保护内容在占位符原文或 verbatim 块中
    all_raw = "".join(res.placeholders) + "".join(
        b.text for b in res.blocks if b.kind == "verbatim"
    )
    for keep in must_keep:
        if keep not in all_raw:
            failures.append(f"[{name}] 保护丢失: {keep!r}")
    # ③ 可翻译内容出现在 translate 块
    trans = "\n".join(b.text for b in res.blocks if b.kind == "translate")
    for t in must_translate:
        if t not in trans:
            failures.append(f"[{name}] 应可翻译但缺失: {t!r}")
    # ④ 翻译块无保护内容泄漏
    for keep in must_keep:
        if keep in trans and not any(k in keep for k in must_translate):
            failures.append(f"[{name}] 保护内容泄漏到翻译块: {keep!r}")

# 校验器模糊恢复测试
res = parse_tex(r"a \cite{x2024} b")
orig = next(b.text for b in res.blocks if b.kind == "translate")
expected = extract_placeholders(orig)
if not validate_translation(orig.replace("⟦", "[").replace("⟧", "]"), expected):
    failures.append("[校验器] 模糊占位符 [N] 未被接受")

# 回填修复：占位符原文以 \命令 结尾、译文里紧跟 CJK → 自动补 {} 隔开宏名
# （真实 bug：FAIR 模板 \name 的中文译文 "\name的整体流程" 被解析成宏名 "name的"）
res = parse_tex(r"\textbf{Overall Pipeline of \name.}")
blk = next(b for b in res.blocks if b.kind == "translate")
zh = blk.text.replace("Overall Pipeline of", "").replace(".", "的整体流程。")
r = restore(zh, res.placeholders)
if r"\name{}的整体流程" not in r:
    failures.append(f"[宏名+CJK] 未补 {{}}: {r!r}")
# 反向：后面不是 CJK 时不应多加 {}
res2 = parse_tex(r"see \name here")
blk2 = next(b for b in res2.blocks if b.kind == "translate")
r2 = restore(blk2.text, res2.placeholders)
if r"\name{}" in r2:
    failures.append(f"[宏名+CJK] 非 CJK 场景误加 {{}}: {r2!r}")

if failures:
    print(f"!!! {len(failures)} 个边界用例失败 !!!")
    for f in failures:
        print("  ✗", f)
    sys.exit(1)
print(f"=== 全部 {len(CASES)} 个边界用例 + 校验器测试通过 ===")
