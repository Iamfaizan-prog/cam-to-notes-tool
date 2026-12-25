from __future__ import annotations

from dataclasses import asdict
from datetime import date, datetime, timedelta
import hashlib
import io
from pathlib import Path
import re
import shutil
import subprocess
import sys
import uuid
from PIL import Image

from .backup import backup_to_drive
from .config import Config, load_config
from .ledger import Ledger, LedgerRow
from .pdf_builder import build_class_pdf, build_custom_pdf
from .review import QueueItem, build_queue_item, save_queue
from .scanner import (
    compute_sha256,
    is_image_file,
    parse_filename_date_only,
    scan_photos_for_date,
    verify_readable_image,
)
from .timetable import (
    Timetable,
    load_timetable,
    match_photo_time,
    slots_for_date,
    validate_timetable,
)


def unique_dest_path(dest_dir: Path, filename: str) -> Path:
    candidate = dest_dir / filename
    if not candidate.exists():
        return candidate
    stem = Path(filename).stem
    suffix = Path(filename).suffix
    counter = 2
    while True:
        alt = dest_dir / f"{stem}_{counter}{suffix}"
        if not alt.exists():
            return alt
        counter += 1


def class_dir(cfg: Config, subject: str, class_date: str) -> Path:
    return cfg.uni_dir / cfg.semester_name / subject / "Class" / class_date


def type_dir(cfg: Config, subject: str, item_type: str, class_date: str) -> Path:
    folder_map = {
        "class": "Class",
        "drive": "Drive",
        "assignment": "Assignments",
        "other": "Other",
    }
    return cfg.uni_dir / cfg.semester_name / subject / folder_map[item_type] / class_date


def ensure_subject_folders(cfg: Config, subjects: dict[str, str] | list[str]) -> None:
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    for code in subjects:
        for sub in ("Class", "Drive", "Assignments", "Other"):
            (cfg.uni_dir / cfg.semester_name / code / sub).mkdir(parents=True, exist_ok=True)


def load_valid_timetable(cfg: Config) -> Timetable:
    tt = load_timetable(cfg.timetable_path)
    errors, _ = validate_timetable(tt)
    if errors:
        raise ValueError("Timetable has errors:\n" + "\n".join(f"  - {e}" for e in errors))
    return tt


def scan_unsorted_dates(cfg: Config, days: int = 45) -> list[dict]:
    """Find dates in DCIM/Camera that have unsorted images (newest date first)."""
    if not cfg.dcim_dir.exists():
        return []
    cutoff = date.today() - timedelta(days=days)
    with Ledger(cfg.ledger_path) as ledger:
        known = ledger.get_all_sha256s()

    counts: dict[str, int] = {}
    for entry in cfg.dcim_dir.iterdir():
        if not is_image_file(entry):
            continue
        fn_date = parse_filename_date_only(entry.name)
        file_date = fn_date or datetime.fromtimestamp(entry.stat().st_mtime).date()
        if file_date < cutoff:
            continue
        if not verify_readable_image(entry):
            continue
        try:
            sha = compute_sha256(entry)
        except OSError:
            continue
        if sha not in known:
            iso = file_date.isoformat()
            counts[iso] = counts.get(iso, 0) + 1

    return [
        {"date": d, "count": counts[d]}
        for d in sorted(counts.keys(), reverse=True)
    ]


