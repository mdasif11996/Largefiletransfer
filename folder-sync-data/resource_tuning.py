"""Standard-library resource detection and transfer tuning."""

from __future__ import annotations

import ctypes
import os
from dataclasses import dataclass
from typing import Optional


MAX_WORKERS = 32
MAX_AUTO_WORKERS = 16
MIB = 1024 * 1024


@dataclass(frozen=True)
class TransferTuning:
    worker_count: int
    chunk_kb: int
    cpu_count: int
    available_memory_bytes: Optional[int]


def logical_cpu_count() -> int:
    process_cpu_count = getattr(os, "process_cpu_count", None)
    if process_cpu_count is not None:
        count = process_cpu_count()
        if count:
            return max(1, count)
    return max(1, os.cpu_count() or 1)


def available_memory_bytes() -> Optional[int]:
    if _is_windows():
        return _windows_available_memory()
    return _posix_available_memory()


def _is_windows() -> bool:
    return os.name == "nt"


def _windows_available_memory() -> Optional[int]:
    class MemoryStatus(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong),
            ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    status = MemoryStatus()
    status.dwLength = ctypes.sizeof(status)
    try:
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return int(status.ullAvailPhys)
    except (AttributeError, OSError):
        return None
    return None


def _posix_available_memory() -> Optional[int]:
    try:
        available_pages = os.sysconf("SC_AVPHYS_PAGES")
        page_size = os.sysconf("SC_PAGE_SIZE")
        if available_pages > 0 and page_size > 0:
            return int(available_pages * page_size)
    except (AttributeError, OSError, ValueError):
        return None
    return None


def recommend_transfer_tuning(
        cpu_count: int, memory_bytes: Optional[int],
        encryption_enabled: bool = False) -> TransferTuning:
    cpu_count = max(1, int(cpu_count))
    if memory_bytes is not None and memory_bytes <= 0:
        memory_bytes = None

    desired_workers = cpu_count if encryption_enabled else cpu_count * 2
    worker_count = min(MAX_AUTO_WORKERS, max(1, desired_workers))
    if memory_bytes is None:
        worker_count = min(worker_count, 8)
        chunk_kb = 4096
    else:
        memory_worker_limit = max(1, memory_bytes // (32 * MIB))
        worker_count = min(worker_count, memory_worker_limit)
        chunk_mib = max(
            1, min(16, memory_bytes // (worker_count * 8 * MIB)))
        chunk_kb = chunk_mib * 1024

    return TransferTuning(
        worker_count=int(worker_count),
        chunk_kb=int(chunk_kb),
        cpu_count=cpu_count,
        available_memory_bytes=memory_bytes,
    )
