import importlib.util
import json
import os
import plistlib
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from PIL import Image

from kaki import __version__
from kaki.macos_app import BUNDLE_ID, ICON, install_bundle


@pytest.fixture
def installer():
    path = Path(__file__).parents[1] / "scripts/install_macos_app.py"
    spec = importlib.util.spec_from_file_location("kaki_install_macos_app", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_installer_selects_global_tool_when_uv_run_shadows_path(installer, tmp_path, monkeypatch):
    uv = tmp_path / "uv"
    project_entry = tmp_path / "project/.venv/bin/kaki-app"
    tool_bin = tmp_path / "custom-tool-bin"
    monkeypatch.setattr(installer.shutil, "which", lambda name: str(uv if name == "uv" else project_entry))
    monkeypatch.setattr(
        installer.subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(a[0], 0, str(tool_bin) + "\n", ""),
    )
    assert installer.default_executable() == tool_bin / "kaki-app"


@pytest.mark.parametrize("code,directory", [(1, ""), (0, "relative-directory")])
def test_installer_refuses_unknown_uv_tool_directory(installer, tmp_path, monkeypatch, code, directory):
    monkeypatch.setattr(installer.shutil, "which", lambda _: str(tmp_path / "uv"))
    monkeypatch.setattr(
        installer.subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(a[0], code, directory, ""),
    )
    with pytest.raises(SystemExit, match="--executable"):
        installer.default_executable()


def test_explicit_installer_entry_does_not_require_uv_lookup(installer, tmp_path, monkeypatch):
    entry, destination = tmp_path / "custom/kaki-app", tmp_path / "Kaki.app"
    monkeypatch.setattr(
        sys, "argv", ["installer", "--executable", str(entry), "--destination", str(destination)]
    )
    monkeypatch.setattr(installer, "default_executable", lambda: pytest.fail("unexpected uv lookup"))
    installed = []
    monkeypatch.setattr(installer, "install", lambda *args: installed.append(args))
    installer.main()
    assert installed == [(destination, entry)]


def test_ragdoll_assets_are_packaged_and_not_empty():
    web = Path(__file__).parents[1] / "src/kaki/ui/icon.png"
    for path, minimum in [(ICON, 1024), (web, 128)]:
        with Image.open(path) as image:
            assert image.mode == "RGBA"
            assert image.width == image.height and image.width >= minimum
            assert image.getchannel("A").getbbox() is not None


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS bundle uses Foundation/clang")
def test_native_bundle_is_real_executable_and_reuses_python(tmp_path, monkeypatch):
    monkeypatch.setenv("KAKI_HOME", str(tmp_path / "state"))
    bundle = install_bundle(tmp_path / "Kaki.app")
    executable = bundle / "Contents/MacOS/Kaki"
    assert executable.read_bytes()[:4] in {b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"}
    info = plistlib.loads((bundle / "Contents/Info.plist").read_bytes())
    assert info["CFBundleIdentifier"] == BUNDLE_ID
    assert info["CFBundleName"] == info["CFBundleDisplayName"] == "Kaki"
    assert info["CFBundleVersion"] == __version__
    manifest = json.loads((bundle / "Contents/Resources/launcher.json").read_text())
    assert manifest["python"] == sys.executable
    assert Path(manifest["library"]).is_file()
    version = subprocess.run([str(executable), "--help"], capture_output=True, text=True, timeout=15)
    assert version.returncode == 0 and "Kaki" in version.stdout
    modified = executable.stat().st_mtime_ns
    assert install_bundle(bundle) == bundle and executable.stat().st_mtime_ns == modified
    with Image.open(bundle / "Contents/Resources/Kaki.icns") as icon:
        assert icon.width >= 512


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS installer")
def test_installer_refuses_unrelated_app_and_backs_up_owned_bundle(tmp_path, monkeypatch):
    monkeypatch.setenv("KAKI_HOME", str(tmp_path / "state"))
    destination = tmp_path / "Kaki.app"
    contents = destination / "Contents"
    contents.mkdir(parents=True)
    (contents / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "other.application"}))
    from kaki.types import KakiError

    with pytest.raises(KakiError, match="不是Kaki"):
        install_bundle(destination)
    (contents / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": BUNDLE_ID}))
    (contents / "keep.txt").write_text("old launcher")
    install_bundle(destination)
    backups = list((tmp_path / "state/backups").glob("Kaki-before-*.app"))
    assert len(backups) == 1 and (backups[0] / "Contents/keep.txt").read_text() == "old launcher"


@pytest.mark.skipif(
    sys.platform != "darwin" or os.environ.get("KAKI_TEST_NATIVE") != "1",
    reason="requires explicit native desktop verification",
)
def test_running_application_is_kaki_instead_of_python(workspace, tmp_path):
    from AppKit import NSRunningApplication

    bundle = install_bundle(tmp_path / "Kaki.app")
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"providers": {"openai": {"apiKey": "fixture-no-model-call"}}}))
    log_path = tmp_path / "native.log"
    with log_path.open("w") as log:
        process = subprocess.Popen(
            [str(bundle / "Contents/MacOS/Kaki"), "--config", str(config), "-C", str(workspace.root)],
            stdout=log,
            stderr=log,
            start_new_session=True,
        )
        try:
            deadline = time.monotonic() + 20
            running = None
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise AssertionError(log_path.read_text())
                running = NSRunningApplication.runningApplicationWithProcessIdentifier_(process.pid)
                if (
                    running is not None
                    and running.localizedName() == "Kaki"
                    and running.bundleIdentifier() == BUNDLE_ID
                    and running.isFinishedLaunching()
                ):
                    break
                time.sleep(0.05)
            else:
                raise AssertionError("Kaki did not finish native launch: " + log_path.read_text())
            assert running is not None and running.localizedName() == "Kaki"
            assert running.bundleIdentifier() == BUNDLE_ID
            assert Path(str(running.bundleURL().path())) == bundle
            assert running.icon() is not None
            process.send_signal(signal.SIGINT)
            process.wait(timeout=15)
            assert process.returncode == 130
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=5)
