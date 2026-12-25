from __future__ import annotations

import argparse
import sys

from . import commands
from .config import load_config, resolve_config_path
from .web_ui import serve_ui

SUBCOMMANDS = {"setup", "doctor", "undo", "fix", "add", "status", "ui"}


def _build_main_help_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="notes",
        description="File whiteboard photos by subject using your timetable.",
        epilog=(
            "Subcommands:\n"
            "  notes [YYYY-MM-DD]              File today's (or given date's) photos\n"
            "  notes ui [YYYY-MM-DD]           Open full local web app (works even before setup)\n"
            "  notes setup                     Interactive CLI setup wizard\n"
            "  notes doctor                    Check permissions, Pillow, rclone, timetable\n"
            "  notes undo                      Reverse the last filing (local copies & ledger)\n"
            "  notes fix YYYY-MM-DD            Move already filed photos to another subject\n"
            "  notes add FILE SUBJ [options]   File a teacher file or friend's photo\n"
            "  notes status                    Show pending uploads, unsorted count, storage\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("date", nargs="?", help="Optional date YYYY-MM-DD (default: today)")
    parser.add_argument("--dry-run", action="store_true", help="Preview without writing files")
    parser.add_argument("--config", help="Path to config.toml")
    return parser


def _find_subcommand(argv: list[str]) -> str | None:
    skip_next = False
    for arg in argv:
        if skip_next:
            skip_next = False
            continue
        if arg == "--config":
            skip_next = True
            continue
        if arg.startswith("-"):
            continue
        return arg if arg in SUBCOMMANDS else None
    return None


def main(argv: list[str] | None = None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    sub = _find_subcommand(args_list)

    if sub is None:
        parser = _build_main_help_parser()
        ns = parser.parse_args(args_list)
        cfg_path = resolve_config_path(ns.config)
        try:
            cfg = load_config(cfg_path)
        except (FileNotFoundError, ValueError) as exc:
            print(exc)
            return 1
        return commands.cmd_file(cfg, ns.date, dry_run=ns.dry_run)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", help="Path to config.toml")

    parser = argparse.ArgumentParser(prog="notes")
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_ui = subparsers.add_parser("ui", parents=[common], help="Open local web app")
    p_ui.add_argument("date", nargs="?", default=None, help="Optional date YYYY-MM-DD")
    p_ui.add_argument("--port", type=int, default=8765, help="Local port (default: 8765)")
    p_ui.add_argument("--no-open", action="store_true", help="Do not auto-open browser")
    p_ui.add_argument("--dry-run", action="store_true", help="Preview without writing files")

    p_setup = subparsers.add_parser("setup", parents=[common], help="Interactive setup wizard")
    p_setup.add_argument("--dry-run", action="store_true")

    subparsers.add_parser("doctor", parents=[common], help="Check setup and timetable")

    p_undo = subparsers.add_parser("undo", parents=[common], help="Reverse last filing")
    p_undo.add_argument("--dry-run", action="store_true")

    p_fix = subparsers.add_parser("fix", parents=[common], help="Move filed photos to another subject")
    p_fix.add_argument("date", help="Date YYYY-MM-DD")
    p_fix.add_argument("--dry-run", action="store_true")

    p_add = subparsers.add_parser("add", parents=[common], help="Add a teacher file or friend photo")
    p_add.add_argument("file", help="Path to file")
    p_add.add_argument("subject", help="Subject code (e.g. CAL)")
    p_add.add_argument("--date", dest="date", default=None, help="YYYY-MM-DD (default: today)")
    p_add.add_argument(
        "--type",
        dest="item_type",
        choices=["drive", "assignment", "other", "class"],
        default="other",
        help="Category folder (default: other)",
    )
    p_add.add_argument("--dry-run", action="store_true")

    subparsers.add_parser("status", parents=[common], help="Show pending uploads and status")

    ns = parser.parse_args(args_list)
    cfg_path = resolve_config_path(ns.config)

    if ns.command == "setup":
        return commands.cmd_setup(cfg_path, dry_run=ns.dry_run)
    if ns.command == "doctor":
        return commands.cmd_doctor(cfg_path)
    if ns.command == "ui":
        cfg = None
        if cfg_path.exists():
            try:
                cfg = load_config(cfg_path)
            except (FileNotFoundError, ValueError) as exc:
                print(f"Notice: {exc}")
                print("Opening Settings in browser so you can review and fix paths with one click.")
        return serve_ui(
            cfg,
            config_path=cfg_path,
            target_date_str=ns.date,
            port=ns.port,
            open_browser=not ns.no_open,
            dry_run=ns.dry_run,
        )

    try:
        cfg = load_config(cfg_path)
    except (FileNotFoundError, ValueError) as exc:
        print(exc)
        return 1

    if ns.command == "undo":
        return commands.cmd_undo(cfg, dry_run=ns.dry_run)
    if ns.command == "fix":
        return commands.cmd_fix(cfg, ns.date, dry_run=ns.dry_run)
    if ns.command == "add":
        return commands.cmd_add(
            cfg, ns.file, ns.subject, ns.date, ns.item_type, dry_run=ns.dry_run
        )
    if ns.command == "status":
        return commands.cmd_status(cfg)

    return 1
