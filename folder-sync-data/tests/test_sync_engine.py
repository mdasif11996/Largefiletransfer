import io
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
import os
from unittest.mock import patch

# pyright: ignore[reportMissingImports]
from sync_engine import (
    PARALLEL_COPY_THRESHOLD_BYTES,
    SyncConfig,
    SyncEngine,
    resolve_path,
)
from github_target import GitHubTarget, normalize_github_url
from resource_tuning import MIB, recommend_transfer_tuning


class SyncEngineTests(unittest.TestCase):
    def test_auto_tuning_respects_cpu_memory_and_encryption(self):
        memory_limited = recommend_transfer_tuning(
            cpu_count=16, memory_bytes=128 * MIB)
        self.assertEqual(memory_limited.worker_count, 4)
        self.assertEqual(memory_limited.chunk_kb, 4096)

        cpu_limited = recommend_transfer_tuning(
            cpu_count=2, memory_bytes=8 * 1024 * MIB)
        self.assertEqual(cpu_limited.worker_count, 4)
        self.assertEqual(cpu_limited.chunk_kb, 16 * 1024)

        encrypted = recommend_transfer_tuning(
            cpu_count=16, memory_bytes=8 * 1024 * MIB,
            encryption_enabled=True)
        self.assertEqual(encrypted.worker_count, 16)

        unknown_memory = recommend_transfer_tuning(
            cpu_count=64, memory_bytes=None)
        self.assertEqual(unknown_memory.worker_count, 8)
        self.assertEqual(unknown_memory.chunk_kb, 4096)

    def test_engine_auto_tuning_uses_detected_resources(self):
        with tempfile.TemporaryDirectory() as temp:
            engine = SyncEngine(SyncConfig(
                str(Path(temp) / "source"),
                str(Path(temp) / "target"),
                auto_tune=True,
                worker_count=2,
                chunk_kb=1024,
                master_log_path=str(Path(temp) / "logs"),
            ))
            with patch("sync_engine.logical_cpu_count", return_value=6):
                with patch(
                        "sync_engine.available_memory_bytes",
                        return_value=512 * MIB):
                    tuning = engine._transfer_tuning()

            self.assertEqual(tuning.worker_count, 12)
            self.assertEqual(tuning.chunk_kb, 5120)

    def test_engine_manual_tuning_preserves_user_values(self):
        with tempfile.TemporaryDirectory() as temp:
            engine = SyncEngine(SyncConfig(
                str(Path(temp) / "source"),
                str(Path(temp) / "target"),
                auto_tune=False,
                worker_count=3,
                chunk_kb=2048,
                master_log_path=str(Path(temp) / "logs"),
            ))
            tuning = engine._transfer_tuning()

            self.assertEqual(tuning.worker_count, 3)
            self.assertEqual(tuning.chunk_kb, 2048)

    def test_copy_update_and_delete(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source"
            target = root / "target"
            source.mkdir()
            (source / "hello.txt").write_text("first", encoding="utf-8")

            engine = SyncEngine(SyncConfig(str(source), str(target)))
            first_result = engine.run_once()
            self.assertEqual(first_result.load_type, "Full Load")
            self.assertEqual(first_result.source_files, 1)
            self.assertEqual(first_result.copied, 1)
            self.assertEqual(
                (target / "hello.txt").read_text(encoding="utf-8"), "first")

            time.sleep(0.002)
            (source / "hello.txt").write_text("updated text", encoding="utf-8")
            incremental_result = engine.run_once()
            self.assertEqual(incremental_result.load_type, "Incremental Load")
            self.assertEqual(incremental_result.copied, 1)
            self.assertEqual(
                (target / "hello.txt").read_text(encoding="utf-8"), "updated text")

            (source / "hello.txt").unlink()
            engine.run_once()
            self.assertFalse((target / "hello.txt").exists())

    def test_large_unc_copy_uses_parallel_chunks(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source.bin"
            target = root / "target" / "source.bin"
            with source.open("wb") as handle:
                handle.write(b"start")
                handle.seek(PARALLEL_COPY_THRESHOLD_BYTES - 4)
                handle.write(b"end!")

            engine = SyncEngine(SyncConfig(
                str(root), r"\\server\share\target",
                master_log_path=str(root / "logs")))
            with patch("sync_engine._is_unc_path", return_value=True):
                with patch.object(
                        engine, "_copy_with_parallel_chunks",
                        wraps=engine._copy_with_parallel_chunks) as parallel_copy:
                    engine._copy_locked(source, target, parallel_chunks=True)
                parallel_copy.assert_called_once()

            self.assertEqual(
                target.stat().st_size, PARALLEL_COPY_THRESHOLD_BYTES)
            with target.open("rb") as handle:
                self.assertEqual(handle.read(5), b"start")
                handle.seek(-4, os.SEEK_END)
                self.assertEqual(handle.read(), b"end!")
            self.assertEqual(list(target.parent.glob(".sync-*")), [])

    def test_failed_chunk_is_retried_and_acknowledged(self):
        class FailOnceReader(io.BytesIO):
            failed = False

            def read(self, size=-1):
                if not self.failed:
                    self.failed = True
                    raise OSError("temporary read failure")
                return super().read(size)

        with tempfile.TemporaryDirectory() as temp:
            messages = []
            engine = SyncEngine(SyncConfig(
                str(Path(temp) / "source"),
                str(Path(temp) / "target"),
                master_log_path=str(Path(temp) / "logs"),
            ), log=messages.append)
            source_handle = FailOnceReader(b"chunk data")
            target_handle = io.BytesIO()

            engine._copy_chunk_with_retry(
                source_handle, target_handle, Path("source.bin"),
                "target.tmp", 0, len(b"chunk data"))

            self.assertEqual(target_handle.getvalue(), b"chunk data")
            self.assertTrue(any("CHUNK_RETRY" in message for message in messages))
            self.assertTrue(
                any("CHUNK_RECOVERED" in message for message in messages))

    def test_copy_failure_is_reported_without_mirror_deletions(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source"
            target = root / "target"
            source.mkdir()
            target.mkdir()
            (source / "new.txt").write_text("new", encoding="utf-8")
            existing_target = target / "keep-if-copy-fails.txt"
            existing_target.write_text("keep", encoding="utf-8")
            engine = SyncEngine(SyncConfig(
                str(source), str(target), master_log_path=str(root / "logs")))

            with patch.object(
                    engine, "_copy_locked",
                    side_effect=OSError("simulated chunk failure")):
                with self.assertRaisesRegex(RuntimeError, "failed to sync"):
                    engine.run_once()

            self.assertTrue(existing_target.exists())

    def test_resolve_unc_path(self):
        self.assertEqual(resolve_path(
            "server", "445", r"C:\Folder"), r"\\server\C$\Folder")
        self.assertEqual(resolve_path(
            "", "", r"\\server\share\folder"), r"\\server\share\folder")

    def test_resolve_github_url_without_windows_path_conversion(self):
        repository = "https://github.com/mdasif11996/Largefiletransfer"
        self.assertEqual(resolve_path("ignored-host", "443", repository), repository)
        self.assertEqual(
            normalize_github_url(repository),
            "https://github.com/mdasif11996/Largefiletransfer.git",
        )

    def test_sync_engine_routes_github_url_to_repository_target(self):
        repository = "https://github.com/example/repository.git"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source"
            target = root / "managed"
            source.mkdir()
            (source / "payload.txt").write_text("data", encoding="utf-8")
            targets = []

            class FakeGitHubTarget:
                def __init__(self, remote_url):
                    self.remote_url = remote_url
                    self.published = False
                    self.validated_sizes = {}
                    targets.append(self)

                def validate_file_sizes(self, file_sizes):
                    self.validated_sizes = dict(file_sizes)

                def prepare(self):
                    return target

                def publish(self, file_sizes):
                    self.published = bool(file_sizes)

            config = SyncConfig(
                str(source), repository, master_log_path=str(root / "logs"))
            with patch("sync_engine.GitHubTarget", FakeGitHubTarget):
                result = SyncEngine(config).run_once()

            self.assertEqual(result.copied, 1)
            self.assertEqual((target / "payload.txt").read_text(
                encoding="utf-8"), "data")
            self.assertEqual(targets[0].remote_url, repository)
            self.assertEqual(targets[0].validated_sizes, {"payload.txt": 4})
            self.assertTrue(targets[0].published)

    def test_github_target_rejects_embedded_credentials(self):
        with self.assertRaisesRegex(ValueError, "without embedded credentials"):
            normalize_github_url(
                "https://token@example.com/owner/repository")

    def test_github_target_rejects_files_over_github_limit(self):
        with self.assertRaisesRegex(RuntimeError, "larger than 100 MB"):
            GitHubTarget.validate_file_sizes(
                {"large.bin": 100 * 1024 * 1024 + 1})

    def test_github_git_commands_do_not_open_console_windows(self):
        completed = subprocess.CompletedProcess(
            args=["git"], returncode=0, stdout="", stderr="")
        with patch("github_target.subprocess.run", return_value=completed) as run:
            target = GitHubTarget("https://github.com/example/repository")
            target.publish({})

        self.assertEqual(run.call_count, 2)
        expected_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        for call in run.call_args_list:
            self.assertEqual(call.kwargs["creationflags"], expected_flags)

    def test_bandwidth_limit_uses_decimal_mbps(self):
        with tempfile.TemporaryDirectory() as temp:
            engine = SyncEngine(SyncConfig(
                str(Path(temp) / "source"),
                str(Path(temp) / "target"),
                bandwidth_mbps=1,
                master_log_path=str(Path(temp) / "logs"),
            ))
            engine._pace_started = 100
            with patch("sync_engine.time.perf_counter", return_value=100):
                with patch("sync_engine.time.sleep") as sleep:
                    engine._pace_transfer(1_000_000)

            sleep.assert_called_once_with(8.0)

    def test_exclusions(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source"
            target = root / "target"
            (source / "cache").mkdir(parents=True)
            (source / "cache" / "skip.tmp").write_text("skip", encoding="utf-8")
            (source / "keep.txt").write_text("keep", encoding="utf-8")

            engine = SyncEngine(SyncConfig(str(source), str(
                target), exclusions=("cache", "*.tmp")))
            engine.run_once()

            self.assertFalse((target / "cache").exists())
            self.assertEqual(
                (target / "keep.txt").read_text(encoding="utf-8"), "keep")

    def test_audit_log_records_events(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source"
            target = root / "target"
            master = root / "master_logs"
            source.mkdir()
            (source / "created.txt").write_text("one", encoding="utf-8")

            engine = SyncEngine(SyncConfig(str(source), str(
                target), master_log_path=str(master), log_cutoff_mb=1))
            engine.run_once()

            audit_file = master / "sync_audit.jsonl"
            self.assertTrue(audit_file.exists())
            content = audit_file.read_text(encoding="utf-8")
            self.assertIn("FILE_CREATE", content)

            (source / "created.txt").unlink()
            engine.run_once()
            content = audit_file.read_text(encoding="utf-8")
            self.assertIn("FILE_DELETE", content)

    def test_nested_folders_and_recursive_delete(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source"
            target = root / "target"
            nested = source / "Powershell_SQL_script" / "sub folder"
            nested.mkdir(parents=True)
            (nested / "script.sql").write_text("SELECT 1", encoding="utf-8")

            engine = SyncEngine(SyncConfig(str(source), str(target)))
            engine.run_once()
            copied_file = target / "Powershell_SQL_script" / "sub folder" / "script.sql"
            self.assertTrue(copied_file.is_file())

            (nested / "script.sql").write_text("SELECT 2", encoding="utf-8")
            engine.run_once()
            self.assertEqual(copied_file.read_text(
                encoding="utf-8"), "SELECT 2")

            (nested / "script.sql").unlink()
            (nested.parent / "sub folder").rmdir()
            (nested.parent).rmdir()
            engine.run_once()
            self.assertFalse((target / "Powershell_SQL_script").exists())

    def test_localhost_preserves_local_drive_path(self):
        if os.name != "nt":
            return
        resolved = resolve_path("localhost", "445", r"C:\Data\Source")
        self.assertEqual(resolved, r"C:\Data\Source")

    def test_nested_encrypted_copy(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source"
            target = root / "target"
            nested = source / "Powershell_SQL_script"
            nested.mkdir(parents=True)
            (nested / "script.txt").write_text("encrypted copy", encoding="utf-8")

            engine = SyncEngine(SyncConfig(
                str(source), str(target), encryption_enabled=True,
                encryption_passphrase="test-secret", compression_enabled=True,
            ))
            engine.run_once()

            copied = target / "Powershell_SQL_script" / "script.txt"
            self.assertTrue(copied.is_file())
            self.assertEqual(copied.read_text(
                encoding="utf-8"), "encrypted copy")

    def test_removed_source_folder_mirror_is_removed(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source"
            target = root / "target"
            nested = source / "New folder"
            nested.mkdir(parents=True)
            (nested / "New Text Document.txt").write_text("test", encoding="utf-8")

            engine = SyncEngine(SyncConfig(str(source), str(target)))
            engine.run_once()
            self.assertTrue(
                (target / "New folder" / "New Text Document.txt").is_file())

            (nested / "New Text Document.txt").unlink()
            nested.rmdir()
            engine.run_once()

            self.assertFalse((target / "New folder").exists())

    def test_empty_source_folder_is_retained(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source"
            target = root / "target"
            (source / "Powershell_SQL_script" / "test").mkdir(parents=True)

            engine = SyncEngine(SyncConfig(str(source), str(target)))
            engine.run_once()
            engine.run_once()

            self.assertTrue(
                (target / "Powershell_SQL_script" / "test").is_dir())

    def test_server_count_license_issue_and_validate(self):
        from license_manager import issue_license, validate_license

        secret = "test-secret"
        license_text = issue_license("Customer", 2, "2099-12-31", secret)
        valid, message = validate_license(license_text, secret)
        self.assertTrue(valid, message)

    def test_old_machine_license_is_rejected_clearly(self):
        from license_manager import validate_license

        valid, message = validate_license("FST1.old.payload")
        self.assertFalse(valid)
        self.assertIn("server-count", message.lower())


if __name__ == "__main__":
    unittest.main()