def prepare_date_queue(
    cfg: Config, target_date: date
) -> tuple[Timetable, list[QueueItem], int, list[Path], list[dict[str, str]], list[dict]]:
    """Scan DCIM for target_date, skip ledger entries, match timetable, and return dropped items."""
    tt = load_valid_timetable(cfg)
    scanned, corrupt = scan_photos_for_date(cfg.dcim_dir, target_date)
    day_slots = slots_for_date(tt, target_date, cfg.active_term)

    items: list[QueueItem] = []
    skipped_count = 0

    with Ledger(cfg.ledger_path) as ledger:
        known = ledger.get_all_sha256s()
        new_photos = []
        for p in scanned:
            if p.sha256 in known:
                skipped_count += 1
            else:
                new_photos.append(p)
        dropped_rows = ledger.get_dropped_for_date(target_date.isoformat())

    for idx, p in enumerate(new_photos, start=1):
        match = match_photo_time(
            p.capture_time,
            day_slots,
            cfg.grace_before_min,
            cfg.grace_after_min,
        )
        items.append(
            build_queue_item(
                idx=idx,
                source_path=p.path,
                sha256=p.sha256,
                capture_time_iso=p.capture_time.isoformat(timespec="seconds"),
                time_source=p.time_source,
                uncertain=p.uncertain,
                match=match,
            )
        )

    slot_dicts = [
        {
            "subject": s.subject,
            "name": tt.subjects.get(s.subject, s.subject),
            "start": s.start.strftime("%H:%M"),
            "end": s.end.strftime("%H:%M"),
            "room": s.room,
            "source": s.source,
        }
        for s in day_slots
    ]
    dropped_dicts = [
        {
            "id": r.id,
            "source_path": r.source_path,
            "filename": Path(r.source_path).name,
            "capture_time": r.capture_time,
            "subject": r.subject,
        }
        for r in dropped_rows
        if Path(r.source_path).exists()
    ]
    return tt, items, skipped_count, corrupt, slot_dicts, dropped_dicts


def commit_reviewed_items(
    cfg: Config,
    date_iso: str,
    items: list[QueueItem],
    *,
    skipped_before: int = 0,
    dry_run: bool = False,
) -> dict:
    if not dry_run:
        save_queue(cfg.queue_path, date_iso, items)

    batch_id = uuid.uuid4().hex[:12]
    filed_count = 0
    dropped_count = 0
    unsorted_count = 0
    already_seen = 0
    affected_folders: set[tuple[str, str]] = set()
    built_pdfs: list[str] = []

    with Ledger(cfg.ledger_path) as ledger:
        for item in items:
            if ledger.has_sha256(item.sha256):
                already_seen += 1
                continue

            if not item.include:
                dropped_count += 1
                if dry_run:
                    print(f"[DRY-RUN] Would mark {item.filename} as dropped in ledger.")
                else:
                    ledger.add_entry(
                        sha256=item.sha256,
                        source_path=item.source_path,
                        dest_path=None,
                        subject=item.proposed_subject,
                        capture_time=item.capture_time,
                        time_source=item.time_source,
                        uncertain=item.uncertain,
                        included=False,
                        synced=False,
                        batch_id=batch_id,
                        item_type="class",
                        class_date=date_iso,
                    )
                continue

            if not item.proposed_subject:
                unsorted_count += 1
                continue

            dest_dir = class_dir(cfg, item.proposed_subject, date_iso)
            dest_path = unique_dest_path(dest_dir, item.filename)

            if dry_run:
                print(f"[DRY-RUN] Would copy {item.source_path} -> {dest_path}")
            else:
                dest_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(item.source_path, dest_path)
                ledger.add_entry(
                    sha256=item.sha256,
                    source_path=item.source_path,
                    dest_path=str(dest_path),
                    subject=item.proposed_subject,
                    capture_time=item.capture_time,
                    time_source=item.time_source,
                    uncertain=item.uncertain,
                    included=True,
                    synced=False,
                    batch_id=batch_id,
                    item_type="class",
                    class_date=date_iso,
                )
            filed_count += 1
            affected_folders.add((item.proposed_subject, date_iso))

        for subj, cdate in sorted(affected_folders):
            folder = class_dir(cfg, subj, cdate)
            rows = ledger.get_class_photos(subj, cdate)
            status = build_class_pdf(
                folder=folder,
                rows=rows,
                ledger=ledger,
                max_edge=cfg.pdf_max_edge,
                jpeg_quality=cfg.pdf_jpeg_quality,
                dry_run=dry_run,
            )
            if status == "built":
                built_pdfs.append(str(folder / "class.pdf"))

        uploaded_count = 0
        backup_ok = True
        if filed_count > 0 or ledger.count_pending_uploads() > 0:
            backup_ok, uploaded_count = backup_to_drive(cfg, ledger, dry_run=dry_run)
            if not backup_ok:
                uploaded_count = 0

    return {
        "filed": filed_count,
        "skipped": skipped_before + dropped_count + already_seen,
        "unsorted": unsorted_count,
        "uploaded": uploaded_count,
        "pdfs_built": built_pdfs,
        "backup_ok": backup_ok,
    }


