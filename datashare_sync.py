#!/usr/bin/env python3
"""Periodic sync helper for Datashare using rclone or rsync."""

from __future__ import annotations

import argparse
import getpass
import json
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import webbrowser
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


DEFAULT_CONFIG = "config.json"
MANIFEST_NAME = "_datashare_upload_manifest.json"
DEFAULT_AUTH_HELP_URL = "https://datashare.tu-dresden.de/settings/user/security"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_config(path: Path) -> dict[str, Any]:
    try:
        with path.open("r", encoding="utf-8-sig") as file:
            config = json.load(file)
    except FileNotFoundError:
        raise SystemExit(f"Config file not found: {path}")
    except json.JSONDecodeError as exc:
        raise SystemExit(f"Invalid JSON config at {path}: {exc}") from exc

    if not isinstance(config, dict):
        raise SystemExit("Config root must be a JSON object.")
    return config


def require_mapping(value: Any, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise SystemExit(f"Config field '{name}' must be an object.")
    return value


def require_jobs(config: dict[str, Any]) -> list[dict[str, Any]]:
    jobs = config.get("sync_jobs")
    if not isinstance(jobs, list) or not jobs:
        raise SystemExit("Config field 'sync_jobs' must be a non-empty list.")

    clean_jobs: list[dict[str, Any]] = []
    for index, job in enumerate(jobs, start=1):
        if not isinstance(job, dict):
            raise SystemExit(f"sync_jobs[{index}] must be an object.")
        if not job.get("local") or not job.get("remote"):
            raise SystemExit(f"sync_jobs[{index}] must contain 'local' and 'remote'.")
        clean_jobs.append(job)
    return clean_jobs


def setup_logger(log_file: Path) -> logging.Logger:
    log_file.parent.mkdir(parents=True, exist_ok=True)

    logger = logging.getLogger("datashare-sync")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()

    formatter = logging.Formatter("%(message)s")

    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    return logger


def write_json_log(logger: logging.Logger, event: dict[str, Any]) -> None:
    logger.info(json.dumps(event, ensure_ascii=False, sort_keys=True))


def looks_like_auth_error(text: str) -> bool:
    lowered = text.lower()
    markers = [
        "401 unauthorized",
        "passwordloginforbidden",
        "unauthorized",
        "invalid login",
        "authentication failed",
    ]
    return any(marker in lowered for marker in markers)


def short_error_message(stderr: str, stdout: str = "") -> str:
    text = (stderr or stdout or "").strip()
    if looks_like_auth_error(text):
        return "Datashare authentication failed. Run setup again with: python datashare_sync.py --setup-rclone --config config.json"
    lowered = text.lower()
    if "didn't find section in config file" in lowered:
        return "The rclone remote is not configured. Run: python datashare_sync.py --setup-rclone --config config.json"
    if "directory not found" in lowered or "no such file or directory" in lowered:
        return "A configured folder path was not found. Please check local and remote paths in config.json."
    if not text:
        return "The sync command failed. Please check the log file for details."
    first_line = text.splitlines()[0]
    if len(first_line) > 240:
        return first_line[:237] + "..."
    return first_line


def print_job_summary(result: dict[str, Any], dry_run: bool) -> None:
    job = result["job"]
    local = result["local"]
    remote = result["remote"]

    if result["status"] == "success":
        if dry_run:
            print(f"[OK] Dry run succeeded for '{job}'.")
            print("     Configuration and authentication look good. You can run the real sync command next.")
        else:
            print(f"[OK] Sync succeeded for '{job}'.")
            print("     Local files are uploaded or already up to date.")
        print(f"     {local} -> {remote}")
        return

    print(f"[ERROR] Sync failed for '{job}'.")
    print(f"        {short_error_message(result.get('stderr', ''), result.get('stdout', ''))}")
    print(f"        {local} -> {remote}")


def maybe_open_auth_page(
    sync_config: dict[str, Any],
    logger: logging.Logger,
    event_base: dict[str, Any],
    stderr: str,
    no_browser: bool,
    browser_state: dict[str, bool],
) -> None:
    if no_browser or not sync_config.get("open_browser_on_auth_error", True):
        return
    if browser_state.get("opened"):
        return
    if not looks_like_auth_error(stderr):
        return

    url = str(
        sync_config.get("auth_help_url")
        or sync_config.get("web_login_url")
        or DEFAULT_AUTH_HELP_URL
    )
    opened = webbrowser.open(url, new=2)
    browser_state["opened"] = True
    write_json_log(
        logger,
        {
            **event_base,
            "time": utc_now(),
            "status": "auth_help_opened" if opened else "auth_help_open_failed",
            "url": url,
            "reason": "WebDAV authentication failed. Log in with ZIH in the browser and check the WebDAV/app-password settings for rclone.",
        },
    )


def normalize_local_dir(path: Path) -> str:
    text = str(path)
    if platform.system().lower() == "windows":
        text = text.replace("\\", "/")
    return text.rstrip("/\\") + "/"


def normalize_remote_path(remote: str) -> str:
    return remote.rstrip("/\\")


def normalize_rsync_dir(path: str | Path) -> str:
    text = str(path).replace("\\", "/").rstrip("/\\")
    if platform.system().lower() == "windows":
        match = re.match(r"^([A-Za-z]):/(.*)$", text)
        if match:
            drive = match.group(1).lower()
            rest = match.group(2)
            text = f"/{drive}/{rest}"
    return text + "/"


def remote_child(remote: str, child_name: str) -> str:
    return normalize_remote_path(remote) + "/" + child_name


def collect_uploader(config: dict[str, Any]) -> dict[str, str]:
    uploader = require_mapping(config.get("uploader", {}), "uploader")
    return {
        "name": str(uploader.get("name") or getpass.getuser()),
        "institution": str(uploader.get("institution") or ""),
        "system_user": getpass.getuser(),
        "host": platform.node(),
    }


def get_tool(sync_config: dict[str, Any]) -> str:
    tool = str(sync_config.get("tool") or "rclone").lower()
    if tool not in {"rclone", "rsync"}:
        raise SystemExit("Config field 'sync.tool' must be either 'rclone' or 'rsync'.")
    return tool


def get_executable(sync_config: dict[str, Any], tool: str) -> str:
    executable = str(sync_config.get(f"{tool}_path") or tool)
    executable_path = Path(executable).expanduser()
    try:
        if executable_path.is_file():
            return str(executable_path)
    except OSError:
        pass

    resolved = shutil.which(executable)
    if resolved:
        return resolved

    if platform.system().lower() == "windows" and "\\" not in executable and "/" not in executable:
        discovered = discover_windows_executable(executable)
        if discovered:
            return str(discovered)

    if shutil.which(executable) is None:
        raise SystemExit(
            f"Cannot find {tool} executable '{executable}'. Install {tool} or set sync.{tool}_path in the config."
        )

    return executable


def discover_windows_executable(name: str) -> Path | None:
    candidates: list[Path] = []
    local_app_data = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))

    if name == "rclone":
        winget_packages = local_app_data / "Microsoft" / "WinGet" / "Packages"
        candidates.extend(winget_packages.glob("Rclone.Rclone_*/*/rclone.exe"))

    if name == "rsync":
        candidates.extend(
            [
                Path("C:/msys64/usr/bin/rsync.exe"),
                Path("C:/cygwin64/bin/rsync.exe"),
                Path("C:/cwRsync/bin/rsync.exe"),
            ]
        )

    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def build_rsync_command(
    rsync_path: str,
    local_dir: Path,
    remote: str,
    sync_config: dict[str, Any],
    dry_run: bool,
) -> list[str]:
    command = [
        rsync_path,
        "-a",
        "--human-readable",
        "--itemize-changes",
    ]

    if sync_config.get("verbose", True):
        command.append("--verbose")

    if dry_run:
        command.append("--dry-run")

    if sync_config.get("delete_extra_files", False):
        command.append("--delete")

    add_common_filters(command, sync_config, "--exclude")
    command.extend(str(arg) for arg in get_extra_args(sync_config))
    command.extend([normalize_rsync_dir(local_dir), normalize_rsync_dir(remote)])
    return command


