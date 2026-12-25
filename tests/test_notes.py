from __future__ import annotations

from contextlib import redirect_stdout
from datetime import date, datetime
import io
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch
from PIL import Image

from notes_cli import commands
from notes_cli.config import Config, format_config_toml, load_config, validate_raw_config
from notes_cli.ledger import Ledger
from notes_cli.scanner import compute_sha256, scan_photos_for_date
from notes_cli.timetable import (
    load_timetable,
    match_photo_time,
    slots_for_date,
    validate_timetable,
)

SAMPLE_TIMETABLE = """
[subjects.CAL]
name = "Calculus II"

[subjects.PHY]
name = "Physics I"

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
subject = "CAL"
day = "fri"
start = "14:00"
end = "15:30"
room = "B-204"

[[summer.slots]]
subject = "PHY"
day = "thu"
start = "08:00"
end = "10:00"
room = "S-101"

[[overrides]]
date = "2026-12-25"
action = "cancel"
subject = "CAL"
start = "14:00"

[[overrides]]
date = "2026-12-25"
action = "makeup"
subject = "PHY"
start = "16:00"
end = "17:30"
room = "Lab-1"
"""


def make_fake_photo(
    path: Path,
    *,
    exif_dt: str | None = None,
    color: tuple[int, int, int] = (255, 255, 255),
    size: tuple[int, int] = (120, 80),
) -> Path:
    img = Image.new("RGB", size, color)
    if exif_dt:
        exif = Image.Exif()
        exif.get_ifd(0x8769)[36867] = exif_dt
        img.save(path, format="JPEG", exif=exif)
    else:
        img.save(path, format="JPEG")
    img.close()
    return path


