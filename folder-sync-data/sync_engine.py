"""Continuous folder synchronization engine."""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import shutil
import socket
import tempfile
import threading
import time
import zlib
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import BinaryIO, Callable, Optional

from github_target import GitHubTarget, is_url
from resource_tuning import (
    TransferTuning,
    available_memory_bytes,
    logical_cpu_count,
    recommend_transfer_tuning,
)


PARALLEL_COPY_THRESHOLD_BYTES = 64 * 1024 * 1024
CHUNK_RETRY_ATTEMPTS = 3


def _is_unc_path(path: Path) -> bool:
    return os.name == "nt" and str(path).startswith("\\\\")


@dataclass
class SyncConfig:
    source: str
    target: str
    source_server: str = ""
    source_port: str = ""
    target_server: str = ""
    target_port: str = ""
    delete_removed: bool = True
    interval: float = 5.0
    exclusions: tuple[str, ...] = ()
    encryption_enabled: bool = False
    encryption_passphrase: str = ""
    bandwidth_mbps: float = 0.0
    chunk_kb: int = 4096
    worker_count: int = 8
    compression_enabled: bool = True
    log_file: str = "sync_audit.jsonl"
    log_level: str = "INFO"
    max_log_size_mb: int = 5
    backup_count: int = 3
    master_log_path: str = ""
    log_cutoff_mb: int = 5
    log_backup_count: int = 3
    auto_tune: bool = False


@dataclass
class SyncResult:
    source_files: int = 0
    source_folders: int = 0
    target_files: int = 0
    target_folders: int = 0
    copied: int = 0
    deleted: int = 0
    duration_seconds: float = 0.0
    load_type: str = "Full Load"
    status: str = "Running"


