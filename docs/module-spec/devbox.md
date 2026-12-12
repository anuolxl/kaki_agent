# Devbox compilation Skill

The Agent/Right Code connection, local SQLite and TUI/App remain on macOS. The `kaki-devbox-build` Skill delegates source/dependency preparation and build/test execution over a target fixed in trusted command-profile environment `KAKI_DEVBOX_TARGET=user@host`. It is not a remote Agent deployment, SSH daemon or arbitrary shell tool.

## Components and control/data flow

`Kaki task → Skill selection → kaki_command → pinned local adapter → SSH → Python3.5 stdlib worker → dedicated Git checkout/build child → status.json + build.log → SSH status → paired ToolResult → next model step`.

`devbox_probe.py` observes metadata. `workflow.py` transfers an exact-commit Git bundle with SHA256 and returns private local receipts. `remote_worker.py` creates an owner-marked private root and new validation branch, starts bounded detached builds and records terminal facts. Profiles register no free host, command, key, system install, SDK publication or deployment parameter. Repo identifiers are restricted to `sdk` and `media` and must match the active local workspace.

## Local profiles

| Name | Capability / timeout | Accepted suffix flags |
|---|---|---|
| devbox-inspect | external.read / 100s | none |
| devbox-prepare | external.write / 1500s | repo, branch, commit, task |
| devbox-dependencies | external.write / 1500s | task; nine fixed SDK/parent/BPT BUILD dependencies only |
| devbox-go-cache | external.write / 1500s | task; materializes declared Go module archives only |
| devbox-cancel | external.write / 100s | task, job; verifies owned process group |
| devbox-build | external.write / 100s; starts background job | repo, mode, task, job, sdk-commit, timeout |
| devbox-status | external.read / 100s | task, job, wait, lines |

Prefix arguments fix the action and local state directory. SSH target and agent socket use administrator config, never model-generated options. Source and worker scripts are SHA256-pinned in a content-addressed `skill-runtimes/kaki-devbox-build/<package-sha>/` directory; installing a newer Skill leaves active versions intact. Every remote write still follows normal once-scoped approval. Config installation preserves existing custom protected branches, explicit disabled push/MR settings and provider secrets, and backs up config mode0600. The selected Python venv path is kept lexically absolute rather than resolving its symlink away from its environment.

## JSON contracts

| Object | Fields / defaults | Constructor and consumers |
|---|---|---|
| Request | action required: upload/prepare/dependencies/go-cache/start/status/cancel; repo sdk/media; task slug≤80; commit 40 lowercase hex for prepare; branch validated locally; job slug for start/status; mode sdk-build/sdk-test/media-deps/media-build/media-test; sdk_commit required for Media link; timeout=1800,30..7200; wait=0,0..30; lines=40,1..120 | Local adapter argparse→remote dispatch; unknown modes/IDs fail |
| Owner marker | schema=1,owner_uid,created | owned_root; existing foreign/unmarked directories refused |
| Source record | repo,path,branch,source_commit,bundle_sha256,prepared | prepare→source-<repo>.json; worker verifies HEAD and preserves original repos |
| Job record | schema=1,task,job,repo,mode,sdk_commit,timeout,status,created; pid/child_pid/phase/started/command/cwd/go_version/source_commit/linked_sdk/exit_code/ended/error appear during execution | exclusive job directory; worker atomic JSON replacement; status returns original/derived state |
| Linked SDK | source_commit,library,sha256,modfile,runtime_libraries | Media build plan; exact SDK commit and existing compiled lib required |
| SDK build manifest | schema=1,job,source_commit,artifact_root,libraries[{path,sha256,size}] | SDK build copies outputs into its job directory; Media checks source/artifact provenance even after SDK test clears checkout/output |
| Local receipt | target,request,result | state/workflows/devbox/<task>-<job-or-repo-or-action>.json (cancel uses cancel-<job>); recovery/audit |
| Launch receipt | pid required | job/launch.json records the spawned worker independently of its queued/running/terminal status; status uses it to detect a lost queued worker |
| Dependency manifest | map of log/log_sdk/metrics2/metrics_sdk/program/consul/monitoring/env/sonic to repo,ref,qualified_ref,source_commit,bundle_sha256,path; optional declaration{path,sha256} | local Git read→bundle→remote bare mirror; dependencies.json; worker verifies fixed ref and commit before applying process-local URL rewrites |

