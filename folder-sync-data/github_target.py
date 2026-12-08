"""GitHub repository target support through the installed Git CLI."""

import hashlib
import os
import subprocess
from pathlib import Path
from urllib.parse import urlsplit


MANAGED_DIRECTORY = "folder-sync-data"
MAX_GITHUB_FILE_SIZE = 100 * 1024 * 1024


def is_url(value: str) -> bool:
    return "://" in value or value.startswith("git@")


def normalize_github_url(value: str) -> str:
    parsed = urlsplit(value.strip())
    if (parsed.scheme.lower() != "https" or
            parsed.hostname is None or
            parsed.hostname.lower() != "github.com" or
            parsed.port not in (None, 443) or
            parsed.username or parsed.password or
            parsed.query or parsed.fragment):
        raise ValueError(
            "Use an HTTPS GitHub repository URL without embedded credentials, "
            "for example https://github.com/owner/repository.")

    parts = [part for part in parsed.path.strip("/").split("/") if part]
    if len(parts) != 2 or parts[0] in (".", "..") or parts[1] in (".", ".."):
        raise ValueError(
            "GitHub target must identify one repository: "
            "https://github.com/owner/repository.")

    repository = parts[1]
    if repository.endswith(".git"):
        repository = repository[:-4]
    allowed = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-"
    if (not repository or
            any(character not in allowed for part in (parts[0], repository)
                for character in part)):
        raise ValueError(
            "GitHub owner and repository names contain unsupported characters.")
    return f"https://github.com/{parts[0]}/{repository}.git"


class GitHubTarget:
    """Keep a local clone and publish the mirrored folder to its default branch."""

    def __init__(self, remote_url: str):
        self.remote_url = normalize_github_url(remote_url)
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            cache_root = Path(local_app_data)
        else:
            cache_root = Path.home() / "AppData" / "Local"
        repository_key = hashlib.sha256(
            self.remote_url.encode("utf-8")).hexdigest()[:16]
        self.checkout = (
            cache_root / "FolderSyncTool" / "GitHubTargets" / repository_key)
        self.managed_path = self.checkout / MANAGED_DIRECTORY

    @staticmethod
    def validate_file_sizes(file_sizes: dict[str, int]) -> None:
        oversized = [
            f"{relative_path} ({size / (1024 * 1024):.1f} MB)"
            for relative_path, size in file_sizes.items()
            if size > MAX_GITHUB_FILE_SIZE
        ]
        if oversized:
            examples = ", ".join(oversized[:3])
            raise RuntimeError(
                "GitHub blocks regular Git files larger than 100 MB; "
                f"Git LFS is not configured. Oversized file(s): {examples}")

    def prepare(self) -> Path:
        if not (self.checkout / ".git").is_dir():
            if self.checkout.exists():
                raise RuntimeError(
                    f"GitHub checkout path exists but is not a Git repository: "
                    f"{self.checkout}. Move it aside and retry.")
            self.checkout.parent.mkdir(parents=True, exist_ok=True)
            self._git(
                ["clone", self.remote_url, str(self.checkout)],
                cwd=self.checkout.parent,
            )
        else:
            origin = self._git(
                ["remote", "get-url", "origin"], cwd=self.checkout)
            if normalize_github_url(origin.strip()) != self.remote_url:
                raise RuntimeError(
                    f"Existing checkout has a different origin: {self.checkout}")

        branch = self._git(
            ["branch", "--show-current"], cwd=self.checkout).strip()
        if not branch:
            raise RuntimeError(
                "GitHub checkout is detached; check out its default branch "
                "before syncing.")

        self._refresh(branch)
        self.managed_path.mkdir(parents=True, exist_ok=True)
        return self.managed_path

    def publish(self, file_sizes: dict[str, int]) -> None:
        self.validate_file_sizes(file_sizes)

        self._git(
            ["add", "--all", "--", MANAGED_DIRECTORY], cwd=self.checkout)
        changes = subprocess.run(
            ["git", "diff", "--cached", "--quiet", "--", MANAGED_DIRECTORY],
            cwd=str(self.checkout),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if changes.returncode == 0:
            return
        if changes.returncode != 1:
            raise RuntimeError(
                "Could not inspect staged GitHub changes: "
                f"{changes.stderr.strip() or changes.returncode}")

        self._git(
            ["commit", "-m", "Sync source folder"], cwd=self.checkout)
        branch = self._git(
            ["branch", "--show-current"], cwd=self.checkout).strip()
        if not branch:
            raise RuntimeError("Cannot push because the Git branch is detached.")
        self._git(["push", "origin", branch], cwd=self.checkout)

    def _refresh(self, branch: str) -> None:
        status = self._git(
            ["status", "--porcelain=v1", "-z", "--untracked-files=all"],
            cwd=self.checkout,
        )
        entries = status.split("\0")
        dirty_paths = []
        index = 0
        while index < len(entries):
            entry = entries[index]
            index += 1
            if not entry:
                continue
            state = entry[:2]
            relative_path = entry[3:].replace("\\", "/")
            dirty_paths.append(relative_path)
            if "R" in state or "C" in state:
                if index < len(entries) and entries[index]:
                    dirty_paths.append(entries[index].replace("\\", "/"))
                    index += 1

        outside_managed = [
            path for path in dirty_paths
            if path != MANAGED_DIRECTORY and
            not path.startswith(MANAGED_DIRECTORY + "/")
        ]
        if outside_managed:
            raise RuntimeError(
                "GitHub checkout has uncommitted changes outside "
                f"{MANAGED_DIRECTORY}: {', '.join(outside_managed[:3])}")

        stashed = bool(dirty_paths)
        if stashed:
            self._git(
                ["stash", "push", "--include-untracked",
                 "-m", "Folder Sync Tool pre-sync", "--", MANAGED_DIRECTORY],
                cwd=self.checkout,
            )
        remote_branch = self._git(
            ["ls-remote", "--heads", "origin", f"refs/heads/{branch}"],
            cwd=self.checkout,
        )
        if remote_branch:
            self._git(
                ["pull", "--ff-only", "origin", branch], cwd=self.checkout)
        if stashed:
            self._git(["stash", "pop"], cwd=self.checkout)

    @staticmethod
    def _git(arguments: list[str], cwd: Path) -> str:
        try:
            result = subprocess.run(
                ["git", *arguments],
                cwd=str(cwd),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except FileNotFoundError as exc:
            raise RuntimeError(
                "Git is required for GitHub targets. Install Git for Windows "
                "and ensure git.exe is on PATH.") from exc
        if result.returncode:
            detail = result.stderr.strip() or result.stdout.strip()
            raise RuntimeError(
                f"Git command failed ({' '.join(arguments[:2])}): "
                f"{detail or result.returncode}")
        return result.stdout
