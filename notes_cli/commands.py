from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
import shutil
import uuid

from .backup import backup_to_drive
from .config import Config, save_raw_config, validate_raw_config
from .ledger import Ledger
from .pdf_builder import build_class_pdf
from .review import parse_index_spec, run_review_loop
from .scanner import compute_sha256
from .service import (
    apply_fixes_by_id,
    commit_reviewed_items,
    ensure_subject_folders,
    get_status_summary,
    prepare_date_queue,
    run_doctor_checks,
    type_dir,
    undo_last_batch,
    unique_dest_path,
)
from .timetable import (
    WEEKDAYS,
    ClassSlot,
    Timetable,
    is_valid_subject_code,
    load_timetable,
    parse_hhmm,
    save_timetable,
)


def cmd_file(cfg: Config, target_date_str: str | None, dry_run: bool = False) -> int:
    try:
        target_date = date.fromisoformat(target_date_str) if target_date_str else date.today()
    except ValueError:
        print(f"Invalid date '{target_date_str}'. Use YYYY-MM-DD (example: 2026-12-24).")
        return 1

    date_iso = target_date.isoformat()
    try:
        tt, items, skipped_count, corrupt, _, _ = prepare_date_queue(cfg, target_date)
    except ValueError as exc:
        print(str(exc))
        print("Run `notes doctor` to see details.")
        return 1
    except FileNotFoundError as exc:
        print(str(exc))
        print("Run `notes doctor` or check dcim_dir in config.toml.")
        return 1

    for bad in corrupt:
        print(f"Warning: skipped unreadable/corrupt image: {bad.name}")

    if not items:
        print(f"No new camera photos found for {date_iso}.")
        with Ledger(cfg.ledger_path) as ledger:
            pending = ledger.count_pending_uploads()
            uploaded = 0
            if pending > 0:
                print(f"Retrying backup for {pending} pending item(s)...")
                ok, uploaded = backup_to_drive(cfg, ledger, dry_run=dry_run)
                if not ok:
                    uploaded = 0
        print(f"Summary: filed=0, skipped={skipped_count}, unsorted=0, uploaded={uploaded}")
        return 0

    print(f"Found {len(items)} new photo(s) for {date_iso} (term: {cfg.active_term}).")
    reviewed = run_review_loop(
        items=items,
        valid_subjects=tt.subjects,
        queue_path=cfg.queue_path,
        target_date=date_iso,
        dry_run=dry_run,
    )
    if reviewed is None:
        print(f"Summary: filed=0, skipped={skipped_count}, unsorted={len(items)}, uploaded=0")
        return 0

    res = commit_reviewed_items(
        cfg, date_iso, reviewed, skipped_before=skipped_count, dry_run=dry_run
    )
    for pdf_path in res["pdfs_built"]:
        if not dry_run:
            print(f"Built PDF: {pdf_path}")

    print(
        f"Summary: filed={res['filed']}, skipped={res['skipped']}, "
        f"unsorted={res['unsorted']}, uploaded={res['uploaded']}"
    )
    return 0


