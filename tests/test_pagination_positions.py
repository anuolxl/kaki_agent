import json

from conftest import ScriptedProvider

from kaki.runtime import Runtime
from kaki.types import ModelResponse, ToolCall


async def test_artifact_pagination_reaches_unicode_text_beyond_ten_thousand(workspace, config):
    rt = Runtime(workspace, config, provider=ScriptedProvider())
    text = "甲🙂" * 7000 + "TAIL"
    artifact = workspace.artifact(text.encode(), suffix=".txt")
    try:
        await rt.initialize(connect_browser=False)
        result = await rt.tools.execute(
            ToolCall(
                "read",
                "kaki_artifact_read",
                {"artifact_id": artifact["artifact_id"], "offset": 10800, "limit": 200},
            ),
            {},
        )
        assert not result.failed and not result.artifacts
        page = json.loads(result.text)
        assert page["text"] == text[10800:11000] and page["next_offset"] == 11000
        eof = await rt.tools.execute(
            ToolCall(
                "eof",
                "kaki_artifact_read",
                {"artifact_id": artifact["artifact_id"], "offset": len(text), "limit": 200},
            ),
            {},
        )
        assert json.loads(eof.text)["text"] == "" and json.loads(eof.text)["next_offset"] is None
        for args in [{"offset": -1, "limit": 200}, {"offset": 10800, "limit": 16001}]:
            refused = await rt.tools.execute(
                ToolCall("bad", "kaki_artifact_read", {"artifact_id": artifact["artifact_id"], **args}), {}
            )
            assert refused.failed and not refused.executed
    finally:
        await rt.close()


async def test_archive_pagination_reaches_exact_original_source_beyond_ten_thousand(workspace, config):
    rt = Runtime(workspace, config, provider=ScriptedProvider(ModelResponse(text="saved")))
    try:
        await rt.initialize(connect_browser=False)
        await rt.run("甲" * 13000 + "archive tail")
        messages = await rt.store.run("messages", rt.session_id)
        ref = await rt.context.archive.save(rt.session_id, messages, [messages[0].id], "test exact retrieval")
        payload, _ = await rt.context.archive.load(rt.session_id, ref)
        expected = json.dumps(payload, ensure_ascii=False, indent=2)
        result = await rt.tools.execute(
            ToolCall("read", "kaki_archive_read", {"archive_ref": ref, "offset": 10800, "limit": 200}),
            {"session_id": rt.session_id},
        )
        assert not result.failed
        page = json.loads(result.text)
        assert page["text"] == expected[10800:11000] and page["next_offset"] == 11000
    finally:
        await rt.close()


async def test_file_pagination_reaches_lines_beyond_ten_thousand(workspace, config):
    lines = [f"line-{i}" for i in range(11010)]
    (workspace.root / "long.txt").write_text("\n".join(lines))
    rt = Runtime(workspace, config, provider=ScriptedProvider())
    try:
        await rt.initialize(connect_browser=False)
        result = await rt.tools.execute(
            ToolCall("read", "kaki_read_file", {"path": "long.txt", "offset": 10800, "limit": 2}), {}
        )
        assert not result.failed
        page = json.loads(result.text)
        assert page["text"] == "10800: line-10799\n10801: line-10800" and page["next_offset"] == 10802
    finally:
        await rt.close()
