from __future__ import annotations

from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
from pathlib import Path
import re
import shutil
import subprocess
import threading
from urllib.parse import parse_qs, unquote, urlparse
import webbrowser
from PIL import Image, ImageOps

from .backup import backup_to_drive
from .config import (
    Config,
    config_to_raw,
    default_raw_config,
    load_raw_config,
    save_raw_config,
)
from .ledger import Ledger
from .review import QueueItem
from .scanner import is_image_file
from .service import (
    add_manual_bytes,
    apply_fixes_by_id,
    commit_reviewed_items,
    delete_filed_item,
    ensure_subject_folders,
    export_custom_pdf,
    get_library_tree,
    get_status_summary,
    list_library_items,
    prepare_date_queue,
    queue_item_to_dict,
    restore_dropped_entry,
    run_doctor_checks,
    scan_unsorted_dates,
    undo_last_batch,
)
from .timetable import (
    Timetable,
    dict_to_timetable,
    load_timetable,
    save_timetable,
    timetable_to_dict,
)

UI_HTML_PATH = Path(__file__).with_name("ui.html")


def _safe_media_path(cfg: Config, raw_path: str, *, allow_dcim: bool = True) -> Path | None:
    if not raw_path:
        return None
    try:
        resolved = Path(raw_path).expanduser().resolve()
    except OSError:
        return None
    if resolved.is_relative_to(cfg.uni_dir.resolve()):
        return resolved
    if allow_dcim and resolved.is_relative_to(cfg.dcim_dir.resolve()):
        return resolved
    return None


def _browse_directories(raw_path: str, *, include_files: bool = False) -> dict:
    try:
        target = Path(raw_path).expanduser().resolve() if raw_path else Path.home().resolve()
    except OSError:
        target = Path.home().resolve()
    if not target.exists() or not target.is_dir():
        target = Path.home().resolve()

    dirs: list[dict[str, str]] = []
    files: list[dict[str, object]] = []
    image_count = 0
    readable = True
    try:
        for entry in sorted(target.iterdir(), key=lambda p: p.name.lower()):
            if entry.name.startswith("."):
                continue
            if entry.is_dir():
                dirs.append({"name": entry.name, "path": str(entry)})
            elif entry.is_file():
                if is_image_file(entry):
                    image_count += 1
                if include_files:
                    files.append(
                        {
                            "name": entry.name,
                            "path": str(entry),
                            "size_kb": round(entry.stat().st_size / 1024, 1),
                        }
                    )
    except PermissionError:
        readable = False

    parent = str(target.parent) if target.parent != target else None
    return {
        "current": str(target),
        "parent": parent,
        "dirs": dirs,
        "files": files,
        "image_count": image_count,
        "readable": readable,
    }


def _check_path_status(raw_path: str, kind: str) -> dict:
    val = (raw_path or "").strip()
    if not val:
        return {"ok": False, "message": "Required"}
    try:
        p = Path(val).expanduser().resolve()
    except OSError as exc:
        return {"ok": False, "message": str(exc)}

    if kind == "file":
        if val in (".", "..") or val.endswith(("/", "\\")) or (p.exists() and p.is_dir()):
            return {"ok": False, "message": "Must be a file path, not a folder"}
        if p.exists():
            return {"ok": True, "message": f"File ready ({p.name})"}
        return {"ok": True, "message": f"Will be created ({p.name})"}

    if val in (".", ".."):
        return {"ok": False, "message": "Choose a dedicated folder (not '.' or '..')"}
    if p.exists() and p.is_file():
        return {"ok": False, "message": "Points to a file, expected a folder"}
    if p.exists() and p.is_dir():
        try:
            imgs = sum(1 for e in p.iterdir() if is_image_file(e))
            return {
                "ok": True,
                "message": f"Ready ({imgs} photo(s) inside)" if imgs else "Folder ready",
            }
        except PermissionError:
            return {"ok": False, "message": "No permission (run termux-setup-storage)"}
    return {"ok": True, "message": "Folder will be created automatically"}


