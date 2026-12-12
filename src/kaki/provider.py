"""Right Code Responses transport. The loop never parses SSE or owns credentials."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from typing import Any

from openai import APIConnectionError, APITimeoutError, AsyncOpenAI

from kaki.config import Config, safe_error
from kaki.prompt_cache import PrefixGuard, stable_tools
from kaki.types import Message, ModelResponse, ProviderError, ToolCall, now, uid

Record = Callable[[dict], Awaitable[None]]
Delta = Callable[[str, str], Awaitable[None]]


def wire_input(
    messages: list[Message], resolve_part=None, *, stable=False
) -> tuple[str, list[dict[str, Any]]]:
    # 领域消息到 Responses 协议的唯一转换；保留原生输出顺序与 call_id 配对，不重造 reasoning。
    instructions = []
    items = []
    if stable:
        # 并发观察按完成顺序落库，wire按调用声明顺序重放；opaque输出项不重排。
        ordered = []
        index = 0
        while index < len(messages):
            message = messages[index]
            ordered.append(message)
            ids = [c["id"] for c in message.tool_calls] if message.role == "assistant" else []
            group = messages[index + 1 : index + 1 + len(ids)]
            if (
                ids
                and len(group) == len(ids)
                and all(m.role == "tool" for m in group)
                and {m.tool_call_id for m in group} == set(ids)
            ):
                by_call = {m.tool_call_id: m for m in group}
                ordered.extend(by_call[i] for i in ids)
                index += len(ids)
            index += 1
        messages = ordered
    for m in messages:
        for text in m.prompt_context.get("before", []):
            items.append({"role": "developer", "content": [{"type": "input_text", "text": text}]})
        if m.role == "system":
            if stable:
                items.append({"role": "developer", "content": [{"type": "input_text", "text": m.content}]})
            else:
                instructions.append(m.content)
        elif m.role == "user":
            parts = [{"type": "input_text", "text": m.content or "(empty)"}]
            parts.extend(expand_parts(m.parts, resolve_part))
            items.append({"role": "user", "content": parts})
        elif m.role == "assistant":
            if m.native_items:
                # Preserve the exact item ordering and opaque reasoning needed by the tool round-trip.
                items.extend(m.native_items)
            else:
                if m.content:
                    items.append(
                        {"role": "assistant", "content": [{"type": "output_text", "text": m.content}]}
                    )
                for call in m.tool_calls:
                    items.append(
                        {
                            "type": "function_call",
                            "call_id": call["id"],
                            "name": call["name"],
                            "arguments": json.dumps(call["arguments"], ensure_ascii=False),
                        }
                    )
        elif m.role == "tool":
            output: Any = m.content or "(no output)"
            if m.parts:
                output = [{"type": "input_text", "text": output}, *expand_parts(m.parts, resolve_part)]
            items.append({"type": "function_call_output", "call_id": m.tool_call_id, "output": output})
        else:
            raise ProviderError(f"不支持的消息角色：{m.role}", "protocol")
        for text in m.prompt_context.get("after", []):
            items.append({"role": "developer", "content": [{"type": "input_text", "text": text}]})
    return "\n\n".join(instructions), items


def expand_parts(parts, resolver):
    # 实际请求时才读取受控图片附件；估算阶段只保留引用和图片预算。
    result = []
    for p in parts:
        if "artifact_id" in p:
            result.append(
                resolver(p)
                if resolver
                else {"type": "input_image", "image_url": "artifact://" + p["artifact_id"]}
            )
        else:
            result.append(p)
    return result


def normalize_response(response: Any, call_id: str) -> ModelResponse:
    # 完整终事件转换为 ModelResponse；工具参数不完整时作为无效输入交给校验，不能猜测。
    data = response.model_dump(exclude_none=True) if hasattr(response, "model_dump") else response
    native = data.get("output", [])
    text = []
    calls = []
    for item in native:
        typ = item.get("type")
        if typ == "message":
            for part in item.get("content", []):
                if part.get("type") == "output_text":
                    text.append(part.get("text", ""))
                elif part.get("type") == "refusal":
                    text.append(part.get("refusal", ""))
        elif typ == "function_call":
            if not item.get("call_id") or not item.get("name"):
                raise ProviderError("模型返回缺少call_id/name的工具请求，未执行", "protocol")
            try:
                args = json.loads(item.get("arguments") or "{}")
                if not isinstance(args, dict):
                    args = {"_raw_arguments": item.get("arguments")}
            except ValueError:
                args = {"_raw_arguments": item.get("arguments")}
            calls.append(ToolCall(item["call_id"], item["name"], args))
    raw_usage = data.get("usage") or {}
    usage = {}
    if raw_usage:
        a = int(raw_usage.get("input_tokens", 0) or 0)
        b = int(raw_usage.get("output_tokens", 0) or 0)
        usage = {
            "prompt_tokens": a,
            "completion_tokens": b,
            "total_tokens": int(raw_usage.get("total_tokens", a + b) or a + b),
            "cached_tokens": int((raw_usage.get("input_tokens_details") or {}).get("cached_tokens", 0) or 0),
            "reasoning_tokens": int(
                (raw_usage.get("output_tokens_details") or {}).get("reasoning_tokens", 0) or 0
            ),
        }
    status = data.get("status") or "completed"
    if status == "incomplete":
        finish = (data.get("incomplete_details") or {}).get("reason", "incomplete")
    elif status == "completed":
        finish = "completed"
    else:
        raise ProviderError("模型响应未成功结束：" + str(status), "response_failed")
    return ModelResponse(
        "".join(text), calls, native, usage, finish, data.get("model", ""), call_id, data.get("id", "")
    )


def classification(exc: BaseException) -> str:
    # 把 SDK/HTTP 异常归类为有限恢复策略；返回类别，不把凭据或原始响应直接发给用户。
    code = getattr(exc, "status_code", None)
    text = str(exc).lower()
    if "context" in text and any(x in text for x in ["length", "window", "maximum", "too long", "limit"]):
        return "context_overflow"
    if code in (401, 403):
        return "authentication"
    if code == 429:
        return "rate_limit"
    if isinstance(exc, (APIConnectionError, APITimeoutError, TimeoutError)):
        return "network"
    if code and code >= 500:
        return "upstream"
    return "provider"


class RightCodeProvider:
    # Right Code 的 OpenAI Responses 兼容传输；负责 SSE/重试/用量，不拥有 Agent 决策循环。
    def __init__(
        self, config: Config, record: Record | None = None, part_resolver=None, *, cache_namespace=""
    ):
        # 创建网络客户端时禁用 SDK 隐式重试，由 complete 统一记录每次真实尝试。
        config.validate_credentials()
        self.config = config
        self.record = record
        self.part_resolver = part_resolver
        p = config.providers.openai
        self.client = AsyncOpenAI(
            api_key=p.api_key.get_secret_value(),
            base_url=p.api_base.rstrip("/"),
            default_headers=p.extra_headers or {},
            timeout=p.timeout,
            max_retries=0,
        )
        # 只记接口明确不支持的可选参数，不据此静默切换模型或 endpoint。
        self.disabled_parameters: set[str] = set()
        self.prefix_guard = PrefixGuard(cache_namespace)

    async def close(self):
        # 释放该 Runtime 的 HTTP 连接池，不修改会话事实或触发新模型调用。
        await self.client.close()

    async def complete(
        self,
        messages: list[Message],
        tools: list[dict] | None = None,
        *,
        model: str | None = None,
        max_tokens: int | None = None,
        turn_id: str = "",
        kind: str = "main",
        on_delta: Delta | None = None,
        tool_choice: Any = "auto",
        max_attempts: int = 4,
        cache_scope: str = "",
        cache_boundary: str | None = None,
    ) -> ModelResponse:
        # 流式增量只用于展示；收到完整 response 后才交出工具调用，并持久记录尝试与用量。
        model = model or self.config.agents.defaults.model
        api_model = model.removeprefix("openai/")
        stable = self.config.prompt_cache.enabled
        instructions, items = await asyncio.to_thread(wire_input, messages, self.part_resolver, stable=stable)
        tools = stable_tools(tools) if stable else tools
        cache_meta, prepared = {}, None
        if stable:
            key, cache_meta, prepared = self.prefix_guard.prepare(
                model=model,
                kind=kind,
                scope=cache_scope or turn_id,
                instructions=instructions,
                items=items,
                tools=tools,
                boundary=cache_boundary,
                strict=self.config.prompt_cache.strict,
            )
        # store=False 只控制上游保存；本机仍保留完整事实，原生 reasoning 由客户端显式重放。
        kwargs = {
            "model": api_model,
            "input": items,
            "instructions": instructions,
            "stream": True,
            "max_output_tokens": max_tokens or self.config.agents.defaults.max_tokens,
            "store": False,
            "include": ["reasoning.encrypted_content"],
            "temperature": self.config.agents.defaults.temperature,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = tool_choice
        if stable and self.config.prompt_cache.send_key:
            kwargs["prompt_cache_key"] = key
        # No implicit fallback to another model or endpoint. Only unsupported optional parameters may be omitted.
        # 重试由这一层统一控制并逐次记账，OpenAI SDK 的隐式重试已禁用。
        for attempt in range(max_attempts):
            call_id = uid("llm_")
            started = now()
            visible = False
            stream = None
            record = {
                "id": call_id,
                "turn_id": turn_id,
                "kind": kind,
                "model": model,
                "status": "running",
                "created": started,
                "metadata": {
                    "attempt": attempt + 1,
                    "protocol": "responses",
                    "omitted_parameters": sorted(self.disabled_parameters),
                    "prompt_cache": cache_meta,
                    "cache_key_sent": bool(
                        stable
                        and self.config.prompt_cache.send_key
                        and "prompt_cache_key" not in self.disabled_parameters
                    ),
                },
            }
            # 先记录 running 尝试；没有完整 usage 的失败也保留为 unknown 用量。
            if self.record:
                await self.record(record)
            try:
                active = {k: v for k, v in kwargs.items() if k not in self.disabled_parameters}
                response = None
                t0 = time.monotonic()
                stream = await self.client.responses.create(**active)
                if prepared:
                    self.prefix_guard.commit(prepared)
                async for event in stream:
                    typ = event.type
                    if typ == "response.output_text.delta":
                        visible = True
                        if on_delta:
                            await on_delta(event.delta, call_id)
                    elif typ in ("response.completed", "response.incomplete"):
                        response = normalize_response(event.response, call_id)
                    elif typ in ("error", "response.failed"):
                        err = getattr(event, "error", None) or getattr(
                            getattr(event, "response", None), "error", None
                        )
                        raise ProviderError(
                            safe_error(getattr(err, "message", None) or err or typ),
                            "response_failed",
                            partial=visible,
                        )
                if response is None:
                    raise ProviderError(
                        "模型流提前断开，没有完整结束事件；未执行不完整工具请求",
                        "stream_incomplete",
                        partial=visible,
                    )
                if response.finish_reason != "completed" and response.tool_calls:
                    raise ProviderError(
                        "模型工具参数或响应被截断，未执行工具", "output_limit", partial=visible
                    )
                record.update(
                    status="completed",
                    ended=now(),
                    usage=response.usage,
                    metadata={
                        **record["metadata"],
                        "provider_id": response.provider_id,
                        "duration_ms": round((time.monotonic() - t0) * 1000),
                        "finish_reason": response.finish_reason,
                    },
                )
                if self.record:
                    await self.record(record)
                return response
            except asyncio.CancelledError:
                record.update(status="cancelled", ended=now())
                if self.record:
                    await asyncio.shield(self.record(record))
                raise
            except Exception as exc:
                category = exc.category if isinstance(exc, ProviderError) else classification(exc)
                record.update(
                    status="failed", ended=now(), metadata={**record["metadata"], "error_category": category}
                )
                if self.record:
                    await self.record(record)
                optional = next(
                    (
                        key
                        for key in ["temperature", "include", "store", "prompt_cache_key"]
                        if key not in self.disabled_parameters
                        and key in str(exc).lower()
                        and any(
                            s in str(exc).lower()
                            for s in ["unsupported", "not supported", "unknown parameter", "not allowed"]
                        )
                    ),
                    None,
                )
                if optional and not visible:
                    self.disabled_parameters.add(optional)
                    if attempt + 1 < max_attempts:
                        continue
                if (
                    not visible
                    and category in ("network", "rate_limit", "upstream")
                    and attempt < min(2, max_attempts - 1)
                ):
                    await asyncio.sleep(min(2**attempt, 4))
                    continue
                public = safe_error(exc)
                if category == "authentication":
                    public = "Right Code认证失败；检查providers.openai.apiKey及其绑定渠道。"
                raise ProviderError(public, category, partial=visible) from None
            finally:
                if stream is not None:
                    await stream.close()
        raise ProviderError("模型有限重试已用尽")
