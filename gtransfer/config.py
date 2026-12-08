"""Configuration management for GTransfer."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

DEFAULT_CHUNK_SIZE = 16 * 1024 * 1024  # 16 MiB raw -> ~21.3 MiB Base64 MIME (safely < 25 MB Gmail limit)
MAX_GMAIL_CHUNK_SIZE = 18 * 1024 * 1024  # 18 MiB upper safe bound for Gmail attachments
DEFAULT_SMTP_HOST = "smtp.gmail.com"
DEFAULT_SMTP_PORT = 465
DEFAULT_IMAP_HOST = "imap.gmail.com"
DEFAULT_IMAP_PORT = 993


def get_app_dir() -> Path:
    """Return the persistent user config/state directory (~/.gtransfer or GTRANSFER_HOME)."""
    override = os.environ.get("GTRANSFER_HOME")
    base = Path(override).expanduser() if override else Path.home() / ".gtransfer"
    base.mkdir(parents=True, exist_ok=True)
    return base


@dataclass
class GTransferConfig:
    """Saved settings for SMTP/IMAP, Gmail OAuth2, Git remote, and Web Link."""

    gmail_email: str = ""
    gmail_app_password: str = ""
    smtp_host: str = DEFAULT_SMTP_HOST
    smtp_port: int = DEFAULT_SMTP_PORT
    imap_host: str = DEFAULT_IMAP_HOST
    imap_port: int = DEFAULT_IMAP_PORT

    oauth_credentials_path: str = ""
    oauth_token_path: str = ""

    git_repo_url: str = ""
    git_token: str = ""
    git_branch_prefix: str = "gtransfer"

    public_web_url: str = ""
    default_chunk_size: int = DEFAULT_CHUNK_SIZE
    work_dir: str = ""

    def resolved_credentials_path(self) -> Path:
        if self.oauth_credentials_path:
            return Path(self.oauth_credentials_path).expanduser()
        return get_app_dir() / "credentials.json"

    def resolved_token_path(self) -> Path:
        if self.oauth_token_path:
            return Path(self.oauth_token_path).expanduser()
        return get_app_dir() / "token.json"

    def resolved_work_dir(self) -> Path:
        if self.work_dir:
            p = Path(self.work_dir).expanduser()
        else:
            p = get_app_dir() / "workspace"
        p.mkdir(parents=True, exist_ok=True)
        return p

    def to_safe_dict(self) -> dict:
        """Return config dictionary with secrets masked for API/UI display."""
        data = asdict(self)
        data["has_app_password"] = bool(self.gmail_app_password)
        data["has_git_token"] = bool(self.git_token)
        data["gmail_app_password"] = "********" if self.gmail_app_password else ""
        data["git_token"] = "********" if self.git_token else ""
        data["oauth_credentials_exists"] = self.resolved_credentials_path().exists()
        data["oauth_token_exists"] = self.resolved_token_path().exists()
        return data


def config_file_path() -> Path:
    return get_app_dir() / "config.json"


def load_config() -> GTransferConfig:
    """Load configuration from disk, overridden by GTRANSFER_* environment variables."""
    path = config_file_path()
    data: dict = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            data = {}

    cfg = GTransferConfig(**{k: v for k, v in data.items() if k in GTransferConfig.__dataclass_fields__})

    env_map = {
        "GTRANSFER_EMAIL": "gmail_email",
        "GTRANSFER_APP_PASSWORD": "gmail_app_password",
        "GTRANSFER_SMTP_HOST": "smtp_host",
        "GTRANSFER_IMAP_HOST": "imap_host",
        "GTRANSFER_OAUTH_CREDENTIALS": "oauth_credentials_path",
        "GTRANSFER_OAUTH_TOKEN": "oauth_token_path",
        "GTRANSFER_GIT_REPO": "git_repo_url",
        "GTRANSFER_GIT_TOKEN": "git_token",
        "GTRANSFER_PUBLIC_WEB_URL": "public_web_url",
        "GTRANSFER_WORK_DIR": "work_dir",
    }
    for env_key, attr in env_map.items():
        val = os.environ.get(env_key)
        if val:
            setattr(cfg, attr, val)

    return cfg


def save_config(cfg: GTransferConfig) -> Path:
    """Persist configuration to disk with restrictive permissions when possible."""
    path = config_file_path()
    path.write_text(json.dumps(asdict(cfg), indent=2), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path
