"""LLM 适配层：三种协议直连（OpenAI 兼容 / OpenAI Responses / Anthropic 兼容）。

- 任意 OpenAI 兼容服务商或中转聚合平台，仅需 base_url + api_key + model
- 429 / 超时指数退避重试；401/403/404/欠费等致命错误立即失败
- 译文按 (model, prompt) hash 缓存到 .cache/，重复任务零成本
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from pathlib import Path

import httpx

from . import config as config_mod

ANTHROPIC_VERSION = "2023-06-01"

# 译文缓存：跟随数据目录（云部署时持久化）
CACHE_DIR = config_mod.DATA_DIR / ".cache"
CACHE_DIR.mkdir(parents=True, exist_ok=True)

SYSTEM_PROMPT = """你是一位专业的学术论文翻译引擎。请将用户提供的 LaTeX 论文片段从{src}翻译成{tgt}。

严格遵守：
1. 只输出翻译结果，不要任何解释、前缀或引号。
2. 保持学术文风，术语准确，符合中文论文表达习惯。
3. 保护标记（如 ⟦0⟧、⟦1⟧ 等占位符）必须原样保留，不得增删、改写或移动到句外。
4. LaTeX 命令与数学公式已用占位符隐藏，你只需翻译普通文本。
5. 专有名词若不确定，首次出现时在括号内附英文原文。
6. 紧邻保护标记（⟦N⟧）的标点保持英文半角原样（如 ":" "," "."），不要换成全角——全角标点紧跟 LaTeX 命令会引发编译错误。中文句子内部的标点正常使用全角。"""


def _cache_key(model: str, system: str, user: str) -> Path:
    h = hashlib.sha1(f"{model}||{system}||{user}".encode()).hexdigest()
    return CACHE_DIR / f"{h}.json"


def _cache_get(key: Path) -> str | None:
    if key.exists():
        try:
            data = json.loads(key.read_text(encoding="utf-8"))
            return data.get("text")
        except Exception:  # noqa: BLE001
            return None
    return None


def _cache_put(key: Path, model: str, text: str) -> None:
    key.write_text(json.dumps({"model": model, "text": text}), encoding="utf-8")


class FatalLLMError(RuntimeError):
    """不可重试的 LLM 错误（鉴权失败/模型不存在/欠费等），应立即中止任务。"""


class Translator:
    """异步 LLM 翻译器。传入 mock=True 可脱离 API 做流水线自检。"""

    def __init__(
        self,
        cfg: dict | None = None,
        mock: bool = False,
    ) -> None:
        merged = {k: v for k, v in config_mod.DEFAULTS.items()}
        merged.update(config_mod.load())
        if cfg:
            merged.update(cfg)
        self.cfg = merged
        self.mock = mock
        self._http: httpx.AsyncClient | None = None
        self._sem = asyncio.Semaphore(int(self.cfg.get("concurrency", 6)))

    @property
    def http(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(timeout=180)
        return self._http

    # ---------------- 协议相关 ----------------
    @property
    def protocol(self) -> str:
        return self.cfg.get("protocol") or "openai"

    def _base(self) -> str:
        return (self.cfg.get("base_url") or "").rstrip("/")

    def _headers(self) -> dict:
        key = self.cfg.get("api_key") or "sk-noop"
        if self.protocol == "anthropic":
            return {
                "x-api-key": key,
                "anthropic-version": ANTHROPIC_VERSION,
                "content-type": "application/json",
            }
        return {"Authorization": f"Bearer {key}", "content-type": "application/json"}

    async def _request(self, url: str, payload: dict) -> httpx.Response:
        """单次 POST，带指数退避重试；致命状态码立即抛 FatalLLMError。"""
        delay = 2.0
        last_err: Exception | None = None
        for _ in range(5):
            try:
                async with self._sem:
                    resp = await self.http.post(url, headers=self._headers(), json=payload)
                if resp.status_code in (401, 402, 403, 404):
                    body = resp.text[:300]
                    raise FatalLLMError(
                        f"LLM 请求被拒绝（HTTP {resp.status_code}）: {body}"
                    )
                resp.raise_for_status()
                return resp
            except FatalLLMError:
                raise
            except Exception as e:  # noqa: BLE001
                last_err = e
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30)
        raise RuntimeError(f"LLM 请求失败（重试 5 次后）: {last_err}")

    async def _chat_raw(self, system: str, user_text: str) -> str:
        """按协议调用并提取文本。"""
        base = self._base()
        if self.protocol == "anthropic":
            resp = await self._request(
                f"{base}/v1/messages" if not base.endswith("/v1") else f"{base}/messages",
                {
                    "model": self.cfg["model"],
                    "max_tokens": 4096,
                    "system": system,
                    "messages": [{"role": "user", "content": user_text}],
                    "temperature": 0.1,
                },
            )
            data = resp.json()
            parts = [
                c.get("text", "")
                for c in data.get("content", [])
                if c.get("type") == "text"
            ]
            return "".join(parts).strip()

        if self.protocol == "openai_responses":
            resp = await self._request(
                f"{base}/responses",
                {
                    "model": self.cfg["model"],
                    "instructions": system,
                    "input": user_text,
                    "temperature": 0.1,
                },
            )
            data = resp.json()
            # Responses 原始 JSON: output[] → message → content[] → output_text
            texts = []
            for item in data.get("output", []):
                if item.get("type") == "message":
                    for c in item.get("content", []):
                        if c.get("type") in ("output_text", "text"):
                            texts.append(c.get("text", ""))
            if not texts and isinstance(data.get("output_text"), str):
                texts = [data["output_text"]]
            return "\n".join(texts).strip()

        # OpenAI 兼容（chat/completions）
        resp = await self._request(
            f"{base}/chat/completions",
            {
                "model": self.cfg["model"],
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user_text},
                ],
                "temperature": 0.1,
            },
        )
        return (resp.json()["choices"][0]["message"]["content"] or "").strip()

    def _system_prompt(self) -> str:
        return SYSTEM_PROMPT.format(
            src=self.cfg.get("source_lang", "English"),
            tgt=self.cfg.get("target_lang", "简体中文"),
        )

    async def _chat(self, user_text: str) -> str:
        """单段翻译：查缓存 → 按协议请求 → 写缓存。"""
        system = self._system_prompt()
        key = _cache_key(self.cfg["model"], system, user_text)
        cached = _cache_get(key)
        if cached is not None:
            return cached

        if self.mock:
            return _mock_translate(user_text)

        text = await self._chat_raw(system, user_text)
        _cache_put(key, self.cfg["model"], text)
        return text

    async def translate(self, text: str) -> str:
        return await self._chat(text)

    async def translate_batch(
        self,
        items: list[str],
        on_progress=None,
    ) -> list[str | None]:
        """并发翻译一组片段，保持顺序。on_progress(done, total)。

        返回结果列表：单段失败为 None（调用方回退原文）；
        遇到致命错误（如鉴权失败）抛 FatalLLMError 并中止全部剩余请求。
        """
        total = len(items)
        done = 0
        lock = asyncio.Lock()
        results: list[str | None] = [None] * total
        abort = asyncio.Event()
        fatal: list[FatalLLMError] = []

        async def one(i: int) -> None:
            nonlocal done
            if abort.is_set():
                return
            try:
                results[i] = await self._chat(items[i])
            except FatalLLMError as e:
                fatal.append(e)
                abort.set()
                return
            except Exception:  # noqa: BLE001 - 单段失败不拖死整批
                return
            async with lock:
                done += 1
                if on_progress:
                    on_progress(done, total)

        await asyncio.gather(*(one(i) for i in range(total)))
        if fatal:
            raise fatal[0]
        return results

    async def test_connection(self) -> dict:
        """连通性测试：发一条极短请求。"""
        if self.mock:
            return {"ok": True, "reply": "[mock] 连接正常"}
        try:
            reply = await self._chat_raw(
                "你是连通性测试助手。", "回复 OK 两个字，不要任何其他内容。"
            )
            return {"ok": True, "reply": reply or "(空回复)"}
        except FatalLLMError as e:
            return {"ok": False, "error": str(e)}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}


async def list_available_models(cfg: dict) -> list[str]:
    """按协议拉取服务商可用模型列表。"""
    merged = dict(config_mod.DEFAULTS)
    merged.update(config_mod.load())
    merged.update(cfg or {})
    protocol = merged.get("protocol") or "openai"
    base = (merged.get("base_url") or "").rstrip("/")
    if not base:
        raise ValueError("未配置 Base URL")
    key = merged.get("api_key") or ""
    if protocol == "anthropic":
        headers = {
            "x-api-key": key,
            "anthropic-version": ANTHROPIC_VERSION,
        }
        url = f"{base}/models" if base.endswith("/v1") else f"{base}/v1/models"
    else:
        headers = {"Authorization": f"Bearer {key}"}
        url = f"{base}/models"

    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.get(url, headers=headers)
        resp.raise_for_status()
        data = resp.json()

    # OpenAI 兼容格式 {"data": [{"id": ...}]}；Anthropic 同构
    items = data.get("data") or data.get("models") or []
    ids = sorted({m.get("id") or m.get("name") or "" for m in items} - {""})
    return ids


_MOCK_MAP = {
    "Abstract": "摘要",
    "Introduction": "引言",
    "Introduction.": "引言。",
    "Related Work": "相关工作",
    "Conclusion": "结论",
    "References": "参考文献",
    "Experiment": "实验",
    "Method": "方法",
    "Results": "结果",
    "we": "我们",
    "the": "该",
    "This paper": "本文",
}


def _mock_translate(text: str) -> str:
    """流水线自检用：把英文词替换为【】包裹，验证占位符与回填链路。"""

    def repl(m: re.Match) -> str:
        word = m.group(0)
        return _MOCK_MAP.get(word, f"【{word}】")

    # 不碰占位符 ⟦N⟧ 与纯符号
    return re.sub(r"[A-Za-z][A-Za-z0-9\-']*", repl, text)