def make_handler(
    cfg: Config | None,
    dry_run: bool = False,
    config_path: Path | None = None,
) -> type[BaseHTTPRequestHandler]:
    resolved_cfg_path = config_path or (
        cfg.config_path if cfg else Path("~/.config/notes/config.toml").expanduser()
    )
    state_lock = threading.Lock()
    app_state: dict = {
        "cfg": cfg,
        "cfg_path": resolved_cfg_path,
        "dry_run": dry_run,
    }

    def get_cfg() -> Config | None:
        with state_lock:
            return app_state["cfg"]

    def is_dry() -> bool:
        with state_lock:
            return bool(app_state["dry_run"])

    class NotesUIHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def _send_json(self, code: int, payload: dict) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self) -> dict:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            return json.loads(raw.decode("utf-8"))

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)
            cur_cfg = get_cfg()
            cur_dry = is_dry()

            if parsed.path == "/":
                body = UI_HTML_PATH.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if parsed.path == "/api/browse-dirs":
                raw_p = (qs.get("path") or [""])[0]
                include_files = (qs.get("files") or ["0"])[0] == "1"
                self._send_json(200, _browse_directories(raw_p, include_files=include_files))
                return

            if parsed.path == "/api/check-path":
                raw_p = (qs.get("path") or [""])[0]
                kind = (qs.get("kind") or ["dir"])[0]
                self._send_json(200, _check_path_status(raw_p, kind))
                return

            if parsed.path == "/api/bootstrap":
                with state_lock:
                    cpath = app_state["cfg_path"]
                raw_cfg = config_to_raw(cur_cfg) if cur_cfg else load_raw_config(cpath)
                tt_dict = {"subjects": {}, "semester": [], "summer": [], "overrides": []}
                tt_file = Path(raw_cfg["timetable_path"]).expanduser()
                if cur_cfg and cur_cfg.timetable_path.exists():
                    try:
                        tt_dict = timetable_to_dict(load_timetable(cur_cfg.timetable_path))
                    except Exception:
                        pass
                elif tt_file.exists() and tt_file.is_file():
                    try:
                        tt_dict = timetable_to_dict(load_timetable(tt_file))
                    except Exception:
                        pass

                has_subjects = bool(tt_dict.get("subjects"))
                configured = (
                    cur_cfg is not None
                    and cpath.exists()
                    and cur_cfg.timetable_path.exists()
                    and has_subjects
                )
                unsorted_dates = []
                if configured and cur_cfg:
                    try:
                        unsorted_dates = scan_unsorted_dates(cur_cfg, days=60)
                    except Exception:
                        unsorted_dates = []
                self._send_json(
                    200,
                    {
                        "configured": configured,
                        "config_exists": cpath.exists(),
                        "needs_repair": cpath.exists() and cur_cfg is None,
                        "has_subjects": has_subjects,
                        "config_path": str(cpath),
                        "dry_run": cur_dry,
                        "config": raw_cfg,
                        "timetable": tt_dict,
                        "unsorted_dates": unsorted_dates,
                    },
                )
                return

            if parsed.path == "/api/config":
                with state_lock:
                    cpath = app_state["cfg_path"]
                raw_cfg = load_raw_config(cpath) if cpath.exists() else default_raw_config(cpath)
                self._send_json(200, {"config_path": str(cpath), "config": raw_cfg, "exists": cpath.exists()})
                return

            if parsed.path == "/api/doctor":
                with state_lock:
                    cpath = app_state["cfg_path"]
                checks = run_doctor_checks(cpath)
                status = (
                    get_status_summary(cur_cfg)
                    if cur_cfg and cur_cfg.timetable_path.exists()
                    else None
                )
                self._send_json(200, {"checks": checks, "status": status})
                return

            if cur_cfg is None:
                self._send_json(400, {"error": "Please finish the quick setup first."})
                return

            if parsed.path == "/api/timetable":
                if not cur_cfg.timetable_path.exists():
                    self._send_json(200, {"subjects": {}, "semester": [], "summer": [], "overrides": []})
                    return
                try:
                    tt = load_timetable(cur_cfg.timetable_path)
                    self._send_json(200, timetable_to_dict(tt))
                except Exception as exc:
                    self._send_json(400, {"error": str(exc)})
                return

            if parsed.path == "/api/queue":
                date_str = (qs.get("date") or [date.today().isoformat()])[0]
                try:
                    target_d = date.fromisoformat(date_str)
                    tt, items, skipped, corrupt, slots, dropped = prepare_date_queue(cur_cfg, target_d)
                    self._send_json(
                        200,
                        {
                            "date": target_d.isoformat(),
                            "subjects": tt.subjects,
                            "items": [queue_item_to_dict(i) for i in items],
                            "skipped": skipped,
                            "corrupt": [p.name for p in corrupt],
                            "slots": slots,
                            "dropped": dropped,
                            "dry_run": cur_dry,
                        },
                    )
                except Exception as exc:
                    self._send_json(400, {"error": str(exc)})
                return

            if parsed.path == "/api/library":
                subj = (qs.get("subject") or [""])[0].strip().upper() or None
                itype = (qs.get("type") or [""])[0].strip().lower() or None
                cdate = (qs.get("date") or [""])[0].strip() or None
                try:
                    res = list_library_items(
                        cur_cfg, subject=subj, item_type=itype, date_iso=cdate
                    )
                    self._send_json(200, res)
                except Exception as exc:
                    self._send_json(400, {"error": str(exc)})
                return

            if parsed.path == "/api/library-tree":
                try:
                    self._send_json(200, get_library_tree(cur_cfg))
                except Exception as exc:
                    self._send_json(400, {"error": str(exc)})
                return

            if parsed.path == "/api/status":
                try:
                    self._send_json(200, get_status_summary(cur_cfg))
                except Exception as exc:
                    self._send_json(500, {"error": str(exc)})
                return

            if parsed.path == "/api/thumb":
                raw_path = (qs.get("path") or [""])[0]
                full = (qs.get("full") or ["0"])[0] == "1"
                safe_p = _safe_media_path(cur_cfg, raw_path, allow_dcim=True)
                if not safe_p:
                    self._send_json(403, {"error": "Access denied"})
                    return
                if not is_image_file(safe_p):
                    self._send_json(404, {"error": "Image not found"})
                    return
                try:
                    max_dim = 1600 if full else 480
                    with Image.open(safe_p) as raw:
                        img = ImageOps.exif_transpose(raw).convert("RGB")
                        img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
                        buf = BytesIO()
                        img.save(buf, format="JPEG", quality=78)
                        data = buf.getvalue()
                    self.send_response(200)
                    self.send_header("Content-Type", "image/jpeg")
                    self.send_header("Cache-Control", "max-age=300")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except Exception as exc:
                    self._send_json(500, {"error": str(exc)})
                return

            if parsed.path == "/api/pdf":
                raw_path = (qs.get("path") or [""])[0]
                safe_p = _safe_media_path(cur_cfg, raw_path, allow_dcim=False)
                if not safe_p or safe_p.suffix.lower() != ".pdf":
                    self._send_json(403, {"error": "Access denied"})
                    return
                if not safe_p.is_file():
                    self._send_json(404, {"error": "PDF not found"})
                    return
                data = safe_p.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "application/pdf")
                self.send_header("Content-Disposition", f'inline; filename="{safe_p.name}"')
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return

            self._send_json(404, {"error": "Not found"})

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            cur_cfg = get_cfg()
            cur_dry = is_dry()

            if parsed.path == "/api/mkdir":
                try:
                    body = self._read_json()
                    parent = Path(str(body.get("parent", ""))).expanduser().resolve()
                    name = str(body.get("name", "")).strip()
                    if not name or "/" in name or "\\" in name or name in (".", ".."):
                        raise ValueError("Enter a simple folder name without slashes.")
                    if not parent.exists() or not parent.is_dir():
                        raise ValueError("Parent folder does not exist.")
                    new_dir = parent / re.sub(r"^\.+", "", name).strip()
                    if not new_dir.name:
                        raise ValueError("Invalid folder name.")
                    new_dir.mkdir(parents=True, exist_ok=True)
                    self._send_json(200, {"path": str(new_dir)})
                except Exception as exc:
                    self._send_json(400, {"error": str(exc)})
                return

            if parsed.path == "/api/dry-run":
                try:
                    body = self._read_json()
                    with state_lock:
                        app_state["dry_run"] = bool(body.get("dry_run", False))
                        val = app_state["dry_run"]
                    self._send_json(200, {"dry_run": val})
                except Exception as exc:
                    self._send_json(400, {"error": str(exc)})
                return

            if parsed.path == "/api/config":
                try:
                    body = self._read_json()
                    with state_lock:
                        cpath = app_state["cfg_path"]
                    new_cfg = save_raw_config(cpath, body)
                    if not new_cfg.timetable_path.exists():
                        save_timetable(
                            new_cfg.timetable_path,
                            Timetable(subjects={}, terms={"semester": [], "summer": []}, overrides=[]),
                        )
                    new_cfg.data_dir.mkdir(parents=True, exist_ok=True)
                    new_cfg.uni_dir.mkdir(parents=True, exist_ok=True)
                    with Ledger(new_cfg.ledger_path):
                        pass
                    if new_cfg.timetable_path.exists():
                        try:
                            tt = load_timetable(new_cfg.timetable_path)
                            ensure_subject_folders(new_cfg, tt.subjects)
                        except Exception:
                            pass
                    with state_lock:
                        app_state["cfg"] = new_cfg
                    self._send_json(200, {"ok": True, "config": config_to_raw(new_cfg)})
                except Exception as exc:
                    self._send_json(400, {"error": str(exc)})
                return

            if parsed.path == "/api/shutdown":
                self._send_json(200, {"ok": True})
                threading.Timer(0.15, self.server.shutdown).start()
                return

            if cur_cfg is None:
                self._send_json(400, {"error": "Save Step 1 (Folders) first."})
                return

            if parsed.path == "/api/timetable":
                try:
                    body = self._read_json()
                    tt = dict_to_timetable(body)
                    save_timetable(cur_cfg.timetable_path, tt)
                    ensure_subject_folders(cur_cfg, tt.subjects)
                    self._send_json(200, {"ok": True, "timetable": timetable_to_dict(tt)})
                except Exception as exc:
                    self._send_json(400, {"error": str(exc)})
                return

            if parsed.path == "/api/commit":
                try:
                    body = self._read_json()
                    date_iso = date.fromisoformat(body["date"]).isoformat()
                    tt = load_timetable(cur_cfg.timetable_path)
                    items: list[QueueItem] = []
                    for raw in body.get("items", []):
                        subj = raw.get("proposed_subject")
                        if subj:
                            subj = str(subj).strip().upper()
                            if subj not in tt.subjects:
                                raise ValueError(f"Unknown subject '{subj}'.")
                        items.append(
                            QueueItem(
                                index=int(raw["index"]),
                                source_path=str(raw["source_path"]),
                                filename=str(raw["filename"]),
                                sha256=str(raw["sha256"]),
                                capture_time=str(raw["capture_time"]),
                                time_source=str(raw["time_source"]),
                                uncertain=bool(raw["uncertain"]),
                                proposed_subject=subj,
                                include=bool(raw["include"]),
                                match_status=str(raw.get("match_status", "matched")),
                                candidates=list(raw.get("candidates", [])),
                            )
                        )
                    res = commit_reviewed_items(cur_cfg, date_iso, items, dry_run=cur_dry)
                    self._send_json(200, res)
                except Exception as exc:
                    self._send_json(400, {"error": str(exc)})
                return

            if parsed.path == "/api/restore-dropped":
                try:
                    body = self._read_json()
                    restore_dropped_entry(cur_cfg, int(body["id"]), dry_run=cur_dry)
                    self._send_json(200, {"ok": True})
                except Exception as exc:
                    self._send_json(400, {"error": str(exc)})
                return

            if parsed.path == "/api/fix":
                try:
                    body = self._read_json()
                    date_iso = date.fromisoformat(body["date"]).isoformat()
                    moves = {int(k): str(v).strip().upper() for k, v in body.get("moves", {}).items()}
                    res = apply_fixes_by_id(cur_cfg, date_iso, moves, dry_run=cur_dry)
                    self._send_json(200, res)
                except Exception as exc:
                    self._send_json(400, {"error": str(exc)})
                return

            if parsed.path == "/api/delete-item":
                try:
                    body = self._read_json()
                    res = delete_filed_item(cur_cfg, int(body["id"]), dry_run=cur_dry)
                    self._send_json(200, res)
                except Exception as exc:
                    self._send_json(400, {"error": str(exc)})
                return

            if parsed.path == "/api/export-pdf":
                try:
                    body = self._read_json()
                    res = export_custom_pdf(
                        cur_cfg,
                        item_ids=[int(x) for x in body["item_ids"]] if body.get("item_ids") else None,
                        subjects=body.get("subjects") or None,
                        date_from=body.get("date_from") or None,
                        date_to=body.get("date_to") or None,
                        title=str(body.get("title") or ""),
                        cover_note=str(body.get("cover_note") or ""),
                        include_dividers=bool(body.get("include_dividers", True)),
                        output_name=str(body.get("output_name") or ""),
                        dry_run=cur_dry,
                    )
                    self._send_json(200, res)
                except Exception as exc:
                    self._send_json(400, {"error": str(exc)})
                return

            if parsed.path == "/api/undo":
                try:
                    res = undo_last_batch(cur_cfg, dry_run=cur_dry)
                    self._send_json(200, res)
                except Exception as exc:
                    self._send_json(400, {"error": str(exc)})
                return

            if parsed.path == "/api/add":
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if length <= 0 or length > 50 * 1024 * 1024:
                        raise ValueError("File must be between 1 byte and 50 MB.")
                    content = self.rfile.read(length)
                    filename = unquote(self.headers.get("X-Filename", "upload.bin"))
                    subject = self.headers.get("X-Subject", "")
                    date_iso = self.headers.get("X-Date") or date.today().isoformat()
                    item_type = self.headers.get("X-Type", "other")
                    skip_backup = self.headers.get("X-Skip-Backup", "0") == "1"
                    res = add_manual_bytes(
                        cur_cfg,
                        filename=filename,
                        content=content,
                        source_label=f"web-upload:{filename}",
                        subject=subject,
                        date_iso=date_iso,
                        item_type=item_type,
                        run_backup=not skip_backup,
                        dry_run=cur_dry,
                    )
                    self._send_json(200, res)
                except Exception as exc:
                    self._send_json(400, {"error": str(exc)})
                return

            if parsed.path == "/api/add-local":
                try:
                    body = self._read_json()
                    src = Path(str(body["path"])).expanduser().resolve()
                    if not src.exists() or not src.is_file():
                        raise ValueError(f"File not found: {src}")
                    res = add_manual_bytes(
                        cur_cfg,
                        filename=src.name,
                        content=src.read_bytes(),
                        source_label=str(src),
                        subject=str(body["subject"]),
                        date_iso=str(body.get("date") or date.today().isoformat()),
                        item_type=str(body.get("type") or "other"),
                        run_backup=not bool(body.get("skip_backup", False)),
                        dry_run=cur_dry,
                    )
                    self._send_json(200, res)
                except Exception as exc:
                    self._send_json(400, {"error": str(exc)})
                return

            if parsed.path == "/api/backup":
                try:
                    with Ledger(cur_cfg.ledger_path) as ledger:
                        ok, uploaded = backup_to_drive(cur_cfg, ledger, dry_run=cur_dry)
                    self._send_json(200, {"ok": ok, "uploaded": uploaded if ok else 0})
                except Exception as exc:
                    self._send_json(500, {"error": str(exc)})
                return

            self._send_json(404, {"error": "Not found"})

    return NotesUIHandler


