# App 层契约（v0.7）

实现：`src/kaki/desktop.py`、`app_server.py`、`app_controller.py`、`ui/`。本模块只为本机窗口服务，配置沿用内核，未添加第二套 apiKey/model 配置。

**v0.7当前约束：默认每会话独立Engine/Runtime/worktree，同一项目的不同会话可同时执行；同一会话仍单Turn。以下旧版项目级单任务描述只适用于runtime.sessionIsolation=shared兼容模式。SQLite为schema5，字段与恢复见[会话隔离契约](session-isolation.md)。**

## 生命周期与并发

`desktop.launch(cwd, config_path, resume, model, browser=False, no_open=False, port=0)` 返回进程退出码。macOS 默认原生窗口；`--browser` 用浏览器；`--no-open` 仅监听本机服务。`kaki-agent` 默认调用 launch；`kaki-agent tui` 保留 Textual。Ctrl+C=退出进程130；正常退出=0。原生窗口红色关闭按钮、菜单退出、App 的退出按钮都关闭 Runtime、MCP、数据库和本机服务。浏览器标签关闭仅断开视图，必须点“退出 App”或终端 Ctrl+C 才结束后台。

单实例用 `KAKI_HOME/app/instance.lock` 的 flock；`instance.json`（0600）含 schema_version=1、pid、origin、token。第二次启动通过私有 Bearer 请求已有实例 focus，可打开/切换指定项目。只复用 127.0.0.1 origin，失败不绕过锁。正常退出删除自己的实例记录；锁释放后可以重启。

原生 Cocoa 必须主线程运行，后台 `kaki-app-runtime` 线程拥有 asyncio loop。启动阶段 signal wakeup pipe 由 watcher 读取 SIGINT/SIGTERM；进入 Cocoa 后，使用 MachSignals 并在 run loop 回调中覆盖 pywebview 默认 SIGINT→terminate_ 行为，向 asyncio 投递 stop_event。原生 closing 在 done 前返回 False，阻止 NSApp 提前退出；后台完成后 monitor 才关闭窗口。NativeService 的 ready/done 负责启动和关闭握手。原始事实由 Runtime 恢复规则兜底，不承诺操作系统强杀时每一条增量都保存。

`AppController.engines[workspace_id]` 每个项目一个 Engine、一个 Runtime，最多一个执行任务。open_workspace 由 Lock 串行创建；send 在数据库异步查询后再次校验 busy，防止并发请求绕过。查看/重命名/新建其他会话不切换正在执行的 Runtime；只有新任务 `_execute` 在无其他活跃任务时 switch_session。浏览归档只读，恢复后可继续。

## 关键数据结构

| 对象 / 字段 | 类型与默认 | 语义和构造点 |
|---|---|---|
| Engine.runtime | Runtime，必填 | open_workspace 创建，生命周期归 Controller |
| task | asyncio.Task/null，null | send 创建 `_execute`；finally 清空；busy=存在且未 done |
| session | str，空 | 当前执行/最后执行会话；不是窗口当前查看会话 |
| phase | str，idle | 内存投影，完整枚举见下表；不写 Turn 状态列 |
| started/turn_id | float/null、str空 | 任务起始 Unix 秒 / Runtime 发出的真实 turn_id |
| draft | dict[draft_id,str]，空 | 合并增量，每次推送完整替代文本；不是已提交消息 |
| tools/warnings | dict、list，空 | 当前轮工具进度与实际警告 |
| pending | str，空 | Turn 接受前暂存用户输入，turn.started 后清空避免重复展示 |
| result | dict/null | 已结束结果或准备阶段失败说明；最终持久结果由 Store 提供 |
| notification | TimerHandle/null | 增量60ms合并推送，close 时取消 |
| app-workspaces.json | schema_version=1，paths:list[str] | 最近50个规范项目路径，去重、原子写入0600；不是会话正文 |

`Engine.live()` 返回 workspace_id、session_id、busy、phase、label、started_at、turn_id、drafts、tools、warnings、result、pending_text、question。question 含 id/question/options/kind/operation/session_id/turn_id，不暴露内部 Future。kind=clarification/approval/task；operation为授权目标、能力、argv、指纹、写入前hash与参数预览。构造点DecisionService.request。数据来自内存，同一字段没有跨进程恢复保证；持久交互事实在decisions表。

