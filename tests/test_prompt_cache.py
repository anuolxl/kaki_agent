import json
import sqlite3
from copy import deepcopy

import httpx
import pytest
from openai import AsyncOpenAI
from pydantic import SecretStr

from kaki.config import Config
from kaki.context import ContextEngine
from kaki.context.tokens import estimate
from kaki.prompt_cache import PrefixGuard, stable_tools
from kaki.provider import RightCodeProvider, wire_input
from kaki.runtime import Runtime
from kaki.types import AssembledContext, KakiError, Message, ProviderError


def definition(name):
    return {"type": "function", "name": name, "parameters": {"type": "object", "properties": {}}}


def output(text="done"):
    return [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]}]


async def provider(config, responses, requests, records=None, namespace="test"):
    config.providers.openai.api_key = SecretStr("test")

    async def record(value):
        if records is not None:
            records.append(deepcopy(value))

    async def handle(request):
        requests.append(json.loads(request.content))
        value = responses(requests[-1]) if callable(responses) else responses.pop(0)
        if isinstance(value, httpx.Response):
            return value
        event = {
            "type": "response.completed",
            "response": {
                "id": "response",
                "status": "completed",
                "output": value,
                "usage": {"input_tokens": 20, "output_tokens": 4},
                "model": "test",
            },
        }
        return httpx.Response(
            200, text="data: " + json.dumps(event) + "\n\n", headers={"content-type": "text/event-stream"}
        )

    p = RightCodeProvider(config, record, cache_namespace=namespace)
    await p.client.close()
    p.client = AsyncOpenAI(
        api_key="test",
        base_url="https://mock.test/v1",
        max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)),
    )
    return p


def test_guard_rejects_silent_history_or_header_drift_and_declares_compaction():
    guard = PrefixGuard("project")
    base = dict(model="model", kind="main", scope="session", instructions="", tools=[definition("read")])
    items = [{"role": "developer", "content": "fixed"}, {"role": "user", "content": "original"}]
    key, _, prepared = guard.prepare(**base, items=items)
    guard.commit(prepared)
    _, meta, prepared = guard.prepare(**base, items=[*items, {"role": "assistant", "content": "result"}])
    assert meta["relation"] == "append" and meta["shared_input_items"] == 2
    guard.commit(prepared)
    with pytest.raises(ProviderError, match="前缀"):
        guard.prepare(**base, items=[items[0], {"role": "user", "content": "edited old input"}])
    with pytest.raises(ProviderError):
        guard.prepare(**(base | {"tools": [definition("write")]}), items=items)
    new_key, meta, _ = guard.prepare(**base, items=items, boundary="history_compaction")
    assert new_key == key and meta["relation"] == "reset" and meta["boundary"] == "history_compaction"
    _, meta, _ = guard.prepare(**(base | {"scope": "other"}), items=items)
    assert meta["relation"] == "cold"
    with pytest.raises(ProviderError):
        guard.prepare(**(base | {"scope": "new-turn", "tools": [definition("write")]}), items=items)


def test_schema_order_is_canonical_but_opaque_native_items_are_exact():
    schemas = [definition("z"), definition("a")]
    assert stable_tools(schemas) == stable_tools(list(reversed(schemas)))
    native = [
        {"type": "reasoning", "encrypted_content": "opaque-bytes", "id": "r"},
        {"type": "function_call", "call_id": "c", "name": "z", "arguments": '{ "b": 1, "a":2 }'},
    ]
    message = Message("assistant", native_items=native)
    instructions, items = wire_input([Message("system", "fixed"), message], stable=True)
    assert instructions == "" and items[0]["role"] == "developer" and items[1:] == native
    assert message.native_items is native


@pytest.mark.parametrize(
    "kind", ["main", "understanding", "understanding.intent", "understanding.rewrite", "curator", "finalize"]
)
async def test_every_request_family_uses_cached_developer_prefix_and_key(config, kind):
    requests, records = [], []
    p = await provider(config, [output(), output()], requests, records)
    try:
        first = [Message("system", "static useful instructions"), Message("user", "first task")]
        await p.complete(first, [definition("z"), definition("a")], kind=kind, cache_scope="scope")
        await p.complete(
            [*first, Message("assistant", "done"), Message("user", "next task")],
            [definition("a"), definition("z")],
            kind=kind,
            cache_scope="scope",
        )
        assert requests[0]["input"] == requests[1]["input"][:2]
        assert requests[0]["instructions"] == requests[1]["instructions"] == ""
        assert requests[0]["tools"] == requests[1]["tools"]
        assert requests[0]["prompt_cache_key"] == requests[1]["prompt_cache_key"]
        assert records[-1]["metadata"]["prompt_cache"]["relation"] == "append"
        assert records[-1]["usage"]["cached_tokens"] == 0  # mock证明结构，不伪造缓存命中。
    finally:
        await p.close()


