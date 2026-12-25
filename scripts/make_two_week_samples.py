#!/usr/bin/env python3
"""Generate a two-week sample dataset for the `notes` demo.

Creates:
  sample_data_2weeks/config.toml
  sample_data_2weeks/timetable.toml
  sample_data_2weeks/dcim/Camera/*.jpg  (simulated whiteboard photos)
  sample_data_2weeks/uni/               (empty output folder)
  sample_data_2weeks/data/              (empty ledger folder)

Run from anywhere:
  python3 scripts/make_two_week_samples.py
"""

from __future__ import annotations

from pathlib import Path
import shutil

from PIL import Image, ImageDraw

REPO_ROOT = Path(__file__).resolve().parent.parent
BASE = REPO_ROOT / "sample_data_2weeks"
CAMERA = BASE / "dcim" / "Camera"

SUBJECT_COLORS = {
    "CAL": (205, 225, 255),
    "PHY": (255, 215, 215),
    "CS": (205, 245, 215),
    "ENG": (255, 240, 195),
    "GAP": (235, 235, 235),
}

# (filename, EXIF timestamp, subject label, text on the fake whiteboard)
PHOTOS: list[tuple[str, str, str, str]] = [
    # --- Week 1: Mon 2026-12-14 ---
    ("IMG_20261214_090500.jpg", "2026:12:14 09:05:00", "CAL", "CAL 09:05 Limits"),
    ("IMG_20261214_095000.jpg", "2026:12:14 09:50:00", "CAL", "CAL 09:50 Continuity"),
    ("IMG_20261214_111000.jpg", "2026:12:14 11:10:00", "PHY", "PHY 11:10 Vectors"),
    # --- Tue 2026-12-15 ---
    ("IMG_20261215_124500.jpg", "2026:12:15 12:45:00", "GAP", "GAP 12:45 before CS"),
    ("IMG_20261215_143000.jpg", "2026:12:15 14:30:00", "CS", "CS 14:30 Linked lists"),
    ("IMG_20261215_154000.jpg", "2026:12:15 15:40:00", "CS", "CS 15:40 Stacks"),
    # --- Wed 2026-12-16 (ENG cancelled via override) ---
    ("IMG_20261216_091000.jpg", "2026:12:16 09:10:00", "CAL", "CAL 09:10 Chain rule"),
    ("IMG_20261216_100500.jpg", "2026:12:16 10:05:00", "CAL", "CAL 10:05 Examples"),
    ("IMG_20261216_132000.jpg", "2026:12:16 13:20:00", "GAP", "GAP 13:20 ENG cancelled"),
    # --- Thu 2026-12-17 ---
    ("IMG_20261217_091500.jpg", "2026:12:17 09:15:00", "CAL", "CAL 09:15 Integration"),
    ("IMG_20261217_104000.jpg", "2026:12:17 10:40:00", "GAP", "TIE 10:40 CAL ended / PHY started"),
    ("IMG_20261217_115000.jpg", "2026:12:17 11:50:00", "PHY", "PHY 11:50 Work-energy"),
    ("IMG_20261217_125000.jpg", "2026:12:17 12:50:00", "GAP", "GAP 12:50 after PHY"),
    # --- Fri 2026-12-18 ---
    ("IMG_20261218_101500.jpg", "2026:12:18 10:15:00", "PHY", "PHY 10:15 Momentum"),
    ("IMG_20261218_144500.jpg", "2026:12:18 14:45:00", "CS", "CS 14:45 Queues"),
    ("IMG_20261218_152000.jpg", "2026:12:18 15:20:00", "CS", "CS 15:20 Trees"),
    ("IMG_20261218_160000.jpg", "2026:12:18 16:00:00", "GAP", "GAP 16:00 after CS"),
    # --- Sat 2026-12-19 (makeup PHY class via override) ---
    ("IMG_20261219_103000.jpg", "2026:12:19 10:30:00", "PHY", "PHY 10:30 Makeup"),
    ("IMG_20261219_112000.jpg", "2026:12:19 11:20:00", "PHY", "PHY 11:20 Makeup"),
    # --- Sun 2026-12-20 (no classes -> left unsorted) ---
    ("IMG_20261220_110000.jpg", "2026:12:20 11:00:00", "GAP", "Sunday photo (unsorted)"),
    # --- Week 2: Mon 2026-12-21 ---
    ("IMG_20261221_090500.jpg", "2026:12:21 09:05:00", "CAL", "CAL 09:05 Series"),
    ("IMG_20261221_094500.jpg", "2026:12:21 09:45:00", "CAL", "CAL 09:45 Convergence"),
    ("IMG_20261221_111500.jpg", "2026:12:21 11:15:00", "PHY", "PHY 11:15 Rotation"),
    ("IMG_20261221_123500.jpg", "2026:12:21 12:35:00", "PHY", "PHY 12:35 Torque"),
    # --- Tue 2026-12-22 ---
    ("IMG_20261222_141000.jpg", "2026:12:22 14:10:00", "CS", "CS 14:10 Graphs"),
    ("IMG_20261222_152500.jpg", "2026:12:22 15:25:00", "CS", "CS 15:25 BFS/DFS"),
    # --- Wed 2026-12-23 (CAL moved to 11:00 via override) ---
    ("IMG_20261223_091000.jpg", "2026:12:23 09:10:00", "GAP", "GAP 09:10 CAL moved to 11:00"),
    ("IMG_20261223_111000.jpg", "2026:12:23 11:10:00", "CAL", "CAL 11:10 Taylor"),
    ("IMG_20261223_121500.jpg", "2026:12:23 12:15:00", "CAL", "CAL 12:15 Remainder"),
    ("IMG_20261223_130500.jpg", "2026:12:23 13:05:00", "ENG", "ENG 13:05 Report writing"),
    # --- Thu 2026-12-24 ---
    ("IMG_20261224_091500.jpg", "2026:12:24 09:15:00", "CAL", "CAL 09:15 ODEs"),
    ("IMG_20261224_100500.jpg", "2026:12:24 10:05:00", "CAL", "CAL 10:05 Separation"),
    ("IMG_20261224_103500.jpg", "2026:12:24 10:35:00", "GAP", "TIE 10:35 CAL ended / PHY started"),
    ("IMG_20261224_114000.jpg", "2026:12:24 11:40:00", "PHY", "PHY 11:40 Oscillations"),
    ("IMG_20261224_121500.jpg", "2026:12:24 12:15:00", "PHY", "PHY 12:15 Energy"),
    ("IMG_20261224_160000.jpg", "2026:12:24 16:00:00", "GAP", "GAP 16:00 no class"),
    # --- Fri 2026-12-25 (CS cancelled, PHY makeup at 16:00 via override) ---
    ("IMG_20261225_102000.jpg", "2026:12:25 10:20:00", "PHY", "PHY 10:20 Waves"),
    ("IMG_20261225_141000.jpg", "2026:12:25 14:10:00", "GAP", "GAP 14:10 CS cancelled"),
    ("IMG_20261225_161500.jpg", "2026:12:25 16:15:00", "PHY", "PHY 16:15 Makeup"),
    ("IMG_20261225_164000.jpg", "2026:12:25 16:40:00", "PHY", "PHY 16:40 Makeup"),
    # --- Sun 2026-12-27 ---
    ("IMG_20261227_120000.jpg", "2026:12:27 12:00:00", "GAP", "Sunday photo (dropped)"),
]

