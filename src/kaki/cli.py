"""Stable installed entry: the target project never resolves Kaki's dependencies."""

from __future__ import annotations

import asyncio
import importlib.metadata
import json
import shutil
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from kaki import __version__
from kaki.config import Config, config_path, load_config, normalize, safe_error, save_config
from kaki.runtime import Runtime
from kaki.types import KakiError, Message
from kaki.workspace import Workspace

app = typer.Typer(
    invoke_without_command=True,
    no_args_is_help=False,
    help="Kaki 本机编码Agent：默认打开会话App；tui保留终端界面。",
)
console = Console()


@app.callback()
def entry(
    ctx: typer.Context,
    cwd: Path | None = typer.Option(None, "--cwd", "-C", help="目标单Git仓库，默认当前目录"),
    config: Path | None = typer.Option(None, "--config", help="配置文件，默认~/.kaki/config.json"),
    resume: str | None = typer.Option(None, "--resume", help="恢复会话ID或last，不自动重放未知操作"),
    model: str | None = typer.Option(None, "--model"),
    version: bool = typer.Option(False, "--version", is_eager=True),
):
    # 进程入口：Typer 先汇总全局 cwd/config/resume/model 参数；未指定子命令时进入桌面启动链。
    if version:
        console.print("Kaki Agent " + __version__)
        raise typer.Exit()
    ctx.obj = {"cwd": cwd, "config": config, "resume": resume, "model": model}
    if ctx.invoked_subcommand is not None:
        return
    from kaki.desktop import launch

    raise typer.Exit(launch(cwd, config, resume, model))


@app.command("app")
def desktop_app(
    ctx: typer.Context,
    cwd: Path | None = typer.Option(None, "--cwd", "-C"),
    browser: bool = typer.Option(False, "--browser", help="使用浏览器窗口"),
    no_open: bool = typer.Option(False, "--no-open", help="仅启动本机服务"),
    port: int = typer.Option(0, "--port", min=0, max=65535),
):
    # App 子命令只负责参数转交；实例复用、窗口线程和资源关闭统一由 desktop.launch 管理。
    from kaki.desktop import launch

    raise typer.Exit(
        launch(
            cwd or ctx.obj["cwd"],
            ctx.obj["config"],
            ctx.obj["resume"],
            ctx.obj["model"],
            browser=browser,
            no_open=no_open,
            port=port,
        )
    )


@app.command("tui")
def terminal_ui(ctx: typer.Context):
    # TUI 分叉点：解析同一份配置与工作区，创建 Runtime 并交给 Textual；内核仍复用主循环。
    """终端界面：Ctrl+C退出整个进程，停止按钮仅停止本轮任务。"""
    options = load_config(ctx.obj["config"], model=ctx.obj["model"])
    options.validate_credentials()
    workspace = Workspace.resolve(ctx.obj["cwd"], options)
    from kaki.tui import KakiApp

    ui = KakiApp(Runtime(workspace, options), resume=ctx.obj["resume"])
    ui.run()
    raise typer.Exit(ui.return_code)


@app.command()
def setup(
    ctx: typer.Context,
    import_config: Path | None = typer.Option(
        None, "--import-config", help="从已有兼容配置安全复制OpenAI字段"
    ),
    browser: bool = typer.Option(True, "--browser/--no-browser"),
    lark: bool | None = typer.Option(
        None, "--lark/--no-lark", help="接入现有bytedcli飞书MCP；省略保留原设置"
    ),
):
    # 把兼容配置转换为 Kaki 本机配置；密钥只写私密文件，不能借配置诊断回显。
    target = config_path(ctx.obj["config"])
    options = load_config(target) if target.exists() else Config()
    data = options.model_dump(mode="json")
    data["providers"]["openai"]["api_key"] = options.providers.openai.api_key.get_secret_value()
    if import_config:
        raw = normalize(json.loads(import_config.expanduser().read_text()))
        source = raw.get("providers", {}).get("openai", {})
        data["providers"]["openai"] = {
            k: v for k, v in source.items() if k in {"api_base", "api_key", "extra_headers", "models"}
        }
        prior = raw.get("agents", {}).get("defaults", {})
        for k in ["model", "max_tokens", "context_window_tokens", "max_tool_iterations", "temperature"]:
            if k in prior:
                data["agents"]["defaults"][k] = prior[k]
    if not data["providers"]["openai"].get("api_key"):
        data["providers"]["openai"]["api_key"] = typer.prompt(
            "Right Code API Key（只写入本机配置）", hide_input=True
        )
    data["agents"]["defaults"]["provider"] = "openai"
    data["memory"]["backend"] = "local"
    if browser:
        data["tools"]["mcp_servers"]["browser"] = {
            "type": "stdio",
            "command": "npx",
            "args": ["-y", "@playwright/mcp@0.0.85", "--browser", "chrome"],
            "tool_timeout": 45,
        }
    else:
        data["tools"]["mcp_servers"].pop("browser", None)
    if lark is True:
        command = shutil.which("bytedcli")
        if not command or not shutil.which("lark-cli"):
            raise KakiError("先安装bytedcli/lark-cli并按其官方流程完成用户登录；Kaki不复制飞书凭据")
        data["tools"]["mcp_servers"]["lark"] = {
            "type": "stdio",
            "command": command,
            "args": ["--no-auto-upgrade", "mcp", "--allow-domains", "lark", "--load-mode", "lazy"],
            "tool_timeout": 180,
        }
    elif lark is False:
        data["tools"]["mcp_servers"].pop("lark", None)
    options = Config.model_validate(data)
    path = save_config(options, target)
    console.print(f"[green]已保存[/green] {path}（权限0600；API Key不显示）")
    console.print(
        f"model={options.agents.defaults.model} · base={options.providers.openai.api_base} · browser={browser} · lark={'lark' in options.tools.mcp_servers}"
    )


