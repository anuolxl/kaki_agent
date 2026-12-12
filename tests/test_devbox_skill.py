import ast
import importlib.util
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/kaki-devbox-build/scripts"


def load(name):
    spec = importlib.util.spec_from_file_location("kaki_devbox_" + name, SCRIPTS / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def git(path, *args):
    return subprocess.check_output(
        ["git", "-C", str(path), *args], text=True, stderr=subprocess.DEVNULL
    ).strip()


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    remote = load("remote_worker")
    monkeypatch.setattr(remote.pathlib.Path, "home", classmethod(lambda cls: tmp_path / "devbox-home"))
    tools = tmp_path / "tools"
    tools.mkdir()
    blade = tools / "blade"
    blade.write_text("#!/bin/sh\nmkdir -p .blade_tools\necho initialized\n")
    blade.chmod(0o755)
    import os

    monkeypatch.setenv("PATH", str(tools) + os.pathsep + os.environ["PATH"])
    source = tmp_path / "source"
    source.mkdir()
    subprocess.run(["git", "init", "-q", str(source)], check=True)
    git(source, "config", "user.name", "Test")
    git(source, "config", "user.email", "test@example.invalid")
    (source / "build.sh").write_text(
        "#!/bin/sh\nif [ x$1 = xtest ]; then rm -rf output; echo tests-passed; exit 0; fi\nmkdir -p output\nprintf 'sdk bytes' > output/libcpp_sdk.so\necho compiled\n"
    )
    (source / "input.txt").write_text("immutable source")
    git(source, "add", "build.sh", "input.txt")
    git(source, "commit", "-qm", "fixture")
    git(source, "branch", "-M", "codex/source")
    commit = git(source, "rev-parse", "HEAD")
    request = {"task": "test-rtc", "repo": "sdk", "commit": commit}
    target = Path(remote.upload_target(request)["path"])
    git(source, "bundle", "create", str(target), "refs/heads/codex/source")
    request["bundle_sha256"] = remote.sha_file(target)
    return remote, source, request


def test_bundle_prepare_isolated_exact_and_preserves_original_index(prepared):
    remote, source, request = prepared
    head, index = (source / ".git/HEAD").read_bytes(), (source / ".git/index").read_bytes()
    result = remote.prepare(request)
    target = Path(result["path"])
    assert result["source_commit"] == request["commit"]
    assert result["branch"].startswith("codex/kaki-devbox-")
    assert (target / "input.txt").read_text() == "immutable source"
    assert (source / ".git/HEAD").read_bytes() == head
    assert (source / ".git/index").read_bytes() == index
    assert remote.prepare(request)["source_commit"] == request["commit"]
    (target / "input.txt").write_text("user edit")
    with pytest.raises(RuntimeError, match="dirty"):
        remote.prepare(request)
    assert (target / "input.txt").read_text() == "user edit"


def test_owned_directory_and_job_identity_fail_closed(prepared, monkeypatch):
    remote, _, request = prepared
    foreign = remote.root_for("foreign")
    foreign.mkdir(parents=True)
    (foreign / "user.txt").write_text("keep")
    with pytest.raises(RuntimeError, match="ownership"):
        remote.owned_root("foreign")
    with pytest.raises(ValueError):
        remote.slug("../master")
    root = remote.owned_root(request["task"])
    file = root / ".kaki-jobs" / "same" / "status.json"
    old = {
        "task": request["task"],
        "job": "same",
        "repo": "sdk",
        "mode": "sdk-build",
        "sdk_commit": None,
        "status": "succeeded",
        "exit_code": 0,
    }
    remote.write_json(file, old)
    monkeypatch.setattr(
        remote.subprocess, "Popen", lambda *a, **k: pytest.fail("completed job must not restart")
    )
    assert remote.start(old, SCRIPTS / "remote_worker.py")["status"] == "succeeded"
    with pytest.raises(RuntimeError, match="different request"):
        remote.start({**old, "mode": "sdk-test"}, SCRIPTS / "remote_worker.py")
    assert (foreign / "user.txt").read_text() == "keep"


def test_validation_branch_and_checkout_symlink_are_not_adopted(prepared):
    remote, _, request = prepared
    record = remote.prepare(request)
    target = Path(record["path"])
    git(target, "checkout", "-b", "master")
    with pytest.raises(RuntimeError, match="branch changed"):
        remote.prepare(request)
    assert git(target, "branch", "--show-current") == "master"
    root = remote.owned_root("linked")
    (root / "byteview-mp-cpp-sdk").symlink_to(target, target_is_directory=True)
    linked = {**request, "task": "linked"}
    shutil.copy2(remote.upload_target(request)["path"], remote.upload_target(linked)["path"])
    with pytest.raises(RuntimeError, match="symlink"):
        remote.prepare(linked)


def test_worker_records_real_exit_log_and_commit(prepared):
    remote, _, request = prepared
    remote.prepare(request)
    root = remote.root_for(request["task"])
    (root / ".blade_tools").mkdir()
    file = root / ".kaki-jobs" / "compile" / "status.json"
    remote.write_json(
        file,
        {
            "task": request["task"],
            "job": "compile",
            "repo": "sdk",
            "mode": "sdk-build",
            "status": "queued",
            "timeout": 30,
        },
    )
    remote.worker(str(file))
    result = remote.status({"task": request["task"], "job": "compile"})
    assert result["status"] == "succeeded" and result["exit_code"] == 0
    assert result["source_commit"] == request["commit"]
    assert result["command"] == ["bash", "./build.sh"]
    assert "compiled" in result["log_tail"]
    assert Path(result["cwd"], "output/libcpp_sdk.so").read_bytes() == b"sdk bytes"
    manifest = remote.read_json(root / "sdk-build-artifacts.json")
    saved_library = Path(manifest["libraries"][0]["path"])
    testfile = root / ".kaki-jobs" / "unit" / "status.json"
    remote.write_json(
        testfile,
        {
            "task": request["task"],
            "job": "unit",
            "repo": "sdk",
            "mode": "sdk-test",
            "status": "queued",
            "timeout": 30,
        },
    )
    remote.worker(str(testfile))
    assert remote.read_json(testfile)["exit_code"] == 0
    assert not Path(result["cwd"], "output").exists()
    assert saved_library.read_bytes() == b"sdk bytes"


def test_remote_worker_keeps_python35_syntax_and_no_local_stdlib_shadow():
    ast.parse((SCRIPTS / "remote_worker.py").read_text(), feature_version=(3, 5))
    assert not (SCRIPTS / "inspect.py").exists()
    probe = load("devbox_probe")
    ast.parse(probe.REMOTE, feature_version=(3, 5))


def test_go_cache_module_selection_and_replacement_are_declared_only():
    cache = load("go_cache")
    required = cache.declared_modules("require (\n example.com/Old v1.0.0\n)\n")
    selected = cache.apply_replacements(required, "replace example.com/Old => example.com/new v1.2.0")
    assert selected == {("example.com/new", "v1.2.0")}
    assert cache.escape_module("example.com/SDK") == "example.com/!s!d!k"
    assert cache.escape_module("git.sr.ht/~sbinet/gg") == "git.sr.ht/~sbinet/gg"
    with pytest.raises(ValueError):
        cache.escape_module("../credentials")


@pytest.fixture
def sdk_metadata_source(tmp_path):
    source = tmp_path / "independent-sdk"
    subprocess.run(["git", "init", "-q", str(source)], check=True)
    git(source, "config", "user.name", "Test")
    git(source, "config", "user.email", "test@example.invalid")
    git(source, "remote", "add", "origin", "git@code.byted.org:larkvc/byteview-mp-cpp-sdk.git")
    (source / "go.mod").write_text("module example.com/sdk\nrequire example.com/dependency v1.2.3\n")
    (source / "go.sum").write_text("example.com/dependency v1.2.3/go.mod h1:fixture\n")
    git(source, "add", "go.mod", "go.sum")
    git(source, "commit", "-qm", "locked metadata")
    return source, git(source, "rev-parse", "HEAD")


@pytest.mark.parametrize("empty_override", ["", "   "])
async def test_go_cache_reads_locked_mirror_without_sibling_sdk(
    tmp_path, monkeypatch, sdk_metadata_source, empty_override
):
    source, commit = sdk_metadata_source
    home = tmp_path / "home"
    mirror = home / ".kaki/dependency-sources" / ("cpp-sdk-" + commit[:12])
    mirror.parent.mkdir(parents=True)
    source.rename(mirror)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("KAKI_DEVBOX_SDK_SOURCE", empty_override)
    media = tmp_path / "isolated-media"
    media.mkdir()
    (mirror / "go.mod").write_text("user working copy must not be read\n")
    git(mirror, "add", "go.mod")
    original = [(mirror / ".git" / name).read_bytes() for name in ["HEAD", "index"]]
    metadata = await load("go_cache").sdk_module_metadata(media, commit)
    assert "example.com/dependency v1.2.3" in metadata["go.mod"]
    assert "h1:fixture" in metadata["go.sum"]
    assert [(mirror / ".git" / name).read_bytes() for name in ["HEAD", "index"]] == original
    assert (mirror / "go.mod").read_text() == "user working copy must not be read\n"


async def test_go_cache_accepts_trusted_nonstandard_sdk_source(tmp_path, monkeypatch, sdk_metadata_source):
    source, commit = sdk_metadata_source
    monkeypatch.setenv("KAKI_DEVBOX_SDK_SOURCE", str(source))
    metadata = await load("go_cache").sdk_module_metadata(tmp_path / "media", commit)
    assert metadata["go.mod"].startswith("module example.com/sdk\n")


@pytest.mark.parametrize("invalid", ["origin", "commit", "relative"])
async def test_go_cache_rejects_unverified_sdk_metadata(tmp_path, monkeypatch, sdk_metadata_source, invalid):
    source, commit = sdk_metadata_source
    monkeypatch.setenv("KAKI_DEVBOX_SDK_SOURCE", str(source))
    if invalid == "origin":
        git(source, "remote", "set-url", "origin", "git@code.byted.org:other/repository.git")
    elif invalid == "commit":
        commit = "0" * 40
    else:
        monkeypatch.setenv("KAKI_DEVBOX_SDK_SOURCE", "relative-sdk")
    with pytest.raises(ValueError, match="SDK|absolute"):
        await load("go_cache").sdk_module_metadata(tmp_path / "media", commit)


async def test_go_cache_missing_sdk_reports_source_recovery_not_missing_git(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
    monkeypatch.delenv("KAKI_DEVBOX_SDK_SOURCE", raising=False)
    with pytest.raises(ValueError, match="prepare its locked dependency mirror"):
        await load("go_cache").sdk_module_metadata(tmp_path / "media", "a" * 40)


async def test_go_cache_inventories_committed_media_metadata(tmp_path, monkeypatch, sdk_metadata_source):
    from types import SimpleNamespace

    sdk, sdk_commit = sdk_metadata_source
    media = tmp_path / "media"
    subprocess.run(["git", "init", "-q", str(media)], check=True)
    git(media, "config", "user.name", "Test")
    git(media, "config", "user.email", "test@example.invalid")
    git(media, "remote", "add", "origin", "git@code.byted.org:larkvc/byteview-mp-media_platform.git")
    (media / "go.mod").write_text("module example.com/media\nrequire example.com/main v1.0.0\n")
    (media / "go.sum").write_text("example.com/main v1.0.0/go.mod h1:fixture\n")
    git(media, "add", "go.mod", "go.sum")
    git(media, "commit", "-qm", "prepared media")
    commit = git(media, "rev-parse", "HEAD")
    (media / "go.mod").write_text("require example.com/uncommitted v9.0.0\n")
    monkeypatch.chdir(media)
    monkeypatch.setenv("KAKI_DEVBOX_SDK_SOURCE", str(sdk))

    class InventoryChecked(Exception):
        pass

    async def remote(request):
        if request["action"] == "go-cache-info":
            return {"media_commit": commit, "sdk_commit": sdk_commit}
        assert request["action"] == "go-cache-inventory"
        modules = {(r["path"], r["version"]) for r in request["modules"]}
        assert ("example.com/main", "v1.0.0") in modules
        assert ("example.com/dependency", "v1.2.3") in modules
        assert not any(m == "example.com/uncommitted" for m, _ in modules)
        raise InventoryChecked

    with pytest.raises(InventoryChecked):
        await load("go_cache").prepare(SimpleNamespace(task="fixture"), remote, "user@devbox", [], {})
    assert (media / "go.mod").read_text() == "require example.com/uncommitted v9.0.0\n"
    assert git(media, "rev-parse", "HEAD") == commit


@pytest.mark.parametrize("unsafe", [False, True])
def test_go_cache_transfer_checks_commit_and_rejects_archive_escape(prepared, unsafe):
    import io
    import json
    import tarfile

    remote, _, request = prepared
    remote.prepare(request)
    root = remote.root_for(request["task"])
    remote.write_json(root / "source-media.json", {"source_commit": request["commit"]})
    payload = {"task": request["task"], "media_commit": request["commit"], "sdk_commit": request["commit"]}
    archive = root / "cache.tar"
    name = "../foreign.mod" if unsafe else "example.com/pkg/@v/v1.2.3.mod"
    content = b"module example.com/pkg\n"
    manifest = {**payload, "file_count": 1, "module_count": 1, "files": {name: len(content)}}
    with tarfile.open(archive, "w") as tar:
        for entry_name, value in [
            (".kaki-go-cache-manifest.json", json.dumps(manifest).encode()),
            (name, content),
        ]:
            entry = tarfile.TarInfo(entry_name)
            entry.size = len(value)
            tar.addfile(entry, io.BytesIO(value))
    payload["bundle_sha256"] = remote.sha_file(archive)
    shutil.copy2(archive, remote.go_cache_upload(payload)["path"])
    if unsafe:
        with pytest.raises(ValueError, match="unsafe"):
            remote.prepare_go_cache(payload)
        assert not (root / ".go-proxy/foreign.mod").exists()
    else:
        result = remote.prepare_go_cache(payload)
        assert Path(result["path"], name).read_bytes() == content
        assert remote.read_json(root / "go-proxy.json")["media_commit"] == request["commit"]


def test_cancel_refuses_a_process_without_job_ownership(prepared):
    import os

    remote, _, request = prepared
    root = remote.owned_root(request["task"])
    directory = root / ".kaki-jobs/foreign-process"
    remote.write_json(
        directory / "status.json", {"status": "running", "pid": os.getpid(), "child_pid": os.getpid()}
    )
    with pytest.raises(RuntimeError, match="ownership changed"):
        remote.cancel({"task": request["task"], "job": "foreign-process"})
    assert not (directory / "cancel.request.json").exists()


def test_sdk_runtime_runner_preserves_arguments_without_polluting_host_tools(tmp_path):
    remote = load("remote_worker")
    sdk = tmp_path / "sdk libs"
    sdk.mkdir()
    loader = sdk / "ld-linux-x86-64.so.2"
    loader.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
    loader.chmod(0o700)
    job = tmp_path / "job"
    job.mkdir()
    runner = remote.sdk_runtime_runner(job, sdk, [str(sdk), "/opt/known libs"])
    result = subprocess.check_output([str(runner), "/tmp/test binary", "-test.run=RTC test"], text=True)
    assert result.splitlines() == [
        "--library-path",
        str(sdk) + ":/opt/known libs",
        "/tmp/test binary",
        "-test.run=RTC test",
    ]


def test_native_archive_keeps_relative_library_link_and_rejects_escape(tmp_path):
    import io
    import tarfile

    remote = load("remote_worker")
    archive = tmp_path / "native.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        file = tarfile.TarInfo("libnative.so.1")
        file.size = 3
        tar.addfile(file, io.BytesIO(b"lib"))
        link = tarfile.TarInfo("libnative.so")
        link.type, link.linkname = tarfile.SYMTYPE, "libnative.so.1"
        tar.addfile(link)
    output = tmp_path / "runtime"
    output.mkdir()
    remote.extract_native_archive(archive, output)
    assert (output / "libnative.so").read_bytes() == b"lib"
    bad = tmp_path / "bad.tar.gz"
    with tarfile.open(bad, "w:gz") as tar:
        link = tarfile.TarInfo("include")
        link.type, link.linkname = tarfile.SYMTYPE, "../../user-directory"
        tar.addfile(link)
    with pytest.raises(ValueError, match="unsafe"):
        remote.extract_native_archive(bad, output)


@pytest.fixture
def sdk_toolchain(tmp_path):
    remote = load("remote_worker")
    directory = tmp_path / "toolchain"
    (directory / "bin").mkdir(parents=True)
    for name in ["clang", "clang++"]:
        executable = directory / "bin" / name
        executable.write_text('#!/bin/sh\necho "clang version 16.0.6"\n')
        executable.chmod(0o700)
    (directory / "env.sh").write_text("# matching sysroot contract")
    return remote, directory


@pytest.mark.parametrize("policy", [None, "legacy-callbacks"])
def test_media_uses_sdk_toolchain_without_global_runtime_environment(sdk_toolchain, policy):
    remote, directory = sdk_toolchain
    env = {
        "CGO_LDFLAGS": "-Lverified-sdk",
        "LD_LIBRARY_PATH": "/host-libraries",
        "CGO_CFLAGS": "-O0",
        "CGO_CXXFLAGS": "-std=c++11",
    }
    result = remote.media_cgo_toolchain(env, directory, policy)
    assert env["CC"] == str(directory / "bin/clang")
    assert env["CXX"] == str(directory / "bin/clang++")
    assert env["LD_LIBRARY_PATH"] == "/host-libraries"
    assert "clang version 16.0.6" in result["version"]
    assert "-fuse-ld=lld" in env["CGO_LDFLAGS"]
    assert env["CGO_CXXFLAGS"] == "-std=c++11"
    if policy is None:
        assert env["CGO_CFLAGS"] == "-O0"
        assert "compatibility" not in result
    else:
        assert result["compatibility"] == {
            "mode": policy,
            "cflags": ["-Wno-error=implicit-function-declaration"],
        }


def test_legacy_cgo_policy_compiles_callback_and_keeps_other_errors(sdk_toolchain, tmp_path):
    import shlex

    clang = shutil.which("clang")
    if not clang:
        pytest.skip("Clang is needed to verify the legacy diagnostic behavior")
    remote, directory = sdk_toolchain
    source, output = tmp_path / "callback.c", tmp_path / "callback.o"
    source.write_text("void callback(void) { GoExportedCallback(1); }\n")
    argv = [clang, "-std=c99", "-Werror=implicit-function-declaration"]
    suffix = ["-c", str(source), "-o", str(output)]
    assert subprocess.run(argv + suffix, capture_output=True).returncode != 0
    env = {}
    remote.media_cgo_toolchain(env, directory, "legacy-callbacks")
    flags = shlex.split(env["CGO_CFLAGS"])
    assert subprocess.run(argv + flags + suffix, capture_output=True).returncode == 0
    assert output.is_file()
    source.write_text("this is not valid C;\n")
    assert subprocess.run(argv + flags + suffix, capture_output=True).returncode != 0


def test_cgo_compatibility_is_part_of_job_identity(prepared, monkeypatch):
    remote, _, request = prepared
    root = remote.owned_root(request["task"])
    record = {
        "task": request["task"],
        "job": "legacy-native",
        "repo": "media",
        "mode": "media-build",
        "sdk_commit": request["commit"],
        "cgo_compat": "legacy-callbacks",
        "status": "succeeded",
        "exit_code": 0,
    }
    remote.write_json(root / ".kaki-jobs/legacy-native/status.json", record)
    monkeypatch.setattr(remote.subprocess, "Popen", lambda *a, **k: pytest.fail("must not restart"))
    assert remote.start(record, SCRIPTS / "remote_worker.py")["status"] == "succeeded"
    with pytest.raises(RuntimeError, match="different request"):
        remote.start({**record, "cgo_compat": None}, SCRIPTS / "remote_worker.py")


@pytest.mark.parametrize("repo,mode", [("sdk", "sdk-build"), ("media", "media-test")])
def test_cgo_compatibility_rejects_other_build_modes(prepared, repo, mode):
    remote, _, request = prepared
    invalid = {**request, "repo": repo, "mode": mode, "job": "invalid", "cgo_compat": "legacy-callbacks"}
    with pytest.raises(ValueError, match="Media native"):
        remote.start(invalid, SCRIPTS / "remote_worker.py")
    assert not (remote.root_for(request["task"]) / ".kaki-jobs/invalid").exists()


def test_file_go_proxy_exposes_lists_only_for_declared_version_metadata(tmp_path):
    remote = load("remote_worker")
    proxy, cache = tmp_path / "proxy", tmp_path / "cache"
    version_dir = proxy / "example.com/tool/@v"
    version_dir.mkdir(parents=True)
    (version_dir / "v0.0.5.mod").write_text("module example.com/tool")
    cached = cache / "example.com/tool/@v"
    cached.mkdir(parents=True)
    remote.write_json(cached / "v0.0.5.info", {"Version": "v0.0.5"})
    remote.write_json(cached / "v9.0.0.info", {"Version": "v9.0.0"})
    assert remote.complete_go_proxy_lists(proxy, cache) == 1
    assert (version_dir / "list").read_text() == "v0.0.5\n"
    assert not (version_dir / "v9.0.0.info").exists()


def test_dependency_bundle_mirror_redirect_is_process_local(prepared):
    remote, source, request = prepared
    remote.prepare(request)
    ref = remote.DEPENDENCIES["program"]["ref"]
    git(source, "tag", ref)
    payload = {"task": request["task"], "dependency": "program", "commit": request["commit"]}
    bundle = Path(remote.dependency_target(payload)["path"])
    git(source, "bundle", "create", str(bundle), "--all")
    payload["bundle_sha256"] = remote.sha_file(bundle)
    record = remote.prepare_dependency(payload)
    assert record["source_commit"] == request["commit"] and record["ref"] == ref
    import os

    env = os.environ.copy()
    remote.dependency_environment(remote.root_for(request["task"]), env)
    target = remote.root_for(request["task"]) / "downloaded-program"
    subprocess.run(
        ["git", "clone", "-q", "--depth=1", "-b", ref, "git@code.byted.org:cpputil/program", str(target)],
        env=env,
        check=True,
    )
    assert git(target, "rev-parse", "HEAD") == request["commit"]
    assert "GIT_CONFIG_PARAMETERS" in env
    assert "GIT_CONFIG_PARAMETERS" not in os.environ
    assert git(source, "status", "--porcelain") == ""


def test_dependency_order_prepares_parent_before_reading_its_build(prepared):
    remote, _, _ = prepared
    order = remote.dependency_order()
    assert set(order) == set(remote.DEPENDENCIES)
    assert order.index("program") < order.index("consul")
    assert order.index("log") < order.index("log_sdk")


def test_dependency_version_prefers_branch_like_git_clone_not_ambiguous_tag(prepared):
    remote, source, _ = prepared
    old = git(source, "rev-parse", "HEAD")
    git(source, "tag", "1.0.0")
    (source / "input.txt").write_text("branch version")
    git(source, "add", "input.txt")
    git(source, "commit", "-qm", "new branch version")
    git(source, "branch", "1.0.0")
    selected = remote.dependency_ref(source, "1.0.0")
    assert selected == "refs/heads/1.0.0"
    assert git(source, "rev-parse", selected) != old


def test_bpt_parent_declaration_is_verified_before_reporting_success(prepared):
    remote, _, request = prepared
    root = remote.owned_root(request["task"])
    remote.write_json(root / "dependencies.json", {"sonic": {}})
    assert remote.bpt_declarations(root)["sonic"]["sha256"] is None
    with pytest.raises(RuntimeError, match="not installed"):
        remote.bpt_declarations(root, require=True)
    build = root / "cpp3rdlib/rapidjson/BUILD"
    build.parent.mkdir(parents=True)
    build.write_text('deps=["middleware/sonic-cpp:1.1.0@//middleware/sonic-cpp:sonic-cpp"]')
    assert remote.bpt_declarations(root, require=True)["sonic"]["sha256"] == remote.sha_file(build)
    build.write_text('deps=["middleware/sonic-cpp:2.0.0@//middleware/sonic-cpp:sonic-cpp"]')
    with pytest.raises(RuntimeError, match="no longer declares"):
        remote.bpt_declarations(root, require=True)


def test_queued_worker_disappearance_is_unknown_and_does_not_restart(prepared, monkeypatch):
    remote, _, request = prepared
    root = remote.owned_root(request["task"])
    directory = root / ".kaki-jobs" / "gone"
    remote.write_json(directory / "status.json", {"status": "queued"})
    remote.write_json(directory / "launch.json", {"pid": 999999999})
    monkeypatch.setattr(remote.sys, "platform", "linux")
    result = remote.status({"task": request["task"], "job": "gone"})
    assert result["status"] == "unknown"
    assert "without a terminal receipt" in result["error"]


def test_linked_media_rejects_changed_sdk_artifact(prepared, monkeypatch):
    remote, source, request = prepared
    remote.prepare(request)
    root = remote.root_for(request["task"])
    media = root / remote.REPOS["media"]
    subprocess.run(["git", "clone", "-q", str(source), str(media)], check=True)
    branch = git(media, "branch", "--show-current")
    remote.write_json(
        root / "source-media.json",
        {"path": str(media), "source_commit": request["commit"], "branch": branch},
    )
    library = root / "artifacts/libcpp_sdk.so"
    library.parent.mkdir()
    library.write_bytes(b"built library")
    remote.write_json(
        root / "sdk-build-artifacts.json",
        {
            "source_commit": request["commit"],
            "artifact_root": str(library.parent),
            "libraries": [{"path": str(library), "sha256": remote.sha_file(library)}],
        },
    )
    library.write_bytes(b"changed after build")
    monkeypatch.setattr(remote, "go_environment", lambda: ({}, "go1.23.12"))
    with pytest.raises(RuntimeError, match="checksum changed"):
        remote.build_plan(
            {"repo": "media", "mode": "media-build", "sdk_commit": request["commit"]},
            root,
            root / "job",
        )


async def test_adapter_rejects_target_injection_before_ssh(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    workflow = load("workflow")
    monkeypatch.setenv("KAKI_DEVBOX_TARGET", "user@host; touch bad")
    args = workflow.parser().parse_args(
        ["--action", "status", "--state", str(tmp_path), "--task", "rtc", "--job", "test"]
    )
    with pytest.raises(ValueError, match="TARGET"):
        await workflow.main(args)


async def test_adapter_prepare_reaches_remote_clone_after_bundle_creation(
    prepared, tmp_path, monkeypatch, capsys
):
    import json
    import shlex

    remote, source, request = prepared
    monkeypatch.syspath_prepend(str(SCRIPTS))
    workflow = load("workflow")
    monkeypatch.chdir(source)
    monkeypatch.setenv("KAKI_DEVBOX_TARGET", "user@host")
    git(source, "remote", "add", "origin", "git@code.byted.org:larkvc/byteview-mp-cpp-sdk.git")
    original = workflow.run_process
    actions = []

    async def transport(argv, cwd, timeout=120, env=None):
        if argv[0] == "ssh":
            inner = shlex.split(argv[-1])[-1]
            payload = json.loads(shlex.split(inner)[-1])
            actions.append(payload["action"])
            result = remote.dispatch(payload, SCRIPTS / "remote_worker.py")
            return {
                "exit_code": 0,
                "stdout": workflow.MARKER + json.dumps({"ok": True, "result": result}),
                "stderr": "",
            }
        if argv[0] == "scp":
            shutil.copy2(argv[-2], argv[-1].split(":", 1)[1])
            return {"exit_code": 0, "stdout": "", "stderr": ""}
        return await original(argv, cwd, timeout, env)

    monkeypatch.setattr(workflow, "run_process", transport)
    args = workflow.parser().parse_args(
        [
            "--action",
            "prepare",
            "--state",
            str(tmp_path / "state"),
            "--repo",
            "sdk",
            "--branch",
            "codex/source",
            "--commit",
            request["commit"],
            "--task",
            "adapter-test",
        ]
    )
    await workflow.main(args)
    result = json.loads(capsys.readouterr().out)
    assert actions == ["upload", "prepare"]
    assert result["result"]["source_commit"] == request["commit"]
    assert Path(result["result"]["path"], "input.txt").read_text() == "immutable source"


def test_bpt_plan_uses_observed_allowed_ref_and_rejects_other_sources(prepared):
    remote, _, request = prepared
    root = remote.owned_root(request["task"])
    assert remote.dependency_plan(root)["sonic"]["ref"] == "1.1.0"
    build = root / "cpp3rdlib/rapidjson/BUILD"
    build.parent.mkdir(parents=True)
    build.write_text('deps=["middleware/sonic-cpp:1.0.0@//middleware/sonic-cpp:sonic-cpp"]')
    plan = remote.dependency_plan(root)
    assert plan["sonic"]["ref"] == "1.0.0"
    assert plan["sonic"]["declaration"]["sha256"] == remote.sha_file(build)
    assert remote.checked_dependency("sonic", plan["sonic"])["ref"] == "1.0.0"
    with pytest.raises(ValueError, match="allowlist"):
        remote.checked_dependency("sonic", {"repo": "evil/repo", "ref": "1.0.0"})
    with pytest.raises(ValueError, match="allowlist"):
        remote.checked_dependency("sonic", {"repo": "middleware/sonic-cpp", "ref": "2.0.0"})
    remote.write_json(root / "dependencies.json", {"sonic": {"ref": "1.1.0"}})
    with pytest.raises(RuntimeError, match="does not match"):
        remote.bpt_declarations(root, require=True)


def test_sonic_bundle_and_git_rewrite_follow_actual_parent_version(prepared):
    import os

    remote, source, request = prepared
    root = remote.owned_root(request["task"])
    build = root / "cpp3rdlib/rapidjson/BUILD"
    build.parent.mkdir(parents=True)
    build.write_text('deps=["middleware/sonic-cpp:1.0.0@//middleware/sonic-cpp:sonic-cpp"]')
    git(source, "branch", "1.0.0")
    data = {"task": request["task"], "dependency": "sonic", "commit": request["commit"]}
    bundle = Path(remote.dependency_target(data)["path"])
    git(source, "bundle", "create", str(bundle), "refs/heads/1.0.0")
    data["bundle_sha256"] = remote.sha_file(bundle)
    result = remote.prepare_dependency(data)
    assert result["ref"] == "1.0.0" and result["source_commit"] == request["commit"]
    assert remote.bpt_declarations(root, require=True)["sonic"]["ref"] == "1.0.0"
    env = os.environ.copy()
    remote.dependency_environment(root, env)
    target = root / "sonic-client"
    subprocess.run(
        ["git", "clone", "-q", "-b", "1.0.0", "git@code.byted.org:middleware/sonic-cpp", str(target)],
        env=env,
        check=True,
    )
    assert git(target, "rev-parse", "HEAD") == request["commit"]