class SyncEngine:
    def __init__(self, config: SyncConfig, log: Optional[Callable[[str], None]] = None,
                 result_callback: Optional[Callable[[SyncResult], None]] = None):
        self.config = config
        self.log = log or (lambda message: None)
        self.result_callback = result_callback
        self._stop_event = threading.Event()
        self._has_synced = False
        self._pace_lock = threading.Lock()
        self._pace_started = time.perf_counter()
        self._pace_bytes = 0
        self._previous_source_manifest: dict[str, tuple[int, int, bool]] = {}
        self._setup_logging()

    def _setup_logging(self) -> None:
        try:
            master = self.config.master_log_path.strip()
            if master:
                log_path = Path(master) / self.config.log_file
            else:
                log_path = Path(self.config.log_file)
                if not log_path.is_absolute():
                    if is_url(self.config.target):
                        local_app_data = os.environ.get(
                            "LOCALAPPDATA", str(
                                Path.home() / "AppData" / "Local"))
                        target = (
                            Path(local_app_data) / "FolderSyncTool" / "Logs")
                    else:
                        target = (Path(self.config.target)
                                  if self.config.target else Path.cwd())
                    log_path = target / log_path
            log_path.parent.mkdir(parents=True, exist_ok=True)
            self._audit_log_path = log_path
            self._rotate_audit_log()
            self._write_audit("SERVICE", "Logging started", "", "")
        except Exception as exc:
            self._audit_log_path = None
            self.log(f"ERROR creating audit log: {exc}")

    def _rotate_audit_log(self) -> None:
        path = getattr(self, "_audit_log_path", None)
        if not path or not path.exists():
            return
        cutoff_mb = getattr(self.config, "log_cutoff_mb",
                            self.config.max_log_size_mb)
        max_bytes = max(1, int(cutoff_mb)) * 1024 * 1024
        if path.stat().st_size < max_bytes:
            return

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        archived = path.with_name(f"{path.stem}_{timestamp}{path.suffix}")
        counter = 1
        while archived.exists():
            archived = path.with_name(
                f"{path.stem}_{timestamp}_{counter}{path.suffix}")
            counter += 1
        path.replace(archived)

        backup_limit = getattr(
            self.config, "log_backup_count", self.config.backup_count)
        archives = sorted(path.parent.glob(f"{path.stem}_*{path.suffix}"), reverse=True,
                          key=lambda item: item.stat().st_mtime)
        for old_archive in archives[int(backup_limit):]:
            old_archive.unlink(missing_ok=True)

    def _write_audit(self, action: str, message: str, source_path: str = "", target_path: str = "") -> None:
        timestamp = datetime.now().isoformat(timespec="milliseconds")
        line = json.dumps({
            "timestamp": timestamp,
            "action": action,
            "message": message,
            "source": source_path,
            "target": target_path,
        }, ensure_ascii=False)
        display = f"{timestamp} [{action}] {message}"
        self.log(display)
        path = getattr(self, "_audit_log_path", None)
        if path:
            try:
                self._rotate_audit_log()
                with path.open("a", encoding="utf-8") as handle:
                    handle.write(line + "\n")
            except Exception as exc:
                self.log(f"ERROR writing audit log: {exc}")

    def stop(self) -> None:
        self._stop_event.set()

    def run_once(self) -> SyncResult:
        if not is_url(self.config.target):
            return self._run_local_once(Path(self.config.target))

        started = time.perf_counter()
        github_target = GitHubTarget(self.config.target)
        source = Path(self.config.source)
        if not source.exists():
            raise FileNotFoundError(f"Source path does not exist: {source}")
        if not source.is_dir():
            raise NotADirectoryError(f"Source path is not a folder: {source}")
        source_manifest = self._manifest(source)
        file_sizes = {
            relative_path: metadata[0]
            for relative_path, metadata in source_manifest.items()
            if not metadata[2]
        }
        github_target.validate_file_sizes(file_sizes)
        target = github_target.prepare()
        result = self._run_local_once(
            target, report_result=False,
            source_manifest=source_manifest)
        github_target.publish(file_sizes)
        result.duration_seconds = round(time.perf_counter() - started, 3)
        if self.result_callback:
            self.result_callback(result)
        return result

    def _run_local_once(self, target: Path, report_result: bool = True,
                        source_manifest: Optional[
                            dict[str, tuple[int, int, bool]]] = None) -> SyncResult:
        started = time.perf_counter()
        source = Path(self.config.source)

        if not source.exists():
            raise FileNotFoundError(f"Source path does not exist: {source}")
        if not source.is_dir():
            raise NotADirectoryError(f"Source path is not a folder: {source}")

        target.mkdir(parents=True, exist_ok=True)
        if source_manifest is None:
            source_manifest = self._manifest(source)
        target_manifest = self._manifest(target)
        copied = 0
        deleted = 0

        self._classify_changes(
            source, target, source_manifest, target_manifest)

        copy_jobs: list[tuple[str, Path, Path]] = []
        for relative_path in sorted(source_manifest):
            if self._stop_event.is_set():
                break
            metadata = source_manifest[relative_path]
            if metadata[2]:
                (target / relative_path).mkdir(parents=True, exist_ok=True)
                if relative_path not in self._previous_source_manifest:
                    self._write_audit("FOLDER_CREATE", f"Folder created: {relative_path}", str(
                        source / relative_path), str(target / relative_path))
                continue
            source_file = source / relative_path
            target_file = target / relative_path
            if self._needs_copy(source_file, target_file):
                action = "FILE_CREATE" if relative_path not in self._previous_source_manifest else "FILE_UPDATE"
                target_file.parent.mkdir(parents=True, exist_ok=True)
                copy_jobs.append((relative_path, source_file, target_file))

        copy_errors = []
        if copy_jobs:
            tuning = self._transfer_tuning()
            worker_count = min(tuning.worker_count, len(copy_jobs))
            if self.config.auto_tune:
                available_mb = (
                    "unknown" if tuning.available_memory_bytes is None else
                    str(tuning.available_memory_bytes // (1024 * 1024)))
                self.log(
                    f"AUTO_TUNE cpu={tuning.cpu_count} "
                    f"available_memory_mb={available_mb} "
                    f"workers={tuning.worker_count} "
                    f"chunk_kb={tuning.chunk_kb}")
            with ThreadPoolExecutor(max_workers=worker_count, thread_name_prefix="sync") as executor:
                futures = {
                    executor.submit(
                        self._copy_locked,
                        source_file,
                        target_file,
                        len(copy_jobs) == 1,
                        tuning.worker_count,
                        tuning.chunk_kb,
                    ): (relative_path, source_file, target_file)
                    for relative_path, source_file, target_file in copy_jobs
                }
                for future in as_completed(futures):
                    relative_path, source_file, target_file = futures[future]
                    try:
                        future.result()
                        copied += 1
                        action = "FILE_CREATE" if relative_path not in self._previous_source_manifest else "FILE_UPDATE"
                        self._write_audit(action, f"File synchronized: {relative_path}", str(
                            source_file), str(target_file))
                    except Exception as exc:
                        copy_errors.append((relative_path, exc))
                        self._write_audit("COPY_ERROR", f"Could not copy {relative_path}: {exc}", str(
                            source_file), str(target_file))
        if copy_errors:
            details = "; ".join(
                f"{relative_path}: {error}"
                for relative_path, error in copy_errors[:3])
            raise RuntimeError(
                f"{len(copy_errors)} file(s) failed to sync; target deletions "
                f"were skipped. {details}") from copy_errors[0][1]

        if self.config.delete_removed:
            for relative_path in sorted(target_manifest, reverse=True):
                if relative_path not in source_manifest:
                    target_file = target / relative_path
                    if target_file.is_file() or target_file.is_symlink():
                        self._send_to_recycle_bin(target_file)
                        deleted += 1
                        self._write_audit("FILE_DELETE", f"Target file moved to Recycle Bin: {relative_path}", str(
                            source / relative_path), str(target_file))
                    elif target_file.is_dir():
                        try:
                            if relative_path in self._previous_source_manifest:
                                self._send_to_recycle_bin(target_file)
                                deleted += 1
                                self._write_audit("FOLDER_DELETE", f"Target folder moved to Recycle Bin: {relative_path}", str(
                                    source / relative_path), str(target_file))
                            elif not target_file.exists():
                                continue
                            else:
                                self._send_to_recycle_bin(target_file)
                                deleted += 1
                        except OSError:
                            pass

        post_target_manifest = self._manifest(target)
        self._previous_source_manifest = dict(source_manifest)
        result = SyncResult(
            source_files=sum(not value[2]
                             for value in source_manifest.values()),
            source_folders=sum(value[2] for value in source_manifest.values()),
            target_files=sum(not value[2]
                             for value in post_target_manifest.values()),
            target_folders=sum(value[2]
                               for value in post_target_manifest.values()),
            copied=copied,
            deleted=deleted,
            duration_seconds=round(time.perf_counter() - started, 3),
            load_type="Incremental Load" if self._has_synced else "Full Load",
        )
        self._has_synced = True
        if report_result and self.result_callback:
            self.result_callback(result)
        return result

    def _transfer_tuning(self) -> TransferTuning:
        if self.config.auto_tune:
            return recommend_transfer_tuning(
                logical_cpu_count(),
                available_memory_bytes(),
                self.config.encryption_enabled,
            )
        return TransferTuning(
            worker_count=max(1, min(int(self.config.worker_count), 32)),
            chunk_kb=max(64, int(self.config.chunk_kb)),
            cpu_count=0,
            available_memory_bytes=None,
        )

    def run_forever(self) -> None:
        self._stop_event.clear()
        self.log("Synchronization started")
        while not self._stop_event.is_set():
            try:
                self.run_once()
            except Exception as exc:
                self.log(f"ERROR: {exc}")
                if self.result_callback:
                    self.result_callback(SyncResult(status=f"Error: {exc}",
                                                    load_type="Incremental Load" if self._has_synced else "Full Load"))
            self._stop_event.wait(max(0.5, float(self.config.interval)))
        self.log("Synchronization stopped")

    def _manifest(self, root: Path) -> dict[str, tuple[int, int, bool]]:
        entries: dict[str, tuple[int, int, bool]] = {}
        for current_root, dirnames, filenames in os.walk(root):
            base = Path(current_root)
            kept_dirs = []
            for dirname in dirnames:
                path = base / dirname
                relative = path.relative_to(root).as_posix()
                if not dirname.startswith("~$") and not self._is_excluded(relative):
                    kept_dirs.append(dirname)
                    entries[relative] = (0, 0, True)
            dirnames[:] = kept_dirs
            for filename in filenames:
                if filename.startswith("~$"):
                    continue
                path = base / filename
                relative = path.relative_to(root).as_posix()
                if self._is_excluded(relative):
                    continue
                try:
                    stat = path.stat()
                    entries[relative] = (stat.st_size, stat.st_mtime_ns, False)
                except (FileNotFoundError, PermissionError):
                    pass
        return entries

    def _is_excluded(self, relative_path: str) -> bool:
        normalized = relative_path.replace("\\", "/").strip("/")
        name = normalized.rsplit("/", 1)[-1].lower()
        if name == "sync_audit.jsonl" or name.startswith("sync_audit_") or name.startswith(".sync-"):
            return True
        for pattern in self.config.exclusions:
            candidate = pattern.strip().replace("\\", "/")
            if not candidate:
                continue
            candidate = candidate.strip("/")
            if fnmatch.fnmatch(normalized, candidate) or fnmatch.fnmatch(name, candidate):
                return True
            if "/" not in candidate:
                if any(fnmatch.fnmatch(part, candidate) for part in normalized.split("/")):
                    return True
        return False

    def _needs_copy(self, source: Path, target: Path) -> bool:
        if not target.is_file():
            return True
        try:
            source_stat = source.stat()
            target_stat = target.stat()
            return (source_stat.st_size != target_stat.st_size or
                    abs(source_stat.st_mtime_ns - target_stat.st_mtime_ns) > 1_000_000)
        except (FileNotFoundError, PermissionError):
            return True

    def _pace_transfer(self, byte_count: int) -> None:
        if self.config.bandwidth_mbps <= 0:
            return
        with self._pace_lock:
            self._pace_bytes += byte_count
            max_bytes_per_second = self.config.bandwidth_mbps * 1_000_000 / 8
            elapsed = time.perf_counter() - self._pace_started
            expected = self._pace_bytes / max_bytes_per_second
            delay = expected - elapsed
            if delay > 0:
                time.sleep(delay)

    def _aesgcm(self, passphrase: str):
        try:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        except ImportError as exc:
            raise RuntimeError(
                "Encryption dependency is missing. Install cryptography or disable encryption.") from exc
        key = hashlib.sha256(passphrase.encode("utf-8")).digest()
        return AESGCM(key)

    def _encrypt_file(self, source: Path, encrypted_temp: str,
                      chunk_kb: Optional[int] = None) -> None:
        if not self.config.encryption_passphrase:
            raise ValueError("Encryption passphrase is required")
        aesgcm = self._aesgcm(self.config.encryption_passphrase)
        selected_chunk_kb = (
            self.config.chunk_kb if chunk_kb is None else chunk_kb)
        chunk_size = max(64, int(selected_chunk_kb)) * 1024
        nonce_prefix = os.urandom(8)
        counter = 0
        with source.open("rb") as source_handle, open(encrypted_temp, "wb") as encrypted_handle:
            encrypted_handle.write(b"FSYNC2\n")
            while True:
                chunk = source_handle.read(chunk_size)
                if not chunk:
                    break
                if self._stop_event.is_set():
                    raise InterruptedError("Synchronization stopped")
                if self.config.compression_enabled:
                    chunk = zlib.compress(chunk, level=1)
                    flag = b"Z"
                else:
                    flag = b"R"
                nonce = nonce_prefix + counter.to_bytes(4, "big")
                ciphertext = aesgcm.encrypt(nonce, chunk, None)
                payload = flag + nonce + ciphertext
                encrypted_handle.write(
                    len(payload).to_bytes(4, "big") + payload)
                self._pace_transfer(len(payload))
                counter += 1

    def _decrypt_file(self, encrypted_temp: str, plain_temp: str) -> None:
        aesgcm = self._aesgcm(self.config.encryption_passphrase)
        with open(encrypted_temp, "rb") as encrypted_handle, open(plain_temp, "wb") as plain_handle:
            magic = encrypted_handle.read(7)
            if magic != b"FSYNC2\n":
                raise RuntimeError("Invalid encrypted sync file format")
            while True:
                length_bytes = encrypted_handle.read(4)
                if not length_bytes:
                    break
                if len(length_bytes) != 4:
                    raise RuntimeError("Encrypted sync file is truncated")
                payload_length = int.from_bytes(length_bytes, "big")
                payload = encrypted_handle.read(payload_length)
                if len(payload) != payload_length:
                    raise RuntimeError("Encrypted sync file is truncated")
                flag = payload[:1]
                nonce = payload[1:13]
                ciphertext = payload[13:]
                chunk = aesgcm.decrypt(nonce, ciphertext, None)
                if flag == b"Z":
                    chunk = zlib.decompress(chunk)
                plain_handle.write(chunk)

    def _copy_locked(self, source: Path, target: Path,
                     parallel_chunks: bool = False,
                     parallel_workers: Optional[int] = None,
                     chunk_kb: Optional[int] = None) -> None:
        last_error: Optional[Exception] = None
        selected_workers = (
            self.config.worker_count if parallel_workers is None else
            parallel_workers)
        selected_chunk_kb = (
            self.config.chunk_kb if chunk_kb is None else chunk_kb)
        selected_workers = max(1, min(int(selected_workers), 32))
        selected_chunk_kb = max(64, int(selected_chunk_kb))
        for attempt in range(10):
            encrypted_temp = None
            plain_temp = None
            try:
                if not source.exists():
                    raise FileNotFoundError(
                        f"Source file disappeared: {source}")
                target.parent.mkdir(parents=True, exist_ok=True)
                if self.config.encryption_enabled:
                    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".sync-encrypted-", delete=False) as temp:
                        encrypted_temp = temp.name
                    self._encrypt_file(
                        source, encrypted_temp, selected_chunk_kb)
                    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".sync-plain-", delete=False) as temp:
                        plain_temp = temp.name
                    self._decrypt_file(encrypted_temp, plain_temp)
                    shutil.copystat(source, plain_temp)
                    os.replace(plain_temp, target)
                    plain_temp = None
                else:
                    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".sync-", delete=False) as temp:
                        plain_temp = temp.name
                    copied_in_parallel = (
                        parallel_chunks and self._copy_with_parallel_chunks(
                            source, plain_temp, selected_workers,
                            selected_chunk_kb))
                    if not copied_in_parallel:
                        chunk_size = selected_chunk_kb * 1024
                        with source.open("rb") as source_handle, open(plain_temp, "wb") as target_handle:
                            while True:
                                chunk = source_handle.read(chunk_size)
                                if not chunk:
                                    break
                                if self._stop_event.is_set():
                                    raise InterruptedError(
                                        "Synchronization stopped")
                                target_handle.write(chunk)
                                self._pace_transfer(len(chunk))
                    if self._stop_event.is_set():
                        raise InterruptedError("Synchronization stopped")
                    shutil.copystat(source, plain_temp)
                    os.replace(plain_temp, target)
                    plain_temp = None
                return
            except (PermissionError, OSError, RuntimeError, ValueError, InterruptedError) as exc:
                if self._stop_event.is_set():
                    raise RuntimeError(
                        f"Copy stopped for '{source}': {exc}") from exc
                last_error = exc
                self.log(
                    f"COPY_RETRY {attempt + 1}/10 {source}: {type(exc).__name__}: {exc}")
                time.sleep(min(3.0, 0.5 * (attempt + 1)))
            finally:
                for temp_name in (encrypted_temp, plain_temp):
                    if temp_name:
                        try:
                            os.unlink(temp_name)
                        except OSError:
                            pass
        raise RuntimeError(
            f"Could not copy source '{source}' to target '{target}'. "
            f"Last error: {type(last_error).__name__}: {last_error}") from last_error

    def _copy_with_parallel_chunks(self, source: Path,
                                   temporary_path: str,
                                   worker_count: int,
                                   chunk_kb: int) -> bool:
        if (not _is_unc_path(Path(self.config.target)) or
                self.config.encryption_enabled or
                self.config.bandwidth_mbps > 0 or
                source.stat().st_size < PARALLEL_COPY_THRESHOLD_BYTES):
            return False

        initial_source_stat = source.stat()
        file_size = initial_source_stat.st_size
        chunk_size = max(64, int(chunk_kb)) * 1024
        chunk_count = (file_size + chunk_size - 1) // chunk_size
        worker_count = min(
            max(1, int(worker_count)), 32, chunk_count)
        if worker_count < 2:
            return False
        if self._stop_event.is_set():
            raise InterruptedError("Synchronization stopped")

        with open(temporary_path, "r+b", buffering=0) as target_handle:
            target_handle.truncate(file_size)

        abort_event = threading.Event()

        def copy_range(start_chunk: int, end_chunk: int) -> None:
            start = start_chunk * chunk_size
            end = min(file_size, end_chunk * chunk_size)
            with source.open("rb", buffering=0) as source_handle:
                with open(temporary_path, "r+b", buffering=0) as target_handle:
                    source_handle.seek(start)
                    target_handle.seek(start)
                    position = start
                    while position < end:
                        if self._stop_event.is_set() or abort_event.is_set():
                            raise InterruptedError(
                                "Synchronization stopped")
                        expected = min(chunk_size, end - position)
                        self._copy_chunk_with_retry(
                            source_handle,
                            target_handle,
                            source,
                            temporary_path,
                            position,
                            expected,
                        )
                        position += expected

        try:
            with ThreadPoolExecutor(
                    max_workers=worker_count,
                    thread_name_prefix="sync-chunk") as executor:
                futures = [
                    executor.submit(
                        copy_range,
                        index * chunk_count // worker_count,
                        (index + 1) * chunk_count // worker_count,
                    )
                    for index in range(worker_count)
                ]
                try:
                    for future in as_completed(futures):
                        future.result()
                except Exception:
                    abort_event.set()
                    for future in futures:
                        future.cancel()
                    raise
        except Exception:
            abort_event.set()
            raise
        if self._stop_event.is_set():
            raise InterruptedError("Synchronization stopped")
        final_source_stat = source.stat()
        if (final_source_stat.st_size != initial_source_stat.st_size or
                final_source_stat.st_mtime_ns != initial_source_stat.st_mtime_ns):
            raise OSError(f"Source changed while copying '{source}'.")
        self.log(
            f"CHUNK_COPY_COMPLETE {source}: {file_size} bytes across "
            f"{worker_count} workers")
        return True

    def _copy_chunk_with_retry(self, source_handle: BinaryIO,
                               target_handle: BinaryIO, source: Path,
                               temporary_path: str, offset: int,
                               byte_count: int) -> None:
        for attempt in range(1, CHUNK_RETRY_ATTEMPTS + 1):
            if self._stop_event.is_set():
                raise InterruptedError("Synchronization stopped")
            try:
                source_handle.seek(offset)
                chunk = bytearray()
                while len(chunk) < byte_count:
                    part = source_handle.read(byte_count - len(chunk))
                    if not part:
                        raise OSError(
                            f"Source changed while copying '{source}'.")
                    chunk.extend(part)
                target_handle.seek(offset)
                remaining = memoryview(chunk)
                while remaining:
                    written = target_handle.write(remaining)
                    if not written:
                        raise OSError(
                            f"Could not write target '{temporary_path}'.")
                    remaining = remaining[written:]
                if attempt > 1:
                    self.log(
                        f"CHUNK_RECOVERED {source} offset={offset} "
                        f"after {attempt} attempts")
                return
            except InterruptedError:
                raise
            except OSError as exc:
                if attempt == CHUNK_RETRY_ATTEMPTS:
                    self.log(
                        f"CHUNK_FAILED {source} offset={offset} "
                        f"after {attempt} attempts: {exc}")
                    raise OSError(
                        f"Chunk at offset {offset} failed after {attempt} "
                        f"attempts: {exc}") from exc
                self.log(
                    f"CHUNK_RETRY {attempt}/{CHUNK_RETRY_ATTEMPTS} "
                    f"{source} offset={offset}: {exc}")
                if self._stop_event.wait(0.1 * attempt):
                    raise InterruptedError("Synchronization stopped") from exc

    def _classify_changes(self, source: Path, target: Path,
                          source_manifest: dict[str, tuple[int, int, bool]],
                          target_manifest: dict[str, tuple[int, int, bool]]) -> None:
        previous = self._previous_source_manifest
        if not previous:
            return

        added = set(source_manifest) - set(previous)
        removed = set(previous) - set(source_manifest)

        for old_path in sorted(removed):
            old = previous[old_path]
            if old[2]:
                self._write_audit("FOLDER_REMOVE", f"Folder removed: {old_path}", str(
                    source / old_path), str(target / old_path))
                continue

            old_source = source / old_path
            old_name = old_source.name
            candidates = [new_path for new_path in added if not source_manifest[new_path][2]
                          and (source / new_path).name == old_name]
            if candidates:
                new_path = sorted(candidates)[0]
                action = "FILE_MOVE" if str(Path(old_path).parent) != str(
                    Path(new_path).parent) else "FILE_RENAME"
                self._write_audit(
                    action, f"{old_path} -> {new_path}", str(source / new_path), str(target / new_path))
                added.remove(new_path)
            else:
                self._write_audit("FILE_REMOVE", f"File removed from source: {old_path}", str(
                    source / old_path), str(target / old_path))

        for new_path in sorted(added):
            metadata = source_manifest[new_path]
            if metadata[2]:
                self._write_audit("FOLDER_CREATE", f"Folder created: {new_path}", str(
                    source / new_path), str(target / new_path))
            else:
                for old_path in sorted(removed):
                    old_metadata = previous[old_path]
                    if not old_metadata[2] and old_metadata == metadata:
                        self._write_audit("DUPLICATE", f"Duplicate-like file: {new_path}", str(
                            source / new_path), str(target / new_path))
                        break
                else:
                    self._write_audit("FILE_CREATE", f"File created: {new_path}", str(
                        source / new_path), str(target / new_path))

    def _send_to_recycle_bin(self, path: Path) -> None:
        if not path.exists() and not path.is_symlink():
            return
        try:
            from send2trash import send2trash
            send2trash(str(path))
        except ImportError:
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink(missing_ok=True)


def resolve_path(server: str, port: str, folder: str) -> str:
    """Resolve a server/port/folder combination to a local or UNC path."""
    folder = folder.strip()
    server = server.strip()
    if not folder:
        return ""
    if is_url(folder):
        return folder
    if folder.startswith(("\\\\", "//")):
        return folder
    if server:
        server_lower = server.lower().strip(".\\")
        if server_lower in ("localhost", "127.0.0.1", os.environ.get("COMPUTERNAME", "").lower(), socket.gethostname().lower()):
            local_server = Path(folder)
            if local_server.is_absolute():
                return str(local_server)
        if len(folder) >= 2 and folder[1] == ":":
            share = folder[0] + "$"
            tail = folder[2:].strip("\\/")
            result = "\\\\" + server + "\\" + share
            return result + ("\\" + tail if tail else "")
        tail = folder.strip("\\/")
        if tail:
            return "\\\\" + server + "\\" + tail
        return "\\\\" + server
    return folder
