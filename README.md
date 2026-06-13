# Datashare Sync Helper

Datashare Sync Helper uploads one or more local folders to TU Dresden Datashare on a schedule.

It supports two upload backends:

- `rclone` for Datashare WebDAV / Nextcloud access
- `rsync` for Datashare folders already mounted as local or network folders

Use `rclone` if users only have a WebDAV URL. Use `rsync` if users already have a mounted folder such as `Z:/Shared` or `/mnt/datashare/Shared`.

## Project Layout

```text
.
├── datashare_sync.py
├── requirements.txt
├── configs/
│   ├── config.example.json
│   ├── config.rclone.example.json
│   └── config.rsync.example.json
├── scripts/
│   ├── check_tools.ps1
│   └── install_tools_windows.ps1
└── README.md
```

`config.json` and `logs/` are local runtime files and should not be committed.

## Requirements

Python dependencies:

```bash
pip install -r requirements.txt
```

At the moment, the Python code uses only the standard library, so `requirements.txt` is intentionally empty except for comments.

External tools:

- Install `rclone` for WebDAV / Nextcloud mode.
- Install `rsync` only for mounted-folder mode.

On Windows, users can try:

```powershell
.\scripts\install_tools_windows.ps1
```

To also install MSYS2 rsync on Windows:

```powershell
.\scripts\install_tools_windows.ps1 -InstallRsync
```

Check installed tools:

```powershell
.\scripts\check_tools.ps1
```

## Quick Start: WebDAV / rclone

Copy the rclone example:

```powershell
Copy-Item .\configs\config.rclone.example.json .\config.json
```

Edit `config.json`:

- `uploader.name`
- `uploader.institution`
- `sync.webdav_user`
- each `sync_jobs[].local`
- each `sync_jobs[].remote`
- `sync.interval_minutes`

First-time rclone setup:

```bash
python datashare_sync.py --setup-rclone --config config.json
```

The helper opens Datashare in the browser for ZIH login, asks for the WebDAV URL and token, creates or updates the rclone remote, and tests access.

The WebDAV URL belongs to rclone setup, not to `sync_jobs[].remote`.

Example:

```text
WebDAV URL: https://datashare.tu-dresden.de/remote.php/dav/files/USERNAME/
script remote: datashare:Shared/project-a
```

## Quick Start: Mounted Folder / rsync

Copy the rsync example:

```powershell
Copy-Item .\configs\config.rsync.example.json .\config.json
```

Edit `config.json` so `sync_jobs[].remote` points to the mounted Datashare folder.

Examples:

```json
"remote": "Z:/Shared/project-a"
```

```json
"remote": "/mnt/datashare/Shared/project-a"
```

## Configuration

Multiple folders are configured with `sync_jobs`:

```json
"sync_jobs": [
  {
    "name": "project-a",
    "local": "C:/Users/your-name/data/project-a",
    "remote": "datashare:Shared/project-a"
  },
  {
    "name": "project-b",
    "local": "D:/lab/results",
    "remote": "datashare:Shared/project-b"
  }
]
```

The upload interval is configured with:

```json
"interval_minutes": 30
```

Examples:

- `10` uploads every 10 minutes
- `30` uploads every 30 minutes
- `120` uploads every 2 hours

Deletion behavior:

- rclone `"mode": "copy"` does not delete remote-only files
- rclone `"mode": "sync"` may delete remote-only files
- rsync `"delete_extra_files": false` does not delete remote-only files
- rsync `"delete_extra_files": true` adds `--delete`

Start with non-deleting behavior.

## Commands

Check configuration:

```bash
python datashare_sync.py --check --config config.json
```

Dry run:

```bash
python datashare_sync.py --once --dry-run --config config.json
```

If the dry run succeeds, the terminal prints a short success message and users can run the real sync.

Run once:

```bash
python datashare_sync.py --once --config config.json
```

Run continuously:

```bash
python datashare_sync.py --config config.json
```

Stop with `Ctrl+C`.

## Output And Logs

The terminal shows a short human-readable summary:

```text
[OK] Dry run succeeded for 'project-a'.
     Configuration and authentication look good. You can run the real sync command next.
```

Detailed technical logs are written to:

```text
logs/datashare-sync.jsonl
```

After a successful real sync, the script uploads `_datashare_upload_manifest.json` into the remote target folder. This records uploader and sync metadata.

## Notes For GitHub

Do not commit:

- `config.json`
- `logs/`
- `.vscode/`
- local rclone credentials

The example configs in `configs/` are safe to commit.

## Future Work

Apache Tika metadata extraction can be added later:

1. scan files in each local folder
2. extract metadata with Apache Tika
3. write metadata JSON
4. upload metadata together with the data