CONFIG_TOML = f"""active_term = "semester"
semester_name = "Fall-2026"
grace_before_min = 15
grace_after_min = 20
pdf_max_edge = 2200
pdf_jpeg_quality = 80

dcim_dir = "{CAMERA}"
uni_dir = "{BASE / 'uni'}"
data_dir = "{BASE / 'data'}"
timetable_path = "{BASE / 'timetable.toml'}"
ledger_path = "{BASE / 'data' / 'ledger.db'}"
queue_path = "{BASE / 'data' / 'queue.json'}"

rclone_remote = "gdrive"
rclone_folder = "UniBackup"
"""

TIMETABLE_TOML = """[subjects.CAL]
name = "Calculus II"

[subjects.PHY]
name = "Physics I"

[subjects.CS]
name = "Data Structures"

[subjects.ENG]
name = "Technical Writing"

# --- Weekly semester schedule (applies to both weeks automatically) ---

[[semester.slots]]
subject = "CAL"
day = "mon"
start = "09:00"
end = "10:30"
room = "B-204"

[[semester.slots]]
subject = "PHY"
day = "mon"
start = "11:00"
end = "12:30"
room = "A-101"

[[semester.slots]]
subject = "CS"
day = "tue"
start = "14:00"
end = "15:30"
room = "Lab-3"

[[semester.slots]]
subject = "CAL"
day = "wed"
start = "09:00"
end = "10:30"
room = "B-204"

[[semester.slots]]
subject = "ENG"
day = "wed"
start = "13:00"
end = "14:00"
room = "C-110"

[[semester.slots]]
subject = "CAL"
day = "thu"
start = "09:00"
end = "10:30"
room = "B-204"

[[semester.slots]]
subject = "PHY"
day = "thu"
start = "10:30"
end = "12:00"
room = "A-101"

[[semester.slots]]
subject = "PHY"
day = "fri"
start = "10:00"
end = "11:00"
room = "A-101"

[[semester.slots]]
subject = "CS"
day = "fri"
start = "14:00"
end = "15:30"
room = "Lab-3"

[[summer.slots]]
subject = "PHY"
day = "thu"
start = "08:00"
end = "10:00"
room = "S-101"

# --- Dated overrides across the two weeks ---

# Wed 2026-12-16: ENG cancelled
[[overrides]]
date = "2026-12-16"
action = "cancel"
subject = "ENG"
start = "13:00"

# Sat 2026-12-19: PHY makeup class
[[overrides]]
date = "2026-12-19"
action = "makeup"
subject = "PHY"
start = "10:00"
end = "12:00"
room = "A-101"

# Wed 2026-12-23: CAL moved from 09:00 to 11:00
[[overrides]]
date = "2026-12-23"
action = "move"
subject = "CAL"
from_start = "09:00"
start = "11:00"
end = "12:30"
room = "C-301"

# Fri 2026-12-25: CS cancelled, PHY makeup at 16:00
[[overrides]]
date = "2026-12-25"
action = "cancel"
subject = "CS"
start = "14:00"

[[overrides]]
date = "2026-12-25"
action = "makeup"
subject = "PHY"
start = "16:00"
end = "17:30"
room = "B-105"
"""


