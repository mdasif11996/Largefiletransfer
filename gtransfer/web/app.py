"""FastAPI backend for GTransfer Web UI."""

from __future__ import annotations

import json
import secrets
import shutil
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from gtransfer import __version__
from gtransfer.chunker import sanitize_filename
from gtransfer.config import GTransferConfig, load_config, save_config
from gtransfer.service import TransferService
from gtransfer.transports.gmail_api import GmailAPITransport

STATIC_DIR = Path(__file__).parent / "static"


@dataclass
class JobState:
    job_id: str
    kind: str  # "send" | "receive"
    status: str = "queued"  # queued | running | completed | error
    stage: str = "queued"
    done: int = 0
    total: int = 1
    message: str = "Queued"
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    manifest: Optional[dict] = None
    file_path: Optional[str] = None
    download_url: Optional[str] = None
    error: Optional[str] = None


class ConfigUpdate(BaseModel):
    gmail_email: Optional[str] = None
    gmail_app_password: Optional[str] = None
    smtp_host: Optional[str] = None
    smtp_port: Optional[int] = None
    imap_host: Optional[str] = None
    imap_port: Optional[int] = None
    git_repo_url: Optional[str] = None
    git_token: Optional[str] = None
    git_branch_prefix: Optional[str] = None
    public_web_url: Optional[str] = None
    default_chunk_size_mb: Optional[int] = None


class ReceiveRequest(BaseModel):
    transfer_ref: str
    mode: str = "auto"
    password: Optional[str] = None
    git_repo: Optional[str] = None
    git_token: Optional[str] = None


