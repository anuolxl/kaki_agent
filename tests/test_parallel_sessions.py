import asyncio
import json
import subprocess
from pathlib import Path

import pytest
from conftest import ScriptedProvider

from kaki.app_controller import AppController
from kaki.browser_mcp import BrowserMcp
from kaki.config import Config
from kaki.runtime import Runtime
from kaki.types import KakiError, ModelResponse, ToolCall


def isolated(config):
    cfg = config.model_copy(deep=True)
    cfg.runtime.session_isolation = "worktree"
    cfg.permissions.new_session_mode = "full_access"
    return cfg


class ParallelModel:
    def __init__(self, source, ready, started):
        self.source, self.ready, self.started = source, ready, started

    async def complete(self, messages, tools=None, **kwargs):
        label = next(m.content for m in reversed(messages) if m.role == "user")
        observations = [m for m in messages if m.role == "tool"]
        if not observations:
            self.started.add(label)
            if len(self.started) == 2:
                self.ready.set()
            await self.ready.wait()
            return ModelResponse(tool_calls=[ToolCall("read-shared", "kaki_read_file", {"path": "same.txt"})])
        if len(observations) == 1:
            assert "original contents" in observations[0].content
            return ModelResponse(
                tool_calls=[
                    ToolCall(
                        "write-shared",
                        "kaki_write_file",
                        {"path": str(self.source / "same.txt"), "content": label},
                    )
                ]
            )
        return ModelResponse(text="completed " + label)

    async def close(self):
        pass


async def test_two_sessions_read_and_write_same_logical_file_independently(workspace, config):
    cfg = isolated(config)
    cfg.runtime.checkpoint.policy = "always"
    (workspace.root / "same.txt").write_text("original contents")
    ready, started = asyncio.Event(), set()
    app = AppController(
        cfg,
        runtime_factory=lambda w, c: Runtime(w, c, provider=ParallelModel(workspace.root, ready, started)),
    )
    try:
        first = await app.open_workspace(str(workspace.root))
        a = first.session
        b = await app.new_session(workspace.id)
        await app.send(workspace.id, a, "session-A")
        task_a = app.engine(workspace.id, a).task
        await app.send(workspace.id, b, "session-B")
        task_b = app.engine(workspace.id, b).task
        await asyncio.wait_for(ready.wait(), 20)
        await asyncio.wait_for(asyncio.gather(task_a, task_b), 20)
        ea, eb = app.engine(workspace.id, a), app.engine(workspace.id, b)
        assert ea.phase == eb.phase == "completed"
        assert ea.runtime.workspace.root != eb.runtime.workspace.root
        assert ea.runtime.context is not eb.runtime.context
        assert ea.runtime.permissions is not eb.runtime.permissions
        assert ea.runtime.checkpoint.git_dir != eb.runtime.checkpoint.git_dir
        assert ea.runtime.workspace.runtime_state != eb.runtime.workspace.runtime_state
        assert (ea.runtime.workspace.root / "same.txt").read_text() == "session-A"
        assert (eb.runtime.workspace.root / "same.txt").read_text() == "session-B"
        assert (workspace.root / "same.txt").read_text() == "original contents"
        assert (await app.detail(workspace.id, a))["messages"][-1]["text"] == "completed session-A"
        assert (await app.detail(workspace.id, b))["messages"][-1]["text"] == "completed session-B"
        turn_a = (await app.detail(workspace.id, a))["turns"][-1]["id"]
        with pytest.raises(KakiError, match="其它执行目录"):
            await eb.runtime.checkpoint.plan_restore(turn_a)
        browser_config = Config.model_validate(
            {
                "tools": {
                    "mcpServers": {
                        "browser": {
                            "command": "unused",
                            "args": [
                                "--user-data-dir",
                                "/same-configured-profile",
                                "--output-dir=/same-output",
                            ],
                        }
                    }
                }
            }
        )
        args_a = BrowserMcp(ea.runtime.workspace, browser_config).server_args()
        args_b = BrowserMcp(eb.runtime.workspace, browser_config).server_args()
        assert args_a != args_b and "/same-configured-profile" not in args_a + args_b
        paths = {sid: str(app.engine(workspace.id, sid).runtime.workspace.root) for sid in (a, b)}
        await app.remove_workspace(str(workspace.root))
        assert app.projects() == [] and all(Path(path).is_dir() for path in paths.values())
    finally:
        await app.close()
    reopened = AppController(cfg, runtime_factory=lambda w, c: Runtime(w, c, provider=ScriptedProvider()))
    try:
        await reopened.open_workspace(str(workspace.root))
        for sid in (a, b):
            detail = await reopened.detail(workspace.id, sid)
            assert detail["execution"]["path"] == paths[sid]
            assert detail["turns"][-1]["status"] == "completed"
    finally:
        await reopened.close()


