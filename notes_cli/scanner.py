from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
import hashlib
from pathlib import Path
import re
from PIL import Image

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}

# Matches e.g. IMG_20261224_091532.jpg, PXL_20261224_091532123.jpg, 2026-12-24_09-15-32.png
FILENAME_DT_RE = re.compile(
    r"(?<!\d)(\d{4})[-_]?(\d{2})[-_]?(\d{2})[-_T](\d{2})[-_:]?(\d{2})[-_:]?(\d{2})"
)
FILENAME_DATE_ONLY_RE = re.compile(r"(?<!\d)(\d{4})[-_]?(\d{2})[-_]?(\d{2})(?!\d)")


@dataclass
class PhotoInfo:
    path: Path
    sha256: str
    capture_time: datetime
    time_source: str  # "exif" | "filename" | "mtime"
    uncertain: bool


def is_image_file(path: Path) -> bool:
    if not path.is_file():
        return False
    if path.name.startswith("."):
        return False
    return path.suffix.lower() in IMAGE_EXTENSIONS


def compute_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def parse_exif_datetime(path: Path) -> datetime | None:
    """Read EXIF DateTimeOriginal (or DateTime fallback) without decoding pixels."""
    try:
        with Image.open(path) as img:
            exif = img.getexif()
            if not exif:
                return None
            exif_ifd = exif.get_ifd(0x8769)
            raw = (
                exif_ifd.get(36867)  # DateTimeOriginal
                or exif.get(36867)
                or exif_ifd.get(36868)  # DateTimeDigitized
                or exif.get(306)  # DateTime
            )
            if not raw:
                return None
            cleaned = str(raw).replace("\x00", "").strip()
            return datetime.strptime(cleaned[:19], "%Y:%m:%d %H:%M:%S")
    except Exception:
        return None


def parse_filename_datetime(filename: str) -> datetime | None:
    m = FILENAME_DT_RE.search(filename)
    if not m:
        return None
    try:
        y, mo, d, h, mi, s = (int(x) for x in m.groups())
        return datetime(y, mo, d, h, mi, s)
    except ValueError:
        return None


def parse_filename_date_only(filename: str) -> date | None:
    m = FILENAME_DATE_ONLY_RE.search(filename)
    if not m:
        return None
    try:
        y, mo, d = (int(x) for x in m.groups())
        return date(y, mo, d)
    except ValueError:
        return None


def extract_capture_time(path: Path) -> tuple[datetime, str, bool]:
    """Return (capture_datetime, source, uncertain)."""
    exif_dt = parse_exif_datetime(path)
    if exif_dt is not None:
        return exif_dt, "exif", False

    fn_dt = parse_filename_datetime(path.name)
    if fn_dt is not None:
        return fn_dt, "filename", False

    mtime = datetime.fromtimestamp(path.stat().st_mtime)
    return mtime, "mtime", True


def verify_readable_image(path: Path) -> bool:
    """Return True if Pillow can decode the image without crashing."""
    try:
        with Image.open(path) as img:
            img.verify()
        return True
    except Exception:
        return False


def scan_photos_for_date(
    dcim_dir: Path, target_date: date
) -> tuple[list[PhotoInfo], list[Path]]:
    """
    Scan dcim_dir (read-only) for images captured on target_date.
    Returns (valid_photos_sorted, corrupt_paths).
    """
    if not dcim_dir.exists():
        raise FileNotFoundError(f"Camera directory not found: {dcim_dir}")

    photos: list[PhotoInfo] = []
    corrupt: list[Path] = []

    for entry in sorted(dcim_dir.iterdir(), key=lambda p: p.name):
        if not is_image_file(entry):
            continue

        try:
            capture_dt, source, uncertain = extract_capture_time(entry)
        except OSError:
            corrupt.append(entry)
            continue

        if capture_dt.date() != target_date:
            continue

        if not verify_readable_image(entry):
            corrupt.append(entry)
            continue

        try:
            sha = compute_sha256(entry)
        except OSError:
            corrupt.append(entry)
            continue

        photos.append(
            PhotoInfo(
                path=entry,
                sha256=sha,
                capture_time=capture_dt,
                time_source=source,
                uncertain=uncertain,
            )
        )

    photos.sort(key=lambda p: (p.capture_time, p.path.name))
    return photos, corrupt