`detail(workspace,session)` 返回 session（Store 字段含 archived）、messages（id/turn_id/role/text/html/created_at）、turns（id/status/text/stop_reason/error/created/ended/result/tools）、live、model、context、seq。messages 仅展示有正文的 user/assistant；工具记录单独展示。tools 含 tool_call_id/name/state/arguments/preview，preview 最多1600字符；原结果仍持久保存。tool_call_id 用于历史与 live 卡片去重，工具开始/结束时重读持久结果，结束增量保留开始时的参数。此版本历史一次全量返回，尚无分页。

## 状态判定

| phase | 来源 | 是否允许新任务 |
|---|---|---|
| idle | 打开项目且无任务 | 是 |
| preparing | MCP准备、基线快照 | 否，可停止 |
| running/model/tool/compacting | Runtime/Loop 事件 | 否，可停止 |
| waiting_user | ask_user / question.requested | 仅回答当前 question_id，可停止 |
| finishing | 文本完整提交、结束事件、after快照 | 否，必须等待 Task 返回 |
| stopping | 用户停止后等待 Runtime 收尾 | 否，不重复停止 |
| completed/cancelled/failed/interrupted | Task 返回、准备异常或恢复事实 | 是，归档除外 |
| unknown | WebSocket断开 | 否；重连查询真实历史与 live |
| archived/closing/closed | 软归档 / App正在退出 / 退出连接已关闭 | 否 |

`model.committed` 和 `turn.finished` 均不直接让 App 显示 completed，`_execute` 等 `Runtime.run` 返回才解除 busy。同项目另一会话运行时，当前会话可阅读但禁发新任务，并可跳转到正在运行会话。Engine 遗留状态在新任务时重置，Store 原文不重置。

v0.3 `understanding.started` 映射preparing，`understanding.completed`及`question.answered`恢复running；等待澄清或授权仍使用waiting_user，不建立另一Turn。工具结束事件带state/executed；denied卡片明确显示“已拒绝，未执行”。非法授权回答返回409且保留问题，按钮采用精确选项文本；不能把含有“可以”的任意句子当授权。

`AppController.answer(workspace,session,question_id,text,choice=None)`及HTTP `/answer`支持可选choice=once/turn/deny。后端同时校验精确文本、作用域、有效问题和配置允许的scope；前端不拥有授权事实。TUI也只在Runtime.answer成功后清空question_id，输入错误不得触发turn_done。新增字段保持旧task问答兼容，测试见test_understanding_ui.py。

停止本轮：`Controller.stop` → 若 Runtime 已有 active Task，调用 Runtime.cancel 并等待其正常收尾；若仍在 MCP/会话准备，取消 Controller 所拥有的 Task。App 窗口保持可用。退出 App：`Controller.close` → Runtime.close 先标记 closed 再取消，省略新的 after 快照以避免退出时再做耗时全仓操作，并记录警告；已发生的文件副作用不会自动撤回。

## 接口与校验

以下路径都在同一随机 origin 上。`W=/api/workspaces/{workspace}/sessions`；会话 S=`W/{session}`。

| HTTP | 路径 | 请求 | 返回/效果 |
|---|---|---|---|
| GET | /health | 无 | app/version/closing，无路径、凭据 |
| GET | /api/state | 无 | projects/initial/initial_error/version/model/closing/seq |
| POST | /api/workspaces | path:str | workspace_id/path/session_id；Git规范根，禁止空/超长路径 |
| GET | W | archived=0/1 | sessions；默认正常，仅1取归档 |
| POST | W | title、permission_mode可选 | session_id；默认“新会话”、配置的默认授权模式 |
| GET | S | 无 | detail |
| PATCH | S | title 或 archived:bool；permission_mode需单独提交 | ok；标题校验1–80字符，归档/授权变更必须非活跃 |
| POST | S/send | text，request_id可选 | 202 accepted；1–100000字符、拒绝竞争和归档；请求ID沿用 Runtime 幂等 |
| POST | S/stop | 空对象 | ok；只允许当前活跃会话 |
| POST | S/answer | question_id/text | ok；会话、问题和活跃状态必须匹配 |
| POST | /api/shutdown | 空对象 | ok；发布 closing，再触发进程停止 |
| POST | /api/focus | path可选 | ok；原生窗口显示/切换工作区 |
| GET/WS | /api/events | 同源握手 | connected / workspace.changed / projects.changed / navigate / resync / app.closing / app.closed |

WS 每条含递增 seq。workspace.changed 含 workspace_id/live/reload，reload 表示 GET detail 核对持久事实；projects.changed 重读项目和会话。队列每客户端256项，满时清队列发 resync，前端重读权威状态。写入超时5秒，heartbeat20秒；关闭时取消并 await writer，不卡住进程。增量草稿是完整投影替换，不能当新的片段再次 append。断线重连1.5秒，在 connected 后重读 detail，不把断线当成功。