def environment_report(options: Config, workspace: Workspace, chosen_config: Path | None = None) -> dict:
    # 只读取环境可用性，报告与具体 provider 请求成功是两种证据。
    packages = {
        p: importlib.metadata.version(p) for p in ["kaki-agent", "openai", "textual", "mcp", "tiktoken"]
    }
    binaries = {p: shutil.which(p) for p in ["git", "rg", "node", "npx", "bytedcli", "lark-cli"]}
    return {
        "version": __version__,
        "workspace": str(workspace.root),
        "state": str(workspace.state),
        "config": str(config_path(chosen_config)),
        "model": options.agents.defaults.model,
        "api_base": options.providers.openai.api_base,
        "api_key_configured": bool(options.providers.openai.api_key.get_secret_value()),
        "context_window_cap": options.agents.defaults.context_window_tokens,
        "binaries": binaries,
        "packages": packages,
        "protocol": "responses",
        "browser_configured": "browser" in options.tools.mcp_servers,
        "lark_configured": "lark" in options.tools.mcp_servers,
        "mcp_servers": sorted(options.tools.mcp_servers),
    }


@app.command()
def doctor(
    ctx: typer.Context,
    probe: bool = typer.Option(False, "--probe", help="发起真实模型原生工具调用与回传"),
    browser: bool = typer.Option(False, "--browser", help="验证浏览器MCP及about:blank导航"),
    report: Path | None = typer.Option(None, "--report", help="保存不含密钥的验证JSON"),
):
    # 显式诊断命令：按选项检查配置、模型或浏览器；启动 UI 本身不会自动调用这个诊断流程。
    options = load_config(ctx.obj["config"], model=ctx.obj["model"])
    workspace = Workspace.resolve(ctx.obj["cwd"], options)
    result = environment_report(options, workspace, ctx.obj["config"])

    async def verify():
        from kaki.provider import RightCodeProvider

        if probe:
            provider = RightCodeProvider(options)
            try:
                tools = [
                    {
                        "type": "function",
                        "name": "kaki_probe",
                        "description": "Return the verification marker.",
                        "parameters": {
                            "type": "object",
                            "properties": {"value": {"type": "string"}},
                            "required": ["value"],
                            "additionalProperties": False,
                        },
                        "strict": False,
                    }
                ]
                messages = [
                    Message(
                        "system",
                        "You are Kaki. Call kaki_probe with value KAKI_READY. After the tool result, return only its text.",
                    ),
                    Message("user", "Verify Kaki tools."),
                ]
                first = await provider.complete(
                    messages, tools, max_tokens=2048, tool_choice={"type": "function", "name": "kaki_probe"}
                )
                if not first.tool_calls:
                    raise KakiError("模型没有返回预期原生工具调用")
                messages.append(
                    Message(
                        "assistant",
                        first.text,
                        tool_calls=[
                            {"id": c.id, "name": c.name, "arguments": c.arguments} for c in first.tool_calls
                        ],
                        native_items=first.native_items,
                    )
                )
                for call in first.tool_calls:
                    messages.append(Message("tool", "KAKI_READY", tool_call_id=call.id))
                second = await provider.complete(messages, tools, max_tokens=2048)
                if "KAKI_READY" not in second.text:
                    raise KakiError("工具结果回传验证失败")
                result["probe"] = {
                    "ok": True,
                    "tool_round_trip": True,
                    "response": second.text,
                    "usage": [first.usage, second.usage],
                }
            finally:
                await provider.close()
        if browser:
            from kaki.browser_mcp import BrowserMcp

            client = BrowserMcp(workspace, options)
            try:
                tools = await client.start()
                navigation = await client.call("kaki_browser_navigate", {"url": "about:blank"})
                if navigation.failed:
                    raise KakiError(navigation.text)
                result["browser"] = {"ok": True, "tools": len(tools), "navigation": navigation.text[:500]}
            finally:
                await client.close()

    asyncio.run(verify())
    required = (
        ["git", "rg"]
        + (["node", "npx"] if "browser" in options.tools.mcp_servers else [])
        + (["bytedcli", "lark-cli"] if "lark" in options.tools.mcp_servers else [])
    )
    result["ok"] = all(result["binaries"][x] for x in required) and result["api_key_configured"]
    if report:
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(json.dumps(result, ensure_ascii=False, indent=2))
    console.print_json(data=result)
    if not result["ok"]:
        raise typer.Exit(1)


