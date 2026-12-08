"""Gmail REST API OAuth 2.0 transport."""

from __future__ import annotations

import base64
import hashlib
from email.message import EmailMessage
from pathlib import Path
from typing import Callable, Dict, List, Optional

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

from gtransfer.chunker import TransferManifest
from gtransfer.config import GTransferConfig
from gtransfer.transports.base import (
    MANIFEST_FILENAME,
    SUBJECT_PREFIX,
    TransferSummary,
    TransferTransport,
    build_chunk_email,
    build_manifest_email,
    make_message_id,
)

GMAIL_SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]


class GmailAPITransport(TransferTransport):
    """Transfer large files via Gmail API (OAuth 2.0 credentials.json / token.json)."""

    name = "gmail_api"

    def __init__(self, config: GTransferConfig) -> None:
        self.config = config

    def get_credentials(self, interactive: bool = False) -> Credentials:
        token_path = self.config.resolved_token_path()
        creds_path = self.config.resolved_credentials_path()

        creds: Optional[Credentials] = None
        if token_path.exists():
            creds = Credentials.from_authorized_user_file(str(token_path), GMAIL_SCOPES)

        if creds and creds.valid:
            return creds

        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
            token_path.write_text(creds.to_json(), encoding="utf-8")
            return creds

        if not interactive:
            raise PermissionError(
                "Gmail OAuth2 token is not authorized yet. Run `gtransfer auth oauth` "
                "or authorize via the Web UI Settings tab."
            )

        if not creds_path.exists():
            raise FileNotFoundError(
                f"Google OAuth credentials.json not found at {creds_path}. "
                "Download Desktop/Web OAuth client JSON from Google Cloud Console."
            )

        flow = InstalledAppFlow.from_client_secrets_file(str(creds_path), GMAIL_SCOPES)
        creds = flow.run_local_server(port=0)
        token_path.parent.mkdir(parents=True, exist_ok=True)
        token_path.write_text(creds.to_json(), encoding="utf-8")
        return creds

    def _service(self, interactive: bool = False):
        creds = self.get_credentials(interactive=interactive)
        return build("gmail", "v1", credentials=creds, cache_discovery=False)

    def get_profile_email(self) -> str:
        svc = self._service(interactive=False)
        profile = svc.users().getProfile(userId="me").execute()
        return profile.get("emailAddress", "")

    @staticmethod
    def _encode_raw_message(msg: EmailMessage) -> str:
        return base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")

    def send_email_message(self, msg: EmailMessage) -> dict:
        """Send a single EmailMessage using Gmail API."""
        svc = self._service(interactive=False)
        body = {"raw": self._encode_raw_message(msg)}
        return svc.users().messages().send(userId="me", body=body).execute()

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
        svc = self._service(interactive=False)
        sender_email = self.config.gmail_email.strip() or self.get_profile_email()
        target_recipient = recipient.strip() or sender_email

        manifest.transport = self.name
        manifest.sender = sender_email
        manifest.recipient = target_recipient

        root_msg_id = make_message_id()
        manifest_msg = build_manifest_email(
            manifest,
            sender=sender_email,
            recipient=target_recipient,
            message_id=root_msg_id,
            note=note,
        )

        total_steps = manifest.total_chunks + 1
        thread_id: Optional[str] = None

        if drafts_only:
            res = (
                svc.users()
                .drafts()
                .create(userId="me", body={"message": {"raw": self._encode_raw_message(manifest_msg)}})
                .execute()
            )
            thread_id = res.get("message", {}).get("threadId")
            if progress_cb:
                progress_cb(1, total_steps, "Saved manifest to Gmail Drafts (API)")
        else:
            res = (
                svc.users()
                .messages()
                .send(userId="me", body={"raw": self._encode_raw_message(manifest_msg)})
                .execute()
            )
            thread_id = res.get("threadId")
            if progress_cb:
                progress_cb(1, total_steps, "Sent manifest via Gmail API")

        for idx, chunk in enumerate(manifest.chunks):
            chunk_bytes = (chunks_dir / chunk.filename).read_bytes()
            cmsg = build_chunk_email(
                manifest,
                chunk,
                chunk_bytes,
                sender=sender_email,
                recipient=target_recipient,
                root_message_id=root_msg_id,
            )
            payload_body: dict = {"raw": self._encode_raw_message(cmsg)}
            if thread_id:
                payload_body["threadId"] = thread_id

            if drafts_only:
                svc.users().drafts().create(userId="me", body={"message": payload_body}).execute()
                label = f"Saved part {idx + 1}/{manifest.total_chunks} to Drafts (API)"
            else:
                svc.users().messages().send(userId="me", body=payload_body).execute()
                label = f"Sent part {idx + 1}/{manifest.total_chunks} via Gmail API"

            if progress_cb:
                progress_cb(idx + 2, total_steps, label)

        return manifest

    def _download_attachment(self, svc, msg_id: str, attachment_id: str) -> bytes:
        att = svc.users().messages().attachments().get(userId="me", messageId=msg_id, id=attachment_id).execute()
        data_b64 = att.get("data", "")
        return base64.urlsafe_b64decode(data_b64)

    def _extract_parts(self, payload: dict) -> List[dict]:
        parts: List[dict] = []
        if payload.get("filename"):
            parts.append(payload)
        for sub in payload.get("parts", []) or []:
            parts.extend(self._extract_parts(sub))
        return parts

    def _read_part_bytes(self, svc, msg_id: str, part: dict) -> Optional[bytes]:
        body = part.get("body", {})
        if "data" in body:
            return base64.urlsafe_b64decode(body["data"])
        if "attachmentId" in body:
            return self._download_attachment(svc, msg_id, body["attachmentId"])
        return None

    def list_transfers(self, limit: int = 25) -> List[TransferSummary]:
        svc = self._service(interactive=False)
        query = f'subject:"{SUBJECT_PREFIX}" subject:"MANIFEST:" include:spam_trash'
        res = svc.users().messages().list(userId="me", q=query, maxResults=limit).execute()
        messages = res.get("messages", []) or []

        summaries: Dict[str, TransferSummary] = {}
        for item in messages:
            msg = svc.users().messages().get(userId="me", id=item["id"], format="full").execute()
            for part in self._extract_parts(msg.get("payload", {})):
                fname = part.get("filename", "")
                if fname == MANIFEST_FILENAME or fname.endswith(".gtransfer.json"):
                    raw = self._read_part_bytes(svc, item["id"], part)
                    if not raw:
                        continue
                    m = TransferManifest.from_json(raw.decode("utf-8"))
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
        return sorted(summaries.values(), key=lambda s: s.created_at, reverse=True)[:limit]

    def fetch_manifest(self, transfer_id: str) -> TransferManifest:
        svc = self._service(interactive=False)
        query = f'subject:"{SUBJECT_PREFIX}{transfer_id}]" subject:"MANIFEST:"'
        res = svc.users().messages().list(userId="me", q=query, maxResults=10).execute()
        for item in res.get("messages", []) or []:
            msg = svc.users().messages().get(userId="me", id=item["id"], format="full").execute()
            for part in self._extract_parts(msg.get("payload", {})):
                fname = part.get("filename", "")
                if fname == MANIFEST_FILENAME or fname.endswith(".gtransfer.json"):
                    raw = self._read_part_bytes(svc, item["id"], part)
                    if raw:
                        m = TransferManifest.from_json(raw.decode("utf-8"))
                        if m.transfer_id == transfer_id:
                            return m
        raise FileNotFoundError(f"Manifest for transfer '{transfer_id}' not found via Gmail API.")

    def fetch_chunks(
        self,
        manifest: TransferManifest,
        dest_dir: Path,
        *,
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
    ) -> Path:
        svc = self._service(interactive=False)
        dest_dir = Path(dest_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)
        (dest_dir / "manifest.json").write_text(manifest.to_json(), encoding="utf-8")

        expected_by_name = {c.filename: c for c in manifest.chunks}
        remaining = set(expected_by_name.keys())
        for fname, meta in expected_by_name.items():
            p = dest_dir / fname
            if p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest() == meta.sha256:
                remaining.discard(fname)

        downloaded = len(expected_by_name) - len(remaining)
        if progress_cb and downloaded:
            progress_cb(downloaded, manifest.total_chunks, f"Resuming ({downloaded} parts cached)")

        if not remaining:
            return dest_dir

        query = f'subject:"{SUBJECT_PREFIX}{manifest.transfer_id}]"'
        page_token: Optional[str] = None
        while remaining:
            res = (
                svc.users()
                .messages()
                .list(userId="me", q=query, maxResults=100, pageToken=page_token)
                .execute()
            )
            for item in res.get("messages", []) or []:
                if not remaining:
                    break
                msg = svc.users().messages().get(userId="me", id=item["id"], format="full").execute()
                for part in self._extract_parts(msg.get("payload", {})):
                    fname = part.get("filename", "")
                    if fname in remaining:
                        raw = self._read_part_bytes(svc, item["id"], part)
                        if raw is not None:
                            (dest_dir / fname).write_bytes(raw)
                            remaining.discard(fname)
                            downloaded += 1
                            if progress_cb:
                                progress_cb(
                                    downloaded,
                                    manifest.total_chunks,
                                    f"Downloaded part {downloaded}/{manifest.total_chunks}",
                                )
            page_token = res.get("nextPageToken")
            if not page_token:
                break

        if remaining:
            raise FileNotFoundError(
                f"Missing {len(remaining)} chunk(s) via Gmail API for {manifest.transfer_id}."
            )
        return dest_dir
