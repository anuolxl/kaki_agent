import asyncio
import json
import sys

import httpx
import pytest
from conftest import ScriptedProvider

from kaki.app_controller import AppController
from kaki.app_server import AppServer
from kaki.config import CommandOptions, Config, load_config
from kaki.context.history import structural_errors
from kaki.runtime import Runtime
from kaki.tui import KakiApp
from kaki.types import ModelResponse, ToolCall


def read_response(identity, path="note.txt", **arguments):
    return ModelResponse(tool_calls=[ToolCall(str(identity), "kaki_read_file", {"path": path, **arguments})])


async def assert_closed_turn(rt, result):
    assert result.status == "interrupted" and result.stop_reason == "repeated_tool_calls"
    assert not structural_errors(await rt.store.run("messages", rt.session_id))
    saved = (await rt.store.run("turns", rt.session_id))[-1]
    assert saved["status"] == "interrupted" and saved["stop_reason"] == "repeated_tool_calls"
    assert json.loads(saved["result_json"])["tools"] == result.tools
    assert rt.active.done() and not rt.active_turn


async def test_repeated_reads_stop_before_fourth_io_and_next_turn_can_continue(workspace, config):
    (workspace.root / "note.txt").write_text("hello")
    model = ScriptedProvider(*(read_response(i) for i in range(4)))
    rt = Runtime(workspace, config, provider=model)
    finished = []

    async def observe(event):
        if event.type == "turn.finished":
            finished.append(event)

    rt.listeners.append(observe)
    try:
        await rt.initialize()
        original = rt.tools.tools["kaki_read_file"].execute
        executions = []

        async def read(arguments, ctx):
            executions.append(arguments)
            return await original(arguments, ctx)

        rt.tools.tools["kaki_read_file"].execute = read
        result = await rt.run("只读检查文件")
        await assert_closed_turn(rt, result)
        assert len(executions) == 3 and len(model.calls) == 4
        assert all(call[2]["kind"] == "main" for call in model.calls)
        runs = await rt.store.run("tool_runs", result.turn_id)
        assert len(runs) == 4 and result.tools == 4 and result.tool_failures == 1
        assert runs[-1]["started"] is None
        blocked = json.loads(runs[-1]["result_json"])
        assert blocked["failed"] and not blocked["executed"] and not blocked["denied"]
        assert len(finished) == 1
        # A fresh Turn must not inherit the old streak or require a new Session.
        model.responses += [read_response("again"), ModelResponse(text="下一轮正常完成")]
        second = await rt.run("继续只读检查")
        assert second.status == "completed" and second.turn_id != result.turn_id
        assert len(executions) == 4 and len(finished) == 2
    finally:
        await rt.close()


async def test_repeated_calls_in_safe_read_batch_close_all_pairs_and_skip_later_write(workspace, config):
    (workspace.root / "note.txt").write_text("hello")
    calls = [read_response(i).tool_calls[0] for i in range(4)]
    calls.append(ToolCall("write", "kaki_write_file", {"path": "must-not-exist.txt", "content": "bad"}))
    model = ScriptedProvider(ModelResponse(tool_calls=calls))
    rt = Runtime(workspace, config, provider=model)
    try:
        await rt.initialize()
        result = await rt.run("创建文件并检查")
        await assert_closed_turn(rt, result)
        runs = await rt.store.run("tool_runs", result.turn_id)
        assert [row["state"] for row in runs] == ["succeeded"] * 3 + ["failed"] * 2
        assert all(
            row["started"] is None and not json.loads(row["result_json"])["executed"] for row in runs[3:]
        )
        assert not (workspace.root / "must-not-exist.txt").exists()
        assert len(model.calls) == 1 and rt.question is None
    finally:
        await rt.close()


