"""冒烟测试：mock 翻译走通 LaTeX 流水线（解析→分段→mock 翻译→回填→产物）。

用法: python -I scripts/smoke_test.py
"""
import asyncio
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

SAMPLE = r"""\documentclass{article}
\usepackage{amsmath,graphicx,hyperref}
\newcommand{\method}{FastTrans}
\title{A Fast Framework for Paper Translation}
\author{Jane Doe}
\begin{document}
\maketitle

\begin{abstract}
This paper proposes \method{}, a novel framework.
We achieve $F_1 = 92.3$ on the benchmark, improving over \cite{vaswani2017}.
\end{abstract}

\section{Introduction}
Recent advances in large language models~\cite{gpt4} have shown
remarkable capabilities. However, existing tools \emph{ignore} the layout.

The core equation is:
\begin{equation}
  E = mc^2
\end{equation}
where $\hat{y}_i$ denotes the prediction.

\begin{figure}[t]
  \centering
  \includegraphics[width=0.8\textwidth]{fig1.pdf}
  \caption{Overall architecture of \method{}.}
  \label{fig:arch}
\end{figure}

\section{Conclusion}
Our results demonstrate the effectiveness.
\end{document}
"""


async def main() -> int:
    from app.core import engine_latex, tasks

    tasks.PERSIST_ENABLED = False  # 测试任务不写入真实历史

    # 准备输入
    tmp_in = ROOT / ".cache" / "smoke_input"
    tmp_in.mkdir(parents=True, exist_ok=True)
    tex_in = tmp_in / "demo.tex"
    tex_in.write_text(SAMPLE, encoding="utf-8")

    task = tasks.create("latex", "冒烟测试", {"source": str(tex_in)})
    tid = task["id"]

    try:
        await engine_latex.run_latex_task(tid, str(tex_in), cfg={
            "output_dir": str(ROOT / ".cache" / "smoke_out"),
            "concurrency": 4,
        }, mock=True)
    except Exception as e:  # noqa: BLE001
        print(f"[FAIL] 任务异常: {e}")
        import traceback
        traceback.print_exc()
        return 1

    t = tasks.get(tid)
    print(f"\nstatus={t['status']}  progress={t['progress']}")
    for line in t["log"]:
        print("  log:", line)

    out_dir = ROOT / ".cache" / "smoke_out" / tid
    ok = True

    # 1. 任务完成
    if t["status"] != "done":
        ok = False
        print("[FAIL] 任务未完成")

    # 2. 翻译后的 tex 存在且内容被 mock 翻译
    zh_tex = out_dir / "work" / "src" / "demo.tex"
    if not zh_tex.exists():
        ok = False
        print("[FAIL] 翻译后 tex 不存在")
    else:
        content = zh_tex.read_text(encoding="utf-8")
        checks = {
            "公式保留": r"E = mc^2" in content,
            "cite保留": r"\cite{vaswani2017}" in content,
            "figure保留": r"\includegraphics[width=0.8\textwidth]{fig1.pdf}" in content,
            "section命令完整且参数被译": r"\section{引言}" in content,
            "abstract正文被译": "【This】" in content,
            "中文出现": re.search(r"[\u4e00-\u9fff]", content) is not None,
            "原文件不含编译注入物（源码不动）": (
                "ctex" not in content and "pt_compat" not in content
            ),
            "author未译": r"\author{Jane Doe}" in content,
            "caption命令完整": r"\caption{" in content and "【caption】" not in content,
            "结构完整": "\\end{document}" in content and "\\begin{document}" in content,
        }
        for name, passed in checks.items():
            print(f"  [{'OK' if passed else 'FAIL'}] {name}")
            ok = ok and passed

    # 3. HTML 对照与 zip
    if (out_dir / "bilingual.html").exists():
        print("  [OK] bilingual.html")
    else:
        ok = False
        print("  [FAIL] bilingual.html 缺失")
    if (out_dir / "translated_source.zip").exists():
        print("  [OK] translated_source.zip")
    else:
        ok = False
        print("  [FAIL] zip 缺失")

    print("\n=== SMOKE TEST " + ("PASSED ===" if ok else "FAILED ==="))
    return 0 if ok else 1


import re  # noqa: E402

if __name__ == "__main__":
    code = asyncio.run(main())
    shutil.rmtree(ROOT / ".cache" / "smoke_input", ignore_errors=True)
    sys.exit(code)
