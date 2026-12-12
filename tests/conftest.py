import asyncio
import subprocess

import pytest

from kaki.config import Config
from kaki.types import ModelResponse
from kaki.workspace import Workspace


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("KAKI_HOME", str(tmp_path / "state"))
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    return Workspace.resolve(repo, Config())


@pytest.fixture
def config():
    config = Config()
    config.runtime.checkpoint.policy = "never"
    # 原有内核单元测试验证共享目录语义；隔离/并发场景显式使用产品默认worktree。
    config.runtime.session_isolation = "shared"
    # 内核权限回归显式使用按需确认；产品的新会话默认值由独立测试验证。
    config.permissions.new_session_mode = "ask"
    # Legacy kernel tests exercise orchestration, not the new optional interpretation call.
    config.session_titles.use_model = False
    config.understanding.enabled = False
    config.understanding.llm.max_attempts = 1
    return config


class ScriptedProvider:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []
        self.entered = asyncio.Event()
        self.block = None

    async def complete(self, messages, tools=None, **kwargs):
        self.calls.append((messages[:], tools, kwargs))
        self.entered.set()
        if self.block:
            await self.block.wait()
        if not self.responses:
            raise AssertionError("unexpected model call")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        if callable(response):
            response = response(messages, tools, kwargs)
        assert isinstance(response, ModelResponse)
        if not response.call_id:
            response.call_id = "model_" + str(len(self.calls))
        if kwargs.get("on_delta") and response.text:
            await kwargs["on_delta"](response.text, response.call_id)
        return response

    async def close(self):
        pass
