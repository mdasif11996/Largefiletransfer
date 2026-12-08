"""Shared MIME builders, parsers, and transport interface for GTransfer."""

from __future__ import annotations

import email
import html
import json
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formatdate
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from gtransfer.chunker import ChunkMeta, TransferManifest, human_size

SUBJECT_PREFIX = "[GTransfer:"
HEADER_ID = "X-GTransfer-ID"
HEADER_TYPE = "X-GTransfer-Type"
HEADER_INDEX = "X-GTransfer-Index"
MANIFEST_FILENAME = "manifest.gtransfer.json"


class TransportError(Exception):
    """Raised when a transport operation fails."""


@dataclass
class TransferSummary:
    transfer_id: str
    filename: str
    total_size: int
    total_chunks: int
    encrypted: bool
    compressed: bool
    transport: str
    created_at: str
    sender: str = ""
    recipient: str = ""
    web_link: str = ""
    git_repo: str = ""
    git_branch: str = ""


def make_message_id(domain: str = "gtransfer.local") -> str:
    return f"<{uuid.uuid4().hex}@{domain}>"


def build_manifest_subject(manifest: TransferManifest) -> str:
    return (
        f"[GTransfer:{manifest.transfer_id}] MANIFEST: "
        f"{manifest.original_filename} ({human_size(manifest.total_size)}, {manifest.total_chunks} parts)"
    )


def build_chunk_subject(manifest: TransferManifest, chunk: ChunkMeta) -> str:
    return (
        f"[GTransfer:{manifest.transfer_id}] PART {chunk.index + 1}/{manifest.total_chunks}: "
        f"{manifest.original_filename}"
    )


def build_web_link_html(manifest: TransferManifest) -> str:
    """Build a clean HTML email body with transfer metadata, CLI command, and clickable links."""
    fname = html.escape(manifest.original_filename)
    tid = html.escape(manifest.transfer_id)
    size_str = html.escape(human_size(manifest.total_size))
    sha = html.escape(manifest.file_sha256)

    link_block = ""
    if manifest.web_link:
        safe_url = html.escape(manifest.web_link, quote=True)
        link_block += (
            f'<p style="margin:16px 0;">'
            f'<a href="{safe_url}" style="display:inline-block;padding:12px 22px;'
            f'background:#2563eb;color:#ffffff;text-decoration:none;border-radius:8px;font-weight:600;">'
            f'Open Transfer Web Link</a></p>'
            f'<p style="font-size:12px;color:#64748b;word-break:break-all;">Web Link: '
            f'<a href="{safe_url}">{safe_url}</a></p>'
        )
    if manifest.git_repo:
        safe_git = html.escape(manifest.git_repo, quote=True)
        safe_branch = html.escape(manifest.git_branch or "")
        link_block += (
            f'<p style="font-size:13px;color:#334155;">'
            f'<strong>Git Repository:</strong> <code>{safe_git}</code> '
            f'(branch <code>{safe_branch}</code>)</p>'
        )

    enc_badge = "AES-256-GCM Encrypted" if manifest.encrypted else "Unencrypted"
    return f"""<!DOCTYPE html>
<html>
<body style="font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:#f8fafc;padding:24px;color:#0f172a;">
  <div style="max-width:600px;margin:0 auto;background:#ffffff;border:1px solid #e2e8f0;border-radius:12px;padding:24px;">
    <h2 style="margin:0 0 8px 0;color:#0f172a;">GTransfer Large File Delivery</h2>
    <p style="margin:0 0 16px 0;color:#475569;">A large file has been packaged and sent to you via GTransfer.</p>
    <table style="width:100%;border-collapse:collapse;font-size:14px;margin-bottom:16px;">
      <tr><td style="padding:6px 0;color:#64748b;">File</td><td style="padding:6px 0;font-weight:600;">{fname}</td></tr>
      <tr><td style="padding:6px 0;color:#64748b;">Size</td><td style="padding:6px 0;">{size_str} ({manifest.total_chunks} parts)</td></tr>
      <tr><td style="padding:6px 0;color:#64748b;">Transfer ID</td><td style="padding:6px 0;"><code>{tid}</code></td></tr>
      <tr><td style="padding:6px 0;color:#64748b;">Security</td><td style="padding:6px 0;">{enc_badge}</td></tr>
      <tr><td style="padding:6px 0;color:#64748b;">SHA-256</td><td style="padding:6px 0;font-family:monospace;font-size:12px;word-break:break-all;">{sha}</td></tr>
    </table>
    {link_block}
    <div style="background:#f1f5f9;border-radius:8px;padding:12px;font-size:13px;">
      <strong>Download via CLI:</strong><br/>
      <code>gtransfer receive {tid}</code>
    </div>
  </div>
</body>
</html>"""


