"""Time-limited, server-count license management for Folder Sync Tool."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import platform
import socket
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path


DATA_ROOT = Path(os.environ.get(
    "PROGRAMDATA", r"C:\ProgramData")) / "FolderSyncTool"
LICENSE_FILE = DATA_ROOT / "license.key"
REGISTRY_FILE = DATA_ROOT / "activations.json"
ISSUER_SECRET = "CHANGE_THIS_PRIVATE_SIGNING_SECRET_BEFORE_RELEASE"


def get_machine_id() -> str:
    """Deprecated compatibility alias; retain as a server activation fingerprint only."""
    return get_server_fingerprint()


def get_server_fingerprint() -> str:
    values = [socket.gethostname(), platform.platform(), hex(uuid.getnode())]
    try:
        result = subprocess.run(
            ["wmic", "csproduct", "get", "UUID"], capture_output=True, text=True, timeout=5)
        values.append(result.stdout.strip().replace("UUID", ""))
    except Exception:
        pass
    return hashlib.sha256("|".join(values).encode("utf-8")).hexdigest().upper()[:32]


def get_activation_registry() -> Path:
    configured = os.environ.get("FOLDER_SYNC_LICENSE_REGISTRY", "").strip()
    if configured:
        return Path(configured) / "activations.json"
    return REGISTRY_FILE


def issue_license(customer: str, server_limit: int, expiry: str, secret: str = ISSUER_SECRET) -> str:
    if server_limit < 1:
        raise ValueError("Server limit must be at least 1")
    payload = {
        "format": "FST-SERVER-LIMIT-1",
        "license_id": uuid.uuid4().hex.upper(),
        "customer": customer.strip(),
        "server_limit": int(server_limit),
        "expiry": expiry.strip(),
        "issued_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    raw = json.dumps(payload, sort_keys=True,
                     separators=(",", ":")).encode("utf-8")
    encoded = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    signature = hmac.new(secret.encode("utf-8"),
                         encoded.encode("ascii"), hashlib.sha256).digest()
    sig_text = base64.urlsafe_b64encode(signature).decode("ascii").rstrip("=")
    return f"FST2.{encoded}.{sig_text}"


def validate_license(license_text: str, secret: str = ISSUER_SECRET) -> tuple[bool, str]:
    try:
        parts = license_text.strip().split(".")
        if len(parts) != 3 or parts[0] != "FST2":
            if len(parts) == 3 and parts[0] == "FST1":
                return False, "Old machine-bound license detected. Generate and activate a server-count FST2 license."
            return False, "Invalid server license format"

        encoded, sig_text = parts[1], parts[2]
        raw = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
        payload = json.loads(raw.decode("utf-8"))

        signature = hmac.new(secret.encode("utf-8"),
                             encoded.encode("ascii"), hashlib.sha256).digest()
        supplied = base64.urlsafe_b64decode(
            sig_text + "=" * (-len(sig_text) % 4))
        if not hmac.compare_digest(signature, supplied):
            return False, "License signature is invalid"

        expiry = datetime.strptime(
            payload["expiry"], "%Y-%m-%d").replace(tzinfo=timezone.utc)
        if datetime.now(timezone.utc) >= expiry:
            return False, "License expired"

        server_limit = int(payload["server_limit"])
        if server_limit < 1:
            return False, "License server limit is invalid"

        registry_path = get_activation_registry()
        registry_path.parent.mkdir(parents=True, exist_ok=True)
        activations: dict[str, str] = {}
        if registry_path.exists():
            activations = json.loads(
                registry_path.read_text(encoding="utf-8") or "{}")

        license_id = payload["license_id"]
        server_id = get_server_fingerprint()
        license_servers = activations.get(license_id, {})
        if isinstance(license_servers, str):
            license_servers = {}

        if server_id not in license_servers:
            if len(license_servers) >= server_limit:
                return False, f"Server limit reached ({server_limit})"
            license_servers[server_id] = {
                "hostname": socket.gethostname(),
                "activated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
            activations[license_id] = license_servers
            registry_path.write_text(json.dumps(
                activations, indent=2), encoding="utf-8")

        return True, f"Licensed to {payload['customer']} for {server_limit} server(s) until {payload['expiry']}"
    except Exception as exc:
        return False, f"License validation failed: {exc}"


def get_installed_license() -> str:
    try:
        return LICENSE_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def install_license(license_text: str) -> tuple[bool, str]:
    valid, message = validate_license(license_text)
    if not valid:
        return False, message
    LICENSE_FILE.parent.mkdir(parents=True, exist_ok=True)
    LICENSE_FILE.write_text(license_text.strip(), encoding="utf-8")
    return True, message
