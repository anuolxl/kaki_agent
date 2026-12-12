import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


@pytest.fixture
def locked_source(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "locked_sdk_setup", Path(__file__).resolve().parents[1] / "scripts/setup_locked_sdk_source.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    sdk = tmp_path / "original-sdk"
    sdk.mkdir()
    subprocess.run(["git", "init", "-q", str(sdk)], check=True)
    git(sdk, "config", "user.name", "Fixture")
    git(sdk, "config", "user.email", "fixture@example.invalid")
    (sdk / "code.cc").write_text("committed source")
    (sdk / "BUILD").write_text("# fixed fixture declaration\n")
    git(sdk, "add", "code.cc", "BUILD")
    git(sdk, "commit", "-qm", "source")
    git(sdk, "remote", "add", "origin", "git@code.byted.org:larkvc/byteview-mp-cpp-sdk.git")
    commit = git(sdk, "rev-parse", "HEAD")
    (sdk / "user.cc").write_text("user staged work")
    git(sdk, "add", "user.cc")
    media = tmp_path / "media"
    media.mkdir()
    (media / "go.mod").write_text(
        "module fixture\nrequire code.byted.org/larkvc/byteview-mp-cpp-sdk v0.0.0-20261120072739-"
        + commit[:12]
        + "\n"
    )
    home = tmp_path / "state"
    home.mkdir()
    config = home / "config.json"
    raw = {
        "providers": {"openai": {"apiKey": "fixture-preserved"}},
        "tools": {
            "commands": {
                "devbox-prepare": {
                    "description": "trusted fixed target",
                    "argv": [
                        sys.executable,
                        "trusted_workflow.py",
                        "--target",
                        "user@devbox",
                        "--state",
                        "{state}/workflows/devbox",
                        "--action",
                        "prepare",
                    ],
                    "capability": "external.write",
                    "files": {},
                    "allowArguments": True,
                    "allowedFlags": ["--repo", "--branch", "--commit", "--task"],
                }
            }
        },
    }
    config.write_text(json.dumps(raw))
    return module, SimpleNamespace(config=config, media=media, sdk=sdk), raw, commit


def test_locked_source_preserves_user_git_state_and_private_configuration(locked_source):
    module, args, before, commit = locked_source
    index = git(args.sdk, "diff", "--cached", "--raw")
    branch = git(args.sdk, "branch", "--show-current")
    result = module.install(args)
    assert (
        git(args.sdk, "diff", "--cached", "--raw") == index
        and git(args.sdk, "branch", "--show-current") == branch
    )
    mirror = Path(result["mirror"])
    assert git(mirror, "rev-parse", "HEAD") == commit and not (mirror / "user.cc").exists()
    after = json.loads(args.config.read_text())
    profile = after["tools"]["commands"].pop(result["profile"])
    assert after == before
    assert profile["allowedFlags"] == ["--task"] and profile["cwd"] == str(mirror)
    assert profile["argv"][-6:] == [
        "--repo",
        "sdk",
        "--branch",
        "codex/kaki-locked-sdk-" + commit[:12],
        "--commit",
        commit,
    ]
    assert args.config.stat().st_mode & 0o077 == 0
    assert module.install(args)["mirror"] == str(mirror)


def test_changed_mirror_is_not_reset_or_adopted(locked_source):
    module, args, _, _ = locked_source
    result = module.install(args)
    mirror = Path(result["mirror"])
    (mirror / "code.cc").write_text("later user edit")
    before = args.config.read_bytes()
    with pytest.raises(ValueError, match="Mirror changed"):
        module.install(args)
    assert (mirror / "code.cc").read_text() == "later user edit" and args.config.read_bytes() == before


def test_locked_dependencies_use_the_exact_mirror_and_preserve_other_profiles(locked_source):
    import copy
    import hashlib

    module, args, before, commit = locked_source
    raw = copy.deepcopy(before)
    base = copy.deepcopy(raw["tools"]["commands"]["devbox-prepare"])
    base["argv"][-1] = "dependencies"
    base["allowedFlags"] = ["--task"]
    raw["tools"]["commands"]["devbox-dependencies"] = base
    args.config.write_text(json.dumps(raw))
    result = module.install(args)
    assert result["dependency_profile"] == "devbox-sdk-dependencies-" + commit[:12]
    after = json.loads(args.config.read_text())
    prepare = after["tools"]["commands"].pop(result["profile"])
    dependencies = after["tools"]["commands"].pop(result["dependency_profile"])
    assert after == raw
    mirror = Path(result["mirror"])
    assert dependencies["cwd"] == prepare["cwd"] == str(mirror)
    assert dependencies["allowedFlags"] == ["--task"]
    assert dependencies["argv"] == base["argv"]
    assert (
        dependencies["files"][str(mirror / "BUILD")]
        == hashlib.sha256((mirror / "BUILD").read_bytes()).hexdigest()
    )
    assert module.install(args)["dependency_profile"] == result["dependency_profile"]


def test_locked_source_does_not_invent_dependency_authority(locked_source):
    module, args, _, _ = locked_source
    result = module.install(args)
    assert result["dependency_profile"] is None
    assert not any(
        name.startswith("devbox-sdk-dependencies-")
        for name in json.loads(args.config.read_text())["tools"]["commands"]
    )