def restore_dropped_entry(cfg: Config, row_id: int, *, dry_run: bool = False) -> bool:
    if dry_run:
        return True
    with Ledger(cfg.ledger_path) as ledger:
        ledger.delete_row_by_id(row_id)
    return True


def apply_fixes_by_id(
    cfg: Config,
    date_iso: str,
    moves_by_id: dict[int, str],
    *,
    dry_run: bool = False,
) -> dict:
    tt = load_timetable(cfg.timetable_path)
    for subj in moves_by_id.values():
        if subj not in tt.subjects:
            raise ValueError(f"Unknown subject '{subj}'.")

    with Ledger(cfg.ledger_path) as ledger:
        rows = ledger.get_filed_for_date(date_iso)
        row_map: dict[int, LedgerRow] = {r.id: r for r in rows}

        affected_folders: set[tuple[str, str]] = set()
        moved_count = 0

        for row_id, new_subj in moves_by_id.items():
            row = row_map.get(row_id)
            if not row or row.subject == new_subj or not row.dest_path:
                continue
            old_path = Path(row.dest_path)
            new_dir = class_dir(cfg, new_subj, date_iso)
            new_path = unique_dest_path(new_dir, old_path.name)

            if dry_run:
                print(f"[DRY-RUN] Would move {old_path} -> {new_path}")
            else:
                new_dir.mkdir(parents=True, exist_ok=True)
                if old_path.exists():
                    shutil.move(str(old_path), str(new_path))
                ledger.update_photo_subject(row.id, new_subj, str(new_path))

            if row.subject:
                affected_folders.add((row.subject, date_iso))
            affected_folders.add((new_subj, date_iso))
            moved_count += 1

        for subj, cdate in sorted(affected_folders):
            folder = class_dir(cfg, subj, cdate)
            folder_rows = ledger.get_class_photos(subj, cdate)
            build_class_pdf(
                folder=folder,
                rows=folder_rows,
                ledger=ledger,
                max_edge=cfg.pdf_max_edge,
                jpeg_quality=cfg.pdf_jpeg_quality,
                dry_run=dry_run,
            )
            if not dry_run and folder.exists():
                try:
                    folder.rmdir()
                except OSError:
                    pass

        uploaded = 0
        backup_ok = True
        if moved_count > 0:
            backup_ok, uploaded = backup_to_drive(cfg, ledger, dry_run=dry_run)
            if not backup_ok:
                uploaded = 0

    return {"moved": moved_count, "uploaded": uploaded, "backup_ok": backup_ok}


def undo_last_batch(cfg: Config, *, dry_run: bool = False) -> dict:
    with Ledger(cfg.ledger_path) as ledger:
        batch_id = ledger.get_last_batch_id()
        if not batch_id:
            return {"undone": False, "batch_id": None, "filed": 0, "dropped": 0}

        rows = ledger.get_batch_rows(batch_id)
        if not rows:
            return {"undone": False, "batch_id": None, "filed": 0, "dropped": 0}

        filed_rows = [r for r in rows if r.included and r.dest_path]
        dropped_rows = [r for r in rows if not r.included]
        affected_class_folders: set[tuple[str, str]] = set()
        uni_root = cfg.uni_dir.resolve()

        for row in filed_rows:
            dest = Path(row.dest_path).resolve()  # type: ignore[arg-type]
            if not dest.is_relative_to(uni_root):
                continue
            if dry_run:
                print(f"[DRY-RUN] Would delete copied file {dest}")
            else:
                if dest.exists():
                    dest.unlink()
            if row.item_type == "class" and row.subject:
                affected_class_folders.add((row.subject, row.class_date))

        if dry_run:
            print(f"[DRY-RUN] Would delete {len(rows)} ledger record(s) for batch {batch_id}.")
        else:
            ledger.delete_batch(batch_id)

        for subj, cdate in sorted(affected_class_folders):
            folder = class_dir(cfg, subj, cdate)
            remaining = ledger.get_class_photos(subj, cdate)
            build_class_pdf(
                folder=folder,
                rows=remaining,
                ledger=ledger,
                max_edge=cfg.pdf_max_edge,
                jpeg_quality=cfg.pdf_jpeg_quality,
                dry_run=dry_run,
            )
            if not dry_run and folder.exists():
                try:
                    folder.rmdir()
                except OSError:
                    pass

    return {
        "undone": True,
        "batch_id": batch_id,
        "filed": len(filed_rows),
        "dropped": len(dropped_rows),
    }