def build_rclone_command(
    rclone_path: str,
    local_dir: Path,
    remote: str,
    sync_config: dict[str, Any],
    dry_run: bool,
) -> list[str]:
    mode = str(sync_config.get("mode") or "copy").lower()
    if mode not in {"copy", "sync"}:
        raise SystemExit("Config field 'sync.mode' must be either 'copy' or 'sync'.")

    command = [
        rclone_path,
        mode,
        normalize_local_dir(local_dir),
        normalize_remote_path(remote),
        "--create-empty-src-dirs",
        "--stats",
        "30s",
    ]

    if sync_config.get("verbose", True):
        command.append("--verbose")

    if dry_run:
        command.append("--dry-run")

    add_common_filters(command, sync_config, "--exclude")
    command.extend(str(arg) for arg in get_extra_args(sync_config))
    return command


def add_common_filters(command: list[str], sync_config: dict[str, Any], option_name: str) -> None:
    excludes = sync_config.get("exclude", [])
    if excludes:
        if not isinstance(excludes, list):
            raise SystemExit("Config field 'sync.exclude' must be a list.")
        for pattern in excludes:
            command.extend([option_name, str(pattern)])


def get_extra_args(sync_config: dict[str, Any]) -> list[Any]:
    extra_args = sync_config.get("extra_args", [])
    if extra_args:
        if not isinstance(extra_args, list):
            raise SystemExit("Config field 'sync.extra_args' must be a list.")
    return extra_args


