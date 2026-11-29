"""配置读写：config.json 存储 LLM API 与翻译偏好。

api_key 属敏感信息，仅落盘本地 config.json，接口返回时脱敏。
云部署（HF Spaces/魔搭创空间/Docker）时：
- 环境变量覆盖密钥：PAPER_API_KEY / PAPER_BASE_URL / PAPER_MODEL / PAPER_PROTOCOL
- 数据目录持久化：PAPER_DATA_DIR（如魔搭的 /mnt/workspace/data），缓存/产物/配置统一落这里
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent.parent

# 数据目录：默认跟随项目根目录；云部署时指向持久化挂载
DATA_DIR = Path(os.environ.get("PAPER_DATA_DIR") or ROOT)
CONFIG_PATH = (DATA_DIR if os.environ.get("PAPER_DATA_DIR") else ROOT) / "config.json"

ENV_OVERRIDES = {
    "PAPER_API_KEY": "api_key",
    "PAPER_BASE_URL": "base_url",
    "PAPER_MODEL": "model",
    "PAPER_PROTOCOL": "protocol",
}

DEFAULTS: dict[str, Any] = {
    "base_url": "https://open.bigmodel.cn/api/paas/v4/",
    "api_key": "",
    "model": "glm-4-flash",
    # 通信协议: openai (chat/completions) | openai_responses | anthropic
    "protocol": "openai",
    "source_lang": "English",
    "target_lang": "简体中文",
    # LLM 并发请求数
    "concurrency": 6,
    # 输出目录
    "output_dir": str(DATA_DIR / "output"),
}


def load() -> dict[str, Any]:
    cfg = dict(DEFAULTS)
    if CONFIG_PATH.exists():
        try:
            cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
        except Exception:  # noqa: BLE001 - 配置损坏时回退默认值
            pass
    for env, key in ENV_OVERRIDES.items():
        v = os.environ.get(env)
        if v:
            cfg[key] = v
    return cfg


def save(patch: dict[str, Any]) -> dict[str, Any]:
    """合并写入配置。"""
    cfg = load()
    cfg.update({k: v for k, v in patch.items() if k in DEFAULTS})
    CONFIG_PATH.write_text(
        json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return cfg


def masked(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """返回脱敏后的配置（供前端展示）。"""
    cfg = cfg or load()
    out = dict(cfg)
    key = out.get("api_key") or ""
    out["api_key_set"] = bool(key)
    out["api_key"] = (key[:3] + "..." + key[-4:]) if len(key) > 8 else ("***" if key else "")
    return out