def add_manual_bytes(
    cfg: Config,
    *,
    filename: str,
    content: bytes,
    source_label: str,
    subject: str,
    date_iso: str,
    item_type: str,
    run_backup: bool = True,
    dry_run: bool = False,
) -> dict:
    tt = load_timetable(cfg.timetable_path)
    subj = subject.strip().upper()
    if subj not in tt.subjects:
        raise ValueError(f"Unknown subject '{subj}'.")
    if item_type not in ("drive", "assignment", "other", "class"):
        raise ValueError(f"Invalid type '{item_type}'.")
    date.fromisoformat(date_iso)

    sha = hashlib.sha256(content).hexdigest()
    safe_name = Path(filename).name or "file.bin"

    with Ledger(cfg.ledger_path) as ledger:
        if ledger.has_sha256(sha):
            return {"filed": 0, "skipped": 1, "uploaded": 0, "dest_path": None}

        dest_dir = type_dir(cfg, subj, item_type, date_iso)
        dest_path = unique_dest_path(dest_dir, safe_name)
        batch_id = uuid.uuid4().hex[:12]

        if not dry_run:
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest_path.write_bytes(content)
            ledger.add_entry(
                sha256=sha,
                source_path=source_label,
                dest_path=str(dest_path),
                subject=subj,
                capture_time=datetime.now().isoformat(timespec="seconds"),
                time_source="manual",
                uncertain=False,
                included=True,
                synced=False,
                batch_id=batch_id,
                item_type=item_type,
                class_date=date_iso,
            )

        if item_type == "class":
            rows = ledger.get_class_photos(subj, date_iso)
            build_class_pdf(
                folder=dest_dir,
                rows=rows,
                ledger=ledger,
                max_edge=cfg.pdf_max_edge,
                jpeg_quality=cfg.pdf_jpeg_quality,
                dry_run=dry_run,
            )

        uploaded = 0
        if run_backup:
            ok, uploaded = backup_to_drive(cfg, ledger, dry_run=dry_run)
            if not ok:
                uploaded = 0

    return {"filed": 1, "skipped": 0, "uploaded": uploaded, "dest_path": str(dest_path)}


def list_library_items(
    cfg: Config,
    *,
    subject: str | None = None,
    item_type: str | None = None,
    date_iso: str | None = None,
) -> dict:
    with Ledger(cfg.ledger_path) as ledger:
        rows = ledger.query_library(
            subject=subject or None,
            item_type=item_type or None,
            class_date=date_iso or None,
            limit=300,
        )
        batches = ledger.get_recent_batches(limit=8)

    items = []
    pdf_pairs: set[tuple[str, str]] = set()
    for r in rows:
        if not r.dest_path:
            continue
        p = Path(r.dest_path)
        if not p.exists():
            continue
        if r.item_type == "class" and r.subject:
            pdf_pairs.add((r.subject, r.class_date))
        items.append(
            {
                "id": r.id,
                "subject": r.subject,
                "item_type": r.item_type,
                "class_date": r.class_date,
                "capture_time": r.capture_time,
                "dest_path": r.dest_path,
                "filename": p.name,
                "is_image": is_image_file(p),
                "synced": r.synced,
            }
        )

    pdfs = []
    for subj, cdate in sorted(pdf_pairs, key=lambda x: (x[1], x[0]), reverse=True):
        pdf_path = class_dir(cfg, subj, cdate) / "class.pdf"
        if pdf_path.exists():
            pdfs.append({"subject": subj, "date": cdate, "path": str(pdf_path)})

    return {"items": items, "pdfs": pdfs, "batches": batches}


