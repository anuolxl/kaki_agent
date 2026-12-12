# Kaki v0.7 当前架构

Kaki是Python本机App/TUI/CLI，使用Right Code的Responses兼容接口。App仍为一个进程：Cocoa主线程承载原生窗口，后台asyncio循环承载任务；HTTP/WS只在127.0.0.1连接界面。SQLite为项目内嵌数据库，每个Runtime有自己的连接worker。安装与使用见[操作指南](app-guide.md)。

v0.7.1的macOS包装层增加`macos_app.py`和薄原生入口`kaki_launcher.m`：Kaki的Mach-O入口在同一进程中加载现有Python环境，使Dock/Finder识别为Kaki；Agent内核仍为Python。图标统一为[黑白灰褐布偶猫](branding.md)，安装派生数据和生命周期见[App契约](module-spec/app.md#v071-macos身份与布偶猫图标)。浏览器、无窗口和TUI不经过原生包装层。

v0.7把可变执行资源下沉到Session：同一源工作区的不同会话可以同时运行，每个会话拥有独立worktree、Runtime、上下文、模型/工具循环、权限、浏览器、快照和停止控制。同一会话仍只运行一个Turn。v0.6.6的会话级完全授权默认值保持，用户明确限制仍生效。

```mermaid
flowchart TD
    Window[App窗口 / TUI / CLI] -->|C：提交、回答、取消| App[AppController / Runtime入口]
    App -->|C：workspace+session定位| RA[Runtime A]
    App -->|C：workspace+session定位| RB[Runtime B]
    RA -->|C：准备并绑定| WA[会话worktree A]
    RB -->|C：准备并绑定| WB[会话worktree B]
    RA -->|C：独立调用，最多3次| IA[意图识别LLM]
    RA -->|C：独立调用，最多3次| QA[Query改写LLM]
    IA -->|D：Intent| RC[RequestContext]
    QA -->|D：QueryPlan| RC
    RC -->|D：原文+派生线索+来源| Loop[ContextEngine / AgentLoop]
    Loop -->|C：预算内请求| Model[RightCodeProvider / SSE]
    Model -->|D：完整响应、ToolCall、usage| Loop
    Loop -->|C：预检、授权、执行| Tools[Tools / 命名命令 / MCP]
    Tools -->|D：结果与附件| Loop
    Tools -->|D：文件修改、测试| WA
    RA -->|D：Session/Turn事实| Store[项目SQLite WAL]
    RB -->|D：另一会话事实| Store
    RA -->|D：带session_id事件| Window
    RB -->|D：带session_id事件| Window
```

| 领域 | 所有者与源码 | 关键边界 |
|---|---|---|
| 交互与导航 | desktop、app_server、app_controller、ui、tui | 视图是投影，断线不能当任务结束 |
| 项目/会话执行 | Workspace、SessionWorkspaces、Runtime、Engine | 项目身份固定，文件根/租约按Session隔离 |
| 理解与检索 | UnderstandingService、RequestContext | 意图/改写独立请求和次数预算；不替代原文或授权 |
| 主控制循环 | AgentLoop、ContextEngine | 保存完整模型计划后才执行；有限退出、闭合、预算和压缩 |
| 协议与前缀 | RightCodeProvider、PrefixGuard | SDK无隐藏重试；按调用类型/作用域保护稳定头和追加关系 |
| 能力与人类交互 | ToolRegistry、PermissionService、DecisionService | 可调用、可授权、已执行分别判定，问题与Session/Turn绑定 |
| 事实与恢复 | Store、Archive、Memory、Checkpoint | 原始事实保留；快照是文件恢复，不能撤回网络副作用 |

意图与改写共享可继承的配置默认值，但不共享计数器。两者都触发LLM时并行，各自最多3次（首调+最多2次重试）；某一组件失败只回退自己。Provider每次只尝试一次，SDK重试关闭，避免3×3隐藏放大。记账类型分别为understanding.intent与understanding.rewrite。主loop预算独立。

稳定身份、执行策略与完整工具Schema仍为固定前缀；目录、权限选择、检索背景、理解结果和重试反馈在动态部分。完整历史、工作窗口和记忆仍是不同职责；新并发模型不降低窗口与配对校验。

[会话隔离契约](module-spec/session-isolation.md)详细列出初始化、恢复、故障补偿与数据结构；[理解契约](module-spec/understanding.md)列出独立配额；[核心契约](module-spec/core.md)和[App契约](module-spec/app.md)是字段/API权威入口。旧版逐函数读本固定在其版本，不作为当前单Runtime/单活跃任务约束。
