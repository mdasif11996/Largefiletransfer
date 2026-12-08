"""Integration tests for FastAPI Web UI & API endpoints plus GitHub Pages docs sync."""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

from fastapi.testclient import TestClient

from gtransfer.web.app import STATIC_DIR, create_app


def test_docs_mirror_matches_static() -> None:
    docs_dir = Path(__file__).resolve().parent.parent / "docs"
    for fname in ("index.html", "styles.css", "app.js"):
        assert (docs_dir / fname).read_text(encoding="utf-8") == (STATIC_DIR / fname).read_text(
            encoding="utf-8"
        ), f"docs/{fname} is out of sync with gtransfer/web/static/{fname}"


def test_web_app_config_and_git_transfer_flow(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("GTRANSFER_HOME", str(tmp_path / "home"))
    bare_repo = tmp_path / "web_remote.git"
    subprocess.run(["git", "init", "--bare", str(bare_repo)], check=True, capture_output=True)

    app = create_app()
    client = TestClient(app)

    assert client.get("/api/health").json()["status"] == "ok"
    assert client.get("/").status_code == 200
    assert client.get("/styles.css").status_code == 200
    assert client.get("/app.js").status_code == 200

    # Save config & ensure secrets are masked
    res = client.post(
        "/api/config",
        json={
            "gmail_email": "tester@gmail.com",
            "gmail_app_password": "secret-app-password",
            "git_repo_url": str(bare_repo),
            "public_web_url": "https://tester.github.io/largefiletransfer",
        },
    )
    assert res.status_code == 200
    cfg_data = res.json()
    assert cfg_data["gmail_email"] == "tester@gmail.com"
    assert cfg_data["gmail_app_password"] == "********"
    assert cfg_data["has_app_password"] is True

    # Upload & send via Git transport
    payload = os.urandom(95_000)
    send_res = client.post(
        "/api/transfers/send",
        files={"file": ("hello.bin", payload, "application/octet-stream")},
        data={
            "mode": "git",
            "password": "web-pw",
            "compress": "true",
            "chunk_size_mb": "1",
        },
    )
    assert send_res.status_code == 200
    send_job_id = send_res.json()["job_id"]

    manifest = None
    for _ in range(40):
        j = client.get(f"/api/jobs/{send_job_id}").json()
        if j["status"] == "completed":
            manifest = j["manifest"]
            break
        assert j["status"] != "error", j
        time.sleep(0.1)
    assert manifest is not None
    assert "tester.github.io/largefiletransfer" in manifest["web_link"]

    # List deliveries
    list_res = client.get("/api/transfers?mode=git")
    assert list_res.status_code == 200
    assert len(list_res.json()["transfers"]) == 1

    # Receive via Web Link
    rec_res = client.post(
        "/api/transfers/receive",
        json={"transfer_ref": manifest["web_link"], "mode": "auto", "password": "web-pw"},
    )
    assert rec_res.status_code == 200
    rec_job_id = rec_res.json()["job_id"]

    dl_url = None
    for _ in range(40):
        j = client.get(f"/api/jobs/{rec_job_id}").json()
        if j["status"] == "completed":
            dl_url = j["download_url"]
            break
        assert j["status"] != "error", j
        time.sleep(0.1)
    assert dl_url is not None

    dl_res = client.get(dl_url)
    assert dl_res.status_code == 200
    assert dl_res.content == payload
