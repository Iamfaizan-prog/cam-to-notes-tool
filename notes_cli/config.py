from __future__ import annotations

from dataclasses import asdict, dataclass
import os
from pathlib import Path
import tomllib

DEFAULT_CONFIG_PATH = Path("~/.config/notes/config.toml")


@dataclass
class Config:
    config_path: Path
    active_term: str
    semester_name: str
    grace_before_min: int
    grace_after_min: int
    pdf_max_edge: int
    pdf_jpeg_quality: int
    dcim_dir: Path
    uni_dir: Path
    data_dir: Path
    timetable_path: Path
    ledger_path: Path
    queue_path: Path
    rclone_remote: str
    rclone_folder: str


def resolve_config_path(explicit: str | None = None) -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()
    env_path = os.environ.get("NOTES_CONFIG")
    if env_path:
        return Path(env_path).expanduser().resolve()
    return DEFAULT_CONFIG_PATH.expanduser().resolve()


def _expand(raw: str) -> Path:
    return Path(raw).expanduser().resolve()


def _is_broken_file_path_str(raw: str) -> bool:
    val = str(raw or "").strip()
    if not val or val in (".", "..") or val.endswith(("/", "\\")):
        return True
    try:
        p = Path(val).expanduser().resolve()
        return p.exists() and p.is_dir()
    except OSError:
        return True


def _is_broken_dir_path_str(raw: str) -> bool:
    val = str(raw or "").strip()
    if not val or val in (".", ".."):
        return True
    try:
        p = Path(val).expanduser().resolve()
        return p.exists() and not p.is_dir()
    except OSError:
        return True


def default_raw_config(config_path: Path | None = None) -> dict:
    cfg_dir = config_path.parent if config_path else Path("~/.config/notes")
    return {
        "active_term": "semester",
        "semester_name": "Fall-2026",
        "grace_before_min": 15,
        "grace_after_min": 20,
        "pdf_max_edge": 2200,
        "pdf_jpeg_quality": 80,
        "dcim_dir": "~/storage/dcim/Camera",
        "uni_dir": "~/storage/shared/Uni",
        "data_dir": "~/.local/share/notes",
        "timetable_path": str(cfg_dir / "timetable.toml"),
        "ledger_path": "~/.local/share/notes/ledger.db",
        "queue_path": "~/.local/share/notes/queue.json",
        "rclone_remote": "gdrive",
        "rclone_folder": "UniBackup",
    }


def load_raw_config(config_path: Path) -> dict:
    defaults = default_raw_config(config_path)
    if not config_path.exists():
        return defaults
    try:
        with config_path.open("rb") as f:
            data = tomllib.load(f)
    except Exception:
        return defaults

    merged = dict(defaults)
    merged.update(data)

    # Auto-repair broken paths from earlier bad configs (e.g. "." or folders in file fields)
    active_term = str(merged.get("active_term", "")).strip().lower()
    merged["active_term"] = active_term if active_term in ("semester", "summer") else defaults["active_term"]

    semester_name = str(merged.get("semester_name") or "").strip()
    if not semester_name or semester_name in (".", "..") or "/" in semester_name or "\\" in semester_name:
        merged["semester_name"] = defaults["semester_name"]
    else:
        merged["semester_name"] = semester_name

    if _is_broken_dir_path_str(str(merged.get("dcim_dir", ""))):
        merged["dcim_dir"] = defaults["dcim_dir"]
    if _is_broken_dir_path_str(str(merged.get("uni_dir", ""))):
        merged["uni_dir"] = defaults["uni_dir"]
    if _is_broken_dir_path_str(str(merged.get("data_dir", ""))):
        merged["data_dir"] = defaults["data_dir"]
    data_dir_str = str(merged["data_dir"]).strip()

    if _is_broken_file_path_str(str(merged.get("timetable_path", ""))):
        merged["timetable_path"] = defaults["timetable_path"]
    if _is_broken_file_path_str(str(merged.get("ledger_path", ""))):
        merged["ledger_path"] = str(Path(data_dir_str) / "ledger.db")
    if _is_broken_file_path_str(str(merged.get("queue_path", ""))):
        merged["queue_path"] = str(Path(data_dir_str) / "queue.json")
    return merged


