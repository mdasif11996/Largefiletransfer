"""Streaming file chunker, optional gzip + AES-256-GCM encryption, manifest, and reassembly."""

from __future__ import annotations

import base64
import gzip
import hashlib
import io
import json
import os
import secrets
import shutil
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, List, Optional

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from gtransfer.config import DEFAULT_CHUNK_SIZE

PBKDF2_ITERATIONS = 200_000
NONCE_SIZE = 12
SALT_SIZE = 16
IO_BLOCK_SIZE = 1024 * 1024  # 1 MiB streaming buffer


class ChunkerError(Exception):
    """Base error for file chunking and reassembly."""


class IntegrityError(ChunkerError):
    """Raised when SHA-256 verification fails."""


class DecryptionError(ChunkerError):
    """Raised when password is missing or decryption authentication tag fails."""


@dataclass
class ChunkMeta:
    index: int
    filename: str
    raw_size: int
    payload_size: int
    sha256: str


@dataclass
class TransferManifest:
    version: int
    transfer_id: str
    original_filename: str
    total_size: int
    file_sha256: str
    chunk_size: int
    total_chunks: int
    compressed: bool
    encrypted: bool
    salt_b64: Optional[str] = None
    transport: str = "gmail_smtp"
    sender: str = ""
    recipient: str = ""
    web_link: str = ""
    git_repo: str = ""
    git_branch: str = ""
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    chunks: List[ChunkMeta] = field(default_factory=list)

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2)

    @classmethod
    def from_json(cls, raw: str) -> "TransferManifest":
        data = json.loads(raw)
        chunks = [ChunkMeta(**c) for c in data.get("chunks", [])]
        data["chunks"] = chunks
        known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**known)


def sanitize_filename(name: str) -> str:
    """Strip directory traversal components and unsafe characters from a filename."""
    base = Path(name.replace("\\", "/")).name
    if not base or base in {".", ".."}:
        return "downloaded_file.bin"
    return base


def human_size(num_bytes: int) -> str:
    """Format byte counts for human display."""
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024.0 or unit == "TB":
            return f"{int(size)} {unit}" if unit == "B" else f"{size:.2f} {unit}"
        size /= 1024.0
    return f"{num_bytes} B"


