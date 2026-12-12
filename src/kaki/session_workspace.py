"""Session worktrees preserve project identity while isolating mutable execution files."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import re
import signal
import stat
import subprocess
import threading
import time
from dataclasses import replace
from pathlib import Path

from kaki.execution import process_env
from kaki.types import KakiError, now, uid
from kaki.workspace import WorkspaceLease


class SessionWorkspaces:
    def __init__(self, workspace, store, config):
        self.workspace, self.store, self.config = workspace, store, config

    def git(self, root, *args, data=None, check=True, cancel=None):
        argv = [
            "git",
            "--no-pager",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "core.fsmonitor=false",
            "-C",
            str(root),
            *args,
        ]
        environment = process_env(
            {
                "GIT_OPTIONAL_LOCKS": "0",
                "GIT_AUTHOR_NAME": "Kaki",
                "GIT_AUTHOR_EMAIL": "kaki@localhost",
                "GIT_COMMITTER_NAME": "Kaki",
                "GIT_COMMITTER_EMAIL": "kaki@localhost",
                "PWD": str(root),
            }
        )
        process = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=environment,
            cwd=root,
            start_new_session=True,
        )
        deadline = time.monotonic() + 60
        try:
            while True:
                if cancel and cancel.is_set():
                    raise KakiError("会话工作树准备已停止，初始化目录已保留")
                if time.monotonic() >= deadline:
                    raise KakiError("会话工作树准备超时，原工作区未改动")
                try:
                    stdout, stderr = process.communicate(input=data, timeout=0.1)
                    break
                except subprocess.TimeoutExpired:
                    data = None
            result = subprocess.CompletedProcess(argv, process.returncode, stdout, stderr)
        finally:
            if process.poll() is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.communicate(timeout=2)
                except subprocess.TimeoutExpired:
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGKILL)
                    process.communicate(timeout=2)
        if check and result.returncode:
            raise KakiError(f"准备会话工作树失败（git {args[0]}，退出{result.returncode}）；原工作区未改动")
        return result

    def canonical(self):
        ws = self.workspace
        return replace(ws, root=ws.project_root, source_root=None, execution_session="")

    def execution_workspace(self, session, value):
        base = self.canonical()
        root = Path(value["path"]).resolve()
        allowed = (base.state / "worktrees").resolve()
        if (
            root.parent != allowed
            or not root.name.startswith(session + "-")
            or value.get("source_root") != str(base.root)
        ):
            raise KakiError("会话执行目录记录不属于当前项目")
        if not root.is_dir() or not (root / ".git").is_file():
            raise KakiError("会话独立工作树已丢失；未自动重建以免掩盖历史改动，请核对目录或创建新会话")

        def common(path):
            output = os.fsdecode(self.git(path, "rev-parse", "--git-common-dir").stdout).strip()
            return (path / output).resolve()

        if common(root) != common(base.root):
            raise KakiError("会话目录已不属于原Git仓库")
        # 规则/Skill是项目级可信资料；执行文件根和租约、浏览器、快照属于本会话。
        return replace(base, root=root, source_root=base.root, execution_session=session)

    def snapshot(self, base, commit):
        names = self.git(base.root, "diff", "--name-only", "-z", commit).stdout.split(b"\0")
        untracked = self.git(base.root, "ls-files", "--others", "--exclude-standard", "-z").stdout.split(
            b"\0"
        )
        safe, copies = [], {}
        total = 0
        for raw in dict.fromkeys([*names, *untracked]):
            if not raw:
                continue
            name = os.fsdecode(raw)
            try:
                base.path(name)
            except KakiError:
                continue
            path = base.root / name
            if path.is_dir() and not path.is_symlink():
                continue
            if raw in names:
                safe.append(name)
            if raw in untracked and path.exists():
                mode = path.lstat().st_mode
                content = os.fsencode(os.readlink(path)) if stat.S_ISLNK(mode) else path.read_bytes()
                total += len(content)
                if len(content) > 16 * 1024 * 1024 or total > 128 * 1024 * 1024:
                    raise KakiError("未跟踪文件过大，请先整理或提交后再创建隔离会话")
                copies[name] = (mode, content)
        patch = (
            self.git(
                base.root,
                "diff",
                "--binary",
                "--no-ext-diff",
                "--no-textconv",
                commit,
                "--",
                *[":(literal)" + name for name in safe],
            ).stdout
            if safe
            else b""
        )
        if len(patch) > 64 * 1024 * 1024:
            raise KakiError("工作区未提交差异过大，请整理后重试")
        digest = hashlib.sha256(patch)
        for name, (mode, content) in sorted(copies.items()):
            digest.update(os.fsencode(name))
            digest.update(str(mode).encode())
            digest.update(content)
        return patch, copies, digest.hexdigest()

    def create(self, base, session, value, cancel):
        source_head = self.git(base.root, "rev-parse", "--verify", "HEAD", check=False)
        head = os.fsdecode(source_head.stdout).strip() if source_head.returncode == 0 else None
        if head is None:
            tree = self.git(base.root, "hash-object", "-w", "-t", "tree", "--stdin", data=b"").stdout.strip()
            head = os.fsdecode(
                self.git(
                    base.root,
                    "-c",
                    "commit.gpgsign=false",
                    "commit-tree",
                    os.fsdecode(tree),
                    "-m",
                    "Kaki isolated session initial base",
                ).stdout
            ).strip()
        patch, copies, stamp = self.snapshot(base, head)
        root = Path(value["path"])
        self.git(base.root, "worktree", "add", "-b", value["branch"], str(root), head, cancel=cancel)
        if patch:
            self.git(root, "apply", "--binary", "-", data=patch, cancel=cancel)
        for name, (mode, content) in copies.items():
            if cancel.is_set():
                raise KakiError("会话工作树准备已停止，初始化目录已保留")
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists() or target.is_symlink():
                raise KakiError("隔离目录的初始化文件出现冲突，未覆盖已有文件")
            if stat.S_ISLNK(mode):
                target.symlink_to(os.fsdecode(content))
            else:
                target.write_bytes(content)
                target.chmod(stat.S_IMODE(mode))
        # 工作树创建期间源目录若改变就失败关闭，不把混合版本当作一致基线。
        _, _, after = self.snapshot(base, head)
        latest = self.git(base.root, "rev-parse", "--verify", "HEAD", check=False)
        if (
            after != stamp
            or latest.returncode != source_head.returncode
            or latest.stdout != source_head.stdout
        ):
            raise KakiError("原工作区在准备期间发生变化；新目录已保留，请重试创建隔离会话")
        return {**value, "status": "ready", "base_commit": head, "source_stamp": stamp}

    async def ensure(self, session):
        base = self.canonical()
        row = await self.store.run("session", session)
        saved = json.loads(row.get("execution_json") or "{}")
        if saved.get("status") == "ready":
            return await asyncio.to_thread(self.execution_workspace, session, saved)
        if self.config.runtime.session_isolation == "shared":
            return base
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", session):
            raise KakiError("会话ID不能用于隔离目录")
        parent = base.state / "worktrees"
        if parent.resolve().is_relative_to(base.root):
            raise KakiError("隔离目录必须位于原仓库外，请将KAKI_HOME设置到仓库外")
        state = base.state / "sessions" / session
        state.mkdir(parents=True, exist_ok=True, mode=0o700)
        parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        lease, source_lease = WorkspaceLease(state), WorkspaceLease(base.state)
        lease.acquire()
        try:
            # 等待租约后再次读取，以采用另一个进程已经完成的目录。
            row = await self.store.run("session", session)
            saved = json.loads(row.get("execution_json") or "{}")
            if saved.get("status") == "ready":
                return await asyncio.to_thread(self.execution_workspace, session, saved)
            async with asyncio.timeout(60):
                while True:
                    try:
                        source_lease.acquire()
                        break
                    except KakiError:
                        await asyncio.sleep(0.05)
            suffix = uid()[:12]
            value = {
                "mode": "worktree",
                "status": "creating",
                "source_root": str(base.root),
                "path": str(parent / (session + "-" + suffix)),
                "branch": "kaki/session-" + session + "-" + suffix,
                "created_at": now(),
            }
            previous = saved.get("previous_attempts", []) + (
                [{k: saved[k] for k in ("path", "branch", "status") if k in saved}] if saved else []
            )
            value["previous_attempts"] = previous
            await self.store.run("set_session_execution", session, value)
            # 原子持久化不能被界面取消截断；未知的初始化目录保留而非force删除。
            cancel = threading.Event()
            job = asyncio.create_task(asyncio.to_thread(self.create, base, session, value, cancel))
            try:
                result = await asyncio.shield(job)
            except asyncio.CancelledError:
                cancel.set()
                try:
                    result = await asyncio.shield(job)
                    await self.store.run("set_session_execution", session, result)
                except Exception:
                    await self.store.run("set_session_execution", session, {**value, "status": "failed"})
                raise
            except Exception:
                await self.store.run("set_session_execution", session, {**value, "status": "failed"})
                raise
            await self.store.run("set_session_execution", session, result)
            return await asyncio.to_thread(self.execution_workspace, session, result)
        finally:
            source_lease.release()
            lease.release()