def write_local_manifest(path: Path, uploader: dict[str, str], job_name: str, result: dict[str, Any]) -> None:
    manifest = {
        "generated_at": utc_now(),
        "job": job_name,
        "uploader": uploader,
        "last_sync": result,
    }
    with path.open("w", encoding="utf-8") as file:
        json.dump(manifest, file, ensure_ascii=False, indent=2, sort_keys=True)
        file.write("\n")


def write_manifest(
    tool: str,
    executable: str,
    remote: str,
    uploader: dict[str, str],
    job_name: str,
    result: dict[str, Any],
) -> subprocess.CompletedProcess[str] | None:
    if tool == "rsync":
        remote_dir = Path(remote).expanduser()
        remote_dir.mkdir(parents=True, exist_ok=True)
        write_local_manifest(remote_dir / MANIFEST_NAME, uploader, job_name, result)
        return None

    with tempfile.TemporaryDirectory(prefix="datashare-sync-") as temp_dir:
        manifest_path = Path(temp_dir) / MANIFEST_NAME
        write_local_manifest(manifest_path, uploader, job_name, result)
        return subprocess.run(
            [executable, "copyto", str(manifest_path), remote_child(remote, MANIFEST_NAME)],
            text=True,
            capture_output=True,
        )


def run_job(
    job: dict[str, Any],
    tool: str,
    executable: str,
    sync_config: dict[str, Any],
    uploader: dict[str, str],
    logger: logging.Logger,
    dry_run: bool,
    no_browser: bool,
    browser_state: dict[str, bool],
) -> int:
    remote = str(job["remote"])
    job_name = str(job.get("name") or remote)
    local_dir = Path(str(job["local"])).expanduser().resolve()

    event_base = {
        "time": utc_now(),
        "job": job_name,
        "tool": tool,
        "uploader": uploader,
        "local": str(local_dir),
        "remote": remote,
        "dry_run": dry_run,
    }

    if not local_dir.is_dir():
        result = {**event_base, "status": "failed", "reason": "local directory not found", "stderr": "local directory not found", "stdout": ""}
        write_json_log(logger, result)
        print_job_summary(result, dry_run)
        return 1

    if tool == "rsync":
        try:
            Path(remote).expanduser().mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            result = {
                **event_base,
                "status": "failed",
                "reason": f"cannot create remote directory: {exc}",
                "stderr": f"cannot create remote directory: {exc}",
                "stdout": "",
            }
            write_json_log(logger, result)
            print_job_summary(result, dry_run)
            return 1
        command = build_rsync_command(executable, local_dir, remote, sync_config, dry_run)
    else:
        command = build_rclone_command(executable, local_dir, remote, sync_config, dry_run)

    started = time.monotonic()
    write_json_log(logger, {**event_base, "status": "started", "command": command})

    completed = subprocess.run(command, text=True, capture_output=True)
    duration_seconds = round(time.monotonic() - started, 3)

    result = {
        **event_base,
        "time": utc_now(),
        "status": "success" if completed.returncode == 0 else "failed",
        "returncode": completed.returncode,
        "duration_seconds": duration_seconds,
        "stdout": completed.stdout.strip(),
        "stderr": completed.stderr.strip(),
    }
    write_json_log(logger, result)
    print_job_summary(result, dry_run)
    maybe_open_auth_page(sync_config, logger, event_base, completed.stderr, no_browser, browser_state)

    if completed.returncode == 0 and not dry_run and sync_config.get("write_manifest", True):
        manifest_result = write_manifest(tool, executable, remote, uploader, job_name, result)
        if manifest_result is None or manifest_result.returncode == 0:
            write_json_log(logger, {**event_base, "time": utc_now(), "status": "manifest_written"})
        else:
            write_json_log(
                logger,
                {
                    **event_base,
                    "time": utc_now(),
                    "status": "manifest_failed",
                    "returncode": manifest_result.returncode,
                    "stdout": manifest_result.stdout.strip(),
                    "stderr": manifest_result.stderr.strip(),
                },
            )
            return 1

    return completed.returncode


