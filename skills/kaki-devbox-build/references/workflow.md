# Devbox编译工作流

主机和用户由可信profile环境KAKI_DEVBOX_TARGET指定；模型参数没有自由SSH命令、主机或系统安装入口。

1. `devbox-inspect`确认Linux、Go/Blade路径及连接身份。当前探查脚本兼容系统Python3.5；BPT没有独立binary不代表Blade插件不可用。扫描受限时不能断言没有仓库。
2. 在对应本机单Git项目调用`devbox-prepare`：

```json
{"repo":"sdk","branch":"codex/rtc-minus999-native","commit":"<40位已提交SHA>","task":"rtc-validation-<日期>"}
```

以上转为arguments数组：`["--repo","sdk","--branch","codex/rtc-minus999-native","--commit","<SHA>","--task","<task>"]`。
脚本只从当前匹配的本机仓创建Git bundle，经SSH/SCP传给用户自己的Devbox，校验SHA256后克隆到`~/.kaki-devbox/workspaces/<task>/<repo-name>`，创建独立codex验证分支。不复制密钥、不要求Devbox能访问Codebase、不修改既有远端代码或分支。源码仅包含选定提交；未提交文件不会传输。已有目录无owner标记、HEAD不同或tracked文件脏时拒绝覆盖，换新task目录。

3. 启动后台任务：`devbox-build`。

若Devbox对cpputil/log@1.0.0-streamlog、cpputil/metrics_sdk@v1.3.13、cpputil/program@1.0.0以及传递依赖cpputil/metrics2@dev、log_market/CppLogSDK@master、cpputil/consul@1.0.0、inf/monitoring-commons-cpp@v1.0.30、cpputil/env@master拉取报publickey认证失败，在本机SDK项目调用`devbox-dependencies`，arguments=`["--task","<task>"]`。适配器先按父依赖顺序核对本机SDK与固定log/program/metrics_sdk依赖的BUILD声明，再用本机现有Git读取权限制作指定版本bundle并逐项验SHA，导入task下的`.git-dependencies`。worker仅在构建子进程中设置Git URL重写，兼容Git2.29，不传凭据、不改全局Git配置。依赖回执记录repo/ref/qualified_ref/commit/bundle_sha256/path；同名分支/tag优先分支，按git clone -b语义选择并记完整refs路径；本机也无读取权限时明确失败，不绕过ACL。然后使用新job ID重试构建，保留旧失败记录。

```text
--repo sdk --task <task> --mode sdk-build --job sdk-build-<sha8> --timeout 1800
--repo sdk --task <task> --mode sdk-test --job sdk-test-<sha8> --timeout 1800
```

`sdk-build`执行`bash ./build.sh`；`sdk-test`执行`bash ./build.sh test`。首次在专用根初始化Blade，输出只进入专用工作区。后台worker有进程组和超时上限；同一任务根的构建串行。job ID固定，同参数再次start返回既有状态，不重复编译；不同mode不能复用同一job。

旧项目tarfile下的Blade可能排在PATH最前且不支持--enable-bpt。若主机已有官方/opt/tiger/typhoon-blade/blade，构建进程优先使用它并在专用根重新blade init，记录实际blade_path；不更新或覆盖机器的旧Blade，不修改全局Shell配置。BPT依赖由新版Blade按仓库配置处理。

SDK构建输出另存该job的sdk-output目录并记录库SHA，避免随后build.sh test删除checkout/output后丢失联动物料。Media链接时同时核对源码与SDK产物来源SHA。

旧锁定SDK的cgo回调若在Clang C99下因implicit-function-declaration失败，先保留准确源码/编译器/失败job证据。普通构建仍保持严格策略；需要兼容时由管理员另配固定SDK SHA、repo=media、mode=media-build及`--cgo-compat legacy-callbacks`的可信profile，动态参数仅task/job/timeout，并单次批准。它只把该类C诊断降为警告，记录cgo_toolchain.compatibility，不修改SDK源码或关闭其它编译错误；不代表已验证真实RTC回调功能。查询旧job终态后用新job，不改写原失败记录。

4. 持续查询`devbox-status`：`["--task","<task>","--job","<job>","--wait","20","--lines","40"]`。每次等待最多30秒。只有result.status=succeeded且exit_code=0才证明该实际命令成功；start返回0或查询返回0不代表编译通过。failed保留日志并分析；worker消失但无终态为unknown，先查同一job/日志，不盲目重新start。

5. SDK构建完成后，在Media项目准备同一task的Media源码，然后：

```text
--repo media --task <task> --mode media-build --job media-build-<sha8> --sdk-commit <SDK完整SHA>
--repo media --task <task> --mode media-test --job media-test-<sha8> --sdk-commit <SDK完整SHA>
```

联动验证用独立job目录里的go.mod/go.sum和replace覆盖，不改变正式依赖。使用Go1.23、CGO_ENABLED=1和新SDK库目录。Media编译直接`go build -o <jobdir>/byteview_mp_media_platform .`，测试使用仓库`make test ARGS=./business_module/... -count=1`。

**为什么不直接复制Media build.sh执行：** 它会追加HOME下netrc并向`/opt/tiger/...`、`/usr/lib/...`写共享依赖。隔离验证复用已有工具/依赖，使用临时modfile和进程环境，不运行这些全局写入。缺库时按真实错误补齐专用目录依赖，不能暗改系统或生产服务。

