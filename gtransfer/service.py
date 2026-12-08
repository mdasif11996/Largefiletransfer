"""High-level TransferService coordinating chunking, transports, Git web links, and Gmail alerts."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Callable, List, Optional

from gtransfer.chunker import (
    TransferManifest,
    reassemble_file,
    sanitize_filename,
    split_file,
)
from gtransfer.config import DEFAULT_CHUNK_SIZE, GTransferConfig
from gtransfer.transports.base import TransferSummary, TransferTransport, build_manifest_email
from gtransfer.transports.git_transport import GitTransport, build_shareable_web_link, parse_git_source
from gtransfer.transports.gmail_api import GmailAPITransport
from gtransfer.transports.gmail_smtp import GmailSMTPTransport

ProgressCallback = Callable[[str, int, int, str], None]


class TransferService:
    """Orchestrates sending, listing, and receiving large files across Gmail & Git."""

    def __init__(self, config: GTransferConfig) -> None:
        self.config = config

    def get_transport(
        self,
        mode: str,
        *,
        git_repo: Optional[str] = None,
        git_token: Optional[str] = None,
    ) -> TransferTransport:
        normalized = mode.strip().lower()
        if normalized in {"smtp", "gmail_smtp", "imap"}:
            return GmailSMTPTransport(self.config)
        if normalized in {"api", "gmail_api", "oauth", "oauth2"}:
            return GmailAPITransport(self.config)
        if normalized == "git":
            return GitTransport(self.config, repo_url=git_repo, token=git_token)
        raise ValueError(f"Unsupported transport mode: {mode}")

    def send_file(
        self,
        source_path: Path,
        *,
        mode: str = "gmail_smtp",
        recipient: str = "",
        password: Optional[str] = None,
        compress: bool = False,
        chunk_size: Optional[int] = None,
        note: str = "",
        drafts_only: bool = False,
        git_repo: Optional[str] = None,
        git_token: Optional[str] = None,
        notify_gmail_via: Optional[str] = None,
        public_web_url: Optional[str] = None,
        keep_staging: bool = False,
        progress_cb: Optional[ProgressCallback] = None,
    ) -> TransferManifest:
        """Split a file and transfer it via Gmail SMTP/API or Git (with optional Gmail notification)."""
        effective_chunk = chunk_size or self.config.default_chunk_size or DEFAULT_CHUNK_SIZE
        work_root = self.config.resolved_work_dir() / "outgoing"
        work_root.mkdir(parents=True, exist_ok=True)

        # Stage chunks in a dedicated directory
        staging_dir = work_root / f"stage_{Path(source_path).stem}"
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)
        staging_dir.mkdir(parents=True, exist_ok=True)

        try:
            def _chunk_prog(done: int, total: int) -> None:
                if progress_cb:
                    progress_cb("chunking", done, max(total, 1), "Splitting & hashing file")

            manifest = split_file(
                Path(source_path),
                staging_dir,
                chunk_size=effective_chunk,
                compress=compress,
                password=password,
                progress_cb=_chunk_prog,
            )

            web_base = (public_web_url or self.config.public_web_url).strip().rstrip("/")
            if web_base and mode != "git":
                manifest.web_link = f"{web_base}/?transfer={manifest.transfer_id}"

            transport = self.get_transport(mode, git_repo=git_repo, git_token=git_token)
            if mode == "git" and web_base:
                # Ensure git_transport uses any per-request public_web_url
                original_pub = self.config.public_web_url
                self.config.public_web_url = web_base
                try:
                    manifest = self._run_send(
                        transport, manifest, staging_dir, recipient, note, drafts_only, progress_cb
                    )
                finally:
                    self.config.public_web_url = original_pub
            else:
                manifest = self._run_send(
                    transport, manifest, staging_dir, recipient, note, drafts_only, progress_cb
                )

            # In Git mode, optionally send a Gmail notification containing the clickable Git Web Link
            if mode == "git" and recipient.strip():
                gmail_mode = notify_gmail_via
                if not gmail_mode:
                    if self.config.gmail_email and self.config.gmail_app_password:
                        gmail_mode = "gmail_smtp"
                    elif self.config.resolved_token_path().exists():
                        gmail_mode = "gmail_api"

                if gmail_mode:
                    if progress_cb:
                        progress_cb("notifying", 0, 1, f"Sending Git Web Link email via {gmail_mode}")
                    gmail_transport = self.get_transport(gmail_mode)
                    sender_addr = self.config.gmail_email.strip()
                    if not sender_addr and isinstance(gmail_transport, GmailAPITransport):
                        sender_addr = gmail_transport.get_profile_email()
                    manifest.sender = sender_addr
                    msg = build_manifest_email(
                        manifest,
                        sender=sender_addr or recipient,
                        recipient=recipient.strip(),
                        note=note,
                    )
                    gmail_transport.send_email_message(msg)  # type: ignore[attr-defined]
                    if progress_cb:
                        progress_cb("notifying", 1, 1, "Sent Git Web Link email via Gmail")

            return manifest
        finally:
            if not keep_staging and staging_dir.exists():
                shutil.rmtree(staging_dir, ignore_errors=True)

    @staticmethod
    def _run_send(
        transport: TransferTransport,
        manifest: TransferManifest,
        staging_dir: Path,
        recipient: str,
        note: str,
        drafts_only: bool,
        progress_cb: Optional[ProgressCallback],
    ) -> TransferManifest:
        def _t_prog(done: int, total: int, msg: str) -> None:
            if progress_cb:
                progress_cb("uploading", done, total, msg)

        return transport.send_transfer(
            manifest,
            staging_dir,
            recipient,
            note=note,
            drafts_only=drafts_only,
            progress_cb=_t_prog,
        )

    def list_transfers(
        self,
        *,
        mode: str = "gmail_smtp",
        limit: int = 25,
        git_repo: Optional[str] = None,
        git_token: Optional[str] = None,
    ) -> List[TransferSummary]:
        transport = self.get_transport(mode, git_repo=git_repo, git_token=git_token)
        return transport.list_transfers(limit=limit)

    def receive_file(
        self,
        transfer_ref: str,
        output_dir: Path,
        *,
        mode: str = "auto",
        password: Optional[str] = None,
        output_filename: Optional[str] = None,
        git_repo: Optional[str] = None,
        git_token: Optional[str] = None,
        keep_cache: bool = False,
        progress_cb: Optional[ProgressCallback] = None,
    ) -> tuple[Path, TransferManifest]:
        """Download, verify, decrypt, and reassemble a transfer from Gmail or Git."""
        parsed_repo, parsed_branch, parsed_tid = parse_git_source(transfer_ref)
        resolved_mode = mode
        resolved_tid = transfer_ref

        if resolved_mode == "auto":
            if parsed_tid or git_repo or parsed_repo.endswith(".git") or parsed_repo.startswith(("http://", "https://")):
                resolved_mode = "git"
            elif self.config.gmail_email and self.config.gmail_app_password:
                resolved_mode = "gmail_smtp"
            elif self.config.resolved_token_path().exists():
                resolved_mode = "gmail_api"
            elif self.config.git_repo_url:
                resolved_mode = "git"
            else:
                raise ValueError("Cannot auto-detect transport. Configure Gmail or Git credentials, or specify --mode.")

        if resolved_mode == "git":
            effective_repo = git_repo or (parsed_repo if parsed_repo != transfer_ref else self.config.git_repo_url)
            resolved_tid = parsed_tid or transfer_ref
            transport: TransferTransport = GitTransport(self.config, repo_url=effective_repo, token=git_token)
            if progress_cb:
                progress_cb("manifest", 0, 1, "Fetching manifest from Git")
            manifest = transport.fetch_manifest(resolved_tid, branch=parsed_branch)  # type: ignore[call-arg]
        else:
            transport = self.get_transport(resolved_mode)
            if progress_cb:
                progress_cb("manifest", 0, 1, f"Fetching manifest via {resolved_mode}")
            manifest = transport.fetch_manifest(resolved_tid)

        if progress_cb:
            progress_cb("manifest", 1, 1, f"Found {manifest.original_filename} ({manifest.total_chunks} parts)")

        cache_dir = self.config.resolved_work_dir() / "incoming" / manifest.transfer_id
        cache_dir.mkdir(parents=True, exist_ok=True)

        def _dl_prog(done: int, total: int, msg: str) -> None:
            if progress_cb:
                progress_cb("downloading", done, max(total, 1), msg)

        transport.fetch_chunks(manifest, cache_dir, progress_cb=_dl_prog)

        safe_name = sanitize_filename(output_filename or manifest.original_filename)
        dest_path = Path(output_dir) / safe_name

        def _asm_prog(done: int, total: int) -> None:
            if progress_cb:
                progress_cb("reassembling", done, max(total, 1), "Verifying & reassembling file")

        final_path = reassemble_file(
            manifest,
            cache_dir,
            dest_path,
            password=password,
            progress_cb=_asm_prog,
        )

        if not keep_cache and cache_dir.exists():
            shutil.rmtree(cache_dir, ignore_errors=True)

        return final_path, manifest
