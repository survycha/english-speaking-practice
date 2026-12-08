"""Prepare the Windows tool's local Python environment and launch the recorder."""

import json
import msvcrt
import os
from pathlib import Path
import subprocess
import sys
from time import time_ns
import venv

from pronounce_ai import SETTINGS_PATH, configure
from pronounce_lock import open_hidden_lock


APP_DIR = Path(__file__).resolve().parent
VENV_DIR = APP_DIR / ".pronounce-venv"
VENV_PYTHON = VENV_DIR / "Scripts" / "python.exe"
READY_MARKER = VENV_DIR / ".dependencies-ready"
SETUP_LOCK = APP_DIR / ".pronounce-setup.lock"
PYPI = "https://pypi.org/simple"
PYTORCH_CPU = "https://download.pytorch.org/whl/cpu"
TORCH_VERSION = "2.7.1+cpu"
VISION_VERSION = "0.22.1+cpu"
APP_PACKAGES = {"openpronounce": "1.1.0", "transformers": "5.17.0", "pywin32": "312"}
READINESS_VERSION = "2"


def installed_versions():
    names = ("pip", "torch", "torchvision", *APP_PACKAGES)
    probe = f"""
import json
import sys
import sysconfig
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

if (not (3, 10) <= sys.version_info[:2] <= (3, 13)
        or sysconfig.get_platform() != 'win-amd64'
        or sys.prefix == sys.base_prefix
        or Path(sys.prefix).resolve() != Path(sys.argv[1]).resolve()):
    sys.exit(1)
versions = {{}}
for name in {names!r}:
    try:
        versions[name] = version(name)
    except PackageNotFoundError:
        versions[name] = None
print(json.dumps(versions))
"""
    result = subprocess.check_output(
        [VENV_PYTHON, "-I", "-B", "-X", "utf8", "-c", probe, VENV_DIR],
        encoding="utf-8",
        stderr=subprocess.PIPE,
    )
    return json.loads(result)


def create_environment():
    if VENV_DIR.resolve() != VENV_DIR:
        raise RuntimeError("工具环境目录是链接。请将工具解压到新的普通文件夹后启动。")
    if VENV_DIR.exists():
        if VENV_DIR in Path(sys.executable).resolve().parents:
            raise RuntimeError("当前 Python 正在使用此环境。请用基础 Python 重新启动工具。")
        backup = APP_DIR / f"{VENV_DIR.name}-backup-{time_ns()}"
        VENV_DIR.rename(backup)
        print(f"原虚拟环境已保留在 {backup.name}。", flush=True)
        cache = backup / "model-cache"
        if cache.is_dir() and cache.resolve() == cache:
            VENV_DIR.mkdir()
            cache.rename(VENV_DIR / cache.name)
    print("正在创建工具专用的 Python 环境……", flush=True)
    venv.EnvBuilder(with_pip=True).create(VENV_DIR)


def run_pip(*args, **kwargs):
    return subprocess.run(
        [VENV_PYTHON, "-I", "-B", "-X", "utf8", "-m", "pip",
         "--disable-pip-version-check", *args],
        **kwargs,
    )


def pip_install(index, *packages, extra=()):
    run_pip("install", "--index-url", index, *extra, *packages, check=True)