@app.command("run")
def run_once(
    ctx: typer.Context,
    message: str = typer.Option(..., "--message", "-m"),
    json_output: bool = typer.Option(False, "--json"),
):
    # 无界面的单轮入口；无法回答授权/澄清时返回中断结果，不能永久等待交互 Future。
    """Headless automation uses exactly the same Runtime as TUI."""
    options = load_config(ctx.obj["config"], model=ctx.obj["model"])
    workspace = Workspace.resolve(ctx.obj["cwd"], options)

    async def go():
        rt = Runtime(workspace, options, interactive=False)

        async def event(e):
            if json_output:
                console.print_json(data={"type": e.type, "turn_id": e.turn_id, "data": e.data})
            elif e.type == "model.delta":
                console.print(e.data["text"], end="", markup=False, highlight=False)
            elif e.type == "tool.started":
                console.print("\n[dim]工具 " + e.data["name"] + "[/dim]")
            elif e.type == "question.requested":
                console.print(e.data["question"], markup=False)

        rt.listeners.append(event)
        try:
            await rt.initialize(ctx.obj["resume"])
            result = await rt.run(message)
            if not json_output:
                console.print(
                    f"\n\n状态={result.status} 原因={result.stop_reason} Token={result.usage.get('total_tokens', 0)} 会话={rt.session_id}"
                )
            return result.status
        finally:
            await rt.close()

    status = asyncio.run(go())
    if status != "completed":
        raise typer.Exit(1 if status == "failed" else 2)


@app.command()
def sessions(ctx: typer.Context):
    # 通过同一 Store 查询或管理会话；会话列表不是另一个常驻 Agent 服务。
    options = load_config(ctx.obj["config"])
    ws = Workspace.resolve(ctx.obj["cwd"], options)
    from kaki.store import Store

    async def read():
        store = Store(ws.state / "kaki.sqlite3", ws.id)
        await store.open()
        try:
            return await store.run("sessions")
        finally:
            await store.close()

    table = Table("Session", "标题", "更新时间")
    for s in asyncio.run(read()):
        table.add_row(s["id"], s["title"], s["updated"])
    console.print(table)


@app.command("skills")
def list_skills(ctx: typer.Context):
    # 这里只展示安装元数据；实际工具依赖、脚本 hash 与执行权限仍由 Runtime 检查。
    """List installed local Skill metadata; live prerequisite checks use kaki_capabilities."""
    from kaki.context.knowledge import Skills

    options = load_config(ctx.obj["config"], model=ctx.obj["model"])
    workspace = Workspace.resolve(ctx.obj["cwd"], options)
    rows, failures = Skills(workspace, options).catalog()
    console.print_json(
        data={
            "workspace": str(workspace.root),
            "installed_skills": [
                {
                    k: r[k]
                    for k in ("id", "path", "description", "hash", "required_tools", "required_commands")
                }
                for r in rows
            ],
            "failures": failures,
            "readiness": "metadata only; runtime checks use kaki_capabilities",
        }
    )


def main():
    # 统一 CLI 错误边界：把可公开错误转换为退出码，避免把原始认证异常打印给终端。
    try:
        app()
    except (KakiError, ValueError, OSError) as exc:
        console.print("[red]Kaki: " + safe_error(exc) + "[/red]", markup=True)
        raise SystemExit(1) from None
