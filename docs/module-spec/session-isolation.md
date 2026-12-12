# 会话并发与执行目录契约（v0.7）

入口：App、TUI、单轮CLI。实现：`session_workspace.py`、`workspace.py`、`runtime.py`、`app_controller.py`；调用入口保持 `kaki-agent -C <源仓库>`。本功能是同一应用内多个会话的并发执行，不是多Agent任务分派。

## 控制流与数据流

```mermaid
flowchart TD
    UI[App界面 / HTTP] -->|C：按workspace_id、session_id提交| P[AppController]
    P -->|C：运行/停止 A| EA[Engine A / Runtime A]
    P -->|C：运行/停止 B| EB[Engine B / Runtime B]
    EA -->|C：准备或恢复专属目录| WA[Worktree A / 私有分支]
    EB -->|C：准备或恢复专属目录| WB[Worktree B / 私有分支]
    EA -->|C：组装上下文、调用模型和工具| LA[Loop A / Context A / Provider A]
    EB -->|C：组装上下文、调用模型和工具| LB[Loop B / Context B / Provider B]
    LA -->|D：读写、测试输出| WA
    LB -->|D：读写、测试输出| WB
    EA -->|D：A的消息、Turn、工具、用量| DB[项目SQLite / 短事务WAL]
    EB -->|D：B的消息、Turn、工具、用量| DB
    EA -->|D：带session_id的事件| P
    EB -->|D：带session_id的事件| P
    P -->|D：仅更新当前会话正文，汇总侧栏状态| UI
```

## 资源与领域边界

- `AppController.engines[workspace_id]` 保留项目导航/事实查询用的默认Engine；`project_workspaces` 保存规范源工作树，不能用执行目录替换最近项目路径。
- `session_engines[(workspace_id,session_id)]` 保存实际执行对象。同一Session最多一个App Task/Runtime Turn；不同Session拥有独立Runtime、Provider、UnderstandingService计数器、ContextEngine、工具选择、权限、问题Future和增量草稿。
- 项目导航Runtime只读历史，`initialize(...,prepare_workspace=False)` 不创建worktree、不连接MCP、不按一个项目锁批量改写其它会话。实际发送在preparing阶段准备该会话执行目录。
- 多Runtime各自拥有Store连接及worker，连接同一个项目SQLite文件。消息、窗口和工具记录按Session/Turn隔离，外部I/O不占数据库事务。
- 显式项目长期记忆和只读项目规则/Skill继续共享；不能把它们当作某个会话的临时上下文、工具结果或新增授权。归档/附件为不可变内容引用并校验来源。

## 配置与Workspace字段

`runtime.sessionIsolation=worktree` 默认开启。`shared` 是旧行为兼容模式，同一项目仍只接受一个活跃任务。已绑定独立目录的会话恢复时继续使用原目录，不因切换默认值而悄悄改写源仓库。

| 字段 | 语义与构造 |
|---|---|
| Workspace.root | 实际执行工作树；工具、测试、Git和MCP的工作目录 |
| source_root:Path/null | 独立模式下的规范源目录，普通Workspace默认null |
| execution_session:str | 隔离会话ID，默认空；只由宿主绑定 |
| project_root属性 | source_root或root，用于导航与源项目身份 |
| id / state | 沿用规范源路径派生的项目ID及项目状态目录，防止每个worktree变成另一个项目 |
| runtime_state属性 | 独立模式为state/sessions/session_id；兼容模式为state |

文件工具接受源仓库绝对路径时，先映射到当前会话副本，再做原有路径/凭据/嵌套Git检查。结构化命令的规范argv也进行相同映射，防止格式化实际写回源文件。Agent仍应优先使用相对路径。`{workspace}` 为执行目录，可信命令的 `{state}` 为runtime_state。

## 持久化与准备过程

SQLite升级至schema5，为schema1–4先生成0600的一致备份。新增 `sessions.execution_json TEXT NOT NULL DEFAULT '{}'`，不删除或重写旧会话事实。`Store.set_session_execution` 保存描述并写 `session.execution` 事件；旧数据为空，第一次执行时才建立目录。

