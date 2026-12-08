"""End-to-end tests for Git transport and Shareable Web Link parsing."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from gtransfer.config import GTransferConfig
from gtransfer.service import TransferService
from gtransfer.transports.git_transport import parse_git_source


def test_parse_git_source_variants() -> None:
    repo, branch, tid = parse_git_source(
        "https://alice.github.io/largefiletransfer/?git=https%3A%2F%2Fgithub.com%2Falice%2Ftransfers.git&branch=gtransfer%2Fgt_2026_1234&transfer=gt_2026_1234"
    )
    assert repo == "https://github.com/alice/transfers.git"
    assert branch == "gtransfer/gt_2026_1234"
    assert tid == "gt_2026_1234"

    repo2, branch2, tid2 = parse_git_source(
        "https://github.com/alice/transfers/tree/gtransfer/gt_2026_abcd/transfers/gt_2026_abcd"
    )
    assert repo2 == "https://github.com/alice/transfers.git"
    assert branch2 == "gtransfer/gt_2026_abcd"
    assert tid2 == "gt_2026_abcd"

    repo3, branch3, tid3 = parse_git_source(
        "https://github.com/alice/transfers/tree/gtransfer/gt_2026_xyz"
    )
    assert repo3 == "https://github.com/alice/transfers.git"
    assert branch3 == "gtransfer/gt_2026_xyz"
    assert tid3 == "gt_2026_xyz"

    repo4, branch4, tid4 = parse_git_source(
        "https://gitlab.com/alice/transfers/-/tree/gtransfer/gt_2026_gl/transfers/gt_2026_gl"
    )
    assert repo4 == "https://gitlab.com/alice/transfers.git"
    assert branch4 == "gtransfer/gt_2026_gl"
    assert tid4 == "gt_2026_gl"


def test_git_transport_end_to_end_bare_remote(tmp_path: Path) -> None:
    bare_repo = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", str(bare_repo)], check=True, capture_output=True)

    src = tmp_path / "big_payload.bin"
    payload = os.urandom(150_000)
    src.write_bytes(payload)

    cfg = GTransferConfig(
        git_repo_url=str(bare_repo),
        public_web_url="https://example.github.io/gtransfer",
        work_dir=str(tmp_path / "work"),
    )
    svc = TransferService(cfg)

    manifest = svc.send_file(
        src,
        mode="git",
        password="git-secret-pw",
        compress=True,
        chunk_size=50_000,
    )

    assert manifest.transport == "git"
    assert manifest.git_branch == f"gtransfer/{manifest.transfer_id}"
    assert "https://example.github.io/gtransfer/?" in manifest.web_link
    assert manifest.transfer_id in manifest.web_link

    listed = svc.list_transfers(mode="git")
    assert len(listed) == 1
    assert listed[0].transfer_id == manifest.transfer_id

    # Receive using the full shareable web link!
    out_dir = tmp_path / "downloads"
    restored, rec_manifest = svc.receive_file(
        manifest.web_link,
        out_dir,
        mode="auto",
        password="git-secret-pw",
    )
    assert restored.is_file()
    assert restored.read_bytes() == payload
    assert rec_manifest.file_sha256 == manifest.file_sha256