def count_recent_unsorted(cfg: Config, ledger: Ledger, days: int = 7) -> tuple[int, int]:
    if not cfg.dcim_dir.exists():
        return 0, 0
    today = date.today()
    cutoff = today - timedelta(days=days - 1)
    known = ledger.get_all_sha256s()
    unsorted_today = 0
    unsorted_recent = 0

    for entry in cfg.dcim_dir.iterdir():
        if not is_image_file(entry):
            continue
        fn_date = parse_filename_date_only(entry.name)
        file_date = fn_date or datetime.fromtimestamp(entry.stat().st_mtime).date()
        if file_date < cutoff or file_date > today:
            continue
        if not verify_readable_image(entry):
            continue
        try:
            sha = compute_sha256(entry)
        except OSError:
            continue
        if sha not in known:
            unsorted_recent += 1
            if file_date == today:
                unsorted_today += 1

    return unsorted_today, unsorted_recent


def folder_size_bytes(root: Path) -> int:
    if not root.exists():
        return 0
    total = 0
    for p in root.rglob("*"):
        if p.is_file():
            try:
                total += p.stat().st_size
            except OSError:
                pass
    return total


def get_status_summary(cfg: Config) -> dict:
    with Ledger(cfg.ledger_path) as ledger:
        pending = ledger.count_pending_uploads()
        last_backup = ledger.get_meta("last_backup") or "never"
        unsorted_today, unsorted_7d = count_recent_unsorted(cfg, ledger, days=7)

    size_mb = folder_size_bytes(cfg.uni_dir) / (1024 * 1024)
    return {
        "active_term": cfg.active_term,
        "semester_name": cfg.semester_name,
        "pending_uploads": pending,
        "unsorted_today": unsorted_today,
        "unsorted_7d": unsorted_7d,
        "last_backup": last_backup,
        "storage_mb": round(size_mb, 2),
        "uni_dir": str(cfg.uni_dir),
    }


def run_doctor_checks(config_path: Path) -> list[dict[str, str]]:
    """Return structured health checks: [{'status': 'ok'|'warn'|'fail', 'message': ...}]."""
    checks: list[dict[str, str]] = []

    def add(status: str, msg: str) -> None:
        checks.append({"status": status, "message": msg})

    if sys.version_info >= (3, 11):
        add("ok", f"Python {sys.version.split()[0]}")
    else:
        add("fail", f"Python 3.11+ required (found {sys.version.split()[0]})")

    try:
        img = Image.new("RGB", (10, 10), "white")
        buf = io.BytesIO()
        img.save(buf, format="PDF")
        add("ok", "Pillow PDF export works")
    except Exception as exc:
        add("fail", f"Pillow problem: {exc}. Install `pkg install python-pillow`.")

    try:
        cfg = load_config(config_path)
        add("ok", f"Config loaded ({config_path})")
    except Exception as exc:
        add("fail", f"Config missing/invalid: {exc}")
        return checks

    if cfg.dcim_dir.exists() and cfg.dcim_dir.is_dir():
        try:
            list(cfg.dcim_dir.iterdir())
            add("ok", f"DCIM readable: {cfg.dcim_dir}")
        except PermissionError:
            add("fail", f"Cannot read {cfg.dcim_dir}. Run `termux-setup-storage`.")
    else:
        add("fail", f"DCIM folder missing: {cfg.dcim_dir}")

    try:
        cfg.uni_dir.mkdir(parents=True, exist_ok=True)
        probe = cfg.uni_dir / ".notes_write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        add("ok", f"Uni folder writable: {cfg.uni_dir}")
    except OSError as exc:
        add("fail", f"Uni folder not writable ({cfg.uni_dir}): {exc}")

    if shutil.which("termux-open"):
        add("ok", "termux-open found")
    else:
        add("warn", "termux-open not found (desktop Linux uses browser preview instead).")

    if not shutil.which("rclone"):
        add("warn", "rclone not installed (local filing & PDFs still work; install rclone for Drive backup).")
    else:
        remotes = subprocess.run(["rclone", "listremotes"], capture_output=True, text=True)
        expected = f"{cfg.rclone_remote}:"
        if expected in remotes.stdout.splitlines():
            add("ok", f"rclone remote '{cfg.rclone_remote}' configured")
            try:
                test = subprocess.run(
                    ["rclone", "lsd", expected], capture_output=True, text=True, timeout=10
                )
                if test.returncode == 0:
                    add("ok", "rclone Google Drive connection succeeded")
                else:
                    add("warn", "rclone Drive check failed (offline or needs `rclone config reconnect`).")
            except subprocess.TimeoutExpired:
                add("warn", "rclone Drive check timed out (offline).")
        else:
            add("fail", f"rclone remote '{cfg.rclone_remote}' not found. Run `rclone config`.")

    try:
        tt = load_timetable(cfg.timetable_path)
        errs, warns = validate_timetable(tt)
        for w in warns:
            add("warn", f"Timetable: {w}")
        for e in errs:
            add("fail", f"Timetable: {e}")
        if not errs:
            add(
                "ok",
                f"Timetable valid ({len(tt.subjects)} subjects, "
                f"active term: {cfg.active_term}, {len(tt.overrides)} override(s))",
            )
    except Exception as exc:
        add("fail", f"Timetable missing/invalid: {exc}")

    return checks