worker与日志位于`<task>/.kaki-jobs/<job>/`；本机回执在当前项目state/workflows/devbox。Agent退出或SSH断开不取消后台构建，恢复后查询同一job；超时由worker终止自己的构建进程组。完成报告保留主机、源码SHA、新分支、实际argv、日志路径、退出码、SDK库SHA及联动modfile信息。SDK发布、服务部署与MR合并不是本Skill动作。

脚本按包内容hash安装到本机skill-runtimes，远端worker也按hash保留；开发源文件更新不改正在使用的执行副本。升级时在空闲轮切换profiles并重启加载，不禁用校验，也不删除旧job或日志。远端脚本仅用Python3.5标准库；本机适配器使用Kaki的Python3.12环境。

BPT安装后的rapidjson:1.1.0还声明middleware/sonic-cpp@1.1.0。固定镜像清单包含这第九项：prepare时读取已有远端父BUILD，首次尚未安装允许等待构建下载，SDK成功前必须核验该声明及SHA；不改BPT包。

Media私有Go模块下载停滞时，devbox-go-cache --task <task>仅在Mac下载/读取go.mod/go.sum和replace声明的模块物料，含CI指定init-patcher@v0.0.5；比较远端缓存缺项后传mod/info/zip归档，校验SHA和路径并准备专属file GOPROXY。不会在Mac编译业务，不传凭据，不改全局Go配置。build只覆盖本次环境GONOPROXY=none，Go原有go.sum校验保留。缺失模块版本明确报错，不任意扩大目录或修改正式依赖。

Media是独立clone时不要求SDK位于相邻目录。go-cache会按远端已准备的SDK完整SHA读取相邻SDK或默认锁定镜像 `~/.kaki/dependency-sources/cpp-sdk-<sha12>` 的Git对象；只接受匹配的SDK origin和准确提交，不读取工作树里的未提交modfile。镜像位于自定义配置目录时，由管理员在可信profile的env设置绝对路径 `KAKI_DEVBOX_SDK_SOURCE`，不开放给模型自由选择；空值保留默认查找。找不到准确源码时先准备锁定镜像/配置来源，不把缺目录当成缺少git，也不盲重试构建。

devbox-cancel --task <task> --job <job>仅对经PID/父子关系/进程组核验的本任务发取消信号，未知或复用PID拒绝；新worker终态为cancelled，旧worker可能记录failed/-15。取消后查原job直到终态，再使用新的job ID，源码和产物保留。

Media native构建还需要build.sh声明的ONNX与白板SDK。用devbox-build --repo media --mode media-deps --task <task> --job media-deps-<sha8> --sdk-commit <SDK完整SHA>先准备：仅从go.mod锁定的byteview-silero-vad提取其onnxruntime.tar.gz、执行锁定白板模块自带下载器，输出到本job私有目录并记录SHA；不运行会改netrc/共享库的整个build.sh。media-build必须核对NativeDependencyManifest，使用对应头文件/库；构建后通过配套loader --list验证实际解析到同一SDK库SHA。

分层验证：media-build为CGO=1的Linux原生编译及ELF依赖解析；media-test遵循README/Makefile/CI的CGO=0 Stub单元测试，不混称原生Go测试。C++ SDK自身的callback/EventBus原生测试另外执行，测试数量以所选SDK提交的实际输出为准。此流程不启动服务或模拟真实RTC会议。

## 本地提交与锁定SDK依赖

prepare校验本地refs/heads/<branch>等于完整SHA，再生成并校验bundle；无需先推送，未提交文件不会传输。Git SSH认证缺失仅阻塞push/MR，不自动阻塞已有源码的隔离编译。相同task的owner/HEAD/产物校验仍执行，不能冒充远端已验证。

Media构建需要同一task下的SDK源码和对应sdk-build产物。若capabilities提供devbox-sdk-prepare-<sha12>，先核对它的锁定版本与当前go.mod一致，再用该profile仅传--task准备SDK；固定源码镜像是管理员从本地SDK仓按锁定SHA创建的独立副本，不能修改SDK源码或改用其它版本。随后用原devbox-build的sdk-build模式并查同job终态，再准备Media精确提交，依序media-deps/media-build/media-test。缺少SDKprofile或依赖物料时给出实际缺口，不能仅因未push就宣告不能编译。


Media会话使用锁定SDK镜像时，`setup_locked_sdk_source.py`现在会在已有授权dependencies基础profile的前提下，同时生成`devbox-sdk-dependencies-<锁定SHA前12位>`。发生SDK Git依赖认证失败时优先调用与当前SDK完整SHA匹配的该profile（只传`--task`）；通用`devbox-dependencies`要求在SDK工作区，不能从Media cwd执行，也不能借旧SDK的固定profile。更新配置后重启空闲App/TUI载入，再恢复原会话、查询旧失败job并用新job重试；用户在问题里回复“继续”不会安装能力。


BPT传递依赖以远端实际父BUILD为准：依赖准备先查询受信dependency-plan，rapidjson声明的sonic-cpp只在已知1.0.0/1.1.0白名单内选择，并记录路径、内容SHA和ref；未知或含糊声明拒绝。不同ref用不同本地缓存，远端镜像继续按commit寻址；不修改父包。旧默认1.1.0仅用于父包尚未安装时的准备，真正构建成功前必须匹配已安装声明。旧失败job保留，补齐物料后用新job重试。
