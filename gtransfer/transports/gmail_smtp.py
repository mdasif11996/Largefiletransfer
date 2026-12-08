"""Gmail SMTP + IMAP transport using Google App Password."""

from __future__ import annotations

import hashlib
import imaplib
import smtplib
import ssl
import time
from email.message import EmailMessage
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence

from gtransfer.chunker import TransferManifest
from gtransfer.config import GTransferConfig
from gtransfer.transports.base import (
    HEADER_ID,
    SUBJECT_PREFIX,
    TransferSummary,
    TransferTransport,
    build_chunk_email,
    build_manifest_email,
    extract_chunk_from_email,
    extract_manifest_from_email,
    make_message_id,
)


class GmailSMTPTransport(TransferTransport):
    """Transfer large files via Gmail SMTP (send) + IMAP (receive / drafts)."""

    name = "gmail_smtp"

    def __init__(self, config: GTransferConfig) -> None:
        self.config = config

    def _require_credentials(self) -> tuple[str, str]:
        email_addr = self.config.gmail_email.strip()
        app_pw = self.config.gmail_app_password.strip()
        if not email_addr or not app_pw:
            raise ValueError(
                "Gmail email and App Password are required for SMTP/IMAP transport. "
                "Configure them in Settings or via GTRANSFER_EMAIL / GTRANSFER_APP_PASSWORD."
            )
        return email_addr, app_pw

    def _connect_smtp(self) -> smtplib.SMTP:
        email_addr, app_pw = self._require_credentials()
        ctx = ssl.create_default_context()
        if self.config.smtp_port == 465:
            server: smtplib.SMTP = smtplib.SMTP_SSL(
                self.config.smtp_host, self.config.smtp_port, context=ctx, timeout=120
            )
        else:
            server = smtplib.SMTP(self.config.smtp_host, self.config.smtp_port, timeout=120)
            server.starttls(context=ctx)
        server.login(email_addr, app_pw)
        return server

    def _connect_imap(self) -> imaplib.IMAP4_SSL:
        email_addr, app_pw = self._require_credentials()
        ctx = ssl.create_default_context()
        mail = imaplib.IMAP4_SSL(self.config.imap_host, self.config.imap_port, ssl_context=ctx)
        mail.login(email_addr, app_pw)
        return mail

    def send_email_message(self, msg: EmailMessage) -> None:
        """Send a single EmailMessage via SMTP."""
        with self._connect_smtp() as smtp:
            smtp.send_message(msg)

    def _append_draft(self, imap: imaplib.IMAP4_SSL, msg: EmailMessage) -> None:
        """Save message directly to Gmail Drafts via IMAP APPEND."""
        for folder in ('"[Gmail]/Drafts"', "Drafts", '"[Google Mail]/Drafts"'):
            typ, _ = imap.append(folder, "\\Draft", imaplib.Time2Internaldate(time.time()), msg.as_bytes())
            if typ == "OK":
                return
        raise RuntimeError("Could not locate Gmail Drafts folder on IMAP server.")

    def _candidate_mailboxes(self, imap: imaplib.IMAP4_SSL) -> List[str]:
        candidates = [
            '"[Gmail]/All Mail"',
            '"[Google Mail]/All Mail"',
            "INBOX",
            '"[Gmail]/Sent Mail"',
            '"[Gmail]/Drafts"',
        ]
        available: List[str] = []
        for box in candidates:
            typ, _ = imap.select(box, readonly=True)
            if typ == "OK":
                available.append(box)
                if "All Mail" in box:
                    # All Mail already contains Inbox, Sent, and Drafts in Gmail
                    return [box]
        return available or ["INBOX"]

    def send_transfer(
        self,
        manifest: TransferManifest,
        chunks_dir: Path,
        recipient: str,
        *,
        note: str = "",
        drafts_only: bool = False,
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
    ) -> TransferManifest:
        email_addr, _ = self._require_credentials()
        target_recipient = recipient.strip() or email_addr
        manifest.transport = self.name
        manifest.sender = email_addr
        manifest.recipient = target_recipient

        root_msg_id = make_message_id()
        manifest_msg = build_manifest_email(
            manifest,
            sender=email_addr,
            recipient=target_recipient,
            message_id=root_msg_id,
            note=note,
        )

        total_steps = manifest.total_chunks + 1
        if drafts_only:
            with self._connect_imap() as imap:
                self._append_draft(imap, manifest_msg)
                if progress_cb:
                    progress_cb(1, total_steps, "Saved manifest to Gmail Drafts")
                for idx, chunk in enumerate(manifest.chunks):
                    chunk_bytes = (chunks_dir / chunk.filename).read_bytes()
                    cmsg = build_chunk_email(
                        manifest,
                        chunk,
                        chunk_bytes,
                        sender=email_addr,
                        recipient=target_recipient,
                        root_message_id=root_msg_id,
                    )
                    self._append_draft(imap, cmsg)
                    if progress_cb:
                        progress_cb(
                            idx + 2,
                            total_steps,
                            f"Saved part {idx + 1}/{manifest.total_chunks} to Drafts",
                        )
        else:
            with self._connect_smtp() as smtp:
                smtp.send_message(manifest_msg)
                if progress_cb:
                    progress_cb(1, total_steps, "Sent manifest email")
                for idx, chunk in enumerate(manifest.chunks):
                    chunk_bytes = (chunks_dir / chunk.filename).read_bytes()
                    cmsg = build_chunk_email(
                        manifest,
                        chunk,
                        chunk_bytes,
                        sender=email_addr,
                        recipient=target_recipient,
                        root_message_id=root_msg_id,
                    )
                    smtp.send_message(cmsg)
                    if progress_cb:
                        progress_cb(
                            idx + 2,
                            total_steps,
                            f"Sent part {idx + 1}/{manifest.total_chunks}",
                        )
        return manifest

    def _search_uids(self, imap: imaplib.IMAP4_SSL, criteria: Sequence[str]) -> List[bytes]:
        typ, data = imap.uid("search", None, *criteria)
        if typ != "OK" or not data or not data[0]:
            return []
        return data[0].split()

    def list_transfers(self, limit: int = 25) -> List[TransferSummary]:
        summaries: Dict[str, TransferSummary] = {}
        with self._connect_imap() as imap:
            for box in self._candidate_mailboxes(imap):
                imap.select(box, readonly=True)
                uids = self._search_uids(imap, ["SUBJECT", f'"{SUBJECT_PREFIX}"', "SUBJECT", '"MANIFEST:"'])
                for uid in reversed(uids[-limit * 2 :]):
                    typ, msg_data = imap.uid("fetch", uid, "(RFC822)")
                    if typ != "OK" or not msg_data:
                        continue
                    for item in msg_data:
                        if isinstance(item, tuple) and len(item) >= 2:
                            m = extract_manifest_from_email(item[1])
                            if m and m.transfer_id not in summaries:
                                summaries[m.transfer_id] = TransferSummary(
                                    transfer_id=m.transfer_id,
                                    filename=m.original_filename,
                                    total_size=m.total_size,
                                    total_chunks=m.total_chunks,
                                    encrypted=m.encrypted,
                                    compressed=m.compressed,
                                    transport=m.transport or self.name,
                                    created_at=m.created_at,
                                    sender=m.sender,
                                    recipient=m.recipient,
                                    web_link=m.web_link,
                                    git_repo=m.git_repo,
                                    git_branch=m.git_branch,
                                )
                    if len(summaries) >= limit:
                        break
        return sorted(summaries.values(), key=lambda s: s.created_at, reverse=True)[:limit]

    def fetch_manifest(self, transfer_id: str) -> TransferManifest:
        with self._connect_imap() as imap:
            for box in self._candidate_mailboxes(imap):
                imap.select(box, readonly=True)
                uids = self._search_uids(imap, ["HEADER", HEADER_ID, f'"{transfer_id}"'])
                if not uids:
                    uids = self._search_uids(imap, ["SUBJECT", f'"{SUBJECT_PREFIX}{transfer_id}]"'])
                for uid in uids:
                    typ, msg_data = imap.uid("fetch", uid, "(RFC822)")
                    if typ != "OK" or not msg_data:
                        continue
                    for item in msg_data:
                        if isinstance(item, tuple) and len(item) >= 2:
                            m = extract_manifest_from_email(item[1])
                            if m and m.transfer_id == transfer_id:
                                return m
        raise FileNotFoundError(f"Manifest for transfer '{transfer_id}' not found in Gmail IMAP.")

    def fetch_chunks(
        self,
        manifest: TransferManifest,
        dest_dir: Path,
        *,
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
    ) -> Path:
        dest_dir = Path(dest_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)
        (dest_dir / "manifest.json").write_text(manifest.to_json(), encoding="utf-8")

        expected_by_name = {c.filename: c for c in manifest.chunks}
        remaining = set(expected_by_name.keys())

        # Skip chunks already present and verified (resume support)
        for fname, meta in expected_by_name.items():
            p = dest_dir / fname
            if p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest() == meta.sha256:
                remaining.discard(fname)

        downloaded = len(expected_by_name) - len(remaining)
        if progress_cb and downloaded:
            progress_cb(downloaded, manifest.total_chunks, f"Resuming ({downloaded} parts cached)")

        if not remaining:
            return dest_dir

        with self._connect_imap() as imap:
            for box in self._candidate_mailboxes(imap):
                if not remaining:
                    break
                imap.select(box, readonly=True)
                uids = self._search_uids(imap, ["HEADER", HEADER_ID, f'"{manifest.transfer_id}"'])
                if not uids:
                    uids = self._search_uids(
                        imap, ["SUBJECT", f'"{SUBJECT_PREFIX}{manifest.transfer_id}]"']
                    )
                for uid in uids:
                    if not remaining:
                        break
                    typ, msg_data = imap.uid("fetch", uid, "(RFC822)")
                    if typ != "OK" or not msg_data:
                        continue
                    for item in msg_data:
                        if isinstance(item, tuple) and len(item) >= 2:
                            parsed = extract_chunk_from_email(item[1], expected_filenames=remaining)
                            if parsed:
                                _, fname, payload = parsed
                                (dest_dir / fname).write_bytes(payload)
                                remaining.discard(fname)
                                downloaded += 1
                                if progress_cb:
                                    progress_cb(
                                        downloaded,
                                        manifest.total_chunks,
                                        f"Downloaded part {downloaded}/{manifest.total_chunks}",
                                    )

        if remaining:
            raise FileNotFoundError(
                f"Missing {len(remaining)} chunk(s) in Gmail for transfer {manifest.transfer_id}: "
                + ", ".join(sorted(remaining)[:5])
            )
        return dest_dir
