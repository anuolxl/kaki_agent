"""Playwright-specific profile, aliases and hard denials over the shared MCP owner."""

from __future__ import annotations

import asyncio
import base64
import json

from mcp import types

from kaki.config import safe_error
from kaki.mcp_client import StdioMcpClient
from kaki.permissions import is_blocked_browser_tool
from kaki.types import KakiError, ToolResult

PLAYWRIGHT_VERSION = "0.0.85"


class BrowserMcp(StdioMcpClient):
    def __init__(self, workspace, config):
        self.config = config
        super().__init__(
            workspace, config.tools.mcp_servers.get("browser"), label="browser", log_name="browser-mcp.log"
        )

    @property
    def tools(self):
        return [
            {**t, "name": "kaki_browser_" + t["name"].removeprefix("browser_"), "original": t["name"]}
            for t in self._tools
        ]

    def server_args(self):
        args = list(
            self.option.args or ["-y", f"@playwright/mcp@{PLAYWRIGHT_VERSION}", "--browser", "chrome"]
        )
        if self.workspace.execution_session:
            # 即便项目配置了固定profile，也不能让两个会话共用浏览器可变状态。
            isolated, index = [], 0
            while index < len(args):
                if args[index] in {"--user-data-dir", "--output-dir"}:
                    index += 2
                elif args[index].startswith(("--user-data-dir=", "--output-dir=")):
                    index += 1
                else:
                    isolated.append(args[index])
                    index += 1
            args = isolated
        if "--isolated" not in args and not any(x.startswith("--user-data-dir") for x in args):
            args += ["--user-data-dir", str(self.workspace.runtime_state / "browser-profile")]
        if not any(x.startswith("--output-dir") for x in args):
            args += ["--output-dir", str(self.workspace.runtime_state / "browser-output")]
        return args

    async def start(self):
        await super().start()
        return self.tools

    async def call(self, name, arguments):
        if is_blocked_browser_tool(name):
            raise KakiError("浏览器任意代码执行、安装和本地文件上传未开放")
        await self.start()
        original = next((t["original"] for t in self.tools if t["name"] == name), None)
        if not original:
            raise KakiError("未注册的浏览器工具")
        if "files" in arguments and isinstance(arguments["files"], list):
            arguments = {**arguments, "files": [str(self.workspace.path(p)) for p in arguments["files"]]}
        try:
            result = await super().call(original, arguments)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            return ToolResult("浏览器MCP执行失败：" + safe_error(exc), failed=True)
        text, artifacts, parts = [], [], []
        for block in result.content:
            if isinstance(block, types.TextContent):
                text.append(block.text)
            elif isinstance(block, types.ImageContent):
                raw = base64.b64decode(block.data, validate=True)
                suffix = ".png" if block.mimeType == "image/png" else ".jpg"
                artifact = self.workspace.artifact(raw, media_type=block.mimeType, suffix=suffix)
                artifacts.append(artifact)
                parts.append(
                    {
                        "type": "input_image",
                        "artifact_id": artifact["artifact_id"],
                        "media_type": block.mimeType,
                    }
                )
                text.append("[image artifact: " + artifact["artifact_id"] + "]")
            else:
                text.append(block.model_dump_json())
        if getattr(result, "structuredContent", None):
            text.append(json.dumps(result.structuredContent, ensure_ascii=False))
        return ToolResult(
            "\n".join(text) or "(no output)", failed=bool(result.isError), artifacts=artifacts, parts=parts
        )
