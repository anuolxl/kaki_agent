"""One owner task per stdio MCP session; model-facing policy lives in adapters."""

from __future__ import annotations

import asyncio
import contextlib
from datetime import timedelta

from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client

from kaki import __version__
from kaki.config import safe_error
from kaki.types import KakiError


class StdioMcpClient:
    def __init__(self, workspace, option, *, label, log_name, cwd=None):
        self.workspace, self.option = workspace, option
        self.label, self.log_name = label, log_name
        self.cwd = cwd or workspace.root
        self.queue = asyncio.Queue()
        self.task = None
        self.ready = None
        self._tools = []
        self.error = None

    @property
    def enabled(self):
        return self.option is not None

    @property
    def tools(self):
        return self._tools

    def server_args(self):
        return list(self.option.args)

    async def start(self):
        if not self.enabled:
            return []
        if self.task is None:
            self.ready = asyncio.get_running_loop().create_future()
            self.task = asyncio.create_task(self._serve(), name="kaki-" + self.label + "-mcp")
        return await asyncio.wait_for(asyncio.shield(self.ready), 90)

    async def _serve(self):
        opt = self.option
        server = StdioServerParameters(
            command=opt.command, args=self.server_args(), env=opt.env or None, cwd=self.cwd
        )

        async def roots(_):
            return types.ListRootsResult(
                roots=[types.Root(uri=self.workspace.root.as_uri(), name=self.workspace.root.name)]
            )

        log = (self.workspace.runtime_state / self.log_name).open("a")
        try:
            # INVARIANT: enter and exit anyio/MCP contexts in this same owner task.
            async with stdio_client(server, errlog=log) as (read, write):
                async with ClientSession(
                    read,
                    write,
                    read_timeout_seconds=timedelta(seconds=opt.tool_timeout),
                    list_roots_callback=roots,
                    client_info=types.Implementation(name="kaki-agent", version=__version__),
                ) as session:
                    await session.initialize()
                    listing = await session.list_tools()
                    self._tools = [
                        {
                            "name": t.name,
                            "description": t.description or t.name,
                            "parameters": t.inputSchema or {"type": "object", "properties": {}},
                        }
                        for t in listing.tools
                    ]
                    self.ready.set_result(self._tools)
                    while True:
                        item = await self.queue.get()
                        if item is None:
                            break
                        name, arguments, future = item
                        if future.cancelled():
                            continue
                        operation = asyncio.create_task(session.call_tool(name, arguments=arguments))
                        future.add_done_callback(
                            lambda f, op=operation: op.cancel() if f.cancelled() and not op.done() else None
                        )
                        try:
                            result = await asyncio.wait_for(operation, opt.tool_timeout)
                            if not future.done():
                                future.set_result(result)
                        except asyncio.CancelledError:
                            if asyncio.current_task().cancelling():
                                raise
                            if not future.done():
                                future.set_exception(KakiError(self.label + " MCP调用被取消，需核对现场"))
                        except Exception as exc:
                            if not future.done():
                                future.set_exception(
                                    KakiError(self.label + " MCP传输失败：" + safe_error(exc))
                                )
        except BaseException as exc:
            self.error = safe_error(exc)
            if not self.ready.done():
                self.ready.set_exception(KakiError(self.label + " MCP启动失败：" + self.error))
            while not self.queue.empty():
                item = self.queue.get_nowait()
                if item is not None and not item[2].done():
                    item[2].set_exception(KakiError(self.label + " MCP已退出"))
            if isinstance(exc, asyncio.CancelledError):
                raise
        finally:
            log.close()

    async def call(self, name, arguments):
        await self.start()
        if not self.task or self.task.done():
            raise KakiError(self.label + " MCP不可用；请重新启动Kaki")
        if name not in {t["name"] for t in self._tools}:
            raise KakiError("未注册的MCP工具")
        future = asyncio.get_running_loop().create_future()
        await self.queue.put((name, arguments, future))
        return await future

    async def close(self):
        if self.task and not self.task.done():
            await self.queue.put(None)
            try:
                await asyncio.wait_for(asyncio.shield(self.task), 8)
            except (TimeoutError, asyncio.CancelledError):
                self.task.cancel()
                with contextlib.suppress(BaseException):
                    await self.task
        if self.task:
            with contextlib.suppress(BaseException):
                self.task.result()
