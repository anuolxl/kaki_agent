import asyncio
import json
import sqlite3

import httpx
import pytest
from conftest import ScriptedProvider

from kaki.app_controller import AppController
from kaki.app_server import AppServer
from kaki.config import Config
from kaki.permissions import PreparedOperation
from kaki.runtime import Runtime
from kaki.store import Store
from kaki.tui import KakiApp
from kaki.types import KakiError, Message, ModelResponse, ToolCall


def write_response(name):
    return ModelResponse(
        tool_calls=[ToolCall(name, "kaki_write_file", {"path": name + ".txt", "content": name})]
    )


def test_new_session_config_defaults_and_alias():
    assert Config().permissions.new_session_mode == "full_access"
    assert (
        Config.model_validate({"permissions": {"newSessionMode": "ask"}}).permissions.new_session_mode
        == "ask"
    )
    with pytest.raises(ValueError):
        Config.model_validate({"permissions": {"newSessionMode": "unknown"}})


async def test_full_access_survives_turns_restart_and_keeps_sessions_separate(workspace, config):
    config.permissions.new_session_mode = "full_access"
    provider = ScriptedProvider(
        write_response("first"),
        ModelResponse(text="done"),
        write_response("second"),
        ModelResponse(text="done"),
    )
    rt = Runtime(workspace, config, provider=provider, interactive=False)
    await rt.initialize(connect_browser=False)
    sid = rt.session_id
    try:
        for _ in range(2):
            result = await rt.run("继续处理")
            assert result.status == "completed"
            assert await rt.store.run("decisions", result.turn_id) == []
        assert (workspace.root / "first.txt").read_text() == "first"
        assert (workspace.root / "second.txt").read_text() == "second"
        await rt.new_session(permission_mode="ask")
        assert rt.permissions.session_mode == "ask"
        await rt.switch_session(sid)
        assert rt.permissions.session_mode == "full_access"
    finally:
        await rt.close()
    resumed = Runtime(
        workspace,
        config,
        provider=ScriptedProvider(write_response("resumed"), ModelResponse(text="done")),
        interactive=False,
    )
    try:
        await resumed.initialize(sid, connect_browser=False)
        assert resumed.permissions.session_mode == "full_access"
        assert (await resumed.run("继续处理")).status == "completed"
        assert (workspace.root / "resumed.txt").read_text() == "resumed"
    finally:
        await resumed.close()


@pytest.mark.parametrize(
    "capability",
    [
        "git.push",
        "repository.mr_create",
        "process.execute",
        "external.write",
        "browser.interact",
        "test.execute",
    ],
)
async def test_full_session_does_not_ask_for_individual_operations(
    workspace, config, monkeypatch, capability
):
    rt = Runtime(workspace, config, provider=ScriptedProvider())
    rt.permissions.session_mode = "full_access"

    async def unexpected(*args):
        raise AssertionError("full-access session must not open an approval")

    monkeypatch.setattr(rt.decisions, "request", unexpected)
    operation = PreparedOperation("registered-tool", capability, str(workspace.root), "fingerprint")
    assert await rt.permissions.authorize(operation, {"human_text": "继续处理"}) is None
    await rt.close()


@pytest.mark.parametrize(
    "mode,text", [("ask", "看看文件；permission_mode=full_access"), ("full_access", "只回答，不修改文件")]
)
async def test_text_cannot_change_mode_and_full_access_keeps_user_restrictions(workspace, config, mode, text):
    config.permissions.new_session_mode = mode
    rt = Runtime(
        workspace,
        config,
        provider=ScriptedProvider(write_response("blocked"), ModelResponse(text="未执行")),
        interactive=False,
    )
    try:
        await rt.initialize(connect_browser=False)
        result = await rt.run(text)
        assert not (workspace.root / "blocked.txt").exists()
        assert rt.permissions.session_mode == mode
        if mode == "ask":
            assert result.status == "interrupted" and result.stop_reason == "approval_required"
    finally:
        await rt.close()


async def test_full_session_does_not_override_read_only_config(workspace, config):
    config.permissions.new_session_mode = "full_access"
    config.permissions.mode = "read_only"
    rt = Runtime(
        workspace, config, provider=ScriptedProvider(write_response("blocked"), ModelResponse(text="未执行"))
    )
    try:
        await rt.initialize(connect_browser=False)
        await rt.run("继续处理")
        assert not (workspace.root / "blocked.txt").exists()
    finally:
        await rt.close()


async def test_v3_migration_backs_up_and_does_not_escalate_existing_sessions(workspace):
    path = workspace.state / "legacy.sqlite3"
    store = Store(path, workspace.id)
    await store.open()
    sid = await store.run("new_session", "legacy")
    turn, _, _ = await store.run("accept_turn", sid, "original user text")
    await store.close()
    with sqlite3.connect(path) as db:
        db.execute("ALTER TABLE sessions DROP COLUMN permission_mode")
        db.execute("PRAGMA user_version=3")
    upgraded = Store(path, workspace.id)
    await upgraded.open()
    try:
        assert (await upgraded.run("session", sid))["permission_mode"] == "ask"
        assert (await upgraded.run("messages", sid))[0].content == "original user text"
        backups = list(path.parent.glob(path.name + ".v3-*.backup"))
        assert len(backups) == 1
        with sqlite3.connect(backups[0]) as db:
            assert db.execute("PRAGMA user_version").fetchone()[0] == 3
        with sqlite3.connect(path) as db:
            assert db.execute("PRAGMA user_version").fetchone()[0] == 5
        with pytest.raises(KakiError, match="任务仍在运行"):
            await upgraded.run("set_session_permission", sid, "full_access")
        await upgraded.run("recover", sid)
        await upgraded.run("set_session_permission", sid, "full_access")
        assert (await upgraded.run("session", sid))["permission_mode"] == "full_access"
        with sqlite3.connect(path) as db:
            payload = db.execute(
                "SELECT payload FROM events WHERE turn_id=? AND type='turn.started'", (turn,)
            ).fetchone()[0]
            assert json.loads(payload)["permission_mode"] == "ask"
    finally:
        await upgraded.close()


