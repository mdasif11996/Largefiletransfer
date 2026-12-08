"""Rich CLI for GTransfer."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import click
import uvicorn
from rich.console import Console
from rich.progress import BarColumn, Progress, SpinnerColumn, TextColumn
from rich.table import Table

from gtransfer import __version__
from gtransfer.chunker import human_size
from gtransfer.config import GTransferConfig, load_config, save_config
from gtransfer.service import TransferService
from gtransfer.transports.gmail_api import GmailAPITransport

console = Console()


@click.group()
@click.version_option(__version__)
def main() -> None:
    """GTransfer — Large file transfer from anywhere to anywhere using Gmail & Git."""


@main.group()
def auth() -> None:
    """Configure Gmail SMTP/IMAP, Gmail OAuth2, Git remote, and Web Link."""


@auth.command("smtp")
@click.option("--email", prompt="Gmail address", help="Your Gmail email address.")
@click.option("--app-password", prompt="Google App Password", hide_input=True, help="16-char Google App Password.")
def auth_smtp(email: str, app_password: str) -> None:
    """Save Gmail address & App Password for SMTP/IMAP transport."""
    cfg = load_config()
    cfg.gmail_email = email.strip()
    cfg.gmail_app_password = app_password.strip()
    path = save_config(cfg)
    console.print(f"[green]Saved SMTP/IMAP credentials[/green] to {path}")


@auth.command("oauth")
@click.option("--credentials", type=click.Path(exists=True, dir_okay=False), help="Path to Google OAuth credentials.json")
def auth_oauth(credentials: Optional[str]) -> None:
    """Authorize Gmail API using Google OAuth 2.0 credentials.json."""
    cfg = load_config()
    if credentials:
        cfg.oauth_credentials_path = str(Path(credentials).resolve())
        save_config(cfg)
    transport = GmailAPITransport(cfg)
    transport.get_credentials(interactive=True)
    addr = transport.get_profile_email()
    if addr and not cfg.gmail_email:
        cfg.gmail_email = addr
        save_config(cfg)
    console.print(f"[green]Authorized Gmail API OAuth2[/green] for [bold]{addr}[/bold]")


@auth.command("git")
@click.option("--repo", prompt="Git remote URL", help="Git remote URL (e.g., https://github.com/user/transfers.git)")
@click.option("--token", default="", help="Optional personal access token for private HTTPS remotes.")
@click.option("--web-url", default="", help="Public GTransfer Web App / GitHub Pages URL for shareable web links.")
def auth_git(repo: str, token: str, web_url: str) -> None:
    """Configure Git transport remote and shareable Web Link base URL."""
    cfg = load_config()
    cfg.git_repo_url = repo.strip()
    if token:
        cfg.git_token = token.strip()
    if web_url:
        cfg.public_web_url = web_url.strip()
    path = save_config(cfg)
    console.print(f"[green]Saved Git & Web Link config[/green] to {path}")


@main.command("send")
@click.argument("file_path", type=click.Path(exists=True, dir_okay=False))
@click.option("--to", "recipient", default="", help="Recipient email address (defaults to self if omitted).")
@click.option(
    "--mode",
    type=click.Choice(["gmail_smtp", "gmail_api", "git"], case_sensitive=False),
    default="gmail_smtp",
    show_default=True,
    help="Transport backend.",
)
@click.option("--password", default=None, help="Encrypt chunks with AES-256-GCM using this password.")
@click.option("--compress", is_flag=True, help="Gzip-compress chunks before sending.")
@click.option("--chunk-mb", type=click.IntRange(1, 18), default=16, show_default=True, help="Chunk size in MiB.")
@click.option("--drafts", is_flag=True, help="Save to Gmail Drafts instead of sending emails.")
@click.option("--git-repo", default=None, help="Git remote URL (when --mode git).")
@click.option("--git-token", default=None, help="Git access token (when --mode git).")
@click.option("--web-url", default=None, help="Base Web UI / GitHub Pages URL for generated Web Link.")
@click.option("--note", default="", help="Optional message included in the delivery email.")
def send_cmd(
    file_path: str,
    recipient: str,
    mode: str,
    password: Optional[str],
    compress: bool,
    chunk_mb: int,
    drafts: bool,
    git_repo: Optional[str],
    git_token: Optional[str],
    web_url: Optional[str],
    note: str,
) -> None:
    """Split and transfer FILE_PATH via Gmail or Git."""
    cfg = load_config()
    svc = TransferService(cfg)

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TextColumn("{task.completed}/{task.total}"),
        console=console,
    ) as progress:
        task_id = progress.add_task("Preparing transfer...", total=1)

        def _cb(stage: str, done: int, total: int, msg: str) -> None:
            progress.update(task_id, total=max(total, 1), completed=done, description=f"[{stage}] {msg}")

        manifest = svc.send_file(
            Path(file_path),
            mode=mode.lower(),
            recipient=recipient,
            password=password,
            compress=compress,
            chunk_size=chunk_mb * 1024 * 1024,
            note=note,
            drafts_only=drafts,
            git_repo=git_repo,
            git_token=git_token,
            public_web_url=web_url,
            progress_cb=_cb,
        )

    console.print(f"\n[bold green]Transfer complete![/bold green]")
    console.print(f"  Transfer ID : [cyan]{manifest.transfer_id}[/cyan]")
    console.print(f"  File        : {manifest.original_filename} ({human_size(manifest.total_size)})")
    console.print(f"  Parts       : {manifest.total_chunks}")
    console.print(f"  SHA-256     : [dim]{manifest.file_sha256}[/dim]")
    if manifest.web_link:
        console.print(f"  Web Link    : [link={manifest.web_link}]{manifest.web_link}[/link]")
    if manifest.git_repo:
        console.print(f"  Git Branch  : {manifest.git_repo} ({manifest.git_branch})")


@main.command("list")
@click.option(
    "--mode",
    type=click.Choice(["gmail_smtp", "gmail_api", "git"], case_sensitive=False),
    default="gmail_smtp",
    show_default=True,
)
@click.option("--limit", default=20, show_default=True)
@click.option("--git-repo", default=None)
def list_cmd(mode: str, limit: int, git_repo: Optional[str]) -> None:
    """List available GTransfer deliveries."""
    svc = TransferService(load_config())
    items = svc.list_transfers(mode=mode.lower(), limit=limit, git_repo=git_repo)
    table = Table(title=f"GTransfer Deliveries ({mode})")
    table.add_column("Transfer ID", style="cyan")
    table.add_column("File")
    table.add_column("Size", justify="right")
    table.add_column("Parts", justify="right")
    table.add_column("Encrypted")
    table.add_column("Created")
    for item in items:
        table.add_row(
            item.transfer_id,
            item.filename,
            human_size(item.total_size),
            str(item.total_chunks),
            "Yes" if item.encrypted else "No",
            item.created_at[:19],
        )
    console.print(table)


@main.command("receive")
@click.argument("transfer_ref")
@click.option("--out", "output_dir", type=click.Path(file_okay=False), default=".", show_default=True)
@click.option(
    "--mode",
    type=click.Choice(["auto", "gmail_smtp", "gmail_api", "git"], case_sensitive=False),
    default="auto",
    show_default=True,
)
@click.option("--password", default=None, help="Password if transfer is encrypted.")
@click.option("--git-repo", default=None)
@click.option("--git-token", default=None)
def receive_cmd(
    transfer_ref: str,
    output_dir: str,
    mode: str,
    password: Optional[str],
    git_repo: Optional[str],
    git_token: Optional[str],
) -> None:
    """Download, verify, and reassemble TRANSFER_REF (ID, Git URL, or Web Link)."""
    svc = TransferService(load_config())
    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TextColumn("{task.completed}/{task.total}"),
        console=console,
    ) as progress:
        task_id = progress.add_task("Resolving transfer...", total=1)

        def _cb(stage: str, done: int, total: int, msg: str) -> None:
            progress.update(task_id, total=max(total, 1), completed=done, description=f"[{stage}] {msg}")

        final_path, manifest = svc.receive_file(
            transfer_ref,
            Path(output_dir),
            mode=mode.lower(),
            password=password,
            git_repo=git_repo,
            git_token=git_token,
            progress_cb=_cb,
        )

    console.print(f"\n[bold green]Downloaded & verified![/bold green] -> [cyan]{final_path}[/cyan]")
    console.print(f"  SHA-256 verified: [dim]{manifest.file_sha256}[/dim]")


@main.command("serve")
@click.option("--host", default="127.0.0.1", show_default=True, help="Bind host (use 0.0.0.0 for LAN/anywhere).")
@click.option("--port", default=8787, show_default=True)
def serve_cmd(host: str, port: int) -> None:
    """Launch the GTransfer Web UI server."""
    console.print(f"[bold cyan]GTransfer Web UI[/bold cyan] running at http://{host}:{port}")
    uvicorn.run("gtransfer.web.app:app", host=host, port=port, reload=False)


if __name__ == "__main__":
    main()