Job phases: queued→running→succeeded/failed/cancelled. Missing worker without a terminal receipt is unknown; do not replay start. Same job and same mode reuse its result; different repo/mode/SDK cannot reuse that job. Builds sharing one task root acquire a build lock. Startup creates a new session; SSH disconnect/Agent exit does not cancel it. Build child has a 30..7200s deadline and process-group termination on timeout.

## Compilation semantics

SDK uses its canonical build.sh/build.sh test with Blade initialization confined to the dedicated root. When present, the official `/opt/tiger/typhoon-blade/blade` precedes legacy project-local Blade in the build process PATH, recorded as blade_path; user shell configuration and existing tool installations are not rewritten. Blade/BPT may populate their normal shared toolchain/package caches while resolving the repository's declared dependencies. Media builds use Go1.23/CGO=1; its unit tests use the repository-prescribed CGO=0. Both use temporary go.mod/go.sum with SDK replace and GOWORK=off. The library must match both the manifest's source commit and SHA256. `go build` output and logs stay in job directories; `make test` uses the repository's prescribed environment. The original Media build.sh writes netrc/shared system library directories, so it is not run as a whole in a shared validation environment. Tracked-source changes from any build are retained and reported as failed, never silently discarded.

Successful SSH/start/status return codes do not imply build success. Only terminal job status and actual child exit code prove a command result; report source SHA, command, log and SDK library SHA separately. No tests publish SDKs, change formal go.mod, deploy services or merge MRs. Existing user worktrees/index/branch refs are not reused/reset/stashed. Git bundle transfer contains committed objects, not uncommitted edits or separately managed LFS data; missing build dependencies must be diagnosed explicitly.

## Validation and installation

If Devbox Git SSH authentication is absent, `devbox-dependencies --task <task>` reads the nine fixed SDK/parent/BPT BUILD versions through existing local Git authentication and transfers Git bundles. It does not send credentials or bypass a repository ACL. The worker uses `GIT_CONFIG_PARAMETERS` (compatible with the actual Git2.29 host) to redirect these exact URLs to task-local bare mirrors only for the build child; no global Git config changes or agent forwarding. Parent BUILD declarations are checked in dependency order even on an empty cache. Qualified refs prefer refs/heads over refs/tags, matching git clone -b when both names exist with different commits; qualified_ref is added to new receipts while old receipts remain readable. Unknown dependencies still require their real read access and fail explicitly. Git network operations use BatchMode/connect/keepalive limits instead of waiting indefinitely for interactive authentication.

`tests/test_devbox_skill.py` exercises exact bundle→isolated branch, original index/HEAD preservation, dirty/foreign directory refusal, job identity, actual local fixture child exit/log, Python3.5 syntax and target injection rejection. These fixtures do not contact a real Devbox. Real SSH/SDK/Media verification is executed by Kaki through configured profiles and recorded in its session.

`uv run python scripts/setup_development.py --harness <be-vcs> --python <Kaki venv Python> --devbox-target <user@host>` installs the self-contained Skill and seven profiles without logging in or starting a build. Restart App/TUI to read changed profiles. Keep the target out of public source; no private keys or model API keys are transferred.

BPT rapidjson 1.1.0 itself declares middleware/sonic-cpp@1.1.0. That fixed source mirror is allowed by the pinned workflow; its declaration is checked on the remote when installed, and must be present and match before an SDK build/test can report success if this mirror was prepared. JobRecord.dependency_declarations={} is optional for old receipts; entries contain the parent BUILD path/SHA256. This reads package metadata without modifying BPT caches.

## Go source cache materialization and cancellation

The actual Devbox has GOPRIVATE/GONOPROXY bypassing proxies, no usable Git SSH identity and an unauthenticated company proxy returning401. devbox-go-cache parses the committed Media/SDK go.mod requirements and main replacements, includes metadata from go.sum and the CI init-patcher v0.0.5 tool, inventories missing remote archives, and copies only declared .mod/.info/.zip files from the local module cache. Missing archives may be downloaded locally with existing local authentication; no local business compilation occurs. A SHA256-checked tar is validated for paths, file types/counts/sizes and exact source commits before extracting into a task-private file GOPROXY. Go continues checking existing go.sum. No credentials, netrc or keys are transferred; no global Go settings or formal modfiles change.

