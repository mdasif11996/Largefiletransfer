# GTransfer

**Transfer large files from anywhere to anywhere using Gmail & Git Web Links.**

GTransfer splits arbitrarily large files into verified, optionally compressed and AES-256-GCM encrypted chunks safely under Gmail's 25 MB limit (default 16 MiB) and Git host limits, then delivers and reassembles them from anywhere via:

1. **Gmail SMTP / IMAP (App Password)** — Send to any email address, or save to your own Gmail/Drafts to pick up from another device anywhere in the world.
2. **Gmail API (OAuth 2.0)** — Native Google OAuth 2.0 (`credentials.json` / `token.json`) with threaded messages & drafts.
3. **Git Transport + Shareable Web Link** — Push chunked transfers to an isolated `gtransfer/<id>` Git branch, generate a clickable **Web Link** (compatible with GitHub Pages in `docs/`), and optionally email the link via Gmail.

---

## Features

- **Streaming Chunking & Reassembly**: Handles multi-GB files with low memory usage and full-file + per-chunk **SHA-256** verification.
- **Zero-Knowledge Encryption**: Optional **AES-256-GCM** encryption (PBKDF2-HMAC-SHA256, 200k iterations, per-chunk AAD binding) + optional **Gzip** compression.
- **Resume Support**: Already-downloaded verified chunks are skipped automatically if a download is interrupted.
- **Web App + Rich CLI**: Drag-and-drop FastAPI Web UI (`gtransfer serve`) and full terminal CLI (`gtransfer send`, `gtransfer receive`, `gtransfer list`).
- **Git as Web Link (`docs/`)**: Deploy `docs/` via **GitHub Pages** to get a static web receiver (`https://<user>.github.io/<repo>/?git=...&transfer=...`) that downloads, decrypts (Web Crypto API), decompresses, and verifies public GitHub/GitLab transfers directly in the browser — no backend needed!

---

## Quickstart

### 1. Install

```bash
python -m venv .venv
# Windows:
.venv\Scripts\activate
# macOS/Linux:
# source .venv/bin/activate

pip install -r requirements.txt
pip install -e .
```

### 2. Launch Web UI

```bash
gtransfer serve --host 127.0.0.1 --port 8787
```

Open `http://127.0.0.1:8787` in your browser. (Use `--host 0.0.0.0` or a tunnel if accessing from another device.)

---

## Authentication Setup

### Option A: Gmail App Password (SMTP + IMAP — Easiest)

1. Enable 2-Step Verification on your Google Account.
2. Create an App Password in Google Account Security settings.
3. Configure via CLI or Web UI **Settings**:

```bash
gtransfer auth smtp --email you@gmail.com
```

### Option B: Gmail API (OAuth 2.0)

1. Create OAuth 2.0 Client ID (Desktop App) in Google Cloud Console with the Gmail API enabled and download `credentials.json`.
2. Authorize via CLI or upload `credentials.json` in Web UI **Settings**:

```bash
gtransfer auth oauth --credentials path/to/credentials.json
```

### Option C: Git + Web Link ("Git too")

1. Create a Git repository (e.g., on GitHub/GitLab/Gitea) for transfers.
2. *(Optional for Web Link)* Enable **GitHub Pages** from the `docs/` folder of this repo so your Web Link is live at `https://<your-username>.github.io/<repo-name>`.
3. Configure via CLI or Web UI **Settings**:

```bash
gtransfer auth git \
  --repo https://github.com/youruser/transfers.git \
  --token ghp_your_token \
  --web-url https://youruser.github.io/largefiletransfer
```

---

## CLI Usage

```bash
# Send via Gmail SMTP to a recipient (encrypted + compressed)
gtransfer send ./big-archive.zip --to friend@gmail.com --mode gmail_smtp --password "secret" --compress

# Save to your own Gmail Drafts (pick up from another computer anywhere)
gtransfer send ./backup.tar.gz --mode gmail_api --drafts

# Push to Git and email the clickable Git Web Link via Gmail
gtransfer send ./dataset.bin --mode git --to friend@gmail.com --password "secret"

# List transfers
gtransfer list --mode gmail_smtp
gtransfer list --mode git

# Receive by Transfer ID, Git URL, or Shareable Web Link
gtransfer receive gt_20261208_a1b2c3d4 --out ./downloads --password "secret"
gtransfer receive "https://youruser.github.io/largefiletransfer/?git=https://github.com/youruser/transfers.git&transfer=gt_20261208_a1b2c3d4" --out ./downloads --password "secret"
```

---

## Running Tests

```bash
pytest -v
```
