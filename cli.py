"""命令行入口。

用法:
  python cli.py arxiv 2410.04924          # arXiv 论文 → LaTeX 源码翻译 → PDF
  python cli.py arxiv https://arxiv.org/abs/2410.04924
  python cli.py file paper.pdf            # PDF → 保留排版 单语+双语
  python cli.py file source.zip           # LaTeX 源码包 → 翻译 → PDF
  python cli.py test                      # 测试 API 连通性

选项:
  --mock            不调用真实 API，走 mock 翻译（流水线自检）
  --output DIR      输出目录（默认 ./output）
"""
from __future__ import annotations

import argparse
import asyncio
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from app.core import config as config_mod  # noqa: E402
from app.core import engine_latex  # noqa: E402
from app.core.engine_pdf import translate_pdf  # noqa: E402
from app.core.translator import Translator  # noqa: E402


async def cmd_arxiv(source: str, mock: bool, output: str) -> int:
    cfg = config_mod.load()
    if output:
        cfg["output_dir"] = output
    if not mock and not cfg.get("api_key"):
        print("✗ 未配置 API Key，请先运行网页版在设置中保存，或编辑 config.json")
        return 1
    tid = uuid.uuid4().hex[:12]

    if mock:
        await engine_latex.run_latex_task(tid, source, cfg=cfg, mock=True)
    else:
        from app.core.translator import Translator  # noqa: F401

        await engine_latex.run_latex_task(tid, source, cfg=cfg)
    _print_results(tid)
    return 0


async def cmd_file(path: str, mock: bool, output: str) -> int:
    cfg = config_mod.load()
    if output:
        cfg["output_dir"] = output
    p = Path(path)
    if not p.exists():
        print(f"✗ 文件不存在: {p}")
        return 1

    tid = uuid.uuid4().hex[:12]
    if p.suffix.lower() == ".pdf":
        if not mock and not cfg.get("api_key"):
            print("✗ 未配置 API Key（config.json）")
            return 1
        out_dir = Path(cfg["output_dir"]) / tid
        print(f"开始翻译 PDF: {p.name}（首次运行 BabelDOC 需下载模型，请耐心等待）")
        outputs = await translate_pdf(tid, p, out_dir, cfg)
        for o in outputs:
            print(f"  ✓ {o}")
    else:
        if not mock and not cfg.get("api_key"):
            print("✗ 未配置 API Key（config.json）")
            return 1
        await engine_latex.run_latex_task(tid, str(p), cfg=cfg, mock=mock)
        _print_results(tid)
    return 0


def _print_results(tid: str) -> None:
    from app.core import tasks as tasks_mod

    t = tasks_mod.get(tid)
    if not t:
        return
    print(f"\n[{t['status']}] {t['title']}")
    for line in t["log"][-8:]:
        print("  " + line)
    for r in t["results"]:
        print(f"  ✓ 产物: {r['path']}")


async def cmd_test() -> int:
    cfg = config_mod.load()
    if not cfg.get("api_key"):
        print("✗ 未配置 API Key。请编辑 config.json 填入 api_key，或启动网页版 python server.py 在设置页填写")
        return 1
    print(f"测试连接: {cfg['base_url']}  model={cfg['model']}")
    tr = Translator(cfg=cfg)
    res = await tr.test_connection()
    if res["ok"]:
        print(f"✓ 连接成功，模型回复: {res['reply']}")
        return 0
    print(f"✗ 连接失败: {res['error']}")
    return 1


def main() -> None:
    ap = argparse.ArgumentParser(description="论文翻译工具 CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p1 = sub.add_parser("arxiv", help="翻译 arXiv 论文（LaTeX 源码路线）")
    p1.add_argument("source", help="arXiv 链接/ID/本地源码包路径")
    p1.add_argument("--mock", action="store_true")
    p1.add_argument("--output", default="")

    p2 = sub.add_parser("file", help="翻译本地文件（.pdf 走排版引擎，.zip/.tex 走 LaTeX 路线）")
    p2.add_argument("path")
    p2.add_argument("--mock", action="store_true")
    p2.add_argument("--output", default="")

    sub.add_parser("test", help="测试 API 连通性")

    args = ap.parse_args()
    if args.cmd == "arxiv":
        code = asyncio.run(cmd_arxiv(args.source, args.mock, args.output))
    elif args.cmd == "file":
        code = asyncio.run(cmd_file(args.path, args.mock, args.output))
    else:
        code = asyncio.run(cmd_test())
    sys.exit(code)


if __name__ == "__main__":
    main()