async def test_unsupported_cache_key_falls_back_without_changing_model_or_prefix(config):
    requests, records = [], []
    bad = httpx.Response(
        400,
        json={
            "error": {"message": "unsupported parameter prompt_cache_key", "type": "invalid_request_error"}
        },
    )
    p = await provider(config, [bad, output()], requests, records)
    try:
        await p.complete([Message("system", "fixed"), Message("user", "task")])
        assert len(requests) == 2 and "prompt_cache_key" not in requests[1]
        assert requests[0]["input"] == requests[1]["input"] and requests[0]["model"] == requests[1]["model"]
        assert "prompt_cache_key" in records[-1]["metadata"]["omitted_parameters"]
    finally:
        await p.close()


async def test_real_loop_multiturn_and_restart_replay_identical_prefix(workspace, config):
    requests = []
    calls = [
        [
            {
                "type": "function_call",
                "call_id": "r",
                "name": "kaki_read_file",
                "arguments": '{"path":"code.txt"}',
            }
        ],
        output("first result"),
        output("second result"),
    ]
    (workspace.root / "code.txt").write_text("source")
    p = await provider(config, calls, requests)
    rt = Runtime(workspace, config, provider=p)
    try:
        await rt.initialize(connect_browser=False)
        session = rt.session_id
        assert (await rt.run("读取code.txt并回答，只读，不修改文件")).status == "completed"
        first_payload = requests[0]
        assert requests[1]["input"][: len(first_payload["input"])] == first_payload["input"]
        assert (await rt.run("继续解释刚才内容，只回答，不修改文件")).status == "completed"
        previous = deepcopy(requests[-1])
        assert previous["input"][: len(requests[1]["input"])] == requests[1]["input"]
        assert all(r["tools"] == first_payload["tools"] for r in requests)
        assert all(r["prompt_cache_key"] == first_payload["prompt_cache_key"] for r in requests)
    finally:
        await rt.close()
    rt = Runtime(workspace, config, provider=await provider(config, [output("resumed")], requests))
    try:
        await rt.initialize(session, connect_browser=False)
        assert (await rt.run("再继续，只回答，不修改文件")).status == "completed"
        assert requests[-1]["input"][: len(previous["input"])] == previous["input"]
        assert requests[-1]["prompt_cache_key"] == previous["prompt_cache_key"]
    finally:
        await rt.close()
    with sqlite3.connect(workspace.state / "kaki.sqlite3") as db:
        raw = db.execute("SELECT payload FROM messages WHERE role='user'").fetchall()
        assert all("prompt_context" not in json.loads(row[0]) for row in raw)


async def test_context_events_are_immutable_and_cannot_split_tool_exchange(workspace, config):
    rt = Runtime(workspace, config, provider=None)
    # 只需Store，不创建模型客户端。
    await rt.store.open()
    try:
        session = await rt.store.run("new_session")
        turn, user, _ = await rt.store.run("accept_turn", session, "original")
        await rt.store.run("prompt_context", session, user.id, {"before": ["first"]})
        with pytest.raises(KakiError):
            await rt.store.run("prompt_context", session, user.id, {"before": ["rewritten"]})
        await rt.store.run("prompt_context", session, user.id, {"before": ["first"], "after": ["reminder"]})
        restored = (await rt.store.run("messages", session))[0]
        assert restored.content == "original" and restored.prompt_context["after"] == ["reminder"]
        from kaki.types import ModelResponse, ToolCall

        msg, _ = await rt.store.run(
            "commit_model", session, turn, ModelResponse(tool_calls=[ToolCall("c", "read", {})])
        )
        with pytest.raises(KakiError, match="之间"):
            await rt.store.run("prompt_context", session, msg.id, {"after": ["bad position"]})
    finally:
        await rt.store.close()


async def test_overflow_pages_complete_native_exchanges_without_rewriting_survivors(workspace, config):
    from conftest import ScriptedProvider

    from kaki.store import Store

    store = Store(workspace.state / "overflow.sqlite3", workspace.id)
    await store.open()
    try:
        session = await store.run("new_session")
        engine = ContextEngine(workspace, store, config, ScriptedProvider())
        user = Message("user", "immutable task", id=1)
        system = Message("system", "fixed")
        history = [system, user]
        for i in range(4):
            history.extend(
                [
                    Message(
                        "assistant",
                        id=2 + i * 2,
                        tool_calls=[{"id": str(i)}],
                        native_items=[{"type": "reasoning", "encrypted_content": "opaque" + str(i)}],
                    ),
                    Message("tool", "large observation " * 400, id=3 + i * 2, tool_call_id=str(i)),
                ]
            )
        before = deepcopy(history)
        budget = engine.budget(system, user, [])
        result = await engine.recover_overflow(
            session, AssembledContext(history, budget, estimate(history, [])), []
        )
        assert result.metadata["cache_boundary"] == "provider_context_overflow"
        assert len(result.messages) < len(history)
        raw = {m.id: m for m in before}
        assert all(m == raw[m.id] for m in result.messages)
        assert history == before
    finally:
        await store.close()