Local SDK metadata does not require a sibling checkout. The adapter tries the existing sibling SDK and then the default locked mirror `~/.kaki/dependency-sources/cpp-sdk-<sha12>`. A trusted profile can set optional `KAKI_DEVBOX_SDK_SOURCE` to an absolute source directory when its config/mirror lives elsewhere; empty values retain default discovery. An explicit source is authoritative, with no silent fallback. Every candidate must have the exact C++ SDK origin and contain both go.mod/go.sum at the remote prepared full SDK SHA. Only `git show <sha>:<file>` reads committed blobs: local edits, index, branch and formal dependencies remain untouched. Missing/mismatched sources fail before archive transfer with a source-recovery message rather than the misleading missing-git error caused by a nonexistent cwd. `tests/test_devbox_skill.py` covers a nonadjacent locked mirror, staged user edits, explicit source, wrong origin/commit, blank overrides and absent directories using local Git fixtures.

GoProxyManifest{path,bundle_sha256,media_commit,sdk_commit,module_count,file_count} is stored as task/go-proxy.json. Transfer manifest has schema=1 and files{relative_path:size}; maximum3000 required modules/12000 metadata versions/20000 files/8GiB. JobRecord.go_proxy=None is optional for old jobs. The build process sets GOPROXY to that exact directory URI and GONOPROXY=none. The official module reference documents file proxies and GONOPROXY behavior: https://go.dev/ref/mod#environment-variables . Media tests install init-patcher only into task/.tools/bin with Go1.23; the tool install clears the Media modfile GOFLAGS and uses CGO=0, while Media build retains CGO=1 and the Makefile unit test uses CGO=0; both retain temporary SDK source linkage.

cancel validates task owner, worker cmdline, child parent PID and child process group before SIGTERM. Queued work records a cancellation request and is checked before building; new workers report cancelled with the actual child code, while an older worker may report failed/-15. Cancellation never changes source files or protected refs. It does not claim to roll back completed external side effects. Unknown/reused PIDs are refused.


SDK runtime libraries include glibc and must not enter the Go/Git/compiler LD_LIBRARY_PATH. Compilation uses CGO include/-L/rpath-link flags with the original host environment. Media build outputs are configured with the SDK's loader/RPATH in their private job directory; an ELF verification runner invokes that loader with the SDK runtime library path only for the compiled binary. This fixes an observed Git VCS-stamping segfault caused by runtime-library contamination. The runner preserves argv verbatim and does not invoke a new Agent or service.

NativeDependencyManifest{schema=1,path,media_commit,sdk_commit,silero{module,version,archive_sha256},whiteboard{module,version,script_sha256},libraries[{path,sha256,size}],created} is produced by mode media-deps in its own job directory and consumed before Media native builds. It reuses the exact-module ONNX tar and whiteboard downloader from build.sh without writing netrc or shared library paths. Archive links must remain relative/in-root; devices and traversal are rejected. Old jobs lacking this manifest remain readable; a new native build fails early until media-deps is prepared. JobRecord.runtime_dependencies and runtime_sdk are optional derived ELF proof fields. CGO=1 builds must resolve the exact SDK artifact hash through their loader. media-test follows the actual repository's CGO=0 Makefile/CI contract; C++ native callback tests are separate.

Media CGO native builds explicitly select the same installed /opt/tiger/cpp_tools/x86_64_x86_64_clang_1606 vendor clang/clang++ wrappers as the SDK. Those wrappers select GCC13/Bullseye sysroot; final linking uses LLD and matching libstdc++/libm instead of host GCC. LinkedSDK.cgo_toolchain is optional and records root/cc/cxx/env_sha256/version. This resolves observed GLIBCXX_3.4.32, CXXABI_1.3.13 and GLIBC_2.29 mismatches without changing system compiler configuration.

