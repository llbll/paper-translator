"""服务启动入口：python server.py [端口]

默认 http://127.0.0.1:8900
设置 PORT 环境变量时绑定 0.0.0.0（容器/云部署），否则仅监听本机。
"""
import os
import sys

import uvicorn

from app.core import engine_pdf


def main() -> None:
    # BabelDOC 模型/字体下载默认走国内镜像（已有 HF_ENDPOINT 时尊重现有值）
    os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")

    port = int(sys.argv[1]) if len(sys.argv) > 1 else int(os.environ.get("PORT", "8900"))
    host = "0.0.0.0" if os.environ.get("PORT") or os.environ.get("PAPER_PUBLIC") else "127.0.0.1"

    # 后台预热 BabelDOC 模型/字体（不阻塞启动）
    engine_pdf.warmup_async()

    print(f"\n  论文翻译工具已启动: http://{host}:{port}\n")
    uvicorn.run("app.routes:app", host=host, port=port, log_level="warning")


if __name__ == "__main__":
    main()
