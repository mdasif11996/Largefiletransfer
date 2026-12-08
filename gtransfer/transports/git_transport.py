"""Git transport & Git Web Link support for GTransfer."""

from __future__ import annotations

import base64
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, quote, urlencode, urlparse

from gtransfer.chunker import TransferManifest, human_size
from gtransfer.config import GTransferConfig
from gtransfer.transports.base import TransferSummary, TransferTransport, TransportError


def _strip_git_suffix(url: str) -> str:
    return url[:-4] if url.endswith(".git") else url


def parse_git_source(source: str) -> Tuple[str, Optional[str], Optional[str]]:
    """Parse a Git repo URL, GitHub/GitLab tree URL, or GTransfer Web Link.

    Returns (repo_url, branch, transfer_id).
    """
    source = source.strip()
    parsed = urlparse(source)

    # Check query parameters first (GTransfer Web Link format)
    if parsed.query:
        qs = parse_qs(parsed.query)
        git_param = qs.get("git", [None])[0]
        branch_param = qs.get("branch", [None])[0]
        tid_param = qs.get("transfer", [None])[0]
        if git_param:
            return git_param, branch_param, tid_param

    # Check GitHub / Gitea web URL: https://github.com/owner/repo/tree/<branch>[/transfers/<id>]
    m_gh = re.match(
        r"^(https?://[^/]+/[^/]+/[^/]+)/tree/(.+?)(?:/transfers/([^/]+))?/?$",
        source,
    )
    if m_gh:
        repo_base, branch, tid = m_gh.group(1), m_gh.group(2), m_gh.group(3)
        if not tid and branch.startswith("gtransfer/"):
            tid = branch.split("/", 1)[1]
        return f"{repo_base}.git", branch, tid

    # Check GitLab web URL: https://gitlab.com/owner/repo/-/tree/<branch>[/transfers/<id>]
    m_gl = re.match(
        r"^(https?://[^/]+/[^/]+/[^/]+)/-/tree/(.+?)(?:/transfers/([^/]+))?/?$",
        source,
    )
    if m_gl:
        repo_base, branch, tid = m_gl.group(1), m_gl.group(2), m_gl.group(3)
        if not tid and branch.startswith("gtransfer/"):
            tid = branch.split("/", 1)[1]
        return f"{repo_base}.git", branch, tid

    return source, None, None


def derive_git_web_url(repo_url: str, branch: str, transfer_id: str) -> str:
    """Derive a browser-viewable Git web URL for GitHub, GitLab, or Gitea remotes."""
    clean = _strip_git_suffix(repo_url.strip())
    if clean.startswith("git@") and ":" in clean:
        host_part, path_part = clean[4:].split(":", 1)
        clean = f"https://{host_part}/{path_part}"
    if clean.startswith(("http://", "https://")):
        lower = clean.lower()
        if "gitlab" in lower:
            return f"{clean}/-/tree/{branch}/transfers/{transfer_id}"
        return f"{clean}/tree/{branch}/transfers/{transfer_id}"
    return clean


def build_shareable_web_link(
    public_web_url: str,
    repo_url: str,
    branch: str,
    transfer_id: str,
) -> str:
    """Build a one-click web link pointing to the web UI (or fallback to Git tree URL)."""
    base = public_web_url.strip().rstrip("/")
    if not base:
        return derive_git_web_url(repo_url, branch, transfer_id)
    query = urlencode({"git": repo_url, "branch": branch, "transfer": transfer_id})
    return f"{base}/?{query}"