def _validate_file_path_str(label: str, raw: str) -> Path:
    val = str(raw or "").strip()
    if not val or val in (".", "..") or val.endswith(("/", "\\")):
        raise ValueError(
            f"{label} must be a file path (e.g. ~/.config/notes/timetable.toml), not '{val}'."
        )
    p = Path(val).expanduser().resolve()
    if p.exists() and p.is_dir():
        raise ValueError(f"{label} points to a folder ({p}), expected a file path.")
    return p


def _validate_dir_path_str(label: str, raw: str) -> Path:
    val = str(raw or "").strip()
    if not val or val in (".", ".."):
        raise ValueError(
            f"{label} must be a folder path (e.g. ~/Uni), not '{val}'."
        )
    p = Path(val).expanduser().resolve()
    if p.exists() and not p.is_dir():
        raise ValueError(f"{label} points to a file ({p}), expected a folder.")
    return p


def validate_raw_config(raw: dict) -> dict:
    active_term = str(raw.get("active_term", "semester")).strip().lower()
    if active_term not in ("semester", "summer"):
        raise ValueError("active_term must be 'semester' or 'summer'.")

    semester_name = str(raw.get("semester_name", "")).strip()
    if not semester_name or semester_name in (".", "..") or "/" in semester_name or "\\" in semester_name:
        raise ValueError("Semester folder name must be a valid folder name (e.g. Fall-2026).")

    grace_before = int(raw.get("grace_before_min", 15))
    grace_after = int(raw.get("grace_after_min", 20))
    if grace_before < 0 or grace_after < 0 or grace_before > 180 or grace_after > 180:
        raise ValueError("Grace minutes must be between 0 and 180.")

    pdf_max_edge = int(raw.get("pdf_max_edge", 2200))
    if pdf_max_edge < 400 or pdf_max_edge > 10000:
        raise ValueError("PDF max edge must be between 400 and 10000 px.")

    pdf_quality = int(raw.get("pdf_jpeg_quality", 80))
    if pdf_quality < 20 or pdf_quality > 100:
        raise ValueError("PDF JPEG quality must be between 20 and 100.")

    dcim_p = _validate_dir_path_str("DCIM Camera folder", str(raw.get("dcim_dir", "")))
    uni_p = _validate_dir_path_str("Uni output folder", str(raw.get("uni_dir", "")))
    data_p = _validate_dir_path_str("App data folder", str(raw.get("data_dir", "")))
    tt_p = _validate_file_path_str("Timetable file path", str(raw.get("timetable_path", "")))
    ledger_p = _validate_file_path_str("Ledger file path", str(raw.get("ledger_path", "")))
    queue_p = _validate_file_path_str("Queue file path", str(raw.get("queue_path", "")))

    dir_paths = {"dcim_dir": dcim_p, "uni_dir": uni_p, "data_dir": data_p}
    file_paths = {"timetable_path": tt_p, "ledger_path": ledger_p, "queue_path": queue_p}
    for dk, dp in dir_paths.items():
        for fk, fp in file_paths.items():
            if dp == fp:
                raise ValueError(f"{dk} cannot be the same path as {fk} ({dp}).")

    rclone_remote = str(raw.get("rclone_remote", "")).strip().rstrip(":")
    rclone_folder = str(raw.get("rclone_folder", "")).strip().strip("/")
    if not rclone_remote:
        raise ValueError("rclone remote name cannot be empty.")
    if not rclone_folder:
        raise ValueError("rclone backup folder cannot be empty.")

    return {
        "active_term": active_term,
        "semester_name": semester_name,
        "grace_before_min": grace_before,
        "grace_after_min": grace_after,
        "pdf_max_edge": pdf_max_edge,
        "pdf_jpeg_quality": pdf_quality,
        "dcim_dir": str(raw["dcim_dir"]).strip(),
        "uni_dir": str(raw["uni_dir"]).strip(),
        "data_dir": str(raw["data_dir"]).strip(),
        "timetable_path": str(raw["timetable_path"]).strip(),
        "ledger_path": str(raw["ledger_path"]).strip(),
        "queue_path": str(raw["queue_path"]).strip(),
        "rclone_remote": rclone_remote,
        "rclone_folder": rclone_folder,
    }