async def test_stop_is_scoped_and_another_controller_does_not_recover_live_turn(workspace, config):
    cfg = isolated(config)
    entered = {label: asyncio.Event() for label in ("A", "B")}
    releases = {label: asyncio.Event() for label in ("A", "B")}

    class BlockingModel:
        async def complete(self, messages, tools=None, **kwargs):
            label = next(m.content for m in reversed(messages) if m.role == "user")
            entered[label].set()
            await releases[label].wait()
            return ModelResponse(text=label + " completed")

        async def close(self):
            pass

    app = AppController(cfg, runtime_factory=lambda w, c: Runtime(w, c, provider=BlockingModel()))
    other = AppController(cfg, runtime_factory=lambda w, c: Runtime(w, c, provider=BlockingModel()))
    try:
        a = (await app.open_workspace(str(workspace.root))).session
        b = await app.new_session(workspace.id)
        await app.send(workspace.id, a, "A")
        await app.send(workspace.id, b, "B")
        await asyncio.wait_for(asyncio.gather(*(event.wait() for event in entered.values())), 20)
        with pytest.raises(KakiError):
            await app.send(workspace.id, a, "A")
        await other.open_workspace(str(workspace.root))
        assert (await other.detail(workspace.id, b))["turns"][-1]["status"] == "running"
        with pytest.raises(KakiError):
            await app.remove_workspace(str(workspace.root))
        await app.stop(workspace.id, a)
        assert (await app.detail(workspace.id, a))["turns"][-1]["status"] == "cancelled"
        assert (await app.detail(workspace.id, b))["live"]["busy"]
        assert not (await app.detail(workspace.id, a))["live"]["busy"]
        releases["A"].set()
        await app.send(workspace.id, a, "A")
        await app.engine(workspace.id, a).task
        assert app.engine(workspace.id, b).busy
        releases["B"].set()
        await app.engine(workspace.id, b).task
        assert app.engine(workspace.id, b).phase == "completed"
    finally:
        for event in releases.values():
            event.set()
        await other.close()
        await app.close()


async def test_worktree_seeds_dirty_files_without_modifying_source_index(workspace, config):
    root = workspace.root
    (root / "tracked.txt").write_text("base")
    subprocess.run(["git", "-C", str(root), "add", "tracked.txt"], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@localhost",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "base",
        ],
        check=True,
    )
    (root / "tracked.txt").write_text("staged")
    subprocess.run(["git", "-C", str(root), "add", "tracked.txt"], check=True)
    (root / "tracked.txt").write_bytes(b"unstaged\r\n")
    (root / "untracked.txt").write_bytes(b"user extra\r\n")
    (root / ".env").write_text("credential fixture must not be seeded")
    index = (root / ".git/index").read_bytes()
    head = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"])
    cfg = isolated(config)
    rt = Runtime(workspace, cfg, provider=ScriptedProvider())
    try:
        await rt.initialize(connect_browser=False)
        assert rt.workspace.root != root
        assert (rt.workspace.root / "tracked.txt").read_bytes() == b"unstaged\r\n"
        assert (rt.workspace.root / "untracked.txt").read_bytes() == b"user extra\r\n"
        assert not (rt.workspace.root / ".env").exists()
        assert (root / ".git/index").read_bytes() == index
        assert subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"]) == head
        sid, execution = rt.session_id, rt.workspace.root
    finally:
        await rt.close()
    resumed = Runtime(workspace, cfg, provider=ScriptedProvider())
    try:
        await resumed.initialize(sid, connect_browser=False)
        assert resumed.workspace.root == execution
        value = json.loads((await resumed.store.run("session", sid))["execution_json"])
        assert value["status"] == "ready"
    finally:
        await resumed.close()