class GitTransport(TransferTransport):
    """Store & transfer chunked large files via a Git remote and shareable Web Link."""

    name = "git"

    def __init__(
        self,
        config: GTransferConfig,
        *,
        repo_url: Optional[str] = None,
        token: Optional[str] = None,
    ) -> None:
        self.config = config
        self.repo_url = (repo_url or config.git_repo_url).strip()
        self.token = (token or config.git_token).strip()

    def _require_repo(self, override: Optional[str] = None) -> str:
        repo = (override or self.repo_url).strip()
        if not repo:
            raise ValueError(
                "Git repository URL is required for Git transport. "
                "Set it in Settings, --git-repo, or GTRANSFER_GIT_REPO."
            )
        return repo

    def _run_git(
        self,
        args: List[str],
        *,
        cwd: Optional[Path] = None,
        repo_url: Optional[str] = None,
    ) -> str:
        env = os.environ.copy()
        env["GIT_TERMINAL_PROMPT"] = "0"

        cmd = ["git"]
        if self.token and repo_url and repo_url.startswith(("http://", "https://")):
            creds = base64.b64encode(f"x-access-token:{self.token}".encode("utf-8")).decode("ascii")
            cmd.extend(["-c", f"http.extraHeader=Authorization: Basic {creds}"])
        cmd.extend(args)

        proc = subprocess.run(
            cmd,
            cwd=str(cwd) if cwd else None,
            env=env,
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            stderr = proc.stderr.strip() or proc.stdout.strip()
            # Never expose token if present
            if self.token:
                stderr = stderr.replace(self.token, "***")
            raise TransportError(f"git {' '.join(args[:2])} failed: {stderr}")
        return proc.stdout

    def send_transfer(
        self,
        manifest: TransferManifest,
        chunks_dir: Path,
        recipient: str = "",
        *,
        note: str = "",
        drafts_only: bool = False,
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
    ) -> TransferManifest:
        repo = self._require_repo()
        prefix = (self.config.git_branch_prefix or "gtransfer").strip("/")
        branch = f"{prefix}/{manifest.transfer_id}"

        manifest.transport = self.name
        manifest.git_repo = repo
        manifest.git_branch = branch
        manifest.recipient = recipient.strip()
        manifest.web_link = build_shareable_web_link(
            self.config.public_web_url, repo, branch, manifest.transfer_id
        )

        total_steps = manifest.total_chunks + 3
        with tempfile.TemporaryDirectory(prefix="gtransfer_git_") as tmp:
            repo_dir = Path(tmp)
            self._run_git(["init"], cwd=repo_dir)
            self._run_git(["config", "user.name", "GTransfer"], cwd=repo_dir)
            self._run_git(["config", "user.email", self.config.gmail_email or "gtransfer@local"], cwd=repo_dir)
            self._run_git(["checkout", "--orphan", branch], cwd=repo_dir)

            tdir = repo_dir / "transfers" / manifest.transfer_id
            cdir = tdir / "chunks"
            cdir.mkdir(parents=True, exist_ok=True)

            (tdir / "manifest.json").write_text(manifest.to_json(), encoding="utf-8")
            readme_lines = [
                f"# GTransfer: `{manifest.original_filename}`",
                "",
                f"- **Transfer ID:** `{manifest.transfer_id}`",
                f"- **Size:** {human_size(manifest.total_size)} ({manifest.total_chunks} chunks)",
                f"- **SHA-256:** `{manifest.file_sha256}`",
                f"- **Encrypted:** {'Yes' if manifest.encrypted else 'No'}",
                f"- **Web Link:** {manifest.web_link}",
                "",
                "## Download via CLI",
                "```bash",
                f"gtransfer receive {manifest.transfer_id} --git-repo \"{repo}\"",
                "```",
            ]
            (repo_dir / "README.md").write_text("\n".join(readme_lines), encoding="utf-8")

            for idx, chunk in enumerate(manifest.chunks):
                shutil.copy2(chunks_dir / chunk.filename, cdir / chunk.filename)
                if progress_cb:
                    progress_cb(
                        idx + 1,
                        total_steps,
                        f"Staged chunk {idx + 1}/{manifest.total_chunks} for Git",
                    )

            self._run_git(["add", "."], cwd=repo_dir)
            if progress_cb:
                progress_cb(manifest.total_chunks + 1, total_steps, "Committing chunks to Git branch")
            self._run_git(
                ["commit", "-m", f"GTransfer {manifest.transfer_id}: {manifest.original_filename}"],
                cwd=repo_dir,
            )

            self._run_git(["remote", "add", "origin", repo], cwd=repo_dir)
            if progress_cb:
                progress_cb(manifest.total_chunks + 2, total_steps, f"Pushing branch {branch}")
            self._run_git(["push", "-u", "origin", branch], cwd=repo_dir, repo_url=repo)

        if progress_cb:
            progress_cb(total_steps, total_steps, f"Pushed Git transfer {manifest.transfer_id}")
        return manifest

    def list_transfers(self, limit: int = 25) -> List[TransferSummary]:
        repo = self._require_repo()
        prefix = (self.config.git_branch_prefix or "gtransfer").strip("/")
        out = self._run_git(
            ["ls-remote", "--heads", repo, f"refs/heads/{prefix}/*"],
            repo_url=repo,
        )
        branches: List[Tuple[str, str]] = []
        for line in out.splitlines():
            parts = line.strip().split()
            if len(parts) == 2 and parts[1].startswith("refs/heads/"):
                branch = parts[1][len("refs/heads/") :]
                tid = branch.split("/", 1)[1] if "/" in branch else branch
                branches.append((branch, tid))

        summaries: List[TransferSummary] = []
        for branch, tid in reversed(branches[-limit:]):
            try:
                m = self.fetch_manifest(tid, branch=branch)
                summaries.append(
                    TransferSummary(
                        transfer_id=m.transfer_id,
                        filename=m.original_filename,
                        total_size=m.total_size,
                        total_chunks=m.total_chunks,
                        encrypted=m.encrypted,
                        compressed=m.compressed,
                        transport=self.name,
                        created_at=m.created_at,
                        sender=m.sender,
                        recipient=m.recipient,
                        web_link=m.web_link,
                        git_repo=m.git_repo or repo,
                        git_branch=m.git_branch or branch,
                    )
                )
            except Exception:
                continue
        return sorted(summaries, key=lambda s: s.created_at, reverse=True)

    def fetch_manifest(self, transfer_id: str, *, branch: Optional[str] = None) -> TransferManifest:
        parsed_repo, parsed_branch, parsed_tid = parse_git_source(transfer_id)
        if parsed_tid:
            repo = parsed_repo
            tid = parsed_tid
            target_branch = branch or parsed_branch or f"{(self.config.git_branch_prefix or 'gtransfer').strip('/')}/{tid}"
        else:
            repo = self._require_repo()
            tid = transfer_id
            prefix = (self.config.git_branch_prefix or "gtransfer").strip("/")
            target_branch = branch or f"{prefix}/{tid}"

        with tempfile.TemporaryDirectory(prefix="gtransfer_manifest_") as tmp:
            repo_dir = Path(tmp)
            self._run_git(["init"], cwd=repo_dir)
            self._run_git(["remote", "add", "origin", repo], cwd=repo_dir)
            self._run_git(["config", "core.sparseCheckout", "true"], cwd=repo_dir)
            sparse_file = repo_dir / ".git" / "info" / "sparse-checkout"
            sparse_file.write_text(f"transfers/{tid}/manifest.json\n", encoding="utf-8")
            self._run_git(["fetch", "--depth", "1", "origin", target_branch], cwd=repo_dir, repo_url=repo)
            self._run_git(["checkout", "FETCH_HEAD"], cwd=repo_dir)
            manifest_path = repo_dir / "transfers" / tid / "manifest.json"
            if not manifest_path.is_file():
                raise FileNotFoundError(f"Manifest not found in Git repo {repo} (branch {target_branch}).")
            m = TransferManifest.from_json(manifest_path.read_text(encoding="utf-8"))
            if not m.git_repo:
                m.git_repo = repo
            if not m.git_branch:
                m.git_branch = target_branch
            return m

    def fetch_chunks(
        self,
        manifest: TransferManifest,
        dest_dir: Path,
        *,
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
    ) -> Path:
        repo = self._require_repo(manifest.git_repo)
        prefix = (self.config.git_branch_prefix or "gtransfer").strip("/")
        branch = manifest.git_branch or f"{prefix}/{manifest.transfer_id}"

        dest_dir = Path(dest_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)
        (dest_dir / "manifest.json").write_text(manifest.to_json(), encoding="utf-8")

        expected_by_name = {c.filename: c for c in manifest.chunks}
        missing = set(expected_by_name.keys())
        for fname, meta in expected_by_name.items():
            p = dest_dir / fname
            if p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest() == meta.sha256:
                missing.discard(fname)

        if not missing:
            if progress_cb:
                progress_cb(manifest.total_chunks, manifest.total_chunks, "All chunks cached")
            return dest_dir

        with tempfile.TemporaryDirectory(prefix="gtransfer_fetch_") as tmp:
            repo_dir = Path(tmp)
            if progress_cb:
                progress_cb(0, manifest.total_chunks, f"Fetching Git branch {branch}")
            self._run_git(
                ["clone", "--depth", "1", "--branch", branch, repo, str(repo_dir)],
                repo_url=repo,
            )
            chunks_src = repo_dir / "transfers" / manifest.transfer_id / "chunks"
            for idx, chunk in enumerate(manifest.chunks):
                if chunk.filename in missing:
                    src_file = chunks_src / chunk.filename
                    if not src_file.is_file():
                        raise FileNotFoundError(f"Missing chunk {chunk.filename} in Git branch {branch}.")
                    shutil.copy2(src_file, dest_dir / chunk.filename)
                if progress_cb:
                    progress_cb(
                        idx + 1,
                        manifest.total_chunks,
                        f"Retrieved chunk {idx + 1}/{manifest.total_chunks} from Git",
                    )
        return dest_dir
