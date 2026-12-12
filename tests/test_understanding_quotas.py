import asyncio
from collections import Counter

import pytest

from kaki.config import Config
from kaki.runtime import Runtime
from kaki.types import Message, ModelResponse, ProviderError, ToolCall
from kaki.understanding import UnderstandingService


def configured(config):
    cfg = config.model_copy(deep=True)
    cfg.understanding.enabled = True
    cfg.understanding.intent.strategy = "llm"
    cfg.understanding.rewrite.strategy = "llm"
    cfg.understanding.intent.llm.max_attempts = 3
    cfg.understanding.rewrite.llm.max_attempts = 3
    cfg.understanding.llm.retry_delay_seconds = 0
    return cfg


class ComponentModel:
    def __init__(self, failures=None, blocked=False, malformed=False):
        self.failures = failures or {}
        self.calls = Counter()
        self.started = asyncio.Event()
        self.cancelled = Counter()
        self.blocked, self.malformed = blocked, malformed
        self.inputs = []

    async def complete(self, messages, tools=None, **kwargs):
        component = kwargs["kind"].split(".")[-1]
        if component == "main":
            return ModelResponse(text="continued with local understanding")
        self.calls[component] += 1
        self.inputs.append((component, [m.content for m in messages], kwargs))
        assert kwargs["max_attempts"] == 1
        if self.calls["intent"] and self.calls["rewrite"]:
            self.started.set()
        try:
            await self.started.wait()  # 若误串行，第一项永远等不到另一项启动。
            if self.blocked:
                await asyncio.Event().wait()
            if self.calls[component] <= self.failures.get(component, 0):
                if self.malformed:
                    return ModelResponse(tool_calls=[ToolCall("bad", "wrong_private_function", {})])
                raise ProviderError("transient fixture failure", "network")
            import json

            task = json.loads(messages[1].content)["task"]
            value = (
                {"domain": "coding", "actions": ["explain"]}
                if component == "intent"
                else {
                    "standalone_query": task,
                    "queries": {"code": [task]},
                    "source_ids": [],
                    "unresolved": [],
                }
            )
            return ModelResponse(tool_calls=[ToolCall("private-" + component, tools[0]["name"], value)])
        except asyncio.CancelledError:
            self.cancelled[component] += 1
            raise

    async def close(self):
        pass


def test_default_quotas_and_legacy_config_migration():
    cfg = Config()
    service = UnderstandingService(cfg, None)
    assert service.options("intent").max_attempts == service.options("rewrite").max_attempts == 3
    old = Config.model_validate(
        {
            "understanding": {
                "llm": {"maxExtraCallsPerTurn": 1},
                "intent": {"llm": {"maxAttempts": 3}},
                "rewrite": {"llm": {"maxAttempts": 2}},
            }
        }
    )
    service = UnderstandingService(old, None)
    assert service.options("intent").max_attempts == 3 and service.options("rewrite").max_attempts == 2
    assert "max_extra_calls_per_turn" not in old.understanding.llm.model_dump()


async def test_retry_quotas_are_independent_and_components_run_concurrently(config):
    cfg = configured(config)
    model = ComponentModel({"intent": 3, "rewrite": 1})
    result = await asyncio.wait_for(
        UnderstandingService(cfg, model).prepare(Message("user", "介绍仓库", id=1, turn_id="t"), []), 5
    )
    assert model.calls == {"intent": 3, "rewrite": 2}
    assert result.llm_attempts == model.calls
    assert result.strategy["intent"] == "rules" and result.strategy["rewrite"] == "llm"
    assert result.fallbacks == {"intent": "model_unavailable"}
    assert result.original_text == "介绍仓库"


async def test_same_turn_and_clarification_do_not_reset_either_quota(config):
    cfg = configured(config)
    model = ComponentModel({"intent": 3, "rewrite": 3})
    service = UnderstandingService(cfg, model)
    user = Message("user", "介绍仓库", id=1, turn_id="t")
    result = await service.prepare(user, [])
    assert model.calls == {"intent": 3, "rewrite": 3}
    service.refine(result, [])
    again = await service.prepare(user, [])
    assert model.calls == {"intent": 3, "rewrite": 3}
    assert again.fallbacks == {"intent": "quota_exhausted", "rewrite": "quota_exhausted"}
    fresh = await service.prepare(Message("user", "介绍仓库", id=2, turn_id="next"), [])
    assert fresh.llm_attempts == {"intent": 1, "rewrite": 1}