仅监听127.0.0.1；严格校验 Host 和 Origin。随机32字节 capability 的 /connect/<ticket> 设置 HttpOnly、SameSite=Strict Cookie 后303跳到根页。Cookie写接口必须同源且 X-Kaki-Client:1；启动器复用用私有 Bearer。无外部脚本、无任意文件静态服务、无跨域开放；Content Security Policy、no-store、no-referrer 默认开启。模型 Key 不进入接口 DTO、日志或前端。Markdown 禁 HTML、远端图片不自动加载，链接仅允许 HTTP/HTTPS 新窗口。

## 兼容与回归落点

sessions.archived 持久字段、v1备份迁移和事务语义见 [core.md](core.md)。App打开历史不启动MCP，首次任务惰性连接；配置和原始会话模型一致性检查不变。打开时在可获得租约的条件下恢复孤儿 Turn；其他进程占有租约时不冒充其任务已完成。数据库迁移保留原表事实，v1备份用于人工回退，不能在v2上直接运行旧版本写入。

tests/test_app_controller.py 覆盖业务状态/持久化；test_app_server.py 覆盖 HTTP/WS/鉴权；test_app_process.py 验证实际子进程退出和单实例；test_tui_pty.py 验证真实终端退出；tests/ui-state.test.mjs 覆盖前端状态。原生 Cocoa 运行由 macOS 手工验收，Linux CI 不声称验证原生窗口。

用户级Finder/Dock启动器由scripts/install_macos_app.py生成；CFBundleShortVersionString/CFBundleVersion读取kaki.__version__，不再固定0.2，避免包升级后Finder显示旧版本。


## v0.4 开发能力补充

开发工具、受信命令、Skill依赖和发现、授权与分支切换后上下文刷新，以[development模块契约](development.md)为准。 新增字段均提供向后兼容默认值，SQLite仍为schema3；旧版关于“不支持Git写操作”的限制仅适用于旧版和kaki_exec模板，不再代表kaki_git/命名profile。

## v0.6.5 删除工作区

侧栏每个工作区有独立“×”按钮，弹窗显示完整路径并再次确认“删除工作区”。删除的对象是 App 导航记录，不是 Git 工作树或项目状态目录；仓库文件、`.git`、SQLite 会话/记忆、归档、附件和 shadow Git 快照均保留。重新打开同一个规范路径会恢复原有历史。未加载、目录已删除或已不再是 Git 仓库的条目也可按注册路径移除，无需重新调用 `Workspace.resolve`。

新增 HTTP `DELETE /api/workspaces`，请求 `{ "path": "列表中原有的完整路径" }`，成功200 `{ "ok": true }`；空值、非字符串及超过4096字符返回400；未登记路径、App关闭中、导航变更中、该项目任务仍在准备/运行/等待用户/停止/收尾时返回409。既有本机 Cookie/Bearer、Host/Origin 与 `X-Kaki-Client` 检查继续生效，接口不暴露磁盘删除选项。

`AppController.remove_workspace(path)` 在第一个 await 前检查该项目 `Engine.busy`/`Runtime.active`，登记 `removing_path` 和 Controller 所有的 `removal_task`。删除过程中拒绝新项目打开和重复删除；其它项目已运行的任务不被取消。使用现有创建锁的状态进行准入判定，不在新增的锁作用域内执行文件/网络 I/O。`engine()` 拒绝该路径的新请求；`send()` 在异步会话查询返回后重新校验 Engine 身份，防止删除前已进入的请求在数据库关闭后创建任务。

任务通过 shield 等待，HTTP请求取消不取消后台删除；Controller退出时先等待该操作。删除流程先取消项目刷新计时器并关闭空闲 Runtime（10秒开始取消等待），丢弃已经关闭的 Engine，再将新的路径数组原子保存至 `app-workspaces.json`，最后提交内存路径并广播 `projects.changed`。该文件仍为 `schema_version=1`、`paths:list[str]`、0600，合法空数组优先于元数据恢复；因此删除最后一个项目后不会在重启时被 `workspace.json` 再次导回。无新增 SQLite 字段或数据迁移。

关闭或写入失败返回409并保留导航路径；关闭过的 Engine 不再复用，重新打开时从原数据库恢复。Runtime关闭即使一个适配器报错，也继续释放其它适配器与Store，再报告错误。不会以删除工作树、清空数据库或强杀另一个项目来补偿失败。

