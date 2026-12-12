"""Build a real macOS bundle while reusing the installed Python runtime in-process."""

from __future__ import annotations

import hashlib
import json
import os
import plistlib
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import uuid
from pathlib import Path

from PIL import Image

from kaki import __version__
from kaki.config import kaki_home
from kaki.types import KakiError

BUNDLE_ID = "io.kaki.agent"
ICON = Path(__file__).parent / "resources" / "kaki-ragdoll.png"
LAUNCHER = Path(__file__).with_name("kaki_launcher.m")


def descriptor():
    library = Path(sysconfig.get_config_var("LIBDIR") or "") / (sysconfig.get_config_var("LDLIBRARY") or "")
    if not library.is_file():
        raise KakiError("Python共享库不可用；请使用uv Python 3.12重新安装Kaki")
    value = {
        "schema_version": 1,
        "python": sys.executable,
        "library": str(library.resolve()),
        "version": __version__,
    }
    value["signature"] = hashlib.sha256(
        json.dumps(value, sort_keys=True).encode() + ICON.read_bytes() + LAUNCHER.read_bytes()
    ).hexdigest()
    return value


def matches(bundle: Path, value):
    try:
        saved = json.loads((bundle / "Contents/Resources/launcher.json").read_text())
        info = plistlib.loads((bundle / "Contents/Info.plist").read_bytes())
        executable = bundle / "Contents/MacOS/Kaki"
        return (
            saved == value
            and info.get("CFBundleIdentifier") == BUNDLE_ID
            and executable.is_file()
            and os.access(executable, os.X_OK)
            and (bundle / "Contents/Resources/Kaki.icns").is_file()
        )
    except (OSError, ValueError, plistlib.InvalidFileException):
        return False


def install_bundle(destination: Path, *, value=None):
    if sys.platform != "darwin":
        raise KakiError("原生App启动器仅支持macOS")
    value = value or descriptor()
    if matches(destination, value):
        return destination
    if destination.exists():
        try:
            info = plistlib.loads((destination / "Contents/Info.plist").read_bytes())
        except (OSError, ValueError, plistlib.InvalidFileException):
            info = {}
        if info.get("CFBundleIdentifier") != BUNDLE_ID:
            raise KakiError("拒绝替换不是Kaki的同名应用")
    compiler = shutil.which("clang")
    if not compiler:
        raise KakiError("缺少clang；请安装Xcode Command Line Tools后重新安装App")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".kaki-build-", dir=destination.parent) as temp:
        staged = Path(temp) / "Kaki.app"
        macos, resources = staged / "Contents/MacOS", staged / "Contents/Resources"
        macos.mkdir(parents=True)
        resources.mkdir()
        result = subprocess.run(
            [
                compiler,
                "-fobjc-arc",
                "-Os",
                "-framework",
                "Foundation",
                "-mmacosx-version-min=12.0",
                str(LAUNCHER),
                "-o",
                str(macos / "Kaki"),
            ],
            capture_output=True,
            timeout=60,
        )
        if result.returncode:
            raise KakiError("无法编译Kaki原生启动器；请检查Xcode Command Line Tools")
        # PNG与ICNS只是同一设计的尺寸/容器派生，不重新绘制另一套品牌图案。
        with Image.open(ICON) as image:
            image.save(resources / "Kaki.icns", format="ICNS")
        shutil.copy2(ICON, resources / "Kaki.png")
        (resources / "launcher.json").write_text(json.dumps(value, ensure_ascii=False, indent=2))
        info = {
            "CFBundleName": "Kaki",
            "CFBundleDisplayName": "Kaki",
            "CFBundleIdentifier": BUNDLE_ID,
            "CFBundleExecutable": "Kaki",
            "CFBundlePackageType": "APPL",
            "CFBundleShortVersionString": __version__,
            "CFBundleVersion": __version__,
            "CFBundleIconFile": "Kaki.icns",
            "NSHighResolutionCapable": True,
            "LSMinimumSystemVersion": "12.0",
        }
        (staged / "Contents/Info.plist").write_bytes(plistlib.dumps(info))
        if destination.exists():
            if matches(destination, value):
                return destination
            # 只替换已验证的自有bundle，并保留上一版，避免丢弃用户的旧启动入口。
            backups = kaki_home() / "backups"
            backups.mkdir(parents=True, exist_ok=True, mode=0o700)
            previous = backups / ("Kaki-before-" + __version__ + "-" + uuid.uuid4().hex[:10] + ".app")
            destination.rename(previous)
            try:
                staged.rename(destination)
            except BaseException:
                previous.rename(destination)
                raise
        else:
            try:
                staged.rename(destination)
            except OSError:
                if not matches(destination, value):
                    raise
    return destination


def current_bundle():
    # sys.executable为venv解释器路径，dyld返回的才是进程真正的Mach-O入口。
    import ctypes

    library = ctypes.CDLL(None)
    size = ctypes.c_uint32(0)
    library._NSGetExecutablePath(None, ctypes.byref(size))
    buffer = ctypes.create_string_buffer(size.value)
    if library._NSGetExecutablePath(buffer, ctypes.byref(size)) != 0:
        return None
    executable = Path(os.fsdecode(buffer.value)).resolve()
    bundle = executable.parent.parent.parent
    return bundle if executable.name == "Kaki" and bundle.suffix == ".app" else None


def reexec_native(cwd, config_path, resume, model, port):
    value = descriptor()
    current = current_bundle()
    if current and matches(current, value):
        return
    installed = Path.home() / "Applications/Kaki.app"
    bundle = (
        installed
        if matches(installed, value)
        else install_bundle(kaki_home() / "app/launchers" / value["signature"][:20] / "Kaki.app", value=value)
    )
    argv = [str(bundle / "Contents/MacOS/Kaki")]
    for flag, argument in [
        ("--cwd", cwd),
        ("--config", config_path),
        ("--resume", resume),
        ("--model", model),
    ]:
        if argument is not None:
            argv.extend([flag, str(argument)])
    if port:
        argv.extend(["--port", str(port)])
    # exec保留PID和信号语义；不是另起一个持有Dock图标、但没有窗口的父进程。
    os.execv(argv[0], argv)
