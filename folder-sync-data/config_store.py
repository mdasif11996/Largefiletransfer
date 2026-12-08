"""Persistent Folder Sync Tool configuration storage."""

import json
import os
from pathlib import Path


APP_ROOT = Path(os.environ.get(
    "PROGRAMFILES", r"C:\Program Files")) / "FolderSyncTool"
DATA_ROOT = Path(os.environ.get(
    "PROGRAMDATA", r"C:\ProgramData")) / "FolderSyncTool"
CONFIG_FILE = DATA_ROOT / "config.json"


def ensure_directories() -> dict[str, Path]:
    directories = {
        "app": APP_ROOT,
        "data": DATA_ROOT,
        "source": DATA_ROOT / "Source",
        "target": DATA_ROOT / "Target",
        "logs": DATA_ROOT / "Logs",
        "backups": DATA_ROOT / "Backups",
    }
    for key, directory in directories.items():
        if key == "app":
            continue
        directory.mkdir(parents=True, exist_ok=True)
    return directories


def default_config() -> dict:
    directories = ensure_directories()
    return {
        "source": str(directories["source"]),
        "target": str(directories["target"]),
        "source_server": "",
        "source_port": "",
        "target_server": "",
        "target_port": "",
        "interval": 5.0,
        "delete_removed": True,
        "exclusions": [],
        "encryption_enabled": False,
        "encryption_passphrase": "",
        "bandwidth_mbps": 0.0,
        "chunk_kb": 4096,
        "worker_count": 8,
        "auto_tune": True,
        "compression_enabled": True,
        "master_log_path": str(directories["logs"]),
        "log_cutoff_mb": 5,
        "log_backup_count": 3,
    }


def load_config() -> dict:
    ensure_directories()
    if not CONFIG_FILE.exists():
        config = default_config()
        save_config(config)
        return config
    try:
        return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        config = default_config()
        save_config(config)
        return config


def save_config(config: dict) -> None:
    ensure_directories()
    CONFIG_FILE.write_text(json.dumps(
        config, indent=2, ensure_ascii=False), encoding="utf-8")