def make_photo(path: Path, exif_dt: str, subject: str, label: str) -> None:
    color = SUBJECT_COLORS.get(subject, (240, 240, 240))
    img = Image.new("RGB", (640, 480), color)
    draw = ImageDraw.Draw(img)
    draw.rectangle((24, 24, 616, 456), outline=(60, 60, 60), width=3)
    draw.text((48, 60), "WHITEBOARD PHOTO", fill=(80, 80, 80))
    draw.text((48, 130), subject, fill=(0, 0, 0))
    draw.text((48, 180), label, fill=(0, 0, 0))
    draw.text((48, 300), exif_dt, fill=(60, 60, 60))
    exif = Image.Exif()
    exif.get_ifd(0x8769)[36867] = exif_dt
    img.save(path, format="JPEG", quality=88, exif=exif)
    img.close()


def main() -> None:
    if BASE.exists():
        shutil.rmtree(BASE)
    CAMERA.mkdir(parents=True)
    (BASE / "uni").mkdir(parents=True)
    (BASE / "data").mkdir(parents=True)

    (BASE / "config.toml").write_text(CONFIG_TOML, encoding="utf-8")
    (BASE / "timetable.toml").write_text(TIMETABLE_TOML, encoding="utf-8")

    for filename, exif_dt, subject, label in PHOTOS:
        make_photo(CAMERA / filename, exif_dt, subject, label)

    # A corrupt image and non-image files that the scanner should skip/ignore.
    (CAMERA / "broken_20261218_100000.jpg").write_bytes(b"not a real jpeg")
    (CAMERA / ".pending-1234.jpg").write_bytes(b"hidden")
    (CAMERA / "voice_note.txt").write_text("ignore me\n", encoding="utf-8")

    print(f"Created {len(PHOTOS)} fake photos + 3 junk files in {CAMERA}")
    print(f"Wrote {BASE / 'config.toml'}")
    print(f"Wrote {BASE / 'timetable.toml'}")


if __name__ == "__main__":
    main()