def test_cache_config_alias_and_legacy_mode():
    from kaki.config import normalize

    config = Config.model_validate(
        normalize({"promptCache": {"enabled": False, "sendKey": False, "strict": False}})
    )
    assert not config.prompt_cache.enabled and not config.prompt_cache.send_key


async def test_real_finalizer_keeps_catalog_disables_tools_and_survives_next_turn(workspace, config):
    config.agents.defaults.max_tool_iterations = 1
    (workspace.root / "code.txt").write_text("source")
    requests = []
    p = await provider(
        config,
        [
            [
                {
                    "type": "function_call",
                    "call_id": "r",
                    "name": "kaki_read_file",
                    "arguments": '{"path":"code.txt"}',
                }
            ],
            output("partial result"),
            output("next answer"),
        ],
        requests,
    )
    rt = Runtime(workspace, config, provider=p)
    try:
        await rt.initialize(connect_browser=False)
        result = await rt.run("读取code.txt，只回答，不修改文件")
        assert result.stop_reason == "iteration_limit"
        assert requests[1]["tool_choice"] == "none"
        assert requests[1]["tools"] == requests[0]["tools"]
        assert (await rt.run("继续，只回答，不调用工具")).status == "completed"
        assert requests[2]["input"][: len(requests[1]["input"])] == requests[1]["input"]
        assert requests[2]["prompt_cache_key"] == requests[1]["prompt_cache_key"]
    finally:
        await rt.close()


async def test_branch_refresh_appends_new_rules_instead_of_replacing_prefix(workspace, config):
    import subprocess

    def git(*args):
        subprocess.run(["git", *args], cwd=workspace.root, check=True, capture_output=True)

    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.invalid")
    rules = workspace.root / "AGENTS.md"
    rules.write_text("old branch rule")
    workspace.rule_files = [rules]
    git("add", "AGENTS.md")
    git("commit", "-m", "base")
    git("branch", "-M", "master")
    git("switch", "-c", "codex/new-rules")
    rules.write_text("updated branch rule")
    git("add", "AGENTS.md")
    git("commit", "-m", "rules")
    git("switch", "master")
    config.tools.development.enabled = True
    requests = []
    p = await provider(
        config,
        [
            [
                {
                    "type": "function_call",
                    "call_id": "b",
                    "name": "kaki_git",
                    "arguments": '{"action":"create_branch","branch":"codex/task","base":"codex/new-rules"}',
                }
            ],
            output("done"),
        ],
        requests,
    )
    rt = Runtime(workspace, config, provider=p)
    try:
        await rt.initialize(connect_browser=False)
        assert (
            await rt.run("创建开发分支codex/task，基于codex/new-rules；读取规则后回答。不要执行测试或提交。")
        ).status == "completed"
        branch = subprocess.check_output(
            ["git", "branch", "--show-current"], cwd=workspace.root, text=True
        ).strip()
        assert branch == "codex/task"
        assert requests[1]["input"][: len(requests[0]["input"])] == requests[0]["input"]
        assert requests[1]["tools"] == requests[0]["tools"]
        assert "updated branch rule" in json.dumps(
            requests[1]["input"][len(requests[0]["input"]) :], ensure_ascii=False
        )
    finally:
        await rt.close()


