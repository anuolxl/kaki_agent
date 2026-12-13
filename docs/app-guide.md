# Kaki App：安装、会话与操作指南

Kaki 现在默认打开一个简易的本机 App。左侧选择工作区和会话，右侧对话；底部多行输入，顶部持续显示本轮状态。已有 Python Agent 内核与 Right Code 配置继续使用。当前不是完整 Codex App 的功能复刻，暂未提供代码差异编辑器和图形化文件恢复审批。

v0.3 新增意图识别、Query改写与操作授权。当前机制、配置切换和逐步操作见[任务理解与权限指南](understanding-guide.md)。当前默认hybrid，两组件分别调用模型，各自最多3次尝试，单次默认10秒超时后可重试；有关键歧义默认询问，权限明确的任务不重复授权。

学习 SQLite、源码阅读顺序和请求从启动到结束的详细过程，见 [源码阅读指南](source-reading-guide.md)。该指南第01节单独精读TUI，第02节单独精读App，第03节合并公共内核，第04节对照差异，第05节查询日志与验证。

## 1. 安装和启动

macOS 需要 Python3.12、uv、Git 和 Xcode Command Line Tools（`clang`）；编码搜索需要 ripgrep，浏览器 MCP 需要 Node/npm 和 Chrome。安装器生成用户级原生启动器，Python依赖仍由 uv 管理。`xcode-select -p`应能找到CLT，缺少时执行`xcode-select --install`并完成系统安装。

```bash
cd /Users/bytedance/github/kaki_agent-v0.3
uv python install 3.12
uv sync --python 3.12 --extra dev --locked
mkdir -p "$HOME/.kaki"
uv export --locked --no-dev --no-emit-project --no-hashes --format requirements.txt --output-file "$HOME/.kaki/runtime-constraints.txt"
uv tool install --editable /Users/bytedance/github/kaki_agent-v0.3 --python 3.12 --force --constraints "$HOME/.kaki/runtime-constraints.txt"
uv run python scripts/install_macos_app.py
open "$HOME/Applications/Kaki.app"
```

`~/Applications/Kaki.app` 可以放到 Dock。v0.7.1使用真正的Kaki原生入口，Dock悬停名为Kaki；Finder、Dock、侧栏、欢迎页和回答头像统一采用用户提供的蓝眼睛布偶猫Kaki图案。它绑定当前Python安装，不能单独复制到其他机器使用；移动/删除uv工具环境后需重新安装。升级前先完成/停止当前任务并退出旧App/TUI，避免旧进程继续使用旧源码或数据库。