def build_manifest_email(
    manifest: TransferManifest,
    sender: str,
    recipient: str,
    *,
    message_id: Optional[str] = None,
    note: str = "",
) -> EmailMessage:
    """Create the manifest email message with JSON attachment and web link."""
    msg = EmailMessage()
    msg["Subject"] = build_manifest_subject(manifest)
    msg["From"] = sender
    msg["To"] = recipient
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = message_id or make_message_id()
    msg[HEADER_ID] = manifest.transfer_id
    msg[HEADER_TYPE] = "MANIFEST"
    msg[HEADER_INDEX] = "manifest"

    plain_lines = [
        "GTransfer Large File Delivery",
        f"File: {manifest.original_filename}",
        f"Size: {human_size(manifest.total_size)} ({manifest.total_chunks} parts)",
        f"Transfer ID: {manifest.transfer_id}",
        f"Encrypted: {'Yes (password required)' if manifest.encrypted else 'No'}",
        f"SHA-256: {manifest.file_sha256}",
    ]
    if manifest.web_link:
        plain_lines.append(f"Web Link: {manifest.web_link}")
    if manifest.git_repo:
        plain_lines.append(f"Git Repo: {manifest.git_repo} (branch: {manifest.git_branch})")
    if note:
        plain_lines.extend(["", f"Message: {note}"])
    plain_lines.extend(["", f"CLI Receive: gtransfer receive {manifest.transfer_id}"])

    msg.set_content("\n".join(plain_lines))
    msg.add_alternative(build_web_link_html(manifest), subtype="html")
    msg.add_attachment(
        manifest.to_json().encode("utf-8"),
        maintype="application",
        subtype="json",
        filename=MANIFEST_FILENAME,
    )
    return msg


def build_chunk_email(
    manifest: TransferManifest,
    chunk: ChunkMeta,
    chunk_bytes: bytes,
    sender: str,
    recipient: str,
    *,
    root_message_id: Optional[str] = None,
) -> EmailMessage:
    """Create a chunk email message threaded under root_message_id."""
    msg = EmailMessage()
    msg["Subject"] = build_chunk_subject(manifest, chunk)
    msg["From"] = sender
    msg["To"] = recipient
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_message_id()
    if root_message_id:
        msg["In-Reply-To"] = root_message_id
        msg["References"] = root_message_id
    msg[HEADER_ID] = manifest.transfer_id
    msg[HEADER_TYPE] = "CHUNK"
    msg[HEADER_INDEX] = str(chunk.index)

    msg.set_content(
        f"GTransfer chunk {chunk.index + 1}/{manifest.total_chunks} for {manifest.original_filename}\n"
        f"Transfer ID: {manifest.transfer_id}\n"
        f"Chunk SHA-256: {chunk.sha256}\n"
    )
    msg.add_attachment(
        chunk_bytes,
        maintype="application",
        subtype="octet-stream",
        filename=chunk.filename,
    )
    return msg


def extract_manifest_from_email(raw_bytes: bytes) -> Optional[TransferManifest]:
    """Parse an RFC822 message and return TransferManifest if it is a manifest message."""
    msg = email.message_from_bytes(raw_bytes)
    for part in msg.walk():
        filename = part.get_filename()
        if filename == MANIFEST_FILENAME or (filename and filename.endswith(".gtransfer.json")):
            payload = part.get_payload(decode=True)
            if payload:
                return TransferManifest.from_json(payload.decode("utf-8"))
    return None


def extract_chunk_from_email(
    raw_bytes: bytes,
    expected_filenames: Optional[set[str]] = None,
) -> Optional[Tuple[int, str, bytes]]:
    """Parse an RFC822 message and return (chunk_index, filename, bytes) if it holds a chunk."""
    msg = email.message_from_bytes(raw_bytes)
    idx_header = msg.get(HEADER_INDEX)
    for part in msg.walk():
        filename = part.get_filename()
        if not filename:
            continue
        if expected_filenames and filename not in expected_filenames:
            continue
        if ".part" in filename and filename.endswith(".bin"):
            payload = part.get_payload(decode=True)
            if payload is None:
                continue
            if idx_header is not None and idx_header.isdigit():
                idx = int(idx_header)
            else:
                # Fallback parse from "<id>.part0001.bin"
                try:
                    part_str = filename.rsplit(".part", 1)[1].split(".", 1)[0]
                    idx = int(part_str)
                except (IndexError, ValueError):
                    idx = 0
            return idx, filename, payload
    return None


class TransferTransport(ABC):
    """Abstract interface implemented by SMTP/IMAP, Gmail API, and Git transports."""

    name: str = "base"

    @abstractmethod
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
        """Upload/send manifest and all chunks, returning updated manifest."""

    @abstractmethod
    def list_transfers(self, limit: int = 25) -> List[TransferSummary]:
        """List available transfers discovered on this transport."""

    @abstractmethod
    def fetch_manifest(self, transfer_id: str) -> TransferManifest:
        """Fetch TransferManifest for a specific transfer_id."""

    @abstractmethod
    def fetch_chunks(
        self,
        manifest: TransferManifest,
        dest_dir: Path,
        *,
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
    ) -> Path:
        """Download missing chunks into dest_dir (skipping already-verified chunks)."""
