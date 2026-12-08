"""Build Folder Sync Tool application, installer, and license-generator EXE files."""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parent
DIST = PROJECT / "dist"
APPLICATION_FILES = (
    "FolderSyncTool.exe",
    "FolderSyncService.exe",
    "FolderSyncLicenseGenerator.exe",
)


def build(name: str, script: str, extra_args: list[str] | None = None) -> None:
    with tempfile.TemporaryDirectory(prefix=f"FolderSync-{name}-") as workpath:
        args = [
            sys.executable, "-m", "PyInstaller",
            "--clean", "--noconsole", "--name", name,
            "--distpath", str(DIST), "--workpath", workpath,
            "--specpath", str(PROJECT / "build"),
            script,
        ]
        if extra_args:
            args[args.index(script):args.index(script)] = extra_args
        subprocess.run(args, cwd=PROJECT, check=True)


def sign(path: Path) -> None:
    thumbprint = os.environ.get("FOLDER_SYNC_CERT_THUMBPRINT", "").strip()
    if not thumbprint:
        return

    signtool = shutil.which("signtool.exe") or shutil.which("signtool")
    if not signtool:
        raise RuntimeError(
            "FOLDER_SYNC_CERT_THUMBPRINT is set, but signtool.exe was not found.")
    subprocess.run([
        signtool, "sign", "/sha1", thumbprint, "/s", "My",
        "/fd", "SHA256", "/tr", "http://timestamp.digicert.com",
        "/td", "SHA256", str(path),
    ], check=True)


def main() -> None:
    subprocess.run([sys.executable, "-m", "pip", "install", "--upgrade", "pip",
                   "pyinstaller", "pywin32", "cryptography", "Send2Trash"], check=True)
    build("FolderSyncTool", "main.py", ["--onefile"])
    build("FolderSyncService", "windows_service.py", [
        "--onefile", "--console", "--hidden-import=win32timezone"])
    build("FolderSyncLicenseGenerator", "license_generator.py", ["--onefile"])

    for name in APPLICATION_FILES:
        sign(DIST / name)

    installer_data = []
    for name in APPLICATION_FILES:
        source = DIST / name
        installer_data.extend(["--add-data", f"{source};."])
    assets = PROJECT / "assets"
    if assets.is_dir():
        installer_data.extend(["--add-data", f"{assets};assets"])
    build("FolderSyncToolSetup", "install.py", [
        "--onefile", "--uac-admin", *installer_data])
    sign(DIST / "FolderSyncToolSetup.exe")

    readme = PROJECT / "README.md"
    if readme.exists():
        shutil.copy2(readme, DIST / "README.txt")

    print(f"Release files created in: {DIST}")


if __name__ == "__main__":
    main()