def _open_browser(url: str) -> None:
    if shutil.which("termux-open-url"):
        subprocess.Popen(["termux-open-url", url])
    elif shutil.which("termux-open"):
        subprocess.Popen(["termux-open", url])
    else:
        webbrowser.open(url)


def serve_ui(
    cfg: Config | None,
    *,
    config_path: Path | None = None,
    target_date_str: str | None = None,
    port: int = 8765,
    open_browser: bool = True,
    dry_run: bool = False,
) -> int:
    if target_date_str:
        try:
            date_param = f"?date={date.fromisoformat(target_date_str).isoformat()}"
        except ValueError:
            print(f"Invalid date '{target_date_str}'. Use YYYY-MM-DD.")
            return 1
    else:
        date_param = ""

    handler_cls = make_handler(cfg, dry_run=dry_run, config_path=config_path)
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), handler_cls)
    except OSError as exc:
        print(f"Could not start UI on port {port}: {exc}")
        print(f"Try another port: notes ui --port {port + 1}")
        return 1

    url = f"http://127.0.0.1:{port}/{date_param}"
    print(f"notes UI running at {url}")
    if cfg is None:
        print("Setup / Settings will open directly in your browser.")
    if dry_run:
        print("[PREVIEW / DRY-RUN mode — no files will be written]")
    print("Press Ctrl+C or click 'Quit' in the browser to stop.")

    if open_browser:
        threading.Timer(0.25, _open_browser, args=(url,)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped notes UI.")
    finally:
        server.server_close()
    return 0
