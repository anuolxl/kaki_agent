"""Install one fixed, read-only SDK source profile for a Media Devbox build."""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import subprocess
import time
from pathlib import Path

from kaki.config import load_config

SDK = "byteview-mp-cpp-sdk"
ORIGIN = "git@code.byted.org:larkvc/" + SDK + ".git"


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


def install(args):
    config_path = args.config.expanduser().resolve()
    options = load_config(config_path)
    base = options.tools.commands.get("devbox-prepare")
    if base is None or base.capability != "external.write":
        raise ValueError("Configure the authorized devbox-prepare profile first")
    text = (args.media.resolve() / "go.mod").read_text()
    match = re.search(
        r"^\s*(?:require\s+)?code\.byted\.org/larkvc/byteview-mp-cpp-sdk\s+(v0\.0\.0-\d{14}-([0-9a-f]{12,40}))\s*$",
        text,
        re.M,
    )
    if not match:
        raise ValueError("Media must declare an exact SDK pseudo-version; no dependency is changed")
    version, prefix = match.group(1), match.group(2)
    source = args.sdk.expanduser().resolve()
    origins = {
        ORIGIN,
        ORIGIN.removesuffix(".git"),
        "https://code.byted.org/larkvc/" + SDK + ".git",
        "https://code.byted.org/larkvc/" + SDK,
        "ssh://git@code.byted.org/larkvc/" + SDK + ".git",
    }
    if git(source, "remote", "get-url", "origin") not in origins:
        raise ValueError("SDK source repository origin does not match")
    commit = git(source, "rev-parse", "--verify", prefix + "^{commit}")
    if not re.fullmatch("[0-9a-f]{40}", commit) or not commit.startswith(prefix):
        raise ValueError("Locked SDK commit is not available in the local source repository")
    parent = config_path.parent / "dependency-sources"
    parent.mkdir(exist_ok=True, parents=True, mode=0o700)
    mirror = parent / ("cpp-sdk-" + commit[:12])
    branch = "codex/kaki-locked-sdk-" + commit[:12]
    marker = mirror / ".kaki-dependency-source.json"
    expected = {"schema": 1, "commit": commit, "locked_version": version, "source_repository": str(source)}
    if mirror.is_symlink():
        raise ValueError("Do not adopt a symlink as a dependency mirror")
    if mirror.exists():
        if not marker.is_file() or json.loads(marker.read_text()) != expected:
            raise ValueError("Existing mirror is not owned by this locked source")
    else:
        subprocess.run(
            [
                "git",
                "-c",
                "core.hooksPath=/dev/null",
                "clone",
                "--no-hardlinks",
                "--no-checkout",
                str(source),
                str(mirror),
            ],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "-C", str(mirror), "switch", "-c", branch, commit], check=True, capture_output=True
        )
        subprocess.run(["git", "-C", str(mirror), "remote", "set-url", "origin", ORIGIN], check=True)
        marker.write_text(json.dumps(expected, ensure_ascii=False, indent=2))
        marker.chmod(0o600)
    if (
        git(mirror, "rev-parse", "HEAD") != commit
        or git(mirror, "branch", "--show-current") != branch
        or git(mirror, "status", "--porcelain", "--untracked-files=no")
    ):
        raise ValueError("Mirror changed; no reset/stash/overwrite was performed")
    name = "devbox-sdk-prepare-" + commit[:12]
    profile = base.model_dump(mode="json", by_alias=True)
    profile.update(
        description=f"只读准备Media锁定SDK {version}，完整SHA {commit}；固定SDK镜像/分支/SHA，唯一可变参数task；不改SDK源码，不要求push",
        cwd=str(mirror),
        argv=base.argv + ["--repo", "sdk", "--branch", branch, "--commit", commit],
        allowArguments=True,
        allowedFlags=["--task"],
        pathFlags=[],
        writeFlags=[],
    )
    raw = json.loads(config_path.read_text())
    commands = raw.setdefault("tools", {}).setdefault("commands", {})
    if name in commands and commands[name] != profile:
        raise ValueError("Profile name already has different configuration; review before replacing it")
    commands[name] = copy.deepcopy(profile)
    dependency_name = None
    dependency_base = options.tools.commands.get("devbox-dependencies")
    if dependency_base is not None:
        if dependency_base.capability != "external.write":
            raise ValueError("SDK dependency preparation requires the existing authorized write profile")
        dependency_name = "devbox-sdk-dependencies-" + commit[:12]
        dependency_profile = dependency_base.model_dump(mode="json", by_alias=True)
        dependency_profile.update(
            description=f"为锁定SDK {commit}的BUILD声明准备Devbox固定Git依赖；固定镜像cwd，唯一参数task，不传凭据、不修改SDK",
            cwd=str(mirror),
            allowArguments=True,
            allowedFlags=["--task"],
            pathFlags=[],
            writeFlags=[],
        )
        # Bind the SDK declaration, not the active Media workspace or an older SDK mirror.
        dependency_profile["files"] = {
            **dependency_base.files,
            str(mirror / "BUILD"): hashlib.sha256((mirror / "BUILD").read_bytes()).hexdigest(),
            str(marker): hashlib.sha256(marker.read_bytes()).hexdigest(),
        }
        if dependency_name in commands and commands[dependency_name] != dependency_profile:
            raise ValueError(
                "Dependency profile already has different configuration; review before replacing it"
            )
        commands[dependency_name] = dependency_profile
    backup = config_path.with_name("config.before-locked-sdk-" + str(time.time_ns()) + ".json")
    backup.write_bytes(config_path.read_bytes())
    backup.chmod(0o600)
    temp = config_path.with_name(".locked-sdk-" + str(time.time_ns()) + ".json")
    temp.write_text(json.dumps(raw, ensure_ascii=False, indent=2))
    temp.chmod(0o600)
    temp.replace(config_path)
    return {
        "profile": name,
        "dependency_profile": dependency_name,
        "sdk_commit": commit,
        "locked_version": version,
        "mirror": str(mirror),
        "note": "Source/profile prepared only. No remote compilation, push, credential copying or original-repository edit. Restart idle Kaki to load configuration.",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--media", type=Path, required=True)
    parser.add_argument("--sdk", type=Path, required=True)
    parser.add_argument("--config", type=Path, default=Path("~/.kaki/config.json"))
    print(json.dumps(install(parser.parse_args()), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
