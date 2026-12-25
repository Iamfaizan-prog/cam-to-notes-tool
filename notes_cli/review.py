from __future__ import annotations

from dataclasses import asdict, dataclass
import json
from pathlib import Path
import subprocess

from .timetable import MatchResult


@dataclass
class QueueItem:
    index: int
    source_path: str
    filename: str
    sha256: str
    capture_time: str
    time_source: str
    uncertain: bool
    proposed_subject: str | None
    include: bool
    match_status: str  # "matched" | "tie" | "gap"
    candidates: list[str]


def build_queue_item(
    idx: int,
    source_path: Path,
    sha256: str,
    capture_time_iso: str,
    time_source: str,
    uncertain: bool,
    match: MatchResult,
) -> QueueItem:
    cand_strs = [f"{c.subject} ({c.relation})" for c in match.candidates]
    return QueueItem(
        index=idx,
        source_path=str(source_path),
        filename=source_path.name,
        sha256=sha256,
        capture_time=capture_time_iso,
        time_source=time_source,
        uncertain=uncertain,
        proposed_subject=match.proposed_subject,
        include=True,
        match_status=match.status,
        candidates=cand_strs,
    )


def save_queue(queue_path: Path, target_date: str, items: list[QueueItem]) -> None:
    queue_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "date": target_date,
        "items": [asdict(item) for item in items],
    }
    queue_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def parse_index_spec(spec: str, max_index: int) -> list[int]:
    """Parse '1,4' or '3-6' or '1,3-5' into 1-based indices."""
    indices: list[int] = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a_str, b_str = part.split("-", 1)
            a, b = int(a_str), int(b_str)
            if a > b:
                a, b = b, a
            for val in range(a, b + 1):
                if not (1 <= val <= max_index):
                    raise ValueError(f"Index {val} out of range (1..{max_index}).")
                indices.append(val)
        else:
            val = int(part)
            if not (1 <= val <= max_index):
                raise ValueError(f"Index {val} out of range (1..{max_index}).")
            indices.append(val)
    return indices


def print_review_table(items: list[QueueItem]) -> None:
    print()
    print(f"{'#':>3}  {'Time':<8}  {'Subject':<8}  {'Include':<7}  Notes")
    print("-" * 68)
    for item in items:
        hhmm = item.capture_time[11:16]
        time_col = f"{hhmm}~" if item.uncertain else hhmm
        subj_col = item.proposed_subject or "???"
        inc_col = "yes" if item.include else "no"
        notes: list[str] = []
        if item.uncertain:
            notes.append("mtime?")
        if item.match_status in ("tie", "gap") and not item.proposed_subject:
            tag = "TIE" if item.match_status == "tie" else "GAP"
            cand_text = ", ".join(item.candidates) if item.candidates else "no classes"
            notes.append(f"[{tag}] {cand_text}")
        print(f"{item.index:>3}  {time_col:<8}  {subj_col:<8}  {inc_col:<7}  {' '.join(notes)}")
    print()


def _open_photo(path_str: str) -> None:
    try:
        subprocess.run(["termux-open", path_str], check=False)
    except FileNotFoundError:
        print(f"termux-open not found. Photo path: {path_str}")


def run_review_loop(
    items: list[QueueItem],
    valid_subjects: dict[str, str],
    queue_path: Path,
    target_date: str,
    dry_run: bool = False,
) -> list[QueueItem] | None:
    """
    Interactive review loop. Returns updated items on confirm, or None on quit.
    """
    subject_codes = sorted(valid_subjects.keys())
    print("Commands: -1,4 (drop) | 2=PHY | 3-6=CAL | o 2 (open) | Enter (confirm) | q (quit)")

    while True:
        print_review_table(items)
        if not dry_run:
            save_queue(queue_path, target_date, items)

        try:
            raw = input("Review> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nCancelled without changes.")
            return None

        if raw == "":
            # Ask about any included items that still have no subject (ties or gaps)
            unresolved = [i for i in items if i.include and not i.proposed_subject]
            for item in unresolved:
                cand_msg = ", ".join(item.candidates) if item.candidates else ", ".join(subject_codes)
                print(
                    f"Photo #{item.index} ({item.capture_time[11:16]} {item.filename}) needs a subject."
                )
                print(f"  Closest/available: {cand_msg}")
                while True:
                    ans = input("  Subject code, '-' to drop, or 's' to leave unsorted: ").strip()
                    if ans == "-":
                        item.include = False
                        break
                    if ans.lower() == "s" or ans == "":
                        item.proposed_subject = None
                        break
                    code = ans.upper()
                    if code in valid_subjects:
                        item.proposed_subject = code
                        break
                    print(f"  Unknown subject '{code}'. Available: {', '.join(subject_codes)}")
            if not dry_run:
                save_queue(queue_path, target_date, items)
            return items

        if raw.lower() == "q":
            print("Quit without changes.")
            return None

        if raw.lower().startswith("o "):
            idx_str = raw[2:].strip()
            try:
                idx = int(idx_str)
                if not (1 <= idx <= len(items)):
                    raise ValueError
                _open_photo(items[idx - 1].source_path)
            except ValueError:
                print(f"Enter a photo number between 1 and {len(items)}, e.g. `o 2`.")
            continue

        if raw.startswith("-"):
            try:
                idxs = parse_index_spec(raw[1:], len(items))
                for idx in idxs:
                    items[idx - 1].include = False
            except ValueError as exc:
                print(f"Invalid drop syntax: {exc}")
            continue

        if raw.startswith("+"):
            try:
                idxs = parse_index_spec(raw[1:], len(items))
                for idx in idxs:
                    items[idx - 1].include = True
            except ValueError as exc:
                print(f"Invalid include syntax: {exc}")
            continue

        if "=" in raw:
            lhs, rhs = raw.split("=", 1)
            code = rhs.strip().upper()
            if code not in valid_subjects:
                print(f"Unknown subject '{code}'. Available: {', '.join(subject_codes)}")
                continue
            try:
                idxs = parse_index_spec(lhs, len(items))
                for idx in idxs:
                    items[idx - 1].proposed_subject = code
                    items[idx - 1].include = True
            except ValueError as exc:
                print(f"Invalid range syntax: {exc}")
            continue

        print("Unrecognized command. Use -1,4, 2=PHY, 3-6=CAL, o 2, Enter, or q.")