如果Dock仍保留此前固定的Python图标，退出旧窗口后从`~/Applications/Kaki.app`启动新版本；把旧Python项目从Dock移除，再将Kaki固定即可。不要通过清空会话库或杀掉系统Dock刷新图标。重新生成入口的命令是`uv run python scripts/install_macos_app.py`；旧的Kaki启动器会保存到`~/.kaki/backups/`。图标源文件和生成说明见[布偶猫品牌资源](branding.md)，启动细节见[App契约](module-spec/app.md#v071-macos身份与布偶猫图标)。

安装器默认通过`uv tool dir --bin`寻找已安装的`kaki-app`，不会被`uv run`注入的开发`.venv/bin`遮蔽。需要绑定其它环境时显式传`--executable /absolute/path/to/kaki-app`；uv查询失败会提示修复或显式指定，不静默选择开发环境。升级前仍应核对全局入口实际导入的源码，不能只检查当前终端目录中的图片。默认uv安装位置可以这样确认；若配置了自定义`UV_TOOL_DIR`，改用`kaki-app`首行shebang指定的解释器：

```bash
head -n 1 "$(command -v kaki-app)"
~/.local/share/uv/tools/kaki-agent/bin/python -c 'import kaki; from kaki.macos_app import ICON; print(kaki.__file__); print(ICON)'
```

图标变更需同时提交`resources/kaki-ragdoll.png`和`ui/icon.png`，再更新上述实际运行副本并重新执行安装器。检查运行副本源图与`~/Applications/Kaki.app/Contents/Resources/Kaki.png`的SHA256一致；网页`/assets/icon.png`应与运行副本的`ui/icon.png`一致。旧目录的未提交变更不会随Git升级进入新运行副本。最后等待当前任务完成、退出旧App再重启；单实例复用可能仍把命令指向旧进程，HTTP的`no-store`不能替换旧进程已载入的Cocoa图标。

从任意终端明确指定目标仓库：

```bash
export PATH="$HOME/.local/bin:$PATH"
kaki-agent --version
kaki-agent -C /Users/bytedance/go/src/code.byted.org/larkvc/harness/teams_spec/be-vcs/byteview-mp-media_platform
# 等价入口
kaki-app -C /path/to/single-git-repo
# 无全局安装时，uv project 必须指向 Kaki，不是目标仓库
uv run --project /Users/bytedance/github/kaki_agent kaki-agent -C /path/to/repo
```

不指定目录时，优先配置的 workspace，其次当前 Git 根；Finder 启动没有有效项目时显示项目选择页。点击工作区的“＋”，输入本机 Git 仓库绝对路径；原生菜单也支持文件夹选择。重复启动复用已有窗口并切到目标工作区。

浏览器与终端回退：

```bash
kaki-agent -C /path/to/repo app --browser
kaki-agent -C /path/to/repo app --no-open --port 8877
kaki-agent -C /path/to/repo tui
```

`--no-open` 供诊断使用；裸地址没有访问权限，不要为图省事取消鉴权。正常用 `--browser` 自动打开带一次性启动路径的会话。服务只监听127.0.0.1，端口默认随机。

## 2. 对话和会话管理

1. 选择工作区，点“新建会话”（⌘N / Ctrl+N）。同一工作区可以保留多个独立上下文。
2. 在底部输入任务，Enter 发送，Shift+Enter 换行。中文输入法组合期间按 Enter 不会误发送。
3. 查看流式回答。工具会显示名称、执行中/成功/失败，可展开参数和结果摘要。
4. 顶部变成“本轮已完成，可以继续提问”后继续追问。默认独立worktree模式下，同一项目的其它会话可同时提交任务；本会话须等本轮结束或停止后再提交。
5. 标题右侧“…”可以重命名、归档或恢复。归档只隐藏会话，不删除消息、快照或代码；侧栏“查看归档”可找回。
6. 关掉再打开 App，历史从 SQLite 恢复。意外中断的工具如果结果未知，会明确记为 UNKNOWN；不会自动重放 Shell 或网络操作。

### 同一工作区并行处理任务（v0.7）

在同一项目中创建会话A和B，分别发送任务；无需等待另一个会话完成。侧栏各自显示进度，切换会话不会换走后台的执行对象。停止/回答/授权只作用于当前会话；删除工作区前必须让所有会话结束或停止。

每个会话第一次执行时准备独立Git worktree与分支，使用源仓库当时的commit和允许的未提交文件作为基线。此后始终在该目录继续，不会随着源目录或其它会话的编辑自动变化。App状态条下方显示实际执行目录和初始分支；查看当前分支仍以该目录的git status为准。

**代码修改保存在会话目录，不会自动写回-C指定的源目录。** 原仓库的文件、HEAD与暂存区保留。TUI可输入`/workspace`查看路径；不同终端创建不同会话也使用各自的执行目录。

先在App显示的目录检查修改：

```bash
# 把下面路径替换为App显示的会话执行目录
 git -C /path/to/session-worktree status --short
 git -C /path/to/session-worktree diff
```

确认后可让该会话提交并准备独立分支MR；或在确认无冲突后，手工精确提交并cherry-pick到源工作树。以下路径、文件名和COMMIT_SHA需替换：

```bash
 git -C /path/to/session-worktree add -- path/to/changed_file.py
 git -C /path/to/session-worktree commit -m "Implement requested change"
 git -C /path/to/source-repository cherry-pick COMMIT_SHA
```

默认隔离配置为`{"runtime":{"sessionIsolation":"worktree"}}`。`shared`兼容模式保留旧的同项目单任务限制。项目显式长期记忆和可信规则仍可共享；浏览器、快照和workflow输出各自独立。忽略的venv/node_modules不自动复制，测试依赖按仓库规则在执行目录准备。

准备过程被取消或失败时，初始化目录保留；重试会建立新目录而不强制删除旧内容。已经ready的目录若丢失，不会自动重建并假装历史改动仍存在。不要手工删除正在使用的worktree；清理前先结束任务、检查/提交修改并归档会话，再按Git的普通worktree remove流程处理。

### 删除无效或不再使用的工作区（v0.6.5）

在左侧工作区名称右边点击“×”，核对弹窗里的完整路径，再点“删除工作区”。目录已经移动、删除或失去Git信息时也能移除列表条目。点击取消或按Esc不会删除。

这只从App列表移除该工作区，并释放对应空闲运行环境。本地仓库、代码、聊天记录、记忆和快照保留；以后通过“＋”重新打开同一路径即可恢复原来的会话。删除结果重启后仍生效。删除当前工作区后回到选择工作区页，删除其它工作区不影响当前会话。

任务正在准备、运行、等待回答或收尾时不能删除。请先停止本轮并等待停止完成，或等待任务结束，再点击删除。多窗口会同步更新；如果磁盘保存或资源关闭失败，弹窗会保留并显示原因，可重试或重新打开，不要手工删除数据库。

纯对话示例：

```text
介绍一下你自己，说明你能执行哪些工具。只回答，不修改文件。
```

下一轮：

```text
回顾上一轮的两项工具能力，再给我一份上海秋天两日旅游攻略，200字左右。只回答，不修改文件。
```

本机验收已通过这两轮真实 Right Code 对话，第二轮正确引用第一轮内容。攻略未联网核对营业时间，验收目的是对话、上下文和状态闭环。

![运行中：思考、计时、停止本轮、发送禁用](images/app/running.jpg)

![完成：绿色状态与可继续输入](images/app/completed.jpg)

以上为实际 App 同一前端的本机浏览器验收截图，非设计效果图；原生窗口采用相同页面和后台。

### 会话授权模式（v0.6.6）

点击“新建会话”或⌘N，在弹窗选择授权模式。默认选中**完全授权**，点击“创建会话”后，该会话内已启用工具不再逐项弹出授权确认，多轮对话、停止后继续、退出后恢复均沿用此设置。也可选择**按需确认**，继续使用原有单次/本轮批准方式。顶部显示当前模式。

已有会话：右上角“•••” → 授权模式 → 完全授权 → 保存授权模式。运行中的会话需先停止或等待结束再改。新会话默认仍为完全授权，不继承其它会话选择；旧会话升级后保持按需确认，需要时自行切换。

完全授权覆盖已经配置并启用的工具，不自动安装新工具或跳过工作区/受保护分支/明确禁止项；“只回答，不改文件”仍按只读任务处理。缺少目标路径、业务信息等情况属于需求澄清，仍会正常询问。

TUI命令：

```text
/new                  # 创建默认完全授权会话
/new ask              # 创建按需确认会话
/permissions          # 查看当前会话模式
/permissions full_access
/permissions ask
```

新会话默认值可配置为：

```json
{"permissions": {"newSessionMode": "full_access"}}
```

该默认值只影响随后创建的会话，已存在会话以数据库记录为准；无需修改Right Code密钥或模型配置。升级前退出旧App/TUI，v1/v2/v3数据库会自动一致备份并迁移到schema4，原会话、消息和记忆保留。回退旧版本时需恢复配套的数据库备份。

## 3. 如何判断结束，如何停止和退出

| 界面状态 | 含义 | 操作 |
|---|---|---|
| 橙色“正在准备/模型正在思考/正在执行工具”+计时 | 任务仍在运行 | 等待，或点“停止本轮” |
| “正在收尾，请稍候” | 正文生成完，但结果/上下文/快照还在保存 | 等待，不把文本不再增长当完成 |
| 绿色“本轮已完成，可以继续提问”+每轮完成标记 | 本轮 Runtime Task 已返回 | 可继续；是否测试通过仍看工具和测试记录 |
| “等待你的回答” | Agent 发出 ask_user | 点选项或输入回答，不会新建竞争任务 |
| “正在停止”→“本轮已停止” | 正在取消并保存执行结果 | 停止结束后可继续对话 |
| 红色“本轮失败” | 模型/工具编排异常已结束 | 看实际错误后重试，不冒充成功 |
| “连接中断，任务状态待确认” | 视图与后台失联 | 等待重连；禁止推断后台已完成 |

“停止本轮”只取消当前任务；已经修改的文件不自动回滚。关闭原生窗口、点“退出 App”或按 Control+C 会退出整个应用进程，保存已确定状态，关闭 MCP/数据库/监听；终端收到 SIGINT 返回130。Cmd+C 保持正常复制。退出路径省略新的 after 快照，避免为退出又等待全仓扫描；下次启动核对未完成操作。

浏览器模式关闭标签只关闭视图，后台继续；用页面的“退出 App”或启动终端的 Ctrl+C 结束进程。浏览器或宿主 App 可能拦截页面的 Control+C，因此浏览器模式以退出按钮、终端 SIGINT 为可靠退出方式。TUI 中 Ctrl+C 同样退出整个进程，界面停止按钮仅停本轮。

## 4. 修改 media_platform、review 和测试

选择 `byteview-mp-media_platform` 后可以直接给改代码任务。先交代目标、范围和验收要求，Agent 会读取规则、搜索、读写文件和执行 Shell；用户仍需审阅实际 diff。不要在业务仓中用实验性修改验证 App 本身。

```text
先阅读 AGENTS.md 和目标模块 spec，说明实现计划和涉及文件。
完成[具体需求]，只修改相关文件；保留已有用户改动。
完成后 review 自己的 diff，按仓库规则运行可用测试，列出命令、退出码、问题和未验证项。
不要自行提交、推送或部署。
```

后续可追问“检查 git diff，有哪些回归风险？对刚才改动补充并运行相关测试”。Agent 的“已完成”不替代 CI；看实际执行的工具结果和报告。

Finder 不继承 `.bash_profile` 的完整运行环境。启动器补充常见用户工具 PATH，但不会自动导出公司环境、Go版本、私有模块认证或任意 profile 脚本。需要特定 Go 环境时，从已配置的终端运行 `kaki-agent -C ...`，或按项目约定配置 `tools.exec.pathAppend`；先用终端核验：

```bash
command -v go
go version
git status --short
kaki-agent -C /path/to/repo doctor
```

Kaki 的边界检查不是操作系统沙箱。v0.3仅通过argv启动支持的只读Git/测试命令，拒绝任意Shell脚本、管道和重定向；获准的测试仍使用当前用户权限，可以产生文件/网络副作用。只读任务不建立工作区快照；首次获准写入或执行测试前才建立before。快照只覆盖文件，不撤回浏览器/网络副作用；人工恢复预览保留在 TUI：

```bash
kaki-agent -C /path/to/repo tui
# 输入 /undo，查看预览，按提示输入 RESTORE 才执行无冲突文件恢复
```

## 5. 配置和持久化

继续使用 `~/.kaki/config.json`，字段与优先级保持兼容：CLI > 非空 KAKI_ 层级环境变量 > JSON > 默认值。Right Code 的 apiBase/apiKey/model 只在后台读取，App 不显示密钥，也不需要重新填写。新机器用 `kaki-agent setup` 隐藏输入，不把密钥放入命令行或 Git。

- `~/.kaki/app-workspaces.json`：最近的项目路径。
- `~/.kaki/app/instance.lock`、`instance.json`：单实例与本机临时访问凭据（0600）。
- `~/.kaki/projects/<项目名>-<路径hash>/kaki.sqlite3`：完整会话、工具、Turn、记忆和窗口状态。
- 同项目状态目录的 archives/artifacts/checkpoints/browser-profile：原文归档、大输出、独立 Git 快照、浏览器独立会话。

第一次打开v1/v2/v3/v4数据库先自动一致备份，再升级至schema5，保留会话、归档和decisions，补齐会话授权字段。原始历史不清空；回滚旧程序必须使用匹配的备份，不能直接降级写v5。不要删除数据库来解决认证失败，密钥与历史是不同状态。

## 6. 常见问题与验证

“App 已经运行”表示单实例复用；原生窗口会显示。如果启动/退出阶段暂不可访问，等当前动作完成再重试，不要并行启动多份。模型401/403先核对 Right Code 渠道和密钥状态；MCP连接失败会有提示，不影响原有本地文件/Shell工具。大仓库有嵌套 Git/worktree 时，快照警告应单独处理，不能据此说模型认证失败。

```bash
cd /Users/bytedance/github/kaki_agent-v0.3
uv run ruff check .
uv run ruff format --check .
uv run python -m compileall -q src
uv run pytest -q
node --check src/kaki/ui/app.mjs
node --test tests/ui-state.test.mjs
# macOS 有图形桌面时，显式验证原生窗口进程退出
KAKI_TEST_NATIVE=1 uv run pytest -q tests/test_app_process.py
# 会真实调用模型，可能产生费用
kaki-agent -C /path/to/repo doctor --probe
```

自动化验证涵盖会话持久化、归档/恢复、快照收尾时禁止提前报完成、ask_user、鉴权、断线状态、真实进程退出与 TUI 退出。GitHub Actions 在 Linux 跑同一套无原生窗口测试；macOS原生启动与进程退出需要本机验收。实现细节和字段定义见 [架构](architecture.md)、[App契约](module-spec/app.md)、[内核契约](module-spec/core.md)。

### v0.2 本机验收记录（2026-11-17）

| 验证 | 实际结果 |
|---|---|
| Python 完整回归 | 42 passed，1 skipped；跳过项为默认不自动拉起原生窗口的测试 |
| macOS 显式原生测试 | KAKI_TEST_NATIVE=1 启用后，原生/无窗口两个 SIGINT 测试均通过：退出130，实例文件移除，HTTP监听停止 |
| Node 界面状态测试 | 8 passed，含收尾、断线、关闭中与已退出的区分 |
| ruff / compileall / JS语法 / wheel | 通过；wheel 包含5个 UI 静态资源 |
| 真实 Right Code 对话 | 自我介绍→引用前文并输出上海秋游攻略；均 completed，无文件修改 |
| 真实 Shell / 停止后继续 | sleep40 完成；sleep60 运行中停止，Turn cancelled、工具结果保守标 UNKNOWN；随后对话成功 |
| 会话管理 | 新建、重命名、归档/恢复，重启后历史与标题保留 |
| 工具卡片 | 修复并复核历史/实时同一工具不再重复出现 |
| App退出 | 点击退出后进程0退出、HTTP监听关闭、实例记录清理 |

交互操作与截图在本机浏览器中完成，原生 WebKit 窗口已实际启动并完成进程测试；原生窗口的自动化控制接口超时，因此未声称通过自动化点击原生红色关闭按钮。浏览器页面的 Control+C 可能被宿主截获，测试以退出按钮和进程 SIGINT 为准。

![停止本轮后输入恢复可用](images/app/stopped.jpg)


## 完全重复工具调用保护（v0.5.2）

默认同一工具与相同JSON参数连续允许3次，第4次在执行前结束本轮，状态interrupted，原因repeated_tool_calls。调用ID、JSON键顺序不影响比较；改变参数或工具会重新计数。此前操作、测试和日志保留，App/TUI继续可用，可以调整任务后提交新Turn；不会自动撤销文件，也不会额外调用模型总结。

在现有配置的agents.defaults中设置maxRepeatedToolCalls，0表示关闭，1–200表示允许连续次数。只读轮询profile可由本地配置设置allowRepeatedCalls=true，且capability必须为external.read；它仍受原权限、超时与主循环上限控制。修改配置后重启已有进程。不是所有工具失败或所有无进展场景都会触发，A-B交替调用仍由既有主循环预算约束。


## 意图识别与Query改写的独立LLM额度（v0.7）

需要模型增强时，两组件分别请求，可同时运行；默认各3次，包含首次调用与最多2次重试。一项成功后另一项失败只重试失败项，不借用另一项额度，不与主loop或其它会话共用计数。hybrid遇到简单输入仍可完全使用本地策略，不强制多发请求。

```json
{
  "understanding": {
    "intent": {"strategy": "hybrid", "llm": {"maxAttempts": 3}},
    "rewrite": {"strategy": "hybrid", "llm": {"maxAttempts": 3}},
    "llm": {"timeoutSeconds": 10, "retryDelaySeconds": 0.25}
  }
}
```

网络/上游错误、超时和无效结构在本组件额度内重试，最终失败回退本地，取消不再重试。认证失败直接报告/回退，不重复撞同一密钥。`understanding.completed`事件中可查`llm_attempts`、`fallbacks`及`strategy.quotas`；model_calls按`understanding.intent`和`understanding.rewrite`独立记账。两个组件都耗尽时最多6次私有模型尝试，主loop仍使用自己的循环预算。


## 会话自动命名（v0.7.2）

新建时可以留空名称：第一次任务会概括成短标题，例如长任务“读取仓库…修改参数解析失败退出码…运行测试…”显示为“调整参数解析异常退出码”。默认先本地概括，再独立限时模型精炼；失败不影响任务。之后继续聊天不会更换标题。创建时明确命名或使用菜单手动改名后，自动结果不覆盖它；历史会话也不批量改名。

如希望不额外调用模型，在本机config.json设置`"sessionTitles": {"useModel": false}`；仍有本地主题标题。默认命名最多一次额外模型尝试、30秒，不共享intent/rewrite额度。模型调用总数可能含session_title，请按kind区分主循环次数。原任务和工具记录始终保留，名字不是任务已完成的声明。