async def test_guard_preserves_prior_write_and_after_snapshot_without_changing_git_index(workspace, config):
    config.runtime.checkpoint.policy = "always"
    index = workspace.root / ".git/index"
    before_index = index.read_bytes() if index.exists() else None
    model = ScriptedProvider(
        *(
            ModelResponse(
                tool_calls=[ToolCall(str(i), "kaki_write_file", {"path": "note.txt", "content": "kept"})]
            )
            for i in range(4)
        )
    )
    rt = Runtime(workspace, config, provider=model)
    try:
        await rt.initialize()
        result = await rt.run("创建note.txt")
        await assert_closed_turn(rt, result)
        assert (workspace.root / "note.txt").read_text() == "kept"
        assert result.before_snapshot and result.after_snapshot
        assert (index.read_bytes() if index.exists() else None) == before_index
        assert result.verification["status"] == "not_run"
    finally:
        await rt.close()


async def test_argument_key_order_is_ignored_and_custom_limit_is_used(workspace, config):
    config.agents.defaults.max_repeated_tool_calls = 2
    (workspace.root / "note.txt").write_text("one\ntwo")
    model = ScriptedProvider(
        read_response("a", offset=1),
        ModelResponse(tool_calls=[ToolCall("b", "kaki_read_file", {"offset": 1, "path": "note.txt"})]),
        read_response("c", offset=1),
    )
    rt = Runtime(workspace, config, provider=model)
    try:
        await rt.initialize()
        result = await rt.run("只读检查")
        await assert_closed_turn(rt, result)
        runs = await rt.store.run("tool_runs", result.turn_id)
        assert [row["state"] for row in runs] == ["succeeded", "succeeded", "failed"]
        assert len(model.calls) == 3
    finally:
        await rt.close()


async def test_new_arguments_and_other_tools_reset_the_streak(workspace, config):
    (workspace.root / "note.txt").write_text("hello\nworld")
    model = ScriptedProvider(
        *(read_response(i) for i in range(3)),
        read_response("different-page", offset=2),
        *(read_response("again-" + str(i)) for i in range(3)),
        ModelResponse(tool_calls=[ToolCall("list", "kaki_list_dir", {})]),
        read_response("last"),
        ModelResponse(text="分析完成"),
    )
    rt = Runtime(workspace, config, provider=model)
    try:
        await rt.initialize()
        result = await rt.run("只读分析")
        assert result.status == "completed" and result.tools == 9 and not result.tool_failures
    finally:
        await rt.close()


@pytest.mark.parametrize("exempt", [False, True])
async def test_only_explicit_read_only_poll_profile_is_exempt(workspace, config, exempt):
    config.tools.commands["poll"] = CommandOptions(
        description="fixture status poll",
        argv=[sys.executable, "-c", "print('pending')"],
        capability="external.read",
        allow_repeated_calls=exempt,
    )
    responses = [
        ModelResponse(tool_calls=[ToolCall(str(i), "kaki_command", {"name": "poll"})]) for i in range(5)
    ]
    model = ScriptedProvider(*responses, ModelResponse(text="查询完成"))
    rt = Runtime(workspace, config, provider=model)
    try:
        await rt.initialize()
        result = await rt.run("只读查询任务状态")
        if exempt:
            assert result.status == "completed" and result.tools == 5
            assert len(model.calls) == 6
        else:
            await assert_closed_turn(rt, result)
            assert len(model.calls) == 4
        catalog = rt.tools.development.command_catalog()
        assert next(row for row in catalog if row["name"] == "poll")["allow_repeated_calls"] is exempt
    finally:
        await rt.close()


async def test_zero_disables_guard(workspace, config):
    config.agents.defaults.max_repeated_tool_calls = 0
    (workspace.root / "note.txt").write_text("hello")
    model = ScriptedProvider(*(read_response(i) for i in range(5)), ModelResponse(text="完成"))
    rt = Runtime(workspace, config, provider=model)
    try:
        await rt.initialize()
        result = await rt.run("只读检查")
        assert result.status == "completed" and result.tools == 5
    finally:
        await rt.close()


@pytest.mark.parametrize(
    "name,arguments", [("unknown_tool", {}), ("kaki_read_file", {}), ("kaki_command", {"name": []})]
)
async def test_invalid_proposals_are_also_bounded(workspace, config, name, arguments):
    model = ScriptedProvider(
        *(ModelResponse(tool_calls=[ToolCall(str(i), name, arguments)]) for i in range(4))
    )
    rt = Runtime(workspace, config, provider=model)
    try:
        await rt.initialize()
        result = await rt.run("只读检查")
        await assert_closed_turn(rt, result)
        assert len(model.calls) == 4
        assert all(
            not json.loads(row["result_json"])["executed"]
            for row in await rt.store.run("tool_runs", result.turn_id)
        )
    finally:
        await rt.close()