async def test_preflight_clarification_is_present_from_first_wire_request(workspace, config):
    from kaki.understanding.types import Intent, QueryPlan

    config.understanding.enabled = True
    config.understanding.intent.strategy = "llm"
    config.understanding.rewrite.strategy = "llm"

    def analysis(text, unresolved, component):
        data = (
            Intent(domain="coding", actions=["explain"]).model_dump()
            if component == "intent"
            else QueryPlan(standalone_query=text, unresolved=unresolved).model_dump()
        )
        return [
            {
                "type": "function_call",
                "call_id": component,
                "name": "kaki_intent_build" if component == "intent" else "kaki_query_build",
                "arguments": json.dumps(data, ensure_ascii=False),
            }
        ]

    (workspace.root / "code.txt").write_text("source")
    requests = []
    responses = {
        "kaki_intent_build": [analysis("修改它", [], "intent"), analysis("解释当前目标", [], "intent")],
        "kaki_query_build": [
            analysis("修改它", ["请提供目标"], "rewrite"),
            analysis("解释当前目标", [], "rewrite"),
        ],
        "main": [
            [
                {
                    "type": "function_call",
                    "call_id": "read",
                    "name": "kaki_read_file",
                    "arguments": '{"path":"code.txt"}',
                }
            ],
            output("目标已明确"),
            output("解释完成"),
        ],
    }
    p = await provider(
        config,
        lambda request: responses[
            request["tools"][0]["name"] if len(request.get("tools", [])) == 1 else "main"
        ].pop(0),
        requests,
    )
    rt = Runtime(workspace, config, provider=p)

    async def answer(event):
        if event.type == "question.requested":
            await rt.answer(event.data["question_id"], "code.txt中的内容")

    rt.listeners.append(answer)
    try:
        await rt.initialize(connect_browser=False)
        assert (await rt.run("修改它")).status == "completed"
        assert (await rt.run("解释当前目标")).status == "completed"
        main = [r for r in requests if len(r.get("tools", [])) > 1]
        assert len(main) == 3
        users = [i for i in main[0]["input"] if i.get("role") == "user"]
        assert len(users) == 2 and users[1]["content"][0]["text"] == "code.txt中的内容"
        assert main[2]["input"][: len(main[1]["input"])] == main[1]["input"]
    finally:
        await rt.close()


async def test_next_turn_retains_prior_window_projection_without_reinserting_old_turn(workspace, config):
    from conftest import ScriptedProvider

    from kaki.store import Store
    from kaki.types import ContextPlan, ModelResponse, TurnResult

    config.context.protect_first_n = 1
    store = Store(workspace.state / "projection.sqlite3", workspace.id)
    await store.open()
    try:
        session = await store.run("new_session")
        for text in ["protected constraint", "old middle turn", "recent task"]:
            turn, _, _ = await store.run("accept_turn", session, text)
            await store.run("commit_model", session, turn, ModelResponse(text="answer " + text))
            await store.run("finish_turn", TurnResult(turn, "completed", "done", "final_answer"))
        source = await store.run("messages", session)
        engine = ContextEngine(workspace, store, config, ScriptedProvider())
        system, _ = await engine.prefix(source[4])
        budget = engine.budget(system, source[4], [])
        prior = await engine.build_plan(
            session,
            source[:4],
            source[4],
            system,
            [],
            budget,
            {},
            ContextPlan(include_message_ids=[source[0].id, source[1].id]),
        )
        await engine.remember_projection(session, prior)
        _, current, _ = await store.run("accept_turn", session, "new task")
        assembled = await engine.assemble(session, source, current, [])
        ids = [m.id for m in assembled.messages]
        assert source[2].id not in ids and source[3].id not in ids
        assert source[5].id in ids  # 上次请求之后已提交的最终回答仍自动纳入。
        assert len(await store.run("messages", session)) == 7
        _, old_wire = wire_input(prior.messages, stable=True)
        _, new_wire = wire_input(assembled.messages, stable=True)
        assert new_wire[: len(old_wire)] == old_wire
    finally:
        await store.close()


async def test_parallel_completion_order_does_not_change_replayed_wire(workspace, config):
    import asyncio

    for name in ["slow.txt", "fast.txt"]:
        (workspace.root / name).write_text(name)
    requests = []
    batch = [
        {
            "type": "function_call",
            "call_id": name,
            "name": "kaki_read_file",
            "arguments": json.dumps({"path": name + ".txt"}),
        }
        for name in ["slow", "fast"]
    ]
    rt = Runtime(
        workspace,
        config,
        provider=await provider(config, [batch, output("read"), output("continued")], requests),
    )
    fast_committed = asyncio.Event()

    async def finished(event):
        if event.type == "tool.finished" and event.data["tool_call_id"] == "fast":
            fast_committed.set()

    rt.listeners.append(finished)
    try:
        await rt.initialize(connect_browser=False)
        original = rt.tools.tools["kaki_read_file"].execute

        async def read(args, ctx):
            if args["path"] == "slow.txt":
                await asyncio.wait_for(fast_committed.wait(), 5)
            return await original(args, ctx)

        rt.tools.tools["kaki_read_file"].execute = read
        assert (await rt.run("读取slow.txt和fast.txt，只读，不修改文件")).status == "completed"
        source = await rt.store.run("messages", rt.session_id)
        assert [m.tool_call_id for m in source if m.role == "tool"] == ["fast", "slow"]
        assert (await rt.run("继续，只回答，不调用工具")).status == "completed"
        assert requests[2]["input"][: len(requests[1]["input"])] == requests[1]["input"]
        assert [i["call_id"] for i in requests[1]["input"] if i.get("type") == "function_call_output"] == [
            "slow",
            "fast",
        ]
    finally:
        await rt.close()