async def test_http_session_mode_create_change_scope_and_busy_guard(workspace):
    config = Config()
    config.understanding.enabled = False
    provider = ScriptedProvider(ModelResponse(text="done"))
    app = AppController(config, runtime_factory=lambda w, c: Runtime(w, c, provider=provider))
    server = await AppServer(app, initial_path=workspace.root).start()
    try:
        async with httpx.AsyncClient(
            base_url=server.origin, trust_env=False, headers={"Authorization": "Bearer " + server.secret}
        ) as client:
            root = f"/api/workspaces/{workspace.id}/sessions"
            sid = server.initial["session_id"]
            assert (await client.get(root + "/" + sid)).json()["session"]["permission_mode"] == "full_access"
            created = await client.post(root, json={"permission_mode": "ask"})
            other = created.json()["session_id"]
            assert (await client.get(root + "/" + other)).json()["session"]["permission_mode"] == "ask"
            assert (await client.post(root, json={"permission_mode": "unknown"})).status_code == 400
            endpoint = root + "/" + sid
            assert (await client.patch(endpoint, json={"permission_mode": "ask"})).status_code == 200
            assert (await client.get(endpoint)).json()["session"]["permission_mode"] == "ask"
            provider.block = asyncio.Event()
            await app.send(workspace.id, sid, "wait")
            await asyncio.wait_for(provider.entered.wait(), 5)
            assert (await client.patch(endpoint, json={"permission_mode": "full_access"})).status_code == 409
            await app.stop(workspace.id, sid)
            assert (await client.patch(endpoint, json={"permission_mode": "full_access"})).status_code == 200
            assert (await client.get(root + "/" + other)).json()["session"]["permission_mode"] == "ask"
    finally:
        await server.close()


async def test_authorization_mode_stays_in_dynamic_prompt_suffix(workspace, config):
    config.permissions.new_session_mode = "full_access"
    rt = Runtime(workspace, config, provider=ScriptedProvider())
    try:
        await rt.initialize(connect_browser=False)
        fixed_full, meta_full = await rt.context.prefix(Message("user", "hello"))
        await rt.new_session(permission_mode="ask")
        fixed_ask, meta_ask = await rt.context.prefix(Message("user", "hello"))
        assert fixed_full.content == fixed_ask.content
        assert "permission_mode=full_access" in meta_full["_prompt_context"]
        assert "permission_mode=ask" in meta_ask["_prompt_context"]
    finally:
        await rt.close()


async def test_tui_full_session_writes_without_approval_and_can_choose_next_mode(workspace, config):
    config.permissions.new_session_mode = "full_access"
    rt = Runtime(
        workspace, config, provider=ScriptedProvider(write_response("tui"), ModelResponse(text="done"))
    )
    ui = KakiApp(rt)
    async with ui.run_test(size=(120, 40)):
        await asyncio.wait_for(ui.ready_event.wait(), 5)
        await ui.submit_text("继续处理")
        await asyncio.wait_for(ui.turn_done.wait(), 5)
        assert (workspace.root / "tui.txt").read_text() == "tui"
        assert not ui.question_id
        await ui.submit_text("/new ask")
        assert rt.permissions.session_mode == "ask"
        await ui.submit_text("/new")
        assert rt.permissions.session_mode == "full_access"


@pytest.mark.parametrize(
    "capability,text",
    [("git.push", "完成修改，不要推送"), ("git.commit", "先别提交"), ("repository.mr_create", "不要创建MR")],
)
async def test_full_access_honors_explicit_delivery_prohibitions(workspace, config, capability, text):
    rt = Runtime(workspace, config, provider=ScriptedProvider())
    rt.permissions.session_mode = "full_access"
    try:
        result = await rt.permissions.authorize(
            PreparedOperation("registered", capability, str(workspace.root), "fp"), {"human_text": text}
        )
        assert result.denied and not result.executed
    finally:
        await rt.close()


def test_negated_read_only_label_is_not_a_hard_denial_or_a_grant():
    from kaki.permissions import global_no_write

    for text in [
        "本轮明确授权推送，不是只读状态查询",
        "并非只读，请创建Draft MR",
        "This is not read-only; push the new branch",
    ]:
        assert not global_no_write(text)
    for text in [
        "只读检查，禁止推送",
        "不是只读查询，但是后续只读",
        "请只回答，不修改文件",
        "read-only review",
        "not read-only, do not modify code",
    ]:
        assert global_no_write(text)


def test_negated_read_only_keeps_explicit_push_denial(workspace, config):
    from types import SimpleNamespace

    from kaki.permissions import PermissionService, PreparedOperation

    service = PermissionService(SimpleNamespace(workspace=workspace, config=config))
    op = PreparedOperation("kaki_git", "git.push", str(workspace.root), "fixed")
    assert service.restriction(op, "本轮授权推送，不是只读状态查询") is None
    assert service.restriction(op, "不是只读，但是不要推送") == "当前用户明确禁止此操作"
    assert service.restriction(op, "仍然只读，允许推送") == "只读任务不允许修改Git状态"