@pytest.mark.parametrize(
    "capability", ["workspace.check", "test.execute", "process.execute", "external.write"]
)
def test_poll_exemption_cannot_be_enabled_for_other_capabilities(capability):
    with pytest.raises(ValueError, match="external.read"):
        CommandOptions(description="invalid", argv=["echo"], capability=capability, allowRepeatedCalls=True)


def test_repeat_config_aliases_defaults_blank_env_and_bounds(tmp_path, monkeypatch):
    assert Config().agents.defaults.max_repeated_tool_calls == 3
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps({"agents": {"defaults": {"maxRepeatedToolCalls": 5}}}))
    monkeypatch.setenv("KAKI_AGENTS__DEFAULTS__MAX_REPEATED_TOOL_CALLS", "")
    assert load_config(config_file).agents.defaults.max_repeated_tool_calls == 5
    monkeypatch.setenv("KAKI_AGENTS__DEFAULTS__MAX_REPEATED_TOOL_CALLS", "2")
    assert load_config(config_file).agents.defaults.max_repeated_tool_calls == 2
    assert (
        Config.model_validate(
            {"agents": {"defaults": {"max_repeated_tool_calls": 0}}}
        ).agents.defaults.max_repeated_tool_calls
        == 0
    )
    for value in [-1, 201]:
        with pytest.raises(ValueError):
            Config.model_validate({"agents": {"defaults": {"maxRepeatedToolCalls": value}}})


async def test_tui_guard_finishes_turn_and_accepts_next_input(workspace, config):
    (workspace.root / "note.txt").write_text("hello")
    model = ScriptedProvider(*(read_response(i) for i in range(4)), ModelResponse(text="下一轮正常"))
    ui = KakiApp(Runtime(workspace, config, provider=model))
    async with ui.run_test(size=(120, 40)) as pilot:
        await asyncio.wait_for(ui.ready_event.wait(), 5)
        await ui.submit_text("只读检查")
        await asyncio.wait_for(ui.turn_done.wait(), 10)
        assert ui.last_result["status"] == "interrupted"
        assert ui.last_result["stop_reason"] == "repeated_tool_calls"
        assert not ui.runtime.active_turn
        await ui.submit_text("换个问题，只回答")
        await asyncio.wait_for(ui.turn_done.wait(), 10)
        assert ui.last_result["status"] == "completed" and len(model.calls) == 5
        await pilot.pause()


async def test_app_guard_persists_unexecuted_card_and_accepts_next_request(workspace, config):
    (workspace.root / "note.txt").write_text("hello")
    model = ScriptedProvider(*(read_response(i) for i in range(4)), ModelResponse(text="下一轮正常"))
    controller = AppController(config, runtime_factory=lambda w, c: Runtime(w, c, provider=model))
    server = await AppServer(controller, initial_path=workspace.root).start()
    try:
        headers = {"Authorization": "Bearer " + server.secret, "Origin": server.origin, "X-Kaki-Client": "1"}
        async with httpx.AsyncClient(base_url=server.origin, headers=headers, trust_env=False) as client:
            engine = controller.engine(workspace.id)
            path = f"/api/workspaces/{workspace.id}/sessions/{engine.session}"
            assert (await client.post(path + "/send", json={"text": "只读检查"})).status_code == 202
            await asyncio.wait_for(engine.task, 10)
            detail = (await client.get(path)).json()
            assert not detail["live"]["busy"] and detail["live"]["phase"] == "interrupted"
            assert detail["turns"][-1]["stop_reason"] == "repeated_tool_calls"
            assert detail["turns"][-1]["tools"][-1]["state"] == "failed"
            assert (await client.post(path + "/send", json={"text": "换个问题，只回答"})).status_code == 202
            await asyncio.wait_for(engine.task, 10)
            assert (await client.get(path)).json()["live"]["phase"] == "completed"
    finally:
        await server.close()
