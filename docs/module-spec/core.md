# Kaki 核心契约（当前v0.7.2）

此文档对应当前实现。桌面层契约见 [app.md](app.md)，当前操作指南见 [../app-guide.md](../app-guide.md)，原有内核详解见 [../kaki-agent-guide.md](../kaki-agent-guide.md)。运行语言 Python 3.12，同一会话最多单活跃Turn；默认独立worktree允许同源仓库多会话并发；边界检查不是 OS 沙箱。

v0.7.1仅增加macOS原生身份bootstrap与统一布偶猫图标，不改变Agent请求、配置、会话字段或SQLite schema5；新增安装派生结构launcher.json及全部构造/消费/兼容/测试点见[App身份契约](app.md#v071-macos身份与布偶猫图标)。

**v0.5当前差量优先阅读：[稳定请求前缀契约](prompt-cache.md)。** 默认启用固定developer头、全量允许工具Schema规范化、锚定且可重放的任务上下文、跨Turn窗口投影和发送前漂移门禁。本文下方v0.3/v0.4历史策略中“系统提示注入动态检索”“发现后才加载Schema”“收尾移除工具”在稳定模式下由该契约替代；权限与原始会话事实契约继续有效。

## 配置和兼容

Config 接受 camelCase/snake_case；优先级 CLI > 非空 KAKI_ 双下划线层级环境变量 > JSON > 默认值。未知字段拒绝，extraHeaders/env 的键保留大小写。apiKey 为 SecretStr，只在本机配置中显式写出，保存模式0600。apiBase/Key/model 来自 ~/.kaki/config.json 或显式覆盖，不依赖在 Shell profile 中保存 Key。

默认模型 openai/gpt-5.6-sol，maxTokens=8192，contextWindowTokens=65536，maxToolIterations=40；maxTokens 小于窗口且留输入。窗口值是手动 cap，不是服务商元信息。memory.backend=local/null；MCP 支持 browser 与可选 lark 文档桥；checkpoint.policy=interactive/always/never，interactive 包括 App 和 TUI 自动快照，always 含 headless，never 禁用。

## 类型字段：语义、默认与构造点

| 类型 | 必填与默认 | 语义/构造点 |
|---|---|---|
| Workspace | root/state/id；knowledge_roots/rule_files=[]；source_root=null/execution_session=空 | root为实际执行根；project_root为规范源根，id由源路径派生；runtime_state按会话分隔。Workspace.resolve与SessionWorkspaces构造，见session-isolation.md |
| Message | role必填，content=''，id=0，session_id/turn_id=''，tool_calls/native_items/parts/artifacts=[]，tool_call_id=None，created_at=UTC | Store._append 赋数据库ID和作用域，payload不含内部ID/时间；native_items保留Responses原生输出顺序，parts是图片引用，artifacts是完整输出引用 |
| Message.prompt_context | before/after文本数组映射，默认{} | v0.5派生上下文，独立prompt.context事件重放；不写入canonical payload，wire按锚点发送developer块；完整字段与构造/验证见prompt-cache.md |
| ToolCall | id/name/arguments必填 | id是模型 call_id，不等于执行run_id；Provider完整终事件后构造 |
| ToolResult | text必填，failed=False，artifacts/parts/touched_paths=[]，exit_code=None | 工具真实观测；ToolRegistry限制可见Token，原大输出入附件，Store连同Message提交 |
| ModelResponse | text=''，tool_calls/native_items=[]，usage={}，finish_reason='completed'，model/call_id/provider_id='' | Provider.complete构造，call_id是本地调用ID，provider_id是上游response ID；截断工具请求不得执行 |
| TurnResult | turn_id/status/text/stop_reason必填，tools/tool_failures=0，verification=not_run，usage={}，snapshots/error=None | Loop给出执行结果，Runtime补usage和快照后提交终态。completed不等于测试已通过 |
| Event | type必填，turn_id=''，data={} | Runtime.emit发同进程UI事件；部分事件另有Store事务事件，不声称所有UI增量均持久化 |
| TokenBudget | context_length、reserved_output/system/tools/user、margin均必填 | input_limit=window-output-margin；available_history=max(0,input_limit-system-tools-user)，ContextEngine.budget构造 |
| ContextPlan | include_message_ids/archive_refs/drop_message_ids/memory_sections=[]，working_state_injection/notes='' | Curator私有build或确定性策略构造；ID必须存在；不能拆工具组或丢保护组 |
| AssembledContext | messages/budget/estimated_tokens必填，metadata={} | 最后预算门输出；metadata包含path/validation/included_ids/plan/skills/memory/archive来源 |

新增字段需同步序列化、Store、Provider、窗口估算、UI、恢复与本表。SQLite schema=5：v1/v2/v3/v4 自动迁移前通过 SQLite backup API 生成包含 WAL 的一致备份 `kaki.sqlite3.v<原版本>-<随机ID>.backup`（0600），保留/补齐 sessions.archived，补齐decisions与sessions.permission_mode/execution_json并提交版本5；拒绝更高版本，不静默重置。升级前退出旧进程；回滚二进制必须同时恢复匹配的数据库备份，不能让旧进程写v5。规范完整原文始终在messages表，窗口选择/摘要和任务理解均为派生数据。

## 持久化表和事务边界

Store.run(operation,*args) 进入唯一ThreadPoolExecutor(1)持有的SQLite连接。WAL、synchronous=FULL、foreign_keys=ON。外部 I/O 不放在事务里。

- sessions(id,workspace_id,title,created,updated,archived,permission_mode,execution_json)：项目内会话；archived INTEGER NOT NULL DEFAULT 0，0=正常/1=软归档，不删除消息、工具结果或快照。Store._new_session 显式写列；_rename_session 标题去首尾空白、1–80字符、拒绝控制字符；_archive_session 拒绝活跃 Turn。AppController 另拦截尚未创建 Turn 的准备阶段。_sessions/_session_summaries 默认仅正常会话，archived=True 仅归档会话。
- turns(id,session_id,request_id UNIQUE,status,text,stop_reason,error,result_json,before_snapshot,after_snapshot,created,ended)：请求幂等与终态。accept_turn 同事务保存用户Message；相同request_id不同内容拒绝；重复终态请求返回旧结果，不再执行。
- messages(id,session_id,turn_id,seq UNIQUE per session,role,content,payload,created)：稳定递增ID、原始领域payload。
- tool_runs(id,turn_id,tool_call_id,name,arguments,state,result_json,started,ended)：commit_model 同事务保存assistant原生项与全部planned；mark_running在执行前提交；commit_tool同事务保存结果与tool消息。已完成结果不会被未完成同批读操作覆盖。
- events(seq,session_id,turn_id,type,payload,created)：事务内关键事实事件。
- model_calls(id,turn_id,kind,model,status,usage,metadata,created,ended)：每次网络尝试，kind=main/curator/finalize/understanding.intent/understanding.rewrite（保留历史understanding）。累计usage含所有已知调用，usage缺失计unknown_calls；会话恢复模型检查只使用main/finalize，understanding不得改变主会话模型约束。
- context_state(session_id,manifest,working,plan,version)：可重建的窗口状态，更新递增版本。
- archives(id,session_id,message_ids,artifact,summary,tags,created)：原文归档，artifact内path/sha256/size；引用限定会话，读取校验哈希。
- memories(id,workspace_id,user_id,content,kind,state,version,source_ids,created,updated)：active/superseded/retracted，替代产生新版本并保留旧行。
- snapshots(id,turn_id,phase,state,commit_id,metadata,created)：before/after，creating/ready/failed；失败不被描述为可恢复。
- decisions(id,session_id,turn_id,kind,state,question,options,operation,response,created,ended)：用户交互事实。kind=clarification/approval/task，state=pending/answered/expired。options/operation/response为JSON。DecisionService构造q_，Store创建时把Turn设为waiting_user；有效回答同事务写response、恢复running；clarification另外追加真实user Message并返回message_id。取消/结束/恢复使pending过期，临时授权不从数据库恢复。

## 状态与恢复

Turn活跃态queued/running/waiting_user；终态completed/interrupted/cancelled/failed不可二次覆盖。工具planned/running/succeeded/failed/denied/cancelled/unknown。denied只允许从planned提交，started=null、executed=false，仍补配对tool消息；拒绝不是执行失败或UNKNOWN。恢复持有workspace lease：planned→cancelled、running→unknown，补明确的失败/未知tool观测以关闭协议组；活跃Turn→interrupted/process_exit；运行中模型调用→interrupted。结果未知的副作用不自动重放。

`Recovery.reconcile`给出最近中断任务、确定结果、未知参数、快照引用和草稿线索；只在用户新任务时注入，不自动继续旧命令。Session恢复要求主模型一致，避免跨模型重放opaque reasoning。

## 模块接口

- Runtime.initialize(resume,connect_browser=True,prepare_workspace=True)/ensure_browser/submit(text,request_id)->Task/run(...)->TurnResult/answer(question_id,text)/cancel/close。负责租约、before/after和唯一终态发布；interactive标记控制快照策略。App 用 connect_browser=False 打开历史，首次发送才连接 MCP，普通 TUI 保持原行为。close 先标记 closed 再取消，不在进程退出时启动新的 after 快照，记录明确警告；普通停止本轮仍执行正常收尾。恢复机制仍处理强制退出留下的 UNKNOWN。
- RightCodeProvider.complete(messages,tools,model,max_tokens,turn_id,kind,on_delta,tool_choice,max_attempts=4,cache_scope='',cache_boundary=None)->ModelResponse；close。每次理解调用固定max_attempts=1，各组件独立重试默认最多3次/单次10秒；主调用保留原有限重试。delta仅展示，完整终事件后才允许工具执行。稳定模式在发送前检查相同scope的追加关系；主模型/收尾使用Session，理解/Curator使用Turn，固定头还跨scope校验。
- ContextEngine.assemble(session,history,user,tools,force,recovery)->AssembledContext；rebalance(session,window,tools)；after_turn。所有历史选择经闭包/预算门。
- ToolRegistry.prepare/execute/execute_many：先规范化参数、校验Schema/路径和能力、等待必要授权，再校验真实目标及写入前hash、捕获必要before快照、mark_running和实际I/O；safe READ预检串行、执行最多4并发，其他串行；每个完成立即落库。无权限服务默认拒绝。ToolResult新增executed=True、denied=False、decision_id=None；拒绝/预检失败改executed=false，只有实际进入工具实现才为true。测试证据还必须满足executed，不能由拒绝结果生成verification。
- BrowserMcp.start/call/close：专用owner task持有stdio/ClientSession，队列串行，独立项目profile，文本/图片/结构化错误规范化。
- Store.run：内部操作名按源码定义，不虚构RPC/网络服务。
- Checkpoint.capture(turn,phase)/plan_restore(turn)/apply(plan,approved_paths)：只用独立git-dir；恢复前预览/批准，写时再校验blob内容和Git文件模式（普通/可执行/符号链接/目录）。RestorePlan.paths包含current_mode、expected_current_mode，避免覆盖仅权限变化或类型变化。
- Memory.recall/remember/segment；Store.retract用于撤回；Skills.catalog/resolve/read；Archive.save/load/read，精确分页/来源校验。

## Token与知识参数

margin=max(128,window*2%)；fast阈值0.6*available_history；protectFirstN=3个初始用户组；Curator最多12轮/30秒，只开放budget/archive/retrieve/search/memory/relevance/state/build；8/12/20条working state上限；相关度0.95衰减/引用+0.15。Curator失败走保护+最近+相关候选、整组裁剪、最终门，不能靠删当前请求蒙混通过。

tiktoken o200k_base，加载失败用UTF8字节/3保守回退；估算包含完整wire input、tools与原生项，每张图片另计4096。输出上限也发送到上游。旧工具正文省略保留最近3条，原文和artifact不变；循环中必要时移除旧完整模型-工具exchange。最新输入或保护内容本身仍超限时明确失败。Provider上下文溢出最多应急2次，不计入正常迭代预算；空输出恢复次数有限。

## 验证与兼容样例

自动化覆盖配置别名/优先级/密钥诊断、路径逃逸、执行租约、协议配对、崩溃UNKNOWN、幂等与终态、真实文件/Shell、取消恢复、ask_user、迭代上限、快慢路径/超时/无效plan/固定开销溢出、原文归档、活动Turn重平衡、本地Skill/中文召回、记忆版本、shadow Git原始字节/冲突/用户index不变、Responses SSE终事件与TUI流式归并。真实模型/TUI验收结果见技术手册，CI未执行时不声称CI通过。

v0.2 另覆盖 v1→v2 备份迁移、会话归档/恢复/重命名、收尾阶段不提前报完成、等待用户作用域、关闭跳过新快照、HTTP/WS 鉴权、慢客户端 resync、真实子进程 SIGINT 130/单实例、PTY `/quit` 和 Ctrl+C 退出，以及 Node 状态决策测试。

## v0.3 任务理解、权限与交互契约

详见[任务理解模块契约](understanding.md)和[源码与操作指南](../understanding-guide.md)。新增UnderstandingService、PermissionService、DecisionService，复用同一个Runtime；TUI/App仅呈现不同。

`Runtime._turn`在accept_turn后执行理解；默认有关键歧义才询问，最多两次预处理澄清，同一Turn，澄清不重置额外模型预算。`model_decide`把未解引用交主loop决定，但不放宽权限。无交互CLI需要人类输入时返回interrupted/clarification_required或approval_required，CLI退出2；不会创建无限等待Future。

快照时机改为首次通过权限的workspace.write或test.execute之前；普通只读对话不建立before/after。测试可产生文件副作用，因此也捕获before。只有存在before才捕获after；关闭程序仍跳过新after。快照失败单独警告，不伪造可恢复性。

权限默认task_scoped：明确的当前人类修改/测试任务可自动获得相应范围；只回答、禁止写入、排除路径及本地read_only配置优先。模型意图、改写、网页、Skill、旧记忆不授权。权限不明确时默认询问；授权once/turn仅当前工作区/会话/Turn，文件范围按目标规范路径，测试按cwd+argv，浏览器交互按完整操作指纹。硬拒绝凭据、Agent配置/指令/Skills控制文件、直接操作Git内部元数据、部署、管理员命令及浏览器任意JS/安装/上传。v0.4已注册的类型化Git操作另按development契约检查，不属于任意Shell放行。

kaki_exec以argv启动，不再使用bash -c；只支持源码列出的pwd/echo、只读Git、测试和格式化模板，其他命令/管道/替换/重定向拒绝。kaki_command执行预先注册并校验的命名profile，不由模型构造任意Shell。Git禁外部diff/textconv/pager，禁可选index更新，统一排除凭据和Agent配置路径。测试子进程使用当前用户权限，没有OS沙箱，不能保证其内部文件/网络隔离。

新测试覆盖9种独立策略组合、单网络尝试、超时/取消、无效来源/约束丢失、原文与Turn保持、模型意图不授权、预检拒绝与配对、授权重试与作用域、等待中取消和并发文件变化、schema3备份迁移、TUI/App实际决策链。

测试runner不改变：uv run前缀必须传给真实子进程；权限分类根据后面的受支持测试入口判断。它仍是test.execute，需要任务范围或批准，不能通过uv把任意命令伪装成只读。


## v0.4 开发能力补充

开发工具、受信命令、Skill依赖和发现、授权与分支切换后上下文刷新，以[development模块契约](development.md)为准。 新增字段均提供向后兼容默认值，SQLite仍为schema3；旧版关于“不支持Git写操作”的限制仅适用于旧版和kaki_exec模板，不再代表kaki_git/命名profile。

远端隔离编译以[Devbox模块契约](devbox.md)为准：SourceRecord、JobRecord、SDK产物清单和本机回执是独立工作流JSON，不新增SQLite表或改写会话原文。命令profile和Skill版本保持SHA256校验；主机由可信本机配置固定。queued/running与succeeded/failed/unknown分别表示远端任务状态，不能把SSH或查询成功转换为测试通过。

GoProxyManifest新增path/bundle_sha256/media_commit/sdk_commit/module_count/file_count，构造于Go模块归档接收，消费于Media build_plan；旧任务无此文件时沿用原环境，新任务仅覆盖自身GOPROXY/GONOPROXY。JobRecord的go_proxy/dependency_declarations为可选派生字段，旧JSON可读；新增cancelled状态保留真实子进程退出码。取消必须核验owner及PID/父子/进程组，不重放未知副作用。完整字段、默认与兼容样例见Devbox契约和test_devbox_skill。

长保护Turn在恢复/组装时可能包含超过窗口的大量工具观察。build_plan在压力下保留原始用户约束和完整调用/结果配对，将较早工具正文投影为可回查占位符，保留最近3个工具正文，再按完整Turn裁剪。新增context plan元数据`elided_tool_ids=[]`记录实际保留ID但正文分页的tool消息；assemble将它们的原文与遗漏消息一起归档并写manifest.archive_ref，SQLite消息不改变。默认空列表兼容旧plan。当前用户/规则/Schema本身超限仍明确失败，不能靠裁剪用户约束假装成功。test_resume_large_protected_tool_turn_pages_observations_without_losing_facts覆盖Curator正常、无效与超时三条路径。

进一步压力来自Responses原生reasoning.encrypted_content，不能只省略工具正文。若仍超限，宿主按完整closed assistant+全部tool-result exchange分页，连同原生项整体归档，保护的初始用户文本与独立assistant最终回答保持原样；最新完整exchange保留，存活exchange的native items逐字不变。新增plan元数据paged_exchange_ids=[]，assemble与active rebalance均使用该策略。单条当前输入/规则/最新exchange本身超限仍失败，绝不拆掉半个工具组或伪造reasoning。

Turn终态的tools/tool_failures/verification统一从已提交tool_runs重建。后续模型ReadTimeout、取消或总结失败不能将前面真实工具数清零或抹掉已经完成的测试；status仍保留failed/cancelled，不把测试通过误当整项任务完成。verification_evidence由loop即时事件与Runtime终态共同消费；没有执行的授权拒绝不算测试验证，external.write平台提交不算测试。test_provider_failure_retains_committed_tool_and_test_evidence覆盖测试已完成后模型超时的持久化结果。


## v0.4.2 原生reasoning预算与执行事实

Message新增派生字段native_token_reserve=None，不写入canonical payload；Store.commit_model按接口completion_tokens与reasoning_tokens的较大值构造，历史通过model.committed事件与model_calls用量关联投影，原始messages JSON不改写。Curator临时消息同样记预留值。该值是整次输出token上界，为不可见reasoning保守预留；estimate仅在估算副本中移除对应encrypted_content并加入reserve，实际wire_input和原生项逐字不变。没有可信正用量的旧记录仍按原始wire估算。SQLite保持schema3，无需改表；归档包含派生字段以便审计。tests/test_context.py覆盖密文长度与token用量的区别、wire不变、历史只读关联与原payload保持。下游网关若不准确报告用量，仍可能估算偏差，Provider上下文溢出恢复和最终预算门继续有效。

依据：OpenAI Responses reasoning指南说明reasoning tokens计入输出用量，encrypted_content为可回传的加密状态（https://developers.openai.com/api/docs/guides/reasoning）。本机实际Right Code记录包含reasoning_tokens=10/20/38等，不把密文字节的BPE长度当作真实推理用量。

含原生reasoning的窗口在压力下只移除完整closed exchange，不改写保留的旧工具正文；这样保留项的内容与顺序保持原样，避免修改历史前缀导致上游丢弃reasoning而反复读取。纯文本窗口仍可使用旧工具正文占位策略。此规则同时作用assemble和active rebalance。官方前缀保持指南说明修改旧工具输出可能移除reasoning，删除完整项与追加新项本身不构成相同原因（具体网关仍以实际行为为准）。

快照每次capture重建Kaki自身shadow Git index，再按当前排除规则add；旧版本已进入shadow索引的.worktrees Gitlink不会因新ignore规则而残留。只作用于state/checkpoints影子仓，用户Git index/HEAD/已有工作树文件不变；test_capture_rebuilds_shadow_index_after_new_nested_repo_exclusion验证升级场景。

verification.status按cwd+规范argv分别取各测试套件最近结果，再聚合；任一套件仍失败/unknown则为failed，不能用最后一个不同的成功测试覆盖。相同命令修复后重跑成功可以消除它之前的失败。commands保留所有真实历史，不删失败证据。两条实际子进程回归分别验证“另一套件通过仍保留失败”和“修复原套件并重跑后通过”。

Devbox新增media-deps模式与NativeDependencyManifest，按锁定Go模块准备ONNX/WB运行库；media-build核对库hash并保存runtime_dependencies/runtime_sdk，media-test按仓库契约使用CGO=0。详细字段与向后兼容见devbox.md；SQLite schema不变。

Devbox工作流Request/JobRecord新增可选cgo_compat，缺省/null保持严格原生构建；仅media-build允许literal legacy-callbacks，由可信独立profile显式启用，纳入job身份复用检查。LinkedSDK.cgo_toolchain的可选compatibility={mode,cflags[]}记录实际进程级C诊断兼容策略，不改变SDK源码、正式依赖或SQLite。构造、默认、旧JSON兼容、消费者及测试见devbox.md的Explicit legacy C callback compatibility。

kaki_mr的find/create复用结果增加updated_remotely=false，表示此调用没有修改已有MR标题或正文；旧记录无该字段仍可读。构造点为DevelopmentTools.mr的existing分支，消费者是模型与UI结果，不新增数据库列。实际编辑必须另走已配置的编辑profile并回读验证。


## Main-loop termination contract

AgentLoop.run counts main iterations, not individual tools or total network attempts. agents.defaults.maxToolIterations defaults to 40, accepts 1–200 and is a static local cap. Each tool batch continues the loop; a complete nonempty response without tool calls returns completed/final_answer. This is conversation termination, not a business acceptance gate: test verification remains an independent field.

The cap closes tool execution and makes one finalize call with tool_choice=none and output budget min(2048,maxTokens), then returns interrupted/iteration_limit. Stable-prefix mode retains the same tool schemas; omitting tools is only the legacy mode. The local fallback text survives finalize failure. Provider context overflow has two Turn-wide recovery attempts, excluded from the normal iteration counter. Empty-response recovery has separate finite budgets. Incomplete text returns interrupted/output_limit; incomplete tool requests are rejected by Provider before execution and become failed/output_limit. Cancellation returns cancelled/user_cancel; unavailable required human interaction returns interrupted/*_required. Other unrecovered exceptions become failed with their category.

Consecutive same-name hard tool failures trigger a reminder after two, at most twice per Turn. This reminder does not terminate the loop or measure progress; v0.5.2 separately guards consecutive exact calls as described below, while general cycle/progress detection remains absent. Success or timeout/rate-limit text resets that counter; denied calls are skipped. Permission fingerprints deduplicate denied approvals, request_id deduplicates user request delivery, and checkpoint unchanged is snapshot metadata; none is a general loop-stagnation detector. There is no Turn-wide wall-clock/cost budget or enforced progress/acceptance state machine; exact-call interruption is separate from task-progress evaluation. Interactive waiting_user may await a human without a timeout.

Runtime._turn is the terminal owner: after normal return/error/cancellation, it captures the applicable after snapshot, rebuilds tool and verification evidence from committed tool_runs, updates derived context, commits finish_turn, emits turn.finished and releases the workspace lease. Ordinary Stop cancels the Turn but keeps the application; close marks Runtime closed first and skips a new after snapshot. Incomplete effects become unknown and are not automatically replayed on recovery. Existing irreversible effects are not automatically rolled back.


## Consecutive exact tool-call guard (v0.5.2)

agents.defaults.maxRepeatedToolCalls / max_repeated_tool_calls defaults to 3, accepts 0–200. Zero disables the guard; a positive number permits that many consecutive identical proposals and blocks the next one before approval or execution. Equality is tool name plus JSON arguments with sorted object keys; tool-call IDs and object key ordering are ignored. Parameter values, types, optional-field presence and paths are not semantically normalized. A different tool/argument signature resets the streak; an intervening model-only retry does not. This is exact-call detection, not output equality, arbitrary A-B cycle detection or semantic no-progress evaluation.

AgentLoop.run constructs Turn-local last_call/repeated_calls/repeated_tool state and a before_tool_call callback. The callback is carried only in the trusted execution ctx, never in model arguments or persisted JSON. ToolRegistry.prepare invokes it once per proposal in declared order, including serial preparation of safe-read batches. After triggering, every remaining proposal in the same model batch receives a failed, executed=false ToolResult without entering approval or I/O. Earlier safe reads that were already prepared may execute and finish; no proposal after the blocked one starts. The complete assistant/planned group is persisted before execution, and every blocked call gets its own paired observation with started=NULL. It is a loop stop, not a permission denial or an unknown side effect.

After the batch is paired, the loop emits the existing turn.finalizing event with reason=repeated_tool_calls, commits a clearly marked local assistant explanation, and returns TurnResult(status=interrupted, stop_reason=repeated_tool_calls). It makes no finalize model request. Runtime owns the unchanged after-snapshot/evidence/context/finish_turn/turn.finished/lease cleanup. Prior writes, test evidence, raw messages and usage remain; a new Turn starts with fresh counters and can continue. SQLite schema and TurnResult/ToolResult fields remain unchanged; stop_reason is an existing extensible string.

tools.commands.<name>.allowRepeatedCalls / allow_repeated_calls defaults to false. Only a trusted external.read profile may enable it; validation rejects exemptions for write/test/arbitrary-process capabilities. An exempt proposal breaks the streak but still passes ordinary integrity, argument, permission and timeout checks. It cannot override a triggered stop and remains subject to maxToolIterations. Setup marks devbox-status and casegen-query, the existing polling entries, explicitly; administrators may review and mark other read-only status profiles. Missing fields preserve old-config compatibility. Downgrading to an older strict parser requires restoring the pre-upgrade config backup if new keys were saved.

Tests cover across-iteration and within-batch stops, canonical argument ordering, different arguments/reset, disabled and configured limits, failures/unknown tools, preserved snapshots/index/evidence, Turn reset, read-only polling exemptions, invalid write exemptions, and TUI/App interruption plus subsequent input. Config aliases and nonempty environment precedence remain unchanged.


## v0.6 Lark MCP

The optional Lark document adapter, shared stdio owner, tool arguments, draft/receipt JSON defaults and compatibility are defined in [lark.md](lark.md). Runtime now owns lark/lark_warning/_lark_attempted; initialization connects both supported backends when eager, App connects before accepting a main task, and close releases both. ToolRegistry accepts optional lark=None and registers four narrow document tools after gateway discovery. Existing callers and old configs default to disabled. Tool timeouts, including outer asyncio deadlines, preserve uncertain=true for entered mutations; local reads remain non-mutating.

## v0.6.2 pagination positions

Public artifact/archive offsets are nonnegative character positions without a page-size maximum; read_file offsets are positive 1-based line positions. Limits remain independently bounded: file pages 1–2000 lines, artifact/archive pages 100–16000 characters (default8000). Exact next_offset/eof semantics and artifact/session/path checks are unchanged. This fixes rejection of valid positions above10000 for long sources. Small pages still avoid the independent4000-token visible-result cap; no claim of token-exact character sizes. No config/SQLite fields change. Schemas change deliberately, so a new process/version establishes a fresh PrefixGuard static baseline/cache key. Tests cover Unicode artifact/archive content and source lines beyond10000, EOF and invalid positions/page sizes.

## v0.6.5 App工作区移除与资源释放

新增 `AppController.remove_workspace(path)` / `DELETE /api/workspaces`，仅移除 `app-workspaces.json` 的导航路径并关闭该项目空闲Runtime，不删除工作树、SQLite、记忆或快照，不修改SQLite schema3。`app-workspaces.json` 保持schema1；合法空`paths`必须读取为空，不能回退扫描workspace元数据。App接口、内存字段、并发准入与失败补偿详见[App删除契约](app.md#v065-删除工作区)。

`Runtime.close` 仍先标记closed并取消任务；在finally中依次尝试关闭Lark、Browser、Provider、Store，即使一个适配器失败也继续释放其余资源，最后抛出首个关闭错误。原始消息与工具事实不删除。App删除失败时保留导航入口，但关闭过的Runtime必须丢弃，由下一次打开重建；不能重用已shutdown的Store线程。无配置字段、领域消息字段或模型协议变更。

## v0.6.6 会话级授权与schema4

**当前版本以本节为准：SQLite为schema4；新会话默认完全授权，已有会话迁移后保持按需确认。**

`sessions.permission_mode:TEXT NOT NULL` 的合法值为 `full_access` / `ask`，SQL默认 `ask` 用于已有数据兼容；`Config.permissions.new_session_mode`（JSON别名 `newSessionMode`）默认 `full_access`，由Runtime与App创建会话时显式传入。字段属于Session，不属于Turn，也不从模型意图、工具参数、网页、Skill或历史摘要推断。Store._new_session构造，_set_session_permission修改，_session/_sessions/_session_summaries返回；创建和修改均写 `session.permission_changed` 事件，source=creation/user_change。无凭据进入该事件。

`Store._open` 先为schema1/2/3生成0600的一致SQLite备份，保留WAL里的已提交事实；缺失的授权列以ask补齐，最后提交user_version=4。不清空会话、消息、工具、decisions或快照；已有授权列保留原值，未知更高版本仍拒绝。旧版本程序不能直接写schema4，回滚时应恢复对应 `.v3-*.backup`（或实际旧版本备份）。

`PermissionService.session_mode` 默认ask，每次初始化/新建/切换会话以及接受新Turn后由 `Runtime.load_session_permission` 从Store载入，并同步 `ContextEngine.session_permission_mode`。begin仍仅清空临时grants/denials，不清空持久会话选择。工具仍先经过Schema、已注册能力、规范路径/文件hash/分支/命令profile预检、当前用户禁止项和read_only配置上限；full_access随后直接通过授权门，不建立approval Decision，包含已启用的process/remote-write/push/MR/browser交互。ask沿用原按任务/once/turn批准逻辑。不存在或未启用的工具不会因此自动开放。

`Runtime.new_session(title='新会话',permission_mode=None)` 省略时用配置默认值；`Runtime.set_session_permission(mode)` 仅在无活跃Task时允许。Store修改以BEGIN IMMEDIATE串行检查活跃Turn并更新字段，跨进程也不能在running/waiting_user时改模式；接受Turn的事务在turn.started事件冻结当前permission_mode供审计。当前Turn使用该会话设置，恢复不会把临时once批准升级成会话授权。

固定developer提示同时说明两种模式，不含当前选值；具体 `permission_mode` 放进当前用户消息前锚定的Session authorization动态块，并按原prompt_context机制持久化/重放。跨会话、跨轮次的授权选择不要求重写稳定前缀，不从旧消息中的字符串反向生成授权。

`kaki_ask_user` 和Understanding澄清仍处理缺少的任务信息；完全授权不自动猜答案。当前用户“只回答/不要修改/不要测试”等明确禁止项优先于会话默认权限。

回归：`tests/test_session_permissions.py` 覆盖默认值/别名、跨Turn与重启、会话隔离、外部能力不弹approval、原文伪造模式无效、明确限制/read_only、v3备份与迁移、活跃修改拒绝、HTTP字段、固定前缀和真实Textual事件交互；既有ask策略回归显式配置new_session_mode=ask。


## v0.7 同源多会话并发与独立理解预算

当前默认 `runtime.sessionIsolation=worktree`。App的执行对象从项目级下沉到 `(workspace_id,session_id)`；导航仍按源工作区，执行Runtime/Context/Provider/工具/权限/问题/租约各自独立。项目SQLite与显式项目记忆保留共享语义，事务仍短且不包含网络。shared兼容模式保留单项目单任务限制。

新增 `sessions.execution_json TEXT NOT NULL DEFAULT '{}'`，schema4升级前先备份。字段记录会话worktree的路径、初始分支、base_commit、source_root、状态和失败尝试；只能由宿主写。具体必填性、创建/恢复/取消补偿与命令见[会话隔离契约](session-isolation.md)。Workspace新增source_root/execution_session及project_root/runtime_state属性；项目身份与事实路径不随执行分支变化。

Runtime新增bind_session/prepare_execution。App只读历史的initialize不准备目录；发送阶段先准备/恢复独立目录，再运行各自Turn。停止、回答、归档和权限变更绑定目标Session。工作区删除必须全部会话空闲，关闭所有Runtime但不删除工作树/历史。旧快照跨执行根恢复会明确拒绝。

Understanding不再使用JointAnalysis或共享一次请求。Intent/QueryPlan各自私有Schema，按策略并行，默认各3次尝试，不共享池；一次成功不因另一项重试而重跑。计数、取消、来源保护和独立记账见[理解契约](understanding.md)。RequestContext新增llm_attempts/fallbacks两个默认空映射，保留原文、澄清、strategy及fallback兼容摘要。

回归覆盖真实Git工作树的同文件并行读写、原index/HEAD保留、准备取消重试、跨实例恢复、Session HTTP/WS路由、独立MCP/快照目录、v4备份与授权保留、实际SDK请求次数、前缀与失败回退。历史章节按版本保留，涉及当前并发/配额/Schema时以本节和对应模块契约为准。

v0.7接单增加 `Store.accept_turn(...,execution_root=None)` 可选内部参数，由Runtime传入实际目录；turn.started事件新增execution_root。BEGIN IMMEDIATE短事务内统一校验原始request_id、归档状态、同Session活跃Turn和已绑定目录，避免异步导航校验后发生归档/目录竞争；重复请求仍返回原事实，不重放工具。无业务I/O进入该事务。工作树路径除项目归属外还绑定Session目录前缀，不能通过复制记录指向另一会话。


## v0.7.2 首任务摘要命名

`session_titles.py`是窄的可选导航能力，App/TUI/run共用；不创建Turn、不改变用户消息、理解配额、业务工具Schema或权限。第一次接受普通任务时，Store在同一事务写原始user/Turn和本地主题标题，替代旧`text[:50]`。有既往普通任务Turn、显式自定义名称、人工改名记录或`/compact`时不自动改名。历史会话不批量重写，SQLite仍schema5，无新增列或迁移。

配置`sessionTitles`（也接受snake_case）：`useModel=true`、`timeoutSeconds=30`（0.1–60）、`maxTokens=256`（32–1024）。缺字段沿用默认；`useModel=false`仍生成本地主题标题，只关闭付费精炼。构造点Config.SessionTitleOptions；Runtime._turn读取，环境覆盖照旧跳过空值。例：`{"sessionTitles":{"useModel":false}}`。

普通首任务可在后台额外调用一次主模型：kind=`session_title`、scope=session_id、max_attempts=1，不提供工具，仅接受`{"title":"短摘要"}`的严格JSON回复，不执行任何业务工具。固定命名指令/输出契约与动态task分开，独立PrefixGuard family，不修改main前缀；不消费intent/rewrite各3次额度。模型使用脱敏后至多4000字符的首任务文本，无历史/工具输出；完整messages/空工具定义估算必须小于本地窗口扣本调用输出预留与max(128,2%窗口)余量后的容量，超限不发HTTP，输出1–32个可见字符；拒绝整段原文、控制/双向字符、凭据、URL等。该命名响应只用来更新标题，模型尝试/usage照常记入model_calls及该Turn汇总，不能把总calls当作main iteration。

Runtime拥有并等待有30秒上限的命名Task；主任务正常返回后如仍在生成，保持收尾状态到它完成/回退，然后保存usage/唯一终态。用户取消向下取消并等待命名Task，程序关闭不遗留请求。网络、超时、格式、可选存储/通知失败均保留本地标题，不把代码任务转失败；已经产生的费用仍以真实usage或unknown记账。崩溃后不自动重发命名请求，恢复仍使用已提交标题。

持久接口与事件：

|接口/结构|字段与默认|语义及构造/消费|
|---|---|---|
|session.title事件|title:string、source:local/model、message_id:int|Store._accept_turn写local；_apply_session_title写model；不含重复prompt，消费者是标题审计/seed|
|session.renamed事件|title:string、source=user|Store._rename_session写；持久标记人工覆盖，模型不得越过|
|Store.title_seed(session,turn)|dict或None|仅相同Session/首Turn的本地命名记录；普通后续Turn无seed|
|Store.apply_session_title(session,turn,expected,title)|bool|短BEGIN IMMEDIATE中复核归属/seed/原任务/当前名称/归档/人工改名，再CAS写标题；无模型/网络I/O进入锁|
|Runtime session.title实时事件|session_id、title、source=model|App按wid/sid刷新权威detail/侧栏，TUI显示命名记录；模型结果不能直接改DOM|

人工改名优先，即使改走后又改回原名称，也不能被迟到模型结果覆盖。此能力不是通用重命名历史功能。行为验证见test_session_titles.py：首任务/后续任务/自定义/原文/幂等/竞争/恢复/格式/超时/取消及失败隔离。