描述字段：mode=worktree；status=creating/ready/failed；source_root、path、branch；created_at；成功后base_commit、source_stamp；previous_attempts记录中断/失败的旧目录与分支。只有宿主可写，模型文本不能指定执行根。

1. 按源Workspace.id与Session读记录。ready目录必须位于本项目state/worktrees内，目录名绑定当前Session，且Git common dir确实属于源仓库；原分支之后可以被正常开发操作切换。
2. 新建时取得Session租约；短期取得源目录准备租约，串行初始化基线，不把它持有到模型循环。其它已准备会话仍可执行。
3. 先保存creating描述，再创建唯一 `kaki/session-<session>-<nonce>` 分支和worktree。源仓库没有首个commit时，以独立空树commit建立会话基线，不切换源HEAD或用户index。
4. 基于固定commit复制可见Git差异和允许的非忽略未跟踪文件。拒绝凭据路径，不复制忽略的依赖/产物；未跟踪单文件16MiB、合计128MiB，差异64MiB上限。准备前后复核源HEAD和差异指纹，源目录变化时失败关闭。
5. 成功保存ready，绑定运行资源，再创建/执行Turn。每个会话的execution.lock、shadow Git、浏览器profile/输出、MCP日志、飞书暂存与workflow输出位于runtime_state。

每个Git准备子进程有60秒上限及独立进程组；取消时终止该进程组并等待已知结果，再保存失败状态和释放租约。失败/中断目录保留，不force删除、reset或清理用户代码。重试使用新nonce，旧目录记录进入previous_attempts。ready目录丢失或改属其它仓库时明确失败，不自动重建掩盖历史改动。

## 并发、恢复和界面

- send先核对项目Store中的Session，再选择/建立会话Engine；异步校验后再次检查同Session busy。同项目其它Session运行不阻塞新任务。
- stop/answer/archive/权限变更按具体Session查Engine，不能操作另一个会话的Task或Future。
- `workspace.changed` 新增顶层session_id、project_busy。live属于该Session；project_busy是项目内任一任务活跃的汇总。
- `sessions[]` 新增busy、phase；`detail`新增execution。前端在worktree模式只把匹配当前sid的live写入正文；其它事件更新对应侧栏，不能覆盖当前问题/草稿。shared模式沿用项目占用提示。
- 浏览器profile即使在配置中指定固定路径，隔离会话也改用专属profile/输出目录；同一会话恢复复用其目录。
- 恢复逐Session探测对应execution.lock，不能以一把空闲项目锁把另一个进程活跃的Turn标interrupted。
- 删除工作区须所有Session都空闲，关闭全部Runtime并移除导航；worktree、分支、历史和产物保留。关闭App则分别取消并收尾各会话。

App展示实际目录与初始分支。TUI `/workspace` 返回源目录、执行目录和持久记录；headless runtime.ready含project_root/execution_root。

## 修改交付与限制

改动不自动写回源工作树。检查会话目录的diff，在该目录按任务精确暂存/提交，走独立分支MR，或由用户显式cherry-pick已检查的commit。原目录未提交改动和index保留，初始化副本不继承用户暂存区的提交意图。

Git对象库、远端引用、服务商账户额度及外部平台资源不是独立副本。Git原生锁和checkout保护处理共享引用冲突，平台写操作仍依赖其revision/幂等机制；worktree不是OS沙箱。项目记忆保留原有共享语义。忽略的venv/node_modules不自动复制，依赖应在执行目录按仓库规则准备。旧文件快照仍保留，但只应在其记录的原执行目录中恢复。

测试：`test_parallel_sessions.py` 覆盖同名文件并行读写（含重复tool_call_id）、独立快照/浏览器目录、停止隔离、跨实例恢复、dirty/CRLF与源index保留、HTTP/WS路由、准备期取消与重试；其余内核回归显式使用shared模式保留旧契约验证。
