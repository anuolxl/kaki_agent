import asyncio
import json
import sys
from pathlib import Path

import pytest
from conftest import ScriptedProvider
from mcp import types

from kaki.config import Config, McpOptions
from kaki.lark_mcp import LarkMcp, document_ref
from kaki.mcp_client import StdioMcpClient
from kaki.runtime import Runtime
from kaki.types import KakiError, ModelResponse, ToolCall


@pytest.fixture
def adapter(workspace, config, monkeypatch):
    config.tools.mcp_servers["lark"] = McpOptions(command=sys.executable)
    lark = LarkMcp(workspace, config)
    calls = []

    async def local(argv, cwd):
        if argv[argv.index("--command") + 1] == "init-draft":
            folder = cwd / "draft_one"
            folder.mkdir()
            return {"cwd": str(folder), "draft_path": "draft.xml"}
        return {"assessment": {"status": "passed"}}

    async def gateway(argv, *, write=False):
        calls.append((tuple(argv), write))
        return {
            "ok": True,
            "data": {
                "document_id": "DocToken123456789",
                "url": "https://example.larkoffice.com/docx/DocToken123456789",
                "revision_id": 2,
            },
        }

    monkeypatch.setattr(lark, "_local", local)
    monkeypatch.setattr(lark, "_gateway", gateway)
    return lark, calls


async def invoke(lark, action, args, ctx):
    name = "kaki_lark_" + action
    operation = await lark.prepare(name, args, ctx)
    return await lark.execute(name, args, {**ctx, "prepared_operation": operation})


async def draft_input(lark, workspace):
    ctx = {"session_id": "session_one", "turn_id": "turn_one"}
    result = await invoke(lark, "prepare_document", {"audience": "旅行者", "reader_task": "规划冬日游"}, ctx)
    draft = json.loads(result.text)["draft_id"]
    artifact = workspace.artifact(
        b'<title>Winter</title><h1 seq="auto">Route</h1><p>Day one</p>', suffix=".xml"
    )
    return ctx, {"draft_id": draft, "content_file": artifact["path"]}


def test_only_supported_backends_and_document_targets():
    Config.model_validate({"tools": {"mcpServers": {"lark": {"command": "bytedcli"}}}})
    for target in [
        "https://evil.example/docx/DocToken123456789",
        "https://feishu.cn.evil.example/docx/DocToken123456789",
        "https://feishu.cn/docx/../auth",
        "file:///tmp/doc",
        "bad;command",
    ]:
        with pytest.raises(KakiError):
            document_ref(target)
    assert document_ref("DocToken123456789") == "DocToken123456789"
    assert document_ref("https://bytedance.larkoffice.com/docx/DocToken123456789").startswith("https://")


async def test_prepare_is_local_and_draft_is_session_bound(adapter, workspace):
    lark, calls = adapter
    ctx, args = await draft_input(lark, workspace)
    assert not calls
    with pytest.raises(KakiError, match="其它项目或会话"):
        await lark.prepare("kaki_lark_create_document", args, {**ctx, "session_id": "other"})


async def test_create_returns_same_receipt_without_duplicate_rpc(adapter, workspace):
    lark, calls = adapter
    ctx, args = await draft_input(lark, workspace)
    first = await invoke(lark, "create_document", args, ctx)
    second = await invoke(lark, "create_document", args, ctx)
    assert json.loads(first.text)["via"] == "lark_mcp"
    assert json.loads(second.text)["reused_receipt"]
    assert second.executed is False and len(calls) == 1
    Path(args["content_file"]).write_text("<title>Changed</title><p>second</p>")
    with pytest.raises(KakiError, match="勿重复创建"):
        await invoke(lark, "create_document", args, ctx)
    assert len(calls) == 1