def run_once(config: dict[str, Any], dry_run: bool, no_browser: bool, browser_state: dict[str, bool] | None = None) -> int:
    sync_config = require_mapping(config.get("sync", {}), "sync")
    uploader = collect_uploader(config)
    tool = get_tool(sync_config)
    executable = get_executable(sync_config, tool)

    log_file = Path(str(sync_config.get("log_file") or "logs/datashare-sync.jsonl")).expanduser()
    logger = setup_logger(log_file)
    if browser_state is None:
        browser_state = {}

    failures = 0
    for job in require_jobs(config):
        returncode = run_job(job, tool, executable, sync_config, uploader, logger, dry_run, no_browser, browser_state)
        if returncode != 0:
            failures += 1

    return 1 if failures else 0


def check_config(config: dict[str, Any]) -> int:
    sync_config = require_mapping(config.get("sync", {}), "sync")
    tool = get_tool(sync_config)
    executable = get_executable(sync_config, tool)
    jobs = require_jobs(config)
    uploader = collect_uploader(config)

    print(f"Tool: {tool}")
    print(f"Executable: {executable}")
    print(f"Uploader: {uploader['name']} ({uploader['institution']})")
    print(f"Jobs: {len(jobs)}")

    failures = 0
    for index, job in enumerate(jobs, start=1):
        local_dir = Path(str(job["local"])).expanduser().resolve()
        remote = str(job["remote"])
        print(f"[{index}] {job.get('name') or remote}")
        print(f"  local:  {local_dir}")
        print(f"  remote: {remote}")
        if not local_dir.is_dir():
            print("  problem: local directory does not exist")
            failures += 1
        if tool == "rsync" and ":" in remote and not Path(remote).drive:
            print("  problem: rsync remote looks like an rclone remote; use a mounted path such as Z:/folder")
            failures += 1

    return 1 if failures else 0


def run_forever(config: dict[str, Any], dry_run: bool, no_browser: bool) -> int:
    sync_config = require_mapping(config.get("sync", {}), "sync")
    interval_minutes = float(sync_config.get("interval_minutes") or 30)
    if interval_minutes <= 0:
        raise SystemExit("Config field 'sync.interval_minutes' must be greater than 0.")

    browser_state: dict[str, bool] = {}
    while True:
        run_once(config, dry_run, no_browser, browser_state)
        time.sleep(interval_minutes * 60)


def prompt_with_default(label: str, default: str | None = None) -> str:
    prompt = f"{label}"
    if default:
        prompt += f" [{default}]"
    prompt += ": "
    value = input(prompt).strip()
    if value:
        return value
    if default:
        return default
    raise SystemExit(f"{label} is required.")