def queue_item_to_dict(item: QueueItem) -> dict:
    return asdict(item)


def get_library_tree(cfg: Config) -> dict:
    """Return hierarchical structure: Semester -> Subjects -> Categories -> Dates -> Items."""
    tt = load_timetable(cfg.timetable_path)
    with Ledger(cfg.ledger_path) as ledger:
        rows = ledger.query_library(limit=1000)
        batches = ledger.get_recent_batches(limit=10)

    tree: dict[str, dict[str, dict[str, list[dict]]]] = {}
    for code in sorted(tt.subjects.keys()):
        tree[code] = {"class": {}, "drive": {}, "assignment": {}, "other": {}}

    for r in rows:
        if not r.dest_path or not r.subject:
            continue
        p = Path(r.dest_path)
        if not p.exists():
            continue
        subj = r.subject
        if subj not in tree:
            tree[subj] = {"class": {}, "drive": {}, "assignment": {}, "other": {}}
        cat = r.item_type if r.item_type in ("class", "drive", "assignment", "other") else "other"
        cdate = r.class_date
        tree[subj][cat].setdefault(cdate, []).append(
            {
                "id": r.id,
                "subject": subj,
                "item_type": cat,
                "class_date": cdate,
                "capture_time": r.capture_time,
                "dest_path": r.dest_path,
                "filename": p.name,
                "is_image": is_image_file(p),
                "synced": r.synced,
            }
        )

    subjects_out = []
    for code in sorted(tree.keys()):
        cats_out = {}
        total_count = 0
        for cat_key in ("class", "drive", "assignment", "other"):
            date_groups = []
            for cdate in sorted(tree[code][cat_key].keys(), reverse=True):
                items = tree[code][cat_key][cdate]
                total_count += len(items)
                pdf_path = class_dir(cfg, code, cdate) / "class.pdf" if cat_key == "class" else None
                date_groups.append(
                    {
                        "date": cdate,
                        "items": items,
                        "pdf_path": str(pdf_path) if pdf_path and pdf_path.exists() else None,
                    }
                )
            cats_out[cat_key] = date_groups
        subjects_out.append(
            {
                "code": code,
                "name": tt.subjects.get(code, code),
                "total_count": total_count,
                "categories": cats_out,
            }
        )

    # Also list any custom PDFs in Uni/<semester>/Exports
    exports_dir = cfg.uni_dir / cfg.semester_name / "Exports"
    exports = []
    if exports_dir.exists():
        for pdf in sorted(exports_dir.glob("*.pdf"), key=lambda x: x.stat().st_mtime, reverse=True):
            exports.append({"name": pdf.name, "path": str(pdf)})

    return {
        "semester_name": cfg.semester_name,
        "subjects": subjects_out,
        "batches": batches,
        "exports": exports,
    }