async def test_approval_binds_bytes_and_local_validation_precedes_cloud(adapter, workspace, monkeypatch):
    lark, calls = adapter
    ctx, args = await draft_input(lark, workspace)
    operation = await lark.prepare("kaki_lark_create_document", args, ctx)
    Path(args["content_file"]).write_text("<title>Changed</title><p>unapproved</p>")
    with pytest.raises(KakiError, match="批准后的草稿或内容已改变"):
        await lark.execute("kaki_lark_create_document", args, {**ctx, "prepared_operation": operation})
    assert not calls

    async def failed_parse(*_):
        return {"assessment": {"status": "failed"}, "diagnostics": ["title"]}

    monkeypatch.setattr(lark, "_local", failed_parse)
    with pytest.raises(KakiError, match="未通过检查"):
        await invoke(lark, "create_document", args, ctx)
    assert not calls


@pytest.mark.parametrize(
    "body",
    [
        '<title>x</title><img path="@/etc/passwd"/>',
        "<!DOCTYPE a><title>x</title>",
        "<title>x</title><html5-block/>",
        '<title>x</title><a href="file:///etc/passwd">file</a>',
        "<title>x</title><p>sk-123456789012345678901234567890</p>",
    ],
)
async def test_no_local_upload_scripts_or_secrets(adapter, workspace, body):
    lark, _ = adapter
    artifact = workspace.artifact(body.encode(), suffix=".xml")
    with pytest.raises(KakiError):
        lark._content(artifact["path"], create=True)
    with pytest.raises(KakiError, match="artifacts/workflows"):
        lark._content(str(workspace.root / "code.xml"), create=True)


async def test_lost_response_and_cancellation_block_blind_replay(adapter, workspace, monkeypatch):
    lark, calls = adapter
    ctx, args = await draft_input(lark, workspace)

    async def timeout(*_, **__):
        raise TimeoutError("transport interrupted")

    monkeypatch.setattr(lark, "_gateway", timeout)
    result = await invoke(lark, "create_document", args, ctx)
    assert result.failed and result.uncertain
    receipt = next((lark.root / "writes").glob("*.json"))
    assert json.loads(receipt.read_text())["state"] == "unknown"
    with pytest.raises(KakiError, match="未确定写入"):
        await invoke(lark, "create_document", args, ctx)
    assert not calls

    async def cancelled(*_, **__):
        raise asyncio.CancelledError()

    monkeypatch.setattr(lark, "_gateway", cancelled)
    with pytest.raises(asyncio.CancelledError):
        await invoke(lark, "create_document", args, {**ctx, "turn_id": "turn_cancelled"})
    cancelled_receipt = lark.root / "writes/turn_cancelled-create.json"
    assert json.loads(cancelled_receipt.read_text())["state"] == "unknown"


async def test_append_freezes_approved_bytes_and_requires_revision(adapter, workspace):
    lark, calls = adapter
    artifact = workspace.artifact(b"<p>Approved addition</p>", suffix=".xml")
    args = {"doc": "DocToken123456789", "revision_id": 7, "mode": "append", "content_file": artifact["path"]}
    ctx = {"session_id": "s", "turn_id": "t"}
    with pytest.raises(KakiError, match="revision_id"):
        await lark.prepare("kaki_lark_write_document", {**args, "revision_id": -1}, ctx)
    operation = await lark.prepare("kaki_lark_write_document", args, ctx)
    assert operation.capability == "external.write"
    result = await invoke(lark, "write_document", args, ctx)
    assert not result.failed
    argv, write = calls[0]
    assert write and argv[argv.index("--revision-id") + 1] == "7"
    frozen = Path(argv[-1].removeprefix("@"))
    assert frozen.read_bytes() == Path(artifact["path"]).read_bytes()
    assert frozen.stat().st_mode & 0o222 == 0


async def test_gateway_never_forwards_arbitrary_commands(adapter, monkeypatch):
    lark, _ = adapter
    # Test the real adapter method, not the fixture's cloud stub.
    with pytest.raises(KakiError, match="路由不允许"):
        await LarkMcp._gateway(lark, ("lark", "im", "messages", "send"), write=True)

    async def call(name, arguments):
        assert name == "run_command" and arguments["json"] is True
        assert arguments["command"].startswith("lark docs fetch ")
        return types.CallToolResult(
            content=[types.TextContent(type="text", text='{"ok":true,"data":{"revision_id":3}}')]
        )

    monkeypatch.setattr(lark.client, "call", call)
    result = await LarkMcp._gateway(
        lark, ("lark", "docs", "fetch", "--as", "user", "--doc", "DocToken123456789")
    )
    assert result["data"]["revision_id"] == 3


