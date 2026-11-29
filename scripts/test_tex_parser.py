"""smoke test: tex_parser 解析正确性检查"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.core.tex_parser import parse_tex, PLACEHOLDER_SCAN  # noqa: E402

SAMPLE = r"""
\documentclass{article}
\usepackage{amsmath,graphicx,hyperref}
\newcommand{\method}{FastTrans}
\newcommand{\loss}[1]{\mathcal{L}_{#1}}
\title{A Fast Framework for Paper Translation}
\author{Jane Doe \and John Smith}
\date{2024}

\begin{document}
\maketitle

\begin{abstract}
This paper proposes \method{}, a novel framework.
We achieve $F_1 = 92.3$ on the benchmark, improving over \cite{vaswani2017}.
See Figure~\ref{fig:arch} for details. % 保留注释
\end{abstract}

\section{Introduction}
Recent advances in large language models~\cite{gpt4, llama2} have shown
remarkable capabilities. However, existing tools \emph{ignore} the layout.

The core equation is:
\begin{equation}
  \loss{cls} = -\sum_i y_i \log \hat{y}_i
\end{equation}
where $\hat{y}_i$ denotes the prediction.

\begin{figure}[t]
  \centering
  \includegraphics[width=0.8\textwidth]{fig1.pdf}
  \caption{Overall architecture of \method{}.}
  \label{fig:arch}
\end{figure}

\subsection{Contributions}
\begin{itemize}
  \item We propose a masking strategy that protects formulas.
  \item We compile translated sources back to PDF with Tectonic.
\end{itemize}

Display math also appears inline \[ e^{i\pi} + 1 = 0 \] in text.

\section{Conclusion}
Our results demonstrate the effectiveness. Future work includes multilingual support.
\end{document}
"""

result = parse_tex(SAMPLE)

print("=== BLOCKS ===")
for i, b in enumerate(result.blocks):
    tag = "TRANS" if b.kind == "translate" else "verb "
    text = b.text.replace("\n", "\\n\n        ")
    print(f"[{i:02d}] {tag}: {text!r}")

print("\n=== PLACEHOLDERS ===")
for idx, ph in enumerate(result.placeholders):
    print(f"⟦{idx}⟧ = {ph!r}")

# ---- 校验 ----
errors = []

# 1. 占位符完整性：原文中所有数学/命令都应被保留（在占位符原文中）
all_text = "".join(b.text for b in result.blocks) + "".join(result.placeholders)
must_keep = [
    r"\usepackage{amsmath,graphicx,hyperref}",
    r"\newcommand{\method}{FastTrans}",
    r"\newcommand{\loss}[1]{\mathcal{L}_{#1}}",
    r"\author{Jane Doe \and John Smith}",
    r"$F_1 = 92.3$",
    r"\cite{vaswani2017}",
    r"\ref{fig:arch}",
    r"% 保留注释",
    r"\begin{equation}",
    r"\loss{cls} = -\sum_i y_i \log \hat{y}_i",
    r"\includegraphics[width=0.8\textwidth]{fig1.pdf}",
    r"\label{fig:arch}",
    r"\[ e^{i\pi} + 1 = 0 \]",
    r"\begin{itemize}",
    r"\item",
    r"\begin{abstract}",
    r"\end{document}",
    r"\maketitle",
    r"\begin{figure}[t]",
]
for s in must_keep:
    if s not in all_text:
        errors.append(f"丢失: {s!r}")

# 2. 可翻译块应包含英文正文
trans_texts = [b.text for b in result.blocks if b.kind == "translate"]
joined = "\n".join(trans_texts)
for need in ["This paper proposes", "A Fast Framework", "Introduction",
             "Overall architecture", "We propose a masking strategy",
             "Our results demonstrate"]:
    if need not in joined:
        errors.append(f"应可翻译但缺失: {need!r}")

# 3. 可翻译块中不应出现数学内容泄漏
for bad in [r"\loss{cls}", r"$\hat{y}_i$", "e^{i\\pi}", r"\mathcal"]:
    if bad in joined:
        errors.append(f"数学泄漏到翻译块: {bad!r}")

# 4. 翻译块中的占位符编号都有效
for b in result.blocks:
    if b.kind == "translate":
        for m in PLACEHOLDER_SCAN.finditer(b.text):
            if int(m.group(1)) >= len(result.placeholders):
                errors.append(f"占位符越界: {m.group(0)}")

# 5. 重建不变性：还原所有占位符后拼接，必须与原文逐字节一致
from app.core.tex_parser import restore  # noqa: E402
rebuilt = "".join(
    restore(b.text, result.placeholders) if b.kind == "translate" else b.text
    for b in result.blocks
)
if rebuilt != SAMPLE:
    # 找出第一个差异位置
    for k, (a, b_) in enumerate(zip(SAMPLE, rebuilt)):
        if a != b_:
            errors.append(f"重建不一致 @{k}: 原文={SAMPLE[k:k+30]!r} 重建={rebuilt[k:k+30]!r}")
            break
    else:
        errors.append(f"重建长度不一致: {len(SAMPLE)} vs {len(rebuilt)}")

if errors:
    print("\n!!! FAILED !!!")
    for e in errors:
        print(" -", e)
    sys.exit(1)
print("\n=== ALL CHECKS PASSED ===")
print(f"blocks: {len(result.blocks)}, translate: {len(trans_texts)}, placeholders: {len(result.placeholders)}")
