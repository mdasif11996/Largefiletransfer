# Folder Sync Tool

A Windows-friendly Python GUI that continuously mirrors a source folder to a target folder. It detects created, updated, and deleted files by polling and copies changes atomically with retries for locked files.

## Run

```powershell
python main.py
```

## Windows installation

The release installer bundles the GUI, license generator, Windows service, and
their Python dependencies. The target computer does not need Python or internet
access. Install the generated `dist\FolderSyncToolSetup.exe` as an administrator;
the application files are placed in `C:\Program Files\FolderSyncTool`.

Use `FolderSyncLicenseGenerator.exe` to create a license, then open
`FolderSyncTool.exe` and activate it. The service is installed in manual-start
mode so it does not attempt to run before license activation. The GUI can sync
directly; to run the background service after activation, start
`FolderSyncService.exe` with the `start` argument from an elevated terminal.

To sign release executables, install a code-signing certificate with its private
key in the current user's Personal certificate store, install the Windows SDK
SignTool, and set `FOLDER_SYNC_CERT_THUMBPRINT` to the certificate thumbprint
before running `build_installer.ps1`. Signing can reduce security warnings but
does not bypass UAC or guarantee immediate SmartScreen reputation. Installing
under Program Files and registering the service still requires administrator
approval.

Enter local paths directly, or enter a server/host plus a folder. UNC paths can be entered directly in the folder field. A GitHub target may be entered as an HTTPS repository URL. Port is recorded in the configuration for your deployment context; standard Windows SMB uses UNC paths rather than the TCP port field.

## Behavior

- Recursively copies new and changed files.
- Removes target files/directories that no longer exist at the source when Mirror deletions is enabled.
- Never deletes source files.
- Retries locked files before reporting an error.
- Runs again every configured interval while Start Sync is active.
- Runs GUI synchronization on a background worker so the interface stays responsive; Git commands do not open separate console windows on Windows.

## Test

```powershell
python -m unittest discover -s tests -v
```

## Optional Windows service

```powershell
pip install pywin32
setx FOLDER_SYNC_SOURCE "C:\Source"
setx FOLDER_SYNC_TARGET "D:\Target"
setx FOLDER_SYNC_INTERVAL "5"
python windows_service.py install
python windows_service.py start
```

Open a new terminal after `setx` so the service process receives updated environment variables.

## Exclusions and secure transfer

Use one or more comma-separated glob patterns, for example:

```text
cache, *.tmp, backup/*, node_modules
```

Matched folders and files are omitted from the source manifest and are not deleted from the target.

For encrypted staging, enable **Encrypt transfer staging**, enter a passphrase, and install:

```powershell
pip install cryptography
```

Files are staged as AES-GCM chunks when encryption is enabled, with optional compression before encryption. Bandwidth limit is Mbps; set it to `0` for unlimited transfer. Chunk size and parallel file count can be tuned for the network. The passphrase should be protected and shared only with authorized target operators.

## Faster transfers and GitHub targets

Auto-tuning is enabled by default. At each sync run, the tool checks the
process-available logical CPUs and currently available physical memory, then
selects worker concurrency and a 1-16 MB chunk size within conservative limits.
Encryption reduces the CPU-based worker recommendation. The activity log records
the selected values as `AUTO_TUNE`. Disable auto-tuning to set workers manually
(1-32) and choose a chunk size. Set the bandwidth limit to `0` for no
application throttle. A 1 Gbps connection has a theoretical maximum of about
125 MB/s, and real transfer rates are lower. Resource detection uses the Python
standard library; no additional package is required.

For a single unthrottled, unencrypted file of 64 MB or larger going to a UNC
target, the tool uses the configured workers to copy independent file ranges in
parallel. The ranges are staged in a temporary file on the target volume and
atomically replaced when complete. Multi-file transfers continue to use
file-level parallelism; throttled or encrypted transfers use the regular
chunked copy path. Transient range errors are logged and retried up to three
times. If copying still fails, the sync reports the failed file and skips
mirror deletions for that run.

For small repository assets, the target can be an HTTPS GitHub repository URL,
such as `https://github.com/owner/repository`. Git for Windows must be installed
and authenticated through its normal credential manager. The tool clones the
repository under the user's local application data and mirrors only to
`folder-sync-data` on the repository's default branch, committing and pushing
after each sync cycle. It does not store a GitHub token. GitHub blocks regular
Git files larger than 100 MB; this tool does not configure Git LFS. GitHub is
not suitable for a 50 TB data transfer.

Transferring 50 TB in two hours requires at least about 56 Gbps before protocol
overhead. At 1 Gbps, the theoretical minimum is about 111 hours, before
accounting for disk, protocol, and network overhead. Use a high-throughput
storage transport (for example, an appropriately provisioned SMB/network
storage environment) for datasets of that scale.