class TestTimetableMatching(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tt_path = Path(self.tmp.name) / "timetable.toml"
        self.tt_path.write_text(SAMPLE_TIMETABLE, encoding="utf-8")
        self.tt = load_timetable(self.tt_path)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_validate_no_errors(self) -> None:
        errs, _ = validate_timetable(self.tt)
        self.assertEqual(errs, [])

    def test_exact_and_grace_matching(self) -> None:
        # 2026-12-24 is a Thursday
        thu_slots = slots_for_date(self.tt, date(2026, 12, 24), "semester")
        # 08:48 is 12 min before CAL (09:00), within 15m grace_before
        res = match_photo_time(datetime(2026, 12, 24, 8, 48), thu_slots, 15, 20)
        self.assertEqual(res.status, "matched")
        self.assertEqual(res.proposed_subject, "CAL")

        # 12:18 is 18 min after PHY (12:00), within 20m grace_after
        res2 = match_photo_time(datetime(2026, 12, 24, 12, 18), thu_slots, 15, 20)
        self.assertEqual(res2.status, "matched")
        self.assertEqual(res2.proposed_subject, "PHY")

    def test_tie_between_back_to_back_classes(self) -> None:
        thu_slots = slots_for_date(self.tt, date(2026, 12, 24), "semester")
        # 10:35 falls inside PHY AND within 20m after CAL ended
        res = match_photo_time(datetime(2026, 12, 24, 10, 35), thu_slots, 15, 20)
        self.assertEqual(res.status, "tie")
        self.assertIsNone(res.proposed_subject)
        self.assertEqual({c.subject for c in res.candidates}, {"CAL", "PHY"})

    def test_gap_shows_closest_candidates(self) -> None:
        thu_slots = slots_for_date(self.tt, date(2026, 12, 24), "semester")
        # 13:00 is outside both classes
        res = match_photo_time(datetime(2026, 12, 24, 13, 0), thu_slots, 15, 20)
        self.assertEqual(res.status, "gap")
        self.assertIsNone(res.proposed_subject)
        self.assertEqual(res.candidates[0].subject, "PHY")

    def test_overrides_and_summer_switch(self) -> None:
        # 2026-12-25 (Friday): CAL cancelled, PHY makeup at 16:00
        fri_slots = slots_for_date(self.tt, date(2026, 12, 25), "semester")
        self.assertEqual(len(fri_slots), 1)
        self.assertEqual(fri_slots[0].subject, "PHY")

        # Summer Thursday has PHY 08:00-10:00 instead of CAL
        summer_thu = slots_for_date(self.tt, date(2026, 12, 24), "summer")
        self.assertEqual(len(summer_thu), 1)
        self.assertEqual(summer_thu[0].subject, "PHY")


class TestDuplicatesAndUndo(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.dcim = root / "DCIM" / "Camera"
        self.uni = root / "Uni"
        self.data = root / "data"
        self.dcim.mkdir(parents=True)
        self.uni.mkdir(parents=True)
        self.data.mkdir(parents=True)

        self.tt_path = root / "timetable.toml"
        self.tt_path.write_text(SAMPLE_TIMETABLE, encoding="utf-8")

        self.cfg_path = root / "config.toml"
        self.cfg_path.write_text(
            format_config_toml(
                active_term="semester",
                semester_name="Fall-2026",
                grace_before_min=15,
                grace_after_min=20,
                pdf_max_edge=2200,
                pdf_jpeg_quality=80,
                dcim_dir=str(self.dcim),
                uni_dir=str(self.uni),
                data_dir=str(self.data),
                timetable_path=str(self.tt_path),
                ledger_path=str(self.data / "ledger.db"),
                queue_path=str(self.data / "queue.json"),
                rclone_remote="gdrive",
                rclone_folder="UniBackup",
            ),
            encoding="utf-8",
        )
        self.cfg: Config = load_config(self.cfg_path)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_scan_survives_corrupt_and_non_image_files(self) -> None:
        make_fake_photo(self.dcim / "IMG_20261224_091500.jpg", exif_dt="2026:12:24 09:15:00")
        (self.dcim / "IMG_20261224_092000.jpg").write_bytes(b"not-a-valid-jpeg")
        (self.dcim / "notes.txt").write_text("ignore me", encoding="utf-8")
        (self.dcim / ".pending-123.jpg").write_bytes(b"hidden")

        valid, corrupt = scan_photos_for_date(self.dcim, date(2026, 12, 24))
        self.assertEqual(len(valid), 1)
        self.assertEqual(valid[0].time_source, "exif")
        self.assertEqual(len(corrupt), 1)
        self.assertEqual(corrupt[0].name, "IMG_20261224_092000.jpg")

    @patch("notes_cli.commands.backup_to_drive", return_value=(False, 0))
    def test_duplicates_dropped_pdf_and_undo(self, _mock_backup) -> None:
        p1 = make_fake_photo(
            self.dcim / "IMG_20261224_091500.jpg",
            exif_dt="2026:12:24 09:15:00",
            color=(255, 0, 0),
        )
        p2 = make_fake_photo(
            self.dcim / "IMG_20261224_092500.jpg",
            exif_dt="2026:12:24 09:25:00",
            color=(0, 255, 0),
        )
        orig_hash_1 = compute_sha256(p1)

        # Run 1: drop photo #2, keep photo #1
        with patch("builtins.input", side_effect=["-2", ""]):
            rc = commands.cmd_file(self.cfg, "2026-12-24", dry_run=False)
        self.assertEqual(rc, 0)

        dest_dir = self.uni / "Fall-2026" / "CAL" / "Class" / "2026-12-24"
        filed_img = dest_dir / "IMG_20261224_091500.jpg"
        pdf_file = dest_dir / "class.pdf"
        self.assertTrue(filed_img.exists())
        self.assertTrue(pdf_file.exists())
        self.assertFalse((dest_dir / "IMG_20261224_092500.jpg").exists())
        pdf_mtime_first = pdf_file.stat().st_mtime_ns

        # Make an exact renamed duplicate of p1 in DCIM
        shutil.copy2(p1, self.dcim / "IMG_20261224_091500_DUP.jpg")

        # Run 2 on same date: both duplicate and previously-dropped p2 must be skipped
        with patch("builtins.input") as mock_in:
            rc2 = commands.cmd_file(self.cfg, "2026-12-24", dry_run=False)
        self.assertEqual(rc2, 0)
        mock_in.assert_not_called()
        self.assertEqual(pdf_file.stat().st_mtime_ns, pdf_mtime_first)

        # DCIM originals must still exist untouched
        self.assertTrue(p1.exists())
        self.assertTrue(p2.exists())
        self.assertEqual(compute_sha256(p1), orig_hash_1)

        # Dry-run undo should change nothing
        commands.cmd_undo(self.cfg, dry_run=True)
        self.assertTrue(filed_img.exists())
        self.assertTrue(pdf_file.exists())

        # Real undo removes copied file, class.pdf, and ledger records (DCIM intact)
        commands.cmd_undo(self.cfg, dry_run=False)
        self.assertFalse(filed_img.exists())
        self.assertFalse(pdf_file.exists())
        self.assertTrue(p1.exists())
        self.assertTrue(p2.exists())
        with Ledger(self.cfg.ledger_path) as ledger:
            self.assertFalse(ledger.has_sha256(orig_hash_1))


class TestConfigValidation(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.dcim = self.root / "DCIM"
        self.uni = self.root / "Uni"
        self.data = self.root / "data"
        self.dcim.mkdir()
        self.uni.mkdir()
        self.data.mkdir()
        self.tt = self.root / "timetable.toml"
        self.cfg_path = self.root / "config.toml"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _raw(self, **overrides: object) -> dict:
        raw = {
            "active_term": "semester",
            "semester_name": "Fall-2026",
            "grace_before_min": 15,
            "grace_after_min": 20,
            "pdf_max_edge": 2200,
            "pdf_jpeg_quality": 80,
            "dcim_dir": str(self.dcim),
            "uni_dir": str(self.uni),
            "data_dir": str(self.data),
            "timetable_path": str(self.tt),
            "ledger_path": str(self.data / "ledger.db"),
            "queue_path": str(self.data / "queue.json"),
            "rclone_remote": "gdrive",
            "rclone_folder": "UniBackup",
        }
        raw.update(overrides)
        return raw

    def _write_config(self, raw: dict) -> Path:
        self.cfg_path.write_text(format_config_toml(**raw), encoding="utf-8")
        return self.cfg_path

    def test_dir_fields_reject_dots_and_files(self) -> None:
        for field in ("dcim_dir", "uni_dir", "data_dir"):
            for bad in (".", ".."):
                with self.subTest(field=field, bad=bad):
                    with self.assertRaises(ValueError):
                        validate_raw_config(self._raw(**{field: bad}))
                    self._write_config(self._raw(**{field: bad}))
                    with self.assertRaises(ValueError):
                        load_config(self.cfg_path)

        not_a_dir = self.root / "existing_file.txt"
        not_a_dir.write_text("x", encoding="utf-8")
        with self.assertRaises(ValueError):
            validate_raw_config(self._raw(dcim_dir=str(not_a_dir)))
        self._write_config(self._raw(uni_dir=str(not_a_dir)))
        with self.assertRaises(ValueError):
            load_config(self.cfg_path)

    def test_file_fields_reject_dots_and_folders(self) -> None:
        for field in ("timetable_path", "ledger_path", "queue_path"):
            with self.subTest(field=field):
                with self.assertRaises(ValueError):
                    validate_raw_config(self._raw(**{field: "."}))
                self._write_config(self._raw(**{field: str(self.dcim)}))
                with self.assertRaises(ValueError):
                    load_config(self.cfg_path)

    def test_broken_configs_auto_repair_all_paths(self) -> None:
        from notes_cli.config import default_raw_config, load_raw_config

        defaults = default_raw_config(self.cfg_path)
        self._write_config(
            self._raw(
                dcim_dir=".",
                uni_dir="..",
                data_dir=".",
                timetable_path=".",
                ledger_path=".",
                queue_path="bad/",
                active_term="nonsense",
                semester_name="../evil",
            )
        )
        with self.assertRaises(ValueError):
            load_config(self.cfg_path)

        repaired = load_raw_config(self.cfg_path)
        self.assertEqual(repaired["dcim_dir"], defaults["dcim_dir"])
        self.assertEqual(repaired["uni_dir"], defaults["uni_dir"])
        self.assertEqual(repaired["data_dir"], defaults["data_dir"])
        self.assertEqual(repaired["timetable_path"], defaults["timetable_path"])
        self.assertEqual(repaired["ledger_path"], str(Path(defaults["data_dir"]) / "ledger.db"))
        self.assertEqual(repaired["queue_path"], str(Path(defaults["data_dir"]) / "queue.json"))
        self.assertEqual(repaired["active_term"], "semester")
        self.assertEqual(repaired["semester_name"], defaults["semester_name"])

    def test_dir_and_file_paths_cannot_collide(self) -> None:
        from notes_cli.config import save_raw_config

        with self.assertRaises(ValueError):
            validate_raw_config(self._raw(uni_dir=str(self.tt)))
        with self.assertRaises(ValueError):
            save_raw_config(self.cfg_path, self._raw(data_dir=str(self.cfg_path)))
        self.assertFalse(self.cfg_path.exists())

    def test_cmd_setup_reprompts_on_dot_and_file_dirs(self) -> None:
        existing_file = self.root / "existing_file.txt"
        existing_file.write_text("x", encoding="utf-8")
        inputs = iter(
            [
                "",  # semester default
                "",  # active term default
                ".",  # dcim: rejected
                str(self.dcim),
                "..",  # uni: rejected
                str(self.uni),
                str(existing_file),  # data: file rejected
                str(self.data),
                ".",  # timetable file: rejected
                str(self.tt),
                "",  # rclone remote default
                "",  # rclone folder default
                "CAL",  # subject code
                "Calculus II",  # subject name
                "",  # finish subjects
                "",  # finish slots
            ]
        )
        buf = io.StringIO()
        with patch("builtins.input", side_effect=lambda prompt="": next(inputs)), redirect_stdout(buf):
            rc = commands.cmd_setup(self.cfg_path)
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        self.assertIn("Please enter a folder path", out)
        self.assertIn("That is a file, not a folder", out)

        cfg = load_config(self.cfg_path)
        self.assertEqual(cfg.dcim_dir, self.dcim.resolve())
        self.assertEqual(cfg.uni_dir, self.uni.resolve())
        self.assertEqual(cfg.data_dir, self.data.resolve())
        self.assertEqual(cfg.timetable_path, self.tt.resolve())
        self.assertIn("CAL", load_timetable(cfg.timetable_path).subjects)


class TestWebUI(unittest.TestCase):
    def setUp(self) -> None:
        from http.server import ThreadingHTTPServer
        import threading
        from notes_cli.web_ui import make_handler

        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.dcim = root / "DCIM" / "Camera"
        self.uni = root / "Uni"
        self.data = root / "data"
        self.dcim.mkdir(parents=True)
        self.uni.mkdir(parents=True)
        self.data.mkdir(parents=True)

        self.tt_path = root / "timetable.toml"
        self.cfg_path = root / "config.toml"

        # Boot with NO config file yet (tests full browser-only setup)
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            make_handler(None, dry_run=False, config_path=self.cfg_path),
        )
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    @patch("notes_cli.service.backup_to_drive", return_value=(False, 0))
    def test_full_gui_setup_timetable_queue_restore_and_multi_add(self, _mock_backup) -> None:
        import json
        from urllib.error import HTTPError
        from urllib.parse import quote
        from urllib.request import Request, urlopen

        base = f"http://127.0.0.1:{self.port}"

        def post_json(path: str, payload: dict) -> dict:
            req = Request(
                f"{base}{path}",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(req) as resp:
                return json.loads(resp.read().decode("utf-8"))

        # 1. Bootstraps cleanly even before config.toml exists
        with urlopen(f"{base}/api/bootstrap") as resp:
            boot = json.loads(resp.read().decode("utf-8"))
        self.assertFalse(boot["configured"])

        # 2. Rejects '.' for timetable_path via config API
        with self.assertRaises(HTTPError) as bad_cfg:
            post_json("/api/config", {**boot["config"], "timetable_path": "."})
        self.assertEqual(bad_cfg.exception.code, 400)

        # 2b. Folder fields also reject '.', '..', and existing files
        existing_file = self.uni / "not_a_dir.txt"
        existing_file.write_text("x", encoding="utf-8")
        for field in ("dcim_dir", "uni_dir", "data_dir"):
            for bad_dir in (".", "..", str(existing_file)):
                with self.subTest(field=field, bad_dir=bad_dir):
                    with self.assertRaises(HTTPError) as bad_cfg_dir:
                        post_json("/api/config", {**boot["config"], field: bad_dir})
                    self.assertEqual(bad_cfg_dir.exception.code, 400)
        self.assertFalse(self.cfg_path.exists())

        # 3. Save valid config from GUI
        post_json(
            "/api/config",
            {
                "active_term": "semester",
                "semester_name": "Fall-2026",
                "grace_before_min": 15,
                "grace_after_min": 20,
                "pdf_max_edge": 2200,
                "pdf_jpeg_quality": 80,
                "dcim_dir": str(self.dcim),
                "uni_dir": str(self.uni),
                "data_dir": str(self.data),
                "timetable_path": str(self.tt_path),
                "ledger_path": str(self.data / "ledger.db"),
                "queue_path": str(self.data / "queue.json"),
                "rclone_remote": "gdrive",
                "rclone_folder": "UniBackup",
            },
        )
        self.assertTrue(self.cfg_path.exists())

        # 4. Rejects overlapping timetable slots via GUI API
        with self.assertRaises(HTTPError) as bad_tt:
            post_json(
                "/api/timetable",
                {
                    "subjects": {"CAL": "Calculus", "PHY": "Physics"},
                    "semester": [
                        {"subject": "CAL", "day": "thu", "start": "09:00", "end": "10:30", "room": ""},
                        {"subject": "PHY", "day": "thu", "start": "10:00", "end": "11:30", "room": ""},
                    ],
                    "summer": [],
                    "overrides": [],
                },
            )
        self.assertEqual(bad_tt.exception.code, 400)

        # 5. Save valid timetable
        post_json(
            "/api/timetable",
            {
                "subjects": {"CAL": "Calculus II", "PHY": "Physics I"},
                "semester": [
                    {"subject": "CAL", "day": "thu", "start": "09:00", "end": "10:30", "room": "B-204"},
                ],
                "summer": [],
                "overrides": [],
            },
        )

        # 6. Scan photo, drop it, restore it, then file it
        p1 = make_fake_photo(self.dcim / "IMG_20261224_091500.jpg", exif_dt="2026:12:24 09:15:00")
        with urlopen(f"{base}/api/queue?date=2026-12-24") as resp:
            qdata = json.loads(resp.read().decode("utf-8"))
        self.assertEqual(qdata["items"][0]["proposed_subject"], "CAL")

        # Thumbnail security check
        with self.assertRaises(HTTPError) as ctx:
            urlopen(f"{base}/api/thumb?path={quote(str(self.cfg_path))}")
        self.assertEqual(ctx.exception.code, 403)

        # Drop p1, commit, then restore it
        qdata["items"][0]["include"] = False
        post_json("/api/commit", {"date": "2026-12-24", "items": qdata["items"]})
        with urlopen(f"{base}/api/queue?date=2026-12-24") as resp:
            q_after_drop = json.loads(resp.read().decode("utf-8"))
        self.assertEqual(len(q_after_drop["items"]), 0)
        self.assertEqual(len(q_after_drop["dropped"]), 1)

        post_json("/api/restore-dropped", {"id": q_after_drop["dropped"][0]["id"]})
        with urlopen(f"{base}/api/queue?date=2026-12-24") as resp:
            q_restored = json.loads(resp.read().decode("utf-8"))
        self.assertEqual(len(q_restored["items"]), 1)

        # Commit as filed + multi-file manual upload
        post_json("/api/commit", {"date": "2026-12-24", "items": q_restored["items"]})
        self.assertTrue((self.uni / "Fall-2026" / "CAL" / "Class" / "2026-12-24" / "class.pdf").exists())

        for fname in ("notes_1.txt", "notes_2.txt"):
            req = Request(
                f"{base}/api/add",
                data=f"content of {fname}".encode("utf-8"),
                headers={
                    "Content-Type": "application/octet-stream",
                    "X-Filename": fname,
                    "X-Subject": "CAL",
                    "X-Date": "2026-12-24",
                    "X-Type": "drive",
                    "X-Skip-Backup": "1",
                },
                method="POST",
            )
            with urlopen(req) as resp:
                self.assertEqual(json.loads(resp.read().decode("utf-8"))["filed"], 1)
        self.assertTrue((self.uni / "Fall-2026" / "CAL" / "Drive" / "2026-12-24" / "notes_2.txt").exists())

        # Check live path validation and directory browser endpoints
        with urlopen(f"{base}/api/check-path?kind=file&path=.") as resp:
            chk = json.loads(resp.read().decode("utf-8"))
        self.assertFalse(chk["ok"])
        with urlopen(f"{base}/api/check-path?kind=dir&path=.") as resp:
            chk_dir = json.loads(resp.read().decode("utf-8"))
        self.assertFalse(chk_dir["ok"])

        with urlopen(f"{base}/api/browse-dirs?path={quote(str(self.dcim))}") as resp:
            bdata = json.loads(resp.read().decode("utf-8"))
        self.assertEqual(bdata["image_count"], 1)

        # 7. Hierarchical tree + custom PDF export + folder creation + delete item
        with urlopen(f"{base}/api/library-tree") as resp:
            tree = json.loads(resp.read().decode("utf-8"))
        self.assertEqual(tree["semester_name"], "Fall-2026")
        cal_node = next(s for s in tree["subjects"] if s["code"] == "CAL")
        self.assertEqual(len(cal_node["categories"]["class"]), 1)

        exp_res = post_json(
            "/api/export-pdf",
            {
                "subjects": ["CAL"],
                "title": "Calculus Revision",
                "cover_note": "Chapters 1 to 3",
                "include_dividers": True,
                "output_name": "cal_rev.pdf",
            },
        )
        self.assertTrue(Path(exp_res["pdf_path"]).exists())
        self.assertEqual(exp_res["pages"], 3)  # cover + divider + 1 photo

        mkdir_res = post_json("/api/mkdir", {"parent": str(self.uni), "name": "ExtraFolder"})
        self.assertTrue(Path(mkdir_res["path"]).is_dir())

        # Broken config with timetable_path = "." must raise ValueError on load_config
        # and auto-repair in load_raw_config
        from notes_cli.config import load_raw_config
        broken_cfg = self.cfg_path.with_name("broken.toml")
        broken_cfg.write_text(
            self.cfg_path.read_text().replace(str(self.tt_path), "."), encoding="utf-8"
        )
        with self.assertRaises(ValueError):
            load_config(broken_cfg)
        repaired = load_raw_config(broken_cfg)
        self.assertNotEqual(repaired["timetable_path"], ".")

    def test_broken_dir_config_needs_repair_and_returns_repaired_paths(self) -> None:
        import json
        from urllib.request import urlopen
        from notes_cli.config import default_raw_config

        existing_file = self.data / "not_a_dir.txt"
        existing_file.write_text("x", encoding="utf-8")
        self.cfg_path.write_text(
            format_config_toml(
                active_term="semester",
                semester_name="Fall-2026",
                grace_before_min=15,
                grace_after_min=20,
                pdf_max_edge=2200,
                pdf_jpeg_quality=80,
                dcim_dir=".",
                uni_dir="..",
                data_dir=str(existing_file),
                timetable_path=".",
                ledger_path=".",
                queue_path="bad/",
                rclone_remote="gdrive",
                rclone_folder="UniBackup",
            ),
            encoding="utf-8",
        )
        base = f"http://127.0.0.1:{self.port}"
        with urlopen(f"{base}/api/bootstrap") as resp:
            boot = json.loads(resp.read().decode("utf-8"))
        defaults = default_raw_config(self.cfg_path)
        self.assertTrue(boot["config_exists"])
        self.assertFalse(boot["configured"])
        self.assertTrue(boot["needs_repair"])
        self.assertEqual(boot["config"]["dcim_dir"], defaults["dcim_dir"])
        self.assertEqual(boot["config"]["uni_dir"], defaults["uni_dir"])
        self.assertEqual(boot["config"]["data_dir"], defaults["data_dir"])
        self.assertEqual(boot["config"]["timetable_path"], defaults["timetable_path"])
        self.assertEqual(boot["config"]["ledger_path"], str(Path(defaults["data_dir"]) / "ledger.db"))
        self.assertEqual(boot["config"]["queue_path"], str(Path(defaults["data_dir"]) / "queue.json"))

if __name__ == "__main__":
    unittest.main()
