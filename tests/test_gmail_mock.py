"""Tests for Gmail MIME formatting, threading, SMTP/IMAP and Gmail API transports."""

from __future__ import annotations

import base64
import os
from email.message import EmailMessage
from pathlib import Path
from typing import Dict, List

from gtransfer.chunker import reassemble_file, split_file
from gtransfer.config import GTransferConfig
from gtransfer.transports.base import (
    HEADER_ID,
    build_chunk_email,
    build_manifest_email,
    extract_chunk_from_email,
    extract_manifest_from_email,
)
from gtransfer.transports.gmail_api import GmailAPITransport
from gtransfer.transports.gmail_smtp import GmailSMTPTransport


def test_mime_roundtrip_and_threading(tmp_path: Path) -> None:
    src = tmp_path / "archive.bin"
    payload = os.urandom(90_000)
    src.write_bytes(payload)

    chunks_dir = tmp_path / "chunks"
    manifest = split_file(src, chunks_dir, chunk_size=40_000)
    manifest.web_link = f"https://example.github.io/gt/?transfer={manifest.transfer_id}"

    manifest_msg = build_manifest_email(
        manifest,
        sender="alice@gmail.com",
        recipient="bob@gmail.com",
        message_id="<root@gtransfer.local>",
        note="Please check this file",
    )
    assert manifest_msg[HEADER_ID] == manifest.transfer_id
    parsed_m = extract_manifest_from_email(manifest_msg.as_bytes())
    assert parsed_m is not None
    assert parsed_m.transfer_id == manifest.transfer_id
    assert parsed_m.web_link == manifest.web_link

    expected = {c.filename for c in manifest.chunks}
    recv_dir = tmp_path / "recv"
    recv_dir.mkdir()
    for chunk in manifest.chunks:
        cmsg = build_chunk_email(
            manifest,
            chunk,
            (chunks_dir / chunk.filename).read_bytes(),
            sender="alice@gmail.com",
            recipient="bob@gmail.com",
            root_message_id="<root@gtransfer.local>",
        )
        assert cmsg["In-Reply-To"] == "<root@gtransfer.local>"
        extracted = extract_chunk_from_email(cmsg.as_bytes(), expected_filenames=expected)
        assert extracted is not None
        idx, fname, raw = extracted
        assert idx == chunk.index
        (recv_dir / fname).write_bytes(raw)

    out = tmp_path / "final.bin"
    reassemble_file(parsed_m, recv_dir, out)
    assert out.read_bytes() == payload


class _FakeSMTP:
    def __init__(self, mailbox: List[bytes]) -> None:
        self.mailbox = mailbox

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def send_message(self, msg: EmailMessage) -> None:
        self.mailbox.append(msg.as_bytes())


class _FakeIMAP:
    def __init__(self, mailbox: List[bytes]) -> None:
        self.mailbox = mailbox

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def select(self, box: str, readonly: bool = True):
        return ("OK", [b"1"])

    def uid(self, cmd: str, *args):
        if cmd == "search":
            uids = b" ".join(str(i + 1).encode("ascii") for i in range(len(self.mailbox)))
            return ("OK", [uids])
        if cmd == "fetch":
            uid_int = int(args[0]) - 1
            return ("OK", [(b"1 (RFC822)", self.mailbox[uid_int])])
        return ("NO", [])