def generate_transfer_id() -> str:
    """Generate a compact URL-safe transfer identifier."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    token = secrets.token_hex(4)
    return f"gt_{stamp}_{token}"


def derive_aes_key(password: str, salt: bytes) -> bytes:
    """Derive a 256-bit AES key from password + salt using PBKDF2-HMAC-SHA256."""
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=PBKDF2_ITERATIONS,
    )
    return kdf.derive(password.encode("utf-8"))


def sha256_file(path: Path) -> str:
    """Compute SHA-256 hex digest of a file using streaming reads."""
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            block = f.read(IO_BLOCK_SIZE)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


def _encrypt_bytes(data: bytes, key: bytes, aad: bytes) -> bytes:
    nonce = os.urandom(NONCE_SIZE)
    aesgcm = AESGCM(key)
    ciphertext = aesgcm.encrypt(nonce, data, aad)
    return nonce + ciphertext


def _decrypt_bytes(payload: bytes, key: bytes, aad: bytes) -> bytes:
    if len(payload) < NONCE_SIZE + 16:
        raise DecryptionError("Encrypted chunk payload is truncated or corrupted.")
    nonce = payload[:NONCE_SIZE]
    ciphertext = payload[NONCE_SIZE:]
    aesgcm = AESGCM(key)
    try:
        return aesgcm.decrypt(nonce, ciphertext, aad)
    except InvalidTag as exc:
        raise DecryptionError("Decryption failed: wrong password or corrupted chunk.") from exc


def split_file(
    source_path: Path,
    output_dir: Path,
    *,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    compress: bool = False,
    password: Optional[str] = None,
    transfer_id: Optional[str] = None,
    progress_cb: Optional[Callable[[int, int], None]] = None,
) -> TransferManifest:
    """Split a file into verified (and optionally compressed/encrypted) chunks on disk."""
    source_path = Path(source_path)
    if not source_path.is_file():
        raise FileNotFoundError(f"Source file not found: {source_path}")
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive.")

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    tid = transfer_id or generate_transfer_id()
    total_size = source_path.stat().st_size
    encrypted = bool(password)
    salt = os.urandom(SALT_SIZE) if encrypted else b""
    key = derive_aes_key(password, salt) if password else b""

    file_hasher = hashlib.sha256()
    chunks_meta: List[ChunkMeta] = []
    bytes_read = 0

    with source_path.open("rb") as src:
        index = 0
        while True:
            # Read up to chunk_size in IO_BLOCK_SIZE increments
            buf = bytearray()
            remaining = chunk_size
            while remaining > 0:
                piece = src.read(min(IO_BLOCK_SIZE, remaining))
                if not piece:
                    break
                buf.extend(piece)
                file_hasher.update(piece)
                remaining -= len(piece)

            raw_chunk = bytes(buf)
            if not raw_chunk and index > 0:
                break

            raw_size = len(raw_chunk)
            bytes_read += raw_size

            payload = gzip.compress(raw_chunk, compresslevel=6) if compress else raw_chunk
            if encrypted:
                aad = f"{tid}:{index}".encode("utf-8")
                payload = _encrypt_bytes(payload, key, aad)

            chunk_sha = hashlib.sha256(payload).hexdigest()
            chunk_filename = f"{tid}.part{index:04d}.bin"
            chunk_path = output_dir / chunk_filename
            chunk_path.write_bytes(payload)

            chunks_meta.append(
                ChunkMeta(
                    index=index,
                    filename=chunk_filename,
                    raw_size=raw_size,
                    payload_size=len(payload),
                    sha256=chunk_sha,
                )
            )
            index += 1

            if progress_cb:
                progress_cb(bytes_read, total_size)

            if raw_size == 0:
                # 0-byte file produces 1 empty chunk cleanly
                break

    manifest = TransferManifest(
        version=1,
        transfer_id=tid,
        original_filename=sanitize_filename(source_path.name),
        total_size=total_size,
        file_sha256=file_hasher.hexdigest(),
        chunk_size=chunk_size,
        total_chunks=len(chunks_meta),
        compressed=compress,
        encrypted=encrypted,
        salt_b64=base64.b64encode(salt).decode("ascii") if encrypted else None,
        chunks=chunks_meta,
    )
    (output_dir / "manifest.json").write_text(manifest.to_json(), encoding="utf-8")
    return manifest


def reassemble_file(
    manifest: TransferManifest,
    chunks_dir: Path,
    dest_path: Path,
    *,
    password: Optional[str] = None,
    progress_cb: Optional[Callable[[int, int], None]] = None,
) -> Path:
    """Verify, decrypt/decompress, and reassemble chunks into dest_path atomically."""
    chunks_dir = Path(chunks_dir)
    dest_path = Path(dest_path)
    dest_path.parent.mkdir(parents=True, exist_ok=True)

    key = b""
    if manifest.encrypted:
        if not password:
            raise DecryptionError("This transfer is password-encrypted. Provide a password to decrypt.")
        if not manifest.salt_b64:
            raise DecryptionError("Manifest is missing encryption salt.")
        salt = base64.b64decode(manifest.salt_b64)
        key = derive_aes_key(password, salt)

    ordered_chunks = sorted(manifest.chunks, key=lambda c: c.index)
    if len(ordered_chunks) != manifest.total_chunks:
        raise ChunkerError(
            f"Manifest chunk count mismatch: expected {manifest.total_chunks}, found {len(ordered_chunks)}"
        )

    tmp_path = dest_path.with_name(f".{dest_path.name}.{manifest.transfer_id}.part")
    file_hasher = hashlib.sha256()
    written_bytes = 0

    try:
        with tmp_path.open("wb") as out:
            for meta in ordered_chunks:
                chunk_path = chunks_dir / meta.filename
                if not chunk_path.is_file():
                    raise ChunkerError(f"Missing chunk {meta.index}: {meta.filename}")

                payload = chunk_path.read_bytes()
                actual_sha = hashlib.sha256(payload).hexdigest()
                if actual_sha != meta.sha256:
                    raise IntegrityError(
                        f"Chunk {meta.index} ({meta.filename}) SHA-256 mismatch: "
                        f"expected {meta.sha256}, got {actual_sha}"
                    )

                data = payload
                if manifest.encrypted:
                    aad = f"{manifest.transfer_id}:{meta.index}".encode("utf-8")
                    data = _decrypt_bytes(data, key, aad)

                if manifest.compressed:
                    try:
                        data = gzip.decompress(data)
                    except (OSError, EOFError) as exc:
                        raise ChunkerError(f"Failed to decompress chunk {meta.index}: {exc}") from exc

                out.write(data)
                file_hasher.update(data)
                written_bytes += len(data)
                if progress_cb:
                    progress_cb(written_bytes, manifest.total_size)

        final_sha = file_hasher.hexdigest()
        if final_sha != manifest.file_sha256:
            raise IntegrityError(
                f"Reassembled file SHA-256 mismatch: expected {manifest.file_sha256}, got {final_sha}"
            )

        if dest_path.exists():
            dest_path.unlink()
        shutil.move(str(tmp_path), str(dest_path))
        return dest_path
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
