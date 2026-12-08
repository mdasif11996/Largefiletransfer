"""Tkinter GUI for Folder Sync Tool."""

import datetime
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import os
import subprocess
import webbrowser
from pathlib import Path
from config_store import load_config, save_config
from github_target import is_url, normalize_github_url
from license_manager import get_installed_license, install_license, validate_license

# pyright: ignore[reportMissingImports]
from sync_engine import SyncConfig, SyncEngine, SyncResult, resolve_path


class FolderSyncApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("Folder Sync Tool — Advanced Sync Console")
        self.root.geometry("1100x760")
        self.root.minsize(960, 680)
        self.root.configure(bg="#F3F7FC")
        self.worker = None
        self.engine = None
        self.log_queue = queue.Queue()
        self.result_queue = queue.Queue()

        self.source_server = tk.StringVar()
        self.source_port = tk.StringVar()
        self.source_path = tk.StringVar()
        self.target_server = tk.StringVar()
        self.target_port = tk.StringVar()
        self.target_path = tk.StringVar()
        self.interval = tk.StringVar(value="5")
        self.delete_removed = tk.BooleanVar(value=True)
        self.exclusions_text = tk.StringVar(value="")
        self.encryption_enabled = tk.BooleanVar(value=False)
        self.encryption_passphrase = tk.StringVar(value="")
        self.bandwidth_mbps = tk.StringVar(value="0")
        self.chunk_kb = tk.StringVar(value="4096")
        self.worker_count = tk.StringVar(value="8")
        self.compression_enabled = tk.BooleanVar(value=True)
        self.master_log_path = tk.StringVar(value="")
        self.log_cutoff_mb = tk.StringVar(value="5")
        self.log_backup_count = tk.StringVar(value="3")
        self.auto_tune = tk.BooleanVar(value=True)

        self.status_text = tk.StringVar(value="Stopped")
        self.load_type_text = tk.StringVar(value="Not started")
        self.duration_text = tk.StringVar(value="0.000 s")
        self.source_files_text = tk.StringVar(value="0")
        self.source_folders_text = tk.StringVar(value="0")
        self.target_files_text = tk.StringVar(value="0")
        self.target_folders_text = tk.StringVar(value="0")
        self.copied_text = tk.StringVar(value="0")
        self.deleted_text = tk.StringVar(value="0")
        self.last_run_text = tk.StringVar(value="Never")

        self._build_ui()
        self.root.after(100, self._drain_logs)
        self._configure_theme()

        saved = load_config()
        self.source_server.set(saved.get("source_server", ""))
        self.source_port.set(saved.get("source_port", ""))
        self.source_path.set(saved.get("source", ""))
        self.target_server.set(saved.get("target_server", ""))
        self.target_port.set(saved.get("target_port", ""))
        self.target_path.set(saved.get("target", ""))
        self.interval.set(str(saved.get("interval", 5)))
        self.delete_removed.set(bool(saved.get("delete_removed", True)))
        self.exclusions_text.set(", ".join(saved.get("exclusions", [])))
        self.encryption_enabled.set(
            bool(saved.get("encryption_enabled", False)))
        self.encryption_passphrase.set(saved.get("encryption_passphrase", ""))
        self.bandwidth_mbps.set(str(saved.get("bandwidth_mbps", 0)))
        self.chunk_kb.set(str(saved.get("chunk_kb", 4096)))
        self.worker_count.set(str(saved.get("worker_count", 8)))
        self.auto_tune.set(bool(saved.get("auto_tune", True)))
        self.compression_enabled.set(
            bool(saved.get("compression_enabled", True)))
        self.master_log_path.set(saved.get("master_log_path", ""))
        self.log_cutoff_mb.set(str(saved.get("log_cutoff_mb", 5)))
        self.log_backup_count.set(str(saved.get("log_backup_count", 3)))
        self._apply_transfer_tuning_state()

    def _build_ui(self) -> None:
        notebook = ttk.Notebook(self.root)
        notebook.pack(fill="both", expand=True, padx=12, pady=12)

        scroll_outer = ttk.Frame(notebook)
        scroll_canvas = tk.Canvas(
            scroll_outer, bg="#F3F7FC", highlightthickness=0)
        v_scroll = ttk.Scrollbar(
            scroll_outer, orient="vertical", command=scroll_canvas.yview)
        h_scroll = ttk.Scrollbar(
            scroll_outer, orient="horizontal", command=scroll_canvas.xview)
        scroll_canvas.configure(
            yscrollcommand=v_scroll.set, xscrollcommand=h_scroll.set)
        scroll_canvas.grid(row=0, column=0, sticky="nsew")
        v_scroll.grid(row=0, column=1, sticky="ns")
        h_scroll.grid(row=1, column=0, sticky="ew")
        scroll_outer.rowconfigure(0, weight=1)
        scroll_outer.columnconfigure(0, weight=1)

        config_tab = ttk.Frame(scroll_canvas, padding=14)
        canvas_window = scroll_canvas.create_window(
            (0, 0), window=config_tab, anchor="nw")

        def update_scrollregion(_event=None):
            scroll_canvas.configure(scrollregion=scroll_canvas.bbox("all"))

        def update_width(_event):
            scroll_canvas.itemconfigure(canvas_window, width=max(
                scroll_canvas.winfo_width(), config_tab.winfo_reqwidth()))

        config_tab.bind("<Configure>", update_scrollregion)
        scroll_canvas.bind("<Configure>", update_width)

        def on_mousewheel(event):
            if event.delta:
                scroll_canvas.yview_scroll(
                    int(-1 * event.delta / 120), "units")

        scroll_canvas.bind_all("<MouseWheel>", on_mousewheel)

        dashboard_tab = ttk.Frame(notebook, padding=14)
        logs_tab = ttk.Frame(notebook, padding=14)
        notebook.add(scroll_outer, text="  Sync Console  ")
        notebook.add(dashboard_tab, text="  Dashboard  ")
        notebook.add(logs_tab, text="  Activity Logs  ")

        header = tk.Frame(config_tab, bg="#4F46E5", height=72)
        header.grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, 12))
        header.grid_propagate(False)
        tk.Label(header, text="◈", bg="#4F46E5", fg="#FFFFFF", font=(
            "Segoe UI", 26, "bold")).pack(side="left", padx=(18, 8), pady=10)
        tk.Label(header, text="ADVANCED FOLDER SYNC", bg="#4F46E5", fg="#FFFFFF", font=(
            "Segoe UI", 16, "bold")).pack(side="left", pady=10)
        tk.Label(header, text="Encrypted • Incremental • Accelerated", bg="#4F46E5",
                 fg="#DDE7FF", font=("Segoe UI", 9)).pack(side="right", padx=18)

        config_tab.columnconfigure((0, 1, 2), weight=1)
        source = tk.LabelFrame(config_tab, text="  SOURCE  ", bg="#FFFFFF", fg="#2563EB", font=(
            "Segoe UI", 11, "bold"), bd=2, relief="groove", padx=12, pady=10)
        source.grid(row=1, column=0, sticky="nsew", padx=(0, 7), pady=(0, 10))
        target = tk.LabelFrame(config_tab, text="  TARGET  ", bg="#FFFFFF", fg="#059669", font=(
            "Segoe UI", 11, "bold"), bd=2, relief="groove", padx=12, pady=10)
        target.grid(row=1, column=1, columnspan=2,
                    sticky="nsew", padx=(7, 0), pady=(0, 10))

        self._path_row(source, "Server / Host", self.source_server, 0)
        self._path_row(source, "Port", self.source_port, 1)
        self._path_row(source, "Source drive / folder",
                       self.source_path, 2, browse=True)
        self._path_row(target, "Server / Host", self.target_server, 0)
        self._path_row(target, "Port", self.target_port, 1)
        self._path_row(target, "Target folder / GitHub HTTPS URL",
                       self.target_path, 2, browse=True)

        options = ttk.Frame(config_tab)
        options.grid(row=2, column=0, columnspan=3, sticky="ew", pady=4)
        ttk.Label(options, text="Sync interval (seconds):").pack(side="left")
        ttk.Entry(options, textvariable=self.interval,
                  width=8).pack(side="left", padx=(6, 20))
        ttk.Checkbutton(options, text="Mirror deletions",
                        variable=self.delete_removed).pack(side="left")

        exclusions = ttk.LabelFrame(
            config_tab, text="Exclude folders and files", padding=8)
        exclusions.grid(row=3, column=0, columnspan=3,
                        sticky="ew", pady=(4, 8))
        ttk.Label(exclusions, text="Patterns (comma or newline separated):").grid(
            row=0, column=0, sticky="w")
        self.exclusions_entry = tk.Entry(
            exclusions, textvariable=self.exclusions_text)
        self.exclusions_entry.grid(row=1, column=0, sticky="ew", pady=(4, 0))
        exclusions.columnconfigure(0, weight=1)

        transfer = ttk.LabelFrame(
            config_tab, text="Secure and accelerated transfer", padding=8)
        transfer.grid(row=4, column=0, columnspan=3, sticky="ew", pady=(0, 8))
        ttk.Checkbutton(transfer, text="Encrypt transfer staging (AES-GCM)",
                        variable=self.encryption_enabled).grid(row=0, column=0, sticky="w")
        ttk.Label(transfer, text="Passphrase:").grid(
            row=0, column=1, sticky="w", padx=(12, 4))
        ttk.Entry(transfer, textvariable=self.encryption_passphrase,
                  show="*", width=24).grid(row=0, column=2, sticky="w")
        ttk.Checkbutton(transfer, text="Compress before encryption", variable=self.compression_enabled).grid(
            row=1, column=0, sticky="w", pady=(6, 0))
        ttk.Label(transfer, text="Bandwidth limit (Mbps, 0 = unlimited):").grid(
            row=1, column=1, columnspan=2, sticky="w", pady=(6, 0))
        ttk.Entry(transfer, textvariable=self.bandwidth_mbps, width=8).grid(
            row=1, column=3, sticky="w", pady=(6, 0))
        ttk.Label(transfer, text="Chunk (KB):").grid(
            row=2, column=0, sticky="w", pady=(6, 0))
        self.chunk_entry = ttk.Entry(
            transfer, textvariable=self.chunk_kb, width=8)
        self.chunk_entry.grid(
            row=2, column=1, sticky="w", pady=(6, 0))
        ttk.Label(transfer, text="Parallel workers (1-32):").grid(
            row=2, column=2, sticky="w", pady=(6, 0))
        self.worker_entry = ttk.Entry(
            transfer, textvariable=self.worker_count, width=8)
        self.worker_entry.grid(
            row=2, column=3, sticky="w", pady=(6, 0))
        ttk.Checkbutton(
            transfer,
            text="Auto-tune from CPU / memory (effective settings appear in log)",
            variable=self.auto_tune,
            command=self._apply_transfer_tuning_state,
        ).grid(row=3, column=0, columnspan=4, sticky="w", pady=(6, 0))

        log_settings = ttk.LabelFrame(
            config_tab, text="Log Settings", padding=8)
        log_settings.grid(row=5, column=0, columnspan=3,
                          sticky="ew", pady=(0, 8))
        ttk.Label(log_settings, text="Master log path:").grid(
            row=0, column=0, sticky="w")
        ttk.Entry(log_settings, textvariable=self.master_log_path, width=40).grid(
            row=0, column=1, sticky="ew", padx=(4, 0))
        ttk.Label(log_settings, text="Log cutoff size (MB):").grid(
            row=1, column=0, sticky="w", pady=(6, 0))
        ttk.Entry(log_settings, textvariable=self.log_cutoff_mb, width=8).grid(
            row=1, column=1, sticky="w", pady=(6, 0))
        ttk.Label(log_settings, text="Backup count:").grid(
            row=2, column=0, sticky="w", pady=(6, 0))
        ttk.Entry(log_settings, textvariable=self.log_backup_count, width=8).grid(
            row=2, column=1, sticky="w", pady=(6, 0))

        buttons = ttk.Frame(config_tab)
        buttons.grid(row=6, column=0, columnspan=3, sticky="ew", pady=8)
        self.start_button = ttk.Button(
            buttons, text="▶  Start Sync", command=self.start, style="Start.TButton")
        self.start_button.pack(side="left")
        self.stop_button = ttk.Button(
            buttons, text="■  Stop", command=self.stop, state="disabled", style="Stop.TButton")
        self.stop_button.pack(side="left", padx=8)

        status_frame = ttk.LabelFrame(
            config_tab, text="Sync Status", padding=10)
        status_frame.grid(row=7, column=0, columnspan=3, sticky="ew")
        ttk.Label(status_frame, text="Status:").grid(
            row=0, column=0, sticky="w")
        ttk.Label(status_frame, textvariable=self.status_text, font=(
            "Segoe UI", 10, "bold")).grid(row=0, column=1, sticky="w")
        ttk.Label(status_frame, text="Load type:").grid(
            row=1, column=0, sticky="w")
        ttk.Label(status_frame, textvariable=self.load_type_text).grid(
            row=1, column=1, sticky="w")

        cards = ttk.Frame(dashboard_tab)
        cards.pack(fill="x")
        cards.columnconfigure((0, 1, 2), weight=1)
        self._metric_card(cards, 0, "Sync Status", self.status_text)
        self._metric_card(cards, 1, "Load Type", self.load_type_text)
        self._metric_card(cards, 2, "Duration", self.duration_text)

        counts = ttk.LabelFrame(
            dashboard_tab, text="Folder and File Counts", padding=12)
        counts.pack(fill="x", pady=(12, 8))
        counts.columnconfigure((0, 1), weight=1)
        self._count_row(counts, 0, "Source folders", self.source_folders_text)
        self._count_row(counts, 1, "Source files", self.source_files_text)
        self._count_row(counts, 2, "Target folders", self.target_folders_text)
        self._count_row(counts, 3, "Target files", self.target_files_text)

        activity = ttk.LabelFrame(
            dashboard_tab, text="Latest Cycle", padding=12)
        activity.pack(fill="x")
        activity.columnconfigure((0, 1), weight=1)
        self._count_row(activity, 0, "Created / Updated", self.copied_text)
        self._count_row(activity, 1, "Deleted", self.deleted_text)
        ttk.Label(activity, text="Last run:").grid(
            row=2, column=0, sticky="w", pady=4)
        ttk.Label(activity, textvariable=self.last_run_text).grid(
            row=2, column=1, sticky="w", pady=4)

        log_frame = ttk.LabelFrame(logs_tab, text="Activity log", padding=6)
        log_frame.pack(fill="both", expand=True)
        self.log_text = tk.Text(log_frame, height=20,
                                state="disabled", wrap="word")
        scrollbar = ttk.Scrollbar(
            log_frame, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scrollbar.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        log_controls = ttk.Frame(logs_tab)
        log_controls.pack(fill="x", pady=(0, 8))
        ttk.Label(log_controls, text="Master log path:").pack(side="left")
        ttk.Entry(log_controls, textvariable=self.master_log_path).pack(
            side="left", fill="x", expand=True, padx=8)
        ttk.Button(log_controls, text="Browse", style="Browse.TButton",
                   command=lambda: self._browse_log_directory()).pack(side="left")
        ttk.Label(log_controls, text="Cutoff (MB):").pack(
            side="left", padx=(12, 4))
        ttk.Entry(log_controls, textvariable=self.log_cutoff_mb,
                  width=8).pack(side="left")
        ttk.Label(log_controls, text="Backup count:").pack(
            side="left", padx=(12, 4))
        ttk.Entry(log_controls, textvariable=self.log_backup_count,
                  width=8).pack(side="left")

        log_actions = ttk.Frame(logs_tab)
        log_actions.pack(fill="x", pady=(0, 8))
        ttk.Button(log_actions, text="Open Log File",
                   command=self._open_log_file).pack(side="left")
        ttk.Button(log_actions, text="Open Log Folder",
                   command=self._open_log_folder).pack(side="left", padx=8)

    def _metric_card(self, parent, column, title, variable) -> None:
        card = ttk.LabelFrame(parent, text=title, padding=10)
        card.grid(row=0, column=column, sticky="nsew", padx=4)
        ttk.Label(card, textvariable=variable, font=(
            "Segoe UI", 12, "bold"), anchor="center").pack(fill="x")

    def _count_row(self, parent, row, label, variable) -> None:
        ttk.Label(parent, text=label).grid(
            row=row, column=0, sticky="w", pady=4)
        ttk.Label(parent, textvariable=variable, font=("Segoe UI", 10, "bold")).grid(
            row=row, column=1, sticky="e", pady=4)

    def _path_row(self, parent, label, variable, row, browse=False) -> None:
        ttk.Label(parent, text=label, background="#FFFFFF", foreground="#5B6680").grid(
            row=row, column=0, sticky="w", padx=(0, 8), pady=3)
        entry = ttk.Entry(parent, textvariable=variable)
        entry.grid(row=row, column=1, sticky="ew", padx=(0, 8), pady=3)
        parent.columnconfigure(1, weight=1)
        if browse:
            ttk.Button(parent, text="Browse", style="Browse.TButton",
                       command=lambda: self._browse(variable)).grid(row=row, column=2)

    def _apply_transfer_tuning_state(self) -> None:
        state = "disabled" if self.auto_tune.get() else "normal"
        self.chunk_entry.configure(state=state)
        self.worker_entry.configure(state=state)

    def _browse(self, variable: tk.StringVar) -> None:
        path = filedialog.askdirectory()
        if path:
            variable.set(path)

    def _browse_log_directory(self) -> None:
        path = filedialog.askdirectory()
        if path:
            self.master_log_path.set(path)

    def _get_master_log_file(self) -> Path:
        master = self.master_log_path.get().strip()
        if master:
            directory = Path(master)
        elif self.source_path.get().strip():
            directory = Path(resolve_path(self.source_server.get(
            ), self.source_port.get(), self.source_path.get()))
        else:
            directory = Path.cwd()
        directory.mkdir(parents=True, exist_ok=True)
        return directory / "sync_audit.jsonl"

    def _open_log_file(self) -> None:
        log_file = self._get_master_log_file()
        if not log_file.exists():
            log_file.write_text("", encoding="utf-8")
        os.startfile(str(log_file))

    def _open_log_folder(self) -> None:
        folder = self._get_master_log_file().parent
        os.startfile(str(folder))

    def _write_log(self, message: str) -> None:
        self.log_queue.put(message)

    def _drain_logs(self) -> None:
        while True:
            try:
                message = self.log_queue.get_nowait()
            except queue.Empty:
                break
            self.log_text.configure(state="normal")
            self.log_text.insert("end", message + "\n")
            self.log_text.see("end")
            self.log_text.configure(state="disabled")

        while True:
            try:
                result = self.result_queue.get_nowait()
            except queue.Empty:
                break
            self._update_result(result)

        self.root.after(100, self._drain_logs)

    def _write_result(self, result: SyncResult) -> None:
        self.result_queue.put(result)

    def _update_result(self, result: SyncResult) -> None:
        self.status_text.set(result.status)
        self.load_type_text.set(result.load_type)
        self.duration_text.set(f"{result.duration_seconds:.3f} s")
        self.source_files_text.set(str(result.source_files))
        self.source_folders_text.set(str(result.source_folders))
        self.target_files_text.set(str(result.target_files))
        self.target_folders_text.set(str(result.target_folders))
        self.copied_text.set(str(result.copied))
        self.deleted_text.set(str(result.deleted))
        self.last_run_text.set(
            datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))

    def start(self) -> None:
        try:
            interval = float(self.interval.get())
            if interval < 0.5:
                raise ValueError("Sync interval must be at least 0.5 seconds.")
        except ValueError as exc:
            messagebox.showerror("Invalid interval", str(exc))
            return

        source = resolve_path(self.source_server.get(),
                              self.source_port.get(), self.source_path.get())
        target = resolve_path(self.target_server.get(),
                              self.target_port.get(), self.target_path.get())
        if is_url(source):
            messagebox.showerror(
                "Invalid source",
                "Source must be a local folder or UNC path.")
            return
        if is_url(target):
            try:
                target = normalize_github_url(target)
            except ValueError as exc:
                messagebox.showerror("Invalid GitHub target", str(exc))
                return
        if not source or not target:
            messagebox.showerror(
                "Missing path", "Enter both source and target folders.")
            return

        try:
            bandwidth = float(self.bandwidth_mbps.get())
            chunk_kb = int(self.chunk_kb.get())
            workers = int(self.worker_count.get())
            if bandwidth < 0:
                raise ValueError("Bandwidth limit cannot be negative.")
            if chunk_kb < 64:
                raise ValueError("Chunk size must be at least 64 KB.")
            if workers < 1 or workers > 32:
                raise ValueError(
                    "Parallel workers must be between 1 and 32.")
        except ValueError as exc:
            messagebox.showerror("Invalid transfer settings", str(exc))
            return

        if self.encryption_enabled.get() and not self.encryption_passphrase.get():
            messagebox.showerror(
                "Encryption passphrase", "Enter a passphrase to enable encrypted transfer staging.")
            return

        raw_exclusions = self.exclusions_text.get().replace("\n", ",")
        exclusions = tuple(item.strip()
                           for item in raw_exclusions.split(",") if item.strip())

        try:
            cutoff_mb = int(self.log_cutoff_mb.get())
            backup_count = int(self.log_backup_count.get())
            if cutoff_mb < 1:
                raise ValueError("Log cutoff must be at least 1 MB.")
            if backup_count < 1:
                raise ValueError("Backup count must be at least 1.")
        except ValueError as exc:
            messagebox.showerror("Invalid log settings", str(exc))
            return

        config = SyncConfig(
            source=source,
            target=target,
            source_server=self.source_server.get().strip(),
            source_port=self.source_port.get().strip(),
            target_server=self.target_server.get().strip(),
            target_port=self.target_port.get().strip(),
            delete_removed=self.delete_removed.get(),
            interval=interval,
            encryption_enabled=self.encryption_enabled.get(),
            encryption_passphrase=self.encryption_passphrase.get().strip(),
            compression_enabled=self.compression_enabled.get(),
            bandwidth_mbps=bandwidth,
            chunk_kb=chunk_kb,
            worker_count=workers,
            auto_tune=self.auto_tune.get(),
            exclusions=exclusions,
            master_log_path=self.master_log_path.get().strip(),
            log_cutoff_mb=cutoff_mb,
            log_backup_count=backup_count,
        )
        save_config({
            "source": source,
            "target": target,
            "source_server": self.source_server.get().strip(),
            "source_port": self.source_port.get().strip(),
            "target_server": self.target_server.get().strip(),
            "target_port": self.target_port.get().strip(),
            "interval": interval,
            "delete_removed": self.delete_removed.get(),
            "exclusions": list(exclusions),
            "encryption_enabled": self.encryption_enabled.get(),
            "encryption_passphrase": self.encryption_passphrase.get().strip(),
            "bandwidth_mbps": bandwidth,
            "chunk_kb": chunk_kb,
            "worker_count": workers,
            "auto_tune": self.auto_tune.get(),
            "compression_enabled": self.compression_enabled.get(),
            "master_log_path": self.master_log_path.get().strip(),
            "log_cutoff_mb": cutoff_mb,
            "log_backup_count": backup_count,
        })
        self.engine = SyncEngine(config, self._write_log, self._write_result)
        if self.worker is not None and self.worker.is_alive():
            messagebox.showinfo(
                "Sync already running", "Stop the current synchronization before starting again.")
            return
        self.worker = threading.Thread(
            target=self._run_worker, name="FolderSyncWorker", daemon=True)
        self.worker.start()
        self.start_button.configure(state="disabled")
        self.stop_button.configure(state="normal")
        self.status_text.set("Running")
        self._write_log(f"Starting sync: {source} -> {target}")

    def stop(self) -> None:
        if self.engine:
            self.engine.stop()
        self.start_button.configure(state="normal")
        self.stop_button.configure(state="disabled")
        self.status_text.set("Stopped")

    def _run_worker(self) -> None:
        try:
            self.engine.run_forever()
        except Exception as exc:
            self._write_log(f"WORKER_ERROR: {type(exc).__name__}: {exc}")
            self.result_queue.put(SyncResult(status=f"Error: {exc}"))

    def _configure_theme(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass

        style.configure(".", background="#F3F7FC",
                        foreground="#17233C", font=("Segoe UI", 10))
        style.configure("TFrame", background="#F3F7FC")
        style.configure("TLabelframe", background="#FFFFFF",
                        foreground="#4F46E5", borderwidth=1, relief="solid")
        style.configure("TLabelframe.Label", background="#FFFFFF",
                        foreground="#4F46E5", font=("Segoe UI", 10, "bold"))
        style.configure("TLabel", background="#FFFFFF", foreground="#25324A")
        style.configure("TEntry", fieldbackground="#FFFFFF",
                        borderwidth=1, padding=6)
        style.map("TEntry", bordercolor=[("focus", "#6366F1")])
        style.configure("TNotebook", background="#F3F7FC", borderwidth=0)
        style.configure("TNotebook.Tab", background="#E8EEF7", foreground="#42526B", padding=(
            18, 10), font=("Segoe UI", 10, "bold"))
        style.map("TNotebook.Tab", background=[
                  ("selected", "#FFFFFF")], foreground=[("selected", "#4F46E5")])

        style.configure("Start.TButton", background="#4F46E5", foreground="#FFFFFF",
                        borderwidth=0, padding=(18, 9), font=("Segoe UI", 10, "bold"))
        style.map("Start.TButton", background=[
                  ("active", "#6366F1"), ("disabled", "#CBD5E1")])
        style.configure("Stop.TButton", background="#EF4444", foreground="#FFFFFF",
                        borderwidth=0, padding=(18, 9), font=("Segoe UI", 10, "bold"))
        style.map("Stop.TButton", background=[
                  ("active", "#DC2626"), ("disabled", "#CBD5E1")])
        style.configure("Browse.TButton", background="#E8EEF7",
                        foreground="#334155", borderwidth=0, padding=(10, 6))


def run_app() -> None:
    root = tk.Tk()
    app = FolderSyncApp(root)

    installed = get_installed_license()
    valid, message = validate_license(installed)
    if not valid:
        root.withdraw()
        activate = tk.Toplevel()
        activate.title("Folder Sync Tool - License Activation")
        activate.geometry("620x260")
        ttk.Label(activate, text="License activation required",
                  font=("Segoe UI", 14, "bold")).pack(pady=(16, 8))
        ttk.Label(activate, text="Enter the server-count license key provided by the administrator.").pack(
            pady=4)
        license_value = tk.StringVar()
        ttk.Entry(activate, textvariable=license_value,
                  width=70).pack(padx=20, pady=8)

        def activate_license():
            ok, result = install_license(license_value.get())
            if ok:
                messagebox.showinfo("License activated", result)
                activate.destroy()
                root.deiconify()
            else:
                messagebox.showerror("License rejected", result)

        ttk.Button(activate, text="Activate License",
                   command=activate_license).pack(pady=10)
        activate.protocol("WM_DELETE_WINDOW", activate.destroy)
        activate.wait_window()
        if not validate_license(get_installed_license())[0]:
            root.destroy()
            return

    root.mainloop()