def delete_filed_item(cfg: Config, row_id: int, *, dry_run: bool = False) -> dict:
    """Delete a filed copy inside Uni/ (never touches DCIM) and rebuild class.pdf if needed."""
    with Ledger(cfg.ledger_path) as ledger:
        rows = ledger.query_library(limit=2000)
        target = next((r for r in rows if r.id == row_id), None)
        if not target:
            raise ValueError("Item not found in ledger.")

        uni_root = cfg.uni_dir.resolve()
        if target.dest_path:
            dest = Path(target.dest_path).resolve()
            if dest.is_relative_to(uni_root) and dest.exists() and not dry_run:
                dest.unlink()

        if not dry_run:
            ledger.delete_row_by_id(row_id)

        if target.item_type == "class" and target.subject:
            folder = class_dir(cfg, target.subject, target.class_date)
            remaining = ledger.get_class_photos(target.subject, target.class_date)
            build_class_pdf(
                folder=folder,
                rows=remaining,
                ledger=ledger,
                max_edge=cfg.pdf_max_edge,
                jpeg_quality=cfg.pdf_jpeg_quality,
                dry_run=dry_run,
            )
            if not dry_run and folder.exists():
                try:
                    folder.rmdir()
                except OSError:
                    pass

    return {"deleted": True}


def export_custom_pdf(
    cfg: Config,
    *,
    item_ids: list[int] | None = None,
    subjects: list[str] | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    title: str = "",
    cover_note: str = "",
    include_dividers: bool = True,
    output_name: str = "",
    dry_run: bool = False,
) -> dict:
    """Build a custom PDF from selected items OR (subjects + date range)."""
    tt = load_timetable(cfg.timetable_path)
    with Ledger(cfg.ledger_path) as ledger:
        all_rows = ledger.query_library(limit=3000)

    selected_rows: list[LedgerRow] = []
    if item_ids:
        id_set = set(item_ids)
        selected_rows = [r for r in all_rows if r.id in id_set]
    else:
        subj_set = {s.strip().upper() for s in subjects} if subjects else None
        for r in all_rows:
            if subj_set and (r.subject not in subj_set):
                continue
            if date_from and r.class_date < date_from:
                continue
            if date_to and r.class_date > date_to:
                continue
            selected_rows.append(r)

    image_items = []
    for r in sorted(selected_rows, key=lambda x: (x.class_date, x.subject or "", x.capture_time, x.id)):
        if not r.dest_path:
            continue
        p = Path(r.dest_path)
        if p.exists() and is_image_file(p):
            image_items.append(
                {
                    "path": p,
                    "subject": r.subject or "",
                    "subject_name": tt.subjects.get(r.subject or "", r.subject or ""),
                    "class_date": r.class_date,
                }
            )

    if not image_items:
        raise ValueError("No images matched your selection.")

    raw_slug = output_name.strip() or title.strip() or f"notes_export_{date.today().isoformat()}"
    safe_slug = re.sub(r"[^A-Za-z0-9._-]+", "_", raw_slug).strip("_") or "notes_export"
    if not safe_slug.lower().endswith(".pdf"):
        safe_slug += ".pdf"

    out_path = cfg.uni_dir / cfg.semester_name / "Exports" / safe_slug
    pages = build_custom_pdf(
        output_pdf=out_path,
        items=image_items,
        max_edge=cfg.pdf_max_edge,
        jpeg_quality=cfg.pdf_jpeg_quality,
        title=title,
        cover_note=cover_note,
        include_dividers=include_dividers,
        dry_run=dry_run,
    )
    return {"pdf_path": str(out_path), "filename": out_path.name, "pages": pages, "photos": len(image_items)}
