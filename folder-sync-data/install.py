"""Install the bundled Folder Sync Tool applications and Windows service."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

from config_store import APP_ROOT, DATA_ROOT, default_config, ensure_directories, save_config

PAYLOAD_FILES = (
    "FolderSyncTool.exe",
    "FolderSyncService.exe",
    "FolderSyncLicenseGenerator.exe",
)


class InstallationError(RuntimeError):
    pass


def copy_payload(project: Path, install_root: Path = APP_ROOT) -> None:
    missing = [name for name in PAYLOAD_FILES if not (project / name).is_file()]
    if missing:
        raise FileNotFoundError(
            "Installer payload is incomplete; missing: " + ", ".join(missing))

    install_root.mkdir(parents=True, exist_ok=True)
    for name in PAYLOAD_FILES:
        shutil.copy2(project / name, install_root / name)

    assets = project / "assets"
    if assets.is_dir():
        shutil.copytree(assets, install_root / "assets", dirs_exist_ok=True)


def install() -> None:
    ensure_directories()
    project = Path(getattr(
        sys, "_MEIPASS", Path(__file__).resolve().parent))
    copy_payload(project)
    save_config(default_config())
    grant_data_access()

    service = APP_ROOT / "FolderSyncService.exe"
    result = subprocess.run(
        [str(service), "install", "--startup", "manual"],
        check=False,
        cwd=APP_ROOT,
        capture_output=True,
        text=True,
    )
    if result.returncode:
        detail = "\n".join(
            part.strip() for part in (result.stdout, result.stderr) if part.strip())
        raise InstallationError(
            f"Could not register the FolderSyncTool service "
            f"(exit code {result.returncode}).\n{detail}")
    print(f"Installed Folder Sync Tool at {APP_ROOT}")
    print(f"Application: {APP_ROOT / 'FolderSyncTool.exe'}")
    print(f"License generator: {APP_ROOT / 'FolderSyncLicenseGenerator.exe'}")
    print(f"Data and logs: {DATA_ROOT}")
    if getattr(sys, "frozen", False):
        show_install_complete()


def uninstall() -> None:
    service = APP_ROOT / "FolderSyncService.exe"
    if service.exists():
        subprocess.run([str(service), "stop"], check=False, cwd=APP_ROOT)
        subprocess.run([str(service), "remove"], check=False, cwd=APP_ROOT)
    print("FolderSyncTool service removed. Application files may be deleted manually.")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action", choices=("install", "uninstall"), nargs="?", default="install")
    args = parser.parse_args()
    if args.action == "install":
        install()
    else:
        uninstall()


def grant_data_access() -> None:
    result = subprocess.run(
        [
            "icacls.exe", str(DATA_ROOT), "/grant",
            "*S-1-5-32-545:(OI)(CI)M", "/T", "/C",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode:
        detail = "\n".join(
            part.strip() for part in (result.stdout, result.stderr) if part.strip())
        raise InstallationError(
            f"Could not grant application data access (exit code "
            f"{result.returncode}).\n{detail}")


def show_install_error(message: str) -> None:
    import tkinter as tk
    from tkinter import messagebox

    try:
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror("Folder Sync Tool installation failed", message)
        root.destroy()
    except tk.TclError:
        print(message, file=sys.stderr)


def show_install_complete() -> None:
    import tkinter as tk
    from tkinter import messagebox

    root = tk.Tk()
    root.withdraw()
    messagebox.showinfo(
        "Folder Sync Tool installed",
        f"Installed to:\n{APP_ROOT}\n\n"
        "Open FolderSyncLicenseGenerator.exe to generate a license, then "
        "FolderSyncTool.exe to activate and run the tool.",
    )
    root.destroy()


if __name__ == "__main__":
    try:
        main()
    except (OSError, InstallationError) as exc:
        show_install_error(str(exc))
        raise