The private file proxy derives @v/list only from declared/present .info versions. When an existing proxy has only .mod metadata, matching .info may be copied from the verified local Go module cache for that exact version; it never discovers unrelated newer versions. This supports Go install deprecation checks for init-patcher. Lists are derived data and do not change source commits or library hashes.

## Explicit legacy C callback compatibility

Request/JobRecord may include `cgo_compat="legacy-callbacks"`; absent/null keeps strict compilation and old receipts readable. The local adapter accepts `--cgo-compat` only for start/media-build, and the worker validates it before creating a job. It is part of job identity alongside repo/mode/sdk_commit: a strict request cannot adopt an existing compatibility job. `build_plan` passes it to `media_cgo_toolchain`; only the C process flags gain `-Wno-error=implicit-function-declaration`. C++ flags, other C diagnostics, source files, formal dependencies, global compiler setup and runtime library provenance remain unchanged.

This is an opt-in environment policy for old SDK cgo callbacks that compiled under GCC's legacy declaration behavior but fail under strict Clang C99. Ordinary installed `devbox-build` flags do not expose it. An administrator may configure a separate once-approved profile fixing repo=media, mode=media-build, sdk_commit=<exact locked SHA>, and this literal policy; model suffixes are limited to task/job/timeout. Do not silently weaken every build or substitute source edits. LinkedSDK.cgo_toolchain optionally records `compatibility={mode,cflags[]}` when enabled; its constructor is media_cgo_toolchain and consumers are build receipts, UI/model observations and audit. It proves the selected build policy, not end-to-end RTC callback correctness. Fixtures exercise default strictness, real Clang callback compilation/other errors, C++ flag isolation, mode rejection and old/new job identity.


## Locked SDK profiles in a Media session (v0.7.2)

`setup_locked_sdk_source.py` keeps the existing `profile` result and adds optional `dependency_profile` (string or null). The prepare profile remains fixed to the exact SDK mirror/branch/commit. When an already-authorized `devbox-dependencies` write profile exists, installation derives `devbox-sdk-dependencies-<sha12>` with that adapter/target, the same exact SDK mirror cwd, only `--task` dynamic, and SHA pins for the mirror BUILD and source marker. A Media session can therefore materialize the current SDK's fixed Git dependencies without running the generic adapter in the wrong repository or borrowing an older SDK profile. No existing custom profile is silently replaced; conflicts fail before writing config. Missing dependency authority retains prepare-only behavior and returns null.

Constructors: installer `install`; consumers: private config `tools.commands`, ToolRegistry capabilities/execute, CLI JSON output and `test_locked_sdk_source.py`. Existing result readers using `profile` are compatible. No database schema, business dependency, host scope or credential transfer changes. Restart the idle App/TUI to load changed profiles; an answer in a chat does not dynamically register a missing capability. Resume the same session and inspect the existing failed job before starting a new retry job. Tests cover exact cwd/flags/pins, idempotence, preservation of user Git/config state and no invented write authority.


## Observed BPT transitive versions

The fixed dependency universe remains the same nine repositories. The internal read-only `dependency-plan {task}` action returns each dependency's repo/ref and optional declaration path/SHA256. If rapidjson BUILD is installed, its actual sonic-cpp declaration selects only the known allowed versions 1.0.0 or 1.1.0; unknown or ambiguous declarations are refused. Missing BPT metadata initially retains the old default1.1.0, and successful builds still require the installed declaration and prepared ref to agree. The local adapter checks this plan against the same repository/version allowlist before fetching; its BPT cache is keyed by name+ref, so the earlier1.1.0 cache cannot masquerade as1.0.0. Remote mirrors remain commit-addressed and prior job receipts are preserved. Prepare, process-local Git rewrites and final build checks use the same observed plan. This changes no BPT package files or SDK source.

Constructors: remote dependency_plan/bpt_declarations and local dependencies action. Consumers: local clone/bundle selection, remote prepare_dependency/dependency_environment, successful SDK gate. New optional declaration.ref preserves old receipts; dependency-plan is internal and not a model-controlled arbitrary-ref API. Tests cover both supported declarations, unknown repo/ref rejection, mismatch detection and actual bundle→Git rewrite at1.0.0.
