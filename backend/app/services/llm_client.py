# -*- coding: utf-8 -*-
"""
LLM 客户端封装
支持 OpenAI 兼容接口 (LiteLLM 代理)
"""

import ipaddress
import json
import logging
import os
from typing import Optional
from datetime import datetime
from urllib.parse import urlsplit

import httpx
import openai
import requests

from app.config import get_config
from .credentials import resolve_api_key

logger = logging.getLogger(__name__)
config = get_config()


def reading_request_options(model):
    """全文阅读与编辑任务保留轻量思考，避免默认深思挤占正文输出。"""
    name = model.rsplit("/", 1)[-1].casefold()
    return {"reasoning_effort": "low"} if name in {"deepseek-v4.1-flash", "deepseek-v4.1-flash-1017", "deepseek-flash"} else {}


def upstream_options(base_url, model):
    """Pin supported Aiping models to their official provider, including streams."""
    options = {}
    if os.getenv('LLM_DISABLE_THINKING', '0') == '1':
        options = {'thinking': {'type': 'disabled'}, 'enable_thinking': False,
                   'chat_template_kwargs': {'thinking': False}}
    if urlsplit(base_url).hostname == 'aiping.cn' and os.getenv('AIPING_OFFICIAL_ONLY', '1') == '1':
        provider = {'DeepSeek-V4.1-Flash-1017': 'DeepSeek', 'DeepSeek-V4.1-Flash': 'DeepSeek',
                    'GLM-5.3-Flash': '智谱'}.get(model)
        if not provider:
            raise ValueError('Official Aiping provider is not configured for this model')
        options['provider'] = {'only': [provider], 'allow_fallbacks': False}
    return options


class EmptyLLMResponse(ValueError):
    """模型已响应但没有正文；保留用量和结束原因供调用方审计、重试。"""

    def __init__(self, message, response):
        super().__init__(message)
        self.response = response


def normalize_llm_proxy(value: str) -> str:
    """规范化 LLM_PROXY：裸 IPv6（如 ::1:7890）补方括号和协议，避免 httpx 报 Invalid port。"""
    value = (value or "").strip()
    if not value:
        return ""
    candidate, prefix = value, ""
    if "://" in candidate:
        prefix, _, candidate = candidate.partition("://")
        prefix += "://"
    else:
        prefix = "http://"

    def _bracket(host, port):
        try:
            ipaddress.IPv6Address(host)
        except ValueError:
            return None
        rebuilt = f"{prefix}[{host}]:{port}" if port else f"{prefix}[{host}]"
        try:
            httpx.URL(rebuilt)
        except httpx.InvalidURL:
            return None
        return rebuilt

    # host:port 且 host 是裸 IPv6（::1:7890，按 curl 惯例末段作端口），要求完整消耗原串
    host, sep, port = candidate.rpartition(":")
    if sep and host and port.isdigit():
        rebuilt = _bracket(host, port)
        if rebuilt:
            return rebuilt
    # 整体就是裸 IPv6（::1 / fe80::1）
    rebuilt = _bracket(candidate, "")
    if rebuilt:
        return rebuilt
    # 其余写法（域名、IPv4、已带方括号）原样保留，仅补协议后校验
    try:
        httpx.URL(value if "://" in value else f"{prefix}{candidate}")
    except httpx.InvalidURL:
        return value  # 交给客户端构造阶段报出可读错误
    return value if "://" in value else f"{prefix}{candidate}"


def build_llm_http_client(proxy: Optional[str] = None) -> httpx.Client:
    """LLM 专用 HTTP 客户端：不读取环境/系统代理（Clash 等开关切换会导致调用时好时坏），代理仅来自 LLM_PROXY。"""
    if proxy is None:
        proxy = normalize_llm_proxy(getattr(config, "LLM_PROXY", "") or os.getenv("LLM_PROXY", ""))
    try:
        return httpx.Client(trust_env=False, proxy=proxy or None)
    except httpx.InvalidURL as error:
        raise ValueError(
            f"LLM_PROXY 配置无效：{proxy!r}（IPv6 地址需加方括号，例如 http://[::1]:7890）"
        ) from error


