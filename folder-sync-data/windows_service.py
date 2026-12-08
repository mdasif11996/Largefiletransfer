"""Optional Windows service entry point.

Install pywin32, then run:
  python windows_service.py install
  python windows_service.py start
"""

import os

try:
    import win32serviceutil  # type: ignore[import-not-found]
    import win32service  # type: ignore[import-not-found]
    import win32event  # type: ignore[import-not-found]
    import servicemanager  # type: ignore[import-not-found]
except ImportError:
    win32serviceutil = None

# pyright: ignore[reportMissingImports]
from sync_engine import SyncConfig, SyncEngine
from config_store import load_config
from license_manager import get_installed_license, validate_license


class FolderSyncService:
    _svc_name_ = "FolderSyncTool"
    _svc_display_name_ = "Folder Sync Tool"
    _svc_description_ = "Continuously mirrors a source folder to a target folder."

    def __init__(self, args):
        if win32serviceutil:
            super().__init__(args)

    def SvcStop(self):
        self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING)
        if hasattr(self, "engine"):
            self.engine.stop()

    def SvcDoRun(self):
        servicemanager.LogMsg(servicemanager.EVENTLOG_INFORMATION_TYPE,
                              servicemanager.PYS_SERVICE_STARTED,
                              (self._svc_name_, ""))
        config = load_config()
        license_key = config.get("license_key", "")
        valid, license_message = validate_license(get_installed_license())
        if not valid:
            servicemanager.LogErrorMsg(
                f"FolderSyncTool license rejected: {license_message}")
            self.ReportServiceStatus(win32service.SERVICE_STOPPED)
            return
        self.engine = SyncEngine(SyncConfig(
            source=config["source"],
            target=config["target"],
            source_server=config.get("source_server", ""),
            source_port=config.get("source_port", ""),
            target_server=config.get("target_server", ""),
            target_port=config.get("target_port", ""),
            interval=float(config.get("interval", 5)),
            delete_removed=bool(config.get("delete_removed", True)),
            exclusions=tuple(config.get("exclusions", [])),
            encryption_enabled=bool(config.get("encryption_enabled", False)),
            encryption_passphrase=config.get("encryption_passphrase", ""),
            bandwidth_mbps=float(config.get("bandwidth_mbps", 0)),
            chunk_kb=int(config.get("chunk_kb", 4096)),
            worker_count=int(config.get("worker_count", 8)),
            auto_tune=bool(config.get("auto_tune", True)),
            compression_enabled=bool(config.get("compression_enabled", True)),
            master_log_path=config.get("master_log_path", ""),
            log_cutoff_mb=int(config.get("log_cutoff_mb", 5)),
            log_backup_count=int(config.get("log_backup_count", 3)),
        ), lambda message: servicemanager.LogInfoMsg(message))
        self.engine.run_forever()


if win32serviceutil:
    class FolderSyncWindowsService(win32serviceutil.ServiceFramework, FolderSyncService):
        pass

    if __name__ == "__main__":
        win32serviceutil.HandleCommandLine(FolderSyncWindowsService)
else:
    if __name__ == "__main__":
        print("Windows service support requires pywin32: pip install pywin32")