async def test_http_accepts_two_sessions_and_websocket_events_keep_session_identity(workspace, config):
    import httpx
    from aiohttp import ClientSession

    from kaki.app_server import AppServer

    cfg = isolated(config)
    entered = {label: asyncio.Event() for label in ("A", "B")}
    release = asyncio.Event()

    class Model:
        async def complete(self, messages, tools=None, **kwargs):
            label = next(m.content for m in reversed(messages) if m.role == "user")
            entered[label].set()
            await release.wait()
            return ModelResponse(text=label)

        async def close(self):
            pass

    app = AppController(cfg, runtime_factory=lambda w, c: Runtime(w, c, provider=Model()))
    server = await AppServer(app, initial_path=workspace.root).start()
    headers = {"Authorization": "Bearer " + server.secret, "Origin": server.origin}
    try:
        async with httpx.AsyncClient(base_url=server.origin, headers=headers, trust_env=False) as client:
            root = f"/api/workspaces/{workspace.id}/sessions"
            a = server.initial["session_id"]
            b = (await client.post(root, json={})).json()["session_id"]
            async with ClientSession(headers=headers) as observer:
                async with observer.ws_connect(server.origin + "/api/events") as ws:
                    assert (await ws.receive_json())["type"] == "connected"
                    assert (
                        await client.post(root + "/" + a + "/send", json={"text": "A"})
                    ).status_code == 202
                    assert (
                        await client.post(root + "/" + b + "/send", json={"text": "B"})
                    ).status_code == 202
                    await asyncio.wait_for(asyncio.gather(*(e.wait() for e in entered.values())), 20)
                    seen = set()
                    async with asyncio.timeout(5):
                        while seen != {a, b}:
                            message = await ws.receive_json()
                            if message["type"] == "workspace.changed":
                                assert message["session_id"] == message["live"]["session_id"]
                                seen.add(message["session_id"])
                    for sid in (a, b):
                        detail = (await client.get(root + "/" + sid)).json()
                        assert detail["live"]["busy"] and detail["live"]["session_id"] == sid
                    c = (await client.post(root, json={})).json()["session_id"]
                    assert not (await client.get(root + "/" + c)).json()["live"]["busy"]
                    assert (await client.post(root + "/" + a + "/stop", json={})).status_code == 200
                    assert (await client.get(root + "/" + b)).json()["live"]["busy"]
                    opened = await client.post("/api/workspaces", json={"path": str(workspace.root)})
                    assert opened.json()["path"] == str(workspace.root)
    finally:
        release.set()
        await server.close()


async def test_cancel_during_worktree_checkout_preserves_source_and_allows_retry(
    workspace, config, monkeypatch, tmp_path
):
    import os
    import shutil
    import sys

    actual_git = shutil.which("git")
    started = tmp_path / "checkout-started"
    folder = tmp_path / "bin"
    folder.mkdir()
    shim = folder / "git"
    shim.write_text(
        "#!"
        + sys.executable
        + "\nimport os,sys,time\n"
        + f"if 'worktree' in sys.argv and 'add' in sys.argv:\n open({str(started)!r},'w').write(str(os.getpid()))\n time.sleep(60)\n"
        + f"os.execv({actual_git!r},[{actual_git!r}]+sys.argv[1:])\n"
    )
    shim.chmod(0o755)
    cfg = isolated(config)
    rt = Runtime(workspace, cfg, provider=ScriptedProvider())
    try:
        with monkeypatch.context() as patch:
            patch.setenv("PATH", str(folder) + os.pathsep + os.environ["PATH"])
            opening = asyncio.create_task(rt.initialize(connect_browser=False))
            async with asyncio.timeout(10):
                while not started.exists():
                    await asyncio.sleep(0.01)
            opening.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(opening, 5)
        metadata = json.loads((await rt.store.run("session", rt.session_id))["execution_json"])
        assert metadata["status"] == "failed"
        await rt.initialize(rt.session_id, connect_browser=False)
        assert rt.workspace.execution_session == rt.session_id
        assert rt.workspace.root != workspace.root
    finally:
        await rt.close()