def create_app() -> FastAPI:
    app = FastAPI(title="GTransfer", version=__version__)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    jobs: Dict[str, JobState] = {}
    jobs_lock = threading.Lock()

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", response_class=HTMLResponse)
    def index():
        index_file = STATIC_DIR / "index.html"
        if not index_file.is_file():
            return HTMLResponse("<h1>GTransfer</h1><p>Static UI missing.</p>")
        return HTMLResponse(index_file.read_text(encoding="utf-8"))

    @app.get("/styles.css")
    def static_css():
        return FileResponse(path=str(STATIC_DIR / "styles.css"), media_type="text/css")

    @app.get("/app.js")
    def static_js():
        return FileResponse(path=str(STATIC_DIR / "app.js"), media_type="application/javascript")

    @app.get("/api/health")
    def health():
        return {"status": "ok", "version": __version__, "mode": "server"}

    @app.get("/api/config")
    def get_config():
        return load_config().to_safe_dict()

    @app.post("/api/config")
    def update_config(payload: ConfigUpdate):
        cfg = load_config()
        if payload.gmail_email is not None:
            cfg.gmail_email = payload.gmail_email.strip()
        if payload.gmail_app_password is not None and payload.gmail_app_password not in {"", "********"}:
            cfg.gmail_app_password = payload.gmail_app_password.strip()
        if payload.smtp_host is not None:
            cfg.smtp_host = payload.smtp_host.strip()
        if payload.smtp_port is not None:
            cfg.smtp_port = payload.smtp_port
        if payload.imap_host is not None:
            cfg.imap_host = payload.imap_host.strip()
        if payload.imap_port is not None:
            cfg.imap_port = payload.imap_port
        if payload.git_repo_url is not None:
            cfg.git_repo_url = payload.git_repo_url.strip()
        if payload.git_token is not None and payload.git_token not in {"", "********"}:
            cfg.git_token = payload.git_token.strip()
        if payload.git_branch_prefix is not None:
            cfg.git_branch_prefix = payload.git_branch_prefix.strip() or "gtransfer"
        if payload.public_web_url is not None:
            cfg.public_web_url = payload.public_web_url.strip()
        if payload.default_chunk_size_mb is not None and 1 <= payload.default_chunk_size_mb <= 18:
            cfg.default_chunk_size = payload.default_chunk_size_mb * 1024 * 1024
        save_config(cfg)
        return cfg.to_safe_dict()

    @app.post("/api/auth/oauth/credentials")
    async def upload_oauth_credentials(file: UploadFile = File(...)):
        cfg = load_config()
        raw = await file.read()
        try:
            json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Invalid JSON credentials file: {exc}")
        dest = cfg.resolved_credentials_path()
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw)
        return {"ok": True, "path": str(dest)}

    @app.post("/api/auth/oauth/authorize")
    def authorize_oauth():
        cfg = load_config()
        transport = GmailAPITransport(cfg)
        try:
            transport.get_credentials(interactive=True)
            email_addr = transport.get_profile_email()
            return {"ok": True, "email": email_addr}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/transfers")
    def list_transfers(mode: str = "gmail_smtp", limit: int = 20, git_repo: Optional[str] = None):
        cfg = load_config()
        svc = TransferService(cfg)
        try:
            items = svc.list_transfers(mode=mode, limit=limit, git_repo=git_repo)
            return {"transfers": [asdict(item) for item in items]}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/transfers/send")
    async def send_transfer(
        file: UploadFile = File(...),
        mode: str = Form("gmail_smtp"),
        recipient: str = Form(""),
        password: str = Form(""),
        compress: bool = Form(False),
        chunk_size_mb: int = Form(16),
        note: str = Form(""),
        drafts_only: bool = Form(False),
        git_repo: str = Form(""),
        git_token: str = Form(""),
        public_web_url: str = Form(""),
    ):
        cfg = load_config()
        job_id = secrets.token_hex(6)
        upload_dir = cfg.resolved_work_dir() / "web_uploads" / job_id
        upload_dir.mkdir(parents=True, exist_ok=True)
        safe_name = sanitize_filename(file.filename or "upload.bin")
        saved_path = upload_dir / safe_name

        # Stream upload to disk so multi-GB files don't exhaust memory
        with saved_path.open("wb") as out:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                out.write(chunk)

        job = JobState(job_id=job_id, kind="send", status="running", stage="queued", message="Starting transfer")
        with jobs_lock:
            jobs[job_id] = job

        def _worker():
            svc = TransferService(load_config())

            def _prog(stage: str, done: int, total: int, msg: str):
                with jobs_lock:
                    job.stage = stage
                    job.done = done
                    job.total = max(total, 1)
                    job.message = msg

            try:
                manifest = svc.send_file(
                    saved_path,
                    mode=mode,
                    recipient=recipient,
                    password=password or None,
                    compress=compress,
                    chunk_size=max(1, min(chunk_size_mb, 18)) * 1024 * 1024,
                    note=note,
                    drafts_only=drafts_only,
                    git_repo=git_repo or None,
                    git_token=git_token or None,
                    public_web_url=public_web_url or None,
                    progress_cb=_prog,
                )
                with jobs_lock:
                    job.status = "completed"
                    job.stage = "completed"
                    job.done = job.total
                    job.message = f"Transfer {manifest.transfer_id} completed"
                    job.manifest = json.loads(manifest.to_json())
            except Exception as exc:
                with jobs_lock:
                    job.status = "error"
                    job.stage = "error"
                    job.error = str(exc)
                    job.message = str(exc)
            finally:
                shutil.rmtree(upload_dir, ignore_errors=True)

        threading.Thread(target=_worker, daemon=True).start()
        return {"job_id": job_id}

    @app.post("/api/transfers/receive")
    def receive_transfer(req: ReceiveRequest):
        cfg = load_config()
        job_id = secrets.token_hex(6)
        out_dir = cfg.resolved_work_dir() / "web_downloads" / job_id
        out_dir.mkdir(parents=True, exist_ok=True)

        job = JobState(job_id=job_id, kind="receive", status="running", stage="queued", message="Starting download")
        with jobs_lock:
            jobs[job_id] = job

        def _worker():
            svc = TransferService(load_config())

            def _prog(stage: str, done: int, total: int, msg: str):
                with jobs_lock:
                    job.stage = stage
                    job.done = done
                    job.total = max(total, 1)
                    job.message = msg

            try:
                final_path, manifest = svc.receive_file(
                    req.transfer_ref,
                    out_dir,
                    mode=req.mode,
                    password=req.password or None,
                    git_repo=req.git_repo or None,
                    git_token=req.git_token or None,
                    progress_cb=_prog,
                )
                with jobs_lock:
                    job.status = "completed"
                    job.stage = "completed"
                    job.done = job.total
                    job.message = f"Ready to download {final_path.name}"
                    job.file_path = str(final_path)
                    job.download_url = f"/api/downloads/{job_id}"
                    job.manifest = json.loads(manifest.to_json())
            except Exception as exc:
                with jobs_lock:
                    job.status = "error"
                    job.stage = "error"
                    job.error = str(exc)
                    job.message = str(exc)

        threading.Thread(target=_worker, daemon=True).start()
        return {"job_id": job_id}

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str):
        with jobs_lock:
            job = jobs.get(job_id)
            if not job:
                raise HTTPException(status_code=404, detail="Job not found")
            data = asdict(job)
            data.pop("file_path", None)
            return data

    @app.get("/api/downloads/{job_id}")
    def download_result(job_id: str):
        with jobs_lock:
            job = jobs.get(job_id)
            if not job or job.status != "completed" or not job.file_path:
                raise HTTPException(status_code=404, detail="Download not ready")
            fpath = Path(job.file_path)
        if not fpath.is_file():
            raise HTTPException(status_code=404, detail="File no longer on disk")
        return FileResponse(path=str(fpath), filename=fpath.name, media_type="application/octet-stream")

    return app


app = create_app()
