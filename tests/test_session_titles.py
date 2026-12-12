import asyncio
import json

import pytest

from kaki.runtime import Runtime
from kaki.session_titles import TOOL, local_title, valid_title
from kaki.store import Store
from kaki.types import ModelResponse, ToolCall, TurnResult


def test_summary_fallback_and_untrusted_title_validation():
    prompt = "读取media platform仓库，基于最新master创建分支，修改参数解析失败退出码为-9999并测试"
    assert local_title(prompt) == "调整参数解析异常退出码"
    assert local_title("介绍一下你自己，说明可用工具") == "了解 Kaki 与可用工具"
    assert local_title("做一份上海冬天旅行攻略") == "规划上海旅行行程"
    assert valid_title("修复参数解析异常退出码", prompt)
    for bad in [
        prompt,
        "",
        "x" * 33,
        "任务\n标题",
        "不可见\u202e标题",
        "https://example.com",
        "sk-" + "a" * 25,
    ]:
        assert not valid_title(bad, bad if bad == prompt else prompt)


@pytest.mark.asyncio
async def test_only_first_task_and_manual_names_win(workspace):
    store = Store(workspace.state / "titles.sqlite3", workspace.id)
    await store.open()
    try:
        sid = await store.run("new_session")
        compact, _, _ = await store.run("accept_turn", sid, "/compact")
        assert await store.run("title_seed", sid, compact) is None
        await store.run("finish_turn", TurnResult(compact, "completed", "compacted", "manual_compaction"))
        prompt = "请修改参数解析失败退出码，最后运行测试，不能推送"
        turn, user, _ = await store.run("accept_turn", sid, prompt, "first")
        seed = await store.run("title_seed", sid, turn)
        assert seed["title"] == "调整参数解析异常退出码"
        assert (await store.run("messages", sid))[-1].content == prompt
        assert await store.run("apply_session_title", sid, turn, seed["title"], "参数解析退出码修复")
        await store.run("finish_turn", TurnResult(turn, "completed", "done", "final_answer"))
        second, _, _ = await store.run("accept_turn", sid, "然后改成-8888", "second")
        assert await store.run("title_seed", sid, second) is None
        assert (await store.run("session", sid))["title"] == "参数解析退出码修复"
        custom = await store.run("new_session", "用户手动项目名")
        ct, _, _ = await store.run("accept_turn", custom, prompt)
        assert await store.run("title_seed", custom, ct) is None
        other = await store.run("new_session")
        ot, _, _ = await store.run("accept_turn", other, prompt)
        original = (await store.run("session", other))["title"]
        await store.run("rename_session", other, "人工改名")
        await store.run("rename_session", other, original)
        assert not await store.run("apply_session_title", other, ot, original, "迟到模型标题")
        assert (await store.run("session", sid))["title"] == "参数解析退出码修复"
    finally:
        await store.close()


class TitleProvider:
    def __init__(self, *, invalid=False, block=False):
        self.calls = []
        self.invalid = invalid
        self.block = block
        self.title_entered = asyncio.Event()
        self.title_cancelled = asyncio.Event()

    async def complete(self, messages, tools=None, **kw):
        self.calls.append(kw)
        if kw["kind"] == "session_title":
            self.title_entered.set()
            if self.block:
                try:
                    await asyncio.Future()
                finally:
                    self.title_cancelled.set()
            title = "x" * 100 if self.invalid else "修复参数解析退出码"
            return ModelResponse(tool_calls=[ToolCall("n", TOOL["name"], {"title": title})])
        return ModelResponse(text="本轮回答，不修改文件。")

    async def close(self):
        pass


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid,block", [(False, False), (True, False), (False, True)])
async def test_optional_model_once_isolated_and_persisted(workspace, config, invalid, block):
    config.session_titles.use_model = True
    config.session_titles.timeout_seconds = 2
    provider = TitleProvider(invalid=invalid, block=block)
    rt = Runtime(workspace, config, provider=provider)
    try:
        await rt.initialize(connect_browser=False)
        sid = rt.session_id
        prompt = "解释如何修改参数解析退出码，只回答，不能修改文件"
        result = await rt.run(prompt, "title-idempotent")
        assert result.status == "completed"
        title_calls = [c for c in provider.calls if c["kind"] == "session_title"]
        assert len(title_calls) == 1 and title_calls[0]["max_attempts"] == 1
        assert title_calls[0]["cache_scope"] == sid
        expected = local_title(prompt) if invalid or block else "修复参数解析退出码"
        assert (await rt.store.run("session", sid))["title"] == expected
        assert len(await rt.store.run("messages", sid)) == 2
        assert (await rt.store.run("messages", sid))[0].content == prompt
        await rt.run(prompt, "title-idempotent")
        assert len(provider.calls) == 2
        assert rt.understanding._used == {"intent": 0, "rewrite": 0}
        if block:
            assert provider.title_cancelled.is_set()
        await rt.run("继续解释", "second-turn")
        assert len([c for c in provider.calls if c["kind"] == "session_title"]) == 1
        assert (await rt.store.run("session", sid))["title"] == expected
    finally:
        await rt.close()
    restored = Store(workspace.state / "kaki.sqlite3", workspace.id)
    await restored.open()
    try:
        assert (await restored.run("session", sid))["title"] == expected
    finally:
        await restored.close()