def setup_rclone_remote(args: argparse.Namespace, config: dict[str, Any]) -> int:
    sync_config = require_mapping(config.get("sync", {}), "sync")
    rclone_path = get_executable({**sync_config, "rclone_path": sync_config.get("rclone_path") or "rclone"}, "rclone")

    default_remote = args.remote_name or infer_remote_name(config) or "datashare"
    remote_name = prompt_with_default("rclone remote name", default_remote)

    default_user = args.webdav_user or infer_webdav_user(config) or getpass.getuser()
    user = prompt_with_default("Datashare/ZIH username", default_user)

    default_url = args.webdav_url or f"https://datashare.tu-dresden.de/remote.php/dav/files/{user}/"
    webdav_url = prompt_with_default("Datashare WebDAV URL", default_url)

    auth_url = args.auth_url or str(sync_config.get("auth_help_url") or DEFAULT_AUTH_HELP_URL)
    print(f"Opening Datashare in the browser so you can log in with ZIH and create/check the WebDAV token: {auth_url}")
    webbrowser.open(auth_url, new=2)

    print("Paste the Datashare/WebDAV app password or device token below.")
    print("It will be passed to rclone and not written to this script config file.")
    token = getpass.getpass("WebDAV app password/token: ")
    if not token:
        raise SystemExit("WebDAV app password/token is required.")

    action = "update" if rclone_remote_exists(rclone_path, remote_name) else "create"
    command = [rclone_path, "config", action, remote_name]
    if action == "create":
        command.append("webdav")
    command.extend(
        [
            "url",
            webdav_url,
            "vendor",
            "nextcloud",
            "user",
            user,
            "pass",
            token,
        ]
    )
    completed = subprocess.run(command, text=True, capture_output=True)
    if completed.returncode != 0:
        print(completed.stdout, end="")
        print(completed.stderr, end="", file=sys.stderr)
        return completed.returncode

    print(f"Configured rclone remote '{remote_name}'. Testing access...")
    test = subprocess.run([rclone_path, "lsd", f"{remote_name}:"], text=True, capture_output=True)
    print(test.stdout, end="")
    if test.returncode != 0:
        print(test.stderr, end="", file=sys.stderr)
        return test.returncode
    return 0


def rclone_remote_exists(rclone_path: str, remote_name: str) -> bool:
    completed = subprocess.run([rclone_path, "listremotes"], text=True, capture_output=True)
    if completed.returncode != 0:
        return False
    remotes = {line.strip().rstrip(":") for line in completed.stdout.splitlines()}
    return remote_name in remotes


def infer_remote_name(config: dict[str, Any]) -> str | None:
    try:
        first_remote = str(require_jobs(config)[0]["remote"])
    except SystemExit:
        return None
    if ":" in first_remote:
        return first_remote.split(":", 1)[0]
    return None


def infer_webdav_user(config: dict[str, Any]) -> str | None:
    sync_config = require_mapping(config.get("sync", {}), "sync")
    user = sync_config.get("webdav_user")
    return str(user) if user else None


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Sync local folders to Datashare using rclone or rsync.")
    parser.add_argument("-c", "--config", default=DEFAULT_CONFIG, help=f"Path to config file. Default: {DEFAULT_CONFIG}")
    parser.add_argument("--once", action="store_true", help="Run all sync jobs once and exit.")
    parser.add_argument("--dry-run", action="store_true", help="Show what would be copied without uploading files.")
    parser.add_argument("--no-browser", action="store_true", help="Do not open the Datashare login/help page on auth errors.")
    parser.add_argument("--check", action="store_true", help="Validate config, local folders, and selected backend.")
    parser.add_argument("--setup-rclone", action="store_true", help="Interactively configure the Datashare rclone WebDAV remote.")
    parser.add_argument("--remote-name", help="Remote name to use with --setup-rclone, for example datashare.")
    parser.add_argument("--webdav-url", help="Datashare WebDAV URL to use with --setup-rclone.")
    parser.add_argument("--webdav-user", help="Datashare/ZIH username to use with --setup-rclone.")
    parser.add_argument("--auth-url", help="Browser URL to open during --setup-rclone.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    config = load_config(Path(args.config).expanduser())
    if args.setup_rclone:
        return setup_rclone_remote(args, config)
    if args.check:
        return check_config(config)
    if args.once:
        return run_once(config, args.dry_run, args.no_browser)
    return run_forever(config, args.dry_run, args.no_browser)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\nStopped by user.", file=sys.stderr)
        raise SystemExit(130)