class LLMClient:
    """LLM 调用客户端"""

    API_FORMAT_OPENAI = "openai_compatible"
    API_FORMAT_ANTHROPIC = "anthropic_messages"

    def __init__(
        self,
        base_url: str = None,
        api_key: str = None,
        model: str = None,
        api_format: str = None,
        supports_streaming: bool = True,
    ):
        self.base_url = (base_url or config.LLM_BASE_URL).rstrip("/")
        self.api_key = resolve_api_key(api_key or config.LLM_API_KEY, 'aiping', self.base_url)
        self.model = model or config.LLM_MODEL
        default_api_format = getattr(config, "LLM_API_FORMAT", self.API_FORMAT_OPENAI)
        self.api_format = api_format or default_api_format
        self.supports_streaming = supports_streaming

        # LLM 流量不跟随系统/环境代理，需要代理时显式配置 LLM_PROXY。
        self.proxy = normalize_llm_proxy(getattr(config, "LLM_PROXY", "") or os.getenv("LLM_PROXY", ""))
        self._requests_proxies = (
            {"http": self.proxy, "https": self.proxy} if self.proxy else {"http": None, "https": None}
        )
        self.client = None
        self._http_client = None
        if self.api_format == self.API_FORMAT_OPENAI:
            self._http_client = build_llm_http_client(self.proxy)
            self.client = openai.OpenAI(
                api_key=self.api_key, base_url=self.base_url, http_client=self._http_client
            )

    def close(self):
        if self._http_client is not None:
            self._http_client.close()
            self._http_client = None

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass

    def chat(
        self,
        messages: list,
        model: str = None,
        max_tokens: int = None,
        temperature: float = None,
        json_mode: bool = False,
        response_schema: dict = None,
        reasoning_effort: str = None,
        web_search: bool = False,
    ) -> dict:
        """
        发送聊天请求

        Args:
            messages: 消息列表 [{"role": "user", "content": "..."}]
            model: 模型名称，默认使用配置中的模型
            max_tokens: 最大输出 token 数
            temperature: 温度参数
            json_mode: 是否强制 JSON 输出
            response_schema: 可选的严格 JSON Schema 输出契约

        Returns:
            {
                "content": "响应内容",
                "usage": {"prompt": x, "completion": y, "total": z},
                "model": "使用的模型",
                "elapsed_seconds": 耗时
            }
        """
        model = model or self.model
        max_tokens = max_tokens or config.LLM_MAX_TOKENS
        temperature = temperature if temperature is not None else config.LLM_TEMPERATURE

        if self.api_format == self.API_FORMAT_ANTHROPIC:
            return self._chat_anthropic(
                messages=messages,
                model=model,
                max_tokens=max_tokens,
                temperature=temperature,
                response_schema=response_schema,
                reasoning_effort=reasoning_effort,
            )

        kwargs = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
        }
        # max_tokens 为 0/None 时不设上限（LLM_MAX_TOKENS=0 即全局不封顶）
        if max_tokens:
            kwargs["max_tokens"] = max_tokens
        # LLM_DISABLE_THINKING=1：DeepSeek 系思考模型关闭思考，
        # 否则 reasoning 会烧光输出预算导致正文为空（aiping 实测透传此参数有效）
        extra = upstream_options(self.base_url, model)
        if extra:
            kwargs["extra_body"] = extra
        if web_search:
            kwargs['extra_body'] = {**extra, 'tools': [{'type': 'deepseek_web_search'}]}
        if reasoning_effort is not None:
            kwargs["reasoning_effort"] = reasoning_effort

        if response_schema is not None:
            kwargs["response_format"] = {"type": "json_schema", "json_schema": {
                "name": "structured_result", "strict": True, "schema": response_schema,
            }}
        elif json_mode:
            kwargs["response_format"] = {"type": "json_object"}

        start_time = datetime.now()

        try:
            response = self.client.chat.completions.create(**kwargs)
            elapsed = (datetime.now() - start_time).total_seconds()

            usage = {
                "prompt": response.usage.prompt_tokens if response.usage else 0,
                "completion": response.usage.completion_tokens if response.usage else 0,
                "total": response.usage.total_tokens if response.usage else 0,
            }
            if response.usage:
                prompt_details = getattr(response.usage, "prompt_tokens_details", None)
                completion_details = getattr(response.usage, "completion_tokens_details", None)
                details = {
                    "cached_tokens": getattr(response.usage, "prompt_cache_hit_tokens", None),
                    "cache_miss_tokens": getattr(response.usage, "prompt_cache_miss_tokens", None),
                    "reasoning_tokens": getattr(completion_details, "reasoning_tokens", None),
                }
                if details["cached_tokens"] is None:
                    details["cached_tokens"] = getattr(prompt_details, "cached_tokens", None)
                if details["reasoning_tokens"] is None:
                    details["reasoning_tokens"] = getattr(response.usage, "reasoning_tokens", None)
                usage.update({key: value for key, value in details.items() if value is not None})
            choice = response.choices[0] if response.choices else None
            result = {
                "content": (choice.message.content or "") if choice else "",
                "usage": usage,
                "model": model,
                "elapsed_seconds": elapsed,
                "finish_reason": choice.finish_reason if choice else None,
                "provider": getattr(response, "provider", None),
                "visible_output_characters": len((choice.message.content or "") if choice else ""),
            }
            if web_search:
                sources = []
                for group in getattr(choice.message, 'server_tool_calls', []) or []:
                    for call in group.get('calls', []):
                        if call.get('status') == 'completed':
                            sources.extend(call.get('sources', []))
                result['search_sources'] = sources
            if not result["content"].strip():
                reason = "LLM returned empty content" if choice else "LLM returned empty response (no choices)"
                raise EmptyLLMResponse(reason, result)

            logger.info(
                f"LLM call completed: model={model}, "
                f"tokens={usage['total']}, elapsed={elapsed:.1f}s"
            )

            return result

        except Exception as e:
            logger.error(f"LLM call failed: {e}")
            raise

    def _chat_anthropic(
        self,
        messages: list,
        model: str,
        max_tokens: int,
        temperature: float,
        response_schema: dict = None,
        reasoning_effort: str = None,
    ) -> dict:
        """Call Anthropic Messages API using the same return shape as chat()."""
        system_parts = []
        anthropic_messages = []
        for message in messages:
            role = message.get("role")
            content = message.get("content", "")
            if role == "system":
                system_parts.append(content)
            elif role in ("user", "assistant"):
                anthropic_messages.append({"role": role, "content": content})

        payload = {
            "model": model,
            "messages": anthropic_messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if system_parts:
            payload["system"] = "\n\n".join(system_parts)
        if response_schema is not None:
            payload["output_config"] = {"format": {"type": "json_schema", "schema": response_schema}}
        if reasoning_effort is not None:
            payload.setdefault("output_config", {})["effort"] = reasoning_effort

        start_time = datetime.now()
        response = requests.post(
            f"{self.base_url}/messages",
            headers={
                "x-api-key": self.api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json=payload,
            timeout=120,
            proxies=self._requests_proxies,
        )
        response.raise_for_status()
        body = response.json()
        elapsed = (datetime.now() - start_time).total_seconds()

        content = "".join(
            item.get("text", "")
            for item in body.get("content", [])
            if item.get("type") == "text"
        ).strip()
        raw_usage = body.get("usage", {}) or {}
        usage = {
            "prompt": raw_usage.get("input_tokens", 0),
            "completion": raw_usage.get("output_tokens", 0),
            "total": raw_usage.get("input_tokens", 0) + raw_usage.get("output_tokens", 0),
        }
        for field, key in (("cache_read_input_tokens", "cached_tokens"), ("cache_creation_input_tokens", "cache_creation_tokens")):
            if field in raw_usage:
                usage[key] = raw_usage[field]
                usage["prompt"] += raw_usage[field]
                usage["total"] += raw_usage[field]

        result = {
            "content": content,
            "usage": usage,
            "model": body.get("model", model),
            "elapsed_seconds": elapsed,
            "finish_reason": body.get("stop_reason"),
        }
        if not content:
            raise EmptyLLMResponse("LLM returned empty content", result)
        return result

    def chat_stream(self, messages: list, model: str = None, max_tokens: int = None, temperature: float = None):
        """流式对话：yield 内容增量（纯文本片段），异常时终止。

        与 chat() 同参（不支持 json_mode/response_schema）；两个协议路径都实现。
        """
        model = model or self.model
        max_tokens = max_tokens or config.LLM_MAX_TOKENS
        temperature = temperature if temperature is not None else config.LLM_TEMPERATURE

        if self.api_format == self.API_FORMAT_ANTHROPIC:
            yield from self._chat_stream_anthropic(messages, model, max_tokens, temperature)
        else:
            yield from self._chat_stream_openai(messages, model, max_tokens, temperature)

    def _chat_stream_openai(self, messages, model, max_tokens, temperature):
        kwargs = {"model": model, "messages": messages, "temperature": temperature, "stream": True}
        if max_tokens:
            kwargs["max_tokens"] = max_tokens
        extra = upstream_options(self.base_url, model)
        if extra:
            kwargs["extra_body"] = extra
        stream = self.client.chat.completions.create(**kwargs)
        for chunk in stream:
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            text = getattr(delta, "content", None)
            if text:
                yield text

    def _chat_stream_anthropic(self, messages, model, max_tokens, temperature):
        import json as json_module

        system_parts = []
        anthropic_messages = []
        for message in messages:
            role = message.get("role")
            content = message.get("content", "")
            if role == "system":
                system_parts.append(content)
            elif role in ("user", "assistant"):
                anthropic_messages.append({"role": role, "content": content})
        payload = {
            "model": model,
            "messages": anthropic_messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": True,
        }
        if system_parts:
            payload["system"] = "\n\n".join(system_parts)
        response = requests.post(
            f"{self.base_url}/messages",
            headers={
                "x-api-key": self.api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
                "accept": "text/event-stream",
            },
            json=payload,
            timeout=120,
            proxies=self._requests_proxies,
            stream=True,
        )
        response.raise_for_status()
        for raw_line in response.iter_lines(decode_unicode=True):
            if not raw_line or not raw_line.startswith("data:"):
                continue
            try:
                event = json_module.loads(raw_line[5:].strip())
            except ValueError:
                continue
            if event.get("type") == "content_block_delta":
                text = (event.get("delta") or {}).get("text")
                if text:
                    yield text

    def chat_json(
        self,
        messages: list,
        model: str = None,
        max_tokens: int = None,
        temperature: float = None,
    ) -> dict:
        """
        发送聊天请求并解析 JSON 响应

        Returns:
            {
                "data": 解析后的 JSON 对象,
                "usage": {...},
                "model": "...",
                "elapsed_seconds": ...
            }
        """
        result = self.chat(
            messages=messages,
            model=model,
            max_tokens=max_tokens,
            temperature=temperature,
            json_mode=True,
        )

        content = result.get("content", "")

        # 清理可能的 markdown 代码块
        if content:
            content = content.strip()
            if content.startswith("```"):
                lines = content.split("\n")
                # 移除第一行 (```json 或 ```)
                if lines[0].startswith("```"):
                    lines = lines[1:]
                # 移除最后一行如果是 ```
                if lines and lines[-1].strip() == "```":
                    lines = lines[:-1]
                content = "\n".join(lines).strip()
                result["content"] = content

        try:
            data = json.loads(content)
            result["data"] = data
            return result
        except json.JSONDecodeError as e:
            # 完整 JSON 之后附带多余文字（模型常见的收尾碎语）：截取首个完整 JSON 值
            if "Extra data" in str(e):
                try:
                    data, _ = json.JSONDecoder().raw_decode(content.lstrip())
                    logger.warning("LLM JSON 后有多余内容（char %s），已截取首个 JSON 对象", e.pos)
                    result["data"] = data
                    return result
                except json.JSONDecodeError:
                    pass
            # 字符串未闭合或输出顶到 max_tokens 上限 → 输出被截断，翻倍上限重试一次
            effective_cap = max_tokens or config.LLM_MAX_TOKENS
            completion_tokens = (result.get("usage") or {}).get("completion", 0)
            truncated = "Unterminated" in str(e) or completion_tokens >= effective_cap > 0
            # 无上限（cap=0）时不再翻倍重试，避免 Unterminated 场景下的无限递归
            if truncated and 0 < effective_cap < 16384:
                logger.warning(
                    f"LLM JSON output truncated (completion={completion_tokens}, "
                    f"cap={effective_cap}); retrying with doubled max_tokens"
                )
                return self.chat_json(
                    messages=messages,
                    model=model,
                    max_tokens=effective_cap * 2,
                    temperature=temperature,
                )
            logger.error(f"Failed to parse JSON response: {e}")
            logger.error(f"Content length: {len(content) if content else 0}")
            logger.error(
                f"Content preview: {repr(content[:200]) if content else 'None'}"
            )
            raise ValueError(f"Invalid JSON response from LLM: {e}")


def get_llm_client(task=None) -> LLMClient:
    """
    获取 LLM 客户端 - 每次创建新实例（线程安全）

    Args:
        task: 可选任务名 (summary/briefing/transcript_normalize)，用于 task route 解析
    """
    active_config = None

    # 尝试从 Flask 应用上下文获取数据库
    try:
        from app import get_db
        from app.models.setting import SettingModel

        db = get_db()
        if db is not None:
            setting_model = SettingModel(db)
            active_config = setting_model.get_active_llm_config(task=task)

    except Exception as e:
        logger.debug(f"Failed to get db from Flask context: {e}")

    # 如果 Flask 上下文不可用，直接连接 MongoDB
    if active_config is None:
        try:
            from pymongo import MongoClient
            import os

            mongo_uri = os.getenv("MONGO_URI", "mongodb://localhost:27017")
            mongo_db = os.getenv("MONGO_DB", "podcast")

            client = MongoClient(mongo_uri)
            db = client[mongo_db]

            from app.models.setting import SettingModel

            setting_model = SettingModel(db)
            active_config = setting_model.get_active_llm_config(task=task)

        except Exception as e:
            logger.warning(f"Failed to get LLM config from MongoDB: {e}")

    # 使用获取到的配置创建客户端
    if active_config:
        logger.debug(
            f"Creating LLM client: task={task}, model={active_config.get('model', 'unknown')}"
        )
        return LLMClient(
            base_url=active_config.get("base_url"),
            api_key=active_config.get("api_key"),
            model=active_config.get("model"),
            api_format=active_config.get("api_format"),
            supports_streaming=active_config.get("supports_streaming", True),
        )

    # 回退到环境变量配置
    logger.debug("Using environment variables for LLM config")
    return LLMClient()