@pytest.mark.asyncio
async def test_cancel_during_title_finishes_turn_and_cancels_private_call(workspace, config):
    config.session_titles.use_model = True
    provider = TitleProvider(block=True)
    rt = Runtime(workspace, config, provider=provider)
    try:
        await rt.initialize(connect_browser=False)
        task = rt.submit("介绍你自己和工具")
        await asyncio.wait_for(provider.title_entered.wait(), 2)
        await rt.cancel()
        assert (await task).status == "cancelled"
        assert provider.title_cancelled.is_set()
        row = (await rt.store.run("turns", rt.session_id))[-1]
        assert row["status"] == "cancelled" and json.loads(row["result_json"])["stop_reason"] == "user_cancel"
    finally:
        await rt.close()


@pytest.mark.asyncio
async def test_app_title_refresh_and_optional_store_failure(workspace, config, monkeypatch):
    from kaki.app_controller import AppController

    config.session_titles.use_model = True
    provider = TitleProvider()
    app = AppController(config, runtime_factory=lambda ws, cfg: Runtime(ws, cfg, provider=provider))
    queue = asyncio.Queue()
    app.subscribers.add(queue)
    try:
        engine = await app.open_workspace(str(workspace.root))
        await app.send(workspace.id, engine.session, "修改参数解析退出码后运行验证")
        await engine.task
        detail = await app.detail(workspace.id, engine.session)
        assert detail["session"]["title"] == "修复参数解析退出码"
        assert (await app.sessions(workspace.id))[0]["title"] == "修复参数解析退出码"
        assert not detail["live"]["busy"]
        events = []
        while not queue.empty():
            events.append(queue.get_nowait())
        assert any(e.get("type") == "workspace.changed" and e.get("reload") for e in events)
        sid = await app.new_session(workspace.id)
        identity = sid
        rt = app.engine(workspace.id).runtime
        original = rt.store.run

        async def fail_optional(operation, *args, **kwargs):
            if operation == "title_seed":
                raise OSError("optional title metadata unavailable")
            return await original(operation, *args, **kwargs)

        # Shared mode explicitly uses the fixture's single Runtime.
        monkeypatch.setattr(rt.store, "run", fail_optional)
        await app.send(workspace.id, identity, "修改退出码并验证")
        await engine.task
        detail = await app.detail(workspace.id, identity)
        assert detail["turns"][-1]["status"] == "completed"
    finally:
        app.subscribers.discard(queue)
        await app.close()


@pytest.mark.asyncio
async def test_title_request_respects_full_window_before_network(workspace, config):
    from kaki.session_titles import refine_title

    config.agents.defaults.context_window_tokens = 1024
    provider = TitleProvider()
    rt = Runtime(workspace, config, provider=provider)
    await rt.store.open()
    try:
        sid = await rt.store.run("new_session")
        turn, user, _ = await rt.store.run("accept_turn", sid, "修改退出码。" + "上下文预算测试" * 900)
        await refine_title(rt, user)
        assert provider.calls == []
        assert (await rt.store.run("session", sid))["title"] == local_title(user.content)
        assert len(await rt.store.run("messages", sid)) == 1
    finally:
        await rt.store.close()