def dependency_issue(requirements, pip_version):
    config = (VENV_DIR / "pyvenv.cfg").read_text(encoding="utf-8")
    settings = dict(line.split("=", 1) for line in config.splitlines() if "=" in line)
    inherited = any(key.strip().lower() == "include-system-site-packages" and value.strip().lower() == "true"
                    for key, value in settings.items())
    if inherited:
        # pip check would include incompatible packages from the base installation.
        if tuple(int(part) for part in pip_version.split(".")[:2]) < (22, 2):
            return None
        args = ("install", "--dry-run", "--no-index", *requirements)
    else:
        args = ("check",)
    result = run_pip(*args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace")
    if result.returncode:
        return result.stdout.strip() or "pip 未能完成依赖检查。"
    return None


def verify_imports():
    subprocess.run(
        [VENV_PYTHON, "-I", "-B", "-X", "utf8", "-c",
         "from openpronounce import assess; import pythoncom; from win32com.shell import shell; "
         "from transformers import Wav2Vec2ForCTC; from transformers.utils import is_torch_available; "
         "assert is_torch_available()"],
        check=True,
    )


def install_dependencies():
    try:
        versions = installed_versions()
    except PermissionError:
        raise
    except (OSError, subprocess.CalledProcessError, ValueError):
        create_environment()
        versions = installed_versions()
    if versions["pip"] is None:
        subprocess.run([VENV_PYTHON, "-I", "-B", "-X", "utf8", "-m", "ensurepip", "--upgrade"], check=True)
        versions = installed_versions()

    requirements = [f"{name}=={version}" for name, version in APP_PACKAGES.items()]
    requirements.append(f"torch=={TORCH_VERSION}")
    torch_packages = []
    if versions["torch"] != TORCH_VERSION:
        torch_packages.append(f"torch=={TORCH_VERSION}")
    if versions["torchvision"] is not None:
        requirements.append(f"torchvision=={VISION_VERSION}")
        if versions["torchvision"] != VISION_VERSION:
            torch_packages.append(f"torchvision=={VISION_VERSION}")
    needs_app_packages = any(versions[name] != required for name, required in APP_PACKAGES.items())
    if not (torch_packages or needs_app_packages):
        needs_app_packages = bool(dependency_issue(requirements, versions["pip"]))
    if torch_packages or needs_app_packages:
        READY_MARKER.unlink(missing_ok=True)
    if torch_packages:
        print("正在安装 CPU 版 PyTorch。首次下载可能需要几分钟……", flush=True)
        pip_install(PYTORCH_CPU, *torch_packages, extra=("--only-binary=:all:",))
    if needs_app_packages or (torch_packages and dependency_issue(requirements, versions["pip"])):
        print("正在安装 OpenPronounce 和其他依赖……", flush=True)
        pip_install(PYPI, *requirements, extra=("--use-pep517", "--prefer-binary"))
        if issue := dependency_issue(requirements, versions["pip"]):
            raise RuntimeError(f"依赖修复后仍有不一致：\n{issue}")
    ready = READY_MARKER.is_file() and READY_MARKER.read_text(encoding="utf-8").strip() == READINESS_VERSION
    if not ready:
        verify_imports()
        READY_MARKER.write_text(READINESS_VERSION, encoding="utf-8")
        print("录音工具依赖已就绪。", flush=True)


def main():
    args = sys.argv[1:]
    if any(arg in ("-h", "--help") for arg in args):
        # The recorder's argument parser exits for help before starting the server.
        from pronounce_app import main as recorder_main

        return recorder_main()
    try:
        with open_hidden_lock(SETUP_LOCK) as lock:
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                print("另一个窗口正在准备录音工具，请使用先打开的窗口。", file=sys.stderr)
                return 1
            if args == ["--configure-ai"]:
                return configure()
            if not SETTINGS_PATH.is_file():
                if configure(first_run=True):
                    return 1
            install_dependencies()
    except (OSError, subprocess.CalledProcessError, RuntimeError, ValueError) as error:
        print(f"录音工具启动准备失败：{error}", file=sys.stderr)
        print("请查看上方错误，确认网络可用后重新运行「开始练习.cmd」。", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130

    env = os.environ.copy()
    legacy_cache = VENV_DIR / "model-cache"
    if legacy_cache.is_dir() and not env.get("HF_HOME") and not env.get("HF_HUB_CACHE"):
        env["HF_HUB_CACHE"] = str(legacy_cache)
    env.setdefault("HF_HUB_DISABLE_XET", "1")
    try:
        return subprocess.call(
            [VENV_PYTHON, "-B", "-X", "utf8", APP_DIR / "pronounce_app.py", *args],
            env=env,
        )
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