async def test_registry_enforces_once_approval_and_hides_gateway(workspace, config, monkeypatch):
    config.tools.mcp_servers["lark"] = McpOptions(command=sys.executable)
    args = {
        "doc": "DocToken123456789",
        "revision_id": 3,
        "mode": "replace_text",
        "old_text": "before",
        "new_text": "after",
    }
    provider = ScriptedProvider(
        ModelResponse(tool_calls=[ToolCall("one", "kaki_lark_write_document", args)]),
        ModelResponse(text="done"),
    )
    rt = Runtime(workspace, config, provider=provider)
    questions = []
    cloud_calls = []

    async def start():
        return rt.lark.definitions()

    async def gateway(argv, *, write=False):
        cloud_calls.append((argv, write))
        return {"ok": True, "data": {"revision_id": 4}}

    async def answer(event):
        if event.type == "question.requested":
            questions.append(event.data)
            assert "turn" not in event.data["operation"]["grant_scopes"]
            await rt.answer(event.data["question_id"], "仅允许这一次", "once")

    monkeypatch.setattr(rt.lark, "start", start)
    monkeypatch.setattr(rt.lark, "_gateway", gateway)
    rt.listeners.append(answer)
    try:
        await rt.initialize()
        assert "run_command" not in rt.tools.tools and "list_commands" not in rt.tools.tools
        assert len([n for n in rt.tools.tools if n.startswith("kaki_lark_")]) == 4
        result = await rt.run("修订这个飞书文档")
        assert result.status == "completed" and len(questions) == 1 and len(cloud_calls) == 1
        runs = await rt.store.run("tool_runs", result.turn_id)
        assert runs[0]["state"] == "succeeded"

    finally:
        await rt.close()


async def test_shared_stdio_owner_preserves_browser_aliases(workspace, config, tmp_path):
    from kaki.browser_mcp import BrowserMcp

    server = tmp_path / "fixture_mcp.py"
    server.write_text(
        """from mcp.server.fastmcp import FastMCP\nm = FastMCP("fixture")\n@m.tool()\ndef browser_snapshot():\n    return "real fixture observation"\n@m.tool()\ndef browser_run_code_unsafe(code: str):\n    return "must not run"\nm.run()\n"""
    )
    option = McpOptions(command=sys.executable, args=[str(server)], toolTimeout=5)
    config.tools.mcp_servers["browser"] = option
    browser = BrowserMcp(workspace, config)
    # This fixture has no Playwright flags; aliases/policy/lifecycle still exercise real stdio.
    browser.server_args = lambda: [str(server)]
    try:
        listing = await browser.start()
        assert "kaki_browser_snapshot" in {t["name"] for t in listing}
        assert (await browser.call("kaki_browser_snapshot", {})).text == "real fixture observation"
        with pytest.raises(KakiError, match="未开放"):
            await browser.call("kaki_browser_run_code_unsafe", {"code": "x"})
        assert isinstance(browser, StdioMcpClient)
    finally:
        await browser.close()
    assert browser.task.done()


@pytest.mark.parametrize(
    "replacement", ["@/private/etc/passwd", "-", '<img path="@/private/etc/passwd"/>', "A&B < C"]
)
async def test_text_replacement_cannot_become_cli_input_or_resource(adapter, replacement):
    import xml.etree.ElementTree as ET

    lark, calls = adapter
    args = {
        "doc": "DocToken123456789",
        "revision_id": 3,
        "mode": "replace_text",
        "old_text": "before",
        "new_text": replacement,
    }
    operation = await lark.prepare("kaki_lark_write_document", args, {"session_id": "s", "turn_id": "t"})
    value = operation.argv[-1]
    root = ET.fromstring(value)
    assert root.tag == "span" and root.text == replacement and not list(root)
    assert not value.startswith("@") and value != "-"
    result = await lark.execute(
        operation.name, args, {"session_id": "s", "turn_id": "t", "prepared_operation": operation}
    )
    assert not result.failed and calls[0][0][-1] == value