def cmd_setup(config_path: Path, dry_run: bool = False) -> int:
    print("=== notes setup (tip: you can also do all of this in `notes ui`) ===")
    if config_path.exists():
        ans = input(f"Config already exists at {config_path}. Overwrite? [y/N]: ").strip().lower()
        if ans != "y":
            print("Setup cancelled.")
            return 0

    def ask(prompt: str, default: str) -> str:
        val = input(f"{prompt} [{default}]: ").strip()
        return val if val else default

    def ask_file_path(prompt: str, default: str) -> str:
        while True:
            val = ask(prompt, default)
            p = Path(val).expanduser()
            if val in (".", "..") or val.endswith(("/", "\\")) or (p.exists() and p.is_dir()):
                print(f"  Please enter a file path (like {default}), not a directory.")
                continue
            return val

    def ask_dir_path(prompt: str, default: str) -> str:
        while True:
            val = ask(prompt, default)
            p = Path(val).expanduser()
            if val in (".", ".."):
                print(f"  Please enter a folder path (like {default}), not '{val}'.")
                continue
            if p.exists() and not p.is_dir():
                print(f"  That is a file, not a folder. Please enter a folder path (like {default}).")
                continue
            return val

    semester_name = ask("Semester folder name", "Fall-2026")
    active_term = ask("Active timetable (semester or summer)", "semester").lower()
    if active_term not in ("semester", "summer"):
        active_term = "semester"

    dcim_dir = ask_dir_path("DCIM Camera folder", "~/storage/dcim/Camera")
    uni_dir = ask_dir_path("Uni output folder", "~/storage/shared/Uni")
    data_dir = ask_dir_path("App data folder", "~/.local/share/notes")
    timetable_path_raw = ask_file_path("Timetable file path", str(config_path.parent / "timetable.toml"))
    rclone_remote = ask("rclone remote name", "gdrive")
    rclone_folder = ask("Google Drive backup folder", "UniBackup")

    subjects: dict[str, str] = {}
    print("\nEnter your subjects (leave code blank when finished):")
    while True:
        code = input("  Subject code (e.g. CAL): ").strip().upper()
        if not code:
            if not subjects:
                print("  Please add at least one subject.")
                continue
            break
        if not is_valid_subject_code(code):
            print("  Use 1-16 letters/digits/_/- (example: CAL, PHY, CS101).")
            continue
        name = input(f"  Full name for {code}: ").strip() or code
        subjects[code] = name

    slots: list[ClassSlot] = []
    print(f"\nEnter weekly class times for {active_term} (leave day blank when finished):")
    print(f"  Subjects available: {', '.join(subjects.keys())}")
    while True:
        day = input("  Day (mon/tue/wed/thu/fri/sat/sun, blank to finish): ").strip().lower()[:3]
        if not day:
            break
        if day not in WEEKDAYS:
            print("  Invalid day. Use mon, tue, wed, thu, fri, sat, or sun.")
            continue
        subj = input("  Subject code: ").strip().upper()
        if subj not in subjects:
            print(f"  Unknown subject '{subj}'.")
            continue
        start_s = input("  Start time (HH:MM, e.g. 09:00): ").strip()
        end_s = input("  End time (HH:MM, e.g. 10:30): ").strip()
        try:
            st = parse_hhmm(start_s)
            en = parse_hhmm(end_s)
            if st >= en:
                print("  Start time must be before end time.")
                continue
        except ValueError as exc:
            print(f"  {exc}")
            continue
        room = input("  Room (optional): ").strip()
        slots.append(ClassSlot(subject=subj, day=day, start=st, end=en, room=room))

    raw_cfg = {
        "active_term": active_term,
        "semester_name": semester_name,
        "grace_before_min": 15,
        "grace_after_min": 20,
        "pdf_max_edge": 2200,
        "pdf_jpeg_quality": 80,
        "dcim_dir": dcim_dir,
        "uni_dir": uni_dir,
        "data_dir": data_dir,
        "timetable_path": timetable_path_raw,
        "ledger_path": str(Path(data_dir) / "ledger.db"),
        "queue_path": str(Path(data_dir) / "queue.json"),
        "rclone_remote": rclone_remote,
        "rclone_folder": rclone_folder,
    }
    try:
        validate_raw_config(raw_cfg)
    except ValueError as exc:
        print(f"Invalid setting: {exc}")
        return 1

    tt = Timetable(
        subjects=subjects,
        terms={"semester": slots if active_term == "semester" else [], "summer": slots if active_term == "summer" else []},
        overrides=[],
    )

    if dry_run:
        print(f"\n[DRY-RUN] Would write {config_path}")
        print(f"[DRY-RUN] Would write {Path(timetable_path_raw).expanduser()}")
        return 0

    cfg = save_raw_config(config_path, raw_cfg)
    save_timetable(cfg.timetable_path, tt)
    ensure_subject_folders(cfg, subjects)
    with Ledger(cfg.ledger_path):
        pass

    print(f"\nSaved config: {config_path}")
    print(f"Saved timetable: {cfg.timetable_path}")
    print(f"Created folders in: {cfg.uni_dir / cfg.semester_name}")
    print("Next step: run `notes doctor` or `notes ui`.")
    return 0


def cmd_doctor(config_path: Path) -> int:
    print("=== notes doctor ===")
    checks = run_doctor_checks(config_path)
    has_failure = False
    for c in checks:
        tag = c["status"].upper()
        if tag == "FAIL":
            has_failure = True
        print(f"[{tag:<4}] {c['message']}")

    print()
    if has_failure:
        print("Fix the [FAIL] items above, then run `notes doctor` again.")
        return 1
    print("All checks passed! Run `notes` (or `notes ui`) to file today's photos.")
    return 0


def cmd_undo(cfg: Config, dry_run: bool = False) -> int:
    res = undo_last_batch(cfg, dry_run=dry_run)
    if not res["undone"]:
        print("Nothing to undo.")
        return 0
    print(
        f"Undoing last batch ({res['batch_id']}): "
        f"{res['filed']} filed file(s), {res['dropped']} dropped entry(s)."
    )
    print("Undo complete. Warning: Copies already uploaded to Google Drive remain on Drive.")
    return 0