def test_gmail_smtp_transport_with_resume(tmp_path: Path, monkeypatch) -> None:
    mailbox: List[bytes] = []
    cfg = GTransferConfig(gmail_email="me@gmail.com", gmail_app_password="abcd efgh ijkl mnop")
    transport = GmailSMTPTransport(cfg)

    monkeypatch.setattr(transport, "_connect_smtp", lambda: _FakeSMTP(mailbox))
    monkeypatch.setattr(transport, "_connect_imap", lambda: _FakeIMAP(mailbox))

    src = tmp_path / "video.bin"
    payload = os.urandom(110_000)
    src.write_bytes(payload)

    chunks_dir = tmp_path / "send_chunks"
    manifest = split_file(src, chunks_dir, chunk_size=40_000)
    transport.send_transfer(manifest, chunks_dir, "friend@gmail.com")

    assert len(mailbox) == manifest.total_chunks + 1

    summaries = transport.list_transfers()
    assert len(summaries) == 1
    assert summaries[0].transfer_id == manifest.transfer_id

    fetched_m = transport.fetch_manifest(manifest.transfer_id)
    assert fetched_m.file_sha256 == manifest.file_sha256

    # Pre-seed chunk 0 to verify resume skips/preserves verified chunks
    recv_dir = tmp_path / "recv_chunks"
    recv_dir.mkdir()
    c0_name = manifest.chunks[0].filename
    (recv_dir / c0_name).write_bytes((chunks_dir / c0_name).read_bytes())

    transport.fetch_chunks(fetched_m, recv_dir)
    out = tmp_path / "out.bin"
    reassemble_file(fetched_m, recv_dir, out)
    assert out.read_bytes() == payload


def test_gmail_api_transport_mocked(tmp_path: Path, monkeypatch) -> None:
    stored_msgs: List[dict] = []

    class _FakeExec:
        def __init__(self, fn):
            self.fn = fn

        def execute(self):
            return self.fn()

    class _FakeMessages:
        def send(self, userId: str, body: dict):
            def _do():
                raw_bytes = base64.urlsafe_b64decode(body["raw"])
                import email as pyemail

                em = pyemail.message_from_bytes(raw_bytes)
                parts = []
                for p in em.walk():
                    fn = p.get_filename()
                    if fn:
                        data = base64.urlsafe_b64encode(p.get_payload(decode=True)).decode("ascii")
                        parts.append({"filename": fn, "body": {"data": data}})
                msg_id = f"msg_{len(stored_msgs) + 1}"
                stored_msgs.append(
                    {
                        "id": msg_id,
                        "threadId": body.get("threadId", "thread_1"),
                        "subject": em["Subject"] or "",
                        "payload": {"parts": parts},
                    }
                )
                return {"id": msg_id, "threadId": "thread_1"}

            return _FakeExec(_do)

        def list(self, userId: str, q: str = "", maxResults: int = 25, pageToken=None):
            def _do():
                if "MANIFEST:" in q:
                    hits = [{"id": m["id"]} for m in stored_msgs if "MANIFEST:" in m["subject"]]
                else:
                    hits = [{"id": m["id"]} for m in stored_msgs]
                return {"messages": hits}

            return _FakeExec(_do)

        def get(self, userId: str, id: str, format: str = "full"):
            def _do():
                for m in stored_msgs:
                    if m["id"] == id:
                        return m
                raise KeyError(id)

            return _FakeExec(_do)

    class _FakeUsers:
        def messages(self):
            return _FakeMessages()

        def getProfile(self, userId: str):
            return _FakeExec(lambda: {"emailAddress": "oauth@gmail.com"})

    class _FakeService:
        def users(self):
            return _FakeUsers()

    cfg = GTransferConfig(gmail_email="oauth@gmail.com")
    transport = GmailAPITransport(cfg)
    monkeypatch.setattr(transport, "_service", lambda interactive=False: _FakeService())

    src = tmp_path / "doc.pdf"
    payload = os.urandom(75_000)
    src.write_bytes(payload)
    chunks_dir = tmp_path / "api_chunks"
    manifest = split_file(src, chunks_dir, chunk_size=30_000)

    transport.send_transfer(manifest, chunks_dir, "dest@gmail.com")
    assert len(stored_msgs) == manifest.total_chunks + 1

    listed = transport.list_transfers()
    assert len(listed) == 1
    assert listed[0].transfer_id == manifest.transfer_id

    fetched_m = transport.fetch_manifest(manifest.transfer_id)
    recv_dir = tmp_path / "api_recv"
    transport.fetch_chunks(fetched_m, recv_dir)
    out = tmp_path / "restored.pdf"
    reassemble_file(fetched_m, recv_dir, out)
    assert out.read_bytes() == payload
