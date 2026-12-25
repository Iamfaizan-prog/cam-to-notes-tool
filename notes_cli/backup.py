from __future__ import annotations

from datetime import datetime
from pathlib import Path
import shutil
import subprocess
import tempfile

from .config import Config
from .ledger import Ledger


def _run_rclone_copy(src: Path, remote_dest: str) -> tuple[bool, str]:
    cmd = ["rclone", "copy", str(src), remote_dest]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    except FileNotFoundError:
        return False, "rclone is not installed."
    except subprocess.TimeoutExpired:
        return False, "rclone timed out (connection too slow or offline)."
    except OSError as exc:
        return False, str(exc)

    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()
        return False, err
    return True, ""


def backup_to_drive(cfg: Config, ledger: Ledger, dry_run: bool = False) -> tuple[bool, int]:
    """
    Back up Uni folder, config, timetable, and ledger via `rclone copy`.
    Returns (success, newly_marked_synced_count).
    """
    if not shutil.which("rclone"):
        print("Backup skipped: rclone not found. Install with `pkg install rclone`.")
        return False, 0

    pending_before = ledger.count_pending_uploads()
    base_dest = f"{cfg.rclone_remote}:{cfg.rclone_folder}"

    if dry_run:
        print(f"[DRY-RUN] Would run: rclone copy {cfg.uni_dir} {base_dest}/Uni")
        print(f"[DRY-RUN] Would back up config, timetable, and ledger to {base_dest}/_notes_backup")
        return True, 0

    # 1. Back up Uni folder
    if cfg.uni_dir.exists():
        ok, err = _run_rclone_copy(cfg.uni_dir, f"{base_dest}/Uni")
        if not ok:
            print(f"Backup offline/failed ({err}). Will retry on next run.")
            return False, 0

    # 2. Back up config, timetable, and a consistent snapshot of ledger.db
    meta_dest = f"{base_dest}/_notes_backup"
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_ledger = Path(tmpdir) / cfg.ledger_path.name
        ledger.snapshot_copy(tmp_ledger)

        for path_to_copy in (cfg.config_path, cfg.timetable_path, tmp_ledger):
            if path_to_copy.exists():
                ok, err = _run_rclone_copy(path_to_copy, meta_dest)
                if not ok:
                    print(f"Backup offline/failed ({err}). Will retry on next run.")
                    return False, 0

    ledger.mark_all_synced()
    ledger.set_meta("last_backup", datetime.now().isoformat(timespec="seconds"))
    return True, pending_before