def save_raw_config(config_path: Path, raw: dict) -> Config:
    clean = validate_raw_config(raw)
    cfg_target = config_path.expanduser().resolve()
    for key in ("dcim_dir", "uni_dir", "data_dir", "timetable_path", "ledger_path", "queue_path"):
        if Path(clean[key]).expanduser().resolve() == cfg_target:
            raise ValueError(f"{key} cannot point to config.toml itself ({cfg_target}).")
    text = format_config_toml(**clean)
    config_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = config_path.with_suffix(".toml.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, config_path)
    return load_config(config_path)


def config_to_raw(cfg: Config) -> dict:
    d = asdict(cfg)
    d.pop("config_path", None)
    for key in ("dcim_dir", "uni_dir", "data_dir", "timetable_path", "ledger_path", "queue_path"):
        d[key] = str(d[key])
    return d


def load_config(config_path: Path) -> Config:
    if not config_path.exists():
        raise FileNotFoundError(
            f"Config file not found at {config_path}.\n"
            "Run `notes setup` or open `notes ui` to configure it."
        )

    with config_path.open("rb") as f:
        data = tomllib.load(f)

    required_paths = [
        "dcim_dir",
        "uni_dir",
        "data_dir",
        "timetable_path",
        "ledger_path",
        "queue_path",
    ]
    missing = [k for k in required_paths if not data.get(k)]
    if missing:
        raise ValueError(f"Missing required path keys in config.toml: {', '.join(missing)}")

    _validate_dir_path_str("dcim_dir", str(data["dcim_dir"]))
    _validate_dir_path_str("uni_dir", str(data["uni_dir"]))
    _validate_dir_path_str("data_dir", str(data["data_dir"]))
    _validate_file_path_str("timetable_path", str(data["timetable_path"]))
    _validate_file_path_str("ledger_path", str(data["ledger_path"]))
    _validate_file_path_str("queue_path", str(data["queue_path"]))

    active_term = str(data.get("active_term", "semester")).strip().lower()
    if active_term not in ("semester", "summer"):
        raise ValueError("active_term in config.toml must be 'semester' or 'summer'.")

    semester_name = str(data.get("semester_name", "Semester-1")).strip()
    if not semester_name or semester_name in (".", "..") or "/" in semester_name or "\\" in semester_name:
        raise ValueError("semester_name in config.toml must be a valid folder name (e.g. Fall-2026).")

    return Config(
        config_path=config_path,
        active_term=active_term,
        semester_name=semester_name,
        grace_before_min=int(data.get("grace_before_min", 15)),
        grace_after_min=int(data.get("grace_after_min", 20)),
        pdf_max_edge=int(data.get("pdf_max_edge", 2200)),
        pdf_jpeg_quality=int(data.get("pdf_jpeg_quality", 80)),
        dcim_dir=_expand(data["dcim_dir"]),
        uni_dir=_expand(data["uni_dir"]),
        data_dir=_expand(data["data_dir"]),
        timetable_path=_expand(data["timetable_path"]),
        ledger_path=_expand(data["ledger_path"]),
        queue_path=_expand(data["queue_path"]),
        rclone_remote=str(data.get("rclone_remote", "gdrive")).strip(),
        rclone_folder=str(data.get("rclone_folder", "UniBackup")).strip(),
    )


def format_config_toml(
    *,
    active_term: str,
    semester_name: str,
    grace_before_min: int,
    grace_after_min: int,
    pdf_max_edge: int,
    pdf_jpeg_quality: int,
    dcim_dir: str,
    uni_dir: str,
    data_dir: str,
    timetable_path: str,
    ledger_path: str,
    queue_path: str,
    rclone_remote: str,
    rclone_folder: str,
) -> str:
    def q(val: str) -> str:
        escaped = val.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'

    return "\n".join(
        [
            f"active_term = {q(active_term)}",
            f"semester_name = {q(semester_name)}",
            f"grace_before_min = {grace_before_min}",
            f"grace_after_min = {grace_after_min}",
            f"pdf_max_edge = {pdf_max_edge}",
            f"pdf_jpeg_quality = {pdf_jpeg_quality}",
            "",
            f"dcim_dir = {q(dcim_dir)}",
            f"uni_dir = {q(uni_dir)}",
            f"data_dir = {q(data_dir)}",
            f"timetable_path = {q(timetable_path)}",
            f"ledger_path = {q(ledger_path)}",
            f"queue_path = {q(queue_path)}",
            "",
            f"rclone_remote = {q(rclone_remote)}",
            f"rclone_folder = {q(rclone_folder)}",
            "",
        ]
    )