def cmd_fix(cfg: Config, target_date_str: str, dry_run: bool = False) -> int:
    try:
        date_iso = date.fromisoformat(target_date_str).isoformat()
    except ValueError:
        print(f"Invalid date '{target_date_str}'. Use YYYY-MM-DD.")
        return 1

    tt = load_timetable(cfg.timetable_path)
    with Ledger(cfg.ledger_path) as ledger:
        rows = ledger.get_filed_for_date(date_iso)

    if not rows:
        print(f"No filed class photos found for {date_iso}.")
        return 0

    print(f"Filed class photos for {date_iso}:")
    for i, r in enumerate(rows, start=1):
        fname = Path(r.dest_path).name if r.dest_path else Path(r.source_path).name
        print(f"  {i:>2}. {r.capture_time[11:16]}  {r.subject or '?':<6}  {fname}")

    print("\nEnter moves like `1,3=PHY` or `2-4=CAL`, `q` to quit, Enter when done:")
    moves_by_id: dict[int, str] = {}
    while True:
        cmd = input("Fix> ").strip()
        if cmd == "":
            break
        if cmd.lower() == "q":
            print("Cancelled without changes.")
            return 0
        if "=" not in cmd:
            print("Use format `1=PHY` or `2-4=CAL`.")
            continue
        lhs, rhs = cmd.split("=", 1)
        new_subj = rhs.strip().upper()
        if new_subj not in tt.subjects:
            print(f"Unknown subject '{new_subj}'. Available: {', '.join(sorted(tt.subjects))}")
            continue
        try:
            idxs = parse_index_spec(lhs, len(rows))
            for idx in idxs:
                moves_by_id[rows[idx - 1].id] = new_subj
                print(f"  Queued #{idx} -> {new_subj}")
        except ValueError as exc:
            print(f"Invalid index: {exc}")

    if not moves_by_id:
        print("No changes requested.")
        return 0

    res = apply_fixes_by_id(cfg, date_iso, moves_by_id, dry_run=dry_run)
    print(f"Summary: filed={res['moved']}, skipped=0, unsorted=0, uploaded={res['uploaded']}")
    return 0


def cmd_add(
    cfg: Config,
    file_arg: str,
    subject_arg: str,
    date_arg: str | None,
    type_arg: str,
    dry_run: bool = False,
) -> int:
    src = Path(file_arg).expanduser().resolve()
    if not src.exists() or not src.is_file():
        print(f"File not found: {src}")
        return 1

    tt = load_timetable(cfg.timetable_path)
    subject = subject_arg.strip().upper()
    if subject not in tt.subjects:
        print(f"Unknown subject '{subject}'. Available: {', '.join(sorted(tt.subjects))}")
        return 1

    try:
        target_date = date.fromisoformat(date_arg) if date_arg else date.today()
    except ValueError:
        print(f"Invalid date '{date_arg}'. Use YYYY-MM-DD.")
        return 1

    date_iso = target_date.isoformat()
    sha = compute_sha256(src)

    with Ledger(cfg.ledger_path) as ledger:
        if ledger.has_sha256(sha):
            print(f"Skipped: exact same file is already in the ledger ({src.name}).")
            print("Note: SHA-256 catches exact copies only, not recompressed WhatsApp forwards.")
            print("Summary: filed=0, skipped=1, unsorted=0, uploaded=0")
            return 0

        dest_dir = type_dir(cfg, subject, type_arg, date_iso)
        dest_path = unique_dest_path(dest_dir, src.name)
        batch_id = uuid.uuid4().hex[:12]

        if dry_run:
            print(f"[DRY-RUN] Would copy {src} -> {dest_path}")
        else:
            dest_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest_path)
            ledger.add_entry(
                sha256=sha,
                source_path=str(src),
                dest_path=str(dest_path),
                subject=subject,
                capture_time=datetime.now().isoformat(timespec="seconds"),
                time_source="manual",
                uncertain=False,
                included=True,
                synced=False,
                batch_id=batch_id,
                item_type=type_arg,
                class_date=date_iso,
            )

        if type_arg == "class":
            rows = ledger.get_class_photos(subject, date_iso)
            build_class_pdf(
                folder=dest_dir,
                rows=rows,
                ledger=ledger,
                max_edge=cfg.pdf_max_edge,
                jpeg_quality=cfg.pdf_jpeg_quality,
                dry_run=dry_run,
            )

        ok, uploaded = backup_to_drive(cfg, ledger, dry_run=dry_run)
        if not ok:
            uploaded = 0

    print(f"Summary: filed=1, skipped=0, unsorted=0, uploaded={uploaded}")
    return 0


def cmd_status(cfg: Config) -> int:
    st = get_status_summary(cfg)
    print("=== notes status ===")
    print(f"Term / Semester : {st['active_term']} / {st['semester_name']}")
    print(f"Pending uploads : {st['pending_uploads']}")
    print(f"Unsorted today  : {st['unsorted_today']}")
    print(f"Unsorted (7d)   : {st['unsorted_7d']}")
    print(f"Last backup     : {st['last_backup']}")
    print(f"Storage used    : {st['storage_mb']:.2f} MB ({st['uni_dir']})")
    if st["unsorted_today"] > 0:
        print("\nNext step: run `notes` or `notes ui` to file today's photos.")
    elif st["pending_uploads"] > 0:
        print("\nNext step: run `notes` when online to upload pending backups.")
    return 0