`projects[]` 新增 `busy:bool=false`（由当前Engine实际Task计算，未加载项目为false），供界面禁用运行中项目的删除按钮；后端检查仍为最终判定。`Controller.removal_task:Task|null`、`removing_path:str|null` 均只在内存，构造默认null，删除任务finally清空。AppServer删除初始项目后清空初始导航，`GET /api/state.initial` 也过滤已卸载Engine。前端每次重读项目列表时核对当前路径；当前项目被任一窗口删除后清空wid/sid/正文/草稿/输入，回到选择工作区页，其它项目和当前查看的非目标项目保留。断线重连和resync均重读项目列表，前端以projectsSeq（默认-1）过滤较旧的导航响应；迟到的会话响应不得恢复旧视图。

回归落点：`test_app_controller.py` 覆盖历史/文件保留、空列表重启、失效路径、活跃任务拒绝、持久化/关闭失败后重新打开、迟到send、请求取消与退出；`test_app_server.py` 覆盖DELETE认证、参数、WS广播、初始导航清理和历史恢复。App与浏览器模式使用同一UI/API，TUI接口不变。

## v0.6.6 会话授权选择

新建会话按钮及⌘N打开创建弹窗：名称、授权模式（默认“完全授权”）和创建按钮。可选“按需确认”。顶部常驻授权模式标识，来自 `detail.session.permission_mode`；会话菜单可保存新模式，但不能在该会话准备/运行/等待/收尾时更改。其它会话的选择不变；新会话仍按配置默认值创建，不继承刚才会话的按需/完全选择。

- GET `/api/state` 新增 `default_session_permission_mode`，字符串，默认full_access，取配置 `permissions.newSessionMode`。
- POST `W` 新增可选 `permission_mode:full_access|ask`；省略/null用配置默认值，非法值400；返回原session_id，无消息和工具副作用。
- GET `S` 的session及GET `W` 的会话行新增 `permission_mode`；Store迁移前的已有会话以ask补齐。
- PATCH `S` 可单独发送 `{ "permission_mode": "full_access" }` 或ask。成功200；未知值400；活跃会话409。不能混合标题/归档字段，避免权限已改变却因后续字段失败返回错误。
- `AppController.new_session(workspace,title,permission_mode=None)` 只创建记录；set_session_permission只修改指定会话，Controller占用检查覆盖Turn尚未创建的准备阶段，Store活跃Turn检查覆盖跨进程请求。后台任务在切换/接受Turn时加载权限，不因浏览别的会话而改变正在运行任务的授权。

此字段不进入模型API Key配置，不扩大HTTP鉴权范围。只有通过现有同源Cookie/Bearer入口的用户操作可以修改，模型工具和普通消息中的 `permission_mode` 文本不能改变该字段。数据库兼容、授权顺序与固定前缀见[核心契约](core.md#v066-会话级授权与schema4)。


## v0.7 会话级执行接口

- `session_engines[(workspace_id,session_id)]` 管执行，`engines[workspace_id]` 管默认导航/事实访问，`project_workspaces`保存源目录。`all_engines`去重，避免重复关闭同一对象。
- send在查询持久Session后建立或复用其Engine；同Session竞争409，不因其它Session busy而拒绝。shared模式仍按项目互斥。任务在preparing阶段绑定专属目录；普通历史查询不创建worktree。
- GET `/api/state` 新增session_isolation，默认worktree。GET会话列表的每行新增busy/phase；GET会话detail新增execution（sessions.execution_json的解析对象）。
- WS `workspace.changed` 新增session_id和project_busy；live属于该Session，project_busy是全项目汇总。前端正文、问题、停止按钮只接受当前Session事件，其它事件仅更新侧栏。shared模式保留旧的otherRunning提示。
- stop/answer/归档/权限变更定位目标会话；工作区删除检查所有会话，关闭全部对应Runtime并保留目录；App关闭分别收尾所有会话。
- 执行目录与初始分支显示在状态条下方，记录不是自动合并承诺。修改留在专属分支，用户显式提交MR或选择合回源工作树。

模型层没有新增远端微服务或多Agent调度。两个理解请求的quota按组件/Turn独立，也不与另一个会话共用。API身份、Origin/Host、Cookie/Bearer和工具权限保护不变。

前端pendingRequests与composerDrafts以workspace/session键保存，composerKey标识输入框当前归属；切换会话保存未发送草稿，A的迟到send/stop响应不清空或禁用B。草稿为窗口内存态，不作为数据库事实。单个Runtime关闭失败时Controller仍等待其它Runtime释放后再报告错误，不能提前宣告全部关闭。
