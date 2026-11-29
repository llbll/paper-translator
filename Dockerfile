# 论文翻译工具容器（魔搭创空间 / Hugging Face Spaces / 任意 Docker 主机）
# 本地构建: docker build -t paper-translator .
# 本地运行: docker run -p 7860:7860 -e PAPER_API_KEY=sk-xxx paper-translator
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PORT=7860 \
    PAPER_PUBLIC=1 \
    # 数据持久化目录（魔搭创空间自动挂载 /mnt/workspace，重启不丢缓存与任务记录）
    PAPER_DATA_DIR=/mnt/workspace/data \
    # 国内下载 BabelDOC 版面模型走镜像
    HF_ENDPOINT=https://hf-mirror.com \
    # tectonic/babeldoc 缓存持久化
    XDG_CACHE_HOME=/mnt/workspace/.cache \
    XDG_DATA_HOME=/mnt/workspace/.local/share \
    HOME=/mnt/workspace/home

# Liberation 字体 = Times/Arial/Courier 的同度量替代；Noto CJK 兜底中文
RUN apt-get update && apt-get install -y --no-install-recommends \
        fonts-liberation \
        fonts-noto-cjk \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
RUN python scripts/setup_tectonic.py

# 非根用户运行（HF/魔搭要求）；持久目录权限就绪
RUN useradd -m -u 1000 appuser \
    && mkdir -p /mnt/workspace/data /mnt/workspace/.cache /mnt/workspace/home \
    && chown -R appuser:appuser /app /mnt/workspace
USER appuser

EXPOSE 7860
CMD ["python", "server.py"]