async def test_v4_migration_preserves_full_access_and_adds_empty_execution_record(workspace):
    import sqlite3

    from kaki.store import Store

    path = workspace.state / "v4.sqlite3"
    store = Store(path, workspace.id)
    await store.open()
    sid = await store.run("new_session", "existing", "full_access")
    await store.close()
    with sqlite3.connect(path) as db:
        db.execute("ALTER TABLE sessions DROP COLUMN execution_json")
        db.execute("PRAGMA user_version=4")
    store = Store(path, workspace.id)
    await store.open()
    try:
        row = await store.run("session", sid)
        assert row["permission_mode"] == "full_access" and json.loads(row["execution_json"]) == {}
        assert len(list(path.parent.glob("v4.sqlite3.v4-*.backup"))) == 1
    finally:
        await store.close()


async def test_store_accept_is_atomic_for_same_session_and_checks_execution_root(workspace):
    from kaki.store import Store

    path = workspace.state / "accept.sqlite3"
    stores = [Store(path, workspace.id), Store(path, workspace.id)]
    for store in stores:
        await store.open()
    try:
        sid = await stores[0].run("new_session", "race", "full_access")
        results = await asyncio.gather(
            *(store.run("accept_turn", sid, "task") for store in stores), return_exceptions=True
        )
        assert sum(isinstance(item, KakiError) for item in results) == 1
        assert len(await stores[0].run("turns", sid)) == 1
        await stores[0].run("recover", sid)
        await stores[0].run("set_session_execution", sid, {"status": "ready", "path": "/private/execution"})
        with pytest.raises(KakiError, match="执行目录已改变"):
            await stores[0].run("accept_turn", sid, "stale root", execution_root=str(workspace.root))
        assert len(await stores[0].run("turns", sid)) == 1
        await stores[0].run("archive_session", sid, True)
        with pytest.raises(KakiError, match="归档"):
            await stores[0].run("accept_turn", sid, "archived")
    finally:
        for store in stores:
            await store.close()


async def test_shutdown_releases_other_sessions_when_one_provider_close_fails(workspace, config):
    cfg = isolated(config)
    instances = []

    class Model:
        def __init__(self, fail):
            self.fail = fail

        async def complete(self, *args, **kwargs):
            return ModelResponse(text="done")

        async def close(self):
            if self.fail:
                raise OSError("close fixture failure")

    def factory(w, c):
        rt = Runtime(w, c, provider=Model(not instances))
        instances.append(rt)
        return rt

    app = AppController(cfg, runtime_factory=factory)
    await app.open_workspace(str(workspace.root))
    sid = await app.new_session(workspace.id)
    await app.send(workspace.id, sid, "other session")
    await app.engine(workspace.id, sid).task
    with pytest.raises(OSError, match="close fixture failure"):
        await app.close()
    assert all(rt.closed and rt.store.db is None for rt in instances)


async def test_worktree_git_ignores_inherited_repo_and_index_overrides(workspace, config, monkeypatch):
    rt = Runtime(workspace, isolated(config), provider=ScriptedProvider())
    try:
        with monkeypatch.context() as patch:
            patch.setenv("GIT_DIR", "/does-not-exist/inherited.git")
            patch.setenv("GIT_INDEX_FILE", str(workspace.root / "must-not-create-index"))
            from kaki.workspace import Workspace

            assert Workspace.resolve(workspace.root, config).root == workspace.root
            await rt.initialize(connect_browser=False)
        assert rt.workspace.root != workspace.root
        assert not (workspace.root / "must-not-create-index").exists()
    finally:
        await rt.close()