async def test_invalid_output_retries_only_failed_component_and_appends_feedback(config):
    model = ComponentModel({"rewrite": 2}, malformed=True)
    result = await UnderstandingService(configured(config), model).prepare(
        Message("user", "介绍仓库", id=1, turn_id="t"), []
    )
    assert result.strategy["intent"] == result.strategy["rewrite"] == "llm"
    assert model.calls == {"intent": 1, "rewrite": 3}
    rewrite = [messages for name, messages, _ in model.inputs if name == "rewrite"]
    assert [len(messages) for messages in rewrite] == [2, 3, 4]
    assert rewrite[0] == rewrite[-1][:2]


async def test_cancel_stops_both_outstanding_calls_and_no_retry(config):
    model = ComponentModel(blocked=True)
    task = asyncio.create_task(
        UnderstandingService(configured(config), model).prepare(
            Message("user", "介绍仓库", id=1, turn_id="t"), []
        )
    )
    await asyncio.wait_for(model.started.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert model.calls == {"intent": 1, "rewrite": 1}
    assert model.cancelled == {"intent": 1, "rewrite": 1}


async def test_timeout_exhausts_each_component_independently(config):
    cfg = configured(config)
    cfg.understanding.llm.timeout_seconds = 0.02
    model = ComponentModel(blocked=True)
    result = await UnderstandingService(cfg, model).prepare(
        Message("user", "介绍仓库", id=1, turn_id="t"), []
    )
    assert result.fallbacks == {"intent": "timeout", "rewrite": "timeout"}
    assert model.calls == {"intent": 3, "rewrite": 3}


async def test_understanding_failures_do_not_block_main_loop(workspace, config):
    cfg = configured(config)
    model = ComponentModel({"intent": 3, "rewrite": 3})
    rt = Runtime(workspace, cfg, provider=model)
    try:
        await rt.initialize(connect_browser=False)
        result = await rt.run("介绍仓库")
        assert result.status == "completed" and result.text == "continued with local understanding"
        assert model.calls == {"intent": 3, "rewrite": 3}
    finally:
        await rt.close()


async def test_real_sdk_attempts_are_not_multiplied_by_internal_retries(config):
    import json
    from copy import deepcopy

    import httpx
    from openai import AsyncOpenAI
    from pydantic import SecretStr

    from kaki.provider import RightCodeProvider

    cfg = configured(config)
    cfg.providers.openai.api_key = SecretStr("fixture-not-a-real-key")
    requests, records = Counter(), []

    async def record(value):
        records.append(deepcopy(value))

    async def handle(request):
        payload = json.loads(request.content)
        name = payload["tools"][0]["name"]
        component = "intent" if name == "kaki_intent_build" else "rewrite"
        requests[component] += 1
        if component == "intent" and requests[component] <= 2:
            return httpx.Response(503, json={"error": {"message": "transient upstream error"}})
        data = (
            {"domain": "coding", "actions": ["explain"]}
            if component == "intent"
            else {
                "standalone_query": "介绍仓库",
                "queries": {"code": ["介绍仓库"]},
                "source_ids": [],
                "unresolved": [],
            }
        )
        event = {
            "type": "response.completed",
            "response": {
                "id": "response-" + component,
                "status": "completed",
                "model": "fixture",
                "output": [
                    {
                        "type": "function_call",
                        "call_id": "private-" + component,
                        "name": name,
                        "arguments": json.dumps(data, ensure_ascii=False),
                    }
                ],
                "usage": {"input_tokens": 10, "output_tokens": 4},
            },
        }
        return httpx.Response(
            200,
            text="data: " + json.dumps(event, ensure_ascii=False) + "\n\n",
            headers={"content-type": "text/event-stream"},
        )

    provider = RightCodeProvider(cfg, record)
    await provider.client.close()
    provider.client = AsyncOpenAI(
        api_key="fixture",
        base_url="https://mock.test/v1",
        max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)),
    )
    try:
        result = await UnderstandingService(cfg, provider).prepare(
            Message("user", "介绍仓库", id=1, turn_id="t-wire"), []
        )
        assert requests == {"intent": 3, "rewrite": 1}
        assert result.llm_attempts == requests
        ended = [item for item in records if item["status"] != "running"]
        assert Counter(item["kind"] for item in ended) == {
            "understanding.intent": 3,
            "understanding.rewrite": 1,
        }
        assert result.strategy["intent"] == result.strategy["rewrite"] == "llm"
    finally:
        await provider.close()
