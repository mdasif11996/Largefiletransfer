"""Unit tests for file chunking, encryption, compression, and integrity verification."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from gtransfer.chunker import (
    DecryptionError,
    IntegrityError,
    TransferManifest,
    reassemble_file,
    sanitize_filename,
    sha256_file,
    split_file,
)


def test_split_and_reassemble_plain(tmp_path: Path) -> None:
    src = tmp_path / "sample.bin"
    payload = os.urandom(250_000)  # ~250 KB across multiple 64 KB chunks
    src.write_bytes(payload)

    chunks_dir = tmp_path / "chunks"
    manifest = split_file(src, chunks_dir, chunk_size=64 * 1024)

    assert manifest.total_chunks == 4
    assert manifest.total_size == len(payload)
    assert manifest.compressed is False
    assert manifest.encrypted is False

    out = tmp_path / "restored.bin"
    reassemble_file(manifest, chunks_dir, out)
    assert out.read_bytes() == payload
    assert sha256_file(out) == manifest.file_sha256


def test_split_and_reassemble_encrypted_and_compressed(tmp_path: Path) -> None:
    src = tmp_path / "report.txt"
    payload = (b"GTransfer-Test-Line-1234567890\n" * 4000)
    src.write_bytes(payload)

    chunks_dir = tmp_path / "enc_chunks"
    manifest = split_file(
        src,
        chunks_dir,
        chunk_size=32 * 1024,
        compress=True,
        password="correct-horse-battery",
    )

    assert manifest.encrypted is True
    assert manifest.compressed is True
    assert manifest.salt_b64 is not None

    # Wrong password must fail cleanly
    with pytest.raises(DecryptionError):
        reassemble_file(manifest, chunks_dir, tmp_path / "bad.txt", password="wrong-password")

    # Missing password must fail cleanly
    with pytest.raises(DecryptionError):
        reassemble_file(manifest, chunks_dir, tmp_path / "nopw.txt")

    # Correct password succeeds
    out = tmp_path / "ok.txt"
    reassemble_file(manifest, chunks_dir, out, password="correct-horse-battery")
    assert out.read_bytes() == payload


def test_corrupted_chunk_raises_integrity_error(tmp_path: Path) -> None:
    src = tmp_path / "data.bin"
    src.write_bytes(os.urandom(100_000))

    chunks_dir = tmp_path / "chunks"
    manifest = split_file(src, chunks_dir, chunk_size=40_000)

    # Corrupt first chunk
    first_chunk = chunks_dir / manifest.chunks[0].filename
    raw = bytearray(first_chunk.read_bytes())
    raw[0] ^= 0xFF
    first_chunk.write_bytes(bytes(raw))

    with pytest.raises(IntegrityError):
        reassemble_file(manifest, chunks_dir, tmp_path / "out.bin")


def test_zero_byte_file(tmp_path: Path) -> None:
    src = tmp_path / "empty.dat"
    src.write_bytes(b"")

    chunks_dir = tmp_path / "chunks"
    manifest = split_file(src, chunks_dir, chunk_size=1024)
    assert manifest.total_chunks == 1
    assert manifest.total_size == 0

    out = tmp_path / "empty_out.dat"
    reassemble_file(manifest, chunks_dir, out)
    assert out.read_bytes() == b""


def test_sanitize_filename() -> None:
    assert sanitize_filename("../../etc/passwd") == "passwd"
    assert sanitize_filename("C:\\Users\\bob\\secret.zip") == "secret.zip"
    assert sanitize_filename("..") == "downloaded_file.bin"
